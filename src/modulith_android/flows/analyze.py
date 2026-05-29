"""Pipeline orchestration: parse -> compute -> write."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from ..analyzers import unused_module_deps, visibility_audit
from ..common.paths import discover_modules
from ..config import ModulithConfig
from ..core.cascades import used_by_transitive_sets
from ..core.cycles import find_cycles
from ..core.metrics import depends_on, used_by_direct
from ..core.model import MetricBundle
from ..core.violations import find_violations
from ..parsers.gradle_modules import parse
from ..reports.html import write_html
from ..reports.json_export import write_json


def run(repo_root: Path, out_dir: Path, config: ModulithConfig) -> dict[str, Path]:
    modules = discover_modules(repo_root)
    snapshot = parse(repo_root, modules)
    forbidden_pairs = config.violations_as_frozenset()
    violations = find_violations(snapshot, forbidden_pairs)
    transitive_sets = used_by_transitive_sets(snapshot)
    unused_deps = unused_module_deps.run(repo_root, modules)
    if config.visibility.target_modules:
        visibility_findings = visibility_audit.run(
            repo_root,
            target_modules=config.visibility.target_modules,
            all_modules=modules,
            root_package=config.scan.root_package,
        )
    else:
        visibility_findings = {}

    bundle = MetricBundle(
        used_by_direct=used_by_direct(snapshot),
        used_by_transitive={m: len(s) for m, s in transitive_sets.items()},
        used_by_transitive_sets=transitive_sets,
        depends_on=depends_on(snapshot),
        violations=violations,
        violations_out=dict(Counter(edge.source for edge in violations)),
        cycles=find_cycles(snapshot),
        unused_module_deps=unused_deps,
        visibility_audit=visibility_findings,
    )

    json_path = write_json(out_dir, snapshot, bundle)
    html_path = write_html(out_dir, snapshot, bundle, list(config.layers.names))
    return {"json": json_path, "html": html_path}
