"""Focused unit tests for the B9 service-locator detector (PR 9).

The detector tags a public interface ``structural_blocker`` when every
property member's type is itself an internalisation candidate and the
interface has at least one cross-module consumer. For each blocked
candidate it gates, a ``gated_by_interfaces`` back-pointer is added to
the candidate's finding.

Threshold rule used here: 100 % of property members reference candidate
types AND ≥ 1 property AND ≥ 1 cross-module consumer. No minimum
property count — a single property of candidate type is enough to
entangle the candidate with one structural decision, which is what the
B9 proposal is trying to surface. See PR 9 dispatch for the rationale.

The end-to-end snapshot lives at the bottom and runs against
``tests/fixtures/p4_service_locator``.
"""

from __future__ import annotations

import contextlib
import tempfile
import textwrap
import unittest
from pathlib import Path

from modulith_android.analyzers import signature_index, visibility_audit

_FIXTURE_ROOT = Path(__file__).parent / "fixtures"


def _write_module(
    repo: Path,
    module_name: str,
    package: str,
    files: dict[str, str],
) -> None:
    """Materialise a Kotlin module under ``repo / module_name`` with the
    given ``{filename: source}`` map. Each file is placed under
    ``src/main/kotlin/<package-path>/<filename>``."""
    pkg_path = repo / module_name / "src" / "main" / "kotlin" / Path(*package.split("."))
    pkg_path.mkdir(parents=True, exist_ok=True)
    for filename, source in files.items():
        (pkg_path / filename).write_text(textwrap.dedent(source).lstrip())
    (repo / module_name / "build.gradle.kts").write_text("plugins {\n    kotlin(\"jvm\")\n}\n")


def _write_repo(repo: Path, module_names: tuple[str, ...]) -> None:
    """Materialise ``settings.gradle.kts`` and ``modulith.toml`` so the
    repo passes the audit's preconditions."""
    repo.mkdir(parents=True, exist_ok=True)
    includes = "\n".join(f'include(":{m}")' for m in module_names)
    (repo / "settings.gradle.kts").write_text(
        f'rootProject.name = "synthetic"\n\n{includes}\n'
    )
    layer_names = ", ".join(f'"{m}"' for m in module_names)
    (repo / "modulith.toml").write_text(
        "[scan]\nroot_package = \"com.example\"\n\n"
        f"[layers]\nnames = [{layer_names}]\n\n"
        "[visibility]\n"
        "target_modules = ["
        + ", ".join(f'":{m}"' for m in module_names)
        + "]\n"
    )


def _run(repo: Path, target_modules: tuple[str, ...]) -> dict[str, list]:
    return visibility_audit.run(
        repo,
        target_modules=target_modules,
        all_modules=list({m.lstrip(":") for m in target_modules} | {":moduleA", ":moduleB"}),
        root_package="com.example",
    )


def _finding(result, simple_name: str):
    """Locate a single finding by simple_name across the per-module dict."""
    for findings in result.values():
        for f in findings:
            if f.simple_name == simple_name:
                return f
    return None


