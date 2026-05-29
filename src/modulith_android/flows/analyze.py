"""Pipeline orchestration: parse -> compute -> write."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from ..analyzers import dagp_ingest, visibility_audit
from ..common.paths import discover_modules
from ..core.cascades import used_by_transitive_sets
from ..core.cycles import find_cycles
from ..core.metrics import depends_on, used_by_direct
from ..core.model import MetricBundle
from ..core.violations import find_violations
from ..parsers.gradle_modules import parse
from ..reports.html import write_html
from ..reports.json_export import write_json


def run(repo_root: Path, out_dir: Path) -> dict[str, Path]:
    modules = discover_modules(repo_root)
    snapshot = parse(repo_root, modules)
    violations = find_violations(snapshot)
    transitive_sets = used_by_transitive_sets(snapshot)
    unused_project_deps = dagp_ingest.load(repo_root)
    visibility_findings = visibility_audit.run(repo_root, all_modules=modules)

    bundle = MetricBundle(
        used_by_direct=used_by_direct(snapshot),
        used_by_transitive={m: len(s) for m, s in transitive_sets.items()},
        used_by_transitive_sets=transitive_sets,
        depends_on=depends_on(snapshot),
        violations=violations,
        violations_out=dict(Counter(edge.source for edge in violations)),
        cycles=find_cycles(snapshot),
        unused_project_deps=unused_project_deps,
        visibility_audit=visibility_findings,
    )

    json_path = write_json(out_dir, snapshot, bundle)
    html_path = write_html(out_dir, snapshot, bundle)
    return {"json": json_path, "html": html_path}
