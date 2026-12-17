"""Symbols for cells of the design library: an editable spec, and geometry generated from it.

A cell's symbol is described by a small spec, kept next to its drawing in
`designs/CELL/symbol.json`:

    {"style": "block" | "amplifier",
     "label": "OTA",                      # text in the body (default: the cell name)
     "pins": {"inp": {"side": "left", "slot": 0}, "out": {"side": "right", "slot": 0}, ...},
     "min_slots": {"left": 2, ...}}       # optional: reserve room on a side

The geometry (what the editor draws and what Virtuoso gets) is generated from the
spec, so the two never disagree. Pins keep their side and slot when other pins are
added or removed; new pins take the next free slot on the side their name suggests.

Placement by name and direction: positive supplies on top, negative supplies and
grounds at the bottom, bias pins at the bottom, outputs on the right, everything
else on the left; differential pairs keep + before -, buses go in natural order.
A cell with a differential input pair is drawn as an amplifier triangle.
"""

from __future__ import annotations

import math
import re
from typing import Any

PITCH = 0.125          # pin-to-pin spacing (two grid steps)
STUB = 0.125           # lead from the body to the pin
CHAR = 0.0375          # width of one character of 0.0625-high text
PIN_HALF = 0.0234375
SIDES = ("left", "right", "top", "bottom")

POSITIVE = re.compile(r"^(a|d)?v(dd|cc|pp)\w*$|^vdd|^vcc|^pwr|^supply", re.I)
NEGATIVE = re.compile(r"^(a|d)?v(ss|ee)\w*$|^(a|d)?gnd\w*$|^vss|^vneg|^ground", re.I)
BIAS = re.compile(r"^(i|v)(bias|b\d*)\w*$|^bias\w*$|^iref\w*$", re.I)  # references (vref*) stay with the inputs
OUTPUT = re.compile(r"^(v?out|o|q|qb|qn|y|z)(\w*)$|_out$|^out", re.I)
CONTROL = re.compile(r"^(clk|clock|en|enb|rst|reset|sel|ctrl|bit|trim)\w*$", re.I)


def _natural(name: str) -> list[Any]:
    """Sort key: d2 before d10; a positive member (p, +) before its negative (n, -)."""
    stem = re.sub(r"(_?)(p|plus|pos)$", r"\1~0", name.lower())
    stem = re.sub(r"(_?)(n|minus|neg|b)$", r"\1~1", stem)
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", stem)]


def side_for(name: str, direction: str) -> str:
    if POSITIVE.search(name):
        return "top"
    if NEGATIVE.search(name) or BIAS.search(name):
        return "bottom"
    if direction == "output" or (direction == "inputOutput" and OUTPUT.search(name)):
        return "right"
    return "left"


def _differential_inputs(names: list[str]) -> bool:
    lower = {n.lower() for n in names}
    for n in lower:
        for p, q in (("p", "n"), ("plus", "minus"), ("pos", "neg")):
            if n.endswith(p) and n[: -len(p)] + q in lower and re.match(r"^v?in", n):
                return True
    return False


