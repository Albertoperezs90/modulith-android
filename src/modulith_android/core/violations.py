"""Layer-rule violation detection."""

from __future__ import annotations

from ..common.paths import layer_of
from .model import Edge, GraphSnapshot

_FORBIDDEN: frozenset[tuple[str, str]] = frozenset(
    {
        ("core", "data"),
        ("core", "feature"),
        ("data", "feature"),
    }
)


def is_violation(edge: Edge) -> bool:
    return (layer_of(edge.source), layer_of(edge.target)) in _FORBIDDEN


def find_violations(snapshot: GraphSnapshot) -> list[Edge]:
    return [edge for edge in snapshot.edges if is_violation(edge)]
