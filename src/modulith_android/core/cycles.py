"""Iterative Tarjan strongly-connected components."""

from __future__ import annotations

from .model import GraphSnapshot


def find_cycles(snapshot: GraphSnapshot) -> list[list[str]]:
    adj: dict[str, list[str]] = {m: [] for m in snapshot.modules}
    for edge in snapshot.edges:
        if edge.source in adj and edge.target in adj:
            adj[edge.source].append(edge.target)

    index_counter = [0]
    stack: list[str] = []
    on_stack: set[str] = set()
    indices: dict[str, int] = {}
    lowlinks: dict[str, int] = {}
    result: list[list[str]] = []

    for root in snapshot.modules:
        if root in indices:
            continue
        work_stack: list[tuple[str, int]] = [(root, 0)]
        call_stack: list[str] = []
        while work_stack:
            node, child_idx = work_stack.pop()
            if child_idx == 0:
                indices[node] = index_counter[0]
                lowlinks[node] = index_counter[0]
                index_counter[0] += 1
                stack.append(node)
                on_stack.add(node)
                call_stack.append(node)
            neighbors = adj[node]
            if child_idx < len(neighbors):
                work_stack.append((node, child_idx + 1))
                neighbor = neighbors[child_idx]
                if neighbor not in indices:
                    work_stack.append((neighbor, 0))
                elif neighbor in on_stack:
                    lowlinks[node] = min(lowlinks[node], indices[neighbor])
                continue
            if lowlinks[node] == indices[node]:
                component: list[str] = []
                while True:
                    popped = stack.pop()
                    on_stack.discard(popped)
                    component.append(popped)
                    if popped == node:
                        break
                if len(component) > 1:
                    result.append(sorted(component))
            call_stack.pop()
            if call_stack:
                parent = call_stack[-1]
                lowlinks[parent] = min(lowlinks[parent], lowlinks[node])
    return result
