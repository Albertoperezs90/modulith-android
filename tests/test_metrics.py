from __future__ import annotations

import unittest

from modulith_android.core.metrics import depends_on, used_by_direct
from modulith_android.core.model import Edge, GraphSnapshot


class MetricsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.snapshot = GraphSnapshot(
            modules=[":a", ":b", ":c", ":d"],
            edges=[
                Edge(":b", ":a"),
                Edge(":c", ":a"),
                Edge(":d", ":a"),
                Edge(":c", ":b"),
            ],
        )

    def test_used_by_direct_counts_incoming_edges(self) -> None:
        counts = used_by_direct(self.snapshot)
        self.assertEqual(counts[":a"], 3)
        self.assertEqual(counts[":b"], 1)
        self.assertEqual(counts[":c"], 0)
        self.assertEqual(counts[":d"], 0)

    def test_depends_on_counts_outgoing_edges(self) -> None:
        counts = depends_on(self.snapshot)
        self.assertEqual(counts[":a"], 0)
        self.assertEqual(counts[":b"], 1)
        self.assertEqual(counts[":c"], 2)
        self.assertEqual(counts[":d"], 1)

    def test_edges_with_unknown_endpoints_are_ignored(self) -> None:
        snapshot = GraphSnapshot(
            modules=[":a"],
            edges=[Edge(":a", ":missing"), Edge(":missing", ":a")],
        )
        self.assertEqual(used_by_direct(snapshot)[":a"], 0)
        self.assertEqual(depends_on(snapshot)[":a"], 0)


if __name__ == "__main__":
    unittest.main()
