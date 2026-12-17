from __future__ import annotations

import json
from pathlib import Path
import re

import pytest

from virtuoso_draw.connectivity import compare_with_declared, derive_netlist
from virtuoso_draw.geometry import ORIENTATIONS, transform_point

ROOT = Path(__file__).parents[1]

# A two-pin symbol: PLUS at (0, 0), MINUS at (0, -1).
RES = {"geometry": {"bbox": [[-0.2, -1], [0.2, 0]], "shapes": [], "labels": [], "pins": [
    {"terminal": "PLUS", "center": [0.0, 0.0]},
    {"terminal": "MINUS", "center": [0.0, -1.0]},
]}}
GND = {"geometry": {"bbox": [[-0.1, -0.2], [0.1, 0]], "shapes": [], "labels": [], "pins": [
    {"terminal": "gnd!", "center": [0.0, 0.0]},
]}}
SYMBOLS = {"L/res/symbol": RES, "L/gnd/symbol": GND}


def res(name: str, xy: list[float], orientation: str = "R0", terms: dict | None = None) -> dict:
    return {"name": name, "lib": "L", "cell": "res", "view": "symbol",
            "placement": {"xy": xy, "orientation": orientation}, "terms": terms or {}}


def circuit(instances: list[dict], wires: list[dict], labels: list[dict] | None = None) -> dict:
    return {"instances": instances, "ports": {},
            "routing": {"mode": "explicit", "wires": wires, "labels": labels or []}}


def test_python_and_js_orientation_tables_match() -> None:
    source = (ROOT / "virtuoso_draw/web/geometry.js").read_text(encoding="utf-8")
    js = {name: tuple(int(v) for v in values.split(","))
          for name, values in re.findall(r"(\w+): \[([-\d, ]+)\]", source)}
    assert js == ORIENTATIONS


def test_transform_matches_virtuoso_probe_values() -> None:
    # Values observed from Virtuoso dbTransformPoint((0.3125 -0.1875) ((1.5 -2.0) orient)).
    assert transform_point([0.3125, -0.1875], [1.5, -2.0], "MYR90") == [1.6875, -2.3125]
    assert transform_point([0.3125, -0.1875], [1.5, -2.0], "R270") == [1.3125, -2.3125]


def test_wire_between_pins_and_labels_name_the_net() -> None:
    c = circuit(
        [res("R1", [0, 0], terms={"PLUS": "a", "MINUS": "mid"}),
         res("R2", [2, 0], terms={"PLUS": "b", "MINUS": "mid"})],
        [{"net": "mid", "points": [[0, -1], [0, -2], [2, -2], [2, -1]]},
         {"points": [[0, 0], [0, 0.5]]}, {"points": [[2, 0], [2, 0.5]]}],
        [{"net": "mid", "xy": [1, -2]}, {"net": "a", "xy": [0, 0.25]}, {"net": "b", "xy": [2, 0.25]}],
    )
    derived = derive_netlist(c, SYMBOLS)
    assert derived["terminals"]["R1"] == {"MINUS": "mid", "PLUS": "a"}
    assert compare_with_declared(c, derived)["status"] == "pass"
    assert not [i for i in derived["issues"] if i["severity"] == "error"]


def test_t_junction_connects_and_gets_a_dot() -> None:
    c = circuit(
        [res("R1", [0, 0]), res("R2", [2, 0]), res("R3", [1, -2], "R180")],
        [{"points": [[0, -1], [2, -1]]}, {"points": [[1, -1], [1, -2]]}],
    )
    derived = derive_netlist(c, SYMBOLS)
    nets = derived["terminals"]
    assert nets["R1"]["MINUS"] == nets["R2"]["MINUS"] == nets["R3"]["PLUS"]
    assert derived["junctions"] == [[1.0, -1.0]]


def test_crossing_wires_do_not_connect() -> None:
    c = circuit(
        [res("R1", [0, 1]), res("R2", [0, -1], "R180"), res("R3", [-1, 0], "R90"), res("R4", [1, 0], "R270")],
        [{"points": [[-1, 0.5], [1, 0.5]]}, {"points": [[0.5, -0.5], [0.5, 1.5]]}],
    )
    derived = derive_netlist(c, SYMBOLS)
    assert len(derived["crossings"]) == 1
    assert derived["wire_nets"][0] != derived["wire_nets"][1]


