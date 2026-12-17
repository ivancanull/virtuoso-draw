"""Grade a drawing against a reference netlist by name-insensitive graph isomorphism.

Devices and nets form a bipartite graph. Device nodes carry their kind (and
model for transistors and subcircuits); edges carry the terminal role. Names
are ignored except ground, which is a fixed class. Interchangeable ends:
both ends of R, C, L; drain and source of a MOS. Source polarity, BJT pins
and subcircuit pin positions are kept distinct.
"""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
from typing import Any

import networkx as nx

from .devices import DeviceMap
from .spice import GROUND, Device, devices_from_canvas, parse_spectre, parse_spice

def _roles(device: Device) -> list[str]:
    """One role per node; roles beyond the known ones stay distinct (e.g. a fifth BJT pin, a resistor's body)."""
    if device.kind == "subckt" and device.pins:  # subcircuit pins are matched by name
        return [f"pin:{p}" for p in device.pins]
    known = {"resistor": ["end", "end"], "capacitor": ["end", "end"], "inductor": ["end", "end"],
             "vsource": ["plus", "minus"], "isource": ["plus", "minus"], "diode": ["anode", "cathode"],
             "vcvs": ["plus", "minus", "cplus", "cminus"], "vccs": ["plus", "minus", "cplus", "cminus"],
             "cccs": ["plus", "minus"], "ccvs": ["plus", "minus"], "switch": ["plus", "minus", "cplus", "cminus"],
             "mos": ["ds", "g", "ds", "b"], "bjt": ["c", "b", "e", "s"]}.get(device.kind, [])
    return [known[i] if i < len(known) else f"p{i}" for i in range(len(device.nodes))]


def to_graph(devices: list[Device]) -> nx.MultiGraph:
    graph = nx.MultiGraph()
    for device in devices:
        label = f"{device.kind}:{device.model}" if device.model else device.kind
        graph.add_node(("d", device.name), cls=label)
        for role, net in zip(_roles(device), device.nodes):
            graph.add_node(("n", net), cls="ground" if net == GROUND else "net")
            graph.add_edge(("d", device.name), ("n", net), role=role)
    for device in devices:  # a current-controlled source senses the current of a named voltage source
        control = device.params.get("vref") or device.params.get("probe")
        if device.kind in ("cccs", "ccvs") and control and ("d", control) in graph:
            graph.add_edge(("d", device.name), ("d", control), role="control")
    return graph


def _edge_match(a: dict, b: dict) -> bool:
    return Counter(e["role"] for e in a.values()) == Counter(e["role"] for e in b.values())


def grade(actual: list[Device], reference: list[Device]) -> dict[str, Any]:
    # A Spectre netlist names a diode by its model, like a subcircuit; take the reference's diode models.
    diode_models = {d.model for d in reference if d.kind == "diode"}
    for device in actual:
        if device.kind == "subckt" and device.model in diode_models:
            device.kind = "diode"
    # A PDK primitive (e.g. a T-line) has no subckt definition in an exported netlist, so its instances
    # carry no port names; its nodes are in CDF terminal order, which the reference declares.
    declared = {d.model: d.pins for d in reference if d.kind == "subckt" and d.pins}
    for device in actual:
        pins = declared.get(device.model)
        if device.kind == "subckt" and device.pins is None and pins and len(pins) == len(device.nodes):
            device.pins = list(pins)
    ga, gr = to_graph(actual), to_graph(reference)
    # The identity mapping is already a complete witness for a same-name redraw.
    exact = nx.utils.graphs_equal(ga, gr) or nx.is_isomorphic(
        ga, gr, node_match=lambda x, y: x["cls"] == y["cls"], edge_match=_edge_match)
    result: dict[str, Any] = {"verdict": "match" if exact else "mismatch",
                              "devices": {"actual": len(actual), "reference": len(reference)}}
    if not exact:
        kinds = lambda ds: Counter(f"{d.kind}:{d.model}" if d.model else d.kind for d in ds)
        ka, kr = kinds(actual), kinds(reference)
        result["device_kinds_missing"] = dict(kr - ka)
        result["device_kinds_extra"] = dict(ka - kr)
        degree = lambda g: Counter(sorted(g.degree(n) for n in g if n[0] == "n"))
        result["net_degree_histogram"] = {"actual": dict(degree(ga)), "reference": dict(degree(gr))}
        result["net_count"] = {"actual": sum(1 for n in ga if n[0] == "n"), "reference": sum(1 for n in gr if n[0] == "n")}
    return result


def read_spectre(path: Path, devices: DeviceMap, subckt: str | None = None) -> list[Device]:
    """Devices of an exported Spectre netlist, with PDK master names mapped to SPICE model names."""
    mos, bjt, rename = devices.spectre_kinds()
    found = parse_spectre(path.read_text(encoding="utf-8", errors="replace"), mos, bjt, subckt)
    for device in found:
        # An explicit PDK map can identify a cell netlisted as a Spectre primitive.
        model = device.model or (device.kind if device.kind in rename else None)
        device.model = rename.get(model, model)
    return devices.classify(found)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path, help="reference SPICE netlist")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--drawing", type=Path, help="drawing (circuit JSON)")
    source.add_argument("--spectre", type=Path, help="Virtuoso-exported Spectre netlist (input.scs)")
    parser.add_argument("--symbols", type=Path, help="symbol root (with --drawing)")
    parser.add_argument("--subckt", help="with --spectre: grade this subckt body instead of the top level")
    parser.add_argument("--project", type=Path, help="vdraw.toml with [devices] for PDK models")
    args = parser.parse_args()
    devices = DeviceMap.from_file(args.project)
    reference = devices.classify(parse_spice(args.reference.read_text(encoding="utf-8")))
    if args.drawing:
        from .edit import check

        circuit = json.loads(args.drawing.read_text(encoding="utf-8"))
        derived = check(circuit, args.symbols)
        actual = devices_from_canvas(circuit, derived["terminals"], devices.masters())
    else:
        actual = read_spectre(args.spectre, devices, args.subckt)
    result = grade(actual, reference)
    print(json.dumps(result, indent=2))
    return 0 if result["verdict"] == "match" else 1


if __name__ == "__main__":
    raise SystemExit(main())
