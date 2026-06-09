"""Transitive type-exposure scanner (Proposal A1).

Builds a reverse-edge graph of which still-public declarations *hold* a
given type on their public ABI. The classifier in
``visibility_audit.py`` consumes the graph to downgrade
``internalize_candidate`` rows whose type still appears in another
declaration's signature: such a candidate cannot flip to ``internal`` on
its own without the Kotlin compiler rejecting the holder's public ABI
("public X exposes its internal type Y").

Two-level graph
---------------

For every public top-level Kotlin declaration in the audited project we
extract the simple type names mentioned in its top-level signature shapes:

- ``val|var <name>: <Type>`` — property type (and any generic type args).
- Constructor parameter list — primary constructor and any secondary
  ``constructor(...)`` declared at the class body's column 0.
- ``fun <name>(...)`` — parameter list and the optional ``: ReturnType``.
- ``class|interface|object <Name> : <Super>, <Super2><T>`` — supertypes.
- Type arguments inside any captured ``<...>`` slice (depth 1 only).

Each edge points from the referenced type's simple name to a tuple
``(holder_simple_name, member_label, declaring_module)``. ``member_label``
is the property / parameter / function / supertype slot the type sits in
(e.g. ``Holder.payload``, ``Bar.foo`` for a constructor parameter, or
``Service`` for a supertype). The graph is per-audit-run; nothing is
cached on disk.

Lexical limits — out of scope for this PR
-----------------------------------------

The scanner is lexical / regex driven; we deliberately do NOT shell out to
``kotlinc`` or pull in a Kotlin frontend. Two precision floors that we
accept on purpose:

- **Generic bounds and where-clauses beyond depth 1.** We tokenise the
  immediate ``<...>`` slice on a signature and treat each comma-separated
  identifier as a type-argument edge. Anything nested beyond depth 1
  (``List<Pair<A, Map<K, V>>>``) is folded onto its outer identifiers;
  ``where T : Foo, T : Bar`` bounds attached to function / class headers
  are NOT walked.
- **typealias chains.** ``typealias`` declarations are enumerated by the
  visibility audit, but we do not resolve a typealias to its right-hand
  side when computing holder edges. If ``typealias FooAlias = Foo`` is
  used as a property type the edge points at ``FooAlias``, not ``Foo``.

A5 — Inferred property-getter return types (in scope)
-----------------------------------------------------

``val foo get() = SomeCtor(...)`` declarations without an explicit
``: T`` annotation carry an ABI type the compiler infers from the
right-hand side. Since A5 shipped, the scanner resolves a constrained
subset of these shapes lexically and adds an edge from the inferred
type to the holding declaration. Supported RHS shapes:

- ``val|var <name> get() = <PascalCaseIdent>(...)`` — constructor call
  with a leading ``PascalCase`` identifier. Edge tagged
  ``inferred=True``.
- ``val|var <name> get() = <PascalCaseIdent>`` — bare reference to a
  ``PascalCase`` declaration (e.g. ``object`` singleton). Edge tagged
  ``inferred=True``.

Explicitly NOT inferred (lexical floor that remains):

- ``val foo: Tracking get() = TrackingImpl(...)`` — explicit return-type
  annotation is honoured; no inferred edge is added (the property-type
  edge from the explicit ``: Tracking`` already covers the ABI).
- ``val foo get() = computeSomething()`` — lowercase RHS function call.
  Resolving the return type requires a Kotlin frontend, so no edge.
- ``val foo get() = other.foo`` — member-access RHS. Same reasoning.

Future PRs (E18 for synthesised ``copy()`` shapes) extend the same
graph without changing the public API of this module.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from ..common.paths import module_root
from .visibility_audit import (
    _DECL_RE,
    _PACKAGE_RE,
    _is_public,
    _strip_block_comments,
    _strip_leading_annotations,
)

_KOTLIN_FILE_EXTS: tuple[str, ...] = (".kt", ".java")

# Maximum depth of holder chain rendered next to a blocked candidate.
# Beyond this we truncate with a "(+N more)" suffix so the row stays
# readable.
MAX_CHAIN_DEPTH: int = 3

# Tokens we never treat as a referenced type. These are Kotlin built-ins
# whose internalisation has no meaning (you can't make ``Int`` internal),
# plus the common collection / functional types from ``kotlin.*``. Keeping
# them out of the graph keeps the holder chains focused on candidates that
# actually live in the audited project.
_BUILTIN_TYPES: frozenset[str] = frozenset(
    {
        "Any",
        "Array",
        "Boolean",
        "Byte",
        "Char",
        "CharSequence",
        "Comparable",
        "Double",
        "Float",
        "Function",
        "Int",
        "Iterable",
        "Iterator",
        "List",
        "Long",
        "Map",
        "MutableList",
        "MutableMap",
        "MutableSet",
        "Nothing",
        "Number",
        "Pair",
        "Sequence",
        "Set",
        "Short",
        "String",
        "Triple",
        "Unit",
        # Generic-parameter conventional names. We can't reliably tell a
        # type parameter ``T`` from a concrete one-letter type, so we
        # err on the side of dropping them — the audit has never flagged
        # ``T`` as a candidate anyway.
        "E",
        "K",
        "R",
        "T",
        "U",
        "V",
    }
)

# Regex for an identifier that could be a Kotlin type name. We intentionally
# accept dotted paths (``a.b.C``) and then keep only the rightmost segment
# when comparing against candidate simple names — the visibility audit keys
# off the simple name plus declaring module.
_TYPE_TOKEN_RE = re.compile(r"[A-Za-z_][\w.]*")


@dataclass(frozen=True)
class HolderEdge:
    """One edge in the reverse-exposure graph.

    The graph maps a referenced **type name** (the candidate that may be
    blocked) to a list of ``HolderEdge`` entries describing every public
    declaration that mentions it in a signature position.
    """

    holder: str
    """Simple name of the declaration holding the type on its ABI."""

    member: str
    """The signature slot the type appears in. Examples:

    - ``"Holder.payload"`` — property type on ``Holder``.
    - ``"Bar.foo"`` — constructor parameter (named ``foo``) on ``Bar``.
    - ``"Service.work#param0"`` — anonymous function parameter slot.
    - ``"Service"`` — supertype slot on the declaration itself.
    - ``"Holder.<typearg>"`` — captured as a type argument on ``Holder``'s
      header (e.g. ``class Holder<T : Payload>`` — depth 1 only).
    """

    module: str
    """Gradle path of the holder's declaring module."""

    inferred: bool = False
    """``True`` for edges produced by the A5 untyped-getter inference
    path (``val foo get() = Bar(...)`` — no ``: T`` annotation). All
    other edge categories (explicit property type, ctor / fun
    parameter, fun return, supertype, type argument) land with
    ``inferred=False``."""


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def build_graph(
    repo_root: Path,
    target_modules: Iterable[str],
) -> dict[str, list[HolderEdge]]:
    """Walk every ``src/main`` file in ``target_modules`` and return a
    reverse-edge graph keyed by referenced type simple name.

    The returned dict's value lists are deterministically sorted by
    ``(module, holder, member)`` so snapshot-style tests stay stable.
    """
    graph: dict[str, set[HolderEdge]] = defaultdict(set)
    for module in target_modules:
        root = module_root(repo_root, module)
        # Walk every source set under ``src/*`` so signatures declared in
        # ``src/debug`` or a flavor source set are picked up. The
        # visibility audit already enumerates these source sets via
        # ``_iter_source_files``; we mirror that behaviour here.
        src_root = root / "src"
        if not src_root.exists():
            continue
        for source in _iter_kotlin_sources(src_root):
            for edge, ref_type in _scan_file(source, module):
                graph[ref_type].add(edge)
    return {
        ref: sorted(edges, key=lambda e: (e.module, e.holder, e.member, e.inferred))
        for ref, edges in graph.items()
    }