class InterfaceSurfaceCollectionTest(unittest.TestCase):
    """``collect_interface_surfaces`` is the building block the detector
    walks. The behaviour has to be precise — top-level scan
    deliberately skips indented members, and the surface collector is
    the only place B9 inspects them."""

    def test_collects_single_property_interface(self):
        with _tmp_repo() as repo:
            _write_module(
                repo,
                "moduleA",
                "com.example.a",
                {"AppLocator.kt": """
                    package com.example.a

                    interface AppLocator {
                        val useCase: UseCase
                    }

                    interface UseCase
                """},
            )
            surfaces = signature_index.collect_interface_surfaces(repo, (":moduleA",))
        names = sorted(s.holder for s in surfaces)
        self.assertEqual(names, ["AppLocator"])
        locator = next(s for s in surfaces if s.holder == "AppLocator")
        self.assertEqual(len(locator.properties), 1)
        self.assertEqual(locator.properties[0].member, "AppLocator.useCase")
        self.assertEqual(locator.properties[0].types, ("UseCase",))

    def test_skips_fun_interface(self):
        with _tmp_repo() as repo:
            _write_module(
                repo,
                "moduleA",
                "com.example.a",
                {"Single.kt": """
                    package com.example.a

                    fun interface Handler {
                        fun handle(payload: Payload)
                    }

                    interface Payload
                """},
            )
            surfaces = signature_index.collect_interface_surfaces(repo, (":moduleA",))
        self.assertEqual([s.holder for s in surfaces], [])

    def test_skips_sealed_interface(self):
        with _tmp_repo() as repo:
            _write_module(
                repo,
                "moduleA",
                "com.example.a",
                {"Sealed.kt": """
                    package com.example.a

                    sealed interface Result {
                        val payload: Payload
                    }

                    interface Payload
                """},
            )
            surfaces = signature_index.collect_interface_surfaces(repo, (":moduleA",))
        self.assertEqual([s.holder for s in surfaces], [])


