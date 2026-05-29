from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path

from modulith_android.core.model import (
    Edge,
    GraphSnapshot,
    MetricBundle,
    UnusedModuleDepFinding,
    VisibilityFinding,
)
from modulith_android.reports.html import write_html

_DEFAULT_LAYERS = ["core", "data", "feature", "app"]


def _extract_payload(html: str) -> dict:
    match = re.search(
        r'<script type="application/json" id="data">(.+?)</script>',
        html,
        re.DOTALL,
    )
    assert match is not None
    return json.loads(match.group(1))


def _bundle(
    used_by_direct: dict[str, int],
    used_by_transitive: dict[str, int],
    depends_on: dict[str, int],
    violations: list[Edge] | None = None,
    violations_out: dict[str, int] | None = None,
    cycles: list[list[str]] | None = None,
    used_by_transitive_sets: dict[str, list[str]] | None = None,
    unused_module_deps: list[UnusedModuleDepFinding] | None = None,
    visibility_audit: dict[str, list[VisibilityFinding]] | None = None,
) -> MetricBundle:
    return MetricBundle(
        used_by_direct=used_by_direct,
        used_by_transitive=used_by_transitive,
        used_by_transitive_sets=used_by_transitive_sets or {},
        depends_on=depends_on,
        violations=violations or [],
        violations_out=violations_out or {},
        cycles=cycles or [],
        unused_module_deps=unused_module_deps or [],
        visibility_audit=visibility_audit or {},
    )