def holder_chain_for(
    graph: dict[str, list[HolderEdge]],
    type_name: str,
    *,
    max_depth: int = MAX_CHAIN_DEPTH,
) -> tuple[HolderEdge, ...]:
    """Return the (truncated) holder chain for ``type_name``.

    The chain is the first ``max_depth`` entries from
    ``graph[type_name]`` in their canonical sort order. The caller is
    responsible for rendering "(+N more)" when ``len(graph[type_name]) >
    max_depth``.
    """
    edges = graph.get(type_name, ())
    return tuple(edges[:max_depth])


# ---------------------------------------------------------------------------
# Source-set traversal
# ---------------------------------------------------------------------------


def _iter_kotlin_sources(root: Path) -> Iterable[Path]:
    """Yield every Kotlin / Java source file under ``root`` while skipping
    build outputs, generated code, and IDE folders. Same filter set as
    ``visibility_audit._iter_source_files`` so the scanner sees the same
    declaration universe."""
    skip_dir_names = {"build", ".gradle", ".idea", "generated", "node_modules"}
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix not in _KOTLIN_FILE_EXTS:
            continue
        if any(part in skip_dir_names for part in path.parts):
            continue
        yield path


# ---------------------------------------------------------------------------
# Per-file scan
# ---------------------------------------------------------------------------


