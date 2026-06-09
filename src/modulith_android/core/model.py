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
class UnusedModuleDepFinding:
    """A ``project(":...")`` dependency that the consumer module declares but
    does not import.

    Fields:

    - ``consumer`` — Gradle path of the module that declares the dependency
      (e.g. ``":feature:feed"``).
    - ``declared`` — Gradle path of the declared-but-unused dependency
      (e.g. ``":core:logger"``).
    - ``configuration`` — Gradle configuration the dependency was declared
      on (``"implementation"``, ``"api"``, ``"testImplementation"``,
      ``"acmeImplementation"``, ...).
    - ``severity`` — one of:

      * ``"unused"`` — declared on ``implementation`` (or any non-test,
        non-api flavor configuration) and no source file in the consumer's
        main source set imports any of the declared module's packages.
      * ``"unused_api_passthrough"`` — declared on ``api`` and the
        consumer's own source does not import any of the declared module's
        packages. The dependency may still be re-exposed to downstream
        consumers; flagged for review rather than removal.
      * ``"unused_in_tests"`` — declared on a test configuration
        (``testImplementation``, ``androidTestImplementation``, ...) and
        neither the consumer's main nor test source set imports the
        declared module's packages.

    - ``source_sets_checked`` — the source-set names the analyzer scanned
      for usages of the declared module's packages. Surfaced in the HTML
      report so users can see whether the variant they care about was
      actually scanned (helps debug false positives caused by missing
      source sets on disk).
    """

    consumer: str
    declared: str
    configuration: str
    severity: str
    source_sets_checked: tuple[str, ...] = ()


@dataclass(frozen=True)
class HolderEdge:
    """A single edge in the public-ABI exposure graph.

    Built by ``analyzers.signature_index`` and surfaced on every
    ``VisibilityFinding`` whose classification is ``blocked``. The
    ``holder`` is the still-public declaration that mentions the
    candidate type on its signature; ``member`` is the slot the type
    sits in (``Holder.payload`` for a property, ``Bar.foo`` for a
    constructor parameter, ``Service`` for a supertype); ``module`` is
    the Gradle path of the holder's declaring module.
    """

    holder: str
    member: str
    module: str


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
    - ``blocked`` — would have been an ``internalize_candidate`` but at
      least one still-public declaration mentions this type on its
      signature (property type, constructor parameter, function
      parameter, function return, supertype, type-argument). Flipping
      ``internal`` on this declaration alone would break the holder's
      public ABI. ``holder_chain`` carries the (truncated) list of
      holders so the row can render the chain inline.
    - ``keep_public_contract`` — has non-test external references.
    - ``structural_blocker`` — a public interface that gates one or
      more ``blocked`` candidates because every property member's type
      is itself an internalisation candidate elsewhere in the audit.
      Flagged so reviewers see the entanglement at a glance — the tool
      surfaces it but does NOT propose a refactor. ``evidence`` lists
      the blocked candidates the interface gates; each gated candidate
      carries a ``gated_by_interfaces`` back-pointer to the interface(s)
      that pin it.

    ``gated_by_interfaces`` is set only for declarations classified as
    ``blocked`` and is the back-pointer side of the B9 detector: the
    list of simple names of public interfaces in the audit that gate
    this candidate via a service-locator-shaped property.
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
    holder_chain: tuple[HolderEdge, ...] = ()
    gated_by_interfaces: tuple[str, ...] = ()


@dataclass(frozen=True)
class MetricBundle:
    used_by_direct: dict[str, int]
    used_by_transitive: dict[str, int]
    used_by_transitive_sets: dict[str, list[str]]
    depends_on: dict[str, int]
    violations: list[Edge]
    violations_out: dict[str, int]
    cycles: list[list[str]]
    unused_module_deps: list[UnusedModuleDepFinding] = field(default_factory=list)
    visibility_audit: dict[str, list[VisibilityFinding]] = field(default_factory=dict)