class DetectorThresholdTest(unittest.TestCase):
    """The detector fires only when every property type is a candidate
    AND there is at least one cross-module consumer."""

    def test_single_candidate_property_with_consumer_fires(self):
        """The exact Pattern 4 shape — one property, candidate-typed,
        and a cross-module consumer of the interface itself."""
        with _tmp_repo() as repo:
            _write_module(
                repo,
                "moduleA",
                "com.example.a",
                {
                    "UseCase.kt": "package com.example.a\n\ninterface UseCase\n",
                    "AppLocator.kt": """
                        package com.example.a

                        interface AppLocator {
                            val useCase: UseCase
                        }
                    """,
                },
            )
            _write_module(
                repo,
                "moduleB",
                "com.example.b",
                {"Consumer.kt": """
                    package com.example.b

                    import com.example.a.AppLocator

                    class Bootstrap(locator: AppLocator) {
                        init { locator.useCase }
                    }
                """},
            )
            result = _run(repo, (":moduleA",))
        locator = _finding(result, "AppLocator")
        usecase = _finding(result, "UseCase")
        self.assertIsNotNone(locator)
        self.assertEqual(locator.classification, "structural_blocker")
        self.assertIn("UseCase", locator.evidence)
        self.assertIsNotNone(usecase)
        self.assertEqual(usecase.classification, "blocked")
        self.assertEqual(usecase.gated_by_interfaces, ("AppLocator",))

    def test_mixed_candidate_and_non_candidate_property_types_does_not_fire(self):
        """Two properties; one is candidate-typed, the other references a
        non-candidate type (a String built-in is filtered out so the
        property contributes "no candidate types"). Detector requires
        100 % candidate coverage — does NOT fire."""
        with _tmp_repo() as repo:
            _write_module(
                repo,
                "moduleA",
                "com.example.a",
                {
                    "UseCase.kt": "package com.example.a\n\ninterface UseCase\n",
                    "Locator.kt": """
                        package com.example.a

                        interface Locator {
                            val useCase: UseCase
                            val label: String
                        }
                    """,
                },
            )
            _write_module(
                repo,
                "moduleB",
                "com.example.b",
                {"Consumer.kt": """
                    package com.example.b

                    import com.example.a.Locator

                    class Bootstrap(l: Locator) { init { l.label } }
                """},
            )
            result = _run(repo, (":moduleA",))
        locator = _finding(result, "Locator")
        self.assertIsNotNone(locator)
        self.assertNotEqual(locator.classification, "structural_blocker")

    def test_no_cross_module_consumer_does_not_fire(self):
        """The interface has a candidate-typed property but no
        cross-module consumer — it's just a candidate itself, not a
        structural blocker. Detector does NOT fire (the entanglement
        only matters when other modules can see the locator)."""
        with _tmp_repo() as repo:
            _write_module(
                repo,
                "moduleA",
                "com.example.a",
                {
                    "UseCase.kt": "package com.example.a\n\ninterface UseCase\n",
                    "Locator.kt": """
                        package com.example.a

                        interface Locator {
                            val useCase: UseCase
                        }
                    """,
                },
            )
            # No moduleB consumer.
            result = _run(repo, (":moduleA",))
        locator = _finding(result, "Locator")
        self.assertIsNotNone(locator)
        # ``Locator`` has no consumers anywhere, so it lands as
        # ``internalize_candidate`` (B9 explicitly skips that case).
        self.assertNotEqual(locator.classification, "structural_blocker")

    def test_class_with_candidate_property_does_not_fire(self):
        """B9 is interface-shape only. A class with a candidate-typed
        property is the classic Pattern 1 holder shape (A1's territory);
        we do not promote it to ``structural_blocker``."""
        with _tmp_repo() as repo:
            _write_module(
                repo,
                "moduleA",
                "com.example.a",
                {
                    "UseCase.kt": "package com.example.a\n\ninterface UseCase\n",
                    "Locator.kt": """
                        package com.example.a

                        class Locator {
                            val useCase: UseCase = TODO()
                        }
                    """,
                },
            )
            _write_module(
                repo,
                "moduleB",
                "com.example.b",
                {"Consumer.kt": """
                    package com.example.b

                    import com.example.a.Locator

                    class Bootstrap(val l: Locator)
                """},
            )
            result = _run(repo, (":moduleA",))
        locator = _finding(result, "Locator")
        self.assertIsNotNone(locator)
        self.assertNotEqual(locator.classification, "structural_blocker")

    def test_existing_blocked_classification_is_preserved_outside_b9(self):
        """A1's ``blocked`` rows that B9 does NOT gate must keep their
        classification — we only stamp ``gated_by_interfaces`` on the
        rows whose type is held by a service-locator surface."""
        with _tmp_repo() as repo:
            _write_module(
                repo,
                "moduleA",
                "com.example.a",
                {
                    "Foo.kt": "package com.example.a\n\nclass Foo\n",
                    "Holder.kt": """
                        package com.example.a

                        class Holder(val foo: Foo)
                    """,
                },
            )
            _write_module(
                repo,
                "moduleB",
                "com.example.b",
                {"Consumer.kt": """
                    package com.example.b

                    import com.example.a.Holder

                    class Use(val h: Holder)
                """},
            )
            result = _run(repo, (":moduleA",))
        foo = _finding(result, "Foo")
        self.assertIsNotNone(foo)
        self.assertEqual(foo.classification, "blocked")
        # Holder is a class, not an interface — B9 doesn't fire.
        self.assertEqual(foo.gated_by_interfaces, ())


class SnapshotTest(unittest.TestCase):
    """End-to-end snapshot against the committed Pattern 4 fixture so
    the report's projection stays byte-stable."""

    def test_p4_service_locator(self):
        fixture = _FIXTURE_ROOT / "p4_service_locator"
        result = visibility_audit.run(
            fixture,
            target_modules=(":moduleA",),
            all_modules=[":moduleA", ":moduleB"],
            root_package="com.example",
        )
        lines: list[str] = []
        for module in sorted(result):
            for f in sorted(result[module], key=lambda x: (x.simple_name, x.line)):
                chain = ", ".join(f"{e.module} {e.member}" for e in f.holder_chain)
                gated = ", ".join(f.gated_by_interfaces)
                lines.append(
                    f"{f.module} {f.simple_name} {f.classification} "
                    f"[{chain}] gated_by=[{gated}]"
                )
        actual = "\n".join(lines) + "\n"
        expected = (fixture / "expected_output.txt").read_text()
        self.assertEqual(actual, expected)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def _tmp_repo():
    with tempfile.TemporaryDirectory() as raw:
        repo = Path(raw)
        _write_repo(repo, ("moduleA", "moduleB"))
        yield repo


if __name__ == "__main__":
    unittest.main()