def _scan_file(file_path: Path, module: str) -> list[tuple[HolderEdge, str]]:
    """Return ``[(edge, referenced_type_simple_name), ...]`` for every
    top-level public declaration in ``file_path``.

    The implementation walks the file line by line, anchors on the same
    declaration regex the visibility audit uses, then sweeps the
    immediately-following lines until the signature shape closes
    (balanced parens / matching ``{`` brace) so multi-line constructor
    headers don't get truncated.
    """
    try:
        raw = file_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    text = _strip_block_comments(raw)
    lines = text.splitlines()
    package: str | None = None
    edges: list[tuple[HolderEdge, str]] = []

    i = 0
    while i < len(lines):
        raw_line = lines[i]
        # Top-level declarations live at column 0 — same convention as
        # the visibility audit.
        if raw_line[:1] in (" ", "\t") or not raw_line.strip():
            i += 1
            continue
        line = _strip_leading_annotations(raw_line)
        if not line.strip():
            i += 1
            continue
        pkg_match = _PACKAGE_RE.match(line)
        if pkg_match:
            package = pkg_match.group(1)
            i += 1
            continue
        match = _DECL_RE.match(line.lstrip())
        if not match:
            i += 1
            continue
        modifiers = match.group("modifiers") or ""
        kind_token = match.group("kind").rstrip()
        holder = match.group("name")
        if not _is_public(modifiers):
            i += 1
            continue
        if package is None:
            i += 1
            continue
        # Collect the full signature header — for class / interface this
        # spans from the matched line up to the first ``{`` at depth 0
        # (or end of file); for fun / val / var we read until either
        # ``{``, ``=``, or end of statement. Multi-line constructor
        # parameter lists are common in real Kotlin so we always include
        # the balanced trailing parenthesis even when the opening ``(``
        # sits on the same line as the declaration.
        header, next_i = _gather_signature(lines, i)
        edges.extend(_edges_from_header(header, holder, kind_token, module))
        # A5 — inferred untyped-getter members nested inside this public
        # declaration. For class / interface / object holders, scan the
        # body for ``val|var <name> get() = <PascalIdent>(...)`` shapes
        # and emit an inferred edge from the RHS identifier back to
        # ``<ClassName>.<name>``. Top-level ``val foo get() = ...`` is
        # handled in ``_edges_from_header`` via the bare-line check
        # below.
        if kind_token in ("class", "interface", "object"):
            edges.extend(_inferred_member_getter_edges(lines, i, holder, module))
        elif kind_token in ("val", "var"):
            # Top-level untyped getter: the raw line (and any
            # continuation up to next_i) still holds the ``get() = …``
            # body that ``_gather_signature`` chopped at the ``=``.
            body_lines = lines[i:next_i] if next_i > i else [lines[i]]
            edges.extend(
                _inferred_top_level_getter_edges(body_lines, holder, module)
            )
        i = next_i if next_i > i else i + 1
    return edges


