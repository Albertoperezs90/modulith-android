"""Snapshot + unit tests for the A2 member-import detection (PR 2).

The visibility audit's consumer-side import scan must recognise the
``import …Parent.member`` shape (members of an ``object`` or companion
pulled in directly) and attribute the reference to the parent symbol.
Without this, the parent is mis-classified as ``internalize_candidate``
because the member-form FQN never matches the declaration index, which
is keyed on the parent's simple name.

The fixture under ``tests/fixtures/p6_member_import/`` is the snapshot
guard: a moduleB consumer that imports ``Constants.KEY`` from moduleA
must surface ``Constants`` as ``keep_public_contract`` with ``:moduleB``
listed as a consumer. The two regex-level unit tests pin the lexical
contract of ``_strip_member_segment`` so a regression here is caught at
the regex layer too, not only at the end-to-end level.
"""

from __future__ import annotations

import unittest
from pathlib import Path

from modulith_android.analyzers import visibility_audit
from modulith_android.analyzers.visibility_audit import _strip_member_segment

_FIXTURE_ROOT = Path(__file__).parent / "fixtures"


def _projection(findings_by_module: dict) -> str:
    """Same shape as the A3 snapshot tests use — flatten each finding to
    ``"<module> <simple_name> <classification> [<sorted consumers>]"``."""
    lines: list[str] = []
    for module in sorted(findings_by_module):
        for f in sorted(findings_by_module[module], key=lambda x: (x.simple_name, x.line)):
            consumers = "[" + ", ".join(sorted(f.consumer_modules)) + "]"
            lines.append(f"{f.module} {f.simple_name} {f.classification} {consumers}")
    return "\n".join(lines) + "\n"


class MemberImportSnapshotTest(unittest.TestCase):
    def test_p6_member_import_classifies_parent_as_keep_public_contract(self):
        """Pattern 6 — moduleB imports ``Constants.KEY`` (member form). The
        parent object ``Constants`` declared in :moduleA must be picked up
        as ``keep_public_contract`` with :moduleB as its consumer, not as
        ``internalize_candidate``. Pre-A2 the member-form FQN never
        matched the declaration index and the parent was a false-positive
        candidate."""
        result = visibility_audit.run(
            _FIXTURE_ROOT / "p6_member_import",
            target_modules=(":moduleA",),
            all_modules=[":moduleA", ":moduleB"],
            root_package="com.example",
        )
        actual = _projection(result)
        expected = (_FIXTURE_ROOT / "p6_member_import" / "expected_output.txt").read_text()
        self.assertEqual(actual, expected)


class MemberImportRegexTest(unittest.TestCase):
    def test_member_form_import_strips_trailing_member(self):
        """``com.example.p6.a.Constants.KEY`` → attribute to ``Constants``
        (parent capitalised, member is an upper-case constant)."""
        self.assertEqual(
            _strip_member_segment("com.example.p6.a.Constants.KEY"),
            "com.example.p6.a.Constants",
        )

    def test_lowercase_member_function_still_strips_to_parent(self):
        """``com.example.p6.a.Constants.read`` → ``Constants`` (member is
        a lower-case function name; Kotlin convention permits both)."""
        self.assertEqual(
            _strip_member_segment("com.example.p6.a.Constants.read"),
            "com.example.p6.a.Constants",
        )

    def test_plain_class_import_is_unchanged(self):
        """``com.example.p6.a.Constants`` (no trailing member) must pass
        through untouched — A2 must not regress the existing class-import
        path, which is what every non-member import in the wild looks
        like."""
        self.assertEqual(
            _strip_member_segment("com.example.p6.a.Constants"),
            "com.example.p6.a.Constants",
        )

    def test_top_level_function_import_is_unchanged(self):
        """``com.example.foo.bar.helper`` — a top-level function in
        package ``com.example.foo.bar``. Second-to-last segment is
        lowercase, so the heuristic must NOT strip; otherwise we'd
        attribute the import to a non-existent ``bar`` symbol."""
        self.assertEqual(
            _strip_member_segment("com.example.foo.bar.helper"),
            "com.example.foo.bar.helper",
        )


if __name__ == "__main__":
    unittest.main()
