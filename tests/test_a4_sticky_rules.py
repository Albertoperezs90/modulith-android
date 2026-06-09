"""End-to-end snapshot test for the A4 sticky-public rule pack (PR 8).

Pattern 12 ships a single-module Android-library scaffold with a Room
``@Entity`` carrying a field whose type lives in the same module, plus a
``@Dao`` interface. Post-A4 the audit must classify all three
declarations (``UserEntity``, ``Payload``, ``UserDao``) as
``keep_public_sticky`` — Payload via the field-types rule, the other two
via the self rule.

The projection format matches ``test_a1_transitive_exposure``: one line
per finding, ``"<module> <simple_name> <classification> [<chain>]"``.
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
            chain = ", ".join(f"{e.module} {e.member}" for e in f.holder_chain)
            lines.append(f"{f.module} {f.simple_name} {f.classification} [{chain}]")
    return "\n".join(lines) + "\n"


class StickyPublicSnapshotTest(unittest.TestCase):
    def test_p12_room_entity_field_pins_self_and_field_types(self) -> None:
        repo = _FIXTURE_ROOT / "p12_room_entity_field"
        result = visibility_audit.run(
            repo,
            target_modules=(":moduleA",),
            all_modules=[":moduleA"],
            root_package="com.example",
        )
        actual = _projection(result)
        expected = (repo / "expected_output.txt").read_text()
        self.assertEqual(actual, expected)


if __name__ == "__main__":
    unittest.main()
