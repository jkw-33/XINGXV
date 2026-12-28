"""Small deterministic task planner built on :mod:`planner.space`.

The search is intentionally pure and bounded to ten tasks.  It exhaustively
explores task orders, fixed-event barriers, and optional inclusion.  A result
contains no generation timestamp or opaque operation ID, which makes repeated
runs byte-for-byte comparable after serialization.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from itertools import count
from typing import Iterable, Sequence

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
    priority: int = 0
    open_status: str = "open"

    def __post_init__(self) -> None:
        if not self.task_id or not self.location_id:
            raise ValueError("task_id and location_id are required")
        if self.kind not in TASK_KINDS:
            raise ValueError("kind must be fixed, required, or optional")
        if self.duration_seconds < 0:
            raise ValueError("duration must be non-negative")
        if self.open_status not in {"open", "closed", "unknown"}:
            raise ValueError("open_status must be open, closed, or unknown")
        if self.window_start is not None and self.window_end is not None and self.window_start > self.window_end:
            raise ValueError("window_start must not exceed window_end")
        if self.kind == "fixed":
            if self.fixed_start is None or self.fixed_end is None or self.fixed_end < self.fixed_start:
                raise ValueError("fixed task requires a valid fixed interval")
            if self.duration_seconds and self.duration_seconds != self.fixed_end - self.fixed_start:
                raise ValueError("fixed duration must match its interval")
        elif self.duration_seconds <= 0:
            raise ValueError("required and optional tasks need positive duration")
        if self.priority < 0:
            raise ValueError("priority must be non-negative")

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
        if self.latest_end < self.earliest_start:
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
    dropped: list[tuple[str, str]]
    now: int
    place: str
    distance: int
    travel: int
    wait: int


def deterministic_plan(request: PlanRequest) -> PlanResult:
    graph = request.graph
    # Validate location facts before search.  Optional uncertainty is a normal
    # skip reason, while a hard item or destination blocks a sound conclusion.
    for task in request.tasks:
        place = graph.locations.get(task.location_id)
        state = task.open_status if task.open_status != "open" else (place.status if place else "unknown")
        if place is None and task.kind != "optional":
            return PlanResult("data_gap", reasons=(f"missing location {task.location_id} for {task.task_id}",))
        if state == "unknown" and task.kind != "optional":
            return PlanResult("data_gap", reasons=(f"opening status unknown for {task.task_id}",))
        if state == "closed" and task.kind != "optional":
            return PlanResult("infeasible", reasons=(f"location closed for {task.task_id}",))
    if request.destination and request.destination not in graph.nodes and request.destination not in graph.locations:
        return PlanResult("data_gap", reasons=(f"missing destination {request.destination}",))

    fixed = sorted((t for t in request.tasks if t.kind == "fixed"), key=lambda t: (t.fixed_start or 0, t.task_id))
    if any(a.fixed_start == b.fixed_start and a.task_id != b.task_id for a, b in zip(fixed, fixed[1:])):
        return PlanResult("infeasible", reasons=("fixed events overlap at the same start",))
    task_order = tuple(sorted(request.tasks, key=lambda t: t.task_id))
    best: _Candidate | None = None
    hard_failure_reasons: set[str] = set()
    data_gap_reasons: set[str] = set()
    optional_unknown = {
        t.task_id: "opening status unknown" for t in request.tasks
        if t.kind == "optional" and (t.open_status == "unknown" or (graph.locations.get(t.location_id) and graph.locations[t.location_id].status == "unknown"))
    }
    optional_closed = {
        t.task_id: "location closed" for t in request.tasks
        if t.kind == "optional" and (t.open_status == "closed" or (graph.locations.get(t.location_id) and graph.locations[t.location_id].status == "closed"))
    }

    def candidate_key(c: _Candidate) -> tuple:
        value = sum(next(t.priority for t in request.tasks if t.task_id == i) for i in c.selected if next(t.kind for t in request.tasks if t.task_id == i) == "optional")
        starts = tuple((s.task_id or "", s.start) for s in c.steps if s.step_type == "task")
        edges = tuple(e for s in c.steps for e in s.edge_ids)
        # Maximise value, then minimise walking/waiting, then stable IDs/times.
        return (-value, c.distance, c.wait, starts, edges, tuple(c.selected))

    def add_wait(c: _Candidate, target: int) -> _Candidate | None:
        if target <= c.now:
            return c
        current_node = graph.node_for(c.place)
        if not graph.nodes[current_node].allows_waiting:
            return None
        wait = target - c.now
        return _Candidate(c.steps + [PlanStep("wait", None, c.place, c.place, c.now, target, duration_seconds=wait)], c.selected[:], c.dropped[:], target, c.place, c.distance, c.travel, c.wait + wait)

    def execute(c: _Candidate, task: PlannerTask) -> _Candidate | None:
        place = graph.locations.get(task.location_id)
        if place is None:
            return None
        state = task.open_status if task.open_status != "open" else place.status
        if state != "open":
            return None
        route = dijkstra(graph, c.place, task.location_id)
        if not route.reachable:
            hard_failure_reasons.add(f"{task.task_id}: {route.status}")
            return None
        now = c.now
        steps = c.steps[:]
        if route.duration_seconds:
            end = now + route.duration_seconds
            steps.append(PlanStep("travel", None, c.place, task.location_id, now, end, route.edge_path, route.node_path, route.duration_seconds))
            now = end
        candidate = _Candidate(steps, c.selected[:], c.dropped[:], now, task.location_id, c.distance + (route.distance_mm or 0), c.travel + (route.duration_seconds or 0), c.wait)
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

    def search(c: _Candidate, remaining: tuple[PlannerTask, ...], fixed_index: int) -> None:
        nonlocal best
        if not remaining:
            final = c
            if request.destination:
                route = dijkstra(graph, c.place, request.destination)
                if not route.reachable:
                    hard_failure_reasons.add(f"destination: {route.status}")
                    return
                if route.duration_seconds:
                    end = c.now + route.duration_seconds
                    final = _Candidate(c.steps + [PlanStep("travel", None, c.place, request.destination, c.now, end, route.edge_path, route.node_path, route.duration_seconds)], c.selected[:], c.dropped[:], end, request.destination, c.distance + (route.distance_mm or 0), c.travel + (route.duration_seconds or 0), c.wait)
            if final.now > request.latest_end:
                hard_failure_reasons.add("plan exceeds latest end")
                return
            if best is None or candidate_key(final) < candidate_key(best):
                best = final
            return
        # Fixed tasks can only be consumed in temporal order.
        for i, task in enumerate(remaining):
            if task.kind == "fixed" and task not in fixed[:fixed_index + 1]:
                continue
            if task.kind == "fixed" and task != fixed[fixed_index]:
                continue
            state = task.open_status if task.open_status != "open" else (graph.locations.get(task.location_id).status if graph.locations.get(task.location_id) else "unknown")
            if task.kind == "optional" and state != "open":
                reason = optional_unknown.get(task.task_id) or optional_closed.get(task.task_id) or "not selected"
                search(_Candidate(c.steps[:], c.selected[:], c.dropped + [(task.task_id, reason)], c.now, c.place, c.distance, c.travel, c.wait), remaining[:i] + remaining[i+1:], fixed_index)
                continue
            next_candidate = execute(c, task)
            if next_candidate is not None:
                search(next_candidate, remaining[:i] + remaining[i+1:], fixed_index + (1 if task.kind == "fixed" else 0))
            if task.kind == "optional":
                search(_Candidate(c.steps[:], c.selected[:], c.dropped + [(task.task_id, "lower total utility" if state == "open" else "unavailable")], c.now, c.place, c.distance, c.travel, c.wait), remaining[:i] + remaining[i+1:], fixed_index)

    initial = _Candidate([], [], [], request.earliest_start, request.start, 0, 0, 0)
    search(initial, task_order, 0)
    if best is None:
        return PlanResult("infeasible", reasons=tuple(sorted(hard_failure_reasons)) or ("no schedule satisfies all hard constraints",))
    # Add optional items omitted by the selected branch.  Keep deterministic ID order.
    selected_set = set(best.selected)
    dropped = list(best.dropped)
    for task in request.tasks:
        if task.kind == "optional" and task.task_id not in selected_set and not any(x[0] == task.task_id for x in dropped):
            dropped.append((task.task_id, "lower total utility"))
    return PlanResult("feasible", tuple(best.steps), tuple(best.selected), tuple(sorted(dropped)), total_distance_mm=best.distance, total_travel_seconds=best.travel, total_wait_seconds=best.wait)


plan = deterministic_plan


