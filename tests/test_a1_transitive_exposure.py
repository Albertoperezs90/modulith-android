"""Snapshot tests for the A1 transitive type-exposure scanner (PR 4).

Each fixture under ``tests/fixtures/p<N>_<name>/`` ships a self-contained
single-project Gradle layout plus the expected projection of the
visibility audit's output. The projection is intentionally narrow — one
line per finding with ``module``, ``simple_name``, ``classification`` and
the sorted holder chain — so the snapshot stays stable against unrelated
classifier changes while still catching A1 regressions (the graph
losing an edge or downgrading the wrong row).

We deliberately do NOT assert topological print order here. The proposal
doc pairs A1 with Proposal C10 (topological emission) but C10 ships
later; for PR 4 the contract is "classification + chain", nothing more.
"""

from __future__ import annotations

import unittest
from pathlib import Path

from modulith_android.analyzers import visibility_audit

_FIXTURE_ROOT = Path(__file__).parent / "fixtures"


def _projection(findings_by_module: dict) -> str:
    """Flatten the audit's per-module findings into a deterministic
    ``"<module> <simple_name> <classification> [<chain>]"`` line per
    finding. The chain is rendered as ``[<module> <member>, ...]`` so it
    compares byte-for-byte with the committed ``expected_output.txt``.
    """
    lines: list[str] = []
    for module in sorted(findings_by_module):
        rows = sorted(
            findings_by_module[module],
            key=lambda x: (x.simple_name, x.line),
        )
        for f in rows:
            chain = ", ".join(f"{e.module} {e.member}" for e in f.holder_chain)
            lines.append(f"{f.module} {f.simple_name} {f.classification} [{chain}]")
    return "\n".join(lines) + "\n"


def _run_fixture(fixture: str, target_modules: tuple[str, ...]) -> str:
    repo = _FIXTURE_ROOT / fixture
    result = visibility_audit.run(
        repo,
        target_modules=target_modules,
        all_modules=[":moduleA", ":moduleB"],
        root_package="com.example",
    )
    return _projection(result)


class TransitiveExposureSnapshotTest(unittest.TestCase):
    def test_p1_property_holder_blocks_internalize_candidate(self):
        """Pattern 1 — ``Holder`` has a ``Payload?`` property in its
        primary constructor. ``Payload`` has zero direct imports across
        the repo, so the import-only classifier marks it
        ``internalize_candidate``. The reverse-edge graph picks up
        ``Holder.payload`` and downgrades the row to ``blocked``.
        ``Holder`` itself stays ``keep_public_contract`` (consumer in
        ``:moduleB``)."""
        actual = _run_fixture("p1_property_holder", (":moduleA",))
        expected = (_FIXTURE_ROOT / "p1_property_holder" / "expected_output.txt").read_text()
        self.assertEqual(actual, expected)

    def test_p11_sibling_forward_dep_blocks_across_modules(self):
        """Pattern 11 — ``:moduleB`` declares ``Bar(val foo: Foo)`` and
        imports ``:moduleA``'s ``Foo``. Because both modules are audit
        targets, the existing import-only classifier already treats
        ``Foo`` as having zero external consumers (cross-imports between
        target modules are skipped by ``_build_import_index``); pre-A1
        it landed in ``internalize_candidate``. A1 confirms the row is
        actually unsafe to flip by finding ``Bar.foo`` in the signature
        graph and downgrading it to ``blocked`` with a cross-module
        holder chain. ``Bar`` itself has no consumer outside its
        declaring module so it stays ``internalize_candidate`` (empty
        chain)."""
        actual = _run_fixture("p11_sibling_forward_dep", (":moduleA", ":moduleB"))
        expected = (_FIXTURE_ROOT / "p11_sibling_forward_dep" / "expected_output.txt").read_text()
        self.assertEqual(actual, expected)


if __name__ == "__main__":
    unittest.main()
