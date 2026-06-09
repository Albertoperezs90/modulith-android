# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Per-module confidence stratification for visibility candidates
  (Proposal C12). Every ``internalize_candidate`` and ``blocked`` row
  now carries a ``confidence_bucket`` field with one of
  ``ready_to_flip`` (no holder edges, no cross-module consumer),
  ``needs_scope_expansion`` (holder chain stays inside the declaring
  module — flippable bundled with same-module holders), or
  ``needs_review`` (at least one cross-module holder or consumer).
  Non-candidate rows leave the field at ``None``. The HTML report
  gains a per-module summary table on the Visibility tab plus a
  ``Confidence bucket`` ``<select>`` filter so reviewers can narrow
  the flat findings list interactively. The JSON export exposes the
  same field for downstream tooling.
- New ``--bucket`` CLI flag scoping the report to a single bucket
  (``ready_to_flip`` / ``needs_scope_expansion`` / ``needs_review``).
  Non-candidate rows are dropped from the report while the filter is
  active. Omitting the flag leaves report output unchanged.
- DI module member split (Proposal B8). A public class carrying
  ``@Module`` (Hilt) or ``@KoinModule`` (Koin) is still emitted as one
  row, and each ``@Factory`` / ``@Provides`` / ``@Binds`` / ``@Single``
  member function inside the class body is now emitted as its own row
  when its return or parameter type matches a same-module candidate.
  The member row carries ``member_of=<ClassName>`` so report consumers
  can group it under its parent class; the rendered ``simple_name``
  reads ``<ClassName>.<member>()``. Members whose signature does not
  reference a same-module candidate are deliberately suppressed —
  emitting them would only add noise. The HTML report renders DI
  member rows indented under their parent class row.
- New ``member_of`` field on ``VisibilityFinding`` (default ``None``)
  surfaced in the JSON export and HTML report. Existing consumers that
  iterate the flat findings list see one extra ``di_member`` row per
  flippable DI provider; consumers that care about parent-class
  grouping can key off ``member_of``.
- Cross-source-set scanning in the visibility audit. The analyzer now
  walks every Gradle source set discovered on disk under each target
  module's `src/` (e.g. `src/main`, `src/debug`, and flavor source sets
  such as `src/acmePreprod`) when enumerating top-level declarations,
  instead of hard-coding `src/main`. Declarations that only exist in a
  non-main production source set (debug fixtures, flavor-specific
  helpers) are now reported as candidates.
- Consumer-side import scan widened to span every production source set
  in the repo. References from `src/test`, `src/sharedTest`,
  `src/androidTest`, and `testFixtures` continue to be bucketed as
  "test-only" via the existing `_TEST_SOURCE_MARKERS` predicate; every
  other source set counts as production. A test file in a sibling
  module's `src/test` that imports a declaration is now picked up as a
  test-only cross-module consumer rather than being missed entirely.
- Annotation-processor sticky-public rule pack
  (`analyzers/sticky_rules.py`). Declarations carrying Room `@Entity` /
  `@Dao`, Moshi `@JsonClass(generateAdapter = true)`, Hilt
  `@HiltAndroidApp`, or Dagger `@Module` / `@InstallIn` are pinned to a
  new `keep_public_sticky` classification — flipping them to `internal`
  would break the generated stubs. The `@Entity` rule also pins every
  field type declared on the entity. Sticky pins override every other
  classification (including `blocked`) because the annotation
  processor's contract is harder evidence than the import graph alone.
- New `[sticky_public]` block in `modulith.toml`. The `rules` array
  extends the default rule pack with user-defined entries
  (`{ annotation, relationship, condition? }`) so projects with custom
  annotation processors can reuse the pinning machinery without
  patching the tool.
- HTML report: legend entry, filter option, and dedicated colour swatch
  for `keep_public_sticky`. JSON export surfaces the new classification
  on every affected finding.
- Transitive type-exposure scanner (`analyzers/signature_index.py`).
  Builds a reverse-edge graph of which still-public declarations hold a
  given type on their public ABI (property, constructor parameter,
  function parameter, function return, supertype, and depth-1 type
  arguments). Lexical / regex driven — inferred property-getter return
  types, generic bounds beyond depth 1, and `typealias` chains are
  documented out-of-scope and tracked as later PRs.
- New `blocked` visibility classification. A declaration with zero
  external imports is now downgraded from `internalize_candidate` to
  `blocked` whenever the graph reports a non-empty holder set; the row
  carries the truncated holder chain (max depth 3) so reviewers can see
  the chain inline in both the JSON export and the HTML report.
- `HolderEdge` field on `VisibilityFinding.holder_chain` for downstream
  tooling that consumes the JSON output.
- Per-phase progress line for the signature-index build (suppressed by
  `--quiet`, same as the other phases).
