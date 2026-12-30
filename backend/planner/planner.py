"""Small deterministic task planner built on :mod:`planner.space`.

The search is intentionally pure and bounded to ten tasks.  It exhaustively
explores task orders, fixed-event barriers, and optional inclusion.  A result
contains no generation timestamp or opaque operation ID, which makes repeated
runs byte-for-byte comparable after serialization.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Callable

from .space import GraphSnapshot, RouteResult, dijkstra, rounded_seconds


TASK_KINDS = {"fixed", "required", "optional"}


@dataclass(frozen=True)
class PlannerTask:
    task_id: str
    title: str
    location_id: str
    kind: str = "required"
    duration_seconds: int = 0
    window_start: int | None = None
    window_end: int | None = None
    fixed_start: int | None = None
    fixed_end: int | None = None
    priority: int = 1
    open_status: str = "open"

    def __post_init__(self) -> None:
        if not self.task_id or not self.location_id:
            raise ValueError("task_id and location_id are required")
        if self.kind not in TASK_KINDS:
            raise ValueError("kind must be fixed, required, or optional")
        for value in (self.window_start, self.window_end, self.fixed_start, self.fixed_end):
            if value is not None and (type(value) is not int or not 0 <= value <= 86400):
                raise ValueError("expected a time within one day in integer seconds")
        if type(self.duration_seconds) is not int or self.duration_seconds < 0:
            raise ValueError("duration must be non-negative")
        if self.open_status not in {"open", "closed", "unknown"}:
            raise ValueError("open_status must be open, closed, or unknown")
        if self.window_start is not None and self.window_end is not None and self.window_start > self.window_end:
            raise ValueError("window_start must not exceed window_end")
        if self.kind == "fixed":
            if self.fixed_start is None or self.fixed_end is None or self.fixed_end <= self.fixed_start:
                raise ValueError("fixed task requires a valid fixed interval")
            if self.duration_seconds and self.duration_seconds != self.fixed_end - self.fixed_start:
                raise ValueError("fixed duration must match its interval")
        elif self.duration_seconds <= 0:
            raise ValueError("required and optional tasks need positive duration")
        if type(self.priority) is not int or self.priority < (1 if self.kind == "optional" else 0):
            raise ValueError("priority must be an integer and positive for optional tasks")

    @property
    def effective_duration(self) -> int:
        return (self.fixed_end - self.fixed_start) if self.kind == "fixed" else self.duration_seconds  # type: ignore[operator]


@dataclass(frozen=True)
class PlanRequest:
    graph: GraphSnapshot
    start: str
    earliest_start: int
    latest_end: int
    tasks: tuple[PlannerTask, ...] = ()
    destination: str | None = None
    snapshot_id: str | None = None
    preferred_route: tuple[str, ...] = ()
    route_preferences: tuple[str, ...] = ()
    max_detour_seconds: int | None = None
    cancel_check: Callable[[], bool] | None = None
    max_expansions: int | None = None

    def __post_init__(self) -> None:
        if not self.start:
            raise ValueError("start is required")
        if (type(self.earliest_start) is not int or type(self.latest_end) is not int
                or not 0 <= self.earliest_start <= self.latest_end <= 86400):
            raise ValueError("latest_end must not precede earliest_start")
        if len(self.tasks) > 10:
            raise ValueError("at most ten tasks are supported")
        ids = [task.task_id for task in self.tasks]
        if len(ids) != len(set(ids)):
            raise ValueError("task IDs must be unique")
        if self.snapshot_id is not None and self.snapshot_id != self.graph.snapshot_id:
            raise ValueError("request snapshot does not match graph")
        if self.preferred_route and self.route_preferences and self.preferred_route != self.route_preferences:
            raise ValueError("preferred_route and route_preferences must match")
        preferences = self.preferred_route or self.route_preferences
        if isinstance(preferences, str) or any(not isinstance(x, str) or not x for x in preferences):
            raise ValueError("preferred_route must contain edge IDs")
        if self.max_detour_seconds is not None and (type(self.max_detour_seconds) is not int or self.max_detour_seconds < 0):
            raise ValueError("max_detour_seconds must be a non-negative integer")
        if self.max_expansions is not None and (type(self.max_expansions) is not int or self.max_expansions <= 0):
            raise ValueError("max_expansions must be a positive integer")


@dataclass(frozen=True)
class PlanStep:
    step_type: str  # travel, wait, task
    task_id: str | None
    from_place: str | None
    to_place: str | None
    start: int
    end: int
    edge_ids: tuple[str, ...] = ()
    node_ids: tuple[str, ...] = ()
    duration_seconds: int = 0
    reason: str | None = None


@dataclass(frozen=True)
class PlanResult:
    status: str  # feasible, infeasible, data_gap, cancelled, timed_out
    steps: tuple[PlanStep, ...] = ()
    selected_task_ids: tuple[str, ...] = ()
    dropped_optional: tuple[tuple[str, str], ...] = ()
    reasons: tuple[str, ...] = ()
    total_distance_mm: int = 0
    total_travel_seconds: int = 0
    total_wait_seconds: int = 0

    @property
    def feasible(self) -> bool:
        return self.status == "feasible"

    def as_dict(self) -> dict:
        return {
            "status": self.status,
            "feasible": self.feasible,
            "steps": [
                {"step_type": s.step_type, "task_id": s.task_id, "from_place": s.from_place,
                 "to_place": s.to_place, "start": s.start, "end": s.end,
                 "edge_ids": list(s.edge_ids), "node_ids": list(s.node_ids),
                 "duration_seconds": s.duration_seconds, "reason": s.reason}
                for s in self.steps
            ],
            "selected_task_ids": list(self.selected_task_ids),
            "dropped_optional": [list(x) for x in self.dropped_optional],
            "reasons": list(self.reasons),
            "total_distance_mm": self.total_distance_mm,
            "total_travel_seconds": self.total_travel_seconds,
            "total_wait_seconds": self.total_wait_seconds,
        }


@dataclass
class _Candidate:
    steps: list[PlanStep]
    selected: list[str]
    now: int
    place: str
    distance: int
    travel: int
    wait: int
    preference_misses: int = 0


def deterministic_plan(
    request: PlanRequest,
    *,
    cancel_check: Callable[[], bool] | None = None,
    max_expansions: int | None = None,
) -> PlanResult:
    """Compute one plan and discard candidates when cancellation/budget fires."""
    cancel = cancel_check or request.cancel_check
    budget = max_expansions if max_expansions is not None else request.max_expansions
    if budget is not None and (type(budget) is not int or budget <= 0):
        raise ValueError("max_expansions must be a positive integer")
    expanded = 0

    def checkpoint() -> None:
        nonlocal expanded
        if cancel is not None and cancel():
            raise _PlanningStop("cancelled")
        expanded += 1
        if budget is not None and expanded > budget:
            raise _PlanningStop("timed_out")

    try:
        return _deterministic_plan(request, checkpoint)
    except _PlanningStop as stop:
        return PlanResult(stop.status, reasons=("planning cancelled" if stop.status == "cancelled" else "planning budget exhausted",))


class _PlanningStop(Exception):
    def __init__(self, status: str):
        self.status = status


def _preferred_route(graph: GraphSnapshot, edge_ids: tuple[str, ...], departure_time: int | None = None) -> RouteResult | None:
    if not edge_ids:
        return None
    by_id = {edge.edge_id: edge for edge in graph.edges}
    edges = []
    for edge_id in edge_ids:
        edge = by_id.get(edge_id)
        if edge is None:
            return RouteResult(False, status="data_gap", reason=f"missing preferred edge {edge_id}")
        edges.append(edge)
    if any(a.to_node != b.from_node for a, b in zip(edges, edges[1:])):
        return RouteResult(False, status="data_gap", reason="preferred route edges are not contiguous")
    if any(edge.status == "closed" or edge.availability_intervals == () for edge in edges):
        return None
    for edge in edges:
        if edge.status == "unknown":
            return RouteResult(False, status="data_gap", reason=f"unverified preferred edge {edge.edge_id}")
    if departure_time is None:
        if any(edge.time_dependent for edge in edges):
            return RouteResult(False, status="data_gap", reason="preferred route requires departure time")
        departure_time = 0
    current_ticks = departure_time * 5000
    initial_ticks = current_ticks
    wait_segments: list[tuple[str, int, int]] = []
    for edge in edges:
        if edge.time_dependent:
            candidate = None
            for window_start, window_end in edge.availability_intervals or ():
                start = max(current_ticks, window_start * 5000)
                if start + edge.travel_ticks <= window_end * 5000:
                    candidate = start
                    break
            if candidate is None:
                return RouteResult(False, status="unreachable", reason=f"preferred edge unavailable: {edge.edge_id}")
            if candidate > current_ticks:
                if not graph.nodes[edge.from_node].allows_waiting:
                    return RouteResult(False, status="unreachable", reason=f"cannot wait at {edge.from_node}")
                wait_segments.append((edge.from_node,
                                      rounded_seconds(current_ticks - initial_ticks),
                                      rounded_seconds(candidate - initial_ticks)))
                current_ticks = candidate
        current_ticks += edge.travel_ticks
    return RouteResult(True, (edges[0].from_node,) + tuple(edge.to_node for edge in edges), tuple(edge_ids),
                       sum(edge.length_mm for edge in edges), rounded_seconds(current_ticks - initial_ticks),
                       graph.snapshot_id,
                       wait_seconds=sum(end - begin for _, begin, end in wait_segments),
                       wait_segments=tuple(wait_segments))


def _deterministic_plan(request: PlanRequest, checkpoint: Callable[[], None]) -> PlanResult:
    checkpoint()
    graph = request.graph
    preferred = _preferred_route(graph, request.preferred_route or request.route_preferences,
                                 request.earliest_start)
    if preferred is not None and preferred.status == "data_gap":
        return PlanResult("data_gap", reasons=(preferred.reason,))
    for endpoint in (request.start, request.destination):
        if endpoint is None:
            continue
        place = graph.locations.get(endpoint)
        if (place is None and endpoint not in graph.nodes) or (place and place.status == "unknown"):
            return PlanResult("data_gap", reasons=(f"unknown endpoint {endpoint}",))
        if place and place.status == "closed":
            return PlanResult("infeasible", reasons=(f"endpoint closed: {endpoint}",))

    unavailable = {}
    tasks = []
    for task in sorted(request.tasks, key=lambda t: t.task_id):
        place = graph.locations.get(task.location_id)
        states = (task.open_status, place.status if place else "unknown")
        if "closed" in states:
            reason = "location closed"
        elif "unknown" in states:
            reason = "opening status unknown" if place else "missing location"
        else:
            tasks.append(task)
            continue
        if task.kind != "optional":
            status = "infeasible" if "closed" in states else "data_gap"
            return PlanResult(status, reasons=(f"{task.task_id}: {reason}",))
        unavailable[task.task_id] = reason

    fixed = sorted((t for t in tasks if t.kind == "fixed"), key=lambda t: t.fixed_start)
    if any(a.fixed_end > b.fixed_start for a, b in zip(fixed, fixed[1:])):
        return PlanResult("infeasible", reasons=("fixed events overlap",))

    hard_failure_reasons: set[str] = set()
    data_gap_reasons: set[str] = set()

    @lru_cache(maxsize=None)
    def routes_for(start: str, end: str, departure_time: int) -> tuple[tuple[RouteResult, int], ...]:
        # Each option carries its preference penalty. Later constraints may
        # require the faster leg even if this stop alone has ample slack.
        direct = dijkstra(graph, start, end, checkpoint=checkpoint, departure_time=departure_time)
        preferred_here = _preferred_route(graph, request.preferred_route or request.route_preferences,
                                          departure_time)
        if (preferred_here and preferred_here.reachable and direct.reachable and direct.edge_path
                and preferred_here.edge_path != direct.edge_path
                and preferred_here.node_path[0] == direct.node_path[0]
                and preferred_here.node_path[-1] == direct.node_path[-1]
                and (request.max_detour_seconds is None or
                     preferred_here.duration_seconds <= direct.duration_seconds + request.max_detour_seconds)):
            return ((preferred_here, 0), (direct, 1))
        return ((direct, 0),)

    def failure(label: str, route: RouteResult) -> None:
        errors = data_gap_reasons if route.status == "data_gap" else hard_failure_reasons
        errors.add(f"{label}: {route.status}")

    def add_wait(c: _Candidate, target: int) -> _Candidate | None:
        if target <= c.now:
            return c
        current_node = graph.node_for(c.place)
        if not graph.nodes[current_node].allows_waiting:
            return None
        wait = target - c.now
        step = PlanStep("wait", None, c.place, c.place, c.now, target, duration_seconds=wait)
        return _Candidate(c.steps + [step], c.selected[:], target, c.place, c.distance,
                          c.travel, c.wait + wait, c.preference_misses)

    def travel(c: _Candidate, end: str, route: RouteResult, penalty: int) -> _Candidate:
        arrival = c.now + route.duration_seconds
        steps = c.steps[:]
        for node_id, wait_start, wait_end in route.wait_segments:
            if wait_end > wait_start:
                steps.append(PlanStep("wait", None, node_id, node_id,
                                      c.now + wait_start, c.now + wait_end,
                                      duration_seconds=wait_end - wait_start))
        if route.edge_path:
            travel_start = c.now + route.wait_seconds
            steps.append(PlanStep("travel", None, c.place, end, travel_start, arrival,
                                  route.edge_path, route.node_path,
                                  route.duration_seconds - route.wait_seconds))
        return _Candidate(steps, c.selected[:], arrival, end, c.distance + route.distance_mm,
                          c.travel + route.duration_seconds - route.wait_seconds,
                          c.wait + route.wait_seconds, c.preference_misses + penalty)

    def execute(c: _Candidate, task: PlannerTask, route: RouteResult, penalty: int) -> _Candidate | None:
        if not route.reachable:
            failure(task.task_id, route)
            return None
        target = task.fixed_start if task.kind == "fixed" else task.window_start
        if target is not None and not graph.nodes[graph.node_for(task.location_id)].allows_waiting:
            delayed = add_wait(c, target - route.duration_seconds)
            if delayed is None:
                data_gap_reasons.add(f"{task.task_id}: waiting requires another route")
                return None
            c = delayed
        candidate = travel(c, task.location_id, route, penalty)
        now = candidate.now
        if task.kind == "fixed":
            assert task.fixed_start is not None and task.fixed_end is not None
            if now > task.fixed_start:
                hard_failure_reasons.add(f"{task.task_id}: fixed event would start late")
                return None
            if now < task.fixed_start:
                candidate = add_wait(candidate, task.fixed_start)
                if candidate is None:
                    hard_failure_reasons.add(f"{task.task_id}: cannot wait until fixed event")
                    return None
            if task.fixed_end > request.latest_end:
                hard_failure_reasons.add(f"{task.task_id}: fixed event exceeds end boundary")
                return None
            candidate.steps.append(PlanStep("task", task.task_id, task.location_id, task.location_id, task.fixed_start, task.fixed_end, duration_seconds=task.effective_duration))
            candidate.selected.append(task.task_id)
            candidate.now = task.fixed_end
            return candidate
        start = max(candidate.now, task.window_start if task.window_start is not None else candidate.now)
        end = start + task.duration_seconds
        if task.window_end is not None and end > task.window_end:
            hard_failure_reasons.add(f"{task.task_id}: task misses time window")
            return None
        if start > candidate.now:
            waited = add_wait(candidate, start)
            if waited is None:
                hard_failure_reasons.add(f"{task.task_id}: cannot wait for window")
                return None
            candidate = waited
        candidate.steps.append(PlanStep("task", task.task_id, task.location_id, task.location_id, start, end, duration_seconds=task.duration_seconds))
        candidate.selected.append(task.task_id)
        candidate.now = end
        return candidate

    # One mask per selected set. Stopping at any complete hard set is the
    # unique way to omit the remaining optional tasks, independent of order.
    required = sum(1 << i for i, t in enumerate(tasks) if t.kind != "optional")
    states = [{} for _ in range(1 << len(tasks))]
    initial = _Candidate([], [], request.earliest_start, request.start, 0, 0, 0)
    states[0][request.start] = {initial.now: initial}
    best = best_key = None

    def rank(c):
        key = (c.preference_misses, c.distance, c.wait, c.selected)
        if not preferred:
            return key  # Task order alone determines the path and start times.
        return (*key, tuple(e for step in c.steps for e in step.edge_ids),
                tuple(step.start for step in c.steps))

    def consider(c, utility):
        nonlocal best, best_key
        if c.now > request.latest_end:
            hard_failure_reasons.add("plan exceeds latest end")
            return
        key = (-utility, *rank(c))
        if best_key is None or key < best_key:
            best, best_key = c, key

    def finish(c, utility):
        if request.destination is None:
            consider(c, utility)
            return
        for route, penalty in routes_for(c.place, request.destination, c.now):
            if not route.reachable:
                failure("destination", route)
                continue
            consider(travel(c, request.destination, route, penalty), utility)

    arrivals_allow_wait = all(graph.nodes[graph.node_for(t.location_id)].allows_waiting for t in tasks)
    for mask, groups in enumerate(states):
        checkpoint()
        if not groups:
            continue
        remaining = [(i, t) for i, t in enumerate(tasks) if not (mask >> i & 1)]
        first_fixed = min((t.fixed_start for _, t in remaining if t.kind == "fixed"), default=None)
        choices = [(i, t) for i, t in remaining if t.kind != "fixed" or t.fixed_start == first_fixed]
        utility = sum(t.priority for i, t in enumerate(tasks) if t.kind == "optional" and mask >> i & 1)
        for place, arrivals in groups.items():
            # Waiting can reproduce a later schedule only at waitable nodes.
            # A shorter walk with more misses cannot dominate a preferred leg.
            can_wait = arrivals_allow_wait and graph.nodes[graph.node_for(place)].allows_waiting
            best_cost = None
            for now in sorted(arrivals):
                c = arrivals[now]
                cost = (c.preference_misses, c.distance)
                if can_wait and best_cost is not None and cost > best_cost:
                    continue
                best_cost = cost
                if mask & required == required:
                    finish(c, utility)
                for i, task in choices:
                    for route, penalty in routes_for(c.place, task.location_id, c.now):
                        nxt = execute(c, task, route, penalty)
                        if nxt is None:
                            continue
                        if nxt.now > request.latest_end:
                            hard_failure_reasons.add(f"{task.task_id}: exceeds latest end")
                            continue
                        bucket = states[mask | (1 << i)].setdefault(nxt.place, {})
                        old = bucket.get(nxt.now)
                        if old is None or rank(nxt) < rank(old):
                            bucket[nxt.now] = nxt
        groups.clear()

    if best is None:
        if data_gap_reasons:
            return PlanResult("data_gap", reasons=tuple(sorted(data_gap_reasons)))
        return PlanResult("infeasible", reasons=tuple(sorted(hard_failure_reasons)) or ("no feasible schedule",))
    dropped = tuple(sorted(
        (t.task_id, unavailable.get(t.task_id, "not selected under constraints and priority"))
        for t in request.tasks if t.kind == "optional" and t.task_id not in best.selected
    ))
    return PlanResult("feasible", tuple(best.steps), tuple(best.selected), dropped,
                      total_distance_mm=best.distance, total_travel_seconds=best.travel,
                      total_wait_seconds=best.wait)


plan = deterministic_plan
