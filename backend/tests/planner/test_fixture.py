import json
from math import ceil, dist
from pathlib import Path
import unittest
from uuid import UUID

from backend.planner import Coordinate, dijkstra, route_matrix
from backend.planner.loader import load_snapshot


FIXTURE = Path(__file__).parents[3] / "spaces" / "campus" / "m2_snapshot.json"
MAIN = "main-teaching-building"


def read_fixture():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


class CampusFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = read_fixture()
        cls.graph = load_snapshot(cls.raw)

    def test_north_gate_and_main_teaching_building_round_trip(self):
        calibration = self.raw["calibration"]
        for start, end in [("north-gate", MAIN), (MAIN, "north-gate")]:
            with self.subTest(start=start):
                route = dijkstra(self.graph, start, end)
                self.assertEqual((route.distance_mm, route.duration_seconds), (200000, 120))
                self.assertEqual(route.snapshot_id, str(UUID(self.raw["snapshot_id"])))
                self.assertEqual(sum(e.length_mm for e in self.graph.edges
                                     if e.edge_id in route.edge_path), 200000)
        forward = dijkstra(self.graph, "north-gate", MAIN)
        self.assertEqual(forward.edge_path, tuple(calibration["basis_edges"]))
        self.assertEqual(forward.node_path, tuple(calibration["basis_nodes"]))
        self.assertEqual([self.graph.nodes[n].coordinate for n in forward.node_path],
                         [Coordinate(516, 51), Coordinate(516, 63), Coordinate(516, 105)])
        self.assertEqual(self.graph.locations[MAIN].name, "主教学楼")
        self.assertIn("主教", self.graph.locations[MAIN].aliases)

    def test_static_loader_explicitly_blocks_edge_schedules(self):
        for key in ("availability", "availability_windows"):
            with self.subTest(field=key):
                raw = read_fixture()
                raw["edges"][0][key] = [[3600, 7200]]
                with self.assertRaisesRegex(ValueError, rf"edges\[0\]\.{key}.*departure time"):
                    load_snapshot(raw)

    def test_all_places_are_reachable_with_exact_leg_rounding(self):
        graph = self.graph
        arrivals = {loc.arrival_node for loc in graph.locations.values()}
        self.assertEqual(len(arrivals), len(graph.locations))
        self.assertEqual(arrivals, {n.node_id for n in graph.nodes.values() if n.node_type == "arrival"})
        self.assertEqual({p.name for p in graph.locations.values() if "食堂" in p.aliases},
                         {"一食堂", "二食堂", "三食堂"})
        self.assertEqual({p.name for p in graph.locations.values() if "宿舍" in p.aliases},
                         {f"{i}号宿舍楼" for i in range(1, 11)})
        self.assertIn("湖边", graph.locations["xingyue-lake"].aliases)
        self.assertIn("快递", graph.locations["parcel-station"].aliases)
        for (start, end), route in route_matrix(graph, graph.locations).items():
            with self.subTest(start=start, end=end):
                self.assertTrue(route.reachable)
                self.assertEqual(route.duration_seconds, ceil(route.distance_mm * 3 / 5000))

    def test_bidirectional_geometry_and_calibrated_lengths(self):
        lines = {(e.from_node, e.to_node): e for e in self.graph.edges}
        for edge in self.raw["edges"]:
            points = edge["geometry"]
            units = sum(dist(a, b) for a, b in zip(points, points[1:]))
            self.assertEqual(edge["length_mm"], int(units * 200000 / 54 + 0.5))
            reverse = lines[edge["to_node"], edge["from_node"]]
            self.assertEqual(reverse.geometry, tuple(Coordinate(*xy) for xy in reversed(points)))
            self.assertEqual(reverse.status, "open")

    def test_lake_loop_follows_the_four_shore_roads(self):
        # Keep the full bends on each bank. Endpoints alone allow a chord across water.
        ring = ["lake-nw", "lake-ne", "lake-south", "lake-west", "lake-nw"]
        expected = [
            [(595, 405), (673, 412), (829, 472)],
            [(829, 472), (899, 500), (906, 558), (824, 727)],
            [(824, 727), (650, 684), (595, 631), (595, 603)],
            [(595, 603), (595, 405)],
        ]
        for start, end, line in zip(ring, ring[1:], expected):
            road = next(e for e in self.graph.outgoing(start) if e.to_node == end)
            self.assertEqual(road.geometry, tuple(Coordinate(*point) for point in line))
        lake = self.graph.locations["xingyue-lake"]
        self.assertEqual(self.graph.nodes[lake.arrival_node].coordinate, Coordinate(641, 603))
        self.assertNotEqual(lake.label, Coordinate(641, 603))

    def test_snapshot_versions_are_independent_of_each_other_and_input(self):
        raw = read_fixture()
        first = load_snapshot(raw)
        raw["snapshot_id"] = "dbba951b-f40c-4b80-83d1-c36bf4973961"
        for edge in raw["edges"]:
            edge["snapshot_id"] = raw["snapshot_id"]
        raw["source"]["version"] = "m2-test-b"
        raw["locations"][0]["aliases"].append("测试别名")
        second = load_snapshot(raw)
        self.assertNotEqual(first.version, second.version)
        self.assertNotEqual(first.snapshot_id, second.snapshot_id)
        self.assertIn("测试别名", second.locations["north-gate"].aliases)
        self.assertEqual(first, load_snapshot(read_fixture()))
        with self.assertRaises(TypeError):
            first.locations["north-gate"] = second.locations["north-gate"]


