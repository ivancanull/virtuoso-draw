"""Scaffold a drawing task from a reference SPICE netlist.

Writes an empty circuit file and a place-action template: one `place` action
per device with its master, terminal-to-net map and parameters already filled
in, and `at` left null. Placement, orientation, ground symbols and wiring are
the drawer's job; `virtuoso_draw.grade` then checks the drawing against
the reference by graph isomorphism.
"""

from __future__ import annotations

import argparse
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
from typing import Any

from .devices import GENERIC, DeviceMap
from .spice import GROUND, parse_spice, subcircuits

SIZE_PARAMETERS = ("w", "l", "nf", "m", "we", "le", "ne", "nb", "nc")
_SUFFIX = {"f": -15, "p": -12, "n": -9, "u": -6, "m": -3, "k": 3, "K": 3, "meg": 6, "M": 6, "g": 9, "G": 9}


def stored_form(value: str, parameter: str) -> str:
    """Write values the way analogLib CDF callbacks store them (k as K; plain sub-1 voltages as m)."""
    if parameter == "r" and value.endswith("k"):
        return value[:-1] + "K"
    if parameter == "vdc":
        try:
            number = Decimal(value)
        except InvalidOperation:
            return value
        if 0 < abs(number) < 1:
            return f"{number * 1000:.1f}m"
    return value


def scaffold(text: str, library: str, cell: str, devices: DeviceMap | None = None,
             subckt: str | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Place actions for the top level, or for one subcircuit's body (its ports become pins).

    An X instance of another subcircuit in the same netlist becomes an instance of that cell in
    `library` (draw the subcircuit as a design of the same name first, and give it a symbol).
    """
    devices = devices or DeviceMap()
    cells = subcircuits(text)
    actions = []
    for device in parse_spice(text, subckt):
        mapped = devices.for_model(device.model) if device.model else None
        if mapped is None and device.kind == "subckt" and device.model in cells:
            ports = cells[device.model]
            actions.append({"op": "place", "name": device.name, "lib": library, "cell": device.model, "at": None,
                            "orientation": "R0", "terms": dict(zip(ports, device.nodes)), "params": {}})
            continue
        if mapped is None and device.kind in GENERIC:
            spec = devices.generic(device.kind)
            terms = dict(zip(spec.terminals, device.nodes))
            value = device.model if device.kind == "diode" else device.params.get("value") or device.params.get("dc")
            params = {spec.parameter: stored_form(value, spec.parameter)} if value and spec.parameter else {}
            if device.params.get("vref"):  # current-controlled sources name their controlling source
                params["vref"] = device.params["vref"]
        elif mapped is not None or device.kind in ("mos", "bjt"):
            spec = mapped
            if spec is None:
                raise ValueError(f"{device.name}: model {device.model!r} has no [devices.{device.model}] entry in vdraw.toml")
            if len(device.nodes) > len(spec.terminals):
                raise ValueError(f"{device.name}: {len(device.nodes)} nodes but {spec.master} maps {len(spec.terminals)} terminals")
            terms = dict(zip(spec.terminals, device.nodes))
            for terminal, net in spec.ties:  # terminals the netlist leaves out
                terms.setdefault(terminal, GROUND if net in ("0", "gnd", "gnd!") else net)
            # Sizes from the netlist, renamed and given units as the device map says (e.g. w=24 -> w=24u).
            params = {k: v for k, v in spec.cdf_params(device.params).items() if k in SIZE_PARAMETERS}
        else:
            raise ValueError(f"{device.name}: {device.kind} needs a master mapping before it can be drawn")
        actions.append({"op": "place", "name": device.name, "lib": spec.lib, "cell": spec.cell, "at": None,
                        "orientation": "R0", "terms": terms, "params": params})
    if any(GROUND in a["terms"].values() for a in actions):
        actions.append({"op": "place", "name": "G1", "lib": devices.ground.split("/")[0], "cell": "gnd", "at": None,
                        "orientation": "R0", "terms": {"gnd!": "gnd!"}, "params": {},
                        "comment": "add as many local ground symbols as the layout needs"})
    if subckt is not None:  # the subcircuit's ports become the cell's pins
        for port in cells[subckt]:
            actions.append({"op": "add_port", "name": port, "direction": "inputOutput", "at": None, "orientation": "R0"})
    circuit = {"library": library, "cell": cell, "view": "schematic", "instances": [], "ports": {},
               "routing": {"mode": "explicit", "wires": [], "labels": []}}
    return circuit, actions


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("--library", required=True)
    parser.add_argument("--cell", required=True)
    parser.add_argument("--out", type=Path, required=True, help="task directory")
    parser.add_argument("--project", type=Path, help="vdraw.toml with [devices] for PDK models")
    args = parser.parse_args()
    circuit_path, template_path = args.out / "circuit.json", args.out / "place_template.json"
    for path in (circuit_path, template_path):
        if path.exists():
            raise FileExistsError(f"refusing to overwrite {path}")
    circuit, actions = scaffold(args.reference.read_text(encoding="utf-8"), args.library, args.cell,
                                DeviceMap.from_file(args.project))
    args.out.mkdir(parents=True, exist_ok=True)
    circuit_path.write_text(json.dumps(circuit, indent=2) + "\n", encoding="utf-8")
    template_path.write_text(json.dumps(actions, indent=2) + "\n", encoding="utf-8")
    nets: dict[str, list[str]] = {}
    for action in actions:
        for terminal, net in action["terms"].items():
            nets.setdefault(net, []).append(f"{action['name']}.{terminal}")
    print(json.dumps({"circuit": str(circuit_path), "place_template": str(template_path),
                      "devices": len(actions), "nets": nets}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
