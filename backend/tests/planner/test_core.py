import unittest

from backend.planner import (
    Coordinate, Edge, GraphSnapshot, Location, Node, PlanRequest, PlannerTask,
    dijkstra, deterministic_plan,
)


def fixture_graph():
    nodes = {
        "north": Node("north", Coordinate(0, 0), "arrival", True),
        "mid": Node("mid", Coordinate(100, 0), "junction", True),
        "hall": Node("hall", Coordinate(200, 0), "arrival", True),
        "closed": Node("closed", Coordinate(0, 100), "arrival", True),
    }
    edges = (
        Edge("a-north-mid", "north", "mid", (Coordinate(0, 0), Coordinate(100, 0)), 100000, 60, "fixture", "test"),
        Edge("b-mid-hall", "mid", "hall", (Coordinate(100, 0), Coordinate(200, 0)), 100000, 60, "fixture", "test"),
        Edge("c-hall-mid", "hall", "mid", (Coordinate(200, 0), Coordinate(100, 0)), 100000, 60, "fixture", "test"),
        Edge("d-mid-north", "mid", "north", (Coordinate(100, 0), Coordinate(0, 0)), 100000, 60, "fixture", "test"),
    )
    locations = {
        "north-gate": Location("north-gate", "North Gate", "north"),
        "hall": Location("hall", "Main Hall", "hall"),
        "closed-place": Location("closed-place", "Closed", "closed", "closed"),
    }
    return GraphSnapshot("test", nodes, edges, locations)


class SpaceTests(unittest.TestCase):
    def test_shortest_path_has_stable_edge_sequence_and_baseline(self):
        result = dijkstra(fixture_graph(), "north-gate", "hall")
        self.assertTrue(result.reachable)
        self.assertEqual(result.edge_path, ("a-north-mid", "b-mid-hall"))
        self.assertEqual(result.node_path, ("north", "mid", "hall"))
        self.assertEqual((result.distance_mm, result.duration_seconds), (200000, 120))

    def test_unreachable_and_unknown(self):
        graph = fixture_graph()
        result = dijkstra(graph, "north-gate", "closed-place")
        self.assertFalse(result.reachable)
        self.assertEqual(result.status, "unreachable")
        nodes = dict(graph.nodes)
        edges = graph.edges + (Edge("z-unknown", "north", "closed", (Coordinate(0, 0), Coordinate(0, 100)), 100, 1, "survey-pending", "test", "unknown"),)
        unknown_graph = GraphSnapshot("test", nodes, edges, graph.locations)
        self.assertEqual(dijkstra(unknown_graph, "north-gate", "closed-place").status, "data_gap")


class PlannerTests(unittest.TestCase):
    def request(self, tasks=(), **kwargs):
        values = dict(graph=fixture_graph(), start="north-gate", earliest_start=0, latest_end=1000, tasks=tuple(tasks))
        values.update(kwargs)
        return PlanRequest(**values)

    def test_fixed_event_late_is_infeasible(self):
        task = PlannerTask("fixed", "Fixed", "hall", "fixed", fixed_start=60, fixed_end=120)
        result = deterministic_plan(self.request([task]))
        self.assertEqual(result.status, "infeasible")
        self.assertTrue(any("late" in reason for reason in result.reasons))

    def test_required_conflict(self):
        task = PlannerTask("required", "Required", "hall", "required", 100, window_start=0, window_end=100)
        result = deterministic_plan(self.request([task]))
        self.assertEqual(result.status, "infeasible")

    def test_unknown_optional_is_dropped(self):
        graph = fixture_graph()
        locations = dict(graph.locations)
        locations["mystery"] = Location("mystery", "Mystery", "hall", "unknown")
        graph = GraphSnapshot(graph.snapshot_id, graph.nodes, graph.edges, locations)
        task = PlannerTask("optional", "Maybe", "mystery", "optional", 10, priority=4)
        result = deterministic_plan(self.request([task], graph=graph))
        self.assertTrue(result.feasible)
        self.assertEqual(result.dropped_optional, (("optional", "opening status unknown"),))

    def test_optional_can_be_dropped_to_keep_required(self):
        required = PlannerTask("required", "Required", "hall", "required", 10)
        optional = PlannerTask("optional", "Optional", "hall", "optional", 10, priority=1, window_start=0, window_end=120)
        result = deterministic_plan(self.request([required, optional]))
        self.assertTrue(result.feasible)
        self.assertIn("required", result.selected_task_ids)
        self.assertEqual(result.dropped_optional[0][0], "optional")

    def test_repeat_is_identical(self):
        task = PlannerTask("required", "Required", "hall", "required", 10)
        a = deterministic_plan(self.request([task])).as_dict()
        b = deterministic_plan(self.request([task])).as_dict()
        self.assertEqual(a, b)

    def test_ten_item_cap(self):
        tasks = [PlannerTask(str(i), str(i), "hall", "optional", 1) for i in range(11)]
        with self.assertRaises(ValueError):
            self.request(tasks)


if __name__ == "__main__":
    unittest.main()
