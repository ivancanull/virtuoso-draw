"""Layouts as data: read, check offline, turn into a build plan, compare a build's readback.

The format is in docs/layout-format.md. The tool grows case by case; a section
this module cannot build yet is refused by the check, never skipped.
"""

from __future__ import annotations

from collections import Counter
import hashlib
import json
from pathlib import Path
import re
from typing import Any

FORMAT = "virtuoso-draw-layout/1"
PLAN_FORMAT = "virtuoso-draw-layout-build/1"
SECTIONS = ("rects", "paths", "vias", "polygons")
SUPPORTED = {"rects", "paths", "vias", "polygons"}  # grows with each verified case (docs/layout-format.md, Status)
_NAME = re.compile(r"^[A-Za-z0-9_.]+$")
PIN_DIRECTIONS = ("input", "output", "inputOutput")
JUSTIFY = ("upperLeft", "upperCenter", "upperRight", "centerLeft", "centerCenter", "centerRight",
           "lowerLeft", "lowerCenter", "lowerRight")
PIN_LABEL_HEIGHT = 0.1  # um; the port name as text on the label purpose, which LVS reads as the port
PATH_STYLES = ("truncate", "extend")  # path ends: flush with the end point, or extended by half the width


def load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def load_tech(path: Path | None) -> dict[str, Any] | None:
    """The technology cache `vdraw layout setup` writes (grid, layers, via definitions), or None.

    Device layouts (PCell geometry and pins, from Codify's layout inventory) are read from `devices/` next to it.
    """
    if not (path and path.is_file()):
        return None
    tech = json.loads(path.read_text(encoding="utf-8"))
    # Every inventory folder next to it (devices/, devices_<set>/ ...): captures of extra parameter sets.
    tech["devices_dirs"] = [str(d) for d in sorted(path.parent.glob("devices*")) if d.is_dir()]
    return tech


# Cadence orientations: (x, y) -> (a x + b y, c x + d y)
ORIENTATIONS = {"R0": (1, 0, 0, 1), "R90": (0, -1, 1, 0), "R180": (-1, 0, 0, -1), "R270": (0, 1, -1, 0),
                "MY": (-1, 0, 0, 1), "MX": (1, 0, 0, -1), "MXR90": (0, 1, 1, 0), "MYR90": (0, -1, -1, 0)}
_DEVICE_CACHE: dict[str, Any] = {}


def _place(point: list[float], xy: list[float], orientation: str) -> list[float]:
    a, b, c, d = ORIENTATIONS[orientation]
    return [round(a * point[0] + b * point[1] + xy[0], 9), round(c * point[0] + d * point[1] + xy[1], 9)]


def _place_box(box: list[list[float]], xy: list[float], orientation: str) -> list[list[float]]:
    (x0, y0), (x1, y1) = box
    corners = [_place(p, xy, orientation) for p in ([x0, y0], [x1, y1])]
    return [[min(c[0] for c in corners), min(c[1] for c in corners)], [max(c[0] for c in corners), max(c[1] for c in corners)]]


def _inventory_file(path: Path) -> dict[str, Any] | None:
    stamp = path.stat().st_mtime if path.is_file() else None
    if str(path) not in _DEVICE_CACHE or _DEVICE_CACHE[str(path)][0] != stamp:
        _DEVICE_CACHE[str(path)] = (stamp, json.loads(path.read_text(encoding="utf-8")) if stamp else None)
    return _DEVICE_CACHE[str(path)][1]


def device_inventory(tech: dict[str, Any] | None, lib: str, cell: str, view: str | None = None) -> dict[str, Any] | None:
    """A device's layout inventory (Codify capture_layout_inventory), merged over every inventory folder.

    With `view`, records captured from that saved view (`source.view`, e.g. a project cell's layout_v2) are
    used alone when any exist: one cell can have several layout views with different footprints."""
    folders = (tech or {}).get("devices_dirs") or ([tech["devices_dir"]] if (tech or {}).get("devices_dir") else [])
    records = [r for r in (_inventory_file(Path(d) / f"{cell}.json") for d in folders)
               if r and r.get("source", {}).get("library") == lib]
    if view and any(r.get("source", {}).get("view") == view for r in records):
        records = [r for r in records if r.get("source", {}).get("view") == view]
    if not records:
        return None
    merged = dict(records[0])
    merged["evaluations"] = [e for r in records for e in r.get("evaluations", [])]
    if any(r.get("status") == "evaluated" for r in records):
        merged["status"] = "evaluated"
    return merged


