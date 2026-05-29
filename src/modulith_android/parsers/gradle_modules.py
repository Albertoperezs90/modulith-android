"""Parse Gradle build scripts (Groovy or Kotlin DSL) into a GraphSnapshot."""

from __future__ import annotations

import re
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


def parse(repo_root: Path, modules: list[str]) -> GraphSnapshot:
    return GraphSnapshot(
        modules=list(modules),
        edges=extract_main_edges(repo_root, modules),
        test_edges=extract_test_edges(repo_root, modules),
    )
