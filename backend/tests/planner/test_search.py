"""Cross-check small instances independently from the subset search."""

import json
import unittest
from dataclasses import replace
from itertools import permutations
from pathlib import Path
from random import Random

from backend.planner import PlanRequest, PlannerTask, deterministic_plan, route_matrix
from backend.planner.loader import load_snapshot


def enumerate_orders(request, routes):
    required = {t.task_id for t in request.tasks if t.kind != "optional"}
    best = None
    for size in range(len(required), len(request.tasks) + 1):
        for order in permutations(request.tasks, size):
            ids = tuple(t.task_id for t in order)
            if not required.issubset(ids):
                continue
            now, here = request.earliest_start, request.start
            distance = wait = value = 0
            for task in order:
                route = routes[here, task.location_id]
                distance += route.distance_mm
                now += route.duration_seconds
                here = task.location_id
                if task.kind == "fixed":
                    if now > task.fixed_start:
                        break
                    wait += task.fixed_start - now
                    now = task.fixed_end
                else:
                    start = max(now, task.window_start)
                    wait += start - now
                    now = start + task.duration_seconds
                    if now > task.window_end:
                        break
                    if task.kind == "optional":
                        value += task.priority
            else:
                if request.destination:
                    last = routes[here, request.destination]
                    distance += last.distance_mm
                    now += last.duration_seconds
                if now <= request.latest_end:
                    rank = (-value, distance, wait, ids)
                    best = min(best, rank) if best is not None else rank
    return best


class SearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).parents[3] / "spaces/campus/m2_snapshot.json"
        cls.graph = load_snapshot(json.loads(path.read_text(encoding="utf-8")))
        cls.places = ("dorm-1", "canteen-2", "main-teaching-building", "parcel-station",
                      "dorm-9", "xingyue-lake", "canteen-1", "dorm-3", "dorm-6", "canteen-3")

    def test_ten_tasks_finish_in_one_stable_order(self):
        tasks = tuple(PlannerTask(str(i), p, p, "optional", 60, priority=1)
                      for i, p in enumerate(self.places))
        req = PlanRequest(self.graph, "north-gate", 0, 86400, tasks)
        optional = deterministic_plan(req)
        self.assertTrue(optional.feasible)
        self.assertEqual(len(optional.selected_task_ids), 10)
        required = tuple(replace(t, kind="required") for t in reversed(tasks))
        self.assertEqual(optional.as_dict(), deterministic_plan(replace(req, tasks=required)).as_dict())

    def test_exhaustive_oracle_with_windows_fixed_events_and_endpoint(self):
        rng = Random(81)
        routes = route_matrix(self.graph, ("north-gate", *self.places))
        outcomes = set()
        for case in range(20):
            tasks = []
            for i in range(5):
                place = rng.choice(self.places)
                if i == 0:
                    start = rng.randint(500, 3200)
                    task = PlannerTask(str(i), place, place, "fixed", fixed_start=start, fixed_end=start+90)
                else:
                    window = rng.randint(0, 1500)
                    task = PlannerTask(str(i), place, place, "optional" if i > 1 else "required",
                                       100, window, window + 3200, priority=rng.randint(1, 5))
                tasks.append(task)
            req = PlanRequest(self.graph, "north-gate", 0, 5000, tuple(tasks),
                              destination="north-gate" if case % 2 else None)
            expected = enumerate_orders(req, routes)
            result = deterministic_plan(req)
            outcomes.add(result.status)
            if expected is None:
                self.assertEqual(result.status, "infeasible")
            else:
                self.assertTrue(result.feasible)
                self.assertEqual((result.total_distance_mm, result.total_wait_seconds,
                                  result.selected_task_ids), expected[1:])
        self.assertEqual(outcomes, {"feasible", "infeasible"})

    def test_unknown_start_and_invalid_times(self):
        self.assertEqual(deterministic_plan(PlanRequest(self.graph, "missing", 0, 120)).status, "data_gap")
        with self.assertRaises(ValueError):
            PlanRequest(self.graph, "north-gate", 0, 86401)
        with self.assertRaises(ValueError):
            PlannerTask("f", "lesson", "north-gate", "fixed", fixed_start=0, fixed_end=0)

    def test_closed_optional_and_unknown_required_route(self):
        optional = PlannerTask("a", "meal", "canteen-1", "optional", 10, open_status="closed")
        request = PlanRequest(self.graph, "north-gate", 0, 86400, (optional,))
        self.assertEqual(deterministic_plan(request).dropped_optional, (("a", "location closed"),))
        with self.assertRaises(ValueError):
            replace(optional, priority=0)
        unknown = replace(self.graph, edges=tuple(
            replace(e, status="unknown") if e.from_node == "north-gate-arrival" else e
            for e in self.graph.edges
        ))
        task = replace(optional, kind="required", open_status="open")
        result = deterministic_plan(replace(request, graph=unknown, tasks=(task,)))
        self.assertEqual(result.status, "data_gap")
        self.assertFalse(result.steps)

    def test_wait_at_departure_and_arrive_at_exact_boundary(self):
        target = "main-teaching-building"
        node = self.graph.locations[target].arrival_node
        nodes = dict(self.graph.nodes)
        nodes[node] = replace(nodes[node], allows_waiting=False)
        task = PlannerTask("f", "lesson", target, "fixed", fixed_start=180, fixed_end=240)
        result = deterministic_plan(PlanRequest(replace(self.graph, nodes=nodes), "north-gate", 0, 240, (task,)))
        self.assertEqual([(s.step_type, s.start, s.end) for s in result.steps],
                         [("wait", 0, 60), ("travel", 60, 180), ("task", 180, 240)])
