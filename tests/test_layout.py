import json

import pytest

from virtuoso_draw import layout as lay
from virtuoso_draw.server import Registry

GRID = 0.005


def rect_layout(*rects):
    return {"format": lay.FORMAT, "cell": "L1_RECT", "units": "um", "routing": {"rects": list(rects)}}


def test_check_accepts_a_rect_on_the_grid():
    result = lay.check(rect_layout({"id": "r1", "layer": "M1", "box": [[0, 0], [2.0, 0.5]]}), GRID)
    assert result["status"] == "ok" and result["issues"] == []


def test_check_refuses_off_grid_zero_area_and_duplicate_ids():
    result = lay.check(rect_layout({"id": "r1", "layer": "M1", "box": [[0, 0], [2.0012, 0.5]]},
                                   {"id": "r1", "layer": "M1", "box": [[0, 0], [0, 1]]}), GRID)
    problems = " | ".join(i["problem"] for i in result["issues"])
    assert "off the 0.005 um grid" in problems and "zero width" in problems and "used more than once" in problems


def test_check_refuses_sections_the_builder_cannot_build_yet():
    data = rect_layout()
    data["pins"] = [{"net": "a", "layer": "M1", "box": [[0, 0], [1, 1]]}]
    data["instances"] = [{"name": "Q1"}]
    wheres = {i["where"] for i in lay.check(data, GRID)["issues"]}
    assert wheres == {"instances[0] Q1"}  # the instance has no master; the pin is fine


def test_constraints_are_kept_and_reported_unchecked():
    data = rect_layout()
    data["constraints"] = [{"id": "c1", "kind": "symmetry"}]
    assert lay.check(data, GRID)["constraints_declared_not_checked"] == ["symmetry"]


def test_plan_normalizes_corners_and_refuses_a_failed_check():
    plan = lay.build_plan(rect_layout({"id": "r1", "layer": "M1", "box": [[2, 1], [0, 0]]}), "LIB", "L1_RECT", GRID)
    assert plan["rects"] == [{"id": "r1", "layer": "M1", "purpose": "drawing", "box": [[0, 0], [2, 1]]}]
    assert plan["provenance"]["layout"].startswith("sha256:")
    with pytest.raises(ValueError, match="off the"):
        lay.build_plan(rect_layout({"id": "r1", "layer": "M1", "box": [[0, 0], [1.0001, 1]]}), "LIB", "C", GRID)


def test_compare_equal_missing_extra_and_unplanned_objects():
    plan = lay.build_plan(rect_layout({"id": "r1", "layer": "M1", "box": [[0, 0], [2, 1]]}), "LIB", "C", GRID)
    same = {"rects": [{"layer": "M1", "purpose": "drawing", "box": [[0.0, 0.0], [2.0000000001, 1.0]]}], "other": {}}
    assert lay.compare(plan, same) == []
    moved = {"rects": [{"layer": "M1", "purpose": "drawing", "box": [[0, 0], [2.005, 1]]}], "other": {"path": 1}}
    problems = lay.compare(plan, moved)
    assert any("missing in Virtuoso" in p for p in problems)
    assert any("not planned" in p for p in problems)
    assert any("unplanned path" in p for p in problems)


def test_server_snapshot_has_layout_check_and_latest_readback(tmp_path):
    folder = tmp_path / "designs" / "L1_RECT"
    folder.mkdir(parents=True)
    (folder / "layout.json").write_text(json.dumps(rect_layout({"id": "r1", "layer": "M1", "box": [[0, 0], [2, 1]]})))
    readback = tmp_path / "readback.json"
    readback.write_text(json.dumps({"rects": [{"layer": "M1", "purpose": "drawing", "box": [[0, 0], [2, 1]]}]}))
    (folder / "layout-builds.json").write_text(json.dumps([{"status": "verified", "readback": str(readback)}]))
    registry = Registry(tmp_path / "symbols", designs=tmp_path / "designs", layout={"grid": GRID, "colors": {"M1": "#00f"}})
    assert registry.layout_names() == ["L1_RECT"]
    snap = registry.layout_snapshot("L1_RECT")
    assert snap["check"]["status"] == "ok" and snap["build"]["status"] == "verified"
    assert snap["readback"]["rects"][0]["layer"] == "M1" and snap["colors"] == {"M1": "#00f"}
    with pytest.raises(LookupError):
        registry.layout_snapshot("NOPE")