class WriteHtmlTest(unittest.TestCase):
    def test_payload_includes_adjacency_for_each_module(self):
        snapshot = GraphSnapshot(
            modules=[":app", ":core:logger", ":data:plan", ":feature:feed"],
            edges=[
                Edge(":app", ":feature:feed"),
                Edge(":feature:feed", ":data:plan"),
                Edge(":data:plan", ":core:logger"),
            ],
        )
        bundle = _bundle(
            used_by_direct={":core:logger": 1, ":data:plan": 1, ":feature:feed": 1, ":app": 0},
            used_by_transitive={":core:logger": 3, ":data:plan": 2, ":feature:feed": 1, ":app": 0},
            depends_on={":core:logger": 0, ":data:plan": 1, ":feature:feed": 1, ":app": 1},
            used_by_transitive_sets={
                ":core:logger": [":app", ":data:plan", ":feature:feed"],
                ":data:plan": [":app", ":feature:feed"],
                ":feature:feed": [":app"],
                ":app": [],
            },
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = write_html(Path(tmp), snapshot, bundle, _DEFAULT_LAYERS)
            self.assertEqual(path.name, "module-graph.html")
            payload = _extract_payload(path.read_text())
        logger_adj = payload["adjacency"][":core:logger"]
        self.assertEqual(logger_adj["depends_on"], [])
        self.assertEqual(logger_adj["used_by_direct"], [":data:plan"])
        self.assertEqual(
            set(logger_adj["used_by_transitive"]),
            {":app", ":data:plan", ":feature:feed"},
        )
        app_adj = payload["adjacency"][":app"]
        self.assertEqual(app_adj["depends_on"], [":feature:feed"])
        self.assertEqual(app_adj["used_by_direct"], [])

    def test_loads_mermaid_on_demand(self):
        snapshot = GraphSnapshot(modules=[":a"], edges=[])
        bundle = _bundle(
            used_by_direct={":a": 0},
            used_by_transitive={":a": 0},
            depends_on={":a": 0},
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = write_html(Path(tmp), snapshot, bundle, _DEFAULT_LAYERS)
            html = path.read_text()
        self.assertIn("startOnLoad: false", html)
        self.assertIn("mermaid.render", html)

    def test_payload_includes_unused_module_deps(self):
        snapshot = GraphSnapshot(
            modules=[":app", ":core:logger", ":core:utils", ":data:plan"],
            edges=[],
        )
        bundle = _bundle(
            used_by_direct={":app": 0, ":core:logger": 0, ":core:utils": 0, ":data:plan": 0},
            used_by_transitive={
                ":app": 0,
                ":core:logger": 0,
                ":core:utils": 0,
                ":data:plan": 0,
            },
            depends_on={":app": 0, ":core:logger": 0, ":core:utils": 0, ":data:plan": 0},
            unused_module_deps=[
                UnusedModuleDepFinding(
                    consumer=":core:logger",
                    declared=":core:utils",
                    configuration="implementation",
                    severity="unused",
                ),
                UnusedModuleDepFinding(
                    consumer=":data:plan",
                    declared=":core:logger",
                    configuration="api",
                    severity="unused_api_passthrough",
                ),
            ],
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = write_html(Path(tmp), snapshot, bundle, _DEFAULT_LAYERS)
            payload = _extract_payload(path.read_text())
        self.assertIn("unused_module_deps", payload)
        self.assertEqual(len(payload["unused_module_deps"]), 2)
        consumers = {row["consumer"] for row in payload["unused_module_deps"]}
        self.assertEqual(consumers, {":core:logger", ":data:plan"})
        logger_row = next(
            row for row in payload["unused_module_deps"] if row["consumer"] == ":core:logger"
        )
        self.assertEqual(logger_row["declared"], ":core:utils")
        self.assertEqual(logger_row["consumer_layer"], "core")
        self.assertEqual(logger_row["declared_layer"], "core")
        self.assertEqual(logger_row["configuration"], "implementation")
        self.assertEqual(logger_row["severity"], "unused")
        api_row = next(
            row for row in payload["unused_module_deps"] if row["consumer"] == ":data:plan"
        )
        self.assertEqual(api_row["severity"], "unused_api_passthrough")
        self.assertEqual(payload["summary"]["unused_module_deps_count"], 2)

    def test_unused_tab_label_is_module_dependencies(self):
        snapshot = GraphSnapshot(modules=[":a"], edges=[])
        bundle = _bundle(
            used_by_direct={":a": 0},
            used_by_transitive={":a": 0},
            depends_on={":a": 0},
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = write_html(Path(tmp), snapshot, bundle, _DEFAULT_LAYERS)
            html = path.read_text()
        self.assertIn(">Unused module dependencies<", html)
        # Old DAGP-era label must be gone.
        self.assertNotIn(">Unused deps<", html)
        self.assertNotIn("Dependency Analysis Gradle Plugin", html)

    def test_payload_includes_visibility_audit(self):
        snapshot = GraphSnapshot(modules=[":core:logger"], edges=[])
        bundle = _bundle(
            used_by_direct={":core:logger": 0},
            used_by_transitive={":core:logger": 0},
            depends_on={":core:logger": 0},
            visibility_audit={
                ":core:logger": [
                    VisibilityFinding(
                        module=":core:logger",
                        package="com.example.logger",
                        simple_name="A",
                        kind="class",
                        file_path="core/logger/src/main/java/com/example/logger/A.kt",
                        line=3,
                        classification="internalize_candidate",
                        evidence="0 imports across repo",
                    ),
                ]
            },
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = write_html(Path(tmp), snapshot, bundle, _DEFAULT_LAYERS)
            payload = _extract_payload(path.read_text())
        self.assertIn("visibility_audit", payload)
        self.assertEqual(len(payload["visibility_audit"]), 1)
        row = payload["visibility_audit"][0]
        self.assertEqual(row["simple_name"], "A")
        self.assertEqual(row["classification"], "internalize_candidate")
        self.assertEqual(row["module_layer"], "core")
        self.assertEqual(payload["summary"]["visibility_total"], 1)
        self.assertEqual(
            payload["summary"]["visibility_counts"], {"internalize_candidate": 1}
        )
        self.assertEqual(payload["visibility_modules"], [":core:logger"])

    def test_html_has_tab_navigation_with_all_six_sections(self):
        snapshot = GraphSnapshot(modules=[":a"], edges=[])
        bundle = _bundle(
            used_by_direct={":a": 0},
            used_by_transitive={":a": 0},
            depends_on={":a": 0},
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = write_html(Path(tmp), snapshot, bundle, _DEFAULT_LAYERS)
            html = path.read_text()
        self.assertIn('<nav id="tabs"', html)
        for tab_name in ("overview", "rankings", "violations", "cycles", "unused", "visibility"):
            self.assertIn(f'data-tab="{tab_name}"', html)

    def test_focused_subgraph_sanitizes_node_ids(self):
        snapshot = GraphSnapshot(modules=[":a"], edges=[])
        bundle = _bundle(
            used_by_direct={":a": 0},
            used_by_transitive={":a": 0},
            depends_on={":a": 0},
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = write_html(Path(tmp), snapshot, bundle, _DEFAULT_LAYERS)
            html = path.read_text()
        self.assertIn("p.replace(/[^A-Za-z0-9]/g, '_')", html)
        self.assertNotIn("`  ${modulePath}[\"${modulePath}\"]:::focal`", html)

    def test_layer_css_and_buttons_are_dynamic(self):
        snapshot = GraphSnapshot(modules=[":a"], edges=[])
        bundle = _bundle(
            used_by_direct={":a": 0},
            used_by_transitive={":a": 0},
            depends_on={":a": 0},
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = write_html(Path(tmp), snapshot, bundle, ["domain", "infra", "ui"])
            html = path.read_text()
        # Custom layer names appear in the CSS and in the filter bar.
        self.assertIn(".layer.domain", html)
        self.assertIn(".layer.infra", html)
        self.assertIn(".layer.ui", html)
        self.assertIn('<button data-layer="domain">domain</button>', html)
        self.assertIn('<button data-layer="ui">ui</button>', html)
        # The hard-coded `core`/`data`/`feature`/`app` buttons no longer leak
        # when those layers aren't in the config.
        self.assertNotIn('<button data-layer="core">core</button>', html)


if __name__ == "__main__":
    unittest.main()
