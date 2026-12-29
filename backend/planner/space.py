"""Versioned, local-coordinate directed campus graph.

The module deliberately has no clock, database, HTTP, or random dependencies.
All costs are supplied by the immutable snapshot and a route result carries the
edge/source/snapshot provenance needed by callers.
"""
from __future__ import annotations

from dataclasses import dataclass
from heapq import heappop, heappush
from math import hypot
from typing import Callable, Iterable, Mapping, Sequence


# At 100 m/min a millimetre takes exactly 3/5000 s. Keep that denominator
# for the entire path, including any edges timed in whole seconds.
TICKS_PER_SECOND = 5000


def estimated_ticks(length_mm: int) -> int:
    return length_mm * 3


def rounded_seconds(ticks: int) -> int:
    return (ticks + TICKS_PER_SECOND - 1) // TICKS_PER_SECOND


@dataclass(frozen=True, order=True)
class Coordinate:
    x: float
    y: float


@dataclass(frozen=True)
class Node:
    node_id: str
    coordinate: Coordinate
    node_type: str = "junction"
    allows_waiting: bool = False


@dataclass(frozen=True)
class Edge:
    edge_id: str
    from_node: str
    to_node: str
    geometry: tuple[Coordinate, ...]
    length_mm: int
    travel_time_seconds: int
    time_source: str
    snapshot_id: str
    status: str = "open"  # open, closed, unknown
    # None is static access. Empty windows mean closed all day. Other windows
    # are intentionally surfaced as a data gap to this static planner.
    availability: tuple[tuple[int, int], ...] | None = None
    availability_windows: tuple[tuple[int, int], ...] | None = None

    @property
    def travel_ticks(self) -> int:
        if self.time_source == "calibrated_fixture":
            return estimated_ticks(self.length_mm)
        return self.travel_time_seconds * TICKS_PER_SECOND

    def __post_init__(self) -> None:
        if not self.edge_id or not self.from_node or not self.to_node:
            raise ValueError("edge identifiers and endpoints are required")
        if self.length_mm <= 0 or self.travel_time_seconds < 0:
            raise ValueError("edge costs must be non-negative and length positive")
        if self.status not in {"open", "closed", "unknown"}:
            raise ValueError("edge status must be open, closed, or unknown")
        if len(self.geometry) < 2:
            raise ValueError("edge geometry requires at least two coordinates")
        if self.snapshot_id == "":
            raise ValueError("snapshot_id is required")
        if self.availability is not None and self.availability_windows is not None and self.availability != self.availability_windows:
            raise ValueError("availability and availability_windows must match")
        windows = self.availability if self.availability is not None else self.availability_windows
        previous = -1
        for start, end in windows or ():
            if (type(start) is not int or type(end) is not int
                    or not 0 <= start < end <= 86400 or start < previous):
                raise ValueError("availability windows must be ordered daily integer intervals")
            previous = end

    @property
    def time_dependent(self) -> bool:
        windows = self.availability if self.availability is not None else self.availability_windows
        return windows not in (None, (), ((0, 86400),))

    @property
    def availability_intervals(self) -> tuple[tuple[int, int], ...] | None:
        return self.availability if self.availability is not None else self.availability_windows


@dataclass(frozen=True)
class Location:
    location_id: str
    name: str
    arrival_node: str
    status: str = "open"  # open, closed, unknown
    aliases: tuple[str, ...] = ()
    category: str = ""
    label: Coordinate | None = None

    def __post_init__(self) -> None:
        if self.status not in {"open", "closed", "unknown"}:
            raise ValueError("location status must be open, closed, or unknown")


@dataclass(frozen=True)
class RouteResult:
    reachable: bool
    node_path: tuple[str, ...] = ()
    edge_path: tuple[str, ...] = ()
    distance_mm: int | None = None
    duration_seconds: int | None = None
    snapshot_id: str | None = None
    status: str = "reachable"  # reachable, unreachable, data_gap
    reason: str | None = None

    @classmethod
    def unreachable(cls, reason: str = "no open path") -> "RouteResult":
        return cls(False, status="unreachable", reason=reason)