def _same_value(a: Any, b: Any) -> bool:
    """CDF values written differently but equal: "440n" == "0.44u" == 4.4e-07."""
    def number(v: Any) -> float | None:
        text = str(v).strip()
        scale = {"f": 1e-15, "p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3, "k": 1e3, "M": 1e6, "G": 1e9}
        try:
            return float(text[:-1]) * scale[text[-1]] if text and text[-1] in scale else float(text)
        except ValueError:
            return None
    x, y = number(a), number(b)
    return str(a) == str(b) if x is None or y is None else abs(x - y) <= 1e-9 * max(abs(x), abs(y), 1e-30)


def device_evaluation(inventory: dict[str, Any], params: dict[str, Any]) -> dict[str, Any] | None:
    """The inventory evaluation drawn with these parameters (defaults for any not given), or None."""
    for evaluation in inventory.get("evaluations", []):
        if evaluation.get("status") != "evaluated":
            continue
        values = {p["name"]: p.get("value") for p in evaluation.get("parameters", [])}
        if all(name in values and _same_value(values[name], value) for name, value in params.items()):
            return evaluation
    return None


_FLAT_CACHE: dict[Any, dict[str, Any]] = {}
MAX_DEPTH = 8


def layout_evaluation(data: dict[str, Any], tech: dict[str, Any] | None, resolve: Any = None,
                      depth: int = 0) -> dict[str, Any] | None:
    """A vdraw layout flattened into the inventory evaluation form (bbox, layers, terminals), in its own coordinates.

    Its rects, paths, polygons, vias and pins are drawn as written; its instances are placed recursively through
    `instance_geometry`, so a module drawn from vdraw data shows exactly what that data says."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    add = lambda layer, purpose, shape: groups.setdefault((str(layer), str(purpose or "drawing")), []).append(shape)
    routing = data.get("routing", {})
    for rect in routing.get("rects", []):
        box = _box(rect.get("box"))
        if box is not None:
            add(rect.get("layer"), rect.get("purpose"), {"box": _normal_box(box)})
    for path in routing.get("paths", []):
        try:
            pts = [[float(x), float(y)] for x, y in path["points"]]
            for box in path_boxes(pts, float(path["width"]), path.get("end", "truncate")):
                add(path.get("layer"), path.get("purpose"), {"box": box})
        except (KeyError, TypeError, ValueError):
            continue
    for poly in routing.get("polygons", []):
        if poly.get("points"):
            add(poly.get("layer"), poly.get("purpose"), {"kind": "polygon", "points": poly["points"]})
    for via in routing.get("vias", []):
        try:
            shape = via_geometry(via, tech) if tech else None
        except (KeyError, TypeError, ValueError, IndexError):
            shape = None
        if shape:
            for metal in shape["layers"]:
                add(metal["layer"], "drawing", {"box": metal["box"]})
            for cut in shape.get("cuts", []):
                add(shape.get("cut_layer"), "drawing", {"box": cut})
    if depth < MAX_DEPTH:
        for inst in data.get("instances", []):
            placed = instance_geometry(inst, tech, resolve, depth + 1)
            for group in (placed or {}).get("layers", []):
                for shape in group["shapes"]:
                    add(group["layer"], group["purpose"], shape)
    terminals: dict[str, list[dict[str, Any]]] = {}
    for pin in data.get("pins", []):
        box = _box(pin.get("box"))
        if box is not None and pin.get("net"):
            terminals.setdefault(pin["net"], []).append({"layer": pin.get("layer"), "purpose": "pin", "box": _normal_box(box)})
            add(pin.get("layer"), "pin", {"box": _normal_box(box)})
    points = [p for shapes in groups.values() for s in shapes for p in (s["box"] if "box" in s else s["points"])]
    if not points:
        return None
    bbox = [[min(p[0] for p in points), min(p[1] for p in points)], [max(p[0] for p in points), max(p[1] for p in points)]]
    return {"bbox": bbox, "layers": [{"layer": l, "purpose": p, "shapes": s} for (l, p), s in groups.items()],
            "terminals": [{"name": n, "pins": pins} for n, pins in terminals.items()], "parameters": []}


def instance_geometry(instance: dict[str, Any], tech: dict[str, Any] | None, resolve: Any = None,
                      depth: int = 0) -> dict[str, Any] | None:
    """A placed instance in layout coordinates: box, shapes per layer-purpose, and pin figures per terminal.

    `resolve(lib, cell, view)` may return `(key, layout)`: vdraw data that is exactly that master view, drawn from its
    own shapes (a project module). Otherwise the master is a PCell drawn from the device layout inventory."""
    lib, cell, view = (instance.get("master", "") + "//").split("/")[:3]
    found = resolve(lib, cell, view) if resolve else None
    if found is not None:
        key, data = found
        if key not in _FLAT_CACHE:
            _FLAT_CACHE[key] = layout_evaluation(data, tech, resolve, depth)
        evaluation = _FLAT_CACHE[key]
    else:
        inventory = device_inventory(tech, lib, cell, view)
        evaluation = device_evaluation(inventory, instance.get("params", {})) if inventory else None
    if evaluation is None:
        return None
    x0, y0 = float(instance["placement"]["xy"][0]), float(instance["placement"]["xy"][1])
    orient = instance["placement"].get("orientation", "R0")
    array = instance.get("array") or {"rows": 1, "cols": 1, "pitch": [0, 0]}
    origins = [[round(x0 + c * float(array["pitch"][0]), 9), round(y0 + r * float(array["pitch"][1]), 9)]
               for r in range(int(array["rows"])) for c in range(int(array["cols"]))]
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    pins, boxes = [], []
    terms = instance.get("terms", {})
    for xy in origins:  # an array repeats the element; each element sits at its own origin, same orientation
        for group in evaluation.get("layers", []):
            for shape in group.get("shapes", []):
                if "box" in shape:
                    groups.setdefault((group["layer"], group["purpose"]), []).append({"box": _place_box(shape["box"], xy, orient)})
                elif shape.get("kind") in ("polygon",) and shape.get("points"):
                    groups.setdefault((group["layer"], group["purpose"]), []).append(
                        {"points": [_place(q, xy, orient) for q in shape["points"]]})
        pins += [{"terminal": t["name"], "net": terms.get(t["name"]), "index": i, "layer": pin["layer"],
                  "purpose": pin["purpose"], "box": _place_box(pin["box"], xy, orient)}
                 for t in evaluation.get("terminals", []) for i, pin in enumerate(t.get("pins", [])) if pin.get("box")]
        boxes.append(_place_box(evaluation["bbox"], xy, orient))
    layers = [{"layer": l, "purpose": p, "shapes": shapes} for (l, p), shapes in groups.items()]
    bbox = [[min(b[0][0] for b in boxes), min(b[0][1] for b in boxes)], [max(b[1][0] for b in boxes), max(b[1][1] for b in boxes)]]
    return {"bbox": bbox, "layers": layers, "pins": pins, "parameters": evaluation.get("parameters", [])}


def via_geometry(via: dict[str, Any], tech: dict[str, Any]) -> dict[str, Any] | None:
    """The shapes of a standard via: its cut array and the two enclosing metal boxes, from the via definition.

    stdViaDef params: (cutLayer cutWidth cutHeight cutRows cutColumns (cutSpacing) (layer1Enc) (layer2Enc)
    (layer1Offset) (layer2Offset) (originOffset) implant1Enc implant2Enc); the cut array is centred on the origin.
    """
    definition = tech.get("vias", {}).get(via.get("def"))
    if not definition or definition.get("type") != "stdViaDef":
        return None
    p = definition["params"]
    cut_w, cut_h = float(p[1]), float(p[2])
    rows, cols = int(via.get("rows", p[3])), int(via.get("cols", p[4]))
    pair = lambda v: (float(v[0]), float(v[1]))
    (space_x, space_y), enc1, enc2, off1, off2, origin = (pair(p[i]) for i in range(5, 11))
    override = via.get("enclosure") or {}  # e.g. {"layer1": [0.05, 0.1]}: metal beyond the cut array
    enc1 = pair(override["layer1"]) if "layer1" in override else enc1
    enc2 = pair(override["layer2"]) if "layer2" in override else enc2
    x, y = float(via["xy"][0]) + float(origin[0]), float(via["xy"][1]) + float(origin[1])
    width, height = cols * cut_w + (cols - 1) * space_x, rows * cut_h + (rows - 1) * space_y
    x0, y0 = x - width / 2, y - height / 2
    cuts = [[[x0 + j * (cut_w + space_x), y0 + i * (cut_h + space_y)],
             [x0 + j * (cut_w + space_x) + cut_w, y0 + i * (cut_h + space_y) + cut_h]]
            for i in range(rows) for j in range(cols)]
    metal = lambda enc, off: [[x0 - enc[0] + off[0], y0 - enc[1] + off[1]],
                              [x0 + width + enc[0] + off[0], y0 + height + enc[1] + off[1]]]
    layers = [{"layer": definition["layer1"], "box": metal(enc1, off1)},
              {"layer": definition["layer2"], "box": metal(enc2, off2)}]
    # Implants (e.g. a substrate tap's P+ implant): the layer-1 box grown by the implant enclosure.
    for key, index in (("implant1", 11), ("implant2", 12)):
        if definition.get(key) and len(p) > index and p[index]:
            grow = pair(p[index])
            (a0, b0), (a1, b1) = layers[0]["box"]
            layers.append({"layer": definition[key], "box": [[a0 - grow[0], b0 - grow[1]], [a1 + grow[0], b1 + grow[1]]],
                           "implant": True})
    corners = [b for item in layers for b in item["box"]] + [c for box in cuts for c in box]
    bbox = [[min(c[0] for c in corners), min(c[1] for c in corners)], [max(c[0] for c in corners), max(c[1] for c in corners)]]
    return {"cut_layer": str(p[0]), "cuts": cuts, "layers": layers, "bbox": bbox, "rows": rows, "cols": cols}


def units(value: float, grid: float) -> int | None:
    """A coordinate in grid steps, or None when it is off the grid."""
    steps = round(float(value) / grid)
    return steps if abs(steps * grid - float(value)) < grid * 1e-6 else None


def _box(value: Any) -> list[list[float]] | None:
    try:
        (x0, y0), (x1, y1) = value
        return [[float(x0), float(y0)], [float(x1), float(y1)]]
    except (TypeError, ValueError):
        return None


def _issue(where: str, problem: str, fix: str) -> dict[str, str]:
    return {"where": where, "problem": problem, "fix": fix}


def _check_rect(rect: dict[str, Any], index: int, grid: float) -> list[dict[str, str]]:
    where = f"rects[{index}] {rect.get('id', '?')}"
    issues = _check_names(rect, where)
    box = _box(rect.get("box"))
    if box is None:
        return issues + [_issue(where, "box is not two [x, y] corners", "write box as [[x0, y0], [x1, y1]]")]
    off = [v for corner in box for v in corner if units(v, grid) is None]
    if off:
        issues.append(_issue(where, f"off the {grid} um grid: {off}", f"round to a multiple of {grid}"))
    if box[0][0] == box[1][0] or box[0][1] == box[1][1]:
        issues.append(_issue(where, "zero width or height", "give the rectangle an area"))
    return issues


def _check_names(shape: dict[str, Any], where: str) -> list[dict[str, str]]:
    issues = []
    if not _NAME.fullmatch(str(shape.get("layer", ""))):
        issues.append(_issue(where, "missing or unsafe layer name", "set layer to a technology layer, e.g. M1"))
    if not _NAME.fullmatch(str(shape.get("purpose", "drawing"))):
        issues.append(_issue(where, "unsafe purpose name", "use a technology purpose, e.g. drawing"))
    return issues


def _check_path(path: dict[str, Any], index: int, grid: float) -> list[dict[str, str]]:
    """Manhattan paths only: every edge of the shape (centre line +- half width) lies on the grid."""
    where = f"paths[{index}] {path.get('id', '?')}"
    issues = _check_names(path, where)
    width = path.get("width")
    if not isinstance(width, (int, float)) or width <= 0:
        issues.append(_issue(where, "width must be a positive number (um)", "set width, e.g. 0.4"))
    elif units(width / 2, grid) is None:
        issues.append(_issue(where, f"half the width ({width / 2}) is off the {grid} um grid, so the edges would be",
                             f"use a width that is a multiple of {2 * grid}"))
    if path.get("end", "truncate") not in PATH_STYLES:
        issues.append(_issue(where, f"end must be one of {list(PATH_STYLES)}", 'set "end": "truncate" or "extend"'))
    points = path.get("points")
    if not isinstance(points, list) or len(points) < 2:
        return issues + [_issue(where, "a path needs at least two points", "list the centre-line points")]
    if any(isinstance(p, dict) for p in points):
        return issues + [_issue(where, "pin references in points come with PCell instances (case L4)",
                                "use explicit [x, y] points for now")]
    try:
        pts = [(float(x), float(y)) for x, y in points]
    except (TypeError, ValueError):
        return issues + [_issue(where, "points must be [x, y] pairs", "write points as [[x0, y0], [x1, y1], ...]")]
    off = [v for p in pts for v in p if units(v, grid) is None]
    if off:
        issues.append(_issue(where, f"off the {grid} um grid: {off}", f"round to a multiple of {grid}"))
    for i, (a, b) in enumerate(zip(pts, pts[1:])):
        if a == b:
            issues.append(_issue(where, f"points {i} and {i + 1} are the same", "remove the repeated point"))
        elif a[0] != b[0] and a[1] != b[1]:
            issues.append(_issue(where, f"segment {i} ({a} to {b}) is not horizontal or vertical",
                                 "add a corner point; only Manhattan paths are supported"))
    for i, (a, b, c) in enumerate(zip(pts, pts[1:], pts[2:]), start=1):
        if (a[0] == b[0] == c[0]) or (a[1] == b[1] == c[1]):
            issues.append(_issue(where, f"point {i} {b} is not a corner (straight through)",
                                 "remove it; Virtuoso may drop it and the readback would differ"))
    return issues


def _check_via(via: dict[str, Any], index: int, grid: float, tech: dict[str, Any] | None) -> list[dict[str, str]]:
    where = f"vias[{index}] {via.get('id', '?')}"
    if tech is None:
        return [_issue(where, "no technology cache, so vias cannot be checked or drawn",
                       "run `vdraw layout setup` once with Virtuoso running")]
    issues = []
    name = via.get("def")
    definition = tech.get("vias", {}).get(name)
    if definition is None:
        known = ", ".join(sorted(tech.get("vias", {})))
        return [_issue(where, f"via definition {name!r} is not in the technology", f"use one of: {known}")]
    if definition.get("type") != "stdViaDef":
        return [_issue(where, f"{name} is a {definition.get('type')}; only standard vias are supported", "use a standard via")]
    for key in ("rows", "cols"):
        if key in via and not (isinstance(via[key], int) and via[key] >= 1):
            issues.append(_issue(where, f"{key} must be a whole number of cuts, at least 1", f"set {key}, e.g. 2"))
    for side, value in (via.get("enclosure") or {}).items():
        if side not in ("layer1", "layer2") or not (isinstance(value, list) and len(value) == 2
                                                     and all(isinstance(v, (int, float)) and v >= 0 for v in value)):
            issues.append(_issue(where, f"enclosure {side}: {value!r}", 'write {"layer1": [x, y], "layer2": [x, y]} in um'))
    if via.get("orientation", "R0") != "R0":
        issues.append(_issue(where, "only R0 vias are supported", 'remove "orientation" or set it to "R0"'))
    try:
        xy = [float(via["xy"][0]), float(via["xy"][1])]
    except (KeyError, TypeError, ValueError, IndexError):
        return issues + [_issue(where, "xy must be [x, y]", "set the via centre, e.g. [0, 0]")]
    off = [v for v in xy if units(v, grid) is None]
    if off:
        issues.append(_issue(where, f"centre off the {grid} um grid: {off}", f"round to a multiple of {grid}"))
    if not issues:
        shape = via_geometry({**via, "xy": xy}, tech)
        edges = [v for item in shape["layers"] for corner in item["box"] for v in corner if units(v, grid) is None]
        if edges:
            issues.append(_issue(where, f"its metal edges fall off the {grid} um grid: {sorted(set(edges))}",
                                 "move the centre by half a grid step"))
    return issues


def _check_instance(instance: dict[str, Any], index: int, grid: float, tech: dict[str, Any] | None,
                    seen: set[str]) -> list[dict[str, str]]:
    name = str(instance.get("name", ""))
    where = f"instances[{index}] {name or '?'}"
    issues = []
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name):
        issues.append(_issue(where, "missing or unsafe instance name", "name it, e.g. MN"))
    elif name in seen:
        issues.append(_issue(where, "instance name used twice", "give every instance its own name"))
    seen.add(name)
    parts = str(instance.get("master", "")).split("/")
    if len(parts) != 3 or not all(_NAME.fullmatch(p) for p in parts):
        return issues + [_issue(where, "master must be LIB/CELL/VIEW", 'e.g. "TECHLIB/nmos/layout"')]
    placement = instance.get("placement", {})
    if placement.get("orientation", "R0") not in ORIENTATIONS:
        issues.append(_issue(where, f"orientation must be one of {sorted(ORIENTATIONS)}", "use R0, R90, MY, ..."))
    try:
        xy = [float(placement["xy"][0]), float(placement["xy"][1])]
        off = [v for v in xy if units(v, grid) is None]
        if off:
            issues.append(_issue(where, f"origin off the {grid} um grid: {off}", f"round to a multiple of {grid}"))
    except (KeyError, TypeError, ValueError, IndexError):
        issues.append(_issue(where, "placement.xy must be [x, y]", "set the origin, e.g. [0, 0]"))
    array = instance.get("array")
    if array is not None:
        try:
            ok = int(array["rows"]) >= 1 and int(array["cols"]) >= 1 and all(units(float(v), grid) is not None for v in array["pitch"])
        except (KeyError, TypeError, ValueError):
            ok = False
        if not ok:
            issues.append(_issue(where, "array needs rows, cols (>= 1) and pitch [dx, dy] on the grid",
                                 'e.g. "array": {"rows": 3, "cols": 15, "pitch": [1.0, 1.0]}'))
        if instance.get("params"):
            issues.append(_issue(where, "an array of a PCell with parameters is not supported", "use a fixed cell"))
    if not isinstance(instance.get("params", {}), dict) or not isinstance(instance.get("terms", {}), dict):
        issues.append(_issue(where, "params and terms must be objects", 'e.g. "params": {"w": "1u"}'))
        return issues
    if tech is None:
        return issues + [_issue(where, "no technology cache", "run `vdraw layout setup` once with Virtuoso running")]
    inventory = device_inventory(tech, parts[0], parts[1])
    if inventory is None:
        return issues + [_issue(where, f"no layout inventory for {parts[0]}/{parts[1]}",
                                "capture it with Codify's capture_layout_inventory into <symbols>/_layout/devices")]
    if inventory.get("status") != "evaluated" and not any(e.get("status") == "evaluated" for e in inventory.get("evaluations", [])):
        reason = "; ".join(e.get("reason") or "" for e in inventory.get("evaluations", []))
        return issues + [_issue(where, f"{parts[1]} does not draw in this PDK setup ({reason or inventory.get('status')})",
                                "use a device that evaluates")]
    if device_evaluation(inventory, instance.get("params", {})) is None:
        issues.append(_issue(where, f"no inventory evaluation with params {instance.get('params')}",
                             "use the defaults, or capture this parameter set with the layout inventory"))
    return issues


def check(layout: dict[str, Any], grid: float, tech: dict[str, Any] | None = None) -> dict[str, Any]:
    """Offline check: structure, grid, and sections the builder supports. Connectivity comes with L3."""
    issues: list[dict[str, str]] = []
    if layout.get("format") != FORMAT:
        issues.append(_issue("format", f"expected {FORMAT!r}", f'set "format": "{FORMAT}"'))
    if layout.get("units", "um") != "um":
        issues.append(_issue("units", "only um is supported", 'set "units": "um"'))
    routing = layout.get("routing", {})
    for section in SECTIONS:
        if routing.get(section) and section not in SUPPORTED:
            issues.append(_issue(f"routing.{section}", "not supported by the builder yet",
                                 "remove it, or wait for its case (docs/layout-format.md, Status)"))
    for index, label in enumerate(layout.get("labels", [])):
        where = f"labels[{index}] {label.get('text', '?')}"
        issues.extend(_check_names(label, where))
        if not str(label.get("text", "")).strip():
            issues.append(_issue(where, "empty text", "give the label its text"))
        if label.get("justify", "centerCenter") not in JUSTIFY or label.get("orientation", "R0") not in ORIENTATIONS:
            issues.append(_issue(where, "unknown justify or orientation", f"justify one of {list(JUSTIFY)}"))
        try:
            if any(units(float(v), grid) is None for v in label["xy"]) or float(label.get("height", 0.1)) <= 0:
                issues.append(_issue(where, f"xy off the {grid} um grid or height not positive", "fix xy / height"))
        except (KeyError, TypeError, ValueError):
            issues.append(_issue(where, "xy must be [x, y]", "set the label position"))
    for index, poly in enumerate(layout.get("routing", {}).get("polygons", [])):
        where = f"polygons[{index}] {poly.get('id', '?')}"
        issues.extend(_check_names(poly, where))
        try:
            pts = [(float(x), float(y)) for x, y in poly["points"]]
            if len(pts) < 3:
                issues.append(_issue(where, "a polygon needs three or more points", "list its corners"))
            elif any(units(v, grid) is None for p in pts for v in p):
                issues.append(_issue(where, f"points off the {grid} um grid", f"round to a multiple of {grid}"))
        except (KeyError, TypeError, ValueError):
            issues.append(_issue(where, "points must be [x, y] pairs", "list its corners"))
    seen: set[str] = set()
    for index, instance in enumerate(layout.get("instances", [])):
        issues.extend(_check_instance(instance, index, grid, tech, seen))
    nets_seen: set[str] = set()
    for index, pin in enumerate(layout.get("pins", [])):
        where = f"pins[{index}] {pin.get('net', '?')}"
        net = str(pin.get("net", ""))
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(?:!|<\d+>)?", net):  # a global (gnd!) or one bus bit (IOUT<3>)
            issues.append(_issue(where, "missing or unsafe net name", "name the pin, e.g. OUT"))
        elif net in nets_seen:
            issues.append(_issue(where, "two pins for one net", "one top-level pin per net"))
        nets_seen.add(net)
        issues.extend(_check_names(pin, where))
        if pin.get("direction", "inputOutput") not in PIN_DIRECTIONS:
            issues.append(_issue(where, f"direction must be one of {list(PIN_DIRECTIONS)}", 'e.g. "direction": "input"'))
        box = _box(pin.get("box"))
        if box is None:
            issues.append(_issue(where, "box is not two [x, y] corners", "write box as [[x0, y0], [x1, y1]]"))
        else:
            off = [v for corner in box for v in corner if units(v, grid) is None]
            if off:
                issues.append(_issue(where, f"off the {grid} um grid: {off}", f"round to a multiple of {grid}"))
            if box[0][0] == box[1][0] or box[0][1] == box[1][1]:
                issues.append(_issue(where, "zero width or height", "give the pin an area"))
    ids = [r.get("id") for s in SECTIONS for r in routing.get(s, [])]
    for duplicate in sorted(i for i, n in Counter(ids).items() if n > 1 and i):
        issues.append(_issue(f"id {duplicate}", "used more than once", "give every shape its own id"))
    for index, rect in enumerate(routing.get("rects", [])):
        issues.extend(_check_rect(rect, index, grid))
    for index, path in enumerate(routing.get("paths", [])):
        issues.extend(_check_path(path, index, grid))
    for index, via in enumerate(routing.get("vias", [])):
        issues.extend(_check_via(via, index, grid, tech))
    if layout.get("route"):
        from .router import check_routes  # the router imports this module

        issues.extend(check_routes(layout, tech))
    if layout.get("ground"):
        from .ground import check_ground  # the generator imports this module

        issues.extend(check_ground(layout, tech))
    unchecked = [c.get("kind", "?") for c in layout.get("constraints", [])]
    return {"status": "ok" if not issues else "failed", "issues": issues,
            "constraints_declared_not_checked": unchecked}


def _normal_box(box: list[list[float]]) -> list[list[float]]:
    (x0, y0), (x1, y1) = box
    return [[min(x0, x1), min(y0, y1)], [max(x0, x1), max(y0, y1)]]


def layout_hash(layout: dict[str, Any]) -> str:
    return "sha256:" + hashlib.sha256(json.dumps(layout, sort_keys=True).encode("utf-8")).hexdigest()


def path_boxes(points: list[list[float]], width: float, end: str = "truncate") -> list[list[list[float]]]:
    """A Manhattan path as one box per segment; corners are filled, ends extended for "extend"."""
    h = width / 2
    boxes = []
    for i, (a, b) in enumerate(zip(points, points[1:])):
        lo = [min(a[0], b[0]), min(a[1], b[1])]
        hi = [max(a[0], b[0]), max(a[1], b[1])]
        horizontal = a[1] == b[1]
        axis = 0 if horizontal else 1
        grow_lo = h if (i > 0 or end == "extend") else 0.0  # a corner, or an extended end, at this side
        grow_hi = h if (i < len(points) - 2 or end == "extend") else 0.0
        if (a[axis] > b[axis]):  # the segment runs backwards: its start is the high side
            grow_lo, grow_hi = grow_hi, grow_lo
        lo[axis] -= grow_lo
        hi[axis] += grow_hi
        lo[1 - axis] -= h
        hi[1 - axis] += h
        boxes.append([lo, hi])
    return boxes


def outline(layout: dict[str, Any], limit: int = 300, tech: dict[str, Any] | None = None) -> dict[str, Any]:
    """A thumbnail's worth of a layout: its box, shapes per layer, and the largest shapes as plain boxes."""
    boxes = []
    routing = layout.get("routing", {})
    for rect in routing.get("rects", []):
        box = _box(rect.get("box"))
        if box is not None:
            boxes.append((str(rect.get("layer", "?")), _normal_box(box)))
    for path in routing.get("paths", []):
        try:
            pts = [[float(x), float(y)] for x, y in path["points"]]
            boxes.extend((str(path.get("layer", "?")), b) for b in path_boxes(pts, float(path["width"]), path.get("end", "truncate")))
        except (KeyError, TypeError, ValueError):
            continue
    for via in routing.get("vias", []):
        try:
            shape = via_geometry(via, tech) if tech else None
        except (KeyError, TypeError, ValueError, IndexError):
            shape = None
        if shape:
            boxes.extend((item["layer"], item["box"]) for item in shape["layers"])
    layers = dict(Counter(str(s.get("layer", "?")) for section in ("rects", "paths") for s in routing.get(section, [])))
    if routing.get("vias"):
        layers["via"] = len(routing["vias"])
    if not boxes:
        return {"bbox": None, "layers": layers, "shapes": [], "shape_count": 0}  # nothing drawable
    area = lambda item: (item[1][1][0] - item[1][0][0]) * (item[1][1][1] - item[1][0][1])
    kept = sorted(boxes, key=area, reverse=True)[:limit]
    xs = [v for _, b in boxes for v in (b[0][0], b[1][0])]
    ys = [v for _, b in boxes for v in (b[0][1], b[1][1])]
    count = sum(len(routing.get(section, [])) for section in SECTIONS)
    return {"bbox": [[min(xs), min(ys)], [max(xs), max(ys)]], "layers": layers, "shape_count": count,
            "shapes": [[layer, b[0][0], b[0][1], b[1][0], b[1][1]] for layer, b in kept]}


def build_plan(layout: dict[str, Any], library: str, target: str, grid: float,
               tech: dict[str, Any] | None = None) -> dict[str, Any]:
    result = check(layout, grid, tech)
    if result["status"] != "ok":
        raise ValueError("; ".join(f"{i['where']}: {i['problem']}" for i in result["issues"]))
    rects = [{"id": r["id"], "layer": r["layer"], "purpose": r.get("purpose", "drawing"),
              "box": _normal_box(_box(r["box"]))} for r in layout.get("routing", {}).get("rects", [])]
    pins = []
    for pin in layout.get("pins", []):
        box = _normal_box(_box(pin["box"]))
        pins.append({"net": pin["net"], "layer": pin["layer"], "direction": pin.get("direction", "inputOutput"), "box": box,
                     "label": [(box[0][0] + box[1][0]) / 2, (box[0][1] + box[1][1]) / 2]})
        if pin.get("access"):
            if any(side not in ("left", "right", "top", "bottom") for side in pin["access"]):
                raise ValueError(f"invalid pin access direction: {pin['access']}")
            pins[-1]["access"] = list(pin["access"])
        # The pin's metal and its pin-purpose shape are ordinary rects in the saved layout.
        rects.append({"id": f"pin {pin['net']} drawing", "layer": pin["layer"], "purpose": "drawing", "box": box})
        rects.append({"id": f"pin {pin['net']} pin", "layer": pin["layer"], "purpose": "pin", "box": box,
                      "pin_figure": True})  # created with the terminal, compared as a rect
    paths = [{"id": p["id"], "layer": p["layer"], "purpose": p.get("purpose", "drawing"), "width": float(p["width"]),
              "end": p.get("end", "truncate"), "points": [[float(x), float(y)] for x, y in p["points"]]}
             for p in layout.get("routing", {}).get("paths", [])]
    instances = []
    for inst in layout.get("instances", []):
        lib, cell, view = inst["master"].split("/")
        shape = instance_geometry(inst, tech)
        types = {p["name"]: p.get("type", "string") for p in shape["parameters"]}
        # Virtuoso stores only parameters that differ from the PCell default; readback compares the rest to it.
        default_eval = next((e for e in device_inventory(tech, lib, cell).get("evaluations", [])
                             if e.get("name") == "pcell_default"), {})
        defaults = {p["name"]: p.get("value") for p in default_eval.get("parameters", [])}
        instances.append({"name": inst["name"], "lib": lib, "cell": cell, "view": view, "array": inst.get("array"),
                          "xy": [float(v) for v in inst["placement"]["xy"]],
                          "orientation": inst["placement"].get("orientation", "R0"),
                          "params": [{"name": k, "type": types.get(k, "string"), "value": str(v),
                                      "default": defaults.get(k)} for k, v in sorted(inst.get("params", {}).items())],
                          "bbox": shape["bbox"]})
    vias = []
    for v in layout.get("routing", {}).get("vias", []):
        shape = via_geometry(v, tech)
        vias.append({"id": v["id"], "def": v["def"], "xy": [float(v["xy"][0]), float(v["xy"][1])],
                     "rows": shape["rows"], "cols": shape["cols"], "bbox": shape["bbox"],
                     "enclosure": {k: [float(x) for x in e] for k, e in (v.get("enclosure") or {}).items()}})
    labels = [{"text": str(l["text"]), "layer": l["layer"], "purpose": l.get("purpose", "label"),
               "xy": [float(v) for v in l["xy"]], "height": float(l.get("height", 0.1)),
               "justify": l.get("justify", "centerCenter"), "orientation": l.get("orientation", "R0"),
               "font": l.get("font", "stick")} for l in layout.get("labels", [])]
    polygons = [{"id": q["id"], "layer": q["layer"], "purpose": q.get("purpose", "drawing"),
                 "points": [[float(x), float(y)] for x, y in q["points"]]}
                for q in layout.get("routing", {}).get("polygons", [])]
    return {"format": PLAN_FORMAT, "library": library, "cell": target, "view": layout.get("view", "layout"),
            "grid": grid, "rects": rects, "paths": paths, "vias": vias, "instances": instances, "pins": pins,
            "labels": labels, "polygons": polygons,
            "provenance": {"layout": layout_hash(layout)}}


def _rect_key(rect: dict[str, Any], grid: float) -> tuple[Any, ...]:
    (x0, y0), (x1, y1) = _normal_box(rect["box"])
    return (rect["layer"], rect["purpose"], *(units(v, grid) for v in (x0, y0, x1, y1)))


def _path_key(path: dict[str, Any], grid: float) -> tuple[Any, ...]:
    # A path drawn backwards is the same shape: compare the centre line in its smaller direction.
    points = [(units(x, grid), units(y, grid)) for x, y in path["points"]]
    points = min(points, points[::-1])
    return (path["layer"], path["purpose"], units(path["width"], grid), path["end"], tuple(points))


def _poly_key(poly: dict[str, Any], grid: float) -> tuple[Any, ...]:
    """A polygon as its layer, purpose and corner cycle, started at its smallest corner in either direction."""
    pts = [(units(x, grid), units(y, grid)) for x, y in poly["points"]]
    if len(pts) > 1 and pts[0] == pts[-1]:
        pts = pts[:-1]
    cycles = []
    for seq in (pts, pts[::-1]):
        i = seq.index(min(seq))
        cycles.append(tuple(seq[i:] + seq[:i]))
    return (poly["layer"], poly.get("purpose", "drawing"), min(cycles))


def _via_key(via: dict[str, Any], grid: float) -> tuple[Any, ...]:
    enc = tuple(sorted((k, tuple(units(v, grid) for v in e)) for k, e in (via.get("enclosure") or {}).items()))
    return (via["def"], units(via["xy"][0], grid), units(via["xy"][1], grid), via["rows"], via["cols"], enc)


def compare(plan: dict[str, Any], readback: dict[str, Any], tech: dict[str, Any] | None = None) -> list[str]:
    """Differences between what was planned and what Virtuoso saved; empty means equal.

    With the technology, each saved via's box is also compared with the box vdraw computes for it, which is
    what the canvas draws: the drawing is proven against Virtuoso, not only the parameters.
    """
    grid = plan["grid"]
    problems = []
    saved_vias = []
    for via in readback.get("vias", []):
        definition = (tech or {}).get("vias", {}).get(via["def"], {})
        defaults = definition.get("params") or [None, None, None, 1, 1]
        rows = int(via["params"].get("cutRows", defaults[3]))
        cols = int(via["params"].get("cutColumns", defaults[4]))
        enclosure = {side: [float(x) for x in via["params"][key]] for side, key in (("layer1", "layer1Enc"), ("layer2", "layer2Enc"))
                     if key in via["params"]}
        saved_vias.append({**via, "rows": rows, "cols": cols, "enclosure": enclosure})
        if via.get("orientation", "R0") != "R0":
            problems.append(f"via {via['def']} at {via['xy']} saved as {via['orientation']}, planned R0")
        if tech:
            shape = via_geometry({"def": via["def"], "xy": via["xy"], "rows": rows, "cols": cols, "enclosure": enclosure}, tech)
            mine = [units(v, grid) for corner in shape["bbox"] for v in corner] if shape else None
            theirs = [units(v, grid) for corner in via["bbox"] for v in corner]
            if mine != theirs:
                problems.append(f"via {via['def']} at {via['xy']}: Virtuoso box {via['bbox']}, "
                                f"vdraw draws {shape and shape['bbox']}")
    terms = {t["name"]: t for t in readback.get("terms", [])}
    labels = [l for l in readback.get("labels", [])]
    for pin in plan.get("pins", []):
        term = terms.pop(pin["net"], None)
        if term is None:
            problems.append(f"pin {pin['net']}: no terminal in Virtuoso")
            continue
        if term["direction"] != pin["direction"]:
            problems.append(f"pin {pin['net']} is {term['direction']}, planned {pin['direction']}")
        figs = [(f["layer"], f["purpose"], [units(v, grid) for c in f["box"] for v in c]) for f in term["figs"]]
        if figs != [(pin["layer"], "pin", [units(v, grid) for c in pin["box"] for v in c])]:
            problems.append(f"pin {pin['net']}: pin figures {term['figs']}, planned one {pin['layer']} pin {pin['box']}")
        match = [l for l in labels if l["text"] == pin["net"] and (l["layer"], l["purpose"]) == (pin["layer"], "label")
                 and [units(v, grid) for v in l["xy"]] == [units(v, grid) for v in pin["label"]]]
        if not match:
            problems.append(f"pin {pin['net']}: no {pin['layer']} label {pin['net']!r} at {pin['label']}")
        else:
            labels.remove(match[0])
    for name in sorted(terms):
        problems.append(f"terminal {name} in Virtuoso but not planned")
    for want in plan.get("labels", []):
        match = [l for l in labels if l["text"] == want["text"] and (l["layer"], l["purpose"]) == (want["layer"], want["purpose"])
                 and [units(v, grid) for v in l["xy"]] == [units(v, grid) for v in want["xy"]]]
        if not match:
            problems.append(f"label {want['text']!r} on {want['layer']} {want['purpose']} at {want['xy']} missing in Virtuoso")
            continue
        got = match[0]
        labels.remove(got)
        for key in ("justify", "orientation"):
            if key in got and got[key] != want[key]:
                problems.append(f"label {want['text']!r}: {key} {got[key]}, planned {want[key]}")
        if "height" in got and abs(float(got["height"]) - want["height"]) > 1e-6:
            problems.append(f"label {want['text']!r}: height {got['height']}, planned {want['height']}")
    planned_polys = Counter(_poly_key(q, grid) for q in plan.get("polygons", []))
    saved_polys = Counter(_poly_key(q, grid) for q in readback.get("polygons", []))
    for key in sorted((planned_polys - saved_polys).elements(), key=str):
        problems.append(f"polygon missing in Virtuoso: {key[:2]} {len(key[2])} points")
    for key in sorted((saved_polys - planned_polys).elements(), key=str):
        problems.append(f"polygon in Virtuoso but not planned: {key[:2]} {len(key[2])} points")
    for label in labels:
        problems.append(f"label {label['text']!r} on {label['layer']} {label['purpose']} in Virtuoso but not planned")
    saved_instances = {i["name"]: i for i in readback.get("instances", [])}
    for inst in plan.get("instances", []):
        got = saved_instances.pop(inst["name"], None)
        if got is None:
            problems.append(f"instance {inst['name']} missing in Virtuoso")
            continue
        if (got.get("array") or None) != (inst.get("array") and {"rows": int(inst["array"]["rows"]), "cols": int(inst["array"]["cols"]),
                                                                  "pitch": [float(v) for v in inst["array"]["pitch"]]}):
            problems.append(f"instance {inst['name']}: array {got.get('array')}, planned {inst.get('array')}")
        if (got["lib"], got["cell"], got["view"]) != (inst["lib"], inst["cell"], inst["view"]):
            problems.append(f"instance {inst['name']} is {got['lib']}/{got['cell']}/{got['view']}, planned "
                            f"{inst['lib']}/{inst['cell']}/{inst['view']}")
        if [units(v, grid) for v in got["xy"]] != [units(v, grid) for v in inst["xy"]] or got["orientation"] != inst["orientation"]:
            problems.append(f"instance {inst['name']} at {got['xy']} {got['orientation']}, planned {inst['xy']} {inst['orientation']}")
        for param in inst["params"]:
            saved = got.get("params", {}).get(param["name"], param.get("default"))
            if not _same_value(saved, param["value"]):
                problems.append(f"instance {inst['name']} {param['name']} = {got.get('params', {}).get(param['name'])}, "
                                f"planned {param['value']}")
        if [units(v, grid) for c in got["bbox"] for v in c] != [units(v, grid) for c in inst["bbox"] for v in c]:
            problems.append(f"instance {inst['name']}: Virtuoso box {got['bbox']}, vdraw draws {inst['bbox']}")
    for name in sorted(saved_instances):
        problems.append(f"instance {name} in Virtuoso but not planned")
    planned_vias = Counter(_via_key(v, grid) for v in plan.get("vias", []))
    found_vias = Counter(_via_key(v, grid) for v in saved_vias)
    for key in sorted((planned_vias - found_vias).elements(), key=str):
        problems.append(f"via missing in Virtuoso: {key}")
    for key in sorted((found_vias - planned_vias).elements(), key=str):
        problems.append(f"via in Virtuoso but not planned: {key}")
    planned_paths = Counter(_path_key(p, grid) for p in plan.get("paths", []))
    saved_paths = Counter(_path_key(p, grid) for p in readback.get("paths", []))
    for key in sorted((planned_paths - saved_paths).elements(), key=str):
        problems.append(f"path missing in Virtuoso: {key}")
    for key in sorted((saved_paths - planned_paths).elements(), key=str):
        problems.append(f"path in Virtuoso but not planned: {key}")
    planned = Counter(_rect_key(r, grid) for r in plan["rects"])
    saved = Counter(_rect_key(r, grid) for r in readback.get("rects", []))
    for key in sorted((planned - saved).elements()):
        problems.append(f"rect missing in Virtuoso: {key}")
    for key in sorted((saved - planned).elements()):
        problems.append(f"rect in Virtuoso but not planned: {key}")
    for kind, count in sorted(readback.get("other", {}).items()):
        problems.append(f"{count} unplanned {kind} object(s) in Virtuoso")
    return problems
