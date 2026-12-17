from __future__ import annotations

from virtuoso_draw.connectivity import compare_with_declared, derive_netlist
from virtuoso_draw.importer import to_circuit

from test_connectivity import SYMBOLS


def read_back() -> dict:
    """What the Bridge reads from a saved schematic: two resistors in series, a label beside its wire."""
    return {
        "library": "SRC", "cell": "DIVIDER",
        "instances": {
            "R1": {"lib": "L", "cell": "res", "view": "symbol", "xy": [0, 0], "orientation": "R0",
                   "terms": {"PLUS": "top", "MINUS": "mid"}},
            "R2": {"lib": "L", "cell": "res", "view": "symbol", "xy": [0, -2], "orientation": "R0",
                   "terms": {"PLUS": "mid", "MINUS": "bot"}},
        },
        "params": {"R1": {"r": "1K"}},
        "pins": [{"name": "top", "direction": "input", "cell": "ipin", "xy": [0, 0], "orientation": "R0"}],
        "wires": [{"net": "mid", "points": [[0, -1], [0, -2]]}],
        "labels": [{"net": "mid", "text": "mid", "xy": [0.04375, -1.5]}],
    }


def test_import_keeps_the_drawing_and_moves_labels_onto_their_wire() -> None:
    circuit, notes = to_circuit(read_back(), "CANVAS", "DIVIDER_COPY")
    assert circuit["cell"] == "DIVIDER_COPY"
    assert circuit["provenance"]["imported_from"] == "SRC/DIVIDER/schematic"
    r1 = next(i for i in circuit["instances"] if i["name"] == "R1")
    assert r1["params"] == {"r": "1K"} and r1["placement"] == {"xy": [0, 0], "orientation": "R0"}
    assert circuit["ports"]["top"]["direction"] == "input"
    assert circuit["routing"]["labels"][0]["xy"] == [0, -1.5]
    assert notes == ["1 label(s) moved onto the wire they name"]
    derived = derive_netlist(circuit, SYMBOLS)
    assert compare_with_declared(circuit, derived)["status"] == "pass"
    assert not [i for i in derived["issues"] if i["kind"] == "label_off_wire"]
