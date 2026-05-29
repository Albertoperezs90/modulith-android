"""Direct usage counters — how many modules use / are used by each module."""

from __future__ import annotations

from .model import GraphSnapshot


def used_by_direct(snapshot: GraphSnapshot) -> dict[str, int]:
    counts: dict[str, int] = {m: 0 for m in snapshot.modules}
    for edge in snapshot.edges:
        if edge.target in counts and edge.source in counts:
            counts[edge.target] += 1
    return counts


def depends_on(snapshot: GraphSnapshot) -> dict[str, int]:
    counts: dict[str, int] = {m: 0 for m in snapshot.modules}
    for edge in snapshot.edges:
        if edge.source in counts and edge.target in counts:
            counts[edge.source] += 1
    return counts
