"""Unit tests for the C12 confidence stratification pass (PR 10).

The bucket assignment runs as the final step of
``visibility_audit.run`` and stamps every ``internalize_candidate`` /
``blocked`` finding with one of:

- ``ready_to_flip`` — no holder edges, no cross-module consumer.
- ``needs_scope_expansion`` — all holder edges intra-module.
- ``needs_review`` — at least one cross-module holder OR a cross-module
  consumer (defensive guard for future classifier changes).

Non-candidate rows keep ``confidence_bucket = None``. The end-to-end
snapshot at the bottom of this file reuses three fixtures already
present on this branch — p1 (intra-module holder), p11 (cross-module
holder), p12 (sticky pin) — to exercise every bucket assignment from a
realistic input.
"""

from __future__ import annotations

import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from modulith_android.analyzers import visibility_audit
from modulith_android.analyzers.visibility_audit import (
    _assign_confidence_buckets,
    _bucket_for,
)
from modulith_android.cli import main as cli_main
from modulith_android.core.model import HolderEdge, VisibilityFinding

_FIXTURE_ROOT = Path(__file__).parent / "fixtures"


def _finding(
    *,
    classification: str,
    holder_chain: tuple[HolderEdge, ...] = (),
    consumer_modules: tuple[str, ...] = (),
    module: str = ":moduleA",
    simple_name: str = "Foo",
) -> VisibilityFinding:
    """Construct a minimal ``VisibilityFinding`` for bucket-rule tests.

    The other fields (package, kind, file_path, line, evidence) carry
    placeholder values — the bucket rules only read classification,
    holder_chain, consumer_modules, and module.
    """
    return VisibilityFinding(
        module=module,
        package="com.example.p",
        simple_name=simple_name,
        kind="class",
        file_path=f"{module.replace(':', '')}/src/main/kotlin/Foo.kt",
        line=1,
        classification=classification,
        evidence="",
        holder_chain=holder_chain,
        consumer_modules=consumer_modules,
    )


class BucketForTest(unittest.TestCase):
    def test_internalize_candidate_with_empty_chain_is_ready_to_flip(self) -> None:
        f = _finding(classification="internalize_candidate")
        self.assertEqual(_bucket_for(f), "ready_to_flip")

    def test_blocked_with_intra_module_chain_is_needs_scope_expansion(self) -> None:
        chain = (
            HolderEdge(holder="Holder", member="Holder.payload", module=":moduleA"),
        )
        f = _finding(classification="blocked", holder_chain=chain)
        self.assertEqual(_bucket_for(f), "needs_scope_expansion")

    def test_blocked_with_cross_module_chain_is_needs_review(self) -> None:
        chain = (
            HolderEdge(holder="Bar", member="Bar.foo", module=":moduleB"),
        )
        f = _finding(classification="blocked", holder_chain=chain)
        self.assertEqual(_bucket_for(f), "needs_review")

    def test_blocked_with_mixed_chain_is_needs_review(self) -> None:
        """At least one cross-module holder is enough — even if every
        other edge is intra-module, flipping ``internal`` still breaks
        the cross-module holder."""
        chain = (
            HolderEdge(holder="Holder", member="Holder.payload", module=":moduleA"),
            HolderEdge(holder="Bar", member="Bar.foo", module=":moduleB"),
        )
        f = _finding(classification="blocked", holder_chain=chain)
        self.assertEqual(_bucket_for(f), "needs_review")

    def test_candidate_with_external_consumer_is_needs_review(self) -> None:
        """Defensive: a candidate row that somehow still carries a
        cross-module consumer (e.g. a future classifier that emits
        candidates with attached test consumers) is forced into
        ``needs_review`` rather than silently classified as
        ``ready_to_flip``."""
        f = _finding(
            classification="internalize_candidate",
            consumer_modules=(":moduleB",),
        )
        self.assertEqual(_bucket_for(f), "needs_review")

    def test_candidate_with_only_self_consumer_is_ready_to_flip(self) -> None:
        """``consumer_modules`` may legitimately list the declaring
        module itself (e.g. B6 own-module-only consumer); that does
        not count as an external consumer."""
        f = _finding(
            classification="internalize_candidate",
            consumer_modules=(":moduleA",),
        )
        self.assertEqual(_bucket_for(f), "ready_to_flip")


class AssignConfidenceBucketsTest(unittest.TestCase):
    def test_non_candidate_rows_keep_none_bucket(self) -> None:
        sticky = _finding(classification="keep_public_sticky")
        di = _finding(classification="di_required", simple_name="Bar")
        test_only = _finding(
            classification="test_only_consumer", simple_name="Baz"
        )
        star = _finding(
            classification="star_import_uncertain", simple_name="Quux"
        )
        contract = _finding(
            classification="keep_public_contract", simple_name="Plonk"
        )
        out = _assign_confidence_buckets(
            {":moduleA": [sticky, di, test_only, star, contract]}
        )
        for f in out[":moduleA"]:
            self.assertIsNone(
                f.confidence_bucket,
                f"{f.classification} should not get a bucket",
            )

    def test_candidate_rows_get_a_bucket(self) -> None:
        candidate = _finding(classification="internalize_candidate")
        blocked = _finding(
            classification="blocked",
            simple_name="Payload",
            holder_chain=(
                HolderEdge(
                    holder="Holder", member="Holder.payload", module=":moduleA"
                ),
            ),
        )
        out = _assign_confidence_buckets({":moduleA": [candidate, blocked]})
        buckets = {f.simple_name: f.confidence_bucket for f in out[":moduleA"]}
        self.assertEqual(buckets["Foo"], "ready_to_flip")
        self.assertEqual(buckets["Payload"], "needs_scope_expansion")


