"""Parse Gradle build scripts (Groovy or Kotlin DSL) into a GraphSnapshot."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from ..common.paths import module_root
from ..core.model import Edge, GraphSnapshot

_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_LINE_COMMENT_RE = re.compile(r"//[^\n]*")

_MAIN_EDGE_RE = re.compile(
    r"""(?:^|[\s{])(implementation|api)\s*\(?\s*project\s*\(\s*['"]:([^'"]+)['"]""",
    re.MULTILINE,
)

_TEST_EDGE_RE = re.compile(
    r"""(?:^|[\s{])(testImplementation|androidTestImplementation|debugImplementation|releaseImplementation)\s*\(?\s*project\s*\(\s*['"]:([^'"]+)['"]""",
    re.MULTILINE,
)

_RESERVED_PREFIXES = ("test", "androidTest", "debug", "release")

# Matches any custom prefixed `<prefix>Implementation` edge (e.g. flavor-specific
# `acmeImplementation`, `paidImplementation`). The reserved prefixes above are
# filtered out so we don't double-count `testImplementation` etc.
_PREFIXED_EDGE_RE = re.compile(
    r"""(?:^|[\s{])([a-z][A-Za-z0-9]*)Implementation\s*\(?\s*project\s*\(\s*['"]:([^'"]+)['"]""",
    re.MULTILINE,
)


def _strip_comments(source: str) -> str:
    no_line = _LINE_COMMENT_RE.sub("", source)
    return _BLOCK_COMMENT_RE.sub("", no_line)


def _read_build_gradle(repo_root: Path, module_path: str) -> str | None:
    path = module_root(repo_root, module_path) / "build.gradle"
    if path.exists():
        return path.read_text()
    kts = module_root(repo_root, module_path) / "build.gradle.kts"
    if kts.exists():
        return kts.read_text()
    return None


def extract_main_edges(repo_root: Path, modules: list[str]) -> list[Edge]:
    edges: list[Edge] = []
    for module_path in modules:
        text = _read_build_gradle(repo_root, module_path)
        if text is None:
            continue
        clean = _strip_comments(text)
        for _, target in _MAIN_EDGE_RE.findall(clean):
            edges.append(Edge(source=module_path, target=":" + target))
    return edges


def extract_test_edges(repo_root: Path, modules: list[str]) -> list[Edge]:
    edges: list[Edge] = []
    for module_path in modules:
        text = _read_build_gradle(repo_root, module_path)
        if text is None:
            continue
        clean = _strip_comments(text)
        for _, target in _TEST_EDGE_RE.findall(clean):
            edges.append(Edge(source=module_path, target=":" + target))
        for prefix, target in _PREFIXED_EDGE_RE.findall(clean):
            if prefix in _RESERVED_PREFIXES:
                continue
            edges.append(Edge(source=module_path, target=":" + target))
    return edges


@dataclass(frozen=True)
class SourceSet:
    """A single Gradle source set discovered on disk under a module's ``src/``.

    Fields:

    - ``name`` — the directory name under ``src/`` (e.g. ``"main"``, ``"test"``,
      ``"debug"``, ``"androidTest"``, ``"acmePreprod"``).
    - ``root`` — absolute filesystem path to ``<module>/src/<name>``.

    The struct is intentionally minimal: callers (notably the visibility audit)
    classify ``name`` against their own predicate (e.g. ``_TEST_SOURCE_MARKERS``)
    to decide whether the source set is a test bucket. Keeping the test/prod
    split out of this layer means a single shared marker list governs the
    classification across the whole codebase.
    """

    name: str
    root: Path


def discover_source_sets(repo_root: Path, module_path: str) -> list[SourceSet]:
    """Return every Kotlin/Java source set that exists on disk under
    ``<module>/src/<name>/``.

    A directory under ``src/`` is reported as a source set when it contains a
    ``kotlin/`` or ``java/`` subdirectory. Resource-only source sets (e.g.
    ``src/main/res`` with no co-located code, or ``src/release`` that holds only
    a manifest) are skipped — they cannot host Kotlin/Java declarations and
    would pollute the scan.

    The list is sorted by ``name`` for deterministic test output.
    """
    root = module_root(repo_root, module_path)
    src_root = root / "src"
    if not src_root.is_dir():
        return []
    sets: list[SourceSet] = []
    for child in sorted(src_root.iterdir()):
        if not child.is_dir():
            continue
        if not ((child / "kotlin").is_dir() or (child / "java").is_dir()):
            continue
        sets.append(SourceSet(name=child.name, root=child))
    return sets


def parse(repo_root: Path, modules: list[str]) -> GraphSnapshot:
    return GraphSnapshot(
        modules=list(modules),
        edges=extract_main_edges(repo_root, modules),
        test_edges=extract_test_edges(repo_root, modules),
    )