def test_layout_comments_pin_a_point_or_box_with_context_and_refresh_the_canvas(tmp_path):
    from virtuoso_draw import comments

    folder = tmp_path / "designs" / "L1_RECT"
    folder.mkdir(parents=True)
    layout_path = folder / "layout.json"
    layout_path.write_text(json.dumps(rect_layout({"id": "r1", "layer": "M1", "box": [[0, 0], [2, 1]]})))
    registry = Registry(tmp_path / "symbols", designs=tmp_path / "designs", layout={"grid": GRID})
    before = registry.layout_mtime("L1_RECT")
    box = comments.add(layout_path, {"box": [[0, 0], [1, 1]]}, "use M2 here", context={"view": "layout", "layers": ["M1"],
                                                                                         "shapes": ["rect r1 M1"]})
    point = comments.add(layout_path, {"point": [1.5, 0.5]}, "too close")
    assert comments.path_for(layout_path).name == "layout-comments.json" and not (folder / "comments.json").exists()
    assert box["id"] == "c1" and box["context"]["shapes"] == ["rect r1 M1"] and "context" not in point
    assert comments.describe_target(box["target"]) == "box (0, 0) - (1, 1)"
    assert [c["id"] for c in registry.layout_snapshot("L1_RECT")["comments"]] == ["c1", "c2"]
    assert registry.layout_mtime("L1_RECT") != before  # the comment file is watched, so the canvas reloads
    assert comments.resolve(layout_path, "c2", "moved")["status"] == "resolved"


def test_outline_keeps_the_largest_shapes_and_counts_layers():
    data = rect_layout({"id": "big", "layer": "M2", "box": [[0, 0], [10, 10]]},
                       *({"id": f"s{i}", "layer": "M1", "box": [[i, 0], [i + 0.1, 0.1]]} for i in range(5)))
    out = lay.outline(data, limit=2)
    assert out["layers"] == {"M2": 1, "M1": 5} and out["shape_count"] == 6
    assert out["bbox"] == [[0, 0], [10, 10]] and out["shapes"][0][0] == "M2" and len(out["shapes"]) == 2


def test_layout_index_cards_follow_file_changes(tmp_path):
    folder = tmp_path / "designs" / "A"
    folder.mkdir(parents=True)
    (folder / "layout.json").write_text(json.dumps(rect_layout({"id": "r1", "layer": "M1", "box": [[0, 0], [1, 1]]})))
    registry = Registry(tmp_path / "symbols", designs=tmp_path / "designs", layout={"grid": GRID})
    card = registry.layout_index()[0]
    assert card["name"] == "A" and card["check"] == "ok" and card["build"] is None and card["layers"] == {"M1": 1}
    (folder / "layout-builds.json").write_text(json.dumps([{"status": "verified", "at": "20261105T000000Z"}]))
    assert registry.layout_index()[0]["build"] == "verified"


def test_schematic_design_index_has_outline_check_and_build(tmp_path):
    import shutil
    from pathlib import Path

    demo = Path(__file__).resolve().parents[1] / "examples"
    folder = tmp_path / "designs" / "A"
    folder.mkdir(parents=True)
    circuit = {"library": "demo_vdraw", "cell": "A", "view": "schematic", "instances": [
        {"name": "R1", "lib": "demo", "cell": "res", "view": "symbol", "terms": {"PLUS": "a", "MINUS": "b"},
         "params": {}, "placement": {"xy": [0.0, 0.0], "orientation": "R0"}}], "ports": {},
        "routing": {"wires": [], "labels": []}, "revision": 1}
    (folder / "circuit.json").write_text(json.dumps(circuit))
    registry = Registry(demo / "symbols", designs=tmp_path / "designs")
    card = registry.design_index()[0]
    assert card["name"] == "A" and card["instances"] == 1 and card["devices"] == ["res"]
    assert card["bbox"] is not None and len(card["boxes"]) == 1 and card["build"] is None
    (folder / "builds.json").write_text(json.dumps([{"status": "verified", "at": "20261105T000000Z"}]))
    assert registry.design_index()[0]["build"] == "verified"


def path_layout(*paths):
    return {"format": lay.FORMAT, "cell": "L2_PATH", "units": "um", "routing": {"paths": list(paths)}}