class EndToEndBucketSnapshotTest(unittest.TestCase):
    """Composite end-to-end snapshot over three on-branch fixtures.

    - p1 (intra-module holder) — ``:moduleA Holder`` is a
      ``keep_public_contract`` (bucket ``None``); ``:moduleA Payload``
      is ``blocked`` with a same-module holder → ``needs_scope_expansion``.
    - p11 (cross-module holder) — ``:moduleA Foo`` is ``blocked`` with
      a ``:moduleB`` holder → ``needs_review``; ``:moduleB Bar`` is
      ``internalize_candidate`` with no chain → ``ready_to_flip``.
    - p12 (sticky pin) — every row is ``keep_public_sticky`` so every
      bucket is ``None``.
    """

    def _run(self, fixture: str, target_modules: tuple[str, ...]) -> list:
        repo = _FIXTURE_ROOT / fixture
        result = visibility_audit.run(
            repo,
            target_modules=target_modules,
            all_modules=[":moduleA", ":moduleB"],
            root_package="com.example",
        )
        rows: list[tuple[str, str, str, str | None]] = []
        for module in sorted(result):
            for f in sorted(result[module], key=lambda x: (x.simple_name, x.line)):
                rows.append(
                    (
                        f.module,
                        f.simple_name,
                        f.classification,
                        f.confidence_bucket,
                    )
                )
        return rows

    def test_p1_intra_module_holder_yields_needs_scope_expansion(self) -> None:
        self.assertEqual(
            self._run("p1_property_holder", (":moduleA",)),
            [
                (":moduleA", "Holder", "keep_public_contract", None),
                (":moduleA", "Payload", "blocked", "needs_scope_expansion"),
            ],
        )

    def test_p11_cross_module_holder_yields_needs_review_and_ready_to_flip(
        self,
    ) -> None:
        self.assertEqual(
            self._run("p11_sibling_forward_dep", (":moduleA", ":moduleB")),
            [
                (":moduleA", "Foo", "blocked", "needs_review"),
                (":moduleB", "Bar", "internalize_candidate", "ready_to_flip"),
            ],
        )

    def test_p12_sticky_pin_blocks_bucket_assignment(self) -> None:
        self.assertEqual(
            self._run("p12_room_entity_field", (":moduleA",)),
            [
                (":moduleA", "Payload", "keep_public_sticky", None),
                (":moduleA", "UserDao", "keep_public_sticky", None),
                (":moduleA", "UserEntity", "keep_public_sticky", None),
            ],
        )


class CliBucketFilterTest(unittest.TestCase):
    """End-to-end CLI test for ``--bucket ready_to_flip`` against the p11
    fixture, which has exactly one ``ready_to_flip`` row (``Bar``) and
    one ``needs_review`` row (``Foo``). The filter must drop ``Foo``
    from the JSON output without affecting the ``ready_to_flip`` row.
    """

    def _run_cli(self, *args: str) -> int:
        # ``main`` writes ``Wrote ...`` lines to stdout and the progress
        # tracker to stderr; we don't care about either, so swallow both
        # to keep the test output clean.
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return cli_main(list(args))

    def test_bucket_choice_is_validated(self) -> None:
        # argparse exits with status 2 on a bad ``--bucket`` value. We
        # exercise the parser directly to keep the test offline.
        from modulith_android.cli import _build_parser

        parser = _build_parser()
        with self.assertRaises(SystemExit):
            with redirect_stderr(io.StringIO()):
                parser.parse_args(["--bucket", "not_a_bucket"])

    def test_filter_drops_non_matching_rows(self) -> None:
        import json
        import tempfile

        repo = _FIXTURE_ROOT / "p11_sibling_forward_dep"
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            exit_code = self._run_cli(
                "--repo",
                str(repo),
                "--out",
                str(out_dir),
                "--config",
                str(repo / "modulith.toml"),
                "--quiet",
                "--bucket",
                "ready_to_flip",
            )
            self.assertEqual(exit_code, 0)
            payload = json.loads((out_dir / "module-metrics.json").read_text())
        visibility = payload["visibility_audit"]
        # Only Bar (ready_to_flip) survives the filter. Foo (needs_review)
        # and any non-candidate rows are dropped.
        for module, rows in visibility.items():
            for row in rows:
                self.assertEqual(
                    row["confidence_bucket"],
                    "ready_to_flip",
                    f"{module} {row['simple_name']} leaked through filter",
                )
        survivors = [
            (m, row["simple_name"])
            for m, rows in visibility.items()
            for row in rows
        ]
        self.assertEqual(survivors, [(":moduleB", "Bar")])

    def test_no_filter_keeps_every_finding(self) -> None:
        """Sanity check: without ``--bucket`` the report shows every
        finding (the filter must be a no-op when omitted)."""
        import json
        import tempfile

        repo = _FIXTURE_ROOT / "p11_sibling_forward_dep"
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            exit_code = self._run_cli(
                "--repo",
                str(repo),
                "--out",
                str(out_dir),
                "--config",
                str(repo / "modulith.toml"),
                "--quiet",
            )
            self.assertEqual(exit_code, 0)
            payload = json.loads((out_dir / "module-metrics.json").read_text())
        survivors = [
            (m, row["simple_name"])
            for m, rows in payload["visibility_audit"].items()
            for row in rows
        ]
        # Both rows present — p11 has exactly one candidate per module.
        self.assertEqual(
            sorted(survivors), [(":moduleA", "Foo"), (":moduleB", "Bar")]
        )


if __name__ == "__main__":
    unittest.main()
