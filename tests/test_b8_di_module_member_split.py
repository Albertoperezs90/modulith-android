"""Tests for the B8 split DI module class from members (PR 7).

A ``@Module`` (Hilt) or ``@KoinModule`` aggregator class is currently
classified as a single audit row. In practice the class often must stay
public so the DI framework's aggregator can load it, while individual
``@Factory`` / ``@Provides`` / ``@Binds`` / ``@Single`` member functions
can flip to ``internal`` when their return / parameter type becomes
internal.

B8 emits the class row AND a per-member row for every DI provider
function inside the class body. Each member row is classified
independently: when the function's return or parameter type appears as a
same-module candidate (``internalize_candidate`` or ``blocked``), the
member is itself an ``internalize_candidate``; otherwise the member row
is suppressed (it would only add noise).

The Pattern 3 snapshot (``tests/fixtures/p3_di_module_member_split``)
captures the canonical three-row shape from the fixtures doc: the
``Api`` interface stays an ``internalize_candidate``, the
``DataModule`` class stays public (its only cross-module consumer
imports the class), and a member-level
``DataModule.api()`` row appears because ``api()`` returns the
candidate ``Api`` interface.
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
            member_tag = f"[{f.member_of}]" if f.member_of else "[]"
            lines.append(
                f"{f.module} {f.simple_name} {f.classification} {member_tag}"
            )
    return "\n".join(lines) + "\n"


class B8DiModuleMemberSplitSnapshotTest(unittest.TestCase):
    def test_p3_emits_member_row_for_factory_returning_candidate(self):
        """Pattern 3 — ``@Module class DataModule { @Factory fun api(): Api }``
        emits three rows in :moduleA:

        - ``Api`` — ``internalize_candidate``. Zero imports across the
          repo and no top-level holder (B8 keeps DI member signatures
          out of A1's holder graph so the interface stays flippable).
        - ``DataModule`` — ``di_required``. The class carries
          ``@Module`` and has at least one cross-module consumer
          (``:moduleB``). The classifier's DI-priority rule renders the
          row as ``di_required`` rather than ``keep_public_contract``;
          both verdicts mean "stay public" so this deviates from the
          fixtures doc's idealised ``Keep public`` label without
          changing the actionable signal.
        - ``DataModule.api()`` — ``internalize_candidate`` member row
          with ``member_of="DataModule"``. The function's return type
          ``Api`` is itself a candidate in the same module, so the
          member can flip alongside the parent type's flip.
        """
        repo = _FIXTURE_ROOT / "p3_di_module_member_split"
        result = visibility_audit.run(
            repo,
            target_modules=(":moduleA",),
            all_modules=[":moduleA", ":moduleB"],
            root_package="com.example",
        )
        actual = _projection(result)
        expected = (repo / "expected_output.txt").read_text()
        self.assertEqual(actual, expected)


class B8DiModuleMemberSplitUnitTest(unittest.TestCase):
    def test_member_with_candidate_return_type_emits_internalize_candidate_row(self):
        """A ``@Module`` class with a ``@Factory`` member whose return
        type is itself a candidate in the same module emits BOTH the
        class row (kept public for DI aggregation) AND the member row
        with ``member_of`` set to the class simple name.
        """
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _make_target_module(
                repo,
                "core/di",
                "com.example.di",
                sources={
                    "Api.kt": "interface Api",
                    "DataModule.kt": (
                        "import org.koin.core.annotation.Factory\n"
                        "import org.koin.core.annotation.Module\n\n"
                        "@Module\n"
                        "class DataModule {\n"
                        "    @Factory\n"
                        "    fun api(): Api = object : Api {}\n"
                        "}"
                    ),
                },
            )
            # :feature:feed gives DataModule a cross-module consumer so
            # the class itself stays ``keep_public_contract``.
            _write(
                repo / "feature" / "feed" / "src" / "main" / "java"
                / "com" / "example" / "feed" / "App.kt",
                (
                    "package com.example.feed\n\n"
                    "import com.example.di.DataModule\n\n"
                    "fun modules() = listOf(DataModule())\n"
                ),
            )
            result = visibility_audit.run(
                repo,
                target_modules=(":core:di",),
                all_modules=[":core:di", ":feature:feed"],
                root_package="com.example",
            )
        findings = {(f.simple_name, f.member_of): f for f in result[":core:di"]}
        self.assertIn(("Api", None), findings)
        self.assertEqual(findings[("Api", None)].classification, "internalize_candidate")
        self.assertIn(("DataModule", None), findings)
        # The class carries the ``@Module`` annotation, which the A4
        # sticky-public rule pack pins as ``keep_public_sticky``. Sticky
        # wins over both the DI-priority branch and the generic
        # keep-public branch — flipping a Dagger/Hilt ``@Module`` would
        # break aggregator code-gen, so the strongest available signal
        # is surfaced.
        self.assertEqual(
            findings[("DataModule", None)].classification, "keep_public_sticky"
        )
        # The member row carries the parent class name and a marker
        # explaining why the row was emitted.
        member = findings.get(("DataModule.api()", "DataModule"))
        self.assertIsNotNone(member, "DataModule.api() member row missing")
        self.assertEqual(member.classification, "internalize_candidate")
        self.assertEqual(member.kind, "di_member")
        self.assertIn("@Factory", member.di_markers)
        self.assertIn("Api", member.evidence)

    def test_member_with_non_candidate_return_type_emits_no_row(self):
        """When a ``@Module`` member function returns a type that is
        NOT a same-module candidate (e.g. ``Int``, or an external type
        with cross-module consumers), B8 deliberately suppresses the
        member row. Emitting it would only add noise — there is no
        co-flip opportunity to surface.
        """
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _make_target_module(
                repo,
                "core/di",
                "com.example.di",
                sources={
                    "DataModule.kt": (
                        "import org.koin.core.annotation.Factory\n"
                        "import org.koin.core.annotation.Module\n\n"
                        "@Module\n"
                        "class DataModule {\n"
                        "    @Factory\n"
                        "    fun count(): Int = 42\n"
                        "}"
                    ),
                },
            )
            # External consumer keeps DataModule public.
            _write(
                repo / "feature" / "feed" / "src" / "main" / "java"
                / "com" / "example" / "feed" / "App.kt",
                (
                    "package com.example.feed\n\n"
                    "import com.example.di.DataModule\n\n"
                    "fun modules() = listOf(DataModule())\n"
                ),
            )
            result = visibility_audit.run(
                repo,
                target_modules=(":core:di",),
                all_modules=[":core:di", ":feature:feed"],
                root_package="com.example",
            )
        member_rows = [f for f in result[":core:di"] if f.member_of is not None]
        self.assertEqual(member_rows, [])

    def test_non_di_class_with_member_functions_emits_no_member_rows(self):
        """B8 is scoped to DI aggregator classes (``@Module`` /
        ``@KoinModule``). A plain non-DI public class with member
        functions does NOT get the per-member row treatment, even if
        its members reference same-module candidates — the B8 logic is
        about co-flipping DI-provider functions alongside their
        candidate return types, not about scanning every public class
        body.
        """
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _make_target_module(
                repo,
                "core/di",
                "com.example.di",
                sources={
                    "Api.kt": "interface Api",
                    "Plain.kt": (
                        "class Plain {\n"
                        "    fun api(): Api = object : Api {}\n"
                        "}"
                    ),
                },
            )
            _write(
                repo / "feature" / "feed" / "src" / "main" / "java"
                / "com" / "example" / "feed" / "App.kt",
                (
                    "package com.example.feed\n\n"
                    "import com.example.di.Plain\n\n"
                    "fun use() = Plain()\n"
                ),
            )
            result = visibility_audit.run(
                repo,
                target_modules=(":core:di",),
                all_modules=[":core:di", ":feature:feed"],
                root_package="com.example",
            )
        member_rows = [f for f in result[":core:di"] if f.member_of is not None]
        self.assertEqual(
            member_rows,
            [],
            "non-DI classes must not produce member-level rows",
        )


if __name__ == "__main__":
    unittest.main()
