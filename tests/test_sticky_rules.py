"""Focused unit tests for the A4 sticky-public rule pack (PR 8).

These tests drive ``analyzers.sticky_rules.apply_rules`` directly using
small synthetic ``VisibilityFinding`` lists plus tiny on-disk source
files written into a temporary directory. The fixture under
``tests/fixtures/p12_room_entity_field`` covers the end-to-end audit
behaviour; this file pins the lexical-floor edge cases of the rule
engine itself.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from modulith_android.analyzers import sticky_rules
from modulith_android.core.model import VisibilityFinding


def _finding(
    *,
    module: str = ":moduleA",
    package: str = "com.example.a",
    simple_name: str,
    kind: str = "data_class",
    file_path: str,
    line: int,
) -> VisibilityFinding:
    return VisibilityFinding(
        module=module,
        package=package,
        simple_name=simple_name,
        kind=kind,
        file_path=file_path,
        line=line,
        classification="internalize_candidate",
        evidence="0 imports across repo",
    )


def _write(root: Path, rel: str, content: str) -> str:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)
    return rel


class StickyRulesEntityTest(unittest.TestCase):
    def test_entity_self_pins_class(self) -> None:
        """``@Entity`` on a data class fires the ``self`` rule and pins
        the class itself to ``keep_public_sticky``."""
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            rel = _write(
                repo,
                "moduleA/src/main/kotlin/com/example/a/User.kt",
                "package com.example.a\n"
                "\n"
                "import androidx.room.Entity\n"
                "\n"
                "@Entity\n"
                "data class User(val id: Int)\n",
            )
            findings = {
                ":moduleA": [
                    _finding(simple_name="User", file_path=rel, line=6),
                ]
            }
            matches = sticky_rules.apply_rules(repo, findings)
            fqn = ":moduleA#com.example.a.User"
            self.assertIn(fqn, matches)
            self.assertTrue(
                any(m.relationship == "self" for m in matches[fqn])
            )

    def test_entity_field_types_pins_field_type(self) -> None:
        """``@Entity`` on a data class with a non-builtin field type pins
        every such field's declaring class via the ``field_types`` rule."""
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            user_rel = _write(
                repo,
                "moduleA/src/main/kotlin/com/example/a/User.kt",
                "package com.example.a\n"
                "\n"
                "import androidx.room.Entity\n"
                "\n"
                "@Entity\n"
                "data class User(val id: Int, val payload: Payload)\n",
            )
            payload_rel = _write(
                repo,
                "moduleA/src/main/kotlin/com/example/a/Payload.kt",
                "package com.example.a\n"
                "\n"
                "data class Payload(val x: Int)\n",
            )
            findings = {
                ":moduleA": [
                    _finding(simple_name="User", file_path=user_rel, line=6),
                    _finding(simple_name="Payload", file_path=payload_rel, line=3),
                ]
            }
            matches = sticky_rules.apply_rules(repo, findings)
            payload_fqn = ":moduleA#com.example.a.Payload"
            self.assertIn(payload_fqn, matches)
            relationships = {m.relationship for m in matches[payload_fqn]}
            self.assertIn("field_types", relationships)


class StickyRulesDaoTest(unittest.TestCase):
    def test_dao_self_pins_interface(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            rel = _write(
                repo,
                "moduleA/src/main/kotlin/com/example/a/UserDao.kt",
                "package com.example.a\n"
                "\n"
                "import androidx.room.Dao\n"
                "\n"
                "@Dao\n"
                "interface UserDao { fun all(): List<Int> }\n",
            )
            findings = {
                ":moduleA": [
                    _finding(
                        simple_name="UserDao", kind="interface", file_path=rel, line=6
                    )
                ]
            }
            matches = sticky_rules.apply_rules(repo, findings)
            fqn = ":moduleA#com.example.a.UserDao"
            self.assertIn(fqn, matches)


class StickyRulesMoshiConditionTest(unittest.TestCase):
    def test_json_class_with_generate_adapter_true_pins(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            rel = _write(
                repo,
                "moduleA/src/main/kotlin/com/example/a/Body.kt",
                "package com.example.a\n"
                "\n"
                "import com.squareup.moshi.JsonClass\n"
                "\n"
                "@JsonClass(generateAdapter = true)\n"
                "data class Body(val x: Int)\n",
            )
            findings = {
                ":moduleA": [_finding(simple_name="Body", file_path=rel, line=6)]
            }
            matches = sticky_rules.apply_rules(repo, findings)
            self.assertIn(":moduleA#com.example.a.Body", matches)

    def test_json_class_with_generate_adapter_false_does_not_pin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            rel = _write(
                repo,
                "moduleA/src/main/kotlin/com/example/a/Body.kt",
                "package com.example.a\n"
                "\n"
                "import com.squareup.moshi.JsonClass\n"
                "\n"
                "@JsonClass(generateAdapter = false)\n"
                "data class Body(val x: Int)\n",
            )
            findings = {
                ":moduleA": [_finding(simple_name="Body", file_path=rel, line=6)]
            }
            matches = sticky_rules.apply_rules(repo, findings)
            self.assertNotIn(":moduleA#com.example.a.Body", matches)


class StickyRulesUnknownAnnotationTest(unittest.TestCase):
    def test_unknown_annotation_does_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            rel = _write(
                repo,
                "moduleA/src/main/kotlin/com/example/a/Foo.kt",
                "package com.example.a\n"
                "\n"
                "@SomeUnrelatedAnnotation\n"
                "class Foo\n",
            )
            findings = {
                ":moduleA": [
                    _finding(
                        simple_name="Foo", kind="class", file_path=rel, line=4
                    )
                ]
            }
            matches = sticky_rules.apply_rules(repo, findings)
            self.assertEqual(matches, {})


class StickyRulesUserConfigTest(unittest.TestCase):
    def test_user_supplied_rule_extends_default_pack(self) -> None:
        """A user-defined rule added via ``merge_rules`` pins declarations
        carrying its annotation alongside the default rule pack."""
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            rel = _write(
                repo,
                "moduleA/src/main/kotlin/com/example/a/Thing.kt",
                "package com.example.a\n"
                "\n"
                "@com.acme.Sticky\n"
                "class Thing\n",
            )
            findings = {
                ":moduleA": [
                    _finding(
                        simple_name="Thing", kind="class", file_path=rel, line=4
                    )
                ]
            }
            # Empty user rules — defaults only — should NOT match a
            # ``@com.acme.Sticky`` annotation.
            self.assertEqual(
                sticky_rules.apply_rules(repo, findings, sticky_rules.DEFAULT_RULES),
                {},
            )
            # Adding a user rule pins the declaration.
            user_rule = sticky_rules.StickyRule(
                annotation_fqn="com.acme.Sticky", relationship="self"
            )
            merged = sticky_rules.merge_rules((user_rule,))
            matches = sticky_rules.apply_rules(repo, findings, merged)
            self.assertIn(":moduleA#com.example.a.Thing", matches)


if __name__ == "__main__":
    unittest.main()
