"""Pure dataclasses for the dependency graph."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Edge:
    source: str
    target: str


@dataclass
class GraphSnapshot:
    modules: list[str]
    edges: list[Edge]
    test_edges: list[Edge] = field(default_factory=list)


@dataclass(frozen=True)
class UnusedDep:
    """A project dependency the build-health report flagged as unused.

    ``target_module`` is the Gradle path of the declared but unused project
    (e.g. ``":core:logger"``). ``configuration`` is the Gradle configuration
    the dependency was declared on (e.g. ``"implementation"``). ``reason`` is
    the build-health plugin's human-readable explanation, surfaced verbatim
    so the reader can spot obvious false positives (resource-only modules,
    kapt-driven edges, etc.).
    """

    target_module: str
    configuration: str
    reason: str


@dataclass(frozen=True)
class VisibilityFinding:
    """A top-level Kotlin/Java declaration in a target module along with
    the analyzer's verdict about whether it can be narrowed from ``public``
    to ``internal``.

    Classification (set by ``analyzers.visibility_audit``):

    - ``di_required`` — declaration carries a Hilt/Koin marker; default
      verdict is keep public.
    - ``star_import_uncertain`` — the declaring package is covered by at
      least one ``import …*`` somewhere in the repo, so we cannot tell
      whether this specific symbol is referenced. Flag for human review.
    - ``test_only_consumer`` — external references found only inside test
      source sets (``src/test``, ``src/sharedTest``, ``src/androidTest``,
      ``testFixtures``). Candidate for ``testFixtures`` migration.
    - ``internalize_candidate`` — no external references at all. Default
      verdict is flip to ``internal``.
    - ``keep_public_contract`` — has non-test external references.
    """

    module: str
    package: str
    simple_name: str
    kind: str  # class | interface | object | enum | sealed | annotation | fun | val | typealias
    file_path: str  # repo-relative
    line: int
    classification: str
    evidence: str
    di_markers: tuple[str, ...] = ()
    consumer_modules: tuple[str, ...] = ()


@dataclass(frozen=True)
class MetricBundle:
    used_by_direct: dict[str, int]
    used_by_transitive: dict[str, int]
    used_by_transitive_sets: dict[str, list[str]]
    depends_on: dict[str, int]
    violations: list[Edge]
    violations_out: dict[str, int]
    cycles: list[list[str]]
    unused_project_deps: dict[str, list[UnusedDep]] = field(default_factory=dict)
    visibility_audit: dict[str, list[VisibilityFinding]] = field(default_factory=dict)
