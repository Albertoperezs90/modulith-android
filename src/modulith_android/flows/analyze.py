"""Pipeline orchestration: parse -> compute -> write."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from ..analyzers import (
    signature_index,
    unused_module_deps,
    visibility_audit,
)
from ..analyzers import (
    sticky_rules as sticky_rules_module,
)
from ..common.paths import discover_modules
from ..config import ModulithConfig
from ..core.cascades import used_by_transitive_sets
from ..core.cycles import find_cycles
from ..core.metrics import depends_on, used_by_direct
from ..core.model import MetricBundle
from ..core.violations import find_violations
from ..parsers.gradle_modules import parse
from ..progress import Progress
from ..reports.html import write_html
from ..reports.json_export import write_json


def run(
    repo_root: Path,
    out_dir: Path,
    config: ModulithConfig,
    *,
    progress: Progress | None = None,
    visibility_bucket_filter: str | None = None,
) -> dict[str, Path]:
    """Run the full analysis pipeline.

    ``progress`` is optional; when omitted the run is silent (suitable for
    library callers). The CLI always passes a ``Progress`` so users see
    per-phase feedback. The pipeline assumes the caller has already
    emitted phase 1 (``reading modulith.toml``) before calling ``run``.

    ``visibility_bucket_filter`` (Proposal C12) optionally narrows the
    visibility audit's per-module findings to candidate rows in the
    named confidence bucket (``ready_to_flip`` /
    ``needs_scope_expansion`` / ``needs_review``). Non-candidate rows
    are dropped from the report while the filter is active. ``None``
    (the default) leaves the audit output untouched. The bucket
    summary table is also rebuilt off the filtered findings so it
    reflects whatever the user is currently looking at.
    """
    # Phase 2 — settings.gradle parsing.
    modules = discover_modules(repo_root)
    if progress is not None:
        progress.step(
            "parsing settings.gradle",
            suffix=f"- {len(modules)} modules found",
        )

    # Phase 3 — per-module build-file edge extraction.
    snapshot = parse(repo_root, modules)
    if progress is not None:
        progress.step(
            f"parsing {len(modules)} build files",
            suffix=(
                f"- {len(snapshot.edges)} main edges, "
                f"{len(snapshot.test_edges)} test/flavor edges"
            ),
        )

    # Phase 4 — cycles, violations, cascades, metrics.
    forbidden_pairs = config.violations_as_frozenset()
    violations = find_violations(snapshot, forbidden_pairs)
    transitive_sets = used_by_transitive_sets(snapshot)
    cycles = find_cycles(snapshot)
    if progress is not None:
        progress.step(
            "computing cycles, violations, cascades, metrics",
            suffix=f"- {len(cycles)} cycles, {len(violations)} violations",
        )

    # Phase 5 — signature index (Proposal A1 reverse-edge graph). Built
    # separately so ``--quiet`` still suppresses the per-phase line and
    # the ``[N/M]`` counter stays meaningful. The graph itself is also
    # built inside ``visibility_audit.run``; we surface this step so the
    # user sees the work happening on large repos where the scan can
    # dominate the visibility audit's wall-clock cost.
    if config.visibility.target_modules:
        signature_graph = signature_index.build_graph(
            repo_root, config.visibility.target_modules
        )
    else:
        signature_graph = {}
    if progress is not None:
        progress.step(
            "building signature index",
            suffix=f"- {len(signature_graph)} referenced types",
        )

    # Phase 6 — visibility audit (optional). Merge the user-defined
    # sticky-public rules (if any) with the default annotation-processor
    # rule pack before invoking the audit. Passing ``()`` would disable
    # sticky rules entirely; we always keep the default pack.
    user_sticky_rules = tuple(
        sticky_rules_module.StickyRule(
            annotation_fqn=entry.annotation,
            relationship=entry.relationship,  # type: ignore[arg-type]
            condition=entry.condition,
        )
        for entry in config.sticky_public.rules
    )
    merged_sticky_rules = sticky_rules_module.merge_rules(user_sticky_rules)
    if config.visibility.target_modules:
        visibility_findings = visibility_audit.run(
            repo_root,
            target_modules=config.visibility.target_modules,
            all_modules=modules,
            root_package=config.scan.root_package,
            sticky_rules=merged_sticky_rules,
        )
    else:
        visibility_findings = {}
    if visibility_bucket_filter is not None:
        visibility_findings = {
            module: [
                f
                for f in findings
                if f.confidence_bucket == visibility_bucket_filter
            ]
            for module, findings in visibility_findings.items()
        }
    if progress is not None:
        visibility_total = sum(len(v) for v in visibility_findings.values())
        suffix = f"- {visibility_total} findings"
        if visibility_bucket_filter is not None:
            suffix += f" (filtered to bucket={visibility_bucket_filter})"
        progress.step(
            f"scanning visibility ({len(config.visibility.target_modules)} modules)",
            suffix=suffix,
        )

    # Phase 6 — unused module deps.
    unused_deps = unused_module_deps.run(repo_root, modules)
    if progress is not None:
        progress.step(
            f"scanning unused module deps ({len(modules)} modules)",
            suffix=f"- {len(unused_deps)} findings",
        )

    bundle = MetricBundle(
        used_by_direct=used_by_direct(snapshot),
        used_by_transitive={m: len(s) for m, s in transitive_sets.items()},
        used_by_transitive_sets=transitive_sets,
        depends_on=depends_on(snapshot),
        violations=violations,
        violations_out=dict(Counter(edge.source for edge in violations)),
        cycles=cycles,
        unused_module_deps=unused_deps,
        visibility_audit=visibility_findings,
    )

    # Phase 7 — render HTML + JSON.
    json_path = write_json(out_dir, snapshot, bundle)
    html_path = write_html(out_dir, snapshot, bundle, list(config.layers.names))
    if progress is not None:
        try:
            size_kb = html_path.stat().st_size / 1024
            size_text = f"{size_kb:.0f} KB"
        except OSError:
            size_text = "?"
        progress.step("rendering HTML", suffix=f"- {html_path} ({size_text})")
    return {"json": json_path, "html": html_path}