def auto_spec(cell: str, ports: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """A first spec from the pins: each pin on the side its name and direction suggest, in natural order."""
    by_side: dict[str, list[str]] = {s: [] for s in SIDES}
    for name, port in ports.items():
        by_side[side_for(name, port.get("direction", "inputOutput"))].append(name)
    # With nothing on the right (all pins inout, no output-like name), balance left and right.
    if not by_side["right"] and len(by_side["left"]) > 1:
        ordered = sorted(by_side["left"], key=_natural)
        half = (len(ordered) + 1) // 2
        by_side["left"], by_side["right"] = ordered[:half], ordered[half:]
    pins = {}
    for side, names in by_side.items():
        # Signals first, then control pins (clk, en, ...), each group in natural order.
        ordered = sorted(names, key=lambda n: (bool(CONTROL.search(n)), _natural(n)))
        for slot, name in enumerate(ordered):
            pins[name] = {"side": side, "slot": slot}
    style = "amplifier" if _differential_inputs(list(ports)) and len(by_side["right"]) <= 2 else "block"
    return {"style": style, "label": cell, "pins": pins}


def sync_spec(spec: dict[str, Any], ports: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], dict[str, list[str]]]:
    """Follow the schematic's pins: keep existing pins where they are, add new ones, drop removed ones."""
    pins = {n: dict(p) for n, p in spec.get("pins", {}).items() if n in ports}
    removed = sorted(set(spec.get("pins", {})) - set(ports))
    added = []
    for name in sorted(set(ports) - set(pins), key=_natural):
        side = side_for(name, ports[name].get("direction", "inputOutput"))
        used = {p["slot"] for p in pins.values() if p["side"] == side}
        slot = next(i for i in range(len(used) + 1) if i not in used)
        pins[name] = {"side": side, "slot": slot}
        added.append(name)
    return {**spec, "pins": pins}, {"added": added, "removed": removed}


def compact(spec: dict[str, Any]) -> dict[str, Any]:
    """Close the gaps left by removed pins (this moves pins; parents must follow)."""
    pins = {}
    for side in SIDES:
        members = sorted((n for n, p in spec["pins"].items() if p["side"] == side), key=lambda n: spec["pins"][n]["slot"])
        for slot, name in enumerate(members):
            pins[name] = {"side": side, "slot": slot}
    return {**spec, "pins": pins}


def apply_symbol_actions(spec: dict[str, Any], actions: list[dict[str, Any]]) -> dict[str, Any]:
    """Edit a spec: set_style, set_label, move_pin {pin, side, [slot]}, swap_pins {a, b}, reserve {side, slots}, compact."""
    spec = {**spec, "pins": {n: dict(p) for n, p in spec["pins"].items()}}
    for action in actions:
        op = action.get("op")
        if op == "set_style":
            if action["style"] not in ("block", "amplifier"):
                raise ValueError("style is block or amplifier")
            spec["style"] = action["style"]
        elif op == "set_label":
            spec["label"] = str(action["text"])
        elif op == "move_pin":
            name, side = action["pin"], action["side"]
            if name not in spec["pins"]:
                raise ValueError(f"no pin {name!r} (pins: {', '.join(spec['pins'])})")
            if side not in SIDES:
                raise ValueError(f"side is one of {', '.join(SIDES)}")
            used = {p["slot"] for n, p in spec["pins"].items() if p["side"] == side and n != name}
            slot = action.get("slot")
            if slot is None:
                slot = next(i for i in range(len(used) + 1) if i not in used)
            elif slot in used:  # make room: shift the pins at and after this slot
                for n, p in spec["pins"].items():
                    if p["side"] == side and n != name and p["slot"] >= slot:
                        p["slot"] += 1
            spec["pins"][name] = {"side": side, "slot": int(slot)}
        elif op == "swap_pins":
            a, b = action["a"], action["b"]
            spec["pins"][a], spec["pins"][b] = spec["pins"][b], spec["pins"][a]
        elif op == "reserve":
            spec.setdefault("min_slots", {})[action["side"]] = int(action["slots"])
        elif op == "compact":
            spec = compact(spec)
        else:
            raise ValueError(f"unknown symbol op {op!r}: set_style, set_label, move_pin, swap_pins, reserve, compact")
    return spec


# ------------------------------------------------------------------ geometry

def _up(value: float, step: float = PITCH) -> float:
    return math.ceil(value / step - 1e-9) * step


def _text_width(text: str) -> float:
    return len(text) * CHAR


