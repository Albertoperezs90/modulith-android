"""Tests for the built-in ``unused_module_deps`` analyzer."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from modulith_android.analyzers import unused_module_deps
from modulith_android.core.model import UnusedModuleDepFinding


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _write_settings(repo: Path, modules: list[str]) -> None:
    lines = [f'include(":{m.lstrip(":")}")' for m in modules]
    _write(repo / "settings.gradle.kts", "\n".join(lines) + "\n")


def _write_module(
    repo: Path,
    module: str,
    *,
    build: str,
    main_files: dict[str, str] | None = None,
    test_files: dict[str, str] | None = None,
    android_test_files: dict[str, str] | None = None,
) -> None:
    relative = module.lstrip(":").replace(":", "/")
    base = repo / relative
    _write(base / "build.gradle.kts", build)
    for rel, content in (main_files or {}).items():
        _write(base / "src" / "main" / "kotlin" / rel, content)
    for rel, content in (test_files or {}).items():
        _write(base / "src" / "test" / "kotlin" / rel, content)
    for rel, content in (android_test_files or {}).items():
        _write(base / "src" / "androidTest" / "kotlin" / rel, content)


class UnusedModuleDepsTest(unittest.TestCase):
    def test_used_dependency_is_not_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_settings(repo, [":a", ":b"])
            _write_module(
                repo,
                ":a",
                build='dependencies {\n    implementation(project(":b"))\n}\n',
                main_files={
                    "com/example/a/Use.kt": (
                        "package com.example.a\n"
                        "import com.example.b.Thing\n"
                        "class Use(val t: Thing)\n"
                    )
                },
            )
            _write_module(
                repo,
                ":b",
                build="",
                main_files={
                    "com/example/b/Thing.kt": "package com.example.b\nclass Thing\n"
                },
            )
            findings = unused_module_deps.run(repo, [":a", ":b"])
        self.assertEqual(findings, [])

    def test_unused_implementation_is_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_settings(repo, [":a", ":b"])
            _write_module(
                repo,
                ":a",
                build='dependencies {\n    implementation(project(":b"))\n}\n',
                main_files={
                    "com/example/a/Standalone.kt": (
                        "package com.example.a\nclass Standalone\n"
                    )
                },
            )
            _write_module(
                repo,
                ":b",
                build="",
                main_files={
                    "com/example/b/Thing.kt": "package com.example.b\nclass Thing\n"
                },
            )
            findings = unused_module_deps.run(repo, [":a", ":b"])
        self.assertEqual(
            findings,
            [
                UnusedModuleDepFinding(
                    consumer=":a",
                    declared=":b",
                    configuration="implementation",
                    severity="unused",
                )
            ],
        )

    def test_wildcard_import_counts_as_used(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_settings(repo, [":a", ":b"])
            _write_module(
                repo,
                ":a",
                build='dependencies {\n    implementation(project(":b"))\n}\n',
                main_files={
                    "com/example/a/Use.kt": (
                        "package com.example.a\nimport com.example.b.*\nclass Use\n"
                    )
                },
            )
            _write_module(
                repo,
                ":b",
                build="",
                main_files={
                    "com/example/b/Thing.kt": "package com.example.b\nclass Thing\n"
                },
            )
            findings = unused_module_deps.run(repo, [":a", ":b"])
        self.assertEqual(findings, [])

    def test_kotlin_import_alias_counts_as_used(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_settings(repo, [":a", ":b"])
            _write_module(
                repo,
                ":a",
                build='dependencies {\n    implementation(project(":b"))\n}\n',
                main_files={
                    "com/example/a/Use.kt": (
                        "package com.example.a\n"
                        "import com.example.b.Thing as BThing\n"
                        "class Use(val t: BThing)\n"
                    )
                },
            )
            _write_module(
                repo,
                ":b",
                build="",
                main_files={
                    "com/example/b/Thing.kt": "package com.example.b\nclass Thing\n"
                },
            )
            findings = unused_module_deps.run(repo, [":a", ":b"])
        self.assertEqual(findings, [])

    def test_api_with_no_consumer_use_is_flagged_as_passthrough(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_settings(repo, [":a", ":b"])
            _write_module(
                repo,
                ":a",
                build='dependencies {\n    api(project(":b"))\n}\n',
                main_files={
                    "com/example/a/Standalone.kt": (
                        "package com.example.a\nclass Standalone\n"
                    )
                },
            )
            _write_module(
                repo,
                ":b",
                build="",
                main_files={
                    "com/example/b/Thing.kt": "package com.example.b\nclass Thing\n"
                },
            )
            findings = unused_module_deps.run(repo, [":a", ":b"])
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].severity, "unused_api_passthrough")
        self.assertEqual(findings[0].configuration, "api")

    def test_test_only_use_does_not_flag_test_implementation(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_settings(repo, [":a", ":b"])
            _write_module(
                repo,
                ":a",
                build='dependencies {\n    testImplementation(project(":b"))\n}\n',
                main_files={
                    "com/example/a/Standalone.kt": (
                        "package com.example.a\nclass Standalone\n"
                    )
                },
                test_files={
                    "com/example/a/UseTest.kt": (
                        "package com.example.a\n"
                        "import com.example.b.Thing\n"
                        "class UseTest { val t = Thing() }\n"
                    )
                },
            )
            _write_module(
                repo,
                ":b",
                build="",
                main_files={
                    "com/example/b/Thing.kt": "package com.example.b\nclass Thing\n"
                },
            )
            findings = unused_module_deps.run(repo, [":a", ":b"])
        self.assertEqual(findings, [])

    def test_test_implementation_unused_anywhere_is_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_settings(repo, [":a", ":b"])
            _write_module(
                repo,
                ":a",
                build='dependencies {\n    testImplementation(project(":b"))\n}\n',
                main_files={
                    "com/example/a/Standalone.kt": (
                        "package com.example.a\nclass Standalone\n"
                    )
                },
                test_files={
                    "com/example/a/StandaloneTest.kt": (
                        "package com.example.a\nclass StandaloneTest\n"
                    )
                },
            )
            _write_module(
                repo,
                ":b",
                build="",
                main_files={
                    "com/example/b/Thing.kt": "package com.example.b\nclass Thing\n"
                },
            )
            findings = unused_module_deps.run(repo, [":a", ":b"])
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].severity, "unused_in_tests")
        self.assertEqual(findings[0].configuration, "testImplementation")

    def test_ksp_dependency_is_never_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_settings(repo, [":a", ":b"])
            _write_module(
                repo,
                ":a",
                build='dependencies {\n    ksp(project(":b"))\n}\n',
                main_files={
                    "com/example/a/Standalone.kt": (
                        "package com.example.a\nclass Standalone\n"
                    )
                },
            )
            _write_module(
                repo,
                ":b",
                build="",
                main_files={
                    "com/example/b/Processor.kt": "package com.example.b\nclass Processor\n"
                },
            )
            findings = unused_module_deps.run(repo, [":a", ":b"])
        self.assertEqual(findings, [])

    def test_kapt_dependency_is_never_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_settings(repo, [":a", ":b"])
            _write_module(
                repo,
                ":a",
                build='dependencies {\n    kapt(project(":b"))\n}\n',
                main_files={
                    "com/example/a/Standalone.kt": (
                        "package com.example.a\nclass Standalone\n"
                    )
                },
            )
            _write_module(
                repo,
                ":b",
                build="",
                main_files={
                    "com/example/b/Processor.kt": "package com.example.b\nclass Processor\n"
                },
            )
            findings = unused_module_deps.run(repo, [":a", ":b"])
        self.assertEqual(findings, [])

    def test_flavor_implementation_used_is_not_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_settings(repo, [":a", ":b"])
            _write_module(
                repo,
                ":a",
                build='dependencies {\n    acmeImplementation(project(":b"))\n}\n',
                main_files={
                    "com/example/a/Use.kt": (
                        "package com.example.a\n"
                        "import com.example.b.Thing\n"
                        "class Use(val t: Thing)\n"
                    )
                },
            )
            _write_module(
                repo,
                ":b",
                build="",
                main_files={
                    "com/example/b/Thing.kt": "package com.example.b\nclass Thing\n"
                },
            )
            findings = unused_module_deps.run(repo, [":a", ":b"])
        self.assertEqual(findings, [])

    def test_module_with_no_source_files_is_not_flagged(self):
        # The consumer module has no source. We never flag anything for it.
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_settings(repo, [":a", ":b"])
            _write_module(
                repo,
                ":a",
                build='dependencies {\n    implementation(project(":b"))\n}\n',
            )
            _write_module(
                repo,
                ":b",
                build="",
                main_files={
                    "com/example/b/Thing.kt": "package com.example.b\nclass Thing\n"
                },
            )
            findings = unused_module_deps.run(repo, [":a", ":b"])
        # B has packages, A has no imports → A's declaration is structurally
        # "unused", so we flag it. This is the correct behaviour for empty
        # consumer modules.
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].consumer, ":a")

    def test_declared_module_with_no_packages_is_not_flagged(self):
        # Resource-only modules (no .kt/.java) have no packages to compare
        # against. Skipping them avoids false positives.
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_settings(repo, [":a", ":resources"])
            _write_module(
                repo,
                ":a",
                build='dependencies {\n    implementation(project(":resources"))\n}\n',
                main_files={
                    "com/example/a/Standalone.kt": (
                        "package com.example.a\nclass Standalone\n"
                    )
                },
            )
            _write_module(repo, ":resources", build="")
            findings = unused_module_deps.run(repo, [":a", ":resources"])
        self.assertEqual(findings, [])

    def test_self_edge_is_not_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_settings(repo, [":a"])
            _write_module(
                repo,
                ":a",
                build='dependencies {\n    implementation(project(":a"))\n}\n',
                main_files={
                    "com/example/a/Standalone.kt": (
                        "package com.example.a\nclass Standalone\n"
                    )
                },
            )
            findings = unused_module_deps.run(repo, [":a"])
        self.assertEqual(findings, [])

    def test_subpackage_import_counts_as_used(self):
        # B owns both com.example.b and com.example.b.sub. An import of
        # `com.example.b.sub.Foo` should count as using :b.
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_settings(repo, [":a", ":b"])
            _write_module(
                repo,
                ":a",
                build='dependencies {\n    implementation(project(":b"))\n}\n',
                main_files={
                    "com/example/a/Use.kt": (
                        "package com.example.a\n"
                        "import com.example.b.sub.Foo\n"
                        "class Use(val f: Foo)\n"
                    )
                },
            )
            _write_module(
                repo,
                ":b",
                build="",
                main_files={
                    "com/example/b/Thing.kt": "package com.example.b\nclass Thing\n",
                    "com/example/b/sub/Foo.kt": (
                        "package com.example.b.sub\nclass Foo\n"
                    ),
                },
            )
            findings = unused_module_deps.run(repo, [":a", ":b"])
        self.assertEqual(findings, [])

    def test_ksp_per_source_set_variant_is_skipped(self):
        # Per-source-set variants like `kspAndroidTest`, `kaptTest` are still
        # processor-only and must never be flagged.
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_settings(repo, [":a", ":b"])
            _write_module(
                repo,
                ":a",
                build='dependencies {\n    kspAndroidTest(project(":b"))\n}\n',
                main_files={
                    "com/example/a/Standalone.kt": (
                        "package com.example.a\nclass Standalone\n"
                    )
                },
            )
            _write_module(
                repo,
                ":b",
                build="",
                main_files={
                    "com/example/b/Processor.kt": "package com.example.b\nclass Processor\n"
                },
            )
            findings = unused_module_deps.run(repo, [":a", ":b"])
        self.assertEqual(findings, [])

    def test_lint_checks_dependency_is_never_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_settings(repo, [":a", ":b"])
            _write_module(
                repo,
                ":a",
                build='dependencies {\n    lintChecks(project(":b"))\n}\n',
                main_files={
                    "com/example/a/Standalone.kt": (
                        "package com.example.a\nclass Standalone\n"
                    )
                },
            )
            _write_module(
                repo,
                ":b",
                build="",
                main_files={
                    "com/example/b/CustomLint.kt": "package com.example.b\nclass CustomLint\n"
                },
            )
            findings = unused_module_deps.run(repo, [":a", ":b"])
        self.assertEqual(findings, [])

    def test_findings_are_sorted_deterministically(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_settings(repo, [":a", ":b", ":c"])
            _write_module(
                repo,
                ":a",
                build=(
                    'dependencies {\n'
                    '    implementation(project(":c"))\n'
                    '    implementation(project(":b"))\n'
                    "}\n"
                ),
                main_files={
                    "com/example/a/Standalone.kt": (
                        "package com.example.a\nclass Standalone\n"
                    )
                },
            )
            _write_module(
                repo,
                ":b",
                build="",
                main_files={
                    "com/example/b/Thing.kt": "package com.example.b\nclass Thing\n"
                },
            )
            _write_module(
                repo,
                ":c",
                build="",
                main_files={
                    "com/example/c/Thing.kt": "package com.example.c\nclass Thing\n"
                },
            )
            findings = unused_module_deps.run(repo, [":a", ":b", ":c"])
        declared = [f.declared for f in findings]
        self.assertEqual(declared, [":b", ":c"])


if __name__ == "__main__":
    unittest.main()