def test_pin_on_wire_interior_is_an_error_not_a_connection() -> None:
    c = circuit([res("R1", [1, 0])], [{"points": [[0, 0], [2, 0]]}])
    derived = derive_netlist(c, SYMBOLS)
    assert [i["kind"] for i in derived["issues"] if i["severity"] == "error"] == ["pin_on_wire_interior"]
    assert derived["terminals"]["R1"]["PLUS"].startswith("net_auto_")


def test_same_label_on_separate_wires_is_one_net_and_two_names_short() -> None:
    c = circuit(
        [res("R1", [0, 0]), res("R2", [3, 0])],
        [{"points": [[0, 0], [0, 1]]}, {"points": [[3, 0], [3, 1]]}],
        [{"net": "x", "xy": [0, 0.5]}, {"net": "x", "xy": [3, 0.5]}],
    )
    derived = derive_netlist(c, SYMBOLS)
    assert derived["terminals"]["R1"]["PLUS"] == derived["terminals"]["R2"]["PLUS"] == "x"
    c["routing"]["labels"][1]["xy"] = [0, 0.75]
    c["routing"]["labels"][1]["net"] = "y"
    shorted = derive_netlist(c, SYMBOLS)
    assert [i["nets"] for i in shorted["issues"] if i["kind"] == "short"] == [["x", "y"]]


def test_global_terminal_and_off_wire_label() -> None:
    c = circuit(
        [{"name": "G", "lib": "L", "cell": "gnd", "view": "symbol",
          "placement": {"xy": [0, 0], "orientation": "R0"}, "terms": {"gnd!": "gnd!"}},
         res("R1", [2, 0], terms={"PLUS": "gnd!", "MINUS": "n1"})],
        [{"points": [[2, 0], [2, 1]]}, {"points": [[2, -1], [2, -2]]}],
        [{"net": "gnd!", "xy": [2.1, 0.5]}, {"net": "n1", "xy": [2, -1.5]}],
    )
    derived = derive_netlist(c, SYMBOLS)
    assert compare_with_declared(c, derived)["status"] == "pass"
    assert [i["kind"] for i in derived["issues"]] == ["label_off_wire"]


def test_mismatch_is_reported() -> None:
    c = circuit([res("R1", [0, 0], terms={"PLUS": "a", "MINUS": "b"})],
                [{"points": [[0, 0], [0, 1]]}, {"points": [[0, -1], [0, -2]]}],
                [{"net": "a", "xy": [0, 0.5]}, {"net": "c", "xy": [0, -1.5]}])
    result = compare_with_declared(c, derive_netlist(c, SYMBOLS))
    assert result["status"] == "fail"
    assert result["mismatches"][0]["derived"] == "c"


@pytest.mark.skipif(not (ROOT / "work/x8/circuit.json").exists(), reason="local PDK fixture not present")
def test_real_x8_testbench_matches_declared_terms() -> None:
    from virtuoso_draw.geometry import load_symbols

    c = json.loads((ROOT / "work/x8/circuit.json").read_text(encoding="utf-8"))
    derived = derive_netlist(c, load_symbols(ROOT / "work/x8/symbols", c["instances"]))
    result = compare_with_declared(c, derived)
    assert (result["status"], result["matched"]) == ("pass", 61)
    assert not [i for i in derived["issues"] if i["severity"] == "error"]


def test_top_level_pin_on_the_wrong_net_fails_the_check() -> None:
    pin = {"geometry": {"bbox": [[-0.1, -0.1], [0.1, 0.1]], "shapes": [], "labels": [],
                        "pins": [{"terminal": "ipin", "center": [0.0, 0.0]}]}}
    symbols = {**SYMBOLS, "basic/ipin/symbol": pin}
    c = circuit([res("R1", [0, 0], terms={"PLUS": "a", "MINUS": "x"}), res("R2", [2, 0], terms={"PLUS": "b", "MINUS": "x"})],
                [{"points": [[0, -1], [2, -1]]}, {"points": [[2, 0], [2, 0.5]]}])
    c["ports"] = {"a": {"net": "a", "direction": "input", "placement": {"xy": [2, 0.5], "orientation": "R0"}}}
    derived = derive_netlist(c, symbols)
    assert "port:a" in derived["nets"][derived["port_nets"]["a"]]
    rows = compare_with_declared(c, derived)
    assert rows["status"] == "fail"
    assert any(m["instance"] == "port" and m["terminal"] == "a" for m in rows["mismatches"])
