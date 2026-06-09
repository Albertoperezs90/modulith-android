"""Snapshot test for the A5 untyped property-getter inference (PR 5).

Pattern 10 ships a public ``data class Domain`` whose body declares
``val tracking get() = TrackingImpl(this)`` — an untyped getter whose
inferred ABI type is ``TrackingImpl``. Without A5 the signature scanner
misses the dependency and the visibility audit lands ``TrackingImpl`` as
``internalize_candidate`` (a false positive — flipping it ``internal``
breaks ``Domain``'s public ABI at compile time).

With A5 the scanner emits an inferred edge ``TrackingImpl →
Domain.tracking`` (tagged ``inferred=True``) and the visibility audit
downgrades ``TrackingImpl`` to ``blocked``. The evidence string carries
both the holder chain (with ``(inferred)`` next to the inferred slot)
and a one-line lint suggesting the explicit ``: T`` annotation on
``Domain.tracking``.

The projection here is richer than the A1 snapshot: we include the
``evidence`` string verbatim so the lint shape is pinned in the
expected file. Snapshot stability is what we care about — bytes of
``expected_output.txt`` match the projection.
"""

from __future__ import annotations

import unittest
from pathlib import Path

from modulith_android.analyzers import visibility_audit

_FIXTURE_ROOT = Path(__file__).parent / "fixtures"


def _projection(findings_by_module: dict) -> str:
    lines: list[str] = []
    for module in sorted(findings_by_module):
        rows = sorted(
            findings_by_module[module],
            key=lambda x: (x.simple_name, x.line),
        )
        for f in rows:
            chain = ", ".join(
                f"{e.module} {e.member}{' (inferred)' if e.inferred else ''}"
                for e in f.holder_chain
            )
            lines.append(
                f"{f.module} {f.simple_name} {f.classification} [{chain}] | {f.evidence}"
            )
    return "\n".join(lines) + "\n"


class UntypedGetterSnapshotTest(unittest.TestCase):
    def test_p10_untyped_getter_blocks_impl_and_emits_lint(self):
        """Pattern 10 — ``TrackingImpl`` is held by ``Domain.tracking``
        through an inferred-return getter. A5 downgrades the row to
        ``blocked``, surfaces ``(inferred)`` in the chain, and appends
        the one-line annotation lint to the evidence string.
        """
        repo = _FIXTURE_ROOT / "p10_untyped_getter"
        result = visibility_audit.run(
            repo,
            target_modules=(":moduleA",),
            all_modules=[":moduleA", ":moduleB"],
            root_package="com.example",
        )
        actual = _projection(result)
        expected = (repo / "expected_output.txt").read_text()
        self.assertEqual(actual, expected)


if __name__ == "__main__":
    unittest.main()
