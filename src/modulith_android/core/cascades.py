"""Transitive usage via BFS on the reversed adjacency."""

from __future__ import annotations

from collections import deque

from .model import GraphSnapshot


def used_by_transitive_sets(snapshot: GraphSnapshot) -> dict[str, list[str]]:
    reverse_adj: dict[str, set[str]] = {m: set() for m in snapshot.modules}
    for edge in snapshot.edges:
        if edge.source in reverse_adj and edge.target in reverse_adj:
            reverse_adj[edge.target].add(edge.source)

    result: dict[str, list[str]] = {}
    for module in snapshot.modules:
        visited: set[str] = set()
        queue: deque[str] = deque(reverse_adj[module])
        while queue:
            current = queue.popleft()
            if current in visited:
                continue
            visited.add(current)
            queue.extend(reverse_adj.get(current, ()))
        result[module] = sorted(visited)
    return result


def used_by_transitive(snapshot: GraphSnapshot) -> dict[str, int]:
    return {m: len(s) for m, s in used_by_transitive_sets(snapshot).items()}
