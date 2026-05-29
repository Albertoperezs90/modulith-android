"""Layer-rule violation detection."""

from __future__ import annotations

from ..common.paths import layer_of
from .model import Edge, GraphSnapshot


def is_violation(edge: Edge, forbidden: frozenset[tuple[str, str]]) -> bool:
    return (layer_of(edge.source), layer_of(edge.target)) in forbidden


def find_violations(
    snapshot: GraphSnapshot, forbidden: frozenset[tuple[str, str]]
) -> list[Edge]:
    return [edge for edge in snapshot.edges if is_violation(edge, forbidden)]
