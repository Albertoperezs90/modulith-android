from __future__ import annotations

import unittest

from modulith_android.core.model import Edge, GraphSnapshot
from modulith_android.core.violations import find_violations, is_violation

_CLEAN_ARCH: frozenset[tuple[str, str]] = frozenset(
    {
        ("core", "data"),
        ("core", "feature"),
        ("data", "feature"),
    }
)


class ViolationsTests(unittest.TestCase):
    def test_forbidden_edges_detected(self) -> None:
        self.assertTrue(is_violation(Edge(":core:foo", ":data:bar"), _CLEAN_ARCH))
        self.assertTrue(is_violation(Edge(":core:foo", ":feature:bar"), _CLEAN_ARCH))
        self.assertTrue(is_violation(Edge(":data:foo", ":feature:bar"), _CLEAN_ARCH))

    def test_allowed_edges_pass(self) -> None:
        self.assertFalse(is_violation(Edge(":feature:foo", ":data:bar"), _CLEAN_ARCH))
        self.assertFalse(is_violation(Edge(":data:foo", ":core:bar"), _CLEAN_ARCH))
        self.assertFalse(is_violation(Edge(":feature:foo", ":core:bar"), _CLEAN_ARCH))
        self.assertFalse(is_violation(Edge(":core:foo", ":core:bar"), _CLEAN_ARCH))

    def test_find_violations_returns_only_offending_edges(self) -> None:
        snapshot = GraphSnapshot(
            modules=[":core:a", ":data:b", ":feature:c"],
            edges=[
                Edge(":core:a", ":data:b"),
                Edge(":feature:c", ":core:a"),
                Edge(":data:b", ":core:a"),
            ],
        )
        violations = find_violations(snapshot, _CLEAN_ARCH)
        self.assertEqual(len(violations), 1)
        self.assertEqual(violations[0].source, ":core:a")
        self.assertEqual(violations[0].target, ":data:b")

    def test_empty_forbidden_set_means_no_violations(self) -> None:
        snapshot = GraphSnapshot(
            modules=[":core:a", ":data:b"],
            edges=[Edge(":core:a", ":data:b")],
        )
        self.assertEqual(find_violations(snapshot, frozenset()), [])


if __name__ == "__main__":
    unittest.main()
