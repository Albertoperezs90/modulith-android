from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from modulith_android.common.paths import discover_modules
from modulith_android.parsers.gradle_modules import (
    extract_main_edges,
    extract_test_edges,
    parse,
)


def _write_module(repo: Path, module_path: str, build_gradle: str) -> None:
    folder = repo / module_path.lstrip(":").replace(":", "/")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "build.gradle").write_text(build_gradle)


def _write_module_kts(repo: Path, module_path: str, build_gradle_kts: str) -> None:
    folder = repo / module_path.lstrip(":").replace(":", "/")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "build.gradle.kts").write_text(build_gradle_kts)


class ParserTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_main_edges_extracted(self) -> None:
        _write_module(
            self.repo,
            ":feature:a",
            """
            dependencies {
                implementation project(':core:logger')
                api project(":core:network")
                implementation 'androidx.core:core-ktx:1.0.0'
            }
            """,
        )
        edges = extract_main_edges(self.repo, [":feature:a"])
        self.assertEqual(
            sorted((e.source, e.target) for e in edges),
            [(":feature:a", ":core:logger"), (":feature:a", ":core:network")],
        )

    def test_commented_edges_ignored(self) -> None:
        _write_module(
            self.repo,
            ":feature:a",
            """
            dependencies {
                // implementation project(':core:dead_code')
                /* implementation project(':core:also_dead') */
                implementation project(':core:live')
            }
            """,
        )
        edges = extract_main_edges(self.repo, [":feature:a"])
        targets = sorted(e.target for e in edges)
        self.assertEqual(targets, [":core:live"])

    def test_block_open_inside_line_comment_does_not_eat_following_edges(self) -> None:
        _write_module(
            self.repo,
            ":feature:a",
            """
            dependencies {
                // disabled /* temporarily
                implementation project(':core:foo')
                // hmm */
                implementation project(':core:bar')
            }
            """,
        )
        edges = extract_main_edges(self.repo, [":feature:a"])
        targets = sorted(e.target for e in edges)
        self.assertEqual(targets, [":core:bar", ":core:foo"])

    def test_test_edges_separated(self) -> None:
        _write_module(
            self.repo,
            ":feature:a",
            """
            dependencies {
                implementation project(':core:foo')
                testImplementation project(':core:test')
                androidTestImplementation project(':core:atest')
                debugImplementation project(':core:debug')
                releaseImplementation project(':core:rel')
                acmeImplementation project(':core:flavour')
            }
            """,
        )
        main = extract_main_edges(self.repo, [":feature:a"])
        test = extract_test_edges(self.repo, [":feature:a"])
        self.assertEqual(sorted(e.target for e in main), [":core:foo"])
        self.assertEqual(
            sorted(e.target for e in test),
            [":core:atest", ":core:debug", ":core:flavour", ":core:rel", ":core:test"],
        )

    def test_parse_returns_snapshot_with_modules_preserved(self) -> None:
        _write_module(
            self.repo,
            ":feature:a",
            "dependencies { implementation project(':core:b') }",
        )
        _write_module(self.repo, ":core:b", "dependencies {}")
        snapshot = parse(self.repo, [":feature:a", ":core:b"])
        self.assertEqual(snapshot.modules, [":feature:a", ":core:b"])
        self.assertEqual(len(snapshot.edges), 1)
        self.assertEqual(snapshot.edges[0].source, ":feature:a")
        self.assertEqual(snapshot.edges[0].target, ":core:b")

    def test_parse_reads_build_gradle_kts(self) -> None:
        _write_module_kts(
            self.repo,
            ":feature:a",
            """
            dependencies {
                implementation(project(":core:logger"))
                api(project(":core:network"))
            }
            """,
        )
        edges = extract_main_edges(self.repo, [":feature:a"])
        self.assertEqual(
            sorted(e.target for e in edges),
            [":core:logger", ":core:network"],
        )

    def test_discover_modules_falls_back_to_settings_kts(self) -> None:
        (self.repo / "settings.gradle.kts").write_text(
            'rootProject.name = "demo"\n'
            'include(":core:logger")\n'
            'include(":feature:feed")\n'
        )
        modules = discover_modules(self.repo)
        self.assertEqual(modules, [":core:logger", ":feature:feed"])

    def test_discover_modules_prefers_groovy_when_both_exist(self) -> None:
        (self.repo / "settings.gradle").write_text("include ':core:groovy'\n")
        (self.repo / "settings.gradle.kts").write_text('include(":core:kts")\n')
        self.assertEqual(discover_modules(self.repo), [":core:groovy"])

    def test_discover_modules_raises_when_neither_settings_file_exists(self) -> None:
        with self.assertRaises(FileNotFoundError) as ctx:
            discover_modules(self.repo)
        self.assertIn("settings.gradle.kts", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
