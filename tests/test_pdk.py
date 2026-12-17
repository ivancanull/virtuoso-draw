from __future__ import annotations

import json
from pathlib import Path

from virtuoso_draw.devices import DeviceMap
from virtuoso_draw.pdk import catalog_devices, check_devices, infer


def test_infer_kinds_and_orders() -> None:
    assert infer("P", "nfet", ["d", "g", "s", "b"])[0]["terminals"] == ["d", "g", "s", "b"]
    assert infer("P", "npnx", ["c", "b", "e", "sx"])[0] == {"master": "P/npnx", "kind": "bjt", "terminals": ["c", "b", "e", "sx"]}
    assert infer("P", "npn3", ["c", "b", "e"])[0]["terminals"] == ["c", "b", "e"]
    assert infer("P", "npnt", ["c", "b", "e", "s", "t"]) == (None, "extra pins ['t'] need a hand-written map")
    assert infer("P", "npncc", ["c", "b<0:1>", "e<0:1>", "s"])[1] == "bus pins"
    assert infer("analogLib", "res", ["PLUS", "MINUS"])[0] is None


def test_both_catalog_layouts(tmp_path: Path) -> None:
    a = tmp_path / "a.json"
    a.write_text(json.dumps({"devices": {"fets": [{"cell": "nfet", "library": "X", "symbol": {"terminals": [
        {"name": "d"}, {"name": "g"}, {"name": "s"}, {"name": "b"}]}}]}}))
    b = tmp_path / "b.json"
    b.write_text(json.dumps({"devices": {"Y/npnx": {"terminals": ["c", "b", "e", "sx"]}}}))
    assert catalog_devices(a) == [("X", "nfet", ["d", "g", "s", "b"])]
    assert catalog_devices(b) == [("Y", "npnx", ["c", "b", "e", "sx"])]


def test_check_devices_against_symbols(tmp_path: Path) -> None:
    devices = DeviceMap.from_config({"devices": {"nfet": {"master": "X/nfet", "kind": "mos", "terminals": ["d", "g", "s", "b"]},
                                                 "pfet": {"master": "X/pfet", "kind": "mos", "terminals": ["d", "g", "s", "b"]}}})
    (tmp_path / "X/nfet").mkdir(parents=True)
    (tmp_path / "X/nfet/symbol.json").write_text(json.dumps({"geometry": {"pins": [
        {"terminal": t} for t in ("d", "g", "s", "B")]}}))
    rows = {r["model"]: r for r in check_devices(devices, tmp_path)}
    assert rows["pfet"]["status"] == "symbol not exported"
    assert rows["nfet"]["status"] == "mismatch" and rows["nfet"]["missing_on_symbol"] == ["b"]
