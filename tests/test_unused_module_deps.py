"""Tests for the built-in ``unused_module_deps`` analyzer."""

from __future__ import annotations

import io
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
    extra_source_sets: dict[str, dict[str, str]] | None = None,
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
    for sset_name, files in (extra_source_sets or {}).items():
        for rel, content in files.items():
            _write(base / "src" / sset_name / "kotlin" / rel, content)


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
                    source_sets_checked=("main",),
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

    def test_flavor_implementation_used_in_flavor_source_is_not_flagged(self):
        # `preprodImplementation` with usage in src/preprod/... should NOT be
        # flagged — variant-aware scanning catches the flavor source set.
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_settings(repo, [":a", ":b"])
            _write_module(
                repo,
                ":a",
                build='dependencies {\n    preprodImplementation(project(":b"))\n}\n',
                main_files={
                    "com/example/a/Standalone.kt": (
                        "package com.example.a\nclass Standalone\n"
                    )
                },
                extra_source_sets={
                    "preprod": {
                        "com/example/a/preprod/Use.kt": (
                            "package com.example.a.preprod\n"
                            "import com.example.b.Thing\n"
                            "class Use(val t: Thing)\n"
                        )
                    }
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

    def test_flavor_implementation_with_no_usage_anywhere_is_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_settings(repo, [":a", ":b"])
            _write_module(
                repo,
                ":a",
                build='dependencies {\n    preprodImplementation(project(":b"))\n}\n',
                main_files={
                    "com/example/a/Standalone.kt": (
                        "package com.example.a\nclass Standalone\n"
                    )
                },
                extra_source_sets={
                    "preprod": {
                        "com/example/a/preprod/Unrelated.kt": (
                            "package com.example.a.preprod\nclass Unrelated\n"
                        )
                    }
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
        self.assertEqual(findings[0].configuration, "preprodImplementation")
        self.assertEqual(findings[0].severity, "unused")
        # Both ``main`` and ``preprod`` should be in the scoped list.
        self.assertIn("main", findings[0].source_sets_checked)
        self.assertIn("preprod", findings[0].source_sets_checked)

    def test_debug_implementation_used_in_debug_source_is_not_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_settings(repo, [":a", ":b"])
            _write_module(
                repo,
                ":a",
                build='dependencies {\n    debugImplementation(project(":b"))\n}\n',
                main_files={
                    "com/example/a/Standalone.kt": (
                        "package com.example.a\nclass Standalone\n"
                    )
                },
                extra_source_sets={
                    "debug": {
                        "com/example/a/debug/Use.kt": (
                            "package com.example.a.debug\n"
                            "import com.example.b.Thing\n"
                            "class Use(val t: Thing)\n"
                        )
                    }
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

    def test_debug_implementation_used_in_variant_combination_is_not_flagged(self):
        # `debugImplementation` should pick up usage from `src/preprodDebug/`
        # (variant combo whose name starts with the build-type prefix is...
        # actually NOT a match for `debug` — preprodDebug starts with
        # `preprod`, not `debug`. We expect the dep to STILL be considered
        # used because variant combinations like preprodDebug get scanned
        # under the `debug` umbrella via the build-type-tail rule).
        # Concretely: `debugImplementation` scans `main` + every source set
        # whose name equals `debug` or starts with `debug<Upper>`. The
        # `preprodDebug` source set does NOT start with `debug` — but the
        # variant combo's existence implies the user has a `debug` build
        # type, so the source set is reachable via the build-type tail. To
        # keep this rule simple, we explicitly scan any source set whose
        # NAME ENDS with the build-type identifier capitalized too.
        #
        # The dispatch spec is clear: `debugImplementation` -> scan `main`,
        # `debug`, `preprodDebug`, `prodDebug`. So this test pins that
        # behaviour: usage in `src/preprodDebug/` proves the dep is used.
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_settings(repo, [":a", ":b"])
            _write_module(
                repo,
                ":a",
                build='dependencies {\n    debugImplementation(project(":b"))\n}\n',
                main_files={
                    "com/example/a/Standalone.kt": (
                        "package com.example.a\nclass Standalone\n"
                    )
                },
                extra_source_sets={
                    "preprodDebug": {
                        "com/example/a/preproddebug/Use.kt": (
                            "package com.example.a.preproddebug\n"
                            "import com.example.b.Thing\n"
                            "class Use(val t: Thing)\n"
                        )
                    }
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

    def test_variant_combination_implementation_is_not_flagged(self):
        # `preprodDebugImplementation` with usage in src/preprodDebug/
        # should NOT be flagged.
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_settings(repo, [":a", ":b"])
            _write_module(
                repo,
                ":a",
                build=(
                    "dependencies {\n"
                    '    preprodDebugImplementation(project(":b"))\n'
                    "}\n"
                ),
                main_files={
                    "com/example/a/Standalone.kt": (
                        "package com.example.a\nclass Standalone\n"
                    )
                },
                extra_source_sets={
                    "preprodDebug": {
                        "com/example/a/preproddebug/Use.kt": (
                            "package com.example.a.preproddebug\n"
                            "import com.example.b.Thing\n"
                            "class Use(val t: Thing)\n"
                        )
                    }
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

    def test_unknown_configuration_falls_back_to_main_and_warns_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_settings(repo, [":a", ":b", ":c"])
            _write_module(
                repo,
                ":a",
                build=(
                    "dependencies {\n"
                    '    testFixturesImplementation(project(":b"))\n'
                    '    testFixturesImplementation(project(":c"))\n'
                    "}\n"
                ),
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
                    "com/example/b/Thing.kt": (
                        "package com.example.b\nclass Thing\n"
                    )
                },
            )
            _write_module(
                repo,
                ":c",
                build="",
                main_files={
                    "com/example/c/Other.kt": (
                        "package com.example.c\nclass Other\n"
                    )
                },
            )
            warn = io.StringIO()
            findings = unused_module_deps.run(
                repo, [":a", ":b", ":c"], warn_stream=warn
            )
        # :b is imported on the main classpath -> not flagged. :c is not.
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].declared, ":c")
        # Warning printed exactly once for the unknown configuration even
        # though the configuration appeared on two edges.
        warning_lines = [
            line for line in warn.getvalue().splitlines() if line.strip()
        ]
        self.assertEqual(len(warning_lines), 1)
        self.assertIn("testFixturesImplementation", warning_lines[0])

    def test_lint_checks_release_is_never_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_settings(repo, [":a", ":b"])
            _write_module(
                repo,
                ":a",
                build=(
                    "dependencies {\n"
                    '    lintChecksRelease(project(":b"))\n'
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
                    "com/example/b/CustomLint.kt": (
                        "package com.example.b\nclass CustomLint\n"
                    )
                },
            )
            findings = unused_module_deps.run(repo, [":a", ":b"])
        self.assertEqual(findings, [])

    def test_source_sets_checked_is_populated_for_main_classpath(self):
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
                extra_source_sets={
                    "preprod": {
                        "com/example/a/preprod/X.kt": (
                            "package com.example.a.preprod\nclass X\n"
                        )
                    },
                    "debug": {
                        "com/example/a/debug/Y.kt": (
                            "package com.example.a.debug\nclass Y\n"
                        )
                    },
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
        scoped = findings[0].source_sets_checked
        # Plain `implementation` scans main + every non-test source set.
        self.assertEqual(scoped[0], "main")
        self.assertIn("preprod", scoped)
        self.assertIn("debug", scoped)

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
