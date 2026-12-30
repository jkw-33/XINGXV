import unittest
from dataclasses import replace

from backend.planner import Edge, PlanRequest, PlannerTask, deterministic_plan, dijkstra
from backend.tests.planner.test_core import fixture_graph


def preferred_request(*tasks, destination=None, latest=1000):
    graph = fixture_graph()
    scenic = Edge("scenic", "north", "hall",
                  (graph.nodes["north"].coordinate, graph.nodes["hall"].coordinate),
                  250000, 150, "survey", graph.snapshot_id)
    return PlanRequest(replace(graph, edges=graph.edges + (scenic,)), "north-gate",
                       0, latest, tasks, destination, preferred_route=("scenic",),
                       max_detour_seconds=30)


class M3CompletionTests(unittest.TestCase):
    def test_fixed_start_beats_preference_and_equal_finish_retains_preference(self):
        event = PlannerTask("f", "Class", "hall", "fixed", fixed_start=120, fixed_end=180)
        for start, expected in [(119, None), (120, 120), (150, 150)]:
            with self.subTest(start=start):
                result = deterministic_plan(preferred_request(replace(event, fixed_start=start)))
                if expected is None:
                    self.assertEqual(result.status, "infeasible")
                else:
                    self.assertTrue(result.feasible)
                    self.assertEqual(result.total_travel_seconds, expected)

    def test_later_event_can_force_faster_prefix_across_multiple_tasks(self):
        a = PlannerTask("a", "Collect", "hall", duration_seconds=10, window_end=160)
        b = PlannerTask("b", "Return", "hall", duration_seconds=10, window_end=170)
        event = PlannerTask("f", "Class", "north-gate", "fixed", fixed_start=260, fixed_end=300)
        request = preferred_request(b, event, a)
        result = deterministic_plan(request)
        self.assertEqual(result.selected_task_ids, ("a", "b", "f"))
        self.assertEqual(result.total_travel_seconds, 240)
        self.assertEqual(result.as_dict(), deterministic_plan(replace(request, tasks=(a, b, event))).as_dict())

    def test_optional_utility_beats_preference(self):
        a = PlannerTask("a", "Collect", "hall", duration_seconds=10)
        b = PlannerTask("b", "Return", "hall", "optional", 10, window_start=130)
        result = deterministic_plan(preferred_request(a, b, latest=160))
        self.assertEqual(result.selected_task_ids, ("a", "b"))
        self.assertEqual(result.total_travel_seconds, 120)

    def test_destination_can_constrain_last_leg_or_earlier_preference(self):
        for latest, expected in [(120, 120), (150, 150)]:
            result = deterministic_plan(preferred_request(destination="hall", latest=latest))
            self.assertTrue(result.feasible)
            self.assertEqual(result.total_travel_seconds, expected)
        task = PlannerTask("a", "Collect", "hall", duration_seconds=10)
        for latest, expected in [(250, 240), (280, 270)]:
            result = deterministic_plan(preferred_request(task, destination="north-gate", latest=latest))
            self.assertTrue(result.feasible)
            self.assertEqual(result.total_travel_seconds, expected)

    def test_repeated_leg_tie_uses_edge_ids_when_only_one_detour_fits(self):
        a = PlannerTask("a", "Collect", "hall", duration_seconds=10, window_end=160)
        b = PlannerTask("b", "Return", "north-gate", duration_seconds=10, window_start=250)
        request = preferred_request(a, b, destination="hall", latest=410)
        result = deterministic_plan(request)
        self.assertEqual(result.selected_task_ids, ("a", "b"))
        self.assertEqual([step.edge_ids for step in result.steps if step.step_type == "travel"],
                         [("a-north-mid", "b-mid-hall"), ("c-hall-mid", "d-mid-north"), ("scenic",)])
        self.assertEqual(result.steps[-1].end, 410)

    def test_unverified_preference_blocks_and_closed_preference_falls_back(self):
        request = preferred_request(destination="hall")
        graph = request.graph
        for change, status in [({"availability": ((60, 900),)}, "data_gap"),
                               ({"status": "closed"}, "feasible")]:
            with self.subTest(change=change):
                edges = graph.edges[:-1] + (replace(graph.edges[-1], **change),)
                result = deterministic_plan(replace(request, graph=replace(graph, edges=edges)))
                self.assertEqual(result.status, "feasible" if change.get("availability") else status)
                self.assertEqual(result.total_travel_seconds, 120 if result.feasible else 0)

    def test_time_dependent_edge_is_explicit_data_gap(self):
        graph = fixture_graph()
        dynamic = Edge("dynamic", "north", "hall",
                       (graph.nodes["north"].coordinate, graph.nodes["hall"].coordinate),
                       200000, 120, "schedule", graph.snapshot_id,
                       availability=((3600, 7200),))
        route = dijkstra(replace(graph, edges=(dynamic,)), "north-gate", "hall")
        self.assertEqual(route.status, "data_gap")
        task = PlannerTask("required", "Required", "hall", "required", 10)
        result = deterministic_plan(PlanRequest(replace(graph, edges=(dynamic,)), "north-gate", 0, 1000, (task,)))
        self.assertEqual(result.status, "infeasible")

    def test_time_dependent_edge_waits_inside_window(self):
        graph = fixture_graph()
        dynamic = Edge("dynamic", "north", "hall",
                       (graph.nodes["north"].coordinate, graph.nodes["hall"].coordinate),
                       200000, 120, "schedule", graph.snapshot_id,
                       availability=((60, 300),))
        timed = replace(graph, edges=(dynamic,))
        route = dijkstra(timed, "north-gate", "hall", departure_time=0)
        self.assertTrue(route.reachable)
        self.assertEqual((route.duration_seconds, route.wait_seconds, route.wait_segments),
                         (180, 60, (("north", 0, 60),)))
        task = PlannerTask("required", "Required", "hall", "required", 10)
        result = deterministic_plan(PlanRequest(timed, "north-gate", 0, 500, (task,)))
        self.assertTrue(result.feasible)
        self.assertEqual(result.total_wait_seconds, 60)
        self.assertEqual([s.step_type for s in result.steps], ["wait", "travel", "task"])

    def test_time_dependent_edge_requires_waitable_node(self):
        graph = fixture_graph()
        graph = replace(graph, nodes={**graph.nodes, "north": replace(graph.nodes["north"], allows_waiting=False)})
        dynamic = Edge("dynamic", "north", "hall",
                       (graph.nodes["north"].coordinate, graph.nodes["hall"].coordinate),
                       200000, 120, "schedule", graph.snapshot_id,
                       availability=((60, 300),))
        route = dijkstra(replace(graph, edges=(dynamic,)), "north-gate", "hall", departure_time=0)
        self.assertEqual(route.status, "unreachable")

    def test_availability_windows_alias_and_missing_preference_are_data_gaps(self):
        graph = fixture_graph()
        dynamic = Edge("dynamic", "north", "hall",
                       (graph.nodes["north"].coordinate, graph.nodes["hall"].coordinate),
                       200000, 120, "schedule", graph.snapshot_id,
                       availability_windows=((3600, 7200),))
        self.assertEqual(dijkstra(replace(graph, edges=(dynamic,)), "north-gate", "hall").status, "data_gap")
        task = PlannerTask("required", "Required", "hall", "required", 10)
        result = deterministic_plan(PlanRequest(graph, "north-gate", 0, 1000, (task,),
                                                route_preferences=("missing",), max_detour_seconds=10))
        self.assertEqual(result.status, "data_gap")

    def test_preferred_route_is_used_within_bound_and_falls_back_outside(self):
        graph = fixture_graph()
        preferred = Edge("preferred", "north", "hall",
                         (graph.nodes["north"].coordinate, graph.nodes["hall"].coordinate),
                         250000, 150, "survey", graph.snapshot_id)
        graph = replace(graph, edges=graph.edges + (preferred,))
        task = PlannerTask("required", "Required", "hall", "required", 10)
        within = deterministic_plan(PlanRequest(graph, "north-gate", 0, 1000, (task,),
                                                preferred_route=("preferred",), max_detour_seconds=30))
        self.assertEqual(within.steps[0].edge_ids, ("preferred",))
        outside = deterministic_plan(PlanRequest(graph, "north-gate", 0, 1000, (task,),
                                                 preferred_route=("preferred",), max_detour_seconds=10))
        self.assertEqual(outside.steps[0].edge_ids, ("a-north-mid", "b-mid-hall"))

    def test_cancellation_and_budget_never_return_partial_plan(self):
        task = PlannerTask("required", "Required", "hall", "required", 10)
        request = PlanRequest(fixture_graph(), "north-gate", 0, 1000, (task,))
        cancelled = deterministic_plan(request, cancel_check=lambda: True)
        self.assertEqual(cancelled.status, "cancelled")
        self.assertFalse(cancelled.steps)
        timed_out = deterministic_plan(request, max_expansions=1)
        self.assertEqual(timed_out.status, "timed_out")
        self.assertFalse(timed_out.steps)


if __name__ == "__main__":
    unittest.main()