def render(library: str, cell: str, spec: dict[str, Any], directions: dict[str, str]) -> dict[str, Any]:
    """Symbol geometry from a spec. The origin is left slot 0; left and right pins run down, top and bottom run right."""
    pins = spec["pins"]
    amplifier = spec.get("style") == "amplifier"
    names = {side: sorted((n for n, p in pins.items() if p["side"] == side), key=lambda n: pins[n]["slot"]) for side in SIDES}
    slots = {side: max([pins[n]["slot"] + 1 for n in names[side]] + [spec.get("min_slots", {}).get(side, 0)]) for side in SIDES}
    label = spec.get("label", cell)
    widest = lambda side: max([_text_width(n) for n in names[side]] + [0.0])
    shapes: list[dict[str, Any]] = []
    labels: list[dict[str, Any]] = []
    out_pins: list[dict[str, Any]] = []

    def text(value: str, xy: list[float], justify: str, layer: str = "pin", purpose: str = "drawing") -> None:
        labels.append({"text": value, "label_type": "normalLabel", "layer": layer, "purpose": purpose, "xy": xy,
                       "height": 0.0625, "justify": justify, "orientation": "R0"})

    def pin(name: str, at: list[float], edge: list[float]) -> None:
        x, y = at
        shapes.append({"type": "line", "layer": "device", "purpose": "drawing", "points": [[x, y], edge]})
        box = [[x - PIN_HALF, y - PIN_HALF], [x + PIN_HALF, y + PIN_HALF]]
        shapes.append({"type": "rect", "layer": "pin", "purpose": "drawing", "bbox": box})
        out_pins.append({"terminal": name, "center": [x, y], "direction": directions.get(name, "inputOutput"),
                         "bbox": box, "pin_count": 1})

    if amplifier:
        pitch, stub = 2 * PITCH, 2 * PITCH
        rows = max(slots["left"], 2)
        x0 = stub
        y1, y0 = pitch, -(rows - 1) * pitch - pitch                # back edge, a pitch beyond the outer inputs
        yc = _snap((y0 + y1) / 2)
        across = max(slots["top"], slots["bottom"])
        width = max(_up((y1 - y0) * 1.15, PITCH), _up((across + 1) * pitch / 0.6, PITCH), _up(_text_width(label) / 0.5, PITCH))
        x1 = x0 + width
        shapes.append({"type": "polygon", "layer": "device", "purpose": "drawing", "points": [[x0, y1], [x0, y0], [x1, yc]]})
        for name in names["left"]:
            y = -pins[name]["slot"] * pitch
            pin(name, [0.0, y], [x0, y])
            text(name, [-0.0625, y], "centerRight")
            sign = "+" if re.search(r"(p|plus|pos)$", name, re.I) else "-" if re.search(r"(n|minus|neg)$", name, re.I) else ""
            if sign:
                text(sign, [x0 + 0.0625, y], "centerLeft", "device")
        outs = names["right"]
        for i, name in enumerate(outs):
            y = yc if len(outs) == 1 else _snap(yc + (len(outs) - 1) * pitch / 2 - i * pitch)
            edge_x = x1 - (x1 - x0) * abs(y - yc) / ((y1 - y0) / 2)
            pin(name, [x1 + stub, y], [edge_x, y])
            text(name, [x1 + 0.0625, y + 0.03125], "lowerLeft")
        for side in ("top", "bottom"):
            for i, name in enumerate(names[side]):
                x = min(x0 + (pins[name]["slot"] + 1) * pitch, x0 + (x1 - x0) * 0.6)
                frac = (x - x0) / (x1 - x0)
                edge = y1 - frac * (y1 - yc) if side == "top" else y0 + frac * (yc - y0)
                pin_y = _snap(y1 + stub) if side == "top" else _snap(y0 - stub)
                pin(name, [x, pin_y], [x, edge])
                left_of_lead = len(names[side]) > 1 and i < len(names[side]) / 2  # neighbours name away from each other
                text(name, [x - 0.0625 if left_of_lead else x + 0.0625, (edge + pin_y) / 2],
                     "centerRight" if left_of_lead else "centerLeft")
        text(label, [x0 + (x1 - x0) * 0.38, yc], "centerCenter", "device", "label")
        name_at = [x0, _snap(y1 + stub) + 0.09375]
    else:
        pitch, stub = PITCH, PITCH
        rows = max(slots["left"], slots["right"], 1)
        top_room = PITCH if names["top"] else 0.0
        bottom_room = PITCH if names["bottom"] else 0.0
        y1 = PITCH + top_room
        y0 = -(rows - 1) * pitch - PITCH - bottom_room
        across = max(slots["top"], slots["bottom"])
        tb_pitch = max(PITCH, _up(max(widest("top"), widest("bottom")) + 0.0625))  # names must not touch
        width = max(_up(widest("left") + widest("right") + _text_width(label) + 0.25), _up((across + 1) * tb_pitch), 0.5)
        x0, x1 = stub, stub + width
        shapes.append({"type": "rect", "layer": "device", "purpose": "drawing", "bbox": [[x0, y0], [x1, y1]]})
        for name in names["left"]:
            y = -pins[name]["slot"] * pitch
            pin(name, [0.0, y], [x0, y])
            text(name, [x0 + 0.03125, y], "centerLeft")
        for name in names["right"]:
            y = -pins[name]["slot"] * pitch
            pin(name, [x1 + stub, y], [x1, y])
            text(name, [x1 - 0.03125, y], "centerRight")
        for side in ("top", "bottom"):
            for name in names[side]:
                x = x0 + (pins[name]["slot"] + 1) * tb_pitch
                edge = y1 if side == "top" else y0
                pin_y = y1 + stub if side == "top" else y0 - stub
                pin(name, [x, pin_y], [x, edge])
                text(name, [x, edge - 0.03125] if side == "top" else [x, edge + 0.03125],
                     "upperCenter" if side == "top" else "lowerCenter")
        text(label, [(x0 + x1) / 2, (y0 + y1) / 2], "centerCenter", "device", "label")
        name_at = [x0, y1 + (stub if names["top"] else 0.0) + 0.0625]
    labels.append({"text": "cdsName()", "label_type": "ILLabel", "layer": "annotate", "purpose": "drawing7",
                   "xy": name_at, "height": 0.0625, "justify": "lowerLeft", "orientation": "R0"})
    xs = [p["center"][0] for p in out_pins] + [x0, x1]
    ys = [p["center"][1] for p in out_pins] + [y0, y1]
    box = [[min(xs) - PIN_HALF, min(ys) - PIN_HALF], [max(xs) + PIN_HALF, max(ys) + PIN_HALF]]
    shapes.append({"type": "rect", "layer": "instance", "purpose": "drawing", "bbox": box})
    text_left = min([box[0][0]] + [l["xy"][0] - _text_width(l["text"]) for l in labels if l["justify"] == "centerRight"])
    geometry = {"bbox": [[text_left - 0.05, box[0][1] - 0.1], [box[1][0] + 0.3, box[1][1] + 0.2]], "labels": labels,
                "pins": out_pins, "shapes": shapes, "text_displays": []}
    return {"geometry": geometry, "source": {"library": library, "cell": cell, "view": "symbol"}, "provisional": True,
            "spec": spec}


