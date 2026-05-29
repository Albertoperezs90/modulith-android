"""Detect ``project(":foo")`` dependencies that the declaring module never
imports.

Algorithm in four passes:

1. **Build a per-module package index.** Walk every module's source tree,
   read each ``.kt``/``.java`` file's package declaration, and remember
   the set of packages each module declares. Modules with no source
   contribute an empty set and are never flagged.

2. **Discover source sets per module.** Enumerate the direct child
   directories of ``<module>/src/`` whose name is a Java/Kotlin
   identifier. Classify each as ``main`` / unit-test / instrumentation-
   test / build-type / flavor-or-variant. This is what lets us scan
   ``src/preprod/...`` for usages of a ``preprodImplementation`` edge
   instead of falsely flagging it as unused.

3. **Extract declared edges with their configuration.** Re-parse each
   module's ``build.gradle[.kts]`` to recover ``(configuration, target)``
   tuples. The graph parser elsewhere normalizes edges into a
   ``GraphSnapshot`` and discards the configuration label, so this
   analyzer re-parses for the configuration text it needs
   (``implementation``, ``api``, ``testImplementation``,
   ``acmeImplementation``, ``ksp``, ``kapt``, ``preprodImplementation``,
   ...).

4. **Cross-check imports.** For each declared edge, map the
   configuration name to the relevant source sets to scan, then check
   whether any imported FQN in those source sets resolves to one of the
   declared module's packages. Annotation processor / lint / desugar
   configurations are skipped entirely — they're processor-only and
   rarely show up as conventional imports.

What this analyzer is NOT:

- It does not audit external Maven coordinates.
- It does not distinguish ``api`` from ``implementation`` correctness.
- It does not detect runtime / compile-only scope mistakes.
- It is purely textual: reflection-based code paths can mask a real
  dependency. Surfaced findings should always be hand-checked before
  removing the declaration.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import TextIO

from ..common.paths import module_root
from ..core.model import UnusedModuleDepFinding

# Source-file globs we read for both package extraction and import scanning.
_SOURCE_EXTS: tuple[str, ...] = (".kt", ".java")

# Directories we skip entirely while walking module source trees.
_SKIP_DIR_NAMES: frozenset[str] = frozenset(
    {"build", ".gradle", ".idea", "generated", "node_modules", ".git", ".venv"}
)

# Configurations whose edges we should never flag — annotation processors and
# lint-check publishers run at compile/lint time without showing up as regular
# ``import`` statements in the consumer's source. Matched both bare and with
# a variant suffix (e.g. ``kspAndroidTest``, ``kaptDebug``,
# ``lintChecksRelease``).
_PROCESSOR_PREFIXES: tuple[str, ...] = (
    "ksp",
    "kapt",
    "annotationProcessor",
    "lintChecks",
    "lintPublish",
    "coreLibraryDesugaring",
)

# Default build-type names. Real projects can declare more, but in the
# absence of metadata we infer build types opportunistically: any source-
# set whose suffix matches one of these (e.g. ``preprodDebug``,
# ``stagingRelease``) is treated as a variant combination keyed off the
# build-type tail.
_DEFAULT_BUILD_TYPES: frozenset[str] = frozenset({"debug", "release"})

# Main-classpath action suffixes that follow a flavor / build-type / variant
# prefix. ``preprodImplementation`` matches; ``preprodFooBar`` does not.
_MAIN_ACTIONS: tuple[str, ...] = (
    "Implementation",
    "Api",
    "CompileOnly",
    "RuntimeOnly",
)

# Identifier directly under ``<module>/src/`` that counts as a source set.
# Anything with non-identifier characters (e.g. ``main.bak``) is ignored.
_SOURCE_SET_NAME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9]*$")

# Build-script regex for any `<configuration>(project(":path"))` line. We
# capture the full configuration token so callers can distinguish
# `implementation` from `api`, `testImplementation`, `acmeImplementation`,
# `ksp`, `kapt`, etc. without re-parsing.
_DEP_LINE_RE = re.compile(
    r"""
    (?:^|[\s{])
    (?P<config>[a-zA-Z][A-Za-z0-9_]*)
    \s*\(?\s*
    project\s*\(\s*['"]:(?P<target>[^'"]+)['"]\s*\)
    """,
    re.VERBOSE | re.MULTILINE,
)

_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_LINE_COMMENT_RE = re.compile(r"//[^\n]*")
_PACKAGE_RE = re.compile(r"^\s*package\s+([\w.]+)")

# Matches a Kotlin/Java import line. Captures the FQN (with optional `.*`
# wildcard) and tolerates Kotlin ``import x.y.z as Alias`` aliases.
_IMPORT_RE = re.compile(
    r"""
    ^\s*import\s+
    (?P<fqn>[\w.]+(?:\.\*)?)
    (?:\s+as\s+\w+)?
    \s*;?\s*$
    """,
    re.VERBOSE,
)


# Classification labels for source sets.
_KIND_MAIN = "main"
_KIND_UNIT_TEST = "unit_test"
_KIND_INSTR_TEST = "instr_test"
_KIND_BUILD_TYPE = "build_type"
_KIND_FLAVOR = "flavor"


def run(
    repo_root: Path,
    modules: Iterable[str],
    *,
    warn_stream: TextIO | None = None,
) -> list[UnusedModuleDepFinding]:
    """Return all unused module-dependency findings across ``modules``.

    ``warn_stream`` receives one-line warnings about unknown configurations
    (each name is warned at most once per run). Defaults to ``sys.stderr``.
    """
    if warn_stream is None:
        warn_stream = sys.stderr
    module_list = list(modules)
    module_set = set(module_list)
    package_index = _build_package_index(repo_root, module_list)
    findings: list[UnusedModuleDepFinding] = []
    warned_configs: set[str] = set()

    for consumer in module_list:
        build_text = _read_build_script(repo_root, consumer)
        if build_text is None:
            continue
        clean = _strip_comments(build_text)
        edges = _extract_declared_edges(clean)
        if not edges:
            continue
        source_sets = _discover_source_sets(repo_root, consumer)
        # Per-source-set imports, lazily filled. We index by source-set name
        # because most modules touch a small subset of their declared sets.
        imports_by_source_set: dict[str, set[str]] = {}

        for configuration, target_path in edges:
            target_path = ":" + target_path
            if target_path == consumer:
                continue  # degenerate self-edge
            if target_path not in module_set:
                continue  # unknown module — graph parser handles validation
            if _is_processor_config(configuration):
                continue  # ksp/kapt/annotationProcessor/lintChecks — skip
            target_packages = package_index.get(target_path, frozenset())
            if not target_packages:
                continue  # no packages to match against (resource-only etc.)

            scoped, unknown = _source_sets_for_configuration(
                configuration, source_sets
            )
            if unknown and configuration not in warned_configs:
                warn_stream.write(
                    f"warning: unknown configuration '{configuration}'; "
                    "treating as main classpath\n"
                )
                warned_configs.add(configuration)

            used_anywhere = False
            for sset_name in scoped:
                if sset_name not in imports_by_source_set:
                    imports_by_source_set[sset_name] = _collect_imports(
                        repo_root, consumer, sset_name
                    )
                if _imports_reference(
                    imports_by_source_set[sset_name], target_packages
                ):
                    used_anywhere = True
                    break

            if used_anywhere:
                continue

            severity = _severity_for(configuration)
            findings.append(
                UnusedModuleDepFinding(
                    consumer=consumer,
                    declared=target_path,
                    configuration=configuration,
                    severity=severity,
                    source_sets_checked=tuple(scoped),
                )
            )

    findings.sort(
        key=lambda f: (f.consumer, f.declared, f.configuration)
    )
    return findings


# ---------------------------------------------------------------------------
# Source-set discovery + classification
# ---------------------------------------------------------------------------


def _discover_source_sets(repo_root: Path, module: str) -> dict[str, str]:
    """Return ``{ source_set_name: kind }`` for ``<module>/src/``.

    ``kind`` is one of ``_KIND_MAIN`` / ``_KIND_UNIT_TEST`` /
    ``_KIND_INSTR_TEST`` / ``_KIND_BUILD_TYPE`` / ``_KIND_FLAVOR``.

    Build types are inferred opportunistically: a source-set name is
    treated as a build-type when it matches ``_DEFAULT_BUILD_TYPES`` or
    when its name ends with one of those build-type identifiers (e.g.
    ``preprodDebug``). The whole point of the discovery pass is to enable
    variant-aware scanning, so a ``preprodDebug`` source set is reported
    as a flavor/variant (which can be picked up by either a
    ``preprodImplementation`` or a ``debugImplementation`` configuration).
    """
    src_dir = module_root(repo_root, module) / "src"
    if not src_dir.exists() or not src_dir.is_dir():
        return {}
    result: dict[str, str] = {}
    for child in src_dir.iterdir():
        if not child.is_dir():
            continue
        name = child.name
        if not _SOURCE_SET_NAME_RE.match(name):
            continue
        result[name] = _classify_source_set(name)
    return result


def _classify_source_set(name: str) -> str:
    if name == "main":
        return _KIND_MAIN
    # Instrumentation tests take precedence — ``androidTest`` would
    # otherwise also match the ``Test`` suffix rule.
    if name == "androidTest" or name.endswith("AndroidTest"):
        return _KIND_INSTR_TEST
    if name == "test" or name.endswith("Test"):
        return _KIND_UNIT_TEST
    if name in _DEFAULT_BUILD_TYPES:
        return _KIND_BUILD_TYPE
    # Variant combinations like ``preprodDebug`` whose tail matches a known
    # build type are still flavor/variant for our purposes — we want the
    # main-classpath scan to pick them up whether the configuration prefix
    # is ``preprod`` or ``debug``. The flavor kind covers that.
    return _KIND_FLAVOR


# ---------------------------------------------------------------------------
# Configuration -> source-set scoping
# ---------------------------------------------------------------------------


def _source_sets_for_configuration(
    configuration: str,
    source_sets: dict[str, str],
) -> tuple[list[str], bool]:
    """Return ``(source_set_names, unknown)``.

    ``source_set_names`` is the deterministic ordered list of source sets
    the analyzer should scan to validate that ``configuration`` actually
    consumes its declared module dependency. ``unknown`` is True when the
    configuration name didn't match any known pattern and we fell back
    to main-classpath behavior.
    """
    if configuration.startswith("test") and _is_action_suffix(configuration, "test"):
        return _sorted_names_of_kind(source_sets, _KIND_UNIT_TEST), False
    if configuration.startswith("androidTest") and _is_action_suffix(
        configuration, "androidTest"
    ):
        return _sorted_names_of_kind(source_sets, _KIND_INSTR_TEST), False

    # Variant-specific main-classpath: ``<prefix><Action>`` where Action is
    # Implementation/Api/CompileOnly/RuntimeOnly and prefix is non-empty.
    # We accept the variant interpretation only when the prefix looks like
    # a real flavor / build-type / variant for this module — either a
    # known build type, an existing source-set name, or it starts with one.
    # That avoids treating plugin-injected buckets like
    # ``testFixturesImplementation`` as a variant prefix.
    prefix = _variant_prefix(configuration)
    if prefix is not None and _is_plausible_variant_prefix(prefix, source_sets):
        return _variant_source_sets(prefix, source_sets), False

    # Plain main-classpath actions.
    if configuration in {"implementation", "api", "compileOnly", "runtimeOnly"}:
        return _main_classpath_source_sets(source_sets), False

    # Unknown — fall back to main-classpath behaviour with a warning.
    return _main_classpath_source_sets(source_sets), True


def _is_action_suffix(configuration: str, prefix: str) -> bool:
    """True when ``configuration[len(prefix):]`` is a recognised action.

    Guards against false matches like ``testFixturesImplementation`` (which
    starts with ``test`` but is a different bucket) — the next char after
    the prefix must be uppercase (action token) and the remainder must be
    a known action verb optionally followed by camelCase variant tokens.
    """
    if len(configuration) <= len(prefix):
        return False
    tail = configuration[len(prefix):]
    if not tail or not tail[0].isupper():
        return False
    # Tail must start with one of the action verbs. We then allow any
    # camelCase suffix (e.g. ``testImplementationDebug`` -> still
    # test-classpath). ``testFixturesImplementation`` would have tail
    # ``FixturesImplementation`` which doesn't start with an action -> rejected.
    for action in _MAIN_ACTIONS:
        if tail == action:
            return True
        if tail.startswith(action) and (
            len(tail) == len(action) or tail[len(action)].isupper()
        ):
            return True
    return False


def _variant_prefix(configuration: str) -> str | None:
    """Extract the variant prefix from ``<prefix><Action>``.

    Returns the lowercase-then-camelcase identifier preceding the trailing
    action, or None if the configuration does not match that shape. The
    prefix must start with a lowercase letter (so plain ``Implementation``
    is rejected — only ``fooImplementation`` matches).
    """
    if not configuration or not configuration[0].islower():
        return None
    for action in _MAIN_ACTIONS:
        if configuration.endswith(action) and len(configuration) > len(action):
            prefix = configuration[: -len(action)]
            # Plain ``implementation`` would have a prefix of "" — guarded
            # above by the length check. ``preprodImplementation`` -> "preprod".
            # ``debugImplementation`` -> "debug". Both fine.
            if prefix and prefix[0].islower():
                return prefix
    return None


def _is_plausible_variant_prefix(
    prefix: str, source_sets: dict[str, str]
) -> bool:
    """Heuristic gate to keep plugin-injected configurations out of the
    variant lane.

    ``preprodImplementation`` on a project with a ``preprod`` (or
    ``preprodDebug``) source set obviously deserves variant-aware scanning.
    ``testFixturesImplementation`` on a project that doesn't declare a
    ``testFixtures`` source set should NOT — it's a different classpath
    entirely, and we'd rather warn the user once and conservatively fall
    back to main-classpath scanning.
    """
    if prefix in _DEFAULT_BUILD_TYPES:
        return True
    if prefix in source_sets:
        return True
    # Variant-combo prefix (e.g. ``preprodDebug``) without a matching
    # source set is still plausible when its tail is a known build type
    # — the user may not have written a ``preprodDebug`` source set on
    # disk yet, but the configuration name still encodes a real variant.
    for build_type in _DEFAULT_BUILD_TYPES:
        capitalized = build_type[:1].upper() + build_type[1:]
        if prefix.endswith(capitalized) and len(prefix) > len(capitalized):
            head = prefix[: -len(capitalized)]
            if head and head[0].islower() and (
                head in source_sets or any(
                    name.startswith(head) and len(name) > len(head)
                    and name[len(head)].isupper()
                    for name in source_sets
                )
            ):
                return True
    # Flavor-style prefix without a matching source set on disk: any source
    # set that starts with the prefix (e.g. ``preprodDebug`` for prefix
    # ``preprod``) counts as evidence the prefix is a real flavor.
    return any(
        name.startswith(prefix)
        and len(name) > len(prefix)
        and name[len(prefix)].isupper()
        for name in source_sets
    )


def _variant_source_sets(
    prefix: str, source_sets: dict[str, str]
) -> list[str]:
    """Source sets matching a variant prefix.

    Rule: scan ``main`` plus any source-set that contributes to a variant
    whose name starts with ``prefix`` *or* ends with capitalized
    ``prefix`` when ``prefix`` is a recognised build type.

    Concrete examples:

    - ``preprod`` (flavor) -> ``main``, ``preprod``, ``preprodDebug``,
      ``preprodRelease``. Variant combinations carrying the flavor at the
      start match by the ``<prefix><Upper>`` rule.
    - ``debug`` (build type) -> ``main``, ``debug``, ``preprodDebug``,
      ``prodDebug``. Variant combinations carrying the build type at the
      tail match by the ``<flavor><Capitalized prefix>`` rule, gated on
      the prefix being a known build type to avoid false positives like
      ``preprodFoo`` being treated as a ``foo`` variant.

    Test / instrumentation-test source sets are excluded — variant-aware
    main-classpath configurations don't reach into test source sets.
    """
    matched: list[str] = []
    if "main" in source_sets:
        matched.append("main")
    is_build_type_prefix = prefix in _DEFAULT_BUILD_TYPES
    capitalized = prefix[:1].upper() + prefix[1:] if prefix else ""
    for name in sorted(source_sets):
        kind = source_sets[name]
        if kind in (_KIND_UNIT_TEST, _KIND_INSTR_TEST):
            continue
        if name == "main":
            continue
        starts_with = name == prefix or (
            name.startswith(prefix)
            and len(name) > len(prefix)
            and name[len(prefix)].isupper()
        )
        ends_with_build_type = (
            is_build_type_prefix
            and name != capitalized
            and name.endswith(capitalized)
            and len(name) > len(capitalized)
            and name[: -len(capitalized)][-1].islower()
        )
        if starts_with or ends_with_build_type:
            matched.append(name)
    return matched


def _main_classpath_source_sets(source_sets: dict[str, str]) -> list[str]:
    """Source sets to scan for a plain main-classpath configuration.

    ``implementation`` and friends are in every variant's compile classpath,
    so any non-test source set's usage proves the dependency is used.
    """
    matched: list[str] = []
    if "main" in source_sets:
        matched.append("main")
    for name in sorted(source_sets):
        if name == "main":
            continue
        kind = source_sets[name]
        if kind in (_KIND_UNIT_TEST, _KIND_INSTR_TEST):
            continue
        matched.append(name)
    return matched


def _sorted_names_of_kind(
    source_sets: dict[str, str], kind: str
) -> list[str]:
    return sorted(name for name, k in source_sets.items() if k == kind)


def _severity_for(configuration: str) -> str:
    """Map a configuration name to the public ``severity`` label."""
    if configuration == "api":
        return "unused_api_passthrough"
    # Plain test/androidTest configurations on the unit/instr-test
    # classpath get the test-flavored severity. We don't try to be clever
    # about variant-prefixed test configurations (``debugTestImplementation``
    # etc.) — anything that scoped to a unit/instr-test set will end up
    # here too.
    if configuration.startswith("test") and _is_action_suffix(
        configuration, "test"
    ):
        return "unused_in_tests"
    if configuration.startswith("androidTest") and _is_action_suffix(
        configuration, "androidTest"
    ):
        return "unused_in_tests"
    return "unused"


# ---------------------------------------------------------------------------
# Package-index construction
# ---------------------------------------------------------------------------


def _build_package_index(
    repo_root: Path, modules: Iterable[str]
) -> dict[str, frozenset[str]]:
    """Return ``{ module_path: { package1, package2, ... } }``.

    Walks each module's full source tree (main + tests + flavor sources)
    because a package declared anywhere under the module is considered part
    of that module's reachable namespace from the consumer's point of view.
    """
    index: dict[str, frozenset[str]] = {}
    for module in modules:
        root = module_root(repo_root, module)
        if not root.exists():
            index[module] = frozenset()
            continue
        packages: set[str] = set()
        for source in _iter_source_files(root):
            pkg = _extract_package(source)
            if pkg:
                packages.add(pkg)
        index[module] = frozenset(packages)
    return index


def _extract_package(path: Path) -> str | None:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        m = _PACKAGE_RE.match(line)
        if m:
            return m.group(1)
        stripped = line.strip()
        if not stripped or stripped.startswith(("//", "/*", "*", "@")):
            continue
        # First non-package, non-blank, non-comment, non-annotation line —
        # Kotlin/Java grammar guarantees the package declaration appears
        # before any other declaration, so we can stop scanning.
        break
    return None


def _iter_source_files(root: Path) -> Iterable[Path]:
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix not in _SOURCE_EXTS:
            continue
        if any(part in _SKIP_DIR_NAMES for part in path.parts):
            continue
        yield path


# ---------------------------------------------------------------------------
# Build-script edge extraction
# ---------------------------------------------------------------------------


def _read_build_script(repo_root: Path, module: str) -> str | None:
    base = module_root(repo_root, module)
    for name in ("build.gradle", "build.gradle.kts"):
        candidate = base / name
        if candidate.exists():
            try:
                return candidate.read_text(encoding="utf-8", errors="replace")
            except OSError:
                return None
    return None


def _strip_comments(source: str) -> str:
    no_line = _LINE_COMMENT_RE.sub("", source)
    return _BLOCK_COMMENT_RE.sub("", no_line)


def _extract_declared_edges(clean_build_script: str) -> list[tuple[str, str]]:
    """Return ``[(configuration, target_path_without_leading_colon), ...]``.

    Preserves insertion order to keep findings deterministic when a module
    declares the same target on multiple configurations (rare but allowed —
    e.g. ``api`` plus ``testImplementation``).
    """
    edges: list[tuple[str, str]] = []
    for match in _DEP_LINE_RE.finditer(clean_build_script):
        edges.append((match.group("config"), match.group("target")))
    return edges


# ---------------------------------------------------------------------------
# Import scanning
# ---------------------------------------------------------------------------


def _collect_imports(
    repo_root: Path,
    module: str,
    source_set: str,
) -> set[str]:
    """Return every import FQN found inside ``<module>/src/<source_set>``."""
    root = module_root(repo_root, module) / "src" / source_set
    if not root.exists():
        return set()
    imports: set[str] = set()
    for source in _iter_source_files(root):
        try:
            text = source.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for raw_line in text.splitlines():
            m = _IMPORT_RE.match(raw_line)
            if m:
                imports.add(m.group("fqn"))
    return imports


def _imports_reference(imports: set[str], target_packages: frozenset[str]) -> bool:
    """Return True if any import FQN belongs to one of ``target_packages``.

    Supports both qualified imports (``com.example.b.Thing``) and Kotlin
    wildcard imports (``com.example.b.*``). A wildcard import lands in
    ``imports`` as ``com.example.b.*``; we treat the leading dot-prefix as
    the matched package.
    """
    if not target_packages:
        return False
    for fqn in imports:
        if fqn.endswith(".*"):
            pkg = fqn[:-2]
        else:
            # Strip the trailing identifier to get the package.
            dot = fqn.rfind(".")
            if dot < 0:
                continue
            pkg = fqn[:dot]
        if pkg in target_packages:
            return True
    return False


def _is_processor_config(configuration: str) -> bool:
    """Match ``ksp``, ``kapt``, ``annotationProcessor``, ``lintChecks``,
    ``lintPublish``, ``coreLibraryDesugaring`` and their per-source-set
    variants (``kspAndroidTest``, ``kaptTest``, ``annotationProcessorDebug``,
    ``lintChecksRelease``, ...) by prefix. The next character after the
    prefix must be uppercase or end-of-string so we don't accidentally
    match a user-defined configuration that happens to begin with the
    same letters (e.g. ``kspecial``).
    """
    for prefix in _PROCESSOR_PREFIXES:
        if configuration == prefix:
            return True
        if configuration.startswith(prefix) and len(configuration) > len(prefix):
            if configuration[len(prefix)].isupper():
                return True
    return False
