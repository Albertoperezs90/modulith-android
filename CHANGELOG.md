# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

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
