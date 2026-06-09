"""HTML report with a tabbed top-level layout.

Six tabs sit in a sticky bar at the top: Overview, Rankings, Violations,
Cycles, Unused module dependencies, Visibility. The Rankings tab keeps
the table + detail-panel + focused-subgraph experience; everything else
is either a static table or (in Visibility's case) a filterable list of
public declarations the audit analyzer thinks could be narrowed.

The active tab is persisted via ``location.hash`` so the URL is shareable
and reloads land on the same tab.

The ``_TEMPLATE`` constant is a single literal Python string. It is
intentionally kept inline (no Jinja, no .html file) to keep the package
dependency-free.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path

from ..common.paths import layer_of
from ..core.model import GraphSnapshot, MetricBundle


def _adjacency(snapshot: GraphSnapshot, bundle: MetricBundle) -> dict[str, dict[str, list[str]]]:
    deps_out: dict[str, list[str]] = defaultdict(list)
    deps_in: dict[str, list[str]] = defaultdict(list)
    for edge in snapshot.edges:
        deps_out[edge.source].append(edge.target)
        deps_in[edge.target].append(edge.source)
    return {
        m: {
            "depends_on": sorted(deps_out.get(m, [])),
            "used_by_direct": sorted(deps_in.get(m, [])),
            "used_by_transitive": bundle.used_by_transitive_sets.get(m, []),
        }
        for m in snapshot.modules
    }


_BUCKET_ORDER: tuple[str, ...] = (
    "ready_to_flip",
    "needs_scope_expansion",
    "needs_review",
)


def _visibility_rows(
    bundle: MetricBundle,
) -> tuple[list[dict], dict[str, int], list[dict]]:
    """Flatten the per-module audit into a list of report rows, return
    the per-classification totals, and compute the per-module confidence
    bucket counts (Proposal C12).

    The bucket-summary list has one entry per audited module:

    ``{"module": str, "module_layer": str, "ready_to_flip": int,
       "needs_scope_expansion": int, "needs_review": int,
       "candidate_total": int, "other": int}``

    where ``candidate_total`` is the sum of the three bucket counts and
    ``other`` is the number of rows whose classification is not a flip
    candidate (kept so the per-module table can show "X candidates of
    Y total findings"). Modules with zero findings still appear so the
    report doesn't silently drop empty modules.
    """
    rows: list[dict] = []
    counts: Counter[str] = Counter()
    bucket_summary: list[dict] = []
    for module in sorted(bundle.visibility_audit.keys()):
        findings = bundle.visibility_audit[module]
        bucket_counts: Counter[str] = Counter()
        other = 0
        for f in findings:
            rows.append(
                {
                    "module": f.module,
                    "module_layer": layer_of(f.module),
                    "package": f.package,
                    "simple_name": f.simple_name,
                    "kind": f.kind,
                    "file_path": f.file_path,
                    "line": f.line,
                    "classification": f.classification,
                    "evidence": f.evidence,
                    "di_markers": list(f.di_markers),
                    "consumer_modules": list(f.consumer_modules),
                    "member_of": f.member_of,
                    "confidence_bucket": f.confidence_bucket,
                    "holder_chain": [
                        {"holder": e.holder, "member": e.member, "module": e.module}
                        for e in f.holder_chain
                    ],
                }
            )
            counts[f.classification] += 1
            if f.confidence_bucket is not None:
                bucket_counts[f.confidence_bucket] += 1
            else:
                other += 1
        bucket_summary.append(
            {
                "module": module,
                "module_layer": layer_of(module),
                "ready_to_flip": bucket_counts.get("ready_to_flip", 0),
                "needs_scope_expansion": bucket_counts.get(
                    "needs_scope_expansion", 0
                ),
                "needs_review": bucket_counts.get("needs_review", 0),
                "candidate_total": sum(bucket_counts.values()),
                "other": other,
            }
        )
    return rows, dict(counts), bucket_summary


# Known Android layer names get their canonical colour; any extra layer the
# user defines falls through to the neutral palette below.
_LAYER_PALETTE: dict[str, tuple[str, str]] = {
    "app": ("#ddd", "#444"),
    "core": ("#cfe5ff", "#0a3069"),
    "data": ("#ffd8a8", "#7d2f00"),
    "feature": ("#c3f0c5", "#0e4d11"),
}

_LAYER_FALLBACK_PALETTE: tuple[tuple[str, str], ...] = (
    ("#e6e6e6", "#444"),
    ("#dbeafe", "#1e3a8a"),
    ("#fde68a", "#7c3a02"),
    ("#fbcfe8", "#831843"),
    ("#bbf7d0", "#14532d"),
)


def _layer_palette_for(name: str, fallback_index: int) -> tuple[str, str]:
    if name in _LAYER_PALETTE:
        return _LAYER_PALETTE[name]
    return _LAYER_FALLBACK_PALETTE[fallback_index % len(_LAYER_FALLBACK_PALETTE)]


def _layer_css_block(layer_names: list[str]) -> str:
    """Render one ``.layer.<name> { background; color }`` rule per layer."""
    rules: list[str] = []
    fallback_idx = 0
    for name in layer_names:
        bg, fg = _layer_palette_for(name, fallback_idx)
        if name not in _LAYER_PALETTE:
            fallback_idx += 1
        rules.append(f"    .layer.{name}     {{ background: {bg}; color: {fg}; }}")
    return "\n".join(rules)


def _layer_buttons_html(layer_names: list[str]) -> str:
    """Render the Unused-deps filter bar buttons: one ``All`` button plus one
    per layer name in the supplied order."""
    parts = ['<button data-layer="all" class="active">All</button>']
    for name in layer_names:
        parts.append(f'<button data-layer="{name}">{name}</button>')
    return "\n      ".join(parts)


def write_html(
    out_dir: Path,
    snapshot: GraphSnapshot,
    bundle: MetricBundle,
    layer_names: list[str],
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    metrics = [
        {
            "module": m,
            "layer": layer_of(m),
            "used_by_direct": bundle.used_by_direct.get(m, 0),
            "used_by_transitive": bundle.used_by_transitive.get(m, 0),
            "depends_on": bundle.depends_on.get(m, 0),
            "violations_out": bundle.violations_out.get(m, 0),
        }
        for m in snapshot.modules
    ]
    violation_rows = [
        {
            "source": e.source,
            "target": e.target,
            "source_layer": layer_of(e.source),
            "target_layer": layer_of(e.target),
        }
        for e in bundle.violations
    ]
    unused_rows = [
        {
            "consumer": finding.consumer,
            "consumer_layer": layer_of(finding.consumer),
            "declared": finding.declared,
            "declared_layer": layer_of(finding.declared),
            "configuration": finding.configuration,
            "severity": finding.severity,
            "source_sets_checked": list(finding.source_sets_checked),
        }
        for finding in bundle.unused_module_deps
    ]
    unused_total = len(unused_rows)
    visibility_rows, visibility_counts, visibility_bucket_summary = _visibility_rows(
        bundle
    )
    visibility_modules = sorted(bundle.visibility_audit.keys())
    visibility_bucket_totals = {
        bucket: sum(entry[bucket] for entry in visibility_bucket_summary)
        for bucket in _BUCKET_ORDER
    }
    data = {
        "summary": {
            "module_count": len(snapshot.modules),
            "edge_count": len(snapshot.edges),
            "test_edge_count": len(snapshot.test_edges),
            "violation_count": len(bundle.violations),
            "cycle_count": len(bundle.cycles),
            "unused_module_deps_count": unused_total,
            "visibility_total": len(visibility_rows),
            "visibility_counts": visibility_counts,
            "visibility_bucket_totals": visibility_bucket_totals,
        },
        "metrics": metrics,
        "violations": violation_rows,
        "cycles": bundle.cycles,
        "unused_module_deps": unused_rows,
        "adjacency": _adjacency(snapshot, bundle),
        "visibility_audit": visibility_rows,
        "visibility_modules": visibility_modules,
        "visibility_bucket_summary": visibility_bucket_summary,
    }
    path = out_dir / "module-graph.html"
    rendered = (
        _TEMPLATE.replace("__LAYER_CSS__", _layer_css_block(layer_names))
        .replace("__LAYER_BUTTONS__", _layer_buttons_html(layer_names))
        .replace("__DATA__", json.dumps(data))
    )
    path.write_text(rendered)
    return path


_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Module dependency graph</title>
  <style>
    body { font: 14px/1.45 -apple-system, system-ui, sans-serif; margin: 0; padding: 0 24px 32px; color: #1f2328; max-width: 1400px; }
    h1 { margin: 16px 0 4px; }
    h2 { margin-top: 24px; border-bottom: 1px solid #d0d7de; padding-bottom: 4px; }
    h3 { margin: 12px 0 6px; font-size: 14px; }
    .summary { display: flex; gap: 12px; margin: 12px 0 24px; flex-wrap: wrap; }
    .summary div { background: #f6f8fa; border: 1px solid #d0d7de; border-radius: 6px; padding: 8px 12px; min-width: 110px; }
    .summary strong { display: block; font-size: 22px; line-height: 1.1; margin-bottom: 2px; }
    .summary span { color: #656d76; font-size: 12px; }
    input[type=search] { padding: 6px 10px; font: inherit; width: 320px; border: 1px solid #d0d7de; border-radius: 6px; margin: 0 0 8px 8px; vertical-align: middle; }
    select { padding: 6px 10px; font: inherit; border: 1px solid #d0d7de; border-radius: 6px; margin: 0 8px 8px 0; vertical-align: middle; background: white; }
    table { border-collapse: collapse; width: 100%; font-variant-numeric: tabular-nums; }
    th, td { text-align: left; padding: 5px 10px; border-bottom: 1px solid #d0d7de; vertical-align: top; }
    th { cursor: pointer; user-select: none; background: #f6f8fa; position: sticky; top: 0; }
    th.sorted-asc::after  { content: " \\2191"; }
    th.sorted-desc::after { content: " \\2193"; }
    tr.row { cursor: pointer; }
    tr.row:hover { background: #f6f8fa; }
    tr.row.selected { background: #ddf4ff; }
    code { font: 13px/1 ui-monospace, "SF Mono", Menlo, monospace; }
    .layer { display: inline-block; min-width: 56px; padding: 1px 6px; border-radius: 999px; font-size: 11px; font-weight: 600; text-align: center; }
__LAYER_CSS__
    .verdict { display: inline-block; padding: 1px 8px; border-radius: 999px; font-size: 11px; font-weight: 600; }
    .verdict.internalize_candidate { background: #c3f0c5; color: #0e4d11; }
    .verdict.keep_public_contract  { background: #cfe5ff; color: #0a3069; }
    .verdict.di_required           { background: #ffd8a8; color: #7d2f00; }
    .verdict.test_only_consumer    { background: #fff8c5; color: #6c5300; }
    .verdict.star_import_uncertain { background: #ffd8e1; color: #82061e; }
    .verdict.blocked               { background: #ffd8e1; color: #82061e; }
    .verdict.keep_public_sticky    { background: #d0bcff; color: #381e72; }
    .bucket { display: inline-block; padding: 1px 8px; border-radius: 999px; font-size: 11px; font-weight: 600; }
    .bucket.ready_to_flip         { background: #c3f0c5; color: #0e4d11; }
    .bucket.needs_scope_expansion { background: #fff8c5; color: #6c5300; }
    .bucket.needs_review          { background: #ffd8e1; color: #82061e; }
    .bucket.none                  { background: #f0f0f0; color: #656d76; }
    table.bucket-summary td.num { text-align: right; font-variant-numeric: tabular-nums; }
    .holder-chain { margin: 4px 0 0 0; padding: 0 0 0 18px; color: #656d76; font-size: 12px; }
    .holder-chain li { font-family: ui-monospace, "SF Mono", Menlo, monospace; }
    tr.di-member > td:first-child { padding-left: 26px; }
    tr.di-member > td:nth-child(5) code::before { content: "↳ "; color: #656d76; }
    .verdict.unused                 { background: #ffd8e1; color: #82061e; }
    .verdict.unused_api_passthrough { background: #ffd8a8; color: #7d2f00; }
    .verdict.unused_in_tests        { background: #fff8c5; color: #6c5300; }
    .legend { display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 6px 18px; margin: 0 0 16px; padding: 12px 14px; border: 1px solid #d0d7de; border-radius: 6px; background: #f6f8fa; }
    .legend > div { display: flex; align-items: baseline; gap: 10px; }
    .legend dt { margin: 0; flex: 0 0 auto; }
    .legend dd { margin: 0; font-size: 13px; color: #444; }
    nav.section-tabs { display: inline-block; }
    nav.section-tabs button { padding: 6px 12px; margin-right: 4px; font: inherit; cursor: pointer; border: 1px solid #d0d7de; background: #f6f8fa; border-radius: 6px; }
    nav.section-tabs button.active { background: #0969da; color: white; border-color: #0969da; }
    nav#tabs { position: sticky; top: 0; z-index: 10; background: white; padding: 12px 0 8px; margin: 0 -24px 16px; padding-left: 24px; border-bottom: 1px solid #d0d7de; }
    nav#tabs button { padding: 8px 16px; margin-right: 4px; font: inherit; cursor: pointer; border: 1px solid #d0d7de; background: white; border-radius: 6px 6px 0 0; border-bottom: none; position: relative; top: 1px; }
    nav#tabs button.active { background: #0969da; color: white; border-color: #0969da; }
    section[data-tab] { display: none; }
    section[data-tab].active { display: block; }
    .muted { color: #656d76; }
    .split { display: flex; gap: 24px; align-items: flex-start; }
    .table-wrap { flex: 0 0 60%; max-height: 70vh; overflow-y: auto; border: 1px solid #d0d7de; border-radius: 6px; }
    .table-wrap table { margin: 0; }
    .detail { flex: 1; background: #f6f8fa; border: 1px solid #d0d7de; border-radius: 6px; padding: 16px; position: sticky; top: 60px; max-height: 85vh; overflow-y: auto; }
    .detail.empty { color: #656d76; text-align: center; padding: 40px 16px; }
    .detail h2 { margin-top: 0; font-size: 18px; }
    .detail-stats { display: flex; gap: 16px; margin: 8px 0 12px; flex-wrap: wrap; font-size: 13px; }
    .detail-stats div { background: white; border: 1px solid #d0d7de; border-radius: 4px; padding: 4px 8px; }
    .neighbour-list { margin: 0 0 12px; padding: 0; list-style: none; max-height: 200px; overflow-y: auto; border: 1px solid #d0d7de; border-radius: 4px; background: white; }
    .neighbour-list li { padding: 4px 10px; border-bottom: 1px solid #eaeef2; cursor: pointer; font-family: ui-monospace, monospace; font-size: 13px; }
    .neighbour-list li:hover { background: #ddf4ff; }
    .neighbour-list li:last-child { border-bottom: none; }
    .neighbour-list.empty { padding: 8px 10px; color: #656d76; font-style: italic; cursor: default; background: white; }
    .focused-graph { background: white; border: 1px solid #d0d7de; border-radius: 4px; padding: 12px; margin-top: 8px; overflow-x: auto; min-height: 100px; }
    table#violations tr.violation { background: #ffeef0; }
    .cycle { background: #fff8c5; padding: 6px 10px; border-radius: 6px; margin-bottom: 4px; font-family: ui-monospace, monospace; font-size: 13px; }
    .filter-row { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin: 8px 0 12px; }
    .filter-row label { color: #656d76; font-size: 12px; }
    .source-sets { color: #656d76; font-size: 11px; margin-top: 2px; font-family: ui-monospace, "SF Mono", Menlo, monospace; }
  </style>
</head>
<body>
  <h1>Module dependency graph</h1>
  <nav id="tabs" role="tablist">
    <button data-tab="overview" class="active">Overview</button>
    <button data-tab="rankings">Rankings</button>
    <button data-tab="violations">Violations</button>
    <button data-tab="cycles">Cycles</button>
    <button data-tab="unused">Unused module dependencies</button>
    <button data-tab="visibility">Visibility</button>
  </nav>

  <section data-tab="overview" class="active">
    <p class="muted">High-level health of the module graph. Click a tab above for details.</p>
    <div class="summary" id="summary"></div>
    <h2>Visibility audit summary</h2>
    <p class="muted">Per-classification counts across the audited modules. See the Visibility tab for the full list.</p>
    <div class="summary" id="visibility-summary"></div>
  </section>

  <section data-tab="rankings">
    <p class="muted">Click any module to see its dependencies, dependents, and a focused 1-hop subgraph.</p>
    <nav id="ranking-tabs" class="section-tabs">
      <button data-sort="used_by_direct" class="active">Used by (direct)</button>
      <button data-sort="used_by_transitive">Used by (transitive)</button>
      <button data-sort="depends_on">Depends on</button>
    </nav>
    <input type="search" id="filter" placeholder="Filter by module path..." />

    <div class="split">
      <div class="table-wrap">
        <table id="rankings">
          <thead><tr>
            <th data-key="module">Module</th>
            <th data-key="layer">Layer</th>
            <th data-key="used_by_direct">Used by (D)</th>
            <th data-key="used_by_transitive">Used by (T)</th>
            <th data-key="depends_on">Depends on</th>
          </tr></thead>
          <tbody></tbody>
        </table>
      </div>
      <div class="detail empty" id="detail">Click a module to see details.</div>
    </div>
  </section>

  <section data-tab="violations">
    <h2>Layer violations</h2>
    <table id="violations">
      <thead><tr>
        <th>Source</th>
        <th>Layer</th>
        <th>Target</th>
        <th>Layer</th>
      </tr></thead>
      <tbody></tbody>
    </table>
  </section>

  <section data-tab="cycles">
    <h2>Cycles</h2>
    <div id="cycles"></div>
  </section>

  <section data-tab="unused">
    <h2>Unused module dependencies</h2>
    <p class="muted">A <code>project(":...")</code> declaration whose target module's packages are never imported from the consumer's source. Purely textual: reflection, generated code, and dynamically resolved symbols may mask a real dependency &mdash; hand-check before removing. Annotation-processor configurations (<code>ksp</code>, <code>kapt</code>, ...) are skipped entirely.</p>
    <dl class="legend">
      <div><dt><span class="verdict unused">unused</span></dt><dd>Declared on <code>implementation</code> (or a flavor configuration) but no import of the declared module's packages found in the consumer's main source.</dd></div>
      <div><dt><span class="verdict unused_api_passthrough">unused api passthrough</span></dt><dd>Declared on <code>api</code> but the consumer's own source never imports it. May still re-expose the dependency to downstream consumers &mdash; review before removing.</dd></div>
      <div><dt><span class="verdict unused_in_tests">unused in tests</span></dt><dd>Declared on a test configuration (<code>testImplementation</code>, <code>androidTestImplementation</code>, ...) but no test source imports the declared module's packages.</dd></div>
    </dl>
    <nav id="unused-tabs" class="section-tabs">
      __LAYER_BUTTONS__
    </nav>
    <table id="unused-deps">
      <thead><tr>
        <th>Consumer</th>
        <th>Layer</th>
        <th>Declared</th>
        <th>Layer</th>
        <th>Configuration</th>
        <th>Severity</th>
      </tr></thead>
      <tbody></tbody>
    </table>
  </section>

  <section data-tab="visibility">
    <h2>Visibility audit</h2>
    <p class="muted">Top-level public declarations across the audited modules with the analyzer's verdict on whether to narrow each one to <code>internal</code>.</p>
    <dl class="legend">
      <div><dt><span class="verdict internalize_candidate">internalize candidate</span></dt><dd>Zero external references found. Safe-looking flip from <code>public</code> to <code>internal</code>.</dd></div>
      <div><dt><span class="verdict keep_public_contract">keep public contract</span></dt><dd>Real consumers exist outside the declaring module. Leave public.</dd></div>
      <div><dt><span class="verdict di_required">di required</span></dt><dd>Hilt or Koin binding detected. Keep public — flipping would break DI wiring.</dd></div>
      <div><dt><span class="verdict test_only_consumer">test only consumer</span></dt><dd>Referenced only from test sources. Consider moving to a <code>testFixtures</code> source set.</dd></div>
      <div><dt><span class="verdict star_import_uncertain">star import uncertain</span></dt><dd>An <code>import …*</code> covers the package elsewhere. Static analysis cannot prove safety — review by hand.</dd></div>
      <div><dt><span class="verdict blocked">blocked</span></dt><dd>No external references, but another public declaration mentions this type on its signature. Flipping <code>internal</code> here alone would break the holder's public ABI; flip the holder first or both together.</dd></div>
      <div><dt><span class="verdict keep_public_sticky">keep public sticky</span></dt><dd>Pinned by an annotation-processor rule (Room <code>@Entity</code> / <code>@Dao</code>, Moshi <code>@JsonClass(generateAdapter = true)</code>, Hilt <code>@HiltAndroidApp</code> / <code>@Module</code>, ...). Flipping <code>internal</code> would break the generated stub. Override via <code>[sticky_public]</code> in <code>modulith.toml</code> if you need to extend the rule pack.</dd></div>
    </dl>
    <h3>Confidence buckets per module</h3>
    <p class="muted">Counts only apply to candidate rows (<code>internalize_candidate</code> + <code>blocked</code>). <code>ready_to_flip</code> needs no further work; <code>needs_scope_expansion</code> can flip once same-module holders flip with it; <code>needs_review</code> requires manual judgement.</p>
    <table id="visibility-bucket-summary" class="bucket-summary">
      <thead><tr>
        <th>Module</th>
        <th>Layer</th>
        <th>Ready to flip</th>
        <th>Needs scope expansion</th>
        <th>Needs review</th>
        <th>Candidates</th>
        <th>Other findings</th>
      </tr></thead>
      <tbody></tbody>
    </table>
    <h3>Findings</h3>
    <div class="filter-row">
      <label>Module
        <select id="visibility-module-filter"><option value="all">all</option></select>
      </label>
      <label>Classification
        <select id="visibility-classification-filter">
          <option value="all">all</option>
          <option value="internalize_candidate">internalize_candidate</option>
          <option value="blocked">blocked</option>
          <option value="test_only_consumer">test_only_consumer</option>
          <option value="star_import_uncertain">star_import_uncertain</option>
          <option value="di_required">di_required</option>
          <option value="keep_public_sticky">keep_public_sticky</option>
          <option value="keep_public_contract">keep_public_contract</option>
        </select>
      </label>
      <label>Confidence bucket
        <select id="visibility-bucket-filter">
          <option value="all">all</option>
          <option value="ready_to_flip">ready_to_flip</option>
          <option value="needs_scope_expansion">needs_scope_expansion</option>
          <option value="needs_review">needs_review</option>
        </select>
      </label>
      <input type="search" id="visibility-name-filter" placeholder="Filter by symbol or package..." />
      <span class="muted" id="visibility-count"></span>
    </div>
    <table id="visibility">
      <thead><tr>
        <th>Module</th>
        <th>Layer</th>
        <th>Package</th>
        <th>Kind</th>
        <th>Name</th>
        <th>Verdict</th>
        <th>Bucket</th>
        <th>Evidence</th>
        <th>DI markers</th>
        <th>Source</th>
      </tr></thead>
      <tbody></tbody>
    </table>
  </section>

  <script type="application/json" id="data">__DATA__</script>
  <script type="module">
    import mermaid from 'https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.esm.min.mjs';
    mermaid.initialize({ startOnLoad: false, flowchart: { maxEdges: 2000 } });

    const data = JSON.parse(document.getElementById('data').textContent);
    const s = data.summary;
    document.getElementById('summary').innerHTML = `
      <div><strong>${s.module_count}</strong><span>modules</span></div>
      <div><strong>${s.edge_count}</strong><span>main edges</span></div>
      <div><strong>${s.test_edge_count}</strong><span>test / debug / flavor edges</span></div>
      <div><strong>${s.violation_count}</strong><span>layer violations</span></div>
      <div><strong>${s.cycle_count}</strong><span>cycles</span></div>
      <div><strong>${s.unused_module_deps_count}</strong><span>unused module deps</span></div>
      <div><strong>${s.visibility_total}</strong><span>visibility findings</span></div>
    `;

    const vc = s.visibility_counts || {};
    const visOrder = ['internalize_candidate','blocked','test_only_consumer','star_import_uncertain','di_required','keep_public_sticky','keep_public_contract'];
    document.getElementById('visibility-summary').innerHTML = visOrder.map(k => `
      <div><strong>${vc[k] || 0}</strong><span>${k.replace(/_/g,' ')}</span></div>
    `).join('');

    // ---------------------------------------------------------------- tabs
    const tabButtons = document.querySelectorAll('#tabs button');
    const sections = document.querySelectorAll('section[data-tab]');
    function showTab(name) {
      tabButtons.forEach(b => b.classList.toggle('active', b.dataset.tab === name));
      sections.forEach(sec => sec.classList.toggle('active', sec.dataset.tab === name));
      if (location.hash !== '#' + name) {
        history.replaceState(null, '', '#' + name);
      }
    }
    tabButtons.forEach(btn => btn.addEventListener('click', () => showTab(btn.dataset.tab)));
    const initial = (location.hash || '#overview').slice(1);
    if ([...tabButtons].some(b => b.dataset.tab === initial)) {
      showTab(initial);
    } else {
      showTab('overview');
    }

    // ------------------------------------------------------------ rankings
    let sortKey = 'used_by_direct';
    let sortDir = 'desc';
    let selectedModule = null;
    const rankingsBody = document.querySelector('#rankings tbody');

    function renderRankings() {
      const filter = document.getElementById('filter').value.toLowerCase();
      const rows = data.metrics
        .filter(m => !filter || m.module.toLowerCase().includes(filter))
        .sort((a, b) => {
          const av = a[sortKey], bv = b[sortKey];
          if (av === bv) return a.module.localeCompare(b.module);
          if (typeof av === 'number') return sortDir === 'desc' ? bv - av : av - bv;
          return sortDir === 'desc' ? String(bv).localeCompare(av) : String(av).localeCompare(bv);
        });
      rankingsBody.innerHTML = rows.map(m => `
        <tr class="row ${m.module === selectedModule ? 'selected' : ''}" data-module="${m.module}">
          <td><code>${m.module}</code></td>
          <td><span class="layer ${m.layer}">${m.layer}</span></td>
          <td>${m.used_by_direct}</td>
          <td>${m.used_by_transitive}</td>
          <td>${m.depends_on}</td>
        </tr>
      `).join('');
      document.querySelectorAll('#rankings th').forEach(th => {
        th.classList.toggle('sorted-asc', th.dataset.key === sortKey && sortDir === 'asc');
        th.classList.toggle('sorted-desc', th.dataset.key === sortKey && sortDir === 'desc');
      });
      document.querySelectorAll('#ranking-tabs button').forEach(b => {
        b.classList.toggle('active', b.dataset.sort === sortKey);
      });
      document.querySelectorAll('#rankings tr.row').forEach(tr => {
        tr.addEventListener('click', () => selectModule(tr.dataset.module));
      });
    }

    async function selectModule(modulePath) {
      selectedModule = modulePath;
      document.querySelectorAll('#rankings tr.row').forEach(tr => {
        tr.classList.toggle('selected', tr.dataset.module === modulePath);
      });
      const metric = data.metrics.find(m => m.module === modulePath);
      const adj = data.adjacency[modulePath] || { depends_on: [], used_by_direct: [], used_by_transitive: [] };
      const detail = document.getElementById('detail');
      detail.classList.remove('empty');

      const renderList = (label, items) => {
        if (!items.length) return `<h3>${label} <span class="muted">(0)</span></h3><ul class="neighbour-list empty">None.</ul>`;
        return `<h3>${label} <span class="muted">(${items.length})</span></h3>
          <ul class="neighbour-list">
            ${items.map(m => `<li data-module="${m}"><code>${m}</code></li>`).join('')}
          </ul>`;
      };

      detail.innerHTML = `
        <h2><code>${modulePath}</code></h2>
        <div class="detail-stats">
          <div><span class="layer ${metric.layer}">${metric.layer}</span></div>
          <div>Used by direct: <strong>${metric.used_by_direct}</strong></div>
          <div>Used by transitive: <strong>${metric.used_by_transitive}</strong></div>
          <div>Depends on: <strong>${metric.depends_on}</strong></div>
        </div>
        ${renderList('Depends on', adj.depends_on)}
        ${renderList('Used by (direct)', adj.used_by_direct)}
        ${renderList('Used by (transitive)', adj.used_by_transitive)}
        <h3>Focused subgraph (1-hop neighbourhood)</h3>
        <div class="focused-graph" id="focused-graph"></div>
      `;

      detail.querySelectorAll('.neighbour-list li').forEach(li => {
        li.addEventListener('click', () => selectModule(li.dataset.module));
      });

      // Module paths like ":core:logger" contain colons that Mermaid
      // treats as reserved, so we sanitize them into node IDs and keep
      // the original path as the visible label.
      const nodeId = (p) => 'n' + p.replace(/[^A-Za-z0-9]/g, '_');
      const allNodes = new Set([modulePath, ...adj.depends_on, ...adj.used_by_direct]);
      const lines = ['graph LR'];
      allNodes.forEach(m => {
        const suffix = m === modulePath ? ':::focal' : '';
        lines.push(`  ${nodeId(m)}["${m}"]${suffix}`);
      });
      adj.depends_on.forEach(t => lines.push(`  ${nodeId(modulePath)} --> ${nodeId(t)}`));
      adj.used_by_direct.forEach(s => lines.push(`  ${nodeId(s)} --> ${nodeId(modulePath)}`));
      lines.push('  classDef focal fill:#fff8c5,stroke:#9a6700,stroke-width:2px;');
      const graphSrc = lines.join('\\n');
      try {
        const { svg } = await mermaid.render(`focused-${Date.now()}`, graphSrc);
        document.getElementById('focused-graph').innerHTML = svg;
      } catch (err) {
        document.getElementById('focused-graph').innerHTML = `<p class="muted">Could not render subgraph: ${err.message}</p>`;
      }
    }

    document.querySelectorAll('#rankings th').forEach(th => {
      th.addEventListener('click', () => {
        if (sortKey === th.dataset.key) {
          sortDir = sortDir === 'desc' ? 'asc' : 'desc';
        } else {
          sortKey = th.dataset.key;
          sortDir = typeof data.metrics[0][sortKey] === 'number' ? 'desc' : 'asc';
        }
        renderRankings();
      });
    });
    document.querySelectorAll('#ranking-tabs button').forEach(btn => {
      btn.addEventListener('click', () => {
        sortKey = btn.dataset.sort;
        sortDir = 'desc';
        renderRankings();
      });
    });
    document.getElementById('filter').addEventListener('input', renderRankings);
    renderRankings();

    // ---------------------------------------------------------- violations
    document.querySelector('#violations tbody').innerHTML = data.violations.map(v => `
      <tr class="violation">
        <td><code>${v.source}</code></td>
        <td><span class="layer ${v.source_layer}">${v.source_layer}</span></td>
        <td><code>${v.target}</code></td>
        <td><span class="layer ${v.target_layer}">${v.target_layer}</span></td>
      </tr>
    `).join('') || '<tr><td colspan="4" class="muted">No layer violations.</td></tr>';

    // -------------------------------------------------------------- cycles
    document.getElementById('cycles').innerHTML = data.cycles.length
      ? data.cycles.map(c => `<div class="cycle">${c.join(' \\u2192 ')} \\u2192 ${c[0]}</div>`).join('')
      : '<p class="muted">No cycles detected.</p>';

    // ---------------------------------------------------------- unused deps
    let unusedLayer = 'all';
    const unusedBody = document.querySelector('#unused-deps tbody');
    function escapeHtml(s) {
      return String(s).replace(/[&<>"']/g, c => ({ '&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;' }[c]));
    }
    function renderUnused() {
      const rows = data.unused_module_deps.filter(r => unusedLayer === 'all' || r.consumer_layer === unusedLayer);
      unusedBody.innerHTML = rows.length ? rows.map(r => {
        const sets = (r.source_sets_checked || []).map(escapeHtml).join(', ');
        const setsMarkup = sets ? `<div class="source-sets">scanned: ${sets}</div>` : '';
        return `
        <tr>
          <td><code>${escapeHtml(r.consumer)}</code></td>
          <td><span class="layer ${r.consumer_layer}">${r.consumer_layer}</span></td>
          <td><code>${escapeHtml(r.declared)}</code></td>
          <td><span class="layer ${r.declared_layer}">${r.declared_layer}</span></td>
          <td><code>${escapeHtml(r.configuration)}</code>${setsMarkup}</td>
          <td><span class="verdict ${r.severity}">${r.severity.replace(/_/g,' ')}</span></td>
        </tr>
      `;
      }).join('') : `<tr><td colspan="6" class="muted">No unused module dependencies for layer = ${unusedLayer}.</td></tr>`;
      document.querySelectorAll('#unused-tabs button').forEach(b => {
        b.classList.toggle('active', b.dataset.layer === unusedLayer);
      });
    }
    document.querySelectorAll('#unused-tabs button').forEach(btn => {
      btn.addEventListener('click', () => {
        unusedLayer = btn.dataset.layer;
        renderUnused();
      });
    });
    renderUnused();

    // ---------------------------------------------------------- visibility
    const visibilityModuleFilter = document.getElementById('visibility-module-filter');
    const visibilityClassFilter = document.getElementById('visibility-classification-filter');
    const visibilityBucketFilter = document.getElementById('visibility-bucket-filter');
    const visibilityNameFilter = document.getElementById('visibility-name-filter');
    const visibilityCount = document.getElementById('visibility-count');
    const visibilityBody = document.querySelector('#visibility tbody');
    const visibilityBucketSummaryBody = document.querySelector('#visibility-bucket-summary tbody');
    (data.visibility_modules || []).forEach(m => {
      const opt = document.createElement('option');
      opt.value = m;
      opt.textContent = m;
      visibilityModuleFilter.appendChild(opt);
    });
    const bucketSummary = data.visibility_bucket_summary || [];
    visibilityBucketSummaryBody.innerHTML = bucketSummary.length ? bucketSummary.map(b => `
      <tr>
        <td><code>${escapeHtml(b.module)}</code></td>
        <td><span class="layer ${b.module_layer}">${b.module_layer}</span></td>
        <td class="num"><span class="bucket ready_to_flip">${b.ready_to_flip}</span></td>
        <td class="num"><span class="bucket needs_scope_expansion">${b.needs_scope_expansion}</span></td>
        <td class="num"><span class="bucket needs_review">${b.needs_review}</span></td>
        <td class="num"><strong>${b.candidate_total}</strong></td>
        <td class="num muted">${b.other}</td>
      </tr>
    `).join('') : '<tr><td colspan="7" class="muted">No audited modules.</td></tr>';
    function renderVisibility() {
      const moduleFilter = visibilityModuleFilter.value;
      const classFilter = visibilityClassFilter.value;
      const bucketFilter = visibilityBucketFilter.value;
      const nameFilter = visibilityNameFilter.value.toLowerCase();
      const rows = (data.visibility_audit || []).filter(r => {
        if (moduleFilter !== 'all' && r.module !== moduleFilter) return false;
        if (classFilter !== 'all' && r.classification !== classFilter) return false;
        if (bucketFilter !== 'all' && r.confidence_bucket !== bucketFilter) return false;
        if (nameFilter && !(`${r.package}.${r.simple_name}`.toLowerCase().includes(nameFilter))) return false;
        return true;
      });
      visibilityCount.textContent = `${rows.length} finding(s)`;
      visibilityBody.innerHTML = rows.length ? rows.map(r => {
        const chain = r.holder_chain || [];
        const chainMarkup = chain.length
          ? `<ul class="holder-chain">${chain.map(e => `<li>${escapeHtml(e.module)} <code>${escapeHtml(e.member)}</code></li>`).join('')}</ul>`
          : '';
        const rowClass = r.member_of ? 'di-member' : '';
        const bucket = r.confidence_bucket;
        const bucketCell = bucket
          ? `<span class="bucket ${bucket}">${bucket.replace(/_/g,' ')}</span>`
          : `<span class="bucket none">&mdash;</span>`;
        return `
        <tr class="${rowClass}">
          <td><code>${escapeHtml(r.module)}</code></td>
          <td><span class="layer ${r.module_layer}">${r.module_layer}</span></td>
          <td><code>${escapeHtml(r.package)}</code></td>
          <td>${escapeHtml(r.kind)}</td>
          <td><code>${escapeHtml(r.simple_name)}</code></td>
          <td><span class="verdict ${r.classification}">${r.classification.replace(/_/g,' ')}</span></td>
          <td>${bucketCell}</td>
          <td>${escapeHtml(r.evidence)}${chainMarkup}</td>
          <td>${(r.di_markers || []).map(escapeHtml).join(', ')}</td>
          <td><code>${escapeHtml(r.file_path)}:${r.line}</code></td>
        </tr>
      `;
      }).join('') : '<tr><td colspan="10" class="muted">No visibility findings match the current filters.</td></tr>';
    }
    visibilityModuleFilter.addEventListener('change', renderVisibility);
    visibilityClassFilter.addEventListener('change', renderVisibility);
    visibilityBucketFilter.addEventListener('change', renderVisibility);
    visibilityNameFilter.addEventListener('input', renderVisibility);
    renderVisibility();
  </script>
</body>
</html>
"""
