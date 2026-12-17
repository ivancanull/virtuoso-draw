"""Turn a drawing into a build plan: placed parts, pins, exact wire segments and labels.

Every wire point is resolved to an exact on-grid coordinate (pin references use
the exported symbol geometry, which matches Virtuoso exactly). Every label is
bound to the wire segment it sits on. A net that the drawing does not name is
given one label carrying its declared name, because Virtuoso names nets only
from labels and pins. The plan is refused while the vdraw check fails.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

from .edit import check
from .geometry import load_symbols
from .model import GRID, anchor_map, resolve_wires, snap


def _on(p: list[float], a: list[float], b: list[float]) -> bool:
    if abs((b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])) > 1e-6:
        return False
    return min(a[0], b[0]) - 1e-6 <= p[0] <= max(a[0], b[0]) + 1e-6 and min(a[1], b[1]) - 1e-6 <= p[1] <= max(a[1], b[1]) + 1e-6


def _label_spot(a: list[float], b: list[float]) -> list[float]:
    """An on-grid point inside a segment, near its middle."""
    if abs(a[0] - b[0]) < 1e-9:
        return [a[0], snap((a[1] + b[1]) / 2)]
    return [snap((a[0] + b[0]) / 2), a[1]]


def build_plan(circuit: dict[str, Any], symbol_root: Path, library: str, cell: str) -> dict[str, Any]:
    """Backend-neutral build plan: placed parts, pins, exact wire segments and labels bound to them."""
    derived = check(circuit, symbol_root)
    errors = [i for i in derived["issues"] if i["severity"] == "error"]
    if derived["comparison"]["status"] != "pass" or errors:
        raise ValueError(f"vdraw check fails; fix it first: comparison {derived['comparison']['status']}, "
                         f"errors {[e['kind'] for e in errors]}")
    symbols = load_symbols(symbol_root, circuit["instances"], circuit.get("ports"))
    anchors = anchor_map(circuit, symbols)
    wires, _ = resolve_wires(circuit, anchors)
    out_wires = []
    for wire in wires:
        points = [[round(p[0], 6), round(p[1], 6)] for p in wire["points"]]
        for p in points:
            if abs(p[0] / GRID - round(p[0] / GRID)) > 1e-6 or abs(p[1] / GRID - round(p[1] / GRID)) > 1e-6:
                # Imported OA symbols may have an off-grid terminal center. Preserve
                # that exact contact; never round it away from the saved pin.
                if not any(abs(p[0]-a[0]) < 1e-6 and abs(p[1]-a[1]) < 1e-6 for a in anchors.values()):
                    raise ValueError(f"wire {wire.get('id')} point {p} is off grid")
        out_wires.append({"points": points, **({"net": wire["net"]} if wire.get("net") else {})})

    labels = []
    for label in circuit.get("routing", {}).get("labels", []):
        spot = next(((w, s) for w, wire in enumerate(out_wires)
                     for s, (a, b) in enumerate(zip(wire["points"], wire["points"][1:])) if _on(label["xy"], a, b)), None)
        if spot is None:
            raise ValueError(f"label {label.get('id')} ({label['net']}) is not on a wire; move it onto one")
        labels.append({"net": label["net"], "xy": label["xy"], "wire": spot[0], "segment": spot[1],
                       "height": label.get("height", 0.0625)})

    # Name every drawn net with its declared name (Virtuoso names nets only from labels and pins).
    declared = {f"{i['name']}.{t}": n for i in circuit["instances"] for t, n in i.get("terms", {}).items()}
    named = {l["net"] for l in labels}
    added = []
    for net, members in derived["nets"].items():
        names = {declared[m] for m in members if m in declared}
        if len(names) != 1:
            continue
        name = names.pop()
        if name in named or name in circuit.get("ports", {}) or name.endswith("!") and net == name:
            continue
        indices = [w for w, n in enumerate(derived["wire_nets"]) if n == net]
        if not indices:
            raise ValueError(f"net {name} has no wire to carry its name; draw a wire or a labelled stub")
        w = indices[0]
        pts = out_wires[w]["points"]
        s = max(range(len(pts) - 1), key=lambda k: abs(pts[k][0] - pts[k + 1][0]) + abs(pts[k][1] - pts[k + 1][1]))
        labels.append({"net": name, "xy": _label_spot(pts[s], pts[s + 1]), "wire": w, "segment": s, "height": 0.0625})
        named.add(name)
        added.append(name)

    instances = [{"name": inst["name"], "lib": inst["lib"], "cell": inst["cell"], "view": inst.get("view", "symbol"),
                  "terms": dict(inst["terms"]), "params": dict(inst.get("params", {})),
                  "placement": {"xy": [float(v) for v in inst["placement"]["xy"]],
                                "orientation": inst["placement"]["orientation"]}}
                 for inst in circuit["instances"]]
    text = json.dumps(circuit, sort_keys=True).encode()
    return {
        "format": "virtuoso-draw-build/1",
        "library": library,
        "cell": cell,
        "view": circuit.get("view", "schematic"),
        "instances": instances,
        "ports": {name: {"net": port.get("net", name), "direction": port.get("direction", "inputOutput"),
                         "placement": {"xy": [float(v) for v in port["placement"]["xy"]],
                                       "orientation": port["placement"]["orientation"]}}
                  for name, port in circuit.get("ports", {}).items()},
        "wires": out_wires,
        "labels": labels,
        "provenance": {
            "source": "virtuoso-draw",
            "circuit_sha256": hashlib.sha256(text).hexdigest(),
            "symbols": {key: hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
                        for key, value in symbols.items()},
            "labels_added_for_unnamed_nets": added,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("circuit", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--symbols", type=Path, required=True)
    parser.add_argument("--library", required=True)
    parser.add_argument("--cell", required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(f"refusing to overwrite {args.output}")
    circuit = json.loads(args.circuit.read_text(encoding="utf-8"))
    manifest = build_plan(circuit, args.symbols, args.library, args.cell)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": "exported", "output": str(args.output),
                      "wires": len(manifest["wires"]), "labels": len(manifest["labels"]),
                      "labels_added": manifest["provenance"]["labels_added_for_unnamed_nets"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
