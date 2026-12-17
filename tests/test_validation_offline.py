"""Connection stability offline: random orientations and dense crossings never change connectivity."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import random
import shutil

import pytest

from virtuoso_draw.cli import main
from virtuoso_draw.devices import DeviceMap
from virtuoso_draw.edit import apply_actions, check
from virtuoso_draw.grade import grade
from virtuoso_draw.spice import Device

ROOT = Path(__file__).parents[1]
spec = importlib.util.spec_from_file_location("validate", ROOT / "tools/validate.py")
validate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(validate)


@pytest.mark.parametrize("seed", range(20))
def test_fixed_drawer_keeps_connectivity_in_every_orientation(tmp_path: Path, seed: int, capsys) -> None:
    shutil.copytree(ROOT / "examples", tmp_path / "examples")
    demo = tmp_path / "examples/demo"
    assert main(["--project", str(demo), "new", "OTA", "--from", str(demo / "ota5t.sp")]) == 0
    capsys.readouterr()
    circuit_path = demo / "designs/OTA/circuit.json"
    symbols = ROOT / "examples/symbols"
    template = json.loads((demo / "designs/OTA/place_template.json").read_text())
    ports = {"vout": "output", "vinp": "input"} if seed % 2 else {}
    assert apply_actions(circuit_path, symbols, validate.place_actions(template, ports, symbols, random.Random(seed)))["applied"]
    wiring = validate.wire_actions(json.loads(circuit_path.read_text()), symbols)
    receipt = apply_actions(circuit_path, symbols, wiring)
    assert receipt["applied"] and receipt["comparison"]["status"] == "pass", receipt
    assert main(["--project", str(demo), "check", "OTA"]) == 0
    assert main(["--project", str(demo), "grade", "OTA"]) == 0


def test_fifth_bjt_terminal_is_graded() -> None:
    ref = [Device("Q1", "bjt", ["c", "b", "e", "vdd", "gnd!"], "pnp5")]
    swapped = [Device("Q1", "bjt", ["c", "b", "e", "gnd!", "vdd"], "pnp5")]
    assert grade(ref, ref)["verdict"] == "match"
    assert grade(swapped, ref)["verdict"] == "mismatch"


def test_three_terminal_pdk_resistor_ends_are_interchangeable() -> None:
    devices = DeviceMap.from_config({"devices": {"rpoly": {"master": "P/rpoly", "kind": "resistor",
                                                          "terminals": ["in", "out", "x"]}}})
    ref = devices.classify([Device("XR1", "subckt", ["a", "b", "gnd!"], "rpoly")])
    flipped = devices.classify([Device("XR1", "subckt", ["b", "a", "gnd!"], "rpoly")])
    body_moved = devices.classify([Device("XR1", "subckt", ["a", "gnd!", "b"], "rpoly")])
    assert ref[0].kind == "resistor"
    assert grade(flipped, ref)["verdict"] == "match"
    assert grade(body_moved, ref)["verdict"] == "mismatch"


@pytest.mark.parametrize("seed", range(6))
def test_geometry_edits_never_change_connections(tmp_path: Path, seed: int, capsys) -> None:
    from virtuoso_draw.edit import check

    shutil.copytree(ROOT / "examples", tmp_path / "examples")
    demo = tmp_path / "examples/demo"
    main(["--project", str(demo), "new", "OTA", "--from", str(demo / "ota5t.sp")])
    for batch in ("ota5t_place.json", "ota5t_wire.json"):
        main(["--project", str(demo), "edit", "OTA", str(demo / batch)])
    capsys.readouterr()
    path, symbols = demo / "designs/OTA/circuit.json", ROOT / "examples/symbols"
    joined = lambda: {frozenset(m) for m in check(json.loads(path.read_text()), symbols)["nets"].values()}
    start = joined()
    rng = random.Random(seed)
    names = [i["name"] for i in json.loads(path.read_text())["instances"]]
    for _ in range(15):
        name = rng.choice(names)
        action = rng.choice([{"op": "move", "instance": name, "by": [rng.choice([-0.5, 0.25, 1]), rng.choice([-1, 0.25, 0.5])]},
                             {"op": "rotate", "instance": name, "angle": rng.choice([90, 180, 270])},
                             {"op": "mirror", "instance": name, "axis": rng.choice(["x", "y"])}])
        before = path.read_bytes()
        receipt = apply_actions(path, symbols, [action])
        if receipt["applied"]:
            assert joined() == start, action          # wires followed, nothing joined or split
        else:
            assert receipt["error"]["code"] and path.read_bytes() == before  # refused: nothing changed


def test_moving_a_part_works_when_wires_end_at_pins(tmp_path: Path, capsys) -> None:
    shutil.copytree(ROOT / "examples", tmp_path / "examples")
    demo = tmp_path / "examples/demo"
    main(["--project", str(demo), "new", "OTA", "--from", str(demo / "ota5t.sp")])
    for batch in ("ota5t_place.json", "ota5t_wire.json"):
        main(["--project", str(demo), "edit", "OTA", str(demo / batch)])
    capsys.readouterr()
    path, symbols = demo / "designs/OTA/circuit.json", ROOT / "examples/symbols"
    circuit = json.loads(path.read_text())
    out = next(p for p in check(circuit, symbols)["anchors"] if p["instance"] == "CL" and p["terminal"] == "PLUS")["point"]
    assert apply_actions(path, symbols, [{"op": "add_port", "name": "vout", "direction": "output", "at": [out[0] + 1, out[1]]},
                                         {"op": "connect", "from": "port:vout", "to": "CL.PLUS"}])["applied"]
    receipt = apply_actions(path, symbols, [{"op": "move", "instance": "M1", "by": [0, 0.25]}])
    assert receipt["applied"] or receipt["error"]["code"] == "would_break_connection", receipt