def test_check_accepts_a_manhattan_path_and_refuses_bad_ones():
    good = {"id": "p1", "layer": "M1", "width": 0.4, "points": [[0, 0], [3, 0], [3, 2]]}
    assert lay.check(path_layout(good), GRID)["status"] == "ok"
    bad = [
        ({**good, "width": 0.405}, "half the width"),
        ({**good, "points": [[0, 0], [3, 1]]}, "not horizontal or vertical"),
        ({**good, "points": [[0, 0], [1, 0], [3, 0]]}, "not a corner"),
        ({**good, "points": [[0, 0], [0, 0], [3, 0]]}, "are the same"),
        ({**good, "end": "round"}, "end must be"),
        ({**good, "points": [{"instance": "Q1", "pin": "c"}, [3, 0]]}, "case L4"),
    ]
    for path, words in bad:
        problems = " | ".join(i["problem"] for i in lay.check(path_layout(path), GRID)["issues"])
        assert words in problems, (path, problems)


def test_path_boxes_fill_corners_and_extend_ends():
    pts = [[0, 0], [3, 0], [3, 2]]
    assert lay.path_boxes(pts, 0.4) == [[[0, -0.2], [3.2, 0.2]], [[2.8, -0.2], [3.2, 2]]]
    assert lay.path_boxes(pts, 0.4, "extend") == [[[-0.2, -0.2], [3.2, 0.2]], [[2.8, -0.2], [3.2, 2.2]]]
    assert lay.path_boxes([[3, 0], [0, 0]], 0.4, "truncate") == [[[0, -0.2], [3, 0.2]]]


def test_compare_paths_by_shape_not_direction():
    path = {"id": "p1", "layer": "M1", "width": 0.4, "end": "extend", "points": [[0, 0], [3, 0], [3, 2]]}
    plan = lay.build_plan(path_layout(path), "LIB", "L2_PATH", GRID)
    reverse = {"layer": "M1", "purpose": "drawing", "width": 0.4, "end": "extend", "points": [[3, 2], [3, 0], [0, 0]]}
    assert lay.compare(plan, {"rects": [], "paths": [reverse], "other": {}}) == []
    narrow = {**reverse, "width": 0.3}
    truncated = {**reverse, "end": "truncate"}
    for saved in (narrow, truncated):
        problems = lay.compare(plan, {"rects": [], "paths": [saved], "other": {}})
        assert any("path missing" in p for p in problems) and any("not planned" in p for p in problems)
    assert lay.outline(path_layout(path))["shape_count"] == 1


# A made-up standard via (not PDK data): 0.2 um cuts, 0.2 um spacing, 0.05 um metal enclosure on both sides.
TECH = {"grid": GRID, "vias": {"V12": {"type": "stdViaDef", "layer1": "metal1", "layer2": "metal2",
        "params": ["CUT", 0.2, 0.2, 1, 1, [0.2, 0.2], [0.05, 0.05], [0.05, 0.05], [0, 0], [0, 0], [0, 0], None, None]}}}


def via_layout(*vias):
    return {"format": lay.FORMAT, "cell": "L3_VIA", "units": "um", "routing": {"vias": list(vias)}}


def test_via_geometry_cut_array_and_enclosures():
    shape = lay.via_geometry({"def": "V12", "xy": [3.0, 1.0], "rows": 2, "cols": 3}, TECH)
    flat = lambda box: [v for corner in box for v in corner]
    assert flat(shape["bbox"]) == pytest.approx([2.45, 0.65, 3.55, 1.35])
    assert len(shape["cuts"]) == 6 and flat(shape["cuts"][0]) == pytest.approx([2.5, 0.7, 2.7, 0.9])
    assert [item["layer"] for item in shape["layers"]] == ["metal1", "metal2"]


def test_check_vias_needs_technology_and_known_definitions():
    via = {"id": "v1", "def": "V12", "xy": [0, 0], "rows": 2, "cols": 2}
    assert "layout setup" in lay.check(via_layout(via), GRID)["issues"][0]["fix"]
    assert lay.check(via_layout(via), GRID, TECH)["status"] == "ok"
    for bad, words in (({**via, "def": "NOPE"}, "not in the technology"), ({**via, "rows": 0}, "whole number"),
                       ({**via, "xy": [0.0025, 0]}, "off the"), ({**via, "orientation": "R90"}, "only R0")):
        problems = " | ".join(i["problem"] for i in lay.check(via_layout(bad), GRID, TECH)["issues"])
        assert words in problems, (bad, problems)


