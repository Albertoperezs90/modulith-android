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
from pathlib import Path
from typing import Iterable

from ..common.paths import module_root
from ..core.model import HolderEdge, VisibilityFinding

# Source-set markers that flip a reference into "test-only" territory.
_TEST_SOURCE_MARKERS: tuple[str, ...] = (
    "/src/test/",
    "/src/sharedTest/",
    "/src/androidTest/",
    "/testFixtures/",
    "/src/testFixtures/",
)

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

    Files that live inside a target module's own ``src/main`` are NOT included
    as consumers — a class importing itself is not external usage. Test-source
    files from the declaring module ARE included as test consumers (used to
    detect test-only declarations).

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

    skip_main_prefixes = {
        str(module_root(repo_root, m) / "src" / "main") for m in modules_to_skip_imports_from
    }

    for source in _iter_source_files(repo_root):
        path_str = str(source)
        # Skip the declaring modules' own main sources entirely.
        if any(path_str.startswith(prefix) for prefix in skip_main_prefixes):
            continue
        is_test = any(marker in path_str for marker in _TEST_SOURCE_MARKERS)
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
) -> dict[str, list[VisibilityFinding]]:
    """Audit ``target_modules`` and return per-module findings.

    ``all_modules`` is used to attribute consumer file paths back to Gradle
    module paths in the evidence string. When None, consumer attribution
    falls back to the target-module list and produces less informative
    evidence — pass the full list from ``discover_modules`` in production.

    ``root_package`` is the Java/Kotlin root package that scopes the import
    scan. An empty string raises ``ValueError`` from ``_build_import_index``.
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

    # 1. Enumerate declarations per target module.
    findings_by_module: dict[str, list[VisibilityFinding]] = {}
    for module in target_modules:
        root = module_root(repo_root, module)
        main = root / "src" / "main"
        if not main.exists():
            findings_by_module[module] = []
            continue
        module_findings: list[VisibilityFinding] = []
        for source in _iter_source_files(main):
            decls, _markers, _pkg = _enumerate_declarations(source, module, repo_root)
            module_findings.extend(decls)
        findings_by_module[module] = module_findings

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

    # Service-locator interface detector (Proposal B9). A public
    # interface whose property-member surface is 100% candidate-typed
    # AND that has at least one cross-module consumer is structurally
    # entangled: every blocked candidate it gates can only be flipped
    # once the interface is reshaped. We tag the interface
    # ``structural_blocker`` (additive — runs AFTER the A1 downgrade
    # pass and any sticky-public rules so sticky wins) and stamp each
    # blocked candidate with a back-pointer to the gating interface(s).
    classified = _apply_service_locator_detector(classified, repo_root, target_modules)
    return classified


def _apply_service_locator_detector(
    classified: dict[str, list[VisibilityFinding]],
    repo_root: Path,
    target_modules: tuple[str, ...],
) -> dict[str, list[VisibilityFinding]]:
    """Tag service-locator interfaces + back-pointer their gated
    candidates. See ``run`` for the policy summary.

    Threshold: 100% of an interface's property-member types are
    candidates AND the interface has ≥ 1 cross-module consumer. We
    intentionally do not require a minimum property count — a single
    property of candidate type already creates the entanglement the
    proposal calls out (Pattern 4 in the fixtures doc).
    """
    from . import signature_index

    # Index every finding by simple name + module so we can look up its
    # classification and module-locality cheaply.
    finding_index: dict[tuple[str, str], VisibilityFinding] = {}
    candidates_by_name: dict[str, list[VisibilityFinding]] = defaultdict(list)
    for findings in classified.values():
        for f in findings:
            finding_index[(f.simple_name, f.module)] = f
            # A "candidate" for B9 is anything currently in
            # internalize_candidate or blocked — i.e. a row whose ideal
            # verdict is "flip to internal" but may already be pinned by
            # A1. Sticky / DI / keep-public rows are NOT candidates.
            if f.classification in ("internalize_candidate", "blocked"):
                candidates_by_name[f.simple_name].append(f)

    surfaces = signature_index.collect_interface_surfaces(repo_root, target_modules)

    # Walk every interface surface and decide whether it qualifies as a
    # structural blocker. Collect (interface_finding, [gated candidate
    # findings]) pairs so we can apply both edits in a second pass and
    # keep the rebuilt finding list deterministic.
    interface_to_gated: dict[tuple[str, str], list[VisibilityFinding]] = {}
    candidate_back_pointers: dict[tuple[str, str], set[str]] = defaultdict(set)
    # Synthetic holder edges keyed by candidate (simple_name, module).
    # Used to downgrade ``internalize_candidate`` rows that A1 missed
    # because the holder lives inside an interface body (A1 only scans
    # top-level signatures).
    candidate_synthetic_edges: dict[tuple[str, str], list[HolderEdge]] = defaultdict(list)

    for surface in surfaces:
        iface_finding = finding_index.get((surface.holder, surface.module))
        if iface_finding is None:
            continue
        # Sticky / DI rules win. Only consider interfaces whose current
        # classification is one we are willing to override. ``blocked``
        # and ``internalize_candidate`` are not interface-shaped in
        # practice (an interface with zero consumers is rare); the
        # common case is ``keep_public_contract`` (cross-module
        # consumer exists). Sticky-public classifications introduced by
        # later proposals (A4 keep_public_sticky, etc.) are skipped
        # here so the stronger signal wins.
        if iface_finding.classification != "keep_public_contract":
            continue
        # Require at least one cross-module consumer (other than the
        # declaring module itself).
        cross_module_consumers = {
            m for m in iface_finding.consumer_modules if m != iface_finding.module
        }
        if not cross_module_consumers:
            continue
        gated: list[VisibilityFinding] = []
        gated_edge_records: list[tuple[VisibilityFinding, HolderEdge]] = []
        all_property_types_are_candidates = True
        for prop in surface.properties:
            prop_types = list(prop.types)
            # If the property has no referenced types (e.g. a builtin
            # type that got filtered out), the interface is NOT a pure
            # service locator. Reject.
            if not prop_types:
                all_property_types_are_candidates = False
                break
            for type_name in prop_types:
                matches = candidates_by_name.get(type_name, [])
                if not matches:
                    all_property_types_are_candidates = False
                    break
                for match in matches:
                    gated.append(match)
                    gated_edge_records.append(
                        (
                            match,
                            HolderEdge(
                                holder=surface.holder,
                                member=prop.member,
                                module=surface.module,
                            ),
                        )
                    )
            if not all_property_types_are_candidates:
                break
        if not all_property_types_are_candidates or not gated:
            continue
        interface_to_gated[(surface.holder, surface.module)] = sorted(
            {(g.simple_name, g.module): g for g in gated}.values(),
            key=lambda g: (g.module, g.simple_name),
        )
        for gated_finding, edge in gated_edge_records:
            key = (gated_finding.simple_name, gated_finding.module)
            candidate_back_pointers[key].add(surface.holder)
            candidate_synthetic_edges[key].append(edge)

    if not interface_to_gated:
        return classified

    # Rebuild ``classified`` so the affected findings carry the new
    # classification / evidence / back-pointer. ``VisibilityFinding`` is
    # frozen so we re-construct rather than mutate in place.
    rebuilt: dict[str, list[VisibilityFinding]] = {}
    for module, findings in classified.items():
        new_findings: list[VisibilityFinding] = []
        for f in findings:
            key = (f.simple_name, f.module)
            if key in interface_to_gated:
                gated = interface_to_gated[key]
                gated_names = sorted({g.simple_name for g in gated})
                evidence = (
                    "service-locator interface; blocks candidates: "
                    + ", ".join(gated_names)
                )
                new_findings.append(_replace_finding(
                    f, classification="structural_blocker", evidence=evidence
                ))
                continue
            if key in candidate_back_pointers:
                gated_by = tuple(sorted(candidate_back_pointers[key]))
                synthetic_edges = sorted(
                    candidate_synthetic_edges[key],
                    key=lambda e: (e.module, e.holder, e.member),
                )
                # Promote ``internalize_candidate`` rows that A1 missed
                # (the holder lives in an interface body, which A1's
                # top-level signature scan doesn't cover) to ``blocked``
                # with the synthetic holder chain. Rows already in
                # ``blocked`` keep their existing chain (A1 found at
                # least one holder); we merge the synthetic edges into
                # the existing chain only if there's headroom under the
                # render cap so the chain stays readable.
                if f.classification == "internalize_candidate":
                    chain = tuple(synthetic_edges[: signature_index.MAX_CHAIN_DEPTH])
                    evidence = _format_blocked_evidence(synthetic_edges, chain)
                    new_findings.append(_replace_finding(
                        f,
                        classification="blocked",
                        evidence=evidence,
                        holder_chain=chain,
                        gated_by_interfaces=gated_by,
                    ))
                    continue
                if f.classification == "blocked":
                    new_findings.append(_replace_finding(
                        f, gated_by_interfaces=gated_by
                    ))
                    continue
                # Other classifications (sticky, di_required, etc.) are
                # left as-is — they win over B9. The back-pointer is
                # dropped because the structural-blocker entanglement
                # only matters once the candidate is actually a
                # candidate.
            new_findings.append(f)
        rebuilt[module] = new_findings
    return rebuilt


def _replace_finding(finding: VisibilityFinding, **changes) -> VisibilityFinding:
    """Return a new ``VisibilityFinding`` with the given fields replaced.

    ``VisibilityFinding`` is frozen; we use ``dataclasses.replace``-style
    rebuild without importing ``dataclasses.replace`` so the function
    keeps explicit control over which fields propagate (all of them, by
    default)."""
    return VisibilityFinding(
        module=changes.get("module", finding.module),
        package=changes.get("package", finding.package),
        simple_name=changes.get("simple_name", finding.simple_name),
        kind=changes.get("kind", finding.kind),
        file_path=changes.get("file_path", finding.file_path),
        line=changes.get("line", finding.line),
        classification=changes.get("classification", finding.classification),
        evidence=changes.get("evidence", finding.evidence),
        di_markers=changes.get("di_markers", finding.di_markers),
        consumer_modules=changes.get("consumer_modules", finding.consumer_modules),
        holder_chain=changes.get("holder_chain", finding.holder_chain),
        gated_by_interfaces=changes.get(
            "gated_by_interfaces", finding.gated_by_interfaces
        ),
    )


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
    ``internalize_candidate`` > ``keep_public_contract``."""
    if di_markers:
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
