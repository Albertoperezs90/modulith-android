from __future__ import annotations

import unittest

from modulith_android.core.cycles import find_cycles
from modulith_android.core.model import Edge, GraphSnapshot


class CyclesTests(unittest.TestCase):
    def test_acyclic_graph_has_no_cycles(self) -> None:
        snapshot = GraphSnapshot(
            modules=[":a", ":b", ":c"],
            edges=[Edge(":a", ":b"), Edge(":b", ":c")],
        )
        self.assertEqual(find_cycles(snapshot), [])

    def test_two_node_cycle_detected(self) -> None:
        snapshot = GraphSnapshot(
            modules=[":a", ":b"],
            edges=[Edge(":a", ":b"), Edge(":b", ":a")],
        )
        cycles = find_cycles(snapshot)
        self.assertEqual(len(cycles), 1)
        self.assertEqual(sorted(cycles[0]), [":a", ":b"])

    def test_three_node_cycle_detected(self) -> None:
        snapshot = GraphSnapshot(
            modules=[":a", ":b", ":c", ":d"],
            edges=[
                Edge(":a", ":b"),
                Edge(":b", ":c"),
                Edge(":c", ":a"),
                Edge(":d", ":a"),
            ],
        )
        cycles = find_cycles(snapshot)
        self.assertEqual(len(cycles), 1)
        self.assertEqual(sorted(cycles[0]), [":a", ":b", ":c"])


if __name__ == "__main__":
    unittest.main()