def test_compare_vias_parameters_and_drawn_box():
    via = {"id": "v1", "def": "V12", "xy": [3.0, 1.0], "rows": 2, "cols": 3}
    plan = lay.build_plan(via_layout(via), "LIB", "L3_VIA", GRID, TECH)
    saved = {"def": "V12", "xy": [3.0, 1.0], "orientation": "R0", "params": {"cutRows": 2, "cutColumns": 3},
             "bbox": [[2.45, 0.65], [3.55, 1.35]]}
    assert lay.compare(plan, {"rects": [], "paths": [], "vias": [saved], "other": {}}, TECH) == []
    wrong_box = {**saved, "bbox": [[2.5, 0.7], [3.5, 1.3]]}
    assert any("vdraw draws" in p for p in lay.compare(plan, {"vias": [wrong_box]}, TECH))
    one_row = {**saved, "params": {"cutColumns": 3}, "bbox": [[2.45, 0.85], [3.55, 1.15]]}  # rows default to 1
    assert any("via missing" in p for p in lay.compare(plan, {"vias": [one_row]}, TECH))


def pin_layout(*pins):
    return {"format": lay.FORMAT, "cell": "L5_PIN", "units": "um", "pins": list(pins), "routing": {}}


def test_pins_check_plan_and_compare():
    pin = {"net": "OUT", "layer": "metal1", "box": [[1.0, 1.0], [1.4, 1.4]], "direction": "output"}
    assert lay.check(pin_layout(pin), GRID)["status"] == "ok"
    for bad, words in (({**pin, "direction": "out"}, "direction must be"), ({**pin, "net": "1x"}, "unsafe net"),
                       ({**pin, "box": [[1.0, 1.0], [1.0, 1.4]]}, "zero width")):
        assert words in " | ".join(i["problem"] for i in lay.check(pin_layout(bad), GRID)["issues"])
    assert "two pins" in " | ".join(i["problem"] for i in lay.check(pin_layout(pin, pin), GRID)["issues"])
    plan = lay.build_plan(pin_layout(pin), "LIB", "L5_PIN", GRID)
    assert [(r["layer"], r["purpose"]) for r in plan["rects"]] == [("metal1", "drawing"), ("metal1", "pin")]
    saved = {"rects": [{"layer": "metal1", "purpose": p, "box": [[1.0, 1.0], [1.4, 1.4]]} for p in ("drawing", "pin")],
             "terms": [{"name": "OUT", "direction": "output", "figs": [{"layer": "metal1", "purpose": "pin", "box": [[1.0, 1.0], [1.4, 1.4]]}]}],
             "labels": [{"layer": "metal1", "purpose": "label", "text": "OUT", "xy": [1.2, 1.2]}]}
    assert lay.compare(plan, saved) == []
    wrong = {**saved, "terms": [{**saved["terms"][0], "direction": "input"}],
             "labels": [{**saved["labels"][0], "purpose": "pin"}]}
    problems = lay.compare(plan, wrong)
    assert any("is input" in p for p in problems) and any("no metal1 label" in p for p in problems)


def test_device_inventory_prefers_records_of_the_instance_view(tmp_path):
    for folder, view, box in (("devices_a", "layout_old", [[0, 0], [1, 1]]), ("devices_b", "layout_new", [[0, 0], [5, 2]])):
        (tmp_path / folder).mkdir()
        record = {"status": "evaluated", "source": {"library": "LIB", "cell": "CELL", "view": view},
                  "evaluations": [{"name": "saved_fixed_view", "status": "evaluated", "parameters": [], "bbox": box,
                                   "layers": [], "terminals": []}]}
        (tmp_path / folder / "CELL.json").write_text(json.dumps(record))
    tech = {"grid": GRID, "vias": {}, "devices_dirs": [str(tmp_path / "devices_a"), str(tmp_path / "devices_b")]}
    assert len(lay.device_inventory(tech, "LIB", "CELL")["evaluations"]) == 2
    chosen = lay.device_inventory(tech, "LIB", "CELL", "layout_new")["evaluations"]
    assert [e["bbox"] for e in chosen] == [[[0, 0], [5, 2]]]
    assert len(lay.device_inventory(tech, "LIB", "CELL", "layout_other")["evaluations"]) == 2
