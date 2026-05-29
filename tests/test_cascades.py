from __future__ import annotations

import unittest

from modulith_android.core.cascades import used_by_transitive
from modulith_android.core.model import Edge, GraphSnapshot


class CascadesTests(unittest.TestCase):
    def test_chain_propagates_uses(self) -> None:
        snapshot = GraphSnapshot(
            modules=[":root", ":mid", ":leaf"],
            edges=[Edge(":mid", ":root"), Edge(":leaf", ":mid")],
        )
        counts = used_by_transitive(snapshot)
        self.assertEqual(counts[":root"], 2)
        self.assertEqual(counts[":mid"], 1)
        self.assertEqual(counts[":leaf"], 0)

    def test_diamond_counts_each_module_once(self) -> None:
        snapshot = GraphSnapshot(
            modules=[":a", ":b", ":c", ":d"],
            edges=[
                Edge(":b", ":a"),
                Edge(":c", ":a"),
                Edge(":d", ":b"),
                Edge(":d", ":c"),
            ],
        )
        counts = used_by_transitive(snapshot)
        self.assertEqual(counts[":a"], 3)
        self.assertEqual(counts[":b"], 1)
        self.assertEqual(counts[":c"], 1)


if __name__ == "__main__":
    unittest.main()
