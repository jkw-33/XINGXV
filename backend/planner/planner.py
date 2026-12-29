"""Small deterministic task planner built on :mod:`planner.space`.

The search is intentionally pure and bounded to ten tasks.  It exhaustively
explores task orders, fixed-event barriers, and optional inclusion.  A result
contains no generation timestamp or opaque operation ID, which makes repeated
runs byte-for-byte comparable after serialization.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from .space import GraphSnapshot, RouteResult, dijkstra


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
    status: str  # feasible, infeasible, data_gap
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


def deterministic_plan(request: PlanRequest) -> PlanResult:
    graph = request.graph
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
    def route_for(start: str, end: str) -> RouteResult:
        # Each invocation is bound to exactly one immutable graph and cost profile.
        return dijkstra(graph, start, end)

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
        return _Candidate(c.steps + [PlanStep("wait", None, c.place, c.place, c.now, target, duration_seconds=wait)], c.selected[:], target, c.place, c.distance, c.travel, c.wait + wait)

    def execute(c: _Candidate, task: PlannerTask) -> _Candidate | None:
        route = route_for(c.place, task.location_id)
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
        now = c.now
        steps = c.steps[:]
        if route.edge_path:
            end = now + route.duration_seconds
            steps.append(PlanStep("travel", None, c.place, task.location_id, now, end, route.edge_path, route.node_path, route.duration_seconds))
            now = end
        candidate = _Candidate(steps, c.selected[:], now, task.location_id, c.distance + (route.distance_mm or 0), c.travel + (route.duration_seconds or 0), c.wait)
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
        # For the same ordered IDs routing and earliest valid starts are deterministic.
        return c.distance, c.wait, c.selected

    def finish(c, utility):
        nonlocal best, best_key
        if request.destination is not None:
            route = route_for(c.place, request.destination)
            if not route.reachable:
                failure("destination", route)
                return
            if route.edge_path:
                end = c.now + route.duration_seconds
                travel = PlanStep("travel", None, c.place, request.destination, c.now, end,
                                  route.edge_path, route.node_path, route.duration_seconds)
                c = _Candidate(c.steps + [travel], c.selected, end, request.destination,
                               c.distance + route.distance_mm, c.travel + route.duration_seconds, c.wait)
        if c.now > request.latest_end:
            hard_failure_reasons.add("plan exceeds latest end")
            return
        key = (-utility, *rank(c))
        if best_key is None or key < best_key:
            best, best_key = c, key

    arrivals_allow_wait = all(graph.nodes[graph.node_for(t.location_id)].allows_waiting for t in tasks)
    for mask, groups in enumerate(states):
        if not groups:
            continue
        remaining = [(i, t) for i, t in enumerate(tasks) if not (mask >> i & 1)]
        first_fixed = min((t.fixed_start for _, t in remaining if t.kind == "fixed"), default=None)
        choices = [(i, t) for i, t in remaining if t.kind != "fixed" or t.fixed_start == first_fixed]
        utility = sum(t.priority for i, t in enumerate(tasks) if t.kind == "optional" and mask >> i & 1)
        for place, arrivals in groups.items():
            # Strictly shorter walks dominate later arrivals only where we can
            # reproduce their schedule by waiting. Equal distances may tie on wait.
            can_wait = arrivals_allow_wait and graph.nodes[graph.node_for(place)].allows_waiting
            shortest = None
            for now in sorted(arrivals):
                c = arrivals[now]
                if can_wait and shortest is not None and c.distance > shortest:
                    continue
                shortest = c.distance if shortest is None else min(shortest, c.distance)
                if mask & required == required:
                    finish(c, utility)
                for i, task in choices:
                    nxt = execute(c, task)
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
