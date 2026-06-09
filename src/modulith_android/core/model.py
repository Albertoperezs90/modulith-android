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
    - ``keep_public_sticky`` — an annotation-processor sticky rule
      (Proposal A4) pins this declaration. Examples: Room ``@Entity`` /
      ``@Dao``, Moshi ``@JsonClass(generateAdapter = true)``, Hilt
      ``@HiltAndroidApp`` / ``@Module``. The evidence string lists the
      rule(s) that fired. Sticky pins override every other
      classification (including ``blocked``) because the annotation
      processor's contract is harder evidence than the import graph
      alone.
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
    member_of: str | None = None
    """When set, this finding represents a member of a DI aggregator class
    (typically a ``@Factory`` / ``@Provides`` / ``@Binds`` / ``@Single``
    function declared inside a ``@Module``-annotated class). The value is
    the simple name of the declaring class; the member's own ``simple_name``
    is rendered as ``<ClassName>.<member>()`` so the report can group it
    visually under its parent class row.

    Default ``None`` keeps the field invisible to existing report
    consumers that do not group by parent class — they continue to see a
    flat list of findings as before.
    """

    confidence_bucket: str | None = None
    """Confidence stratification for candidate rows (Proposal C12). One of:

    - ``ready_to_flip`` — no transitive holder edges, no sticky-public
      pin, no test/debug cross-module consumer. Safe to flip alone.
    - ``needs_scope_expansion`` — at least one holder edge exists but
      every edge points at an intra-module declaration. Flipping is
      safe once the candidate is bundled with its same-module holders.
    - ``needs_review`` — at least one cross-module holder, a sticky
      pin nearby, or a test/debug cross-module consumer. Requires
      manual judgement before flipping.

    The bucket is populated only for findings classified as
    ``internalize_candidate`` or ``blocked``. Every other classification
    (``keep_public_*``, ``di_required``, ``test_only_consumer``,
    ``star_import_uncertain``) leaves this field at its default
    ``None`` — those rows are not flip candidates and do not carry a
    bucket.
    """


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
