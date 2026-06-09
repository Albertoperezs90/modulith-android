"""Tests for the B7 DI-required impl cross-check (PR 6).

The classifier used to label any declaration carrying a Hilt/Koin
annotation as ``di_required`` — implying the row must stay public.
B7 cross-checks the symbol against the cross-module reference index:
when no production code AND no test source outside the declaring
module references the symbol, the row is downgraded to
``internalize_candidate`` while the original DI marker(s) are kept
visible on the evidence string. The A1 holder-graph check
(:func:`visibility_audit.run`) can still re-promote the row to
``blocked`` if another public declaration mentions the type on its
signature — verified by the ``regression`` test below.

The Pattern 2 snapshot (``tests/fixtures/p2_di_impl_intra_module``)
honestly reflects the post-A1 wave: with the holder graph wired in,
the ``Service`` interface that ``ServiceImpl`` extends is flipped
from the idealised ``internalize_candidate`` (per the fixtures doc's
pre-A1 sketch) to ``blocked`` with a supertype-edge holder chain.
``ServiceImpl`` itself is what B7 unblocks — its DI-annotation no
longer pins the row.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from modulith_android.analyzers import visibility_audit

_FIXTURE_ROOT = Path(__file__).parent / "fixtures"


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


def _make_target_module(
    repo: Path,
    module_rel_path: str,
    package: str,
    *,
    sources: dict[str, str],
) -> None:
    base = repo / module_rel_path / "src" / "main" / "java" / package.replace(".", "/")
    base.mkdir(parents=True, exist_ok=True)
    for filename, body in sources.items():
        _write(base / filename, f"package {package}\n\n{body}\n")


def _projection(findings_by_module: dict) -> str:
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


class B7DiImplCrossCheckSnapshotTest(unittest.TestCase):
    def test_p2_di_impl_intra_module_downgrades_via_b7_then_a1_re_blocks_supertype(self):
        """Pattern 2 — ``ServiceImpl`` carries ``@Factory`` and has zero
        cross-module references, so B7 downgrades it from ``di_required``
        to ``internalize_candidate``. ``Service`` (the interface) has no
        DI marker and zero imports across the repo, which would land it
        in ``internalize_candidate`` — but A1's holder graph picks up
        the supertype edge from ``ServiceImpl : Service`` and re-promotes
        it to ``blocked`` with a single-edge holder chain.

        Note: the fixtures doc's idealised output expects BOTH rows as
        ``internalize_candidate``. The honest post-A1 shape diverges on
        ``Service`` (now ``blocked`` because the chain catches the
        supertype). The snapshot reflects what the tool actually emits.
        """
        repo = _FIXTURE_ROOT / "p2_di_impl_intra_module"
        result = visibility_audit.run(
            repo,
            target_modules=(":moduleA",),
            all_modules=[":moduleA"],
            root_package="com.example",
        )
        actual = _projection(result)
        expected = (repo / "expected_output.txt").read_text()
        self.assertEqual(actual, expected)


class B7DiImplCrossCheckUnitTest(unittest.TestCase):
    def test_di_annotation_with_zero_cross_module_consumers_downgrades(self):
        """A class carrying a Koin ``@Factory`` annotation but with no
        cross-module reference (no production import, no test import,
        no star-import that covers its package) is downgraded from
        ``di_required`` to ``internalize_candidate``. The original
        DI marker is preserved on the row's ``di_markers`` tuple and
        the evidence string carries the explanation.
        """
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _make_target_module(
                repo,
                "core/di",
                "com.example.di",
                sources={
                    "Impl.kt": "@Factory\nclass Impl",
                },
            )
            result = visibility_audit.run(
                repo,
                target_modules=(":core:di",),
                all_modules=[":core:di"],
                root_package="com.example",
            )
        findings = result[":core:di"]
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].simple_name, "Impl")
        self.assertEqual(findings[0].classification, "internalize_candidate")
        self.assertIn("@Factory", findings[0].di_markers)
        self.assertIn("DI annotation @Factory", findings[0].evidence)
        self.assertIn(
            "no cross-module reference",
            findings[0].evidence,
        )

    def test_di_annotation_with_cross_module_consumer_stays_di_required(self):
        """When a Hilt/Koin-annotated class has at least one production
        import from another module, B7's downgrade does NOT apply — the
        row stays ``di_required`` so reviewers know flipping it would
        break the DI graph for the external consumer.
        """
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _make_target_module(
                repo,
                "core/di",
                "com.example.di",
                sources={
                    "Repo.kt": "@Single\nclass Repo",
                },
            )
            _write(
                repo
                / "feature"
                / "feed"
                / "src"
                / "main"
                / "java"
                / "com"
                / "example"
                / "feed"
                / "Use.kt",
                (
                    "package com.example.feed\n\n"
                    "import com.example.di.Repo\n\n"
                    "class Use(val r: Repo)\n"
                ),
            )
            result = visibility_audit.run(
                repo,
                target_modules=(":core:di",),
                all_modules=[":core:di", ":feature:feed"],
                root_package="com.example",
            )
        findings = result[":core:di"]
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].classification, "di_required")
        self.assertIn("@Single", findings[0].di_markers)

    def test_di_annotation_with_test_only_consumer_stays_di_required(self):
        """A DI-annotated class whose only external reference lives in
        another module's test source set should NOT be downgraded by B7.
        Test consumers still imply the symbol is in the DI graph at
        runtime (the test runs the DI container), so the row keeps
        ``di_required`` rather than flipping to ``test_only_consumer``.
        """
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _make_target_module(
                repo,
                "core/di",
                "com.example.di",
                sources={
                    "Provider.kt": "@Factory\nclass Provider",
                },
            )
            test_file = (
                repo
                / "feature"
                / "feed"
                / "src"
                / "test"
                / "java"
                / "com"
                / "example"
                / "feed"
                / "ProviderTest.kt"
            )
            _write(
                test_file,
                (
                    "package com.example.feed\n\n"
                    "import com.example.di.Provider\n\n"
                    "class ProviderTest { val p = Provider() }\n"
                ),
            )
            result = visibility_audit.run(
                repo,
                target_modules=(":core:di",),
                all_modules=[":core:di", ":feature:feed"],
                root_package="com.example",
            )
        findings = result[":core:di"]
        self.assertEqual(findings[0].classification, "di_required")

    def test_di_annotation_with_holder_chain_lands_as_blocked(self):
        """B7 runs BEFORE A1's holder-graph check. When a DI-annotated
        declaration has zero cross-module consumers (so B7 downgrades it
        to ``internalize_candidate``) AND another public declaration
        mentions its simple name on its public ABI, A1 fires after and
        re-promotes the row to ``blocked``. This regression guarantees
        the order of the two downgrades.
        """
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            # ``Payload`` carries a Koin annotation AND is held by
            # ``Holder`` (in the same module) via a property type.
            base = repo / "core" / "di" / "src" / "main" / "java" / "com" / "example" / "di"
            base.mkdir(parents=True, exist_ok=True)
            _write(
                base / "Payload.kt",
                (
                    "package com.example.di\n\n"
                    "import org.koin.core.annotation.Single\n\n"
                    "@Single\nclass Payload\n"
                ),
            )
            _write(
                base / "Holder.kt",
                (
                    "package com.example.di\n\n"
                    "class Holder(val payload: Payload?)\n"
                ),
            )
            # External consumer for Holder so it stays public.
            _write(
                repo
                / "feature"
                / "feed"
                / "src"
                / "main"
                / "java"
                / "com"
                / "example"
                / "feed"
                / "Use.kt",
                (
                    "package com.example.feed\n\n"
                    "import com.example.di.Holder\n\n"
                    "class Use(val h: Holder)\n"
                ),
            )
            result = visibility_audit.run(
                repo,
                target_modules=(":core:di",),
                all_modules=[":core:di", ":feature:feed"],
                root_package="com.example",
            )
        findings = {f.simple_name: f for f in result[":core:di"]}
        self.assertEqual(findings["Holder"].classification, "keep_public_contract")
        # B7 first downgrades Payload from di_required to
        # internalize_candidate; then A1 re-promotes it to blocked
        # because Holder.payload still mentions Payload.
        payload = findings["Payload"]
        self.assertEqual(payload.classification, "blocked")
        self.assertIn("@Single", payload.di_markers)
        self.assertEqual(len(payload.holder_chain), 1)
        self.assertEqual(payload.holder_chain[0].holder, "Holder")
        self.assertEqual(payload.holder_chain[0].member, "Holder.payload")


if __name__ == "__main__":
    unittest.main()
