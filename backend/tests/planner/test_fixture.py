import json
from pathlib import Path
import unittest

from backend.planner import Coordinate, Edge, GraphSnapshot, Location, Node, dijkstra


class CampusFixtureTests(unittest.TestCase):
    def test_north_gate_to_main_cathedral_baseline(self):
        path = Path(__file__).parents[3] / "spaces" / "campus" / "m2_snapshot.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        nodes = {
            item["node_id"]: Node(item["node_id"], Coordinate(item["x"], item["y"]), item["type"], item["allows_waiting"])
            for item in raw["nodes"]
        }
        edges = tuple(
            Edge(item["edge_id"], item["from_node"], item["to_node"], tuple(Coordinate(*point) for point in item["geometry"]), item["length_mm"], item["travel_time_seconds"], item["time_source"], item["snapshot_id"], item["status"])
            for item in raw["edges"]
        )
        locations = {item["location_id"]: Location(item["location_id"], item["name"], item["arrival_node"], item["status"]) for item in raw["locations"]}
        graph = GraphSnapshot(raw["snapshot_id"], nodes, edges, locations, raw["source"]["path"], raw["source"]["version"])
        route = dijkstra(graph, "north-gate", "main-cathedral")
        self.assertTrue(route.reachable)
        self.assertEqual((route.distance_mm, route.duration_seconds), (200000, 120))
        self.assertEqual(route.snapshot_id, raw["snapshot_id"])
        self.assertEqual(route.edge_path, tuple(raw["calibration"]["basis_edges"]))


if __name__ == "__main__":
    unittest.main()
