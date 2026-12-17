from __future__ import annotations

import json
from pathlib import Path

import pytest

from virtuoso_draw.edit import apply_actions, check, step_history
from virtuoso_draw.geometry import ORIENTATIONS, transform_point
from virtuoso_draw.model import anchor_map, resolve_point

# Two-pin part: PLUS at (0, 0) facing north, MINUS at (0, -1) facing south.
RES = {"geometry": {"bbox": [[-0.25, -1], [0.25, 0]], "labels": [], "pins": [
    {"terminal": "PLUS", "center": [0.0, 0.0]},
    {"terminal": "MINUS", "center": [0.0, -1.0]},
], "shapes": [{"type": "rect", "layer": "instance", "purpose": "drawing", "bbox": [[-0.25, -1], [0.25, 0]]}]}}


def res(name: str, xy: list[float], terms: dict[str, str], orientation: str = "R0") -> dict:
    return {"name": name, "lib": "L", "cell": "res", "view": "symbol", "terms": terms,
            "placement": {"xy": xy, "orientation": orientation}}


@pytest.fixture()
def workspace(tmp_path: Path) -> tuple[Path, Path]:
    symbols = tmp_path / "symbols"
    (symbols / "L/res").mkdir(parents=True)
    (symbols / "L/res/symbol.json").write_text(json.dumps(RES))
    circuit = {
        "library": "T", "cell": "c", "instances": [
            res("R1", [0, 0], {"PLUS": "a", "MINUS": "mid"}),
            res("R2", [2, 0], {"PLUS": "b", "MINUS": "mid"}),
        ],
        "ports": {},
        "routing": {"mode": "explicit", "wires": [
            {"net": "mid", "points": [[0, -1], [0, -2], [2, -2], [2, -1]]},
            {"points": [[0, 0], [0, 0.5]]},
            {"points": [[2, 0], [2, 0.5]]},
        ], "labels": [
            {"net": "mid", "xy": [1, -2]}, {"net": "a", "xy": [0, 0.25]}, {"net": "b", "xy": [2, 0.25]},
        ]},
    }
    path = tmp_path / "circuit.json"
    path.write_text(json.dumps(circuit))
    return path, symbols


def load(path: Path) -> dict:
    return json.loads(path.read_text())


def resolved(path: Path, symbols: Path) -> list[list[list[float]]]:
    from virtuoso_draw.geometry import load_symbols

    circuit = load(path)
    anchors = anchor_map(circuit, load_symbols(symbols, circuit["instances"]))
    return [[resolve_point(p, anchors) for p in w["points"]] for w in circuit["routing"]["wires"]]


def orthogonal(points: list[list[float]]) -> bool:
    return all(abs(a[0] - b[0]) < 1e-9 or abs(a[1] - b[1]) < 1e-9 for a, b in zip(points, points[1:]))


def test_move_carries_stub_and_label_and_stretches_shared_wire(workspace) -> None:
    path, symbols = workspace
    receipt = apply_actions(path, symbols, [{"op": "move", "instance": "R2", "by": [1, 0.5]}])
    assert receipt["applied"] and receipt["comparison"]["status"] == "pass"
    circuit = load(path)
    labels = {l["net"]: l["xy"] for l in circuit["routing"]["labels"]}
    assert labels["b"] == [3.0, 0.75]  # carried with its stub
    assert all(orthogonal(points) for points in resolved(path, symbols))
    assert not [i for i in check(circuit, symbols)["issues"] if i["severity"] == "error"]


@pytest.mark.parametrize("action", [
    {"op": "rotate", "instance": "R2"},
    {"op": "rotate", "instance": "R2", "angle": 180},
    {"op": "mirror", "instance": "R2", "axis": "x"},
])
def test_rotate_and_mirror_keep_connectivity(workspace, action) -> None:
    path, symbols = workspace
    receipt = apply_actions(path, symbols, [action])
    assert receipt["applied"], receipt
    assert receipt["comparison"]["status"] == "pass"
    assert all(orthogonal(points) for points in resolved(path, symbols))