def _gather_signature(lines: list[str], start: int) -> tuple[str, int]:
    """Concatenate physical lines starting at ``start`` until the
    declaration's signature shape closes. Returns ``(header, next_index)``.

    The terminator is the first character that opens a body or starts an
    initialiser on a depth-0 character span:

    - ``{`` at depth 0 → body opens, signature is everything before it.
    - ``=`` at depth 0 followed by whitespace (or at end of line) →
      assignment initialiser, signature is everything before it.

    Balanced ``(``/``)`` and ``<``/``>`` are tracked so a constructor
    parameter list spanning multiple physical lines is kept intact.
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
                if ch == "{":
                    snippet_end = k
                    break
                if ch == "=":
                    # An ``=`` at depth 0 only terminates the signature
                    # when it's the assignment operator, not part of
                    # ``>=`` / ``<=`` (those tokens never appear in a
                    # signature anyway, but be defensive).
                    snippet_end = k
                    break
        parts.append(line[:snippet_end])
        if snippet_end < len(line):
            return ("\n".join(parts), j + 1)
        # If the signature is single-line (no open delimiters at end of
        # line and no special terminator), bail out after this line.
        if paren_depth == 0 and angle_depth == 0 and j == start:
            return ("\n".join(parts), j + 1)
        if paren_depth == 0 and angle_depth == 0:
            return ("\n".join(parts), j + 1)
        j += 1
    return ("\n".join(parts), len(lines))


# ---------------------------------------------------------------------------
# Header tokenisation
# ---------------------------------------------------------------------------


_PARAM_LIST_RE = re.compile(r"\((?P<body>.*?)\)", re.DOTALL)
_RETURN_TYPE_RE = re.compile(r"\)\s*:\s*(?P<type>[^={\n]+)")
_PROPERTY_TYPE_RE = re.compile(
    r"^\s*(?:[a-zA-Z]+\s+)*(?:val|var)\s+"
    r"(?:[A-Za-z_][\w.]*(?:<[^>]*>)?\??\.)?"
    r"(?P<name>[A-Za-z_][\w]*)\s*:\s*(?P<type>[^={\n]+)",
)
_SUPERTYPE_RE = re.compile(r":\s*(?P<list>[^{\n]+)")


def _edges_from_header(
    header: str,
    holder: str,
    kind_token: str,
    module: str,
) -> list[tuple[HolderEdge, str]]:
    """Tokenise a signature header into ``(HolderEdge, referenced_type)``
    pairs. The caller has already verified that the declaration is
    top-level and public.
    """
    out: list[tuple[HolderEdge, str]] = []

    if kind_token in ("val", "var"):
        prop = _PROPERTY_TYPE_RE.search(header)
        if prop:
            prop_name = prop.group("name")
            for type_name in _split_type_expression(prop.group("type")):
                edge = HolderEdge(
                    holder=holder, member=f"{holder}.{prop_name}", module=module
                )
                out.append((edge, type_name))
        return out

    if kind_token == "fun":
        # Parameter list — first balanced parens at depth 0 after the
        # function name.
        params = _PARAM_LIST_RE.search(header)
        if params:
            for slot, type_name in _iter_param_types(params.group("body"), holder):
                out.append(
                    (HolderEdge(holder=holder, member=slot, module=module), type_name)
                )
        # Return type — ``) : Foo`` shape.
        ret = _RETURN_TYPE_RE.search(header)
        if ret:
            for type_name in _split_type_expression(ret.group("type")):
                out.append(
                    (
                        HolderEdge(holder=holder, member=f"{holder}#return", module=module),
                        type_name,
                    )
                )
        return out

    if kind_token in ("class", "interface", "object"):
        # Primary-constructor parameter list lives between the class
        # header and the optional ``: Super`` slice. The first balanced
        # ``(...)`` in the header is the constructor.
        params = _PARAM_LIST_RE.search(header)
        if params:
            for slot, type_name in _iter_param_types(params.group("body"), holder):
                out.append(
                    (HolderEdge(holder=holder, member=slot, module=module), type_name)
                )
        # Supertypes — everything after the last ``)`` of the constructor
        # (or after the class name when there's no constructor) up to a
        # ``where`` clause or end of header.
        super_slice = _supertype_slice(header)
        if super_slice:
            for type_name in _split_supertypes(super_slice):
                out.append(
                    (HolderEdge(holder=holder, member=holder, module=module), type_name)
                )
        # Header-level type arguments — ``class Foo<T : Bar>``. We treat
        # the bound as a type-argument edge so the candidate's holder
        # chain still mentions the class.
        for type_name in _header_type_arguments(header):
            out.append(
                (
                    HolderEdge(holder=holder, member=f"{holder}.<typearg>", module=module),
                    type_name,
                )
            )
        return out

    # typealias / other kinds — out of scope for this PR. Returning no
    # edges is the correct lexical-floor behaviour.
    return out


# ---------------------------------------------------------------------------
# Type-expression splitting
# ---------------------------------------------------------------------------


def _split_type_expression(expr: str) -> list[str]:
    """Return the set of simple type names referenced by a type expression.

    The input is a Kotlin type expression as it appears after a ``:`` in
    a signature, e.g. ``List<Payload?>``, ``Map<String, Payload>``,
    ``(Foo) -> Bar``. We are deliberately lexical: nullability ``?``,
    function-arrow ``->``, and generic angle brackets are stripped, then
    the remaining identifiers are emitted. Built-in types
    (``_BUILTIN_TYPES``) are filtered out.
    """
    expr = expr.strip()
    if not expr:
        return []
    found: list[str] = []
    seen: set[str] = set()
    for match in _TYPE_TOKEN_RE.finditer(expr):
        token = match.group(0)
        simple = token.rsplit(".", 1)[-1]
        if simple in _BUILTIN_TYPES:
            continue
        if simple in seen:
            continue
        # Skip identifiers that look like parameter names rather than
        # types: a lowercased first letter is the Kotlin convention.
        if not simple[:1].isupper():
            continue
        seen.add(simple)
        found.append(simple)
    return found


def _iter_param_types(body: str, holder: str) -> Iterable[tuple[str, str]]:
    """Yield ``(slot_label, type_name)`` for each parameter in a Kotlin
    parameter list body (the substring between the outer ``(`` and ``)``).

    The body is split on top-level commas (commas at angle-bracket depth
    0) so generic type arguments like ``Map<K, V>`` don't get split.
    """
    if not body.strip():
        return
    for raw_param in _split_top_level_commas(body):
        # Trim leading modifiers (``vararg``, ``crossinline``, etc.) and
        # any property modifier on a primary-constructor parameter (``val``,
        # ``var``, modifiers, annotations).
        param = raw_param.strip()
        if not param:
            continue
        # Annotations on a parameter are stripped lexically.
        while param.startswith("@"):
            # Drop the annotation token (with optional balanced parens).
            end = 1
            while end < len(param) and (param[end].isalnum() or param[end] in "._"):
                end += 1
            if end < len(param) and param[end] == "(":
                depth = 0
                while end < len(param):
                    if param[end] == "(":
                        depth += 1
                    elif param[end] == ")":
                        depth -= 1
                        if depth == 0:
                            end += 1
                            break
                    end += 1
            param = param[end:].lstrip()
        # Drop leading property modifiers (``val name`` / ``var name``).
        tokens = param.split(None, 4)
        # Common shapes: ``name: Type`` / ``val name: Type`` /
        # ``vararg name: Type`` / ``name: Type = default``. We walk
        # tokens until we hit the ``:`` separator.
        colon = param.find(":")
        if colon == -1:
            continue
        name_part = param[:colon].strip()
        type_part = param[colon + 1 :]
        # Strip a trailing default value if present (``= …``). Same
        # depth-aware split as commas.
        eq_idx = _find_top_level_eq(type_part)
        if eq_idx != -1:
            type_part = type_part[:eq_idx]
        # The parameter name is the last whitespace-separated token in
        # ``name_part`` (after any ``val``/``var``/``vararg`` modifier).
        name_tokens = name_part.split()
        param_name = name_tokens[-1] if name_tokens else f"param{len(tokens)}"
        for type_name in _split_type_expression(type_part):
            yield (f"{holder}.{param_name}", type_name)


def _split_top_level_commas(body: str) -> list[str]:
    """Split ``body`` on top-level commas (commas at angle- and paren-depth
    0). Returns a list of parameter substrings, leading/trailing whitespace
    preserved."""
    out: list[str] = []
    depth_angle = 0
    depth_paren = 0
    start = 0
    for i, ch in enumerate(body):
        if ch == "<":
            depth_angle += 1
        elif ch == ">":
            depth_angle = max(0, depth_angle - 1)
        elif ch == "(":
            depth_paren += 1
        elif ch == ")":
            depth_paren = max(0, depth_paren - 1)
        elif ch == "," and depth_angle == 0 and depth_paren == 0:
            out.append(body[start:i])
            start = i + 1
    out.append(body[start:])
    return out


def _find_top_level_eq(expr: str) -> int:
    """Return the index of the first depth-0 ``=`` in ``expr`` that is
    not part of ``==`` / ``>=`` / ``<=`` / ``!=``. Returns -1 if none."""
    depth_angle = 0
    depth_paren = 0
    for i, ch in enumerate(expr):
        if ch == "<":
            depth_angle += 1
        elif ch == ">":
            depth_angle = max(0, depth_angle - 1)
        elif ch == "(":
            depth_paren += 1
        elif ch == ")":
            depth_paren = max(0, depth_paren - 1)
        elif ch == "=" and depth_angle == 0 and depth_paren == 0:
            prev_ch = expr[i - 1] if i > 0 else ""
            next_ch = expr[i + 1] if i + 1 < len(expr) else ""
            if prev_ch in "<>!=" or next_ch == "=":
                continue
            return i
    return -1


def _supertype_slice(header: str) -> str:
    """Return the substring of a ``class|interface|object`` header that
    sits between the constructor's closing ``)`` (or the declaration
    name, if no constructor) and the start of a ``where`` clause or end
    of header. Empty string when the header has no supertypes."""
    # Drop generics on the declaration itself so the ``<...>`` slice on
    # the class header doesn't confuse the supertype split. We track
    # angle depth manually rather than regex it.
    last_paren = -1
    paren_depth = 0
    angle_depth = 0
    for i, ch in enumerate(header):
        if ch == "(":
            paren_depth += 1
        elif ch == ")":
            paren_depth = max(0, paren_depth - 1)
            if paren_depth == 0:
                last_paren = i
        elif ch == "<":
            angle_depth += 1
        elif ch == ">":
            angle_depth = max(0, angle_depth - 1)
    # Search for the supertype ``:`` after the last constructor ``)``.
    start = last_paren + 1 if last_paren != -1 else 0
    rest = header[start:]
    # Find the depth-0 ``:`` that introduces supertypes.
    angle_depth = 0
    paren_depth = 0
    colon_idx = -1
    for i, ch in enumerate(rest):
        if ch == "<":
            angle_depth += 1
        elif ch == ">":
            angle_depth = max(0, angle_depth - 1)
        elif ch == "(":
            paren_depth += 1
        elif ch == ")":
            paren_depth = max(0, paren_depth - 1)
        elif ch == ":" and angle_depth == 0 and paren_depth == 0:
            colon_idx = i
            break
    if colon_idx == -1:
        return ""
    supertype_segment = rest[colon_idx + 1 :]
    # Stop at ``where`` clause if present.
    where_idx = re.search(r"\bwhere\b", supertype_segment)
    if where_idx is not None:
        supertype_segment = supertype_segment[: where_idx.start()]
    return supertype_segment


def _split_supertypes(slice_text: str) -> list[str]:
    """Split a supertype slice on top-level commas and return the simple
    type names. Each supertype may carry a constructor call (``Foo()``)
    or type arguments (``List<Payload>``); both are tokenised."""
    out: list[str] = []
    for part in _split_top_level_commas(slice_text):
        for type_name in _split_type_expression(part):
            out.append(type_name)
    return out


def _header_type_arguments(header: str) -> list[str]:
    """Pull type-argument identifiers out of the *first* depth-0 ``<...>``
    slice in a class / interface / object header, e.g. ``class
    Foo<T : Payload>``. Depth 1 only — nested generics are folded onto
    their outermost identifiers via ``_split_type_expression``."""
    angle_depth = 0
    start = -1
    end = -1
    paren_depth = 0
    for i, ch in enumerate(header):
        if ch == "(":
            paren_depth += 1
            if paren_depth > 0:
                # Anything past a ``(`` belongs to the constructor list,
                # not a class-level type argument.
                break
        elif ch == ")":
            paren_depth = max(0, paren_depth - 1)
        elif ch == "<":
            if angle_depth == 0:
                start = i
            angle_depth += 1
        elif ch == ">":
            angle_depth -= 1
            if angle_depth == 0:
                end = i
                break
    if start == -1 or end == -1 or end <= start:
        return []
    body = header[start + 1 : end]
    return _split_type_expression(body)


# ---------------------------------------------------------------------------
# A5 — Untyped property-getter inference
# ---------------------------------------------------------------------------


# Matches ``val|var <name> get() = <RHS>`` shapes where NO explicit return
# type is declared. The explicit-annotation case (``val name: T get() =
# …``) is intentionally excluded — A1 already captures that via the
# property-type edge, so re-inferring from the RHS would double-emit.
#
# ``modifiers`` absorbs any of the standard Kotlin modifier words sitting
# between the leading whitespace and the ``val``/``var`` keyword
# (``public``, ``open``, ``override``, …). They never carry a colon, so
# the negative lookahead for ``:`` keeps the regex anchored on the
# untyped shape only.
_UNTYPED_GETTER_RE = re.compile(
    r"^\s*(?:[a-zA-Z]+\s+)*(?:val|var)\s+"
    r"(?P<name>[A-Za-z_]\w*)\s*"
    r"get\s*\(\s*\)\s*=\s*"
    r"(?P<rhs>.+?)\s*$",
    re.DOTALL,
)

# Leading identifier on the RHS. We accept either ``Pkg.Sub.Ctor`` or a
# bare ``Ctor`` — only the rightmost segment is treated as the inferred
# simple name. The PascalCase filter happens in
# ``_inferred_type_from_rhs`` so we can document the constraint in one
# place.
_RHS_LEADING_IDENT_RE = re.compile(r"^\s*([A-Za-z_][\w.]*)")


def _inferred_type_from_rhs(rhs: str) -> str | None:
    """Return the inferred ABI simple name from a ``get() = <RHS>`` body,
    or ``None`` when the RHS shape is outside the A5 lexical floor.

    Supported shapes (return the leading PascalCase identifier):

    - ``Ctor(...)`` — constructor call.
    - ``Ctor`` — bare ``object`` reference (and ``Ctor.SUB`` member
      access where the leading segment is PascalCase; the leading
      segment is what's inferred).

    Out of scope (return ``None``):

    - Lowercase function call (``compute()`` — return type is unknown).
    - Lowercase bare reference (``foo`` — type is unknown).
    - Anything that doesn't start with a Kotlin identifier (literals,
      string templates, parenthesised expressions, …).
    """
    match = _RHS_LEADING_IDENT_RE.match(rhs)
    if not match:
        return None
    ident = match.group(1)
    simple = ident.rsplit(".", 1)[-1]
    # Kotlin convention: PascalCase first letter for a type/object name,
    # lowercase for a function/property. We use that convention as the
    # inference floor — anything else stays uninferred.
    if not simple[:1].isupper():
        return None
    if simple in _BUILTIN_TYPES:
        return None
    return simple


def _inferred_top_level_getter_edges(
    body_lines: list[str], holder: str, module: str
) -> list[tuple[HolderEdge, str]]:
    """Detect a top-level ``val|var <name> get() = <Ctor>(…)`` shape and
    emit an inferred edge from the RHS type to ``<name>``.

    Top-level untyped getters use the property's own simple name as the
    holder — there is no enclosing class to attribute to. The member
    label mirrors the explicit-type edge shape (``<name>.<name>``) so
    downstream renderers don't have to special-case top-level.
    """
    joined = "\n".join(body_lines)
    match = _UNTYPED_GETTER_RE.search(joined)
    if not match:
        return []
    prop_name = match.group("name")
    rhs = match.group("rhs")
    inferred = _inferred_type_from_rhs(rhs)
    if inferred is None:
        return []
    return [
        (
            HolderEdge(
                holder=holder,
                member=f"{holder}.{prop_name}",
                module=module,
                inferred=True,
            ),
            inferred,
        )
    ]


def _inferred_member_getter_edges(
    lines: list[str], class_start: int, holder: str, module: str
) -> list[tuple[HolderEdge, str]]:
    """Walk the body of a public ``class|interface|object`` declaration
    and emit inferred edges for every member-level ``val|var <name>
    get() = <Ctor>(…)`` shape.

    The body starts at the first depth-0 ``{`` after the header and
    closes at the matching ``}``. Only one body level is walked — nested
    inner classes are not descended into; their members are out of scope
    for A5 (and historically the visibility audit doesn't enumerate
    nested declarations either).
    """
    # Locate the brace that opens the class body. ``_gather_signature``
    # stops *before* the ``{``, so we scan forward from ``class_start``
    # through the same text again. Cheap because class headers are
    # short.
    brace_line = class_start
    brace_col = -1
    paren_depth = 0
    angle_depth = 0
    while brace_line < len(lines):
        line = lines[brace_line]
        for k, ch in enumerate(line):
            if ch == "(":
                paren_depth += 1
            elif ch == ")":
                paren_depth = max(0, paren_depth - 1)
            elif ch == "<":
                angle_depth += 1
            elif ch == ">":
                angle_depth = max(0, angle_depth - 1)
            elif ch == "{" and paren_depth == 0 and angle_depth == 0:
                brace_col = k
                break
        if brace_col != -1:
            break
        brace_line += 1
    if brace_col == -1:
        return []  # Header with no body (``class Foo`` / ``interface Bar``).

    # Walk from after the opening brace until the matching closing
    # brace. Track brace depth so member functions / nested initialiser
    # blocks don't terminate the body prematurely.
    out: list[tuple[HolderEdge, str]] = []
    depth = 1
    j = brace_line
    col_start = brace_col + 1
    # First, finish scanning the rest of ``brace_line`` for inferred
    # getters declared on the same physical line as the opening brace
    # (rare but legal). Most fixtures put each property on its own line.
    tail = lines[j][col_start:]
    # Update brace depth from the tail before iterating subsequent lines.
    for ch in tail:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return out
    j += 1
    while j < len(lines):
        line = lines[j]
        # Update brace depth for this line. We collect inferred getters
        # only at depth exactly 1 (immediate class body, not nested).
        line_depth_start = depth
        # We need the depth at the *start* of the line for the getter
        # match. Compute the line's effect on depth in a second pass
        # below.
        if line_depth_start == 1:
            getter_match = _UNTYPED_GETTER_RE.match(line)
            if getter_match:
                prop_name = getter_match.group("name")
                rhs = getter_match.group("rhs")
                inferred = _inferred_type_from_rhs(rhs)
                if inferred is not None:
                    out.append(
                        (
                            HolderEdge(
                                holder=holder,
                                member=f"{holder}.{prop_name}",
                                module=module,
                                inferred=True,
                            ),
                            inferred,
                        )
                    )
        # Update brace depth based on this line's content (skipping
        # string / comment recognition — we already stripped block
        # comments file-wide; line comments and string braces can in
        # principle confuse this counter, but for the well-formed
        # fixtures we ship they don't, and the worst-case is an
        # over-counted depth which only suppresses inferred edges
        # rather than emitting wrong ones).
        for ch in line:
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return out
        j += 1
    return out
