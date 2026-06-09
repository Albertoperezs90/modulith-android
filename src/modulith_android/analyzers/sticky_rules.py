"""Annotation-processor sticky-public rule pack (Proposal A4).

Annotation processors (Room, Moshi, Hilt, Dagger) generate Kotlin / Java
stubs that reference the annotated class itself and — in some cases — the
types of its fields. When such a referenced type is flipped from
``public`` to ``internal``, the generated stub fails to compile with an
error that often surfaces in a file the user never touched. The audit's
"safe to internalise" verdict misleads the reviewer in that case.

This module pins those declarations to a new ``keep_public_sticky``
classification. A pin is the strongest signal we emit: even an
``A1``-blocked row is upgraded to ``keep_public_sticky`` when a sticky
rule applies, because the annotation processor's contract is harder
evidence than the holder graph alone.

Rule shape
----------

A ``StickyRule`` names an annotation fully-qualified name and the
relationship that pins the referenced type:

- ``"self"`` — the annotated declaration itself is pinned. Covers
  ``@Entity``, ``@Dao``, ``@JsonClass(generateAdapter = true)``,
  ``@HiltAndroidApp``, ``@Module`` / ``@InstallIn``, ...
- ``"field_types"`` — every field type on the annotated declaration is
  pinned. Used by Room's ``@Entity`` because the generated DAO impl
  references each column field's type by name.
- ``"method_return_types"`` — reserved for future rules (Moshi's
  ``@FromJson`` adapter methods, Dagger's ``@Provides`` return types).
  Defined here so the literal type stays stable across the wave.

A rule may carry an optional ``condition`` — a literal string that must
appear inside the annotation's argument list for the rule to fire. The
canonical example is Moshi's ``@JsonClass(generateAdapter = true)``: the
adapter is only generated when the argument is ``true``, so a rule that
ignores the condition would mispin every ``@JsonClass`` data class.

Lexical floor
-------------

Detection is regex-driven. We do NOT parse Kotlin or resolve imports.
Two specific consequences the caller must be aware of:

- **Annotations are matched on the simple name OR the fully-qualified
  name.** ``@Entity`` and ``@androidx.room.Entity`` both match a rule
  whose ``annotation_fqn`` ends in ``.Entity``. We do not check whether
  the file actually imports ``androidx.room.Entity``; in practice the
  rule pack is narrow enough that the false-positive risk is negligible.
- **Conditions are substring-matched against the annotation's argument
  list.** ``@JsonClass(generateAdapter = true)`` matches a rule with
  ``condition="generateAdapter = true"``; ``@JsonClass(generateAdapter =
  false)`` does not. Whitespace inside the argument list is normalised
  to single spaces so ``generateAdapter=true`` matches too.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Literal

from ..common.paths import module_root
from ..core.model import VisibilityFinding
from . import signature_index
from .visibility_audit import _strip_block_comments

Relationship = Literal["self", "field_types", "method_return_types"]


@dataclass(frozen=True)
class StickyRule:
    """One annotation-driven rule that pins a referenced type to
    ``keep_public_sticky``.

    - ``annotation_fqn``: fully-qualified name of the annotation that
      triggers the rule, e.g. ``"androidx.room.Entity"``. Matched on the
      simple name or the FQN as written in the source.
    - ``relationship``: which declaration(s) the rule pins.
    - ``condition``: optional substring that must appear in the
      annotation's argument list for the rule to fire. ``None`` means
      "fire whenever the annotation is present".
    """

    annotation_fqn: str
    relationship: Relationship
    condition: str | None = None

    @property
    def simple_name(self) -> str:
        """Return the trailing identifier of ``annotation_fqn``. Used to
        match ``@Entity`` against a rule whose FQN is
        ``androidx.room.Entity``."""
        return self.annotation_fqn.rsplit(".", 1)[-1]


@dataclass(frozen=True)
class StickyMatch:
    """One pin produced by ``apply_rules``.

    The ``declaration_fqn`` field uses the ``module#package.SimpleName``
    shape so callers can key matches deterministically without having to
    re-derive the FQN from the underlying ``VisibilityFinding``.
    """

    declaration_fqn: str
    """``"<module>#<package>.<simple_name>"`` of the pinned declaration."""

    annotation_fqn: str
    """The annotation FQN (or its simple name as written) that fired."""

    relationship: Relationship
    """The relationship the rule used to pin this declaration."""

    origin: str
    """Human-readable origin string used as the row's evidence string."""


# ---------------------------------------------------------------------------
# Default rule pack
# ---------------------------------------------------------------------------