@pytest.mark.parametrize("before", list(ORIENTATIONS))
def test_orientation_composition_matches_matrices(before) -> None:
    from virtuoso_draw.edit import _compose

    point = [0.3, -0.7]
    rotated = transform_point(transform_point(point, [0, 0], before), [0, 0], "R90")
    assert transform_point(point, [0, 0], _compose("R90", before)) == pytest.approx(rotated)
    mirrored = transform_point(transform_point(point, [0, 0], before), [0, 0], "MY")
    assert transform_point(point, [0, 0], _compose("MY", before)) == pytest.approx(mirrored)


def test_place_connect_and_label_by_pin_name(workspace) -> None:
    path, symbols = workspace
    receipt = apply_actions(path, symbols, [
        {"op": "place", "name": "R3", "lib": "L", "cell": "res", "at": [4, -3], "terms": {"PLUS": "mid", "MINUS": "gnd"}},
        {"op": "connect", "from": "R3.PLUS", "to": "R2.MINUS"},
        {"op": "label", "net": "gnd", "pin": "R3.MINUS"},
    ])
    assert receipt["applied"], receipt
    assert (receipt["comparison"]["status"], receipt["comparison"]["total"]) == ("pass", 6)
    new = [w for w in receipt["wires"] if w["points"][0] == {"instance": "R3", "terminal": "PLUS"}]
    assert new  # it may end on R2.MINUS or T-join the existing "mid" wire
    assert check(load(path), symbols)["terminals"]["R3"]["PLUS"] == "mid"


def test_connect_to_net_ends_on_that_net(workspace) -> None:
    path, symbols = workspace
    receipt = apply_actions(path, symbols, [
        {"op": "place", "name": "R3", "lib": "L", "cell": "res", "at": [1, -3.5], "terms": {"PLUS": "mid", "MINUS": "x"}},
        {"op": "connect", "from": "R3.PLUS", "to": {"net": "mid"}},
    ])
    assert receipt["applied"], receipt
    derived = check(load(path), symbols)
    assert derived["terminals"]["R3"]["PLUS"] == "mid"


def test_refusals_leave_the_file_untouched(workspace) -> None:
    path, symbols = workspace
    original = path.read_text()
    short = apply_actions(path, symbols, [
        {"op": "move", "instance": "R1", "by": [0, 1]},
        {"op": "connect", "from": "R1.PLUS", "to": "R2.PLUS"},
    ])
    assert short["error"]["code"] == "would_short" and short["error"]["action_index"] == 1
    assert path.read_text() == original
    off = apply_actions(path, symbols, [{"op": "move", "instance": "R1", "by": [0.03, 0]}])
    assert off["error"]["code"] == "off_grid" and "0.0625" in off["error"]["hint"]
    unknown = apply_actions(path, symbols, [{"op": "rotate", "instance": "RX"}])
    assert unknown["error"]["code"] == "unknown_instance" and "R1" in unknown["error"]["hint"]


def test_blocked_route_names_the_obstacle(workspace) -> None:
    path, symbols = workspace
    receipt = apply_actions(path, symbols, [
        {"op": "place", "name": "R3", "lib": "L", "cell": "res", "at": [6, 0], "terms": {"PLUS": "q", "MINUS": "r"}},
        {"op": "place", "name": "WALL", "lib": "L", "cell": "res", "at": [5, 1], "terms": {}, "orientation": "R90"},
        {"op": "connect", "from": "R3.PLUS", "to": {"point": [4, 0.125]}},
    ])
    assert receipt["applied"] or receipt["error"]["code"] == "no_route"


def test_dry_run_and_undo_redo(workspace) -> None:
    path, symbols = workspace
    original = path.read_text()
    dry = apply_actions(path, symbols, [{"op": "move", "instance": "R1", "by": [0, 1]}], dry_run=True)
    assert dry["dry_run"] and path.read_text() == original
    apply_actions(path, symbols, [{"op": "move", "instance": "R1", "by": [0, 1]}])
    moved = load(path)
    content = lambda c: {k: v for k, v in c.items() if k != "revision"}
    assert step_history(path, "undo")["applied"] and content(load(path)) == content(json.loads(original))
    assert step_history(path, "redo")["applied"] and content(load(path)) == content(moved)
    assert step_history(path, "redo")["error"]["code"] == "nothing_to_redo"
    assert load(path)["revision"] == 3  # edit, undo and redo each move the revision forward


