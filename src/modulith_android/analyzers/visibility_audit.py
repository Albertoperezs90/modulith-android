"""Public-ABI visibility audit for a configurable set of high fan-out modules.

Walks each target module's main source set, enumerates every top-level
declaration that is public-by-Kotlin-default (or explicitly ``public``),
and cross-checks the rest of the repo for external references. The output
classifies each declaration as one of:

- ``di_required`` — has a Hilt/Koin marker; flipping to ``internal`` would
  likely break the dependency-injection wiring (default verdict: keep).
- ``star_import_uncertain`` — at least one repo file imports the declaring
  package via ``import <root>.<pkg>.*``. We cannot tell whether this
  specific symbol is referenced; surface for human review.
- ``test_only_consumer`` — external references found only inside test
  source sets (``src/test``, ``src/sharedTest``, ``src/androidTest``,
  ``testFixtures``). Move to ``testFixtures`` rather than leaving public.
- ``internalize_candidate`` — no external references anywhere.
- ``blocked`` — no external references, but another still-public
  declaration mentions this type on its public ABI (property type,
  constructor parameter, function return, supertype, ...). Flipping
  ``internal`` here alone would break the holder's public ABI.
- ``keep_public_contract`` — has external references from non-test code.

False positives are intentionally not auto-corrected. The tool surfaces
evidence and a verdict; the human reviewer is the final authority.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from ..common.paths import module_root
from ..core.model import HolderEdge, VisibilityFinding
from ..parsers.gradle_modules import discover_source_sets

# Imported lazily inside ``run`` to avoid the circular import:
# ``sticky_rules`` re-uses regexes defined in this module.

# Source-set markers that flip a reference into "test-only" territory.
_TEST_SOURCE_MARKERS: tuple[str, ...] = (
    "/src/test/",
    "/src/sharedTest/",
    "/src/androidTest/",
    "/testFixtures/",
    "/src/testFixtures/",
)


def _is_test_source_set(source_set_name: str) -> bool:
    """Return True if a Gradle source-set directory name belongs to the
    "test" bucket. The membership predicate is derived from
    ``_TEST_SOURCE_MARKERS`` so a single shared list governs every check.

    The markers are stored as ``"/src/<name>/"`` patterns; this helper compares
    a bare directory name against them so callers that only know the name
    (e.g. enumerated by ``discover_source_sets``) can still classify.
    """
    needle = f"/src/{source_set_name}/"
    if needle in _TEST_SOURCE_MARKERS:
        return True
    # ``testFixtures`` lives both at ``/src/testFixtures/`` (AGP) and at the
    # top-level ``/testFixtures/`` source-set layout. Accept either form.
    return source_set_name == "testFixtures"


def _is_test_path(path_str: str) -> bool:
    """Return True if ``path_str`` lives inside any source set the project
    considers test-only. Used when bucketing import-index entries by path
    (the import scanner sees raw file paths, not source-set names)."""
    return any(marker in path_str for marker in _TEST_SOURCE_MARKERS)

_KOTLIN_FILE_EXTS: tuple[str, ...] = (".kt", ".java")

# Hilt + Koin DI markers we look for at the file level. We do not parse the
# AST — these are textual signals. The human reviewer audits them by hand.
_HILT_ANNOTATIONS: tuple[str, ...] = (
    "@Module",
    "@Provides",
    "@Binds",
    "@InstallIn",
    "@AndroidEntryPoint",
    "@HiltAndroidApp",
    "@HiltViewModel",
    "@HiltWorker",
    "@EntryPoint",
)
_KOIN_ANNOTATIONS: tuple[str, ...] = (
    "@Single",
    "@Factory",
    "@KoinModule",
    "@Scope",
    "@Scoped",
)
_KOIN_DSL_IMPORTS: tuple[str, ...] = (
    "org.koin.dsl.module",
    "org.koin.core.module.Module",
    "org.koin.core.module",
    "org.koin.dsl.bind",
)
_KOIN_DSL_CALLS_RE = re.compile(r"\b(single|factory|scoped|viewModel|worker)\s*[<(]")

# DI aggregator markers attached to a CLASS declaration. When the visibility
# audit sees a public top-level class carrying one of these, it walks the
# class body for member factory functions (Proposal B8). The list is the
# union of Hilt's ``@Module`` and Koin's class-level aggregator markers.
_DI_AGGREGATOR_CLASS_MARKERS: tuple[str, ...] = (
    "@Module",
    "@KoinModule",
)

# Annotations that mark a member function inside a DI aggregator class as a
# DI provider (Hilt + Koin). Used by the B8 member-level enumerator.
_DI_MEMBER_ANNOTATIONS: tuple[str, ...] = (
    "@Provides",
    "@Binds",
    "@Factory",
    "@Single",
    "@Scoped",
)

# ---------------------------------------------------------------------------
# Declaration extraction
# ---------------------------------------------------------------------------

# Top-level declaration regexes. Anchored to start-of-line (with optional
# leading annotations/whitespace stripped beforehand) so we skip nested
# declarations naturally. We capture the simple name and the declaration
# kind.
#
# Kotlin's grammar allows modifiers in any order; we accept the common
# orderings (modifier sequences like ``internal class``, ``public sealed
# interface``, ``data class``, etc.).
_MODIFIER_WORDS = (
    "public",
    "private",
    "internal",
    "protected",
    "abstract",
    "open",
    "final",
    "sealed",
    "data",
    "value",
    "inline",
    "lateinit",
    "const",
    "external",
    "override",
    "operator",
    "infix",
    "tailrec",
    "suspend",
    "expect",
    "actual",
    "companion",
    "enum",
    "annotation",
    "fun",  # part of "fun interface"
)

_DECL_RE = re.compile(
    r"""
    ^                              # start of (stripped) line
    (?P<modifiers>(?:[a-zA-Z]+\s+)*?)
    (?P<kind>
        class\b
      | interface\b
      | object\b
      | fun(?!\s+interface)\b      # `fun interface X` is matched via the interface branch
      | val\b
      | var\b
      | typealias\b
    )
    \s+
    # Optional generic type parameters on functions: `fun <T> name(...)`.
    (?:<[^>]*>\s+)?
    # Optional receiver type (extension declaration): `fun Int?.orZero()`,
    # `val String.foo`, `fun Map<K,V>.bar()`. Eat the receiver greedy-ish
    # up to the dot, including generics + nullability.
    (?:[A-Za-z_][\w.]*(?:<[^>]*>)?\??\.)?
    (?P<name>[A-Za-z_][A-Za-z0-9_]*)
    """,
    re.VERBOSE,
)

_PACKAGE_RE = re.compile(r"^\s*package\s+([\w.]+)")
_IMPORT_LINE_RE = re.compile(r"^\s*import\s+([\w.]+)(?:\.(\*))?\s*$")


def _strip_block_comments(src: str) -> str:
    """Drop /* ... */ comment spans (single & multi-line). Keeps line breaks
    so package/declaration line numbers stay stable."""
    return re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), src, flags=re.DOTALL)


def _is_public(modifiers: str) -> bool:
    """Kotlin's default visibility for top-level declarations is public.
    We treat any declaration without an explicit ``private``/``internal``/
    ``protected`` modifier as public, plus any with an explicit ``public``.
    Annotations attached to declarations are stripped before we ever see
    modifiers here (we strip them line-by-line)."""
    tokens = modifiers.split()
    for token in tokens:
        if token in ("private", "internal", "protected"):
            return False
    return True


def _strip_leading_annotations(line: str) -> str:
    """Remove leading ``@Annotation(...)`` tokens so the modifier scan only
    sees Kotlin keywords. Handles annotations with arg lists by repeatedly
    trimming ``@Identifier`` plus its balanced parens."""
    s = line.lstrip()
    while s.startswith("@"):
        # Skip the annotation name
        i = 1
        while i < len(s) and (s[i].isalnum() or s[i] in "._"):
            i += 1
        # Optional argument list — balanced parens
        if i < len(s) and s[i] == "(":
            depth = 0
            while i < len(s):
                if s[i] == "(":
                    depth += 1
                elif s[i] == ")":
                    depth -= 1
                    if depth == 0:
                        i += 1
                        break
                i += 1
        # Skip whitespace before the next token / next annotation
        while i < len(s) and s[i].isspace():
            i += 1
        s = s[i:]
    return s


def _enumerate_declarations(
    file_path: Path, module_path: str, repo_root: Path
) -> tuple[list[VisibilityFinding], list[str], str | None]:
    """Yield raw (unclassified) findings for top-level declarations in a
    Kotlin/Java source file. Returns ``(findings, di_markers, package_name)``.

    The findings come out with ``classification=""`` and ``evidence=""``;
    the caller fills both in once the repo-wide reference scan is done.
    """
    try:
        raw = file_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return [], [], None
    text = _strip_block_comments(raw)
    package: str | None = None
    di_markers: list[str] = []
    findings: list[VisibilityFinding] = []

    # File-level DI marker scan (annotations or Koin DSL imports/calls).
    has_koin_dsl_import = any(f"import {imp}" in text for imp in _KOIN_DSL_IMPORTS)
    for marker in _HILT_ANNOTATIONS:
        if marker in text:
            di_markers.append(marker)
    for marker in _KOIN_ANNOTATIONS:
        if marker in text:
            di_markers.append(marker)
    if has_koin_dsl_import and _KOIN_DSL_CALLS_RE.search(text):
        di_markers.append("koin-dsl")

    rel_path = str(file_path.relative_to(repo_root))

    for idx, raw_line in enumerate(text.splitlines(), start=1):
        # Skip lines indented past column 0 — they are nested declarations
        # for our purposes (Kotlin top-level declarations live at col 0).
        if raw_line[:1] in (" ", "\t"):
            continue
        if not raw_line.strip():
            continue
        line = _strip_leading_annotations(raw_line)
        if not line.strip():
            continue

        pkg_match = _PACKAGE_RE.match(line)
        if pkg_match:
            package = pkg_match.group(1)
            continue

        m = _DECL_RE.match(line.lstrip())
        if not m:
            continue
        modifiers = m.group("modifiers") or ""
        kind_token = m.group("kind").rstrip()
        name = m.group("name")
        if not _is_public(modifiers):
            continue
        # Refine kind using surrounding modifier keywords (sealed, enum,
        # annotation, data, value, fun interface, etc.).
        kind = _refine_kind(modifiers, kind_token, line)
        if package is None:
            # Defensive: declaration before a package directive. Skip it —
            # we cannot construct a FQN to scan for.
            continue
        findings.append(
            VisibilityFinding(
                module=module_path,
                package=package,
                simple_name=name,
                kind=kind,
                file_path=rel_path,
                line=idx,
                classification="",
                evidence="",
                di_markers=tuple(sorted(set(di_markers))),
            )
        )
    return findings, sorted(set(di_markers)), package


# Member-function header for a DI provider inside a ``@Module`` class body.
# We match indented ``fun <name>(...)`` declarations and capture the simple
# name. Modifier keywords (e.g. ``override``, ``internal``, etc.) are
# tolerated; ``@Provides`` / ``@Factory`` annotation discovery happens on
# the preceding lines and is handled by the caller.
_MEMBER_FUN_RE = re.compile(
    r"""
    ^\s*
    (?:(?:[a-zA-Z]+)\s+)*?     # zero or more modifier keywords
    fun\b
    \s+
    (?:<[^>]*>\s+)?            # optional generic type parameters
    (?:[A-Za-z_][\w.]*(?:<[^>]*>)?\??\.)?  # optional receiver
    (?P<name>[A-Za-z_][\w]*)
    """,
    re.VERBOSE,
)


@dataclass(frozen=True)
class _DiMemberRaw:
    """An un-classified DI member function discovered inside a ``@Module``
    aggregator class. Used internally by the visibility audit to feed the
    member-level classifier (Proposal B8).
    """

    holder_class: str
    """Simple name of the enclosing ``@Module`` class."""
    member_name: str
    """Simple name of the member function (e.g. ``api``)."""
    line: int
    """1-based line number of the ``fun`` declaration."""
    header: str
    """The captured function signature header — concatenated physical
    lines from the ``fun`` keyword up to (but not including) the body
    opener (``{`` or ``=``). Used by the classifier to extract return /
    parameter types via the signature-index helpers."""
    annotations: tuple[str, ...]
    """The DI annotations that introduced the member (e.g. ``("@Factory",)``)."""


def _enumerate_di_module_members(
    file_path: Path, raw_text: str
) -> list[_DiMemberRaw]:
    """Scan ``raw_text`` (already block-comment-stripped) for member
    functions of DI aggregator classes.

    A "DI aggregator class" is any top-level public class declaration
    whose annotation block contains ``@Module`` (Hilt) or ``@KoinModule``
    (Koin annotation-driven config). For each such class, the walker
    enters the body at the matching ``{`` and collects every indented
    ``fun`` declaration whose immediately preceding annotation block
    contains at least one of ``_DI_MEMBER_ANNOTATIONS``. The walker
    deliberately ignores nested classes and non-DI member functions.

    The output is a list of ``_DiMemberRaw`` records — the caller turns
    each into a ``VisibilityFinding`` with ``member_of=holder_class``.
    """
    lines = raw_text.splitlines()
    members: list[_DiMemberRaw] = []
    n = len(lines)
    i = 0
    pending_annotations: list[str] = []

    def _annotations_on_line(line: str) -> list[str]:
        """Return every ``@Identifier`` token at the start of ``line``."""
        s = line.lstrip()
        out: list[str] = []
        while s.startswith("@"):
            j = 1
            while j < len(s) and (s[j].isalnum() or s[j] in "._"):
                j += 1
            anno = s[:j]
            out.append(anno)
            if j < len(s) and s[j] == "(":
                depth = 0
                while j < len(s):
                    if s[j] == "(":
                        depth += 1
                    elif s[j] == ")":
                        depth -= 1
                        if depth == 0:
                            j += 1
                            break
                    j += 1
            s = s[j:].lstrip()
        return out

    while i < n:
        raw_line = lines[i]
        # Top-level lines live at column 0. Anything indented is body
        # content we look at separately once we open a class.
        if raw_line[:1] in (" ", "\t"):
            pending_annotations = []
            i += 1
            continue
        stripped = raw_line.strip()
        if not stripped:
            pending_annotations = []
            i += 1
            continue
        # Accumulate annotations attached to the next top-level declaration.
        if stripped.startswith("@"):
            pending_annotations.extend(_annotations_on_line(raw_line))
            i += 1
            continue
        # Annotations on the same line as the class declaration are also
        # honoured.
        annos_on_line = _annotations_on_line(raw_line)
        decl_line = _strip_leading_annotations(raw_line).lstrip()
        decl_match = _DECL_RE.match(decl_line)
        if not decl_match or decl_match.group("kind").rstrip() != "class":
            pending_annotations = []
            i += 1
            continue
        modifiers = decl_match.group("modifiers") or ""
        if not _is_public(modifiers):
            pending_annotations = []
            i += 1
            continue
        all_annos = tuple(pending_annotations + annos_on_line)
        pending_annotations = []
        if not any(marker in all_annos for marker in _DI_AGGREGATOR_CLASS_MARKERS):
            i += 1
            continue
        class_name = decl_match.group("name")
        # Walk forward until we find the opening ``{`` of the class body
        # at depth 0 (paren / angle depth tracked so multi-line headers
        # don't trick the scan).
        body_start = _find_class_body_start(lines, i)
        if body_start is None:
            i += 1
            continue
        body_open_line, body_open_col = body_start
        body_end_line = _find_matching_brace(lines, body_open_line, body_open_col)
        # Within the class body, scan for member functions with a DI
        # member annotation. We accumulate annotation tokens line-by-line
        # the same way we did at the top level.
        member_pending: list[str] = []
        j = body_open_line + 1
        while j < body_end_line:
            mline = lines[j]
            mstripped = mline.strip()
            if not mstripped:
                j += 1
                continue
            # Nested type declarations close the eligible-member window
            # — once we enter a nested class body, anything inside isn't
            # a DI member of the outer class. We detect them lexically
            # and skip past their matching brace.
            nested_decl = _DECL_RE.match(mstripped)
            if nested_decl and nested_decl.group("kind").rstrip() in (
                "class",
                "interface",
                "object",
            ):
                # If a nested decl shares a DI member annotation we still
                # don't emit it; clear pending and skip its body.
                member_pending = []
                nested_body = _find_class_body_start(lines, j)
                if nested_body is None:
                    j += 1
                    continue
                nb_line, nb_col = nested_body
                nested_end = _find_matching_brace(lines, nb_line, nb_col)
                j = nested_end + 1
                continue
            if mstripped.startswith("@"):
                member_pending.extend(_annotations_on_line(mline))
                j += 1
                continue
            member_annos_on_line = _annotations_on_line(mline)
            all_member_annos = tuple(member_pending + member_annos_on_line)
            member_pending = []
            fun_line = _strip_leading_annotations(mline)
            fun_match = _MEMBER_FUN_RE.match(fun_line)
            if not fun_match:
                j += 1
                continue
            # Strip modifiers up to the ``fun`` keyword for the public check.
            mod_prefix = fun_line.lstrip().split("fun", 1)[0]
            if not _is_public(mod_prefix):
                j += 1
                continue
            di_annos = tuple(
                a for a in all_member_annos if a in _DI_MEMBER_ANNOTATIONS
            )
            if not di_annos:
                j += 1
                continue
            member_name = fun_match.group("name")
            # Gather the multi-line signature header until ``{``, ``=``,
            # or the end of the function declaration line.
            header, next_j = _gather_member_signature(lines, j)
            members.append(
                _DiMemberRaw(
                    holder_class=class_name,
                    member_name=member_name,
                    line=j + 1,
                    header=header,
                    annotations=di_annos,
                )
            )
            j = next_j if next_j > j else j + 1
        i = body_end_line + 1
    return members


def _find_class_body_start(lines: list[str], start: int) -> tuple[int, int] | None:
    """Locate the opening ``{`` of a class body, scanning from ``start``
    until a depth-0 ``{`` is found. Returns ``(line_index, column)`` or
    ``None`` if the body is missing (defensive — Kotlin classes may be
    declared without a body, in which case there are no members).
    """
    paren_depth = 0
    angle_depth = 0
    j = start
    while j < len(lines):
        line = lines[j]
        # On the first line, start scanning after the class keyword to
        # avoid matching a ``{`` inside the class header itself (rare but
        # possible inside default-argument expressions on a primary
        # constructor parameter).
        scan_from = 0
        for k in range(scan_from, len(line)):
            ch = line[k]
            if ch == "(":
                paren_depth += 1
            elif ch == ")":
                paren_depth = max(0, paren_depth - 1)
            elif ch == "<":
                angle_depth += 1
            elif ch == ">":
                angle_depth = max(0, angle_depth - 1)
            elif ch == "{" and paren_depth == 0 and angle_depth == 0:
                return (j, k)
        j += 1
    return None


def _find_matching_brace(lines: list[str], open_line: int, open_col: int) -> int:
    """Return the line index of the ``}`` matching the ``{`` at
    ``(open_line, open_col)``. Falls back to the last line of the file
    when the brace is unmatched (defensive — keeps the walker bounded).
    """
    depth = 0
    j = open_line
    start_col = open_col
    while j < len(lines):
        line = lines[j]
        cols = range(start_col, len(line)) if j == open_line else range(len(line))
        for k in cols:
            ch = line[k]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return j
        j += 1
        start_col = 0
    return len(lines) - 1


def _gather_member_signature(lines: list[str], start: int) -> tuple[str, int]:
    """Concatenate physical lines starting at ``start`` until the member
    function's signature shape closes (``{`` body, ``=`` initialiser, or
    end of statement at depth 0). Returns ``(header, next_line_index)``.
    """
    parts: list[str] = []
    paren_depth = 0
    angle_depth = 0
    j = start
    while j < len(lines):
        line = lines[j]
        snippet_end = len(line)
        for k, ch in enumerate(line):
            if ch == "(":
                paren_depth += 1
            elif ch == ")":
                paren_depth = max(0, paren_depth - 1)
            elif ch == "<":
                angle_depth += 1
            elif ch == ">":
                angle_depth = max(0, angle_depth - 1)
            elif paren_depth == 0 and angle_depth == 0:
                if ch == "{" or ch == "=":
                    snippet_end = k
                    break
        parts.append(line[:snippet_end])
        if snippet_end < len(line):
            return ("\n".join(parts), j + 1)
        if paren_depth == 0 and angle_depth == 0:
            return ("\n".join(parts), j + 1)
        j += 1
    return ("\n".join(parts), len(lines))


def _refine_kind(modifiers: str, kind_token: str, line: str) -> str:
    mods = modifiers.split()
    if kind_token == "interface" and "fun" in mods:
        return "fun_interface"
    if kind_token == "class":
        if "enum" in mods:
            return "enum"
        if "sealed" in mods:
            return "sealed_class"
        if "annotation" in mods:
            return "annotation_class"
        if "data" in mods:
            return "data_class"
        if "value" in mods:
            return "value_class"
        return "class"
    if kind_token == "interface":
        if "sealed" in mods:
            return "sealed_interface"
        return "interface"
    if kind_token == "object":
        if "companion" in mods:
            # We skip companions in practice (they are nested), but surface
            # them if they slip through.
            return "companion_object"
        return "object"
    if kind_token == "fun":
        return "fun"
    if kind_token == "val":
        return "val"
    if kind_token == "var":
        return "var"
    if kind_token == "typealias":
        return "typealias"
    return kind_token


# ---------------------------------------------------------------------------
# Repo-wide reference index
# ---------------------------------------------------------------------------


def _iter_source_files(root: Path) -> Iterable[Path]:
    """Yield every Kotlin/Java source file under ``root`` while skipping
    build outputs, generated code, and IDE folders."""
    skip_dir_names = {"build", ".gradle", ".idea", "generated", "node_modules"}
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix not in _KOTLIN_FILE_EXTS:
            continue
        if any(part in skip_dir_names for part in path.parts):
            continue
        yield path


def _build_import_index(
    repo_root: Path,
    modules_to_skip_imports_from: set[str],
    root_package: str,
) -> tuple[dict[str, set[str]], dict[str, set[str]], dict[str, set[str]], dict[str, set[str]]]:
    """Scan the repo once and build four indices:

    1. ``direct_imports``: ``fqn`` -> set of file paths that ``import fqn``.
    2. ``star_imports``: ``package`` -> set of file paths with
       ``import package.*``.
    3. ``test_direct_imports``: same as (1) but only files in test source
       sets.
    4. ``test_star_imports``: same as (2) but only files in test source sets.

    Files that live inside a target module's own *production* source sets
    (``src/main``, ``src/debug``, and any non-test flavor source set such as
    ``src/acmePreprod``) are NOT included as consumers — a class importing
    itself is not external usage, and a fixture in the same module's debug
    source set is detected as a cross-source-set holder by the signature
    scanner, not via the import index. Test-source files from the declaring
    module ARE included as test consumers (used to detect test-only
    declarations) regardless of their flavor suffix.

    The ``root_package`` argument scopes the import scan to symbols declared
    under that package; imports of unrelated third-party libraries are
    ignored. Passing an empty string raises ``ValueError``.
    """
    if not root_package:
        raise ValueError(
            "root_package is required in modulith.toml [scan] for the visibility audit"
        )
    import_re = re.compile(
        r"^\s*import\s+(" + re.escape(root_package) + r"\.[\w.]+?)(?:\.(\*))?\s*$"
    )

    direct: dict[str, set[str]] = defaultdict(set)
    star: dict[str, set[str]] = defaultdict(set)
    test_direct: dict[str, set[str]] = defaultdict(set)
    test_star: dict[str, set[str]] = defaultdict(set)

    # Build the per-declaring-module set of production source-set roots that
    # should be elided from the consumer scan. Widened from the old
    # main-only behaviour so debug-source / flavor source sets in the
    # declaring module don't masquerade as external consumers.
    skip_prefixes: set[str] = set()
    for m in modules_to_skip_imports_from:
        for source_set in discover_source_sets(repo_root, m):
            if _is_test_source_set(source_set.name):
                continue
            skip_prefixes.add(str(source_set.root))

    for source in _iter_source_files(repo_root):
        path_str = str(source)
        # Skip the declaring modules' own production sources entirely.
        if any(path_str.startswith(prefix) for prefix in skip_prefixes):
            continue
        is_test = _is_test_path(path_str)
        try:
            content = source.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for raw_line in content.splitlines():
            m = import_re.match(raw_line)
            if not m:
                continue
            fqn = m.group(1)
            is_star = bool(m.group(2))
            if is_star:
                if is_test:
                    test_star[fqn].add(path_str)
                else:
                    star[fqn].add(path_str)
            else:
                if is_test:
                    test_direct[fqn].add(path_str)
                else:
                    direct[fqn].add(path_str)
    return direct, star, test_direct, test_star


# ---------------------------------------------------------------------------
# Consumer-module derivation
# ---------------------------------------------------------------------------


def _module_for_file(file_path: str, modules: Iterable[str], repo_root: Path) -> str | None:
    """Return the longest-matching Gradle module path whose root is a prefix
    of ``file_path``, or None if the file lives outside any known module."""
    best: tuple[int, str] | None = None
    for module in modules:
        prefix = str(module_root(repo_root, module)) + "/"
        if file_path.startswith(prefix):
            length = len(prefix)
            if best is None or length > best[0]:
                best = (length, module)
    return best[1] if best else None


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def run(
    repo_root: Path,
    target_modules: tuple[str, ...],
    all_modules: Iterable[str] | None = None,
    root_package: str = "",
    sticky_rules: "tuple | None" = None,
) -> dict[str, list[VisibilityFinding]]:
    """Audit ``target_modules`` and return per-module findings.

    ``all_modules`` is used to attribute consumer file paths back to Gradle
    module paths in the evidence string. When None, consumer attribution
    falls back to the target-module list and produces less informative
    evidence — pass the full list from ``discover_modules`` in production.

    ``root_package`` is the Java/Kotlin root package that scopes the import
    scan. An empty string raises ``ValueError`` from ``_build_import_index``.

    ``sticky_rules`` is the annotation-processor rule pack (Proposal A4).
    Passing ``None`` means "use the default pack"; passing ``()``
    disables sticky rules entirely (useful for unit tests that want to
    isolate the import-only classifier). User-defined rules are merged
    with the default pack by ``flows.analyze`` before invoking ``run``.
    """
    if not target_modules:
        return {}
    # Local import to avoid circular dependency: signature_index reuses
    # the declaration regexes and helpers defined in this module.
    from . import signature_index

    modules_for_attribution = tuple(all_modules) if all_modules else target_modules
    target_set = set(target_modules)

    direct, star, test_direct, test_star = _build_import_index(
        repo_root, target_set, root_package
    )

    # Build the reverse-edge graph once per audit run. Maps a referenced
    # type's simple name to the list of public declarations that hold it
    # on their signature. Used to downgrade ``internalize_candidate``
    # rows whose type still appears in a holder's public ABI.
    holder_graph = signature_index.build_graph(repo_root, target_modules)

    # 1. Enumerate declarations per target module across every production
    #    source set the module declares on disk (``src/main`` plus any other
    #    non-test source set such as ``src/debug`` or a flavor source set).
    #    Test source sets are deliberately excluded — declarations there are
    #    test infrastructure and never form part of the module's public ABI.
    findings_by_module: dict[str, list[VisibilityFinding]] = {}
    # Per-module raw DI-member records (Proposal B8). Indexed by module so
    # the member classifier can cross-reference candidate top-level
    # declarations once the per-module classification pass has finished.
    di_members_by_module: dict[str, list[tuple[_DiMemberRaw, str, str, int]]] = {}
    for module in target_modules:
        prod_sets = [
            s for s in discover_source_sets(repo_root, module) if not _is_test_source_set(s.name)
        ]
        if not prod_sets:
            findings_by_module[module] = []
            di_members_by_module[module] = []
            continue
        module_findings: list[VisibilityFinding] = []
        module_di_members: list[tuple[_DiMemberRaw, str, str, int]] = []
        for source_set in prod_sets:
            for source in _iter_source_files(source_set.root):
                decls, _markers, pkg = _enumerate_declarations(source, module, repo_root)
                module_findings.extend(decls)
                if pkg is None:
                    continue
                # B8 — also enumerate DI member functions inside any
                # ``@Module`` / ``@KoinModule`` aggregator class in this file.
                # We re-read the file (cheap; the OS cache absorbs it) and
                # carry the package + relative path so the classifier can
                # build a finding without going back to disk.
                try:
                    raw_text = source.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                stripped_text = _strip_block_comments(raw_text)
                rel_path = str(source.relative_to(repo_root))
                for member in _enumerate_di_module_members(source, stripped_text):
                    module_di_members.append((member, pkg, rel_path, 0))
        findings_by_module[module] = module_findings
        di_members_by_module[module] = module_di_members

    # 2. Classify each declaration using the import index.
    classified: dict[str, list[VisibilityFinding]] = {}
    for module, raw_findings in findings_by_module.items():
        out: list[VisibilityFinding] = []
        for f in raw_findings:
            fqn = f"{f.package}.{f.simple_name}"
            direct_consumers = direct.get(fqn, set())
            test_direct_consumers = test_direct.get(fqn, set())
            star_consumers = star.get(f.package, set())
            test_star_consumers = test_star.get(f.package, set())

            # Strip the declaring module's own test sources from the
            # "test consumer" count — internal test references aren't what
            # we care about (we care about external test-only consumers
            # when deciding testFixtures migration).
            declaring_module_prefix = str(module_root(repo_root, module))
            test_direct_external = {
                p for p in test_direct_consumers if not p.startswith(declaring_module_prefix)
            }
            test_star_external = {
                p for p in test_star_consumers if not p.startswith(declaring_module_prefix)
            }

            consumer_modules = _attribute_consumers(
                direct_consumers, modules_for_attribution, repo_root
            )
            test_consumer_modules = _attribute_consumers(
                test_direct_external, modules_for_attribution, repo_root
            )

            classification, evidence = _classify(
                di_markers=f.di_markers,
                direct_count=len(direct_consumers),
                test_direct_count=len(test_direct_external),
                star_count=len(star_consumers) + len(test_star_external),
                consumer_modules=consumer_modules,
                test_consumer_modules=test_consumer_modules,
            )

            # Transitive type-exposure downgrade (Proposal A1). A
            # candidate whose simple name appears in another public
            # declaration's signature would, if flipped to ``internal``,
            # surface as "public X exposes its internal type Y" at
            # compile time. We move it from ``internalize_candidate``
            # into the new ``blocked`` bucket and attach the (truncated)
            # holder chain so reviewers can see what's pinning it.
            holder_chain: tuple[HolderEdge, ...] = ()
            if classification == "internalize_candidate":
                raw_edges = holder_graph.get(f.simple_name, [])
                # Filter out self-edges — a declaration that mentions
                # itself (e.g. ``fun foo(): Self``) is not a blocker.
                external_edges = [
                    edge
                    for edge in raw_edges
                    if not (edge.holder == f.simple_name and edge.module == f.module)
                ]
                if external_edges:
                    chain = signature_index.holder_chain_for(
                        {f.simple_name: external_edges},
                        f.simple_name,
                    )
                    holder_chain = tuple(
                        HolderEdge(holder=e.holder, member=e.member, module=e.module)
                        for e in chain
                    )
                    classification = "blocked"
                    evidence = _format_blocked_evidence(
                        external_edges, holder_chain
                    )

            out.append(
                VisibilityFinding(
                    module=f.module,
                    package=f.package,
                    simple_name=f.simple_name,
                    kind=f.kind,
                    file_path=f.file_path,
                    line=f.line,
                    classification=classification,
                    evidence=evidence,
                    di_markers=f.di_markers,
                    consumer_modules=tuple(sorted(consumer_modules | test_consumer_modules)),
                    holder_chain=holder_chain,
                )
            )
        classified[module] = out

    # 3. DI member-level findings (Proposal B8). For each DI module member
    #    function captured in step 1, classify it independently using the
    #    same-module candidate set. A member whose return / parameter type
    #    refers to a top-level candidate in the same module can flip to
    #    ``internal`` alongside that candidate; otherwise the row is
    #    suppressed (it would only add noise to the report).
    _MEMBER_FINDING_KIND = "di_member"
    for module, member_records in di_members_by_module.items():
        if not member_records:
            continue
        same_module_candidates: dict[str, str] = {}
        for finding in classified.get(module, []):
            if finding.classification in ("internalize_candidate", "blocked"):
                same_module_candidates[finding.simple_name] = finding.classification
        for member, package, rel_path, _ in member_records:
            referenced_types = _member_referenced_types(member.header)
            matched = [t for t in referenced_types if t in same_module_candidates]
            if not matched:
                continue
            display_name = f"{member.holder_class}.{member.member_name}()"
            evidence = (
                f"DI member of {member.holder_class}; "
                f"return/param type(s) {', '.join(sorted(matched))} are candidate(s) "
                "in this module — flippable alongside the parent type"
            )
            classified.setdefault(module, []).append(
                VisibilityFinding(
                    module=module,
                    package=package,
                    simple_name=display_name,
                    kind=_MEMBER_FINDING_KIND,
                    file_path=rel_path,
                    line=member.line,
                    classification="internalize_candidate",
                    evidence=evidence,
                    di_markers=member.annotations,
                    consumer_modules=(),
                    holder_chain=(),
                    member_of=member.holder_class,
                )
            )

    # 4. Sticky-public rule pack (Proposal A4). Annotation processors
    #    (Room, Moshi, Hilt, Dagger) generate stubs that reference the
    #    annotated class and / or its field types by name; flipping those
    #    types to ``internal`` makes the generated code fail to compile.
    #    The pack runs LAST so it overrides any prior classification —
    #    sticky evidence is the strongest signal we emit, stronger than
    #    ``blocked``, ``di_required``, or ``internalize_candidate``.
    from . import sticky_rules as _sticky_rules

    rules_to_apply = (
        _sticky_rules.DEFAULT_RULES if sticky_rules is None else tuple(sticky_rules)
    )
    if rules_to_apply:
        matches = _sticky_rules.apply_rules(repo_root, classified, rules_to_apply)
        if matches:
            classified = _apply_sticky_matches(classified, matches)

    # 5. Confidence stratification (Proposal C12). Walk every classified
    #    finding once more and assign ``confidence_bucket`` to candidate
    #    rows. Rows whose classification is not ``internalize_candidate``
    #    or ``blocked`` keep the default ``None`` — they are not flip
    #    candidates and the report renders them outside the bucket
    #    summary. Bucket assignment is purely a function of the existing
    #    finding fields (``classification``, ``holder_chain``,
    #    ``consumer_modules``, ``module``); no extra repo scan needed.
    classified = _assign_confidence_buckets(classified)
    return classified


def _assign_confidence_buckets(
    classified: dict[str, list[VisibilityFinding]],
) -> dict[str, list[VisibilityFinding]]:
    """Populate ``confidence_bucket`` on every candidate finding.

    Bucket rules:

    - ``internalize_candidate`` + empty ``holder_chain`` + no external
      consumer modules → ``ready_to_flip``.
    - ``blocked`` + every ``holder_chain`` edge declares ``module ==
      finding.module`` + no external consumer → ``needs_scope_expansion``.
    - Any other ``internalize_candidate`` / ``blocked`` row →
      ``needs_review``. This catches cross-module holder edges and the
      defensive case where a candidate somehow still carries a
      cross-module consumer (e.g. a future classifier that emits
      candidates with attached test consumers).
    """
    out: dict[str, list[VisibilityFinding]] = {}
    for module, findings in classified.items():
        rewritten: list[VisibilityFinding] = []
        for f in findings:
            if f.classification not in ("internalize_candidate", "blocked"):
                rewritten.append(f)
                continue
            bucket = _bucket_for(f)
            rewritten.append(
                VisibilityFinding(
                    module=f.module,
                    package=f.package,
                    simple_name=f.simple_name,
                    kind=f.kind,
                    file_path=f.file_path,
                    line=f.line,
                    classification=f.classification,
                    evidence=f.evidence,
                    di_markers=f.di_markers,
                    consumer_modules=f.consumer_modules,
                    holder_chain=f.holder_chain,
                    member_of=f.member_of,
                    confidence_bucket=bucket,
                )
            )
        out[module] = rewritten
    return out


def _bucket_for(finding: VisibilityFinding) -> str:
    """Return the confidence bucket name for a candidate-classified
    finding. See ``_assign_confidence_buckets`` for the rules.
    """
    external_consumers = tuple(
        c for c in finding.consumer_modules if c != finding.module
    )
    if finding.classification == "internalize_candidate":
        if not finding.holder_chain and not external_consumers:
            return "ready_to_flip"
        if finding.holder_chain and all(
            edge.module == finding.module for edge in finding.holder_chain
        ):
            return "needs_scope_expansion"
        return "needs_review"
    # blocked
    if not finding.holder_chain:
        # Defensive: a ``blocked`` row without a chain shouldn't happen,
        # but fall back to ``needs_review`` so we never silently mislabel.
        return "needs_review"
    all_intra = all(
        edge.module == finding.module for edge in finding.holder_chain
    )
    if all_intra and not external_consumers:
        return "needs_scope_expansion"
    return "needs_review"


def _member_referenced_types(header: str) -> list[str]:
    """Return the simple type names referenced by a DI member function's
    signature header. Reuses the signature-index splitter so the behaviour
    stays in sync with A1's holder-graph walker.
    """
    from . import signature_index as _sig

    found: list[str] = []
    seen: set[str] = set()
    params_match = _sig._PARAM_LIST_RE.search(header)
    if params_match:
        body = params_match.group("body")
        for _, type_name in _sig._iter_param_types(body, "_member"):
            if type_name not in seen:
                seen.add(type_name)
                found.append(type_name)
    ret_match = _sig._RETURN_TYPE_RE.search(header)
    if ret_match:
        for type_name in _sig._split_type_expression(ret_match.group("type")):
            if type_name not in seen:
                seen.add(type_name)
                found.append(type_name)
    return found


def _apply_sticky_matches(
    classified: dict[str, list[VisibilityFinding]],
    matches: "dict[str, list]",
) -> dict[str, list[VisibilityFinding]]:
    """Rewrite ``classified`` so every declaration that has at least one
    sticky-rule match is re-classified as ``keep_public_sticky``. The
    evidence string lists the rule origins in the order they fired,
    deduplicated."""
    out: dict[str, list[VisibilityFinding]] = {}
    for module, findings in classified.items():
        new_findings: list[VisibilityFinding] = []
        for f in findings:
            key = f"{f.module}#{f.package}.{f.simple_name}"
            decl_matches = matches.get(key, [])
            if not decl_matches:
                new_findings.append(f)
                continue
            seen_origins: set[str] = set()
            ordered_origins: list[str] = []
            for m in decl_matches:
                if m.origin in seen_origins:
                    continue
                seen_origins.add(m.origin)
                ordered_origins.append(m.origin)
            evidence = "sticky-public rule: " + ", ".join(ordered_origins)
            new_findings.append(
                VisibilityFinding(
                    module=f.module,
                    package=f.package,
                    simple_name=f.simple_name,
                    kind=f.kind,
                    file_path=f.file_path,
                    line=f.line,
                    classification="keep_public_sticky",
                    evidence=evidence,
                    di_markers=f.di_markers,
                    consumer_modules=f.consumer_modules,
                    holder_chain=f.holder_chain,
                    member_of=f.member_of,
                )
            )
        out[module] = new_findings
    return out


def _attribute_consumers(
    file_paths: set[str], modules: Iterable[str], repo_root: Path
) -> set[str]:
    out: set[str] = set()
    for fp in file_paths:
        module = _module_for_file(fp, modules, repo_root)
        if module is not None:
            out.add(module)
    return out


def _format_blocked_evidence(
    all_edges: list[HolderEdge],
    chain: tuple[HolderEdge, ...],
) -> str:
    """Render the evidence string for a ``blocked`` candidate.

    The string lists the (truncated) holder chain inline so the report
    rows stay readable. Truncation depth is decided by the caller; we
    add a "(+N more)" tail when ``all_edges`` is longer than ``chain``.
    """
    rendered = [f"{edge.module} {edge.member}" for edge in chain]
    remaining = max(0, len(all_edges) - len(chain))
    suffix = f" (+{remaining} more)" if remaining else ""
    return (
        "0 imports, but held by: "
        + ", ".join(rendered)
        + suffix
    )


def _classify(
    *,
    di_markers: tuple[str, ...],
    direct_count: int,
    test_direct_count: int,
    star_count: int,
    consumer_modules: set[str],
    test_consumer_modules: set[str],
) -> tuple[str, str]:
    """Return ``(classification, evidence)``. Priority order: ``di_required``
    > ``star_import_uncertain`` > ``test_only_consumer`` >
    ``internalize_candidate`` > ``keep_public_contract``.

    DI cross-check (Proposal B7). When a declaration carries one or more DI
    markers, the framework's annotation processor only needs to see it
    inside the declaring module. If no source file OUTSIDE the declaring
    module references the symbol — neither in production code nor in
    test sources — flipping it to ``internal`` is safe as long as its
    DI registration is internalized alongside. We downgrade the row
    from ``di_required`` to ``internalize_candidate`` and surface the
    original DI marker(s) on the evidence string so reviewers see why
    it was flagged DI in the first place. A1's holder-graph check
    (further down the pipeline in :func:`run`) can still re-promote
    the row to ``blocked`` if another public declaration mentions the
    type on its signature.
    """
    if di_markers:
        if direct_count == 0 and test_direct_count == 0 and star_count == 0:
            return (
                "internalize_candidate",
                f"DI annotation {', '.join(di_markers)}; "
                "no cross-module reference — flippable alongside its DI registration",
            )
        return (
            "di_required",
            f"DI markers: {', '.join(di_markers)}",
        )
    if star_count > 0 and direct_count == 0 and test_direct_count == 0:
        return (
            "star_import_uncertain",
            f"{star_count} star-import(s) cover the declaring package; "
            "specific symbol usage unknown",
        )
    if direct_count == 0 and test_direct_count > 0:
        consumers = sorted(test_consumer_modules) or ["unknown test module(s)"]
        return (
            "test_only_consumer",
            f"{test_direct_count} test import(s) from {len(test_consumer_modules)} module(s): "
            f"{', '.join(consumers[:5])}"
            + (" …" if len(consumers) > 5 else ""),
        )
    if direct_count == 0 and test_direct_count == 0 and star_count == 0:
        return (
            "internalize_candidate",
            "0 imports across repo",
        )
    consumers = sorted(consumer_modules)
    return (
        "keep_public_contract",
        f"{direct_count} import(s) from {len(consumer_modules)} module(s): "
        f"{', '.join(consumers[:5])}"
        + (" …" if len(consumers) > 5 else ""),
    )
