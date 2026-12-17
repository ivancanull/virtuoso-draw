from virtuoso_draw import ground, layout as lay

GRID = 0.005
TECH = {"grid": GRID, "rules": {"metal1": {"minWidth": 0.2, "minSpacing": {"default": 0.2, "table": []}}}, "vias": {}}


def cell(rects=(), spec=None):
    spec = spec or {"id": "gnd", "net": "GND", "layer": "metal1", "region": [[0, 0], [12, 10]], "strip": 2.0, "pitch": 4.0}
    return {"format": lay.FORMAT, "cell": "G", "units": "um", "routing": {"rects": list(rects)}, "ground": [spec]}


def test_mesh_is_a_frame_with_bars_and_keeps_density_down():
    out, receipts = ground.generate(cell(), TECH)
    r = receipts[0]
    assert r["status"] == "generated" and r["dropped_islands"] == 0 and r["density"] <= ground.MAX_DENSITY
    boxes = [g["box"] for g in out["routing"]["rects"]]
    assert all(min(b[1][0] - b[0][0], b[1][1] - b[0][1]) <= 2.0 + 1e-9 for b in boxes)  # no bar wider than the strip
    assert lay.check(out, GRID, TECH)["status"] == "ok"


def test_other_nets_keep_their_spacing_and_islands_are_dropped():
    signal = {"id": "sig", "layer": "metal1", "net": "B", "box": [[5.0, 0.0], [6.0, 10.0]]}  # cuts the mesh in two
    out, receipts = ground.generate(cell([signal]), TECH)
    pieces = [g["box"] for g in out["routing"]["rects"] if g.get("generated")]
    for (x0, y0), (x1, y1) in pieces:
        assert x1 <= 5.0 - 0.2 + 1e-9 or x0 >= 6.0 + 0.2 - 1e-9  # spacing kept
    assert receipts[0]["dropped_islands"] > 0  # the smaller half is not connected, so it is dropped


def test_stale_after_an_obstacle_moves():
    signal = {"id": "sig", "layer": "metal1", "net": "B", "box": [[5.0, 4.0], [6.0, 5.0]]}
    out, _ = ground.generate(cell([signal]), TECH)
    moved = {**out, "routing": {"rects": [{**signal, "box": [[5.0, 6.0], [6.0, 7.0]]}] +
                                [r for r in out["routing"]["rects"] if r.get("generated")]}}
    assert any("stale" in i["problem"] for i in ground.check_ground(moved, TECH))
    assert "not generated" in ground.check_ground(cell(), TECH)[0]["problem"]


def test_bad_strip_or_pitch_is_refused():
    for spec, words in (({"strip": 4.0}, "must lie in"), ({"strip": 2.0, "pitch": 3.0}, "merge into a plate")):
        s = {"id": "g", "net": "GND", "layer": "metal1", "region": [[0, 0], [12, 10]], **spec}
        assert words in ground.generate(cell(spec=s), TECH)[1][0]["problem"]


def test_cuts_keep_full_bar_width_next_to_keepouts():
    # Two close keep-outs in the middle of a bar: the bar is cut along its length only, never sliced thin.
    rects = [{"id": "a", "layer": "metal1", "net": "B", "box": [[5.0, 2.1], [6.0, 2.3]]},
             {"id": "b", "layer": "metal1", "net": "C", "box": [[5.0, 2.5], [6.0, 2.7]]}]
    spec = {"id": "gnd", "net": "GND", "layer": "metal1", "region": [[0, 0], [12, 10]], "strip": 2.0, "pitch": 4.0}
    out, receipts = ground.generate(cell(rects, spec), TECH)
    widths = []
    for g in out["routing"]["rects"]:
        if g.get("generated"):
            (x0, y0), (x1, y1) = g["box"]
            widths.append(min(x1 - x0, y1 - y0))
            assert abs((x1 - x0) - 2.0) < 1e-9 or abs((y1 - y0) - 2.0) < 1e-9  # a bar segment keeps its 2 um width
    assert receipts[0]["status"] == "generated" and min(widths) >= 0.2 - 1e-9


def test_ring_style_is_the_frame_alone():
    spec = {"id": "gnd", "net": "GND", "layer": "metal1", "region": [[0, 0], [12, 10]], "strip": 3.0, "style": "ring"}
    out, receipts = ground.generate(cell(spec=spec), TECH)
    assert receipts[0]["status"] == "generated" and receipts[0]["pieces"] == 4