def _snap(v: float, step: float = 0.0625) -> float:
    return round(v / step) * step


def cell_symbol(library: str, cell: str, ports: dict[str, dict[str, Any]], spec: dict[str, Any] | None = None) -> dict[str, Any]:
    spec = spec or auto_spec(cell, ports)
    return render(library, cell, spec, {n: p.get("direction", "inputOutput") for n, p in ports.items()})


# ------------------------------------------------------------------ files

import json  # noqa: E402
from pathlib import Path  # noqa: E402


def spec_path(circuit_path: Path) -> Path:
    return circuit_path.parent / "symbol.json"


def load_spec(circuit_path: Path) -> dict[str, Any] | None:
    path = spec_path(circuit_path)
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def save_spec(circuit_path: Path, spec: dict[str, Any]) -> None:
    spec_path(circuit_path).write_text(json.dumps(spec, indent=2) + "\n", encoding="utf-8")


def cache_path(symbol_root: Path, library: str, cell: str) -> Path:
    return symbol_root / library / cell / "symbol.json"


def refresh(circuit_path: Path, symbol_root: Path, spec: dict[str, Any] | None = None, create: bool = False,
            style: str | None = None) -> dict[str, Any]:
    """Bring a cell's symbol in line with its pins (and an edited spec), and store the geometry.

    The geometry goes to the symbol cache when the cached symbol is a vdraw one (provisional). If Virtuoso
    already holds the cell's symbol, the new geometry is kept as `symbol.pending.json` beside the drawing
    until `vdraw symbol CELL --replace` puts it in Virtuoso, so the editor never shows pins Virtuoso lacks.
    """
    circuit = json.loads(circuit_path.read_text(encoding="utf-8"))
    ports = circuit.get("ports", {})
    library, cell = circuit["library"], circuit["cell"]
    spec = spec or load_spec(circuit_path)
    changes: dict[str, list[str]] = {"added": [], "removed": []}
    if spec is None:
        if not create:
            return {"symbol": "none"}
        spec = auto_spec(cell, ports)
        changes["added"] = sorted(ports)
    else:
        spec, changes = sync_spec(spec, ports)
    if style:
        spec = apply_symbol_actions(spec, [{"op": "set_style", "style": style}])
    save_spec(circuit_path, spec)
    geometry = cell_symbol(library, cell, ports, spec)
    cached = cache_path(symbol_root, library, cell)
    in_virtuoso = cached.is_file() and not json.loads(cached.read_text(encoding="utf-8")).get("provisional")
    report: dict[str, Any] = {"spec": str(spec_path(circuit_path)), "style": spec["style"], **changes}
    pending = circuit_path.parent / "symbol.pending.json"
    if in_virtuoso:
        current = json.loads(cached.read_text(encoding="utf-8"))["geometry"]["pins"]
        same = ({(p["terminal"], tuple(round(v, 6) for v in p["center"])) for p in current}
                == {(p["terminal"], tuple(p["center"])) for p in geometry["geometry"]["pins"]})
        if same:
            pending.unlink(missing_ok=True)
            report["symbol"] = "unchanged in Virtuoso"
        else:
            pending.write_text(json.dumps(geometry, indent=2) + "\n", encoding="utf-8")
            report["symbol"] = "pending"
            report["next"] = f"vdraw symbol {cell} --replace (Virtuoso still has the old pins)"
    else:
        cached.parent.mkdir(parents=True, exist_ok=True)
        cached.write_text(json.dumps(geometry, indent=2) + "\n", encoding="utf-8")
        report["symbol"] = "provisional"
    report["parents"] = parents(circuit_path.parent.parent, library, cell, symbol_root, set(ports))
    return report


def parents(designs: Path, library: str, cell: str, symbol_root: Path, pins: set[str]) -> list[dict[str, Any]]:
    """Designs that place this cell, and whether their drawing still checks against its pins."""
    from .edit import check

    found = []
    for path in sorted(designs.glob("*/circuit.json")):
        if path.parent.name == cell:
            continue
        circuit = json.loads(path.read_text(encoding="utf-8"))
        uses = [i for i in circuit["instances"] if i["lib"] == library and i["cell"] == cell]
        if not uses:
            continue
        stale = sorted({t for i in uses for t in i.get("terms", {}) if t not in pins})
        try:
            status = check(circuit, symbol_root)["comparison"]["status"]
        except Exception as error:  # e.g. a wire still ends at a removed pin
            status = f"error: {type(error).__name__}: {error}"
        found.append({"design": path.parent.name, "instances": [i["name"] for i in uses], "check": status,
                      **({"pins_no_longer_on_the_symbol": stale} if stale else {})})
    return found
