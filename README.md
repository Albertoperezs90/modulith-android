# modulith-android

Architectural audit tool for multi-module Gradle Android projects. Detects cycles, layer violations, visibility issues, unused dependencies, and impact cascades; emits a self-contained HTML report.

> Status: early bootstrap. Extraction in progress from a private in-repo prototype.

## Quickstart (planned)

```bash
# One-shot, no install
uvx --from modulith-android modulith-android init   # interactive wizard, writes modulith.toml
uvx --from modulith-android modulith-android        # runs the analysis
```

## Roadmap

- [ ] Extract analyzer core (parsers, cycles, metrics, violations, cascades, visibility, DAGP ingest).
- [ ] Parameterize every project-specific assumption (root package, layer names, forbidden pairs, target modules) behind a single `modulith.toml`.
- [ ] Wizard with auto-detect: scans the repo and pre-fills sensible defaults.
- [ ] Publish to PyPI as `modulith-android`.

## Scope

Targets **Gradle-based Android projects** (Kotlin / Java sources, Hilt or Koin DI, Groovy or Kotlin DSL build files). Generic non-Android Gradle JVM projects may work but are not the primary target.