- DI-required impl cross-check in the visibility audit. A declaration
  carrying a Hilt/Koin annotation (`@Module`, `@Provides`, `@Single`,
  `@Factory`, …) is now cross-referenced against the import index: if
  no source file outside the declaring module references the symbol —
  in production or test sources — the row is downgraded from
  `di_required` to `internalize_candidate` and the original DI marker
  is kept visible on the evidence string for context. The
  transitive-exposure scanner runs after, so a DI impl that is itself
  held by another public declaration still lands on `blocked`. Removes
  the bulk of the "DI required" noise on impl classes whose annotation
  was the only thing pinning them public.

### Changed

- The declaring module's own source sets are now elided from the
  consumer index across *all* production source sets, not just
  `src/main`. Prevents a flavor or debug source set in the declaring
  module from masquerading as an external consumer.

## [0.1.2] — 2026-05-30

### Added

- Per-phase progress logging on stderr. A `[N/M]` counter prints the
  current analysis stage along with quantitative facts ("97 modules
  found", "16 violations") and a final `✓ done in Xs` summary. ANSI
  colour is auto-detected from `stderr.isatty()` and skipped on non-TTY
  output (CI logs, piped output, redirects).
- `--quiet` flag that suppresses all progress lines. Errors continue to
  print to stderr regardless of `--quiet` so the user always sees what
  killed the run.
- Variant-aware source-set scanning in the `unused_module_deps`
  analyzer. Build types (`debug`, `release`), product flavors
  (`preprod`, `prod`), and variant combinations (`preprodDebug`,
  `prodRelease`) are now mapped to the appropriate source sets via a
  priority ladder so a `preprodImplementation(project(":x"))` whose
  usage lives only in `src/preprod/...` is no longer falsely flagged.
- `UnusedModuleDepFinding.source_sets_checked` — each finding records
  which source sets the analyzer scanned. The HTML "Unused module
  dependencies" tab surfaces this as a small subscript so users can
  spot scoping issues at a glance.

### Changed

- Unknown configurations fall back to main-classpath scanning and emit a
  one-line stderr warning per configuration name (suppressed after the
  first occurrence).

### Fixed

- `lintChecks`, `lintPublish`, and `coreLibraryDesugaring`
  configurations are skipped entirely by the analyzer — they're
  compile/lint-time inputs that don't show up as `import` statements
  and were generating noisy false-positives in real projects. Their
  variant-suffixed forms (`lintChecksRelease`, ...) are skipped too.

## [0.1.1] — 2026-05-30

### Changed

- Replaced the optional Dependency Analysis Gradle Plugin integration with a
  built-in `unused_module_deps` analyzer. The tool is now fully
  self-contained — no third-party Gradle plugin required for any feature.
- The "Unused deps" tab in the HTML report is now "Unused module
  dependencies" and reports unused `project(":...")` declarations only.
  Findings carry a `severity` of `unused`, `unused_api_passthrough`, or
  `unused_in_tests`.
- The wizard dropped its DAGP-report question; `modulith-android init` now
  asks four questions instead of five.

### Removed

- `analyzers/dagp_ingest.py` and all references to DAGP's
  `build-health-report.json`.
- External-Maven-dep auditing and configuration-mistake detection are out
  of scope. See the README's Scope section for the rationale.

## [0.1.0] — initial release

### Added

- `modulith-android` CLI with two subcommands: `init` (interactive wizard)
  and the default analysis run.
- `modulith.toml` configuration schema with four sections: `[scan]`,
  `[layers]`, `[visibility]`, and `[[violations]]`.
- Interactive five-question wizard with auto-detect for root package, layer
  names, DAGP report presence, visibility-audit targets, and forbidden
  layer pairs.
- Module-graph parser supporting both `settings.gradle` (Groovy) and
  `settings.gradle.kts` (Kotlin DSL), plus `build.gradle[.kts]` per-module
  edge extraction.
- Core graph algorithms: direct/transitive usage counters, Tarjan strongly
  connected components, layer-rule violation detection, and reverse-BFS
  cascades.
- DAGP build-health report ingestion with optional-report behaviour
  (missing report becomes a `stderr` warning, not a hard error).
- Visibility audit that enumerates public top-level Kotlin/Java
  declarations and classifies each as `internalize_candidate`,
  `keep_public_contract`, `di_required`, `test_only_consumer`, or
  `star_import_uncertain`.
- Self-contained HTML report with six tabs (Overview, Rankings,
  Violations, Cycles, Unused deps, Visibility), dynamic per-layer CSS, and
  Mermaid-rendered focused subgraphs.
- JSON export of every metric for downstream tooling.
- GitHub Actions CI: lint (`ruff`) and tests (`pytest`) on Python 3.10 and
  3.12.

### Exit codes

- `0` on success; HTML and JSON reports written.
- `1` on configuration or I/O error (missing `modulith.toml`, malformed
  TOML, unreadable `settings.gradle[.kts]`).

The tool never exits non-zero based on findings — it reports, it does not
gate.