DEFAULT_RULES: tuple[StickyRule, ...] = (
    # Room — the generated DAO impl references the entity class and every
    # one of its column fields by name. Both the entity and its field
    # types must stay public.
    StickyRule(annotation_fqn="androidx.room.Entity", relationship="self"),
    StickyRule(annotation_fqn="androidx.room.Entity", relationship="field_types"),
    # Room — the generated DAO impl references the DAO interface itself
    # (it implements it). Field types are not pinned through @Dao because
    # the DAO method parameter types are pinned by the entity rule.
    StickyRule(annotation_fqn="androidx.room.Dao", relationship="self"),
    # Moshi — adapter generation only runs when generateAdapter = true.
    StickyRule(
        annotation_fqn="com.squareup.moshi.JsonClass",
        relationship="self",
        condition="generateAdapter = true",
    ),
    # Hilt entry-point and module annotations. Hilt's compiler references
    # the class itself; field-level pins are handled by Hilt's own
    # generated code, which only cares about constructor parameter types
    # that are otherwise pinned by their own DI markers (out of scope for
    # A4 — see B7 / B8).
    StickyRule(
        annotation_fqn="dagger.hilt.android.HiltAndroidApp", relationship="self"
    ),
    StickyRule(annotation_fqn="dagger.Module", relationship="self"),
    StickyRule(annotation_fqn="dagger.hilt.InstallIn", relationship="self"),
)


# ---------------------------------------------------------------------------
# Annotation detection
# ---------------------------------------------------------------------------


_ANNOTATION_PREFIX_RE = re.compile(
    r"@([A-Za-z_][\w.]*)\s*(?:\((?P<args>[^)]*)\))?"
)


def _collect_annotations_before(lines: list[str], decl_line_idx: int) -> list[tuple[str, str]]:
    """Return ``[(name, args), ...]`` for every annotation that immediately
    precedes (or sits on the same line as) the declaration at
    ``decl_line_idx`` (0-based).

    The walk-back stops at the first blank line or non-annotation,
    non-modifier line. Multi-line annotation argument lists are NOT
    handled — the rule pack only inspects single-line annotations, which
    is the dominant shape in real Android code.
    """
    out: list[tuple[str, str]] = []
    # Same-line annotations (``@Foo @Bar class X``).
    line = lines[decl_line_idx].lstrip()
    while line.startswith("@"):
        match = _ANNOTATION_PREFIX_RE.match(line)
        if not match:
            break
        out.append((match.group(1), (match.group("args") or "").strip()))
        # Advance past this annotation including its parens.
        end = match.end()
        line = line[end:].lstrip()
    # Walk backwards over annotation-only lines.
    j = decl_line_idx - 1
    while j >= 0:
        prev = lines[j].strip()
        if not prev:
            j -= 1
            continue
        if not prev.startswith("@"):
            break
        match = _ANNOTATION_PREFIX_RE.match(prev)
        if not match:
            break
        out.append((match.group(1), (match.group("args") or "").strip()))
        j -= 1
    return out


def _normalise_args(args: str) -> str:
    """Collapse internal whitespace so ``"generateAdapter=true"`` matches
    a condition written as ``"generateAdapter = true"``."""
    return re.sub(r"\s*=\s*", " = ", re.sub(r"\s+", " ", args.strip()))


def _annotation_matches(name: str, args: str, rule: StickyRule) -> bool:
    """Return True when ``@name(args)`` triggers ``rule``."""
    simple = name.rsplit(".", 1)[-1]
    if simple != rule.simple_name and name != rule.annotation_fqn:
        return False
    if rule.condition is None:
        return True
    return rule.condition in _normalise_args(args)


# ---------------------------------------------------------------------------
# Field-type extraction for ``field_types`` rules
# ---------------------------------------------------------------------------


def _field_types_for_declaration(
    repo_root: Path,
    finding: VisibilityFinding,
) -> list[str]:
    """Return the list of simple type names mentioned as field types on
    ``finding``'s declaration.

    Implemented by reusing the signature index's per-file scanner: the
    edges keyed off ``holder == finding.simple_name`` and slotted in
    constructor / property positions are exactly the fields we want to
    pin.

    The caller has the declaration's source path on the finding, so this
    is cheap — one file read per ``@Entity`` declaration.
    """
    file_path = repo_root / finding.file_path
    edges = signature_index._scan_file(file_path, finding.module)
    field_types: list[str] = []
    seen: set[str] = set()
    for edge, ref_type in edges:
        if edge.holder != finding.simple_name:
            continue
        # Skip supertype-shaped edges (member == holder) — those are
        # interface implementations, not field types.
        if edge.member == finding.simple_name:
            continue
        # Skip type-argument edges on the class header — Room only
        # generates code for declared properties / constructor params.
        if edge.member.endswith(".<typearg>"):
            continue
        if ref_type in seen:
            continue
        seen.add(ref_type)
        field_types.append(ref_type)
    return field_types


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


