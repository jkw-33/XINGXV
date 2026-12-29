import unittest
from dataclasses import replace

from backend.planner import Edge, PlanRequest, PlannerTask, deterministic_plan, dijkstra
from backend.tests.planner.test_core import fixture_graph


class M3CompletionTests(unittest.TestCase):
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
        self.assertEqual(result.status, "data_gap")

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