@dataclass(frozen=True)
class GraphSnapshot:
    snapshot_id: str
    nodes: Mapping[str, Node]
    edges: tuple[Edge, ...]
    locations: Mapping[str, Location]
    source: str = ""
    version: str = ""

    def __post_init__(self) -> None:
        if not self.snapshot_id:
            raise ValueError("snapshot_id is required")
        node_ids = set(self.nodes)
        edge_ids: set[str] = set()
        for edge in self.edges:
            if edge.edge_id in edge_ids:
                raise ValueError(f"duplicate edge id {edge.edge_id}")
            edge_ids.add(edge.edge_id)
            if edge.from_node not in node_ids or edge.to_node not in node_ids:
                raise ValueError(f"edge {edge.edge_id} references missing node")
            if edge.snapshot_id != self.snapshot_id:
                raise ValueError(f"edge {edge.edge_id} belongs to another snapshot")
            if edge.geometry[0] != self.nodes[edge.from_node].coordinate:
                raise ValueError(f"edge {edge.edge_id} geometry does not start at its source node")
            if edge.geometry[-1] != self.nodes[edge.to_node].coordinate:
                raise ValueError(f"edge {edge.edge_id} geometry does not end at its destination node")
        for location in self.locations.values():
            if location.arrival_node not in node_ids:
                raise ValueError(f"location {location.location_id} references missing node")

    def node_for(self, place: str) -> str:
        if place in self.nodes:
            return place
        try:
            return self.locations[place].arrival_node
        except KeyError as exc:
            raise KeyError(f"unknown place {place}") from exc

    def outgoing(self, node_id: str) -> tuple[Edge, ...]:
        return tuple(sorted((e for e in self.edges if e.from_node == node_id), key=lambda e: e.edge_id))


def dijkstra(graph: GraphSnapshot, start: str, goal: str, *, checkpoint: Callable[[], None] | None = None) -> RouteResult:
    """Return the stable shortest route between node or location identifiers.

    Cost is exact travel time, with distance as a secondary metric. Equal
    costs are resolved by edge ID sequence and then node ID sequence.
    Closed and unknown edges are excluded. Unknown edges are reported as a data
    gap only when no known route exists and an unknown connection could matter.
    """
    try:
        start_node, goal_node = graph.node_for(start), graph.node_for(goal)
    except KeyError as exc:
        return RouteResult(False, status="data_gap", reason=str(exc))
    if start_node == goal_node:
        return RouteResult(True, (start_node,), (), 0, 0, graph.snapshot_id)
    # (duration, distance, edge sequence, node sequence, node)
    heap: list[tuple[int, int, tuple[str, ...], tuple[str, ...], str]] = [(0, 0, (), (start_node,), start_node)]
    best: dict[str, tuple[int, int, tuple[str, ...], tuple[str, ...]]] = {}
    unknown_outcome = False
    while heap:
        if checkpoint is not None:
            checkpoint()
        duration, distance, edge_seq, node_seq, node = heappop(heap)
        signature = (duration, distance, edge_seq, node_seq)
        if node in best and signature >= best[node]:
            continue
        best[node] = signature
        if node == goal_node:
            return RouteResult(True, node_seq, edge_seq, distance, rounded_seconds(duration), graph.snapshot_id)
        for edge in graph.outgoing(node):
            if edge.status == "closed":
                continue
            if edge.status == "unknown":
                unknown_outcome = True
                continue
            if edge.availability_intervals == ():
                continue
            if edge.time_dependent:
                unknown_outcome = True
                continue
            next_sig = (
                duration + edge.travel_ticks,
                distance + edge.length_mm,
                edge_seq + (edge.edge_id,),
                node_seq + (edge.to_node,),
            )
            old = best.get(edge.to_node)
            if old is None or next_sig < old:
                heappush(heap, (*next_sig, edge.to_node))
    if unknown_outcome:
        return RouteResult(False, status="data_gap", reason="unknown edge may connect the requested places")
    return RouteResult.unreachable()


def route_matrix(graph: GraphSnapshot, places: Iterable[str]) -> dict[tuple[str, str], RouteResult]:
    """Compute a deterministic all-pairs matrix for the supplied places."""
    stable_places = tuple(sorted(dict.fromkeys(places)))
    return {(a, b): dijkstra(graph, a, b) for a in stable_places for b in stable_places}


def polyline_length_mm(points: Sequence[Coordinate]) -> int:
    """Helper for fixtures and validation, using millimetre precision."""
    if len(points) < 2:
        return 0
    return round(sum(hypot(b.x - a.x, b.y - a.y) for a, b in zip(points, points[1:])))