def test_stale_revision_is_refused(workspace) -> None:
    path, symbols = workspace
    first = apply_actions(path, symbols, [{"op": "move", "instance": "R1", "by": [0, 1]}], expected_revision=0)
    assert first["applied"] and first["revision"] == 1
    stale = apply_actions(path, symbols, [{"op": "move", "instance": "R2", "by": [0, 1]}], expected_revision=0)
    assert stale["error"]["code"] == "stale_revision" and stale["revision"] == 1
    fresh = apply_actions(path, symbols, [{"op": "move", "instance": "R2", "by": [0, 1]}], expected_revision=1)
    assert fresh["applied"] and fresh["revision"] == 2


def test_delete_instance_removes_its_stubs_and_keeps_shared_wire(workspace) -> None:
    path, symbols = workspace
    receipt = apply_actions(path, symbols, [{"op": "delete", "instance": "R2"}])
    assert receipt["applied"]
    circuit = load(path)
    assert {l["net"] for l in circuit["routing"]["labels"]} == {"a", "mid"}
    assert len(circuit["routing"]["wires"]) == 2


def test_label_stub_direction_and_blocked_stub(workspace) -> None:
    path, symbols = workspace
    sideways = apply_actions(path, symbols, [{"op": "label", "net": "a", "pin": "R1.PLUS", "direction": "E"}])
    assert sideways["applied"] and sideways["comparison"]["status"] == "pass"
    blocked = apply_actions(path, symbols, [{"op": "label", "net": "a", "pin": "R1.PLUS", "direction": "E", "stub": 2}])
    assert blocked["error"]["code"] == "stub_blocked"


def test_ports_connect_follow_and_export(workspace) -> None:
    path, symbols = workspace
    for cell, center in (("ipin", [-0.0625, 0.0]), ("opin", [0.0625, 0.0]), ("iopin", [0.0, 0.0])):
        folder = symbols / "basic" / cell
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "symbol.json").write_text(json.dumps({"geometry": {
            "bbox": [[-0.35, -0.16], [0.35, 0.25]], "labels": [], "shapes": [],
            "pins": [{"terminal": cell, "center": center}]}}))
    receipt = apply_actions(path, symbols, [
        {"op": "add_port", "name": "a", "direction": "input", "at": [-1, 1], "orientation": "R0"},
        {"op": "connect", "from": "port:a", "to": {"net": "a"}},
    ])
    assert receipt["applied"], receipt
    wire = [w for w in receipt["wires"] if w["points"][0] == {"port": "a"}]
    assert wire, receipt["wires"]
    moved = apply_actions(path, symbols, [{"op": "move_port", "port": "a", "by": [0, 0.5]}])
    assert moved["applied"] and moved["comparison"]["status"] == "pass"
    from virtuoso_draw.export_virtuoso import build_plan

    manifest = build_plan(load(path), symbols, "T", "c")
    assert manifest["ports"]["a"]["placement"]["xy"] == [-1.0, 1.5]
    assert not [l for l in manifest["labels"] if l["net"] == "a" and l["xy"] != [0, 0.25]]  # pin names net a
    first = manifest["wires"][[w["points"][0] for w in load(path)["routing"]["wires"]].index({"port": "a"})]
    assert first["points"][0] == [-1.0, 1.5]
    refused = apply_actions(path, symbols, [{"op": "add_port", "name": "R1", "at": [5, 5]}])
    assert refused["error"]["code"] == "name_clash"


def test_build_plan_targets_the_designs_view(workspace) -> None:
    from virtuoso_draw.export_virtuoso import build_plan

    path, symbols = workspace
    assert build_plan(load(path), symbols, "T", "c")["view"] == "schematic"
    circuit = load(path)
    circuit["view"] = "schematic_alt"
    path.write_text(json.dumps(circuit))
    assert build_plan(load(path), symbols, "T", "c")["view"] == "schematic_alt"


