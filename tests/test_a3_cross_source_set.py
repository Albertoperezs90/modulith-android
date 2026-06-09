"""Snapshot tests for the A3 cross-source-set import map (PR 1).

Each fixture under ``tests/fixtures/p<N>_<name>/`` ships a self-contained
single-project Gradle layout plus the expected projection of the visibility
audit's output. The projection is intentionally narrow — one line per
finding with ``module``, ``simple_name``, ``classification`` and the sorted
``consumer_modules`` tuple — so the snapshot stays stable across unrelated
classifier changes while still catching A3 regressions (the source-set walk
discovering or missing a declaration, or a consumer source set leaking back
into the declaring module's import index).
"""

from __future__ import annotations

import unittest
from pathlib import Path

from modulith_android.analyzers import visibility_audit

_FIXTURE_ROOT = Path(__file__).parent / "fixtures"


def _projection(findings_by_module: dict) -> str:
    """Flatten the audit's per-module findings into a deterministic
    ``"<module> <simple_name> <classification> [<sorted consumers>]"`` line
    per finding so it can be compared verbatim against the committed
    ``expected_output.txt`` snapshot."""
    lines: list[str] = []
    for module in sorted(findings_by_module):
        for f in sorted(findings_by_module[module], key=lambda x: (x.simple_name, x.line)):
            consumers = "[" + ", ".join(sorted(f.consumer_modules)) + "]"
            lines.append(f"{f.module} {f.simple_name} {f.classification} {consumers}")
    return "\n".join(lines) + "\n"


def _run_fixture(fixture: str) -> str:
    repo = _FIXTURE_ROOT / fixture
    # Both fixtures audit only ``:moduleA``. The all_modules list mirrors the
    # ``include(...)`` set in each fixture's ``settings.gradle.kts``.
    if fixture == "p5_test_source_consumer":
        all_modules = [":moduleA", ":moduleB"]
    else:
        all_modules = [":moduleA"]
    result = visibility_audit.run(
        repo,
        target_modules=(":moduleA",),
        all_modules=all_modules,
        root_package="com.example",
    )
    return _projection(result)


class CrossSourceSetSnapshotTest(unittest.TestCase):
    def test_p5_test_source_consumer_classifies_as_test_only(self):
        """Pattern 5 — moduleB's ``src/test`` references ``:moduleA``'s
        ``Dto``. With A3 widening the source-set scan, the consumer-side
        index picks up the test reference and the declaration is bucketed
        as ``test_only_consumer`` rather than ``internalize_candidate``."""
        actual = _run_fixture("p5_test_source_consumer")
        expected = (_FIXTURE_ROOT / "p5_test_source_consumer" / "expected_output.txt").read_text()
        self.assertEqual(actual, expected)

    def test_p8_debug_source_mother_enumerates_debug_declaration(self):
        """Pattern 8 — ``:moduleA/src/debug`` ships ``DtoMother`` alongside
        the main-source ``Dto``. Pre-A3 the debug source set was invisible
        to the analyser; post-A3 both top-level declarations show up in
        the per-module finding list. Neither has a cross-module consumer in
        this fixture, so both stay ``internalize_candidate`` — the regression
        guard is the *enumeration*, not the classification verdict."""
        actual = _run_fixture("p8_debug_source_mother")
        expected = (_FIXTURE_ROOT / "p8_debug_source_mother" / "expected_output.txt").read_text()
        self.assertEqual(actual, expected)


if __name__ == "__main__":
    unittest.main()