@dataclass
class _DeclIndex:
    """Lookup: simple_name -> list of VisibilityFinding sharing that name.

    We index per-module because two different modules may legitimately
    declare types with the same simple name; sticky rules only pin
    declarations within a single module.
    """

    by_module: dict[str, dict[str, list[VisibilityFinding]]] = field(default_factory=dict)

    def add(self, finding: VisibilityFinding) -> None:
        bucket = self.by_module.setdefault(finding.module, {})
        bucket.setdefault(finding.simple_name, []).append(finding)

    def lookup(self, module: str, simple_name: str) -> list[VisibilityFinding]:
        return self.by_module.get(module, {}).get(simple_name, [])


def apply_rules(
    repo_root: Path,
    findings_by_module: dict[str, list[VisibilityFinding]],
    rules: Iterable[StickyRule] = DEFAULT_RULES,
) -> dict[str, list[StickyMatch]]:
    """Walk every declaration in ``findings_by_module`` and return the
    sticky-rule matches keyed by ``declaration_fqn``.

    The returned dict maps ``"<module>#<package>.<simple_name>"`` to one
    or more ``StickyMatch`` entries. A declaration may receive multiple
    matches (e.g. an ``@Entity`` class hit by both the ``self`` and the
    ``field_types`` rule via another entity's field type) — the caller
    deduplicates when rendering evidence.
    """
    rules_tuple = tuple(rules)
    if not rules_tuple:
        return {}

    # Index every finding by (module, simple_name) so ``field_types``
    # rules can resolve referenced type names back to declarations in
    # the same module.
    index = _DeclIndex()
    for findings in findings_by_module.values():
        for f in findings:
            index.add(f)

    matches: dict[str, list[StickyMatch]] = {}

    def _record(declaration: VisibilityFinding, rule: StickyRule, origin: str) -> None:
        fqn = f"{declaration.module}#{declaration.package}.{declaration.simple_name}"
        matches.setdefault(fqn, []).append(
            StickyMatch(
                declaration_fqn=fqn,
                annotation_fqn=rule.annotation_fqn,
                relationship=rule.relationship,
                origin=origin,
            )
        )

    # Cache annotation lookups per source file so ``apply_rules`` reads
    # each file at most once.
    annotation_cache: dict[Path, list[str]] = {}

    def _lines_for(file_rel: str) -> list[str]:
        path = repo_root / file_rel
        if path in annotation_cache:
            return annotation_cache[path]
        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            annotation_cache[path] = []
            return []
        annotation_cache[path] = _strip_block_comments(raw).splitlines()
        return annotation_cache[path]

    for findings in findings_by_module.values():
        for finding in findings:
            lines = _lines_for(finding.file_path)
            if not lines:
                continue
            # ``finding.line`` is 1-based and points at the post-strip
            # declaration line. Convert to 0-based.
            decl_idx = max(0, finding.line - 1)
            if decl_idx >= len(lines):
                continue
            annotations = _collect_annotations_before(lines, decl_idx)
            if not annotations:
                continue
            for name, args in annotations:
                for rule in rules_tuple:
                    if not _annotation_matches(name, args, rule):
                        continue
                    if rule.relationship == "self":
                        origin = f"@{rule.simple_name}"
                        if rule.condition:
                            origin = f"@{rule.simple_name}({rule.condition})"
                        _record(finding, rule, origin)
                    elif rule.relationship == "field_types":
                        field_types = _field_types_for_declaration(
                            repo_root, finding
                        )
                        for field_type in field_types:
                            pinned = index.lookup(finding.module, field_type)
                            for pinned_decl in pinned:
                                _record(
                                    pinned_decl,
                                    rule,
                                    f"field type of @{rule.simple_name} "
                                    f"{finding.simple_name}",
                                )
                    elif rule.relationship == "method_return_types":
                        # Reserved for future rules — no default rule
                        # uses this relationship yet.
                        continue
    return matches


# ---------------------------------------------------------------------------
# Config helpers
# ---------------------------------------------------------------------------


def merge_rules(
    user_rules: Iterable[StickyRule] = (),
) -> tuple[StickyRule, ...]:
    """Return the default rule pack extended with ``user_rules``. The
    user-supplied rules are appended so the default pack always runs."""
    return DEFAULT_RULES + tuple(user_rules)


# ---------------------------------------------------------------------------
# Module discovery helper — re-exports ``module_root`` so tests don't have
# to import from ``common.paths`` directly. Kept here purely as a
# convenience for tests.
# ---------------------------------------------------------------------------


__all__ = [
    "DEFAULT_RULES",
    "Relationship",
    "StickyMatch",
    "StickyRule",
    "apply_rules",
    "merge_rules",
    "module_root",
]
