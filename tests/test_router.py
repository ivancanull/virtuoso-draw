import math

from virtuoso_draw import layout as lay
from virtuoso_draw import router
from virtuoso_draw.layout import path_boxes

GRID = 0.005
# A made-up two-metal technology (not PDK data): metal1 and metal2, min width 0.2, spacing 0.2 (0.4 next to wires >= 1 um).
SPACING = {"default": 0.2, "table": [[0.0, 1.0, 0.4], [1.0, 0.0, 0.4]]}
TECH = {"grid": GRID,
        "rules": {"metal1": {"minWidth": 0.2, "minSpacing": SPACING}, "metal2": {"minWidth": 0.2, "minSpacing": SPACING}},
        "vias": {"V12": {"type": "stdViaDef", "layer1": "metal1", "layer2": "metal2",
                           "params": ["CUT", 0.2, 0.2, 1, 1, [0.2, 0.2], [0.05, 0.05], [0.05, 0.05],
                                      [0, 0], [0, 0], [0, 0], None, None]}}}


def cell(vias, rects=(), route=(), pins=()):
    return {"format": lay.FORMAT, "cell": "R", "units": "um", "pins": list(pins),
            "routing": {"rects": list(rects), "paths": [], "vias": list(vias)}, "route": list(route)}


def gap(a, b):
    dx = max(0.0, b[0][0] - a[1][0], a[0][0] - b[1][0])
    dy = max(0.0, b[0][1] - a[1][1], a[0][1] - b[1][1])
    return math.hypot(dx, dy)


def assert_clear(path, others, rule):
    """Independent of the router: every routed segment keeps the table spacing from every other-net shape."""
    for seg in path_boxes(path["points"], path["width"], path["end"]):
        for box, width in others:
            need = router.spacing(rule, path["width"], width)
            assert gap(seg, box) >= need - 1e-9, (seg, box, gap(seg, box), need)


V1 = {"id": "v1", "def": "V12", "net": "a", "xy": [0, 0]}
V2 = {"id": "v2", "def": "V12", "net": "a", "xy": [6, 0]}
C1 = {"id": "c1", "net": "a", "layer": "metal1", "from": {"via": "v1"}, "to": {"via": "v2"}}


def test_spacing_table_lookup():
    assert router.spacing(SPACING, 0.2, 0.2) == 0.2
    assert router.spacing(SPACING, 0.2, 1.2) == 0.4 and router.spacing(SPACING, 1.2, 0.2) == 0.4


def test_straight_route_between_two_vias():
    out, receipts = router.route(cell([V1, V2], route=[C1]), TECH, GRID)
    assert receipts[0]["status"] == "routed" and receipts[0]["bends"] == 0
    path = out["routing"]["paths"][0]
    assert path["points"] == [[0.0, 0.0], [6.0, 0.0]] and path["routed"] == "c1" and path["width"] == 0.2
    assert lay.check(out, GRID, TECH)["status"] == "ok"


def test_detour_around_another_net_keeps_its_spacing():
    wall = {"id": "wall", "layer": "metal1", "net": "b", "box": [[2.0, -1.0], [3.0, 1.0]]}  # 1 um wide: 0.4 spacing
    out, receipts = router.route(cell([V1, V2], [wall], [C1]), TECH, GRID)
    assert receipts[0]["status"] == "routed" and receipts[0]["bends"] >= 2
    assert_clear(out["routing"]["paths"][0], [(wall["box"], 1.0)], SPACING)
    again, _ = router.route(cell([V1, V2], [wall], [C1]), TECH, GRID)
    assert again == out  # deterministic


def test_blocked_route_is_refused_with_its_blocker():
    box = [{"id": f"w{i}", "layer": "metal1", "net": "b", "box": b} for i, b in enumerate(
        ([[-3, -3], [9, -2]], [[-3, 2], [9, 3]], [[2, -3], [3, 3]], [[-3, -3], [-2, 3]], [[8, -3], [9, 3]]))]
    _, receipts = router.route(cell([V1, V2], box, [C1]), TECH, GRID)
    r = receipts[0]
    assert r["status"] == "refused" and "w2" in " ".join(r["blockers"]) and "via you place" in r["fix"]


def test_endpoint_problems_are_refused():
    near = {"id": "near", "layer": "metal1", "net": "b", "box": [[0.2, -0.5], [0.4, 0.5]]}
    r = router.route(cell([V1, V2], [near], [C1]), TECH, GRID)[1][0]
    assert r["status"] == "refused" and "too close" in r["problem"] and r["blockers"] == ["rect near"]
    wrong_layer = {**C1, "layer": "metal3"}
    assert "no width or spacing rule" in router.route(cell([V1, V2], route=[wrong_layer]), TECH, GRID)[1][0]["problem"]
    other_net = {**V2, "net": "b"}
    assert "belongs to net b" in router.route(cell([V1, other_net], route=[C1]), TECH, GRID)[1][0]["problem"]


def test_pins_as_endpoints_and_stale_routes():
    pin = {"net": "a", "layer": "metal2", "box": [[-0.2, 3.8], [0.2, 4.2]], "direction": "input"}
    c2 = {"id": "c2", "net": "a", "layer": "metal2", "from": {"pin": "a"}, "to": {"via": "v1"}}
    out, receipts = router.route(cell([V1, V2], route=[C1, c2], pins=[pin]), TECH, GRID)
    assert [r["status"] for r in receipts] == ["routed", "routed"]
    moved = {**out, "routing": {**out["routing"], "vias": [{**V1, "xy": [0, 0.5]}, V2]}}
    problems = [i["problem"] for i in router.check_routes(moved, TECH)]
    assert sum("stale" in p for p in problems) == 2


def test_rerouting_replaces_only_router_paths():
    hand = {"id": "hand", "layer": "metal2", "net": "z", "width": 0.2, "points": [[0, 5], [3, 5]]}
    start = cell([V1, V2], route=[C1])
    start["routing"]["paths"].append(hand)
    once, _ = router.route(start, TECH, GRID)
    twice, _ = router.route(once, TECH, GRID)
    assert [p["id"] for p in twice["routing"]["paths"]] == ["hand", "route_c1"]


def test_long_detours_are_refused_unless_allowed():
    # Net b's long wire lies across the way: going around it is legal but far longer than direct.
    wire = {"id": "wire_b", "layer": "metal1", "net": "b", "box": [[3.0, -20.0], [3.2, 20.0]]}
    _, receipts = router.route(cell([V1, V2], [wire], [C1]), TECH, GRID)
    r = receipts[0]
    assert r["status"] == "refused" and "times the direct" in r["problem"] and r["blockers"] == ["rect wire_b"]
    _, receipts = router.route(cell([V1, V2], [wire], [{**C1, "max_detour": 10}]), TECH, GRID)
    assert receipts[0]["status"] == "routed" and receipts[0]["detour"] > 2
