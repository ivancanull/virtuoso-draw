"""Turn a schematic read from Virtuoso (bridge_worker read-schematic) into a drawing.

The drawing is kept as it is: instance positions and orientations, every wire's
points, net labels and top-level pins. Wire ends are plain coordinates; the
drawing's connectivity is derived from geometry, exactly as Virtuoso did.
"""

from __future__ import annotations

from typing import Any

from .model import GRID, PORT_MASTERS

LABEL_HEIGHT = 0.0625
PIN_DIRECTIONS = {master: direction for direction, master in PORT_MASTERS.items()}


def _xy(point: list[float]) -> list[float]:
    return [round(float(v) / GRID) * GRID for v in point]


def _points(wire: dict[str, Any]) -> list[list[float]]:
    return [_xy(p) for p in wire["points"]]


def _nearest_on(point: list[float], wires: list[list[list[float]]]) -> list[float] | None:
    """Nearest grid point on any of the wires (axis-aligned segments with grid ends)."""
    best, spot = None, None
    for points in wires:
        for (ax, ay), (bx, by) in zip(points, points[1:]):
            x = min(max(point[0], min(ax, bx)), max(ax, bx))
            y = min(max(point[1], min(ay, by)), max(ay, by))
            distance = (x - point[0]) ** 2 + (y - point[1]) ** 2
            if best is None or distance < best:
                best, spot = distance, _xy([x, y])
    return spot


def to_circuit(data: dict[str, Any], library: str, cell: str) -> tuple[dict[str, Any], list[str]]:
    """Return (circuit, notes). Notes list what was not carried over."""
    notes: list[str] = []
    instances = []
    for name, inst in sorted(data["instances"].items()):
        instances.append({
            "name": name, "lib": inst["lib"], "cell": inst["cell"], "view": inst.get("view", "symbol"),
            "terms": dict(sorted(inst["terms"].items())),
            "params": dict(sorted(data.get("params", {}).get(name, {}).items())),
            "placement": {"xy": _xy(inst["xy"]), "orientation": inst["orientation"]},
        })
    ports: dict[str, Any] = {}
    for pin in data.get("pins", []):
        direction = pin["direction"] if pin["direction"] in PORT_MASTERS else PIN_DIRECTIONS.get(pin["cell"])
        if direction is None:
            notes.append(f"pin {pin['name']}: direction {pin['direction']!r} kept as inputOutput")
            direction = "inputOutput"
        if pin["name"] in ports:
            notes.append(f"pin {pin['name']}: extra pin figure skipped")
            continue
        ports[pin["name"]] = {"net": pin["name"], "direction": direction,
                              "placement": {"xy": _xy(pin["xy"]), "orientation": pin["orientation"]}}
    wires = []
    for n, wire in enumerate(data.get("wires", []), 1):
        points = _points(wire)
        if len(points) >= 2:
            wires.append({"id": f"w{n}", "points": points})
    labels, moved = [], 0
    for n, label in enumerate(data.get("labels", []), 1):
        if label["text"] != label["net"]:
            notes.append(f"label {label['text']!r} on net {label['net']!r} kept with the net name")
        # Virtuoso draws a wire's label beside the wire; the drawing keeps it on the wire it names.
        spot = _nearest_on(label["xy"], [_points(w) for w in data.get("wires", []) if w["net"] == label["net"]])
        if spot is None:
            notes.append(f"label {label['net']!r} has no wire of its net; kept where it was")
            spot = _xy(label["xy"])
        moved += spot != _xy(label["xy"])
        labels.append({"id": f"l{n}", "net": label["net"], "xy": spot, "height": LABEL_HEIGHT})
    if moved:
        notes.append(f"{moved} label(s) moved onto the wire they name")
    circuit = {"library": library, "cell": cell, "view": "schematic", "instances": instances, "ports": ports,
               "routing": {"mode": "explicit", "wires": wires, "labels": labels},
               "provenance": {"imported_from": f"{data['library']}/{data['cell']}/schematic"}}
    return circuit, notes
