from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

from modulith_android.analyzers import dagp_ingest
from modulith_android.core.model import UnusedDep


def _write_report(repo_root: Path, payload: dict) -> Path:
    report_dir = repo_root / "build" / "reports" / "dependency-analysis"
    report_dir.mkdir(parents=True, exist_ok=True)
    report = report_dir / "build-health-report.json"
    report.write_text(json.dumps(payload))
    return report


class DagpIngestTest(unittest.TestCase):
    def test_extracts_unused_project_dependencies(self):
        payload = {
            "projectAdvice": [
                {
                    "projectPath": ":core:logger",
                    "dependencyAdvice": [
                        {
                            "coordinates": {"type": "project", "identifier": ":core:utils"},
                            "fromConfiguration": "implementation",
                            "toConfiguration": None,
                        }
                    ],
                }
            ]
        }
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_report(repo, payload)
            result = dagp_ingest.load(repo)
        self.assertIn(":core:logger", result)
        self.assertEqual(len(result[":core:logger"]), 1)
        dep = result[":core:logger"][0]
        self.assertIsInstance(dep, UnusedDep)
        self.assertEqual(dep.target_module, ":core:utils")
        self.assertEqual(dep.configuration, "implementation")
        self.assertIn("implementation", dep.reason)

    def test_filters_out_external_libraries(self):
        payload = {
            "projectAdvice": [
                {
                    "projectPath": ":data:plan",
                    "dependencyAdvice": [
                        {
                            "coordinates": {
                                "type": "module",
                                "identifier": "com.squareup.okhttp3:okhttp",
                            },
                            "fromConfiguration": "implementation",
                            "toConfiguration": None,
                        },
                        {
                            "coordinates": {"type": "project", "identifier": ":core:network"},
                            "fromConfiguration": "api",
                            "toConfiguration": None,
                        },
                    ],
                }
            ]
        }
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_report(repo, payload)
            result = dagp_ingest.load(repo)
        self.assertEqual(list(result.keys()), [":data:plan"])
        targets = [dep.target_module for dep in result[":data:plan"]]
        self.assertEqual(targets, [":core:network"])

    def test_ignores_changed_dependencies_only_unused(self):
        # A "changed" advice has BOTH fromConfiguration and toConfiguration set.
        # Only fromConfiguration set + toConfiguration null means "unused".
        payload = {
            "projectAdvice": [
                {
                    "projectPath": ":feature:feed",
                    "dependencyAdvice": [
                        {
                            "coordinates": {"type": "project", "identifier": ":core:logger"},
                            "fromConfiguration": "api",
                            "toConfiguration": "implementation",
                        },
                        {
                            "coordinates": {"type": "project", "identifier": ":core:utils"},
                            "fromConfiguration": "implementation",
                            "toConfiguration": None,
                        },
                    ],
                }
            ]
        }
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_report(repo, payload)
            result = dagp_ingest.load(repo)
        self.assertEqual([dep.target_module for dep in result[":feature:feed"]], [":core:utils"])

    def test_uses_explicit_reason_when_provided(self):
        payload = {
            "projectAdvice": [
                {
                    "projectPath": ":core:network",
                    "dependencyAdvice": [
                        {
                            "coordinates": {"type": "project", "identifier": ":core:logger"},
                            "fromConfiguration": "implementation",
                            "toConfiguration": None,
                            "reason": "no compile-time references in main source set",
                        }
                    ],
                }
            ]
        }
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_report(repo, payload)
            result = dagp_ingest.load(repo)
        self.assertEqual(
            result[":core:network"][0].reason,
            "no compile-time references in main source set",
        )

    def test_skips_projects_with_no_unused_findings(self):
        payload = {
            "projectAdvice": [
                {"projectPath": ":app", "dependencyAdvice": []},
                {
                    "projectPath": ":core:logger",
                    "dependencyAdvice": [
                        {
                            "coordinates": {"type": "project", "identifier": ":core:utils"},
                            "fromConfiguration": "implementation",
                            "toConfiguration": None,
                        }
                    ],
                },
            ]
        }
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_report(repo, payload)
            result = dagp_ingest.load(repo)
        self.assertEqual(list(result.keys()), [":core:logger"])

    def test_missing_report_returns_empty_dict_with_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            buf = io.StringIO()
            with redirect_stderr(buf):
                result = dagp_ingest.load(repo)
        self.assertEqual(result, {})
        self.assertIn("build-health-report.json", buf.getvalue())
        self.assertIn("buildHealth", buf.getvalue())

    def test_handles_identifier_starting_with_colon_without_explicit_type(self):
        # Older plugin versions may omit the `type` field; identifier starting
        # with `:` is the fallback signal for a project coordinate.
        payload = {
            "projectAdvice": [
                {
                    "projectPath": ":core:logger",
                    "dependencyAdvice": [
                        {
                            "coordinates": {"identifier": ":core:utils"},
                            "fromConfiguration": "implementation",
                            "toConfiguration": None,
                        }
                    ],
                }
            ]
        }
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_report(repo, payload)
            result = dagp_ingest.load(repo)
        self.assertEqual(result[":core:logger"][0].target_module, ":core:utils")


if __name__ == "__main__":
    unittest.main()
