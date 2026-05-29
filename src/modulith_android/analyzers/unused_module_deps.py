"""Detect ``project(":foo")`` dependencies that the declaring module never
imports.

Algorithm in three passes:

1. **Build a per-module package index.** Walk every module's source tree,
   read each ``.kt``/``.java`` file's package declaration, and remember the
   set of packages each module declares. Modules with no source contribute
   an empty set and are never flagged.

2. **Extract declared edges with their configuration.** Re-parse each
   module's ``build.gradle[.kts]`` to recover ``(configuration, target)``
   tuples. The graph parser elsewhere normalizes edges into a
   ``GraphSnapshot`` and discards the configuration label, so this
   analyzer re-parses for the configuration text it needs (``implementation``,
   ``api``, ``testImplementation``, ``acmeImplementation``, ``ksp``,
   ``kapt``, ...).

3. **Cross-check imports.** For each declared edge, scan the consumer's
   source for an ``import`` line that targets one of the declared module's
   packages (including wildcard ``.*`` and Kotlin ``as`` aliases). Test
   edges additionally consider the consumer's test source sets. Annotation
   processor configurations (``ksp``, ``kapt``, ...) are skipped entirely —
   they're processor-only and rarely show up as conventional imports.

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
from collections.abc import Iterable
from pathlib import Path

from ..common.paths import module_root
from ..core.model import UnusedModuleDepFinding

# Source-file globs we read for both package extraction and import scanning.
_SOURCE_EXTS: tuple[str, ...] = (".kt", ".java")

# Directories we skip entirely while walking module source trees.
_SKIP_DIR_NAMES: frozenset[str] = frozenset(
    {"build", ".gradle", ".idea", "generated", "node_modules", ".git", ".venv"}
)

# Reading the consumer's main source set vs. test source sets: each module's
# `src/<sourceSet>/...` layout drives which configurations are scanned where.
_MAIN_SOURCE_DIR = "src/main"
_TEST_SOURCE_DIRS: tuple[str, ...] = (
    "src/test",
    "src/androidTest",
    "src/sharedTest",
    "src/testFixtures",
)

# Configurations whose edges we should never flag — annotation processors and
# lint-check publishers run at compile/lint time without showing up as regular
# ``import`` statements in the consumer's source.
_PROCESSOR_PREFIXES: tuple[str, ...] = (
    "ksp",
    "kapt",
    "annotationProcessor",
    "lintChecks",
    "lintPublish",
    "coreLibraryDesugaring",
)

# Configurations that count as test-only. We treat any other configuration
# (implementation, api, custom flavor like `acmeImplementation`) as main.
_TEST_CONFIG_PREFIXES: tuple[str, ...] = (
    "test",
    "androidTest",
)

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


def run(
    repo_root: Path, modules: Iterable[str]
) -> list[UnusedModuleDepFinding]:
    """Return all unused module-dependency findings across ``modules``."""
    module_list = list(modules)
    module_set = set(module_list)
    package_index = _build_package_index(repo_root, module_list)
    findings: list[UnusedModuleDepFinding] = []

    for consumer in module_list:
        build_text = _read_build_script(repo_root, consumer)
        if build_text is None:
            continue
        clean = _strip_comments(build_text)
        edges = _extract_declared_edges(clean)
        if not edges:
            continue
        consumer_main_imports = _collect_imports(
            repo_root, consumer, include_test=False
        )
        consumer_all_imports: set[str] | None = None  # lazy

        for configuration, target_path in edges:
            target_path = ":" + target_path
            if target_path == consumer:
                continue  # degenerate self-edge
            if target_path not in module_set:
                continue  # unknown module — graph parser handles validation
            if _is_processor_config(configuration):
                continue  # ksp/kapt/annotationProcessor — skip entirely
            target_packages = package_index.get(target_path, frozenset())
            if not target_packages:
                continue  # no packages to match against (resource-only etc.)

            is_test_config = _is_test_config(configuration)
            uses_in_main = _imports_reference(
                consumer_main_imports, target_packages
            )

            if is_test_config:
                if consumer_all_imports is None:
                    consumer_all_imports = consumer_main_imports | _collect_imports(
                        repo_root, consumer, include_test=True, test_only=True
                    )
                uses_anywhere = _imports_reference(
                    consumer_all_imports, target_packages
                )
                if uses_anywhere:
                    continue
                findings.append(
                    UnusedModuleDepFinding(
                        consumer=consumer,
                        declared=target_path,
                        configuration=configuration,
                        severity="unused_in_tests",
                    )
                )
                continue

            if uses_in_main:
                continue
            severity = "unused_api_passthrough" if configuration == "api" else "unused"
            findings.append(
                UnusedModuleDepFinding(
                    consumer=consumer,
                    declared=target_path,
                    configuration=configuration,
                    severity=severity,
                )
            )

    findings.sort(key=lambda f: (f.consumer, f.declared, f.configuration))
    return findings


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


def _collect_imports(
    repo_root: Path,
    module: str,
    include_test: bool,
    test_only: bool = False,
) -> set[str]:
    """Return every import FQN found in the consumer's source.

    Args:
        include_test: if False, only ``src/main`` is scanned. If True, test
            source sets are scanned in addition to (or instead of, when
            ``test_only`` is True) ``src/main``.
        test_only: when ``include_test`` is True, restrict the walk to test
            source dirs only.
    """
    root = module_root(repo_root, module)
    if not root.exists():
        return set()
    if include_test and test_only:
        roots = [root / d for d in _TEST_SOURCE_DIRS]
    elif include_test:
        roots = [root / _MAIN_SOURCE_DIR] + [root / d for d in _TEST_SOURCE_DIRS]
    else:
        roots = [root / _MAIN_SOURCE_DIR]

    imports: set[str] = set()
    for source_root in roots:
        if not source_root.exists():
            continue
        for source in _iter_source_files(source_root):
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
        # Sub-package match: an import of `com.example.b.sub.Thing` should
        # count as a use of `:b` when B declares `com.example.b.sub`.
        # We already cover that — the rfind above strips the identifier so
        # `pkg` becomes `com.example.b.sub`, which matches if B owns that
        # package. No extra logic needed.
    return False


def _is_processor_config(configuration: str) -> bool:
    """Match ``ksp``, ``kapt``, ``annotationProcessor`` and their per-source-
    set variants (``kspAndroidTest``, ``kaptTest``, ``annotationProcessorDebug``,
    ...) by prefix. The next character after the prefix must be uppercase or
    end-of-string so we don't accidentally match e.g. ``kspecial`` (a custom
    user-defined configuration that happens to begin with ``ksp``).
    """
    for prefix in _PROCESSOR_PREFIXES:
        if configuration == prefix:
            return True
        if configuration.startswith(prefix) and len(configuration) > len(prefix):
            if configuration[len(prefix)].isupper():
                return True
    return False


def _is_test_config(configuration: str) -> bool:
    for prefix in _TEST_CONFIG_PREFIXES:
        if configuration == prefix:
            return True
        if configuration.startswith(prefix) and len(configuration) > len(prefix):
            next_char = configuration[len(prefix)]
            if next_char.isupper():
                return True
    return False
