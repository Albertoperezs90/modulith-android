"""module-metrics.json emitter."""

from __future__ import annotations

import json
from pathlib import Path

from ..core.model import GraphSnapshot, MetricBundle


def write_json(out_dir: Path, snapshot: GraphSnapshot, bundle: MetricBundle) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / "module-metrics.json"

    metrics = {
        module: {
            "used_by_direct": bundle.used_by_direct.get(module, 0),
            "used_by_transitive": bundle.used_by_transitive.get(module, 0),
            "depends_on": bundle.depends_on.get(module, 0),
            "violations_out": bundle.violations_out.get(module, 0),
        }
        for module in snapshot.modules
    }

    unused_project_deps = {
        module: [
            {
                "target": dep.target_module,
                "configuration": dep.configuration,
                "reason": dep.reason,
            }
            for dep in deps
        ]
        for module, deps in bundle.unused_project_deps.items()
    }

    visibility_audit = {
        module: [
            {
                "module": finding.module,
                "package": finding.package,
                "simple_name": finding.simple_name,
                "kind": finding.kind,
                "file_path": finding.file_path,
                "line": finding.line,
                "classification": finding.classification,
                "evidence": finding.evidence,
                "di_markers": list(finding.di_markers),
                "consumer_modules": list(finding.consumer_modules),
            }
            for finding in findings
        ]
        for module, findings in bundle.visibility_audit.items()
    }

    payload = {
        "modules": snapshot.modules,
        "edges": [{"from": e.source, "to": e.target} for e in snapshot.edges],
        "test_edges": [{"from": e.source, "to": e.target} for e in snapshot.test_edges],
        "metrics": metrics,
        "violations": [{"from": e.source, "to": e.target} for e in bundle.violations],
        "cycles": bundle.cycles,
        "unused_project_deps": unused_project_deps,
        "visibility_audit": visibility_audit,
    }
    target.write_text(json.dumps(payload, indent=2, sort_keys=False) + "\n")
    return target