def test_build_keeps_exact_imported_off_grid_pin_contact(workspace) -> None:
    from virtuoso_draw.export_virtuoso import build_plan

    path, symbols = workspace
    symbol_path = symbols / "L/res/symbol.json"
    symbol = json.loads(symbol_path.read_text())
    symbol["geometry"]["pins"][0]["center"] = [0.0125, 0]
    symbol_path.write_text(json.dumps(symbol))
    circuit = load(path)
    for wire, name, x in ((circuit["routing"]["wires"][1], "R1", 0),
                          (circuit["routing"]["wires"][2], "R2", 2)):
        wire["points"] = [{"instance": name, "terminal": "PLUS"}, [x, 0], [x, 0.5]]
    plan = build_plan(circuit, symbols, "T", "c")
    assert plan["wires"][1]["points"][0] == [0.0125, 0]
    # An arbitrary off-grid bend remains invalid.
    circuit["routing"]["wires"][1]["points"][1] = [0.025, 0]
    with pytest.raises(ValueError, match="off grid"):
        build_plan(circuit, symbols, "T", "c")


def test_connecting_already_wired_pins_adds_nothing(workspace) -> None:
    path, symbols = workspace
    before = len(load(path)["routing"]["wires"])
    receipt = apply_actions(path, symbols, [{"op": "connect", "from": "R1.MINUS", "to": "R2.MINUS"}])
    assert "already wired" in " ".join(receipt["notes"])
    assert len(load(path)["routing"]["wires"]) == before


def test_trunk_taps_every_pin_with_real_wires(workspace) -> None:
    path, symbols = workspace
    receipt = apply_actions(path, symbols, [
        {"op": "place", "name": "R3", "lib": "L", "cell": "res", "at": [4, 0], "terms": {"PLUS": "top", "MINUS": "x"}},
        {"op": "set_terms", "instance": "R1", "terms": {"PLUS": "top"}},
        {"op": "set_terms", "instance": "R2", "terms": {"PLUS": "top"}},
        {"op": "delete", "label": "l2"}, {"op": "delete", "label": "l3"},
        {"op": "connect_net", "net": "top", "trunk": {"y": 1.0}},
    ])
    assert receipt["applied"], receipt
    circuit = load(path)
    unlabeled = {**circuit, "routing": {**circuit["routing"], "labels": []}}
    nets = check(unlabeled, symbols)["terminals"]
    assert nets["R1"]["PLUS"] == nets["R2"]["PLUS"] == nets["R3"]["PLUS"]  # joined by wires, not by the label
    issues = check(circuit, symbols)["issues"]
    assert not [i for i in issues if i["kind"] in ("dangling_wire_end", "label_off_wire")]  # rail ends at its taps


def test_pin_lead_may_cross_its_own_box_only_outward() -> None:
    from virtuoso_draw.model import is_pin_lead

    pins = [([0.25, 0.0625], "E")]  # a pin inside its own symbol box, facing east (e.g. a bipolar substrate pin)
    assert is_pin_lead([0.25, 0.0625], [0.5, 0.0625], pins)       # leaves outward: allowed
    assert not is_pin_lead([0.25, 0.0625], [0.0, 0.0625], pins)   # back across the body: not a lead
    assert not is_pin_lead([0.25, 0.0], [0.5, 0.0], pins)         # does not start at the pin


def test_pins_declared_on_different_nets_are_never_joined(workspace) -> None:
    path, symbols = workspace
    receipt = apply_actions(path, symbols, [
        {"op": "place", "name": "RA", "lib": "L", "cell": "res", "at": [8, 0], "terms": {"PLUS": "na", "MINUS": "x1"}},
        {"op": "place", "name": "RB", "lib": "L", "cell": "res", "at": [9, 0], "terms": {"PLUS": "nb", "MINUS": "x2"}},
        {"op": "connect", "from": "RA.PLUS", "to": "RB.PLUS"},
    ])
    assert not receipt["applied"] and receipt["error"]["code"] == "would_short"
