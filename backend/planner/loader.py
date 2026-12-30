"""Validate the static campus fixture before handing it to the planner."""

from decimal import Decimal, ROUND_HALF_UP, localcontext
from types import MappingProxyType
from uuid import UUID

from .space import (
    Coordinate, Edge, GraphSnapshot, Location, Node, dijkstra, estimated_ticks,
    rounded_seconds,
)

_FILE = "spaces/campus/m2_snapshot.json"
_MAIN = "main-teaching-building"
_REQUIRED = {
    "north-gate", _MAIN, "parcel-station", "xingyue-lake",
    *(f"dorm-{i}" for i in range(1, 11)),
    *(f"canteen-{i}" for i in range(1, 4)),
}
# Convex hull of the reference lake's quadratic Bézier control points.
# The entire water surface lies inside this conservative, versioned boundary.
_LAKE = (
    (647, 515), (678, 467), (705, 446), (727, 445), (759, 459), (834, 493),
    (849, 556), (854, 632), (809, 708), (695, 692), (654, 643),
)


def _box(left, top, right, bottom):
    return ((left, top), (right, top), (right, bottom), (left, bottom))


# Interior footprints of the destinations in this layout, excluding doors.
_BUILDINGS = (
    _box(444, 106, 590, 139),
    *(_box(x, y, x + 44, y + 13) for x in (619, 750) for y in (183, 203, 223, 243)),
    _box(684, 183, 728, 196), _box(684, 243, 728, 256),
    _box(618, 283, 661, 305), _box(684, 281, 727, 305), _box(747, 313, 798, 331),
    _box(861, 314, 904, 331),
)


def _check(ok, field, reason="invalid or missing value"):
    if not ok:
        raise ValueError(f"{_FILE}: {field}: {reason}")


def _text(value, field):
    _check(isinstance(value, str) and value and value.strip() == value, field)
    return value


def _fields(obj, field, names):
    _check(isinstance(obj, dict), field, "expected object")
    expected = set(names.split())
    _check(obj.keys() == expected, field, f"missing or unsupported fields {obj.keys() ^ expected}")


def _records(raw, key, id_key, fields):
    rows = raw[key]
    _check(isinstance(rows, list) and rows, key, "expected non-empty array")
    seen = set()
    for index, row in enumerate(rows):
        field = f"{key}[{index}]"
        if key == "edges" and isinstance(row, dict):
            for name in ("availability", "availability_windows"):
                _check(name not in row, f"{field}.{name}",
                       "static snapshot cannot evaluate edge windows without a departure time")
        _fields(row, field, fields)
        identifier = _text(row[id_key], f"{field}.{id_key}")
        _check(identifier not in seen, f"{field}.{id_key}", f"duplicate {identifier}")
        seen.add(identifier)
        yield identifier, row


def _point(pair, field):
    _check(isinstance(pair, list) and len(pair) == 2, field, "expected [x, y]")
    for value, limit in zip(pair, (1080, 764)):
        _check(type(value) in (int, float) and 0 <= value <= limit, field, "outside canvas")
    return Coordinate(*pair)


def _intersects(a, b, polygon):
    # Separating axes for a segment and a convex polygon. Check the whole
    # segment, including shortcuts whose endpoints are both on dry land.
    for (x, y), (u, v) in zip(polygon, polygon[1:] + polygon[:1]):
        if all((u - x) * (p.y - y) < (v - y) * (p.x - x) for p in (a, b)):
            return False
    sides = [(b.x - a.x) * (y - a.y) - (b.y - a.y) * (x - a.x) for x, y in polygon]
    return min(sides) <= 0 <= max(sides)


def _length_mm(points, field):
    with localcontext() as context:
        context.prec = 34
        length = Decimal(0)
        for a, b in zip(points, points[1:]):
            _check(a != b, field, "zero-length segment")
            _check(not _intersects(a, b, _LAKE), field, "intersects lake")
            _check(not any(_intersects(a, b, box) for box in _BUILDINGS), field, "intersects building")
            dx = Decimal(str(a.x)) - Decimal(str(b.x))
            dy = Decimal(str(a.y)) - Decimal(str(b.y))
            length += (dx * dx + dy * dy).sqrt()
        return int((length * 200000 / 54).to_integral_value(rounding=ROUND_HALF_UP))


def _metadata(raw):
    _fields(raw, "snapshot", "schema_version space_id snapshot_id timezone canvas source "
            "access calibration nodes edges locations")
    _check(type(raw["schema_version"]) is int and raw["schema_version"] == 1, "schema_version")
    _check(raw["space_id"] == "campus", "space_id")
    snapshot = _text(raw["snapshot_id"], "snapshot_id")
    try:
        parsed = UUID(snapshot)
    except ValueError as exc:
        raise ValueError(f"{_FILE}: snapshot_id: expected UUID") from exc
    _check(str(parsed) == snapshot, "snapshot_id", "expected canonical UUID")
    _check(raw["timezone"] == "Asia/Shanghai", "timezone")
    _check(raw["canvas"] == {"width": 1080, "height": 764, "unit": "local"}, "canvas")
    source = raw["source"]
    _fields(source, "source", "kind path version")
    _check(source["kind"] == "machine_fixture" and source["path"] == _FILE, "source")
    _text(source["version"], "source.version")
    access = raw["access"]
    _fields(access, "access", "dates opening_seconds exit_at_close source")
    _check(access["dates"] == "all" and access["source"] == "machine_fixture", "access")
    _check(access["exit_at_close"] is True, "access.exit_at_close")
    hours = access["opening_seconds"]
    _check(hours == [0, 86400] and all(type(t) is int for t in hours), "access.opening_seconds",
           "only static, full-day access is supported")


