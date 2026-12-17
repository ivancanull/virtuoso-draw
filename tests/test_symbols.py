"""Cell symbols: smart first placement, edits, and pins that follow the schematic without moving the others."""

from __future__ import annotations

import json
from pathlib import Path
import shutil

import pytest

from virtuoso_draw.cli import main
from virtuoso_draw.edit import apply_actions
from virtuoso_draw.symbolgen import apply_symbol_actions, auto_spec, compact, render

ROOT = Path(__file__).parents[1]


def pins(**directions: str) -> dict:
    return {name: {"direction": d} for name, d in directions.items()}


def test_first_placement_reads_like_a_designer_would_draw_it() -> None:
    spec = auto_spec("OTA", pins(vinp="input", vinn="input", vout="output", vdd="inputOutput", vss="inputOutput",
                                 ibias="input"))
    assert spec["style"] == "amplifier"
    side = {n: p["side"] for n, p in spec["pins"].items()}
    assert side == {"vinp": "left", "vinn": "left", "vout": "right", "vdd": "top", "vss": "bottom", "ibias": "bottom"}
    assert spec["pins"]["vinp"]["slot"] < spec["pins"]["vinn"]["slot"]  # + above -
    adc = auto_spec("ADC", {**pins(vin="input", clk="input", vrefp="input", vdd="inputOutput"),
                            **{f"d{i}": {"direction": "output"} for i in range(12)}})
    right = sorted((p["slot"], n) for n, p in adc["pins"].items() if p["side"] == "right")
    assert [n for _, n in right][:3] == ["d0", "d1", "d2"] and right[-1][1] == "d11"  # natural order
    left = sorted((p["slot"], n) for n, p in adc["pins"].items() if p["side"] == "left")
    assert [n for _, n in left] == ["vin", "vrefp", "clk"]  # signals, then control


def test_geometry_is_on_grid_and_pins_face_outward() -> None:
    for style in ("block", "amplifier"):
        spec = apply_symbol_actions(auto_spec("C", pins(inp="input", inn="input", out="output", vdd="inputOutput",
                                                        vss="inputOutput", vb="input")), [{"op": "set_style", "style": style}])
        geometry = render("L", "C", spec, {})["geometry"]
        for pin in geometry["pins"]:
            assert all(abs(v / 0.0625 - round(v / 0.0625)) < 1e-9 for v in pin["center"]), (style, pin)


def test_symbol_actions() -> None:
    spec = auto_spec("C", pins(a="input", b="input", y="output"))
    moved = apply_symbol_actions(spec, [{"op": "move_pin", "pin": "b", "side": "top"}, {"op": "set_label", "text": "MUX"}])
    assert moved["pins"]["b"]["side"] == "top" and moved["label"] == "MUX"
    with pytest.raises(ValueError, match="no pin"):
        apply_symbol_actions(spec, [{"op": "move_pin", "pin": "zz", "side": "top"}])
    gapped = {**spec, "pins": {"a": {"side": "left", "slot": 2}, "y": {"side": "right", "slot": 0}}}
    assert compact(gapped)["pins"]["a"]["slot"] == 0


@pytest.fixture()
def cell_and_parent(tmp_path: Path, capsys) -> Path:
    shutil.copytree(ROOT / "examples", tmp_path / "examples")
    demo = tmp_path / "examples/demo"
    project = ["--project", str(demo)]
    main([*project, "new", "BUF"])
    path = demo / "designs/BUF/circuit.json"
    symbols = ROOT / "examples/symbols"
    apply_actions(path, symbols, [{"op": "add_port", "name": "vin", "direction": "input", "at": [0, 0]},
                                  {"op": "add_port", "name": "vout", "direction": "output", "at": [2, 0]},
                                  {"op": "add_port", "name": "vdd", "direction": "inputOutput", "at": [1, 1]}])
    assert main([*project, "symbol", "BUF", "--provisional"]) == 0
    main([*project, "new", "TOP"])
    top = demo / "designs/TOP/circuit.json"
    assert apply_actions(top, demo / "../symbols", [{"op": "place", "name": "X1", "lib": "demo_vdraw", "cell": "BUF",
                                                     "at": [0, 0], "terms": {"vin": "a", "vout": "b", "vdd": "p"}}])["applied"]
    capsys.readouterr()
    return demo


def test_pins_added_or_deleted_in_the_schematic_follow_on_the_symbol(cell_and_parent: Path) -> None:
    demo = cell_and_parent
    path, symbols = demo / "designs/BUF/circuit.json", demo / "../symbols"
    cached = symbols / "demo_vdraw/BUF/symbol.json"
    before = {p["terminal"]: p["center"] for p in json.loads(cached.read_text())["geometry"]["pins"]}
    added = apply_actions(path, symbols, [{"op": "add_port", "name": "en", "direction": "input", "at": [0, -1]}])
    assert added["symbol"]["added"] == ["en"] and "pins added en" in " ".join(added["notes"])
    after = {p["terminal"]: p["center"] for p in json.loads(cached.read_text())["geometry"]["pins"]}
    assert "en" in after and all(after[n] == before[n] for n in before)  # existing pins did not move
    removed = apply_actions(path, symbols, [{"op": "delete", "port": "vdd"}])
    assert removed["symbol"]["removed"] == ["vdd"]
    parent = next(p for p in removed["symbol"]["parents"] if p["design"] == "TOP")
    assert parent["pins_no_longer_on_the_symbol"] == ["vdd"]  # the parent that still uses it is named
    final = {p["terminal"]: p["center"] for p in json.loads(cached.read_text())["geometry"]["pins"]}
    assert "vdd" not in final and final["vin"] == before["vin"] and final["vout"] == before["vout"]
