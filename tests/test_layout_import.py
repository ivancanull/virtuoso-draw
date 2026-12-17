from virtuoso_draw import layout as lay
from virtuoso_draw.layout_import import from_readback, missing_inventory

READBACK = {
    "rects": [{"layer": "M3", "purpose": "drawing", "box": [[0, 0], [1, 0.2]]}],
    "paths": [], "polygons": [{"layer": "M1", "purpose": "drawing", "points": [[0, 0], [1, 0], [1, 1], [0, 1]]}],
    "vias": [{"def": "V12", "xy": [2.0, 1.0], "params": {"cutRows": 1, "cutColumns": 11, "layer1Enc": [0.05, 0.1]}}],
    "instances": [{"name": "I1", "lib": "TECH", "cell": "bjt", "view": "layout", "xy": [0, 0], "orientation": "R0",
                   "params": {"w": "4u"}},
                  {"name": "M0", "lib": "LIB", "cell": "tile", "view": "layout", "xy": [-6, 2], "orientation": "R0",
                   "params": {}, "array": {"rows": 4, "cols": 15, "pitch": [1.0, 1.0]}}],
    "terms": [{"name": "OUT", "direction": "output", "figs": [{"layer": "M2", "purpose": "pin", "box": [[0, 0], [0.4, 0.4]]}]}],
    "labels": [{"layer": "M4", "purpose": "label", "text": "B", "xy": [-2.5, -0.5], "height": 1.0,
                "justify": "centerCenter", "orientation": "R0", "font": "roman"},
               {"layer": "M2", "purpose": "label", "text": "OUT", "xy": [0.2, 0.2], "height": 0.1,
                "justify": "centerCenter", "orientation": "R0", "font": "roman"}],
}


def test_import_keeps_vias_enclosures_arrays_labels_and_pins():
    layout = from_readback(READBACK, "COPY", "LIB/CELL/layout")
    via = layout["routing"]["vias"][0]
    assert via["cols"] == 11 and via["enclosure"] == {"layer1": [0.05, 0.1]} and "rows" in via
    assert layout["instances"][1]["array"] == {"rows": 4, "cols": 15, "pitch": [1.0, 1.0]}
    assert layout["instances"][0]["params"] == {"w": "4u"} and layout["routing"]["polygons"][0]["layer"] == "M1"
    assert layout["pins"] == [{"net": "OUT", "layer": "M2", "box": [[0, 0], [0.4, 0.4]], "direction": "output"}]
    assert [l["text"] for l in layout["labels"]] == ["B"]  # the pin's own label is not imported twice
    assert lay.check(layout, 0.005)["issues"]  # no technology: vias and instances cannot be checked yet


def test_missing_inventory_lists_parameter_sets():
    layout = from_readback(READBACK, "COPY", "LIB/CELL/layout")
    assert missing_inventory(layout, None) == {"TECH/bjt": [{"name": "import_0", "values": {"w": "4u"}}],
                                              "LIB/tile": [{"name": "import_0", "values": {}}]}