class InvalidSnapshotTests(unittest.TestCase):
    def test_broken_metadata_and_collections(self):
        for key, value in [
            ("schema_version", True), ("schema_version", 2), ("space_id", "other"),
            ("snapshot_id", "campus-m2"), ("snapshot_id", None), ("timezone", "UTC"),
            ("source", {}), ("canvas", {"width": 0}), ("calibration", None),
            ("nodes", {}), ("edges", [None]), ("locations", []),
        ]:
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                load_snapshot({**read_fixture(), key: value})
        for key in ("nodes", "edges", "locations"):
            raw = read_fixture()
            raw[key].append(raw[key][0])
            with self.subTest(duplicate=key), self.assertRaisesRegex(ValueError, "duplicate"):
                load_snapshot(raw)

    def test_missing_and_corrupt_fields(self):
        for collection, field, value in [
            ("nodes", "allows_waiting", 1), ("nodes", "type", "room"),
            ("nodes", "x", float("nan")), ("nodes", "y", 765),
            ("locations", "name", " "), ("locations", "arrival_node", ["one", "two"]),
            ("locations", "arrival_node", "north-ring"), ("locations", "aliases", "北门"),
            ("locations", "arrival_node", "main-teaching-building-arrival"),
            ("locations", "aliases", [[]]), ("locations", "status", "invalid"),
            ("locations", "label", [-1, 0]), ("locations", "arrival_nodes", ["extra"]),
            ("edges", "snapshot_id", "other"), ("edges", "from_node", "missing"),
            ("edges", "status", "timed"), ("edges", "geometry", [[515, 51], [516, 63]]),
            ("edges", "geometry", [[516, 51], [516, 51], [516, 63]]),
            ("edges", "geometry", [[516, 51], [1081, 52], [516, 63]]),
            ("edges", "geometry", [[516, 51], [516]]), ("edges", "length_mm", True),
            ("edges", "length_mm", 44445), ("edges", "travel_time_seconds", 26),
            ("edges", "time_source", "measured"), ("edges", "status", "closed"),
        ]:
            raw = read_fixture()
            raw[collection][0][field] = value
            with self.subTest(collection=collection, field=field, value=value), self.assertRaises(ValueError):
                load_snapshot(raw)
        for section, field in [("access", "opening_seconds"), ("source", "version"),
                               ("calibration", "basis_edges"), ("calibration", "basis_length_units")]:
            raw = read_fixture()
            del raw[section][field]
            with self.subTest(field=field), self.assertRaises(ValueError):
                load_snapshot(raw)

    def test_unsupported_schedule_and_false_calibration(self):
        for section, field, value in [
            ("access", "opening_seconds", [80000, 100]), ("access", "opening_seconds", [100, 80000]),
            ("calibration", "basis_length_mm", 199999), ("calibration", "basis_edges", ["missing"]),
            ("calibration", "basis_nodes", []), ("calibration", "basis_duration_seconds", 121),
        ]:
            raw = read_fixture()
            raw[section][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                load_snapshot(raw)

    def test_one_way_loss_of_required_places(self):
        for place in ["dorm-10", "canteen-3", "parcel-station", "xingyue-lake"]:
            raw = read_fixture()
            for edge in raw["edges"]:
                if edge["from_node"] == place + "-arrival":
                    edge["status"] = "unknown"
            with self.subTest(place=place), self.assertRaisesRegex(ValueError, "round trip"):
                load_snapshot(raw)

    def test_rejects_lake_shortcut_with_both_endpoints_on_land(self):
        raw = read_fixture()
        edge = next(e for e in raw["edges"] if e["edge_id"] == "lake-ne-to-lake-south")
        edge["geometry"] = [[829, 472], [824, 727]]
        with self.assertRaisesRegex(ValueError, "intersects lake"):
            load_snapshot(raw)

    def test_rejects_cut_through_dormitory(self):
        raw = read_fixture()
        edge = next(e for e in raw["edges"] if e["edge_id"] == "dorm-w-190-to-dorm-3")
        edge["geometry"].insert(1, [612, 190])
        with self.assertRaisesRegex(ValueError, "intersects building"):
            load_snapshot(raw)

    def test_missing_reverse_edge_rejected_even_when_detour_exists(self):
        raw = read_fixture()
        raw["edges"] = [e for e in raw["edges"] if e["edge_id"] != "lake-west-to-lake-nw"]
        with self.assertRaisesRegex(ValueError, "reverse geometry"):
            load_snapshot(raw)


if __name__ == "__main__":
    unittest.main()