def _locations(raw, nodes):
    places = {}
    arrivals = set()
    names = set()
    for key, row in _records(raw, "locations", "location_id",
                             "location_id name aliases category label arrival_node status"):
        _check(key not in nodes, key, "location shadows node")
        name = _text(row["name"], f"{key}.name")
        _check(name not in names, f"{key}.name", "duplicate place")
        names.add(name)
        arrival = _text(row["arrival_node"], f"{key}.arrival_node")
        _check(arrival in nodes and nodes[arrival].node_type == "arrival",
               f"{key}.arrival_node", "expected arrival node")
        _check(arrival not in arrivals, f"{key}.arrival_node", "already assigned")
        arrivals.add(arrival)
        aliases = row["aliases"]
        _check(isinstance(aliases, list), f"{key}.aliases")
        aliases = tuple(_text(alias, f"{key}.aliases") for alias in aliases)
        _check(len(set(aliases)) == len(aliases), f"{key}.aliases", "duplicate alias")
        _check(row["status"] in ("open", "closed", "unknown"), f"{key}.status")
        places[key] = Location(key, name, arrival, row["status"], aliases,
                               _text(row["category"], f"{key}.category"),
                               _point(row["label"], f"{key}.label"))
    _check(_REQUIRED <= places.keys(), "locations", f"missing {_REQUIRED - places.keys()}")
    _check(arrivals == {key for key, node in nodes.items() if node.node_type == "arrival"},
           "locations.arrival_node", "unassigned arrival")
    return places


def _edges(raw, nodes):
    for key, row in _records(raw, "edges", "edge_id",
                             "edge_id from_node to_node geometry length_mm travel_time_seconds "
                             "time_source confidence snapshot_id status"):
        start = _text(row["from_node"], f"{key}.from_node")
        end = _text(row["to_node"], f"{key}.to_node")
        _check(start in nodes and end in nodes and start != end, key, "invalid endpoints")
        line = row["geometry"]
        _check(isinstance(line, list) and len(line) >= 2, f"{key}.geometry")
        points = tuple(_point(p, f"{key}.geometry") for p in line)
        _check(points[0] == nodes[start].coordinate and points[-1] == nodes[end].coordinate,
               f"{key}.geometry", "endpoints differ from nodes")
        length = row["length_mm"]
        seconds = row["travel_time_seconds"]
        _check(type(length) is int and length > 0 and length == _length_mm(points, f"{key}.geometry"),
               f"{key}.length_mm", "expected calibrated millimetres")
        _check(type(seconds) is int and seconds == rounded_seconds(estimated_ticks(length)),
               f"{key}.travel_time_seconds", "expected calibrated duration")
        _check(row["snapshot_id"] == raw["snapshot_id"], f"{key}.snapshot_id")
        _check(row["time_source"] == "calibrated_fixture" and row["confidence"] == "estimated",
               f"{key}.time_source")
        _check(row["status"] in ("open", "closed", "unknown"), f"{key}.status")
        yield Edge(key, start, end, points, length, seconds, row["time_source"],
                   row["snapshot_id"], row["status"])


def _validate_routes(graph, calibration):
    roads = {(e.from_node, e.to_node, e.geometry) for e in graph.edges}
    for edge in graph.edges:
        _check((edge.to_node, edge.from_node, edge.geometry[::-1]) in roads,
               edge.edge_id, "missing reverse geometry")
    forward = dijkstra(graph, "north-gate", _MAIN)
    reverse = dijkstra(graph, _MAIN, "north-gate")
    for route in (forward, reverse):
        _check((route.distance_mm, route.duration_seconds) == (200000, 120),
               "calibration", "expected 200 m / 120 s in both directions")
    _check([graph.nodes[n].coordinate for n in forward.node_path] ==
           [Coordinate(516, 51), Coordinate(516, 63), Coordinate(516, 105)],
           "calibration.basis_nodes", "expected gate, north ring and north entrance")
    _check(reverse.node_path == forward.node_path[::-1], "calibration", "missing reverse route")
    _check(calibration == {
        "method": "north_gate_to_main_teaching_building",
        "basis_length_mm": 200000, "basis_duration_seconds": 120, "basis_length_units": 54,
        "basis_nodes": list(forward.node_path), "basis_edges": list(forward.edge_path),
        "length_precision": "1 mm",
    }, "calibration", "does not match the north gate route")
    for key in sorted(_REQUIRED - {"north-gate", _MAIN}):
        _check(dijkstra(graph, "north-gate", key).reachable and
               dijkstra(graph, key, "north-gate").reachable, f"{key}.arrival_node",
               "required place lacks an open round trip")


def load_snapshot(raw: dict) -> GraphSnapshot:
    """Load one M2 candidate without I/O. Invalid packages raise ValueError."""
    _metadata(raw)
    nodes = {}
    for key, row in _records(raw, "nodes", "node_id", "node_id x y type allows_waiting"):
        _check(row["type"] in ("arrival", "junction"), f"{key}.type")
        _check(type(row["allows_waiting"]) is bool, f"{key}.allows_waiting")
        nodes[key] = Node(key, _point([row["x"], row["y"]], key),
                          row["type"], row["allows_waiting"])
    places = _locations(raw, nodes)
    graph = GraphSnapshot(raw["snapshot_id"], MappingProxyType(nodes), tuple(_edges(raw, nodes)),
                          MappingProxyType(places), raw["source"]["path"], raw["source"]["version"])
    _validate_routes(graph, raw["calibration"])
    return graph
