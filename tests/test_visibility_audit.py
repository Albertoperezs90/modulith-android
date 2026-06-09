from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from modulith_android.analyzers import visibility_audit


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
    """Materialise a fake Gradle module at ``<repo>/<module_rel_path>``.

    ``sources`` maps the file's name to its body. The package directive is
    inserted automatically using ``package``.
    """
    base = repo / module_rel_path / "src" / "main" / "java" / package.replace(".", "/")
    base.mkdir(parents=True, exist_ok=True)
    for filename, body in sources.items():
        _write(base / filename, f"package {package}\n\n{body}\n")


class VisibilityAuditTest(unittest.TestCase):
    def test_no_external_references_classifies_internalize_candidate(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _make_target_module(
                repo,
                "core/logger",
                "com.example.logger",
                sources={"A.kt": "class A"},
            )
            result = visibility_audit.run(
                repo,
                target_modules=(":core:logger",),
                all_modules=[":core:logger"],
                root_package="com.example",
            )
        findings = result[":core:logger"]
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].simple_name, "A")
        self.assertEqual(findings[0].classification, "internalize_candidate")
        self.assertIn("0 imports", findings[0].evidence)

    def test_direct_import_classifies_keep_public_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _make_target_module(
                repo,
                "core/network",
                "com.example.network",
                sources={"B.kt": "class B"},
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
                "package com.example.feed\n\nimport com.example.network.B\n\nclass Use(val b: B)\n",
            )
            result = visibility_audit.run(
                repo,
                target_modules=(":core:network",),
                all_modules=[":core:network", ":feature:feed"],
                root_package="com.example",
            )
        findings = result[":core:network"]
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].classification, "keep_public_contract")
        self.assertIn(":feature:feed", findings[0].consumer_modules)

    def test_only_test_consumer_classifies_test_only_consumer(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _make_target_module(
                repo,
                "core/utils",
                "com.example.utils",
                sources={"C.kt": "class C"},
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
                / "CTest.kt"
            )
            _write(
                test_file,
                (
                    "package com.example.feed\n\n"
                    "import com.example.utils.C\n\n"
                    "class CTest { val c = C() }\n"
                ),
            )
            result = visibility_audit.run(
                repo,
                target_modules=(":core:utils",),
                all_modules=[":core:utils", ":feature:feed"],
                root_package="com.example",
            )
        findings = result[":core:utils"]
        self.assertEqual(findings[0].classification, "test_only_consumer")
        self.assertIn(":feature:feed", findings[0].consumer_modules)

    def test_hilt_module_annotation_classifies_di_required(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _make_target_module(
                repo,
                "core/network",
                "com.example.network",
                sources={
                    "D.kt": "@Module\nclass D",
                },
            )
            result = visibility_audit.run(
                repo,
                target_modules=(":core:network",),
                all_modules=[":core:network"],
                root_package="com.example",
            )
        findings = result[":core:network"]
        self.assertEqual(findings[0].classification, "di_required")
        self.assertIn("@Module", findings[0].di_markers)

    def test_star_import_in_other_module_classifies_uncertain(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _make_target_module(
                repo,
                "core/tracker",
                "com.example.tracker",
                sources={"E.kt": "class E"},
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
                "package com.example.feed\n\nimport com.example.tracker.*\n\nclass Use\n",
            )
            result = visibility_audit.run(
                repo,
                target_modules=(":core:tracker",),
                all_modules=[":core:tracker", ":feature:feed"],
                root_package="com.example",
            )
        findings = result[":core:tracker"]
        self.assertEqual(findings[0].classification, "star_import_uncertain")
        self.assertIn("star-import", findings[0].evidence)

    def test_internal_top_level_declaration_is_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _make_target_module(
                repo,
                "core/logger",
                "com.example.logger",
                sources={"Hidden.kt": "internal class Hidden\nclass Visible"},
            )
            result = visibility_audit.run(
                repo,
                target_modules=(":core:logger",),
                all_modules=[":core:logger"],
                root_package="com.example",
            )
        names = {f.simple_name for f in result[":core:logger"]}
        self.assertEqual(names, {"Visible"})

    def test_skips_declarations_inside_classes(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            body = (
                "class Outer {\n"
                "    class Nested\n"
                "    fun method() {}\n"
                "}\n"
                "fun topLevel() {}\n"
            )
            _make_target_module(
                repo,
                "core/utils",
                "com.example.utils",
                sources={"Mixed.kt": body},
            )
            result = visibility_audit.run(
                repo,
                target_modules=(":core:utils",),
                all_modules=[":core:utils"],
                root_package="com.example",
            )
        names = {(f.simple_name, f.kind) for f in result[":core:utils"]}
        self.assertEqual(names, {("Outer", "class"), ("topLevel", "fun")})

    def test_extension_functions_capture_function_name_not_receiver(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            body = (
                "fun Int?.orZero() = this ?: 0\n"
                "fun String.shout(): String = uppercase()\n"
                "val <T> List<T>.head: T? get() = firstOrNull()\n"
            )
            _make_target_module(
                repo,
                "core/utils",
                "com.example.utils",
                sources={"Ext.kt": body},
            )
            result = visibility_audit.run(
                repo,
                target_modules=(":core:utils",),
                all_modules=[":core:utils"],
                root_package="com.example",
            )
        names = {f.simple_name for f in result[":core:utils"]}
        self.assertEqual(names, {"orZero", "shout", "head"})

    def test_detects_sealed_and_data_class_kinds(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            body = (
                "sealed class State\n"
                "data class Foo(val x: Int)\n"
                "object Bar\n"
                "fun interface Cb\n"
            )
            _make_target_module(
                repo,
                "core/utils",
                "com.example.utils",
                sources={"Kinds.kt": body},
            )
            result = visibility_audit.run(
                repo,
                target_modules=(":core:utils",),
                all_modules=[":core:utils"],
                root_package="com.example",
            )
        by_name = {f.simple_name: f.kind for f in result[":core:utils"]}
        self.assertEqual(by_name["State"], "sealed_class")
        self.assertEqual(by_name["Foo"], "data_class")
        self.assertEqual(by_name["Bar"], "object")
        self.assertEqual(by_name["Cb"], "fun_interface")

    def test_p9_fixture_snapshot_matches_expected_output(self):
        """Pattern 9 fixture: a single module whose only caller of a top-level
        extension function lives in the declaring module itself. Snapshot
        regression for B6 — every declaration must classify as
        ``internalize_candidate``."""
        fixture = Path(__file__).parent / "fixtures" / "p9_intra_module_consumer"
        expected_path = fixture / "expected_output.txt"
        expected_lines = [
            line.rstrip()
            for line in expected_path.read_text().splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]

        result = visibility_audit.run(
            fixture,
            target_modules=(":moduleA",),
            all_modules=[":moduleA"],
            root_package="com.example.p9",
        )
        actual_lines: list[str] = []
        for module in sorted(result):
            for f in sorted(result[module], key=lambda x: (x.package, x.simple_name)):
                actual_lines.append(
                    f"{module}  {f.package}.{f.simple_name}  {f.kind}  "
                    f"{f.classification}  consumers={list(f.consumer_modules)}  "
                    f"intra_module_consumers={list(f.intra_module_consumers)}"
                )
        self.assertEqual(actual_lines, expected_lines)
        by_name = {f.simple_name: f for f in result[":moduleA"]}
        self.assertEqual(by_name["toDomain"].classification, "internalize_candidate")

    def test_intra_module_consumer_in_non_main_source_set_is_stripped(self):
        """Defense-in-depth check for B6: when the only consumer module
        rolls up to the declaring module itself (via a non-main source
        set inside the same module), the declaring module is excluded
        from the effective consumer set and the symbol reclassifies to
        ``internalize_candidate``. The original intra-module attribution
        is preserved on ``intra_module_consumers`` for transparency."""
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _make_target_module(
                repo,
                "moduleA",
                "com.example.b6.a",
                sources={"Mapper.kt": "fun toDomain(): Int = 0"},
            )
            # Same module, non-main source set (e.g. a flavor or variant
            # source set). The repo-wide import scan does NOT skip this
            # path because the skip prefix only covers ``src/main``, so
            # the file IS scanned and the import attributes back to the
            # declaring module via ``_module_for_file``.
            _write(
                repo
                / "moduleA"
                / "src"
                / "debug"
                / "kotlin"
                / "com"
                / "example"
                / "b6"
                / "a"
                / "consumer"
                / "Caller.kt",
                (
                    "package com.example.b6.a.consumer\n\n"
                    "import com.example.b6.a.toDomain\n\n"
                    "fun call() = toDomain()\n"
                ),
            )
            result = visibility_audit.run(
                repo,
                target_modules=(":moduleA",),
                all_modules=[":moduleA"],
                root_package="com.example.b6",
            )
        findings = result[":moduleA"]
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].simple_name, "toDomain")
        self.assertEqual(findings[0].classification, "internalize_candidate")
        self.assertEqual(findings[0].consumer_modules, ())
        self.assertEqual(findings[0].intra_module_consumers, (":moduleA",))
        self.assertIn(
            "intra-module consumer attribution dropped",
            findings[0].evidence,
        )

    def test_empty_root_package_raises_value_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _make_target_module(
                repo,
                "core/logger",
                "com.example.logger",
                sources={"A.kt": "class A"},
            )
            with self.assertRaises(ValueError) as ctx:
                visibility_audit.run(
                    repo,
                    target_modules=(":core:logger",),
                    all_modules=[":core:logger"],
                    root_package="",
                )
        self.assertIn("root_package", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
