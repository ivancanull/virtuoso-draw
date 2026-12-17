"""Generate a ground mesh: the LLM gives a region and a net, the generator draws metal that meets the rules.

A layout's `ground` list holds specs:

  {"id": "gnd", "net": "GND", "layer": "M1", "region": [[x0, y0], [x1, y1]], "style": "mesh" | "ring",
   "strip": 2.0, "pitch": 4.0, "absorb": ["GR"], "exclude": [[[x0, y0], [x1, y1]], ...]}

The mesh is a frame along the region's edge plus bars every `pitch` in both directions, all `strip` wide (at
most the layer's maximum width, so no slots are needed; the open squares keep the density down). Every shape
of another net on the layer, and every shape without a net, is kept clear by the width-dependent minimum
spacing; shapes of instances named in `absorb` (e.g. a guard ring, which has no terminals) count as this net
and are joined. `exclude` boxes are kept free by intent (e.g. a line's footprint, which brings its own ground).
Pieces narrower than the minimum width are dropped, and so is any piece not connected to the rest, so the
result is one connected net. The pieces go into routing.rects with "generated": ID and the intent hash; the
check reports a spec not generated or stale. Rules come from `vdraw layout setup`; Calibre stays the checker.
"""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any

from .layout import instance_geometry, units
from .router import obstacles, spacing

MAX_DENSITY = 0.80  # below a typical local metal-density maximum; set per PDK
Box = tuple[float, float, float, float]


def _grid(value: float, grid: float, up: bool) -> float:
    steps = value / grid
    return (math.ceil(steps - 1e-9) if up else math.floor(steps + 1e-9)) * grid


def _subtract(box: Box, cut: Box) -> list[Box]:
    """box minus cut, as up to four boxes."""
    x0, y0, x1, y1 = box
    a0, b0, a1, b1 = cut
    if a0 >= x1 or a1 <= x0 or b0 >= y1 or b1 <= y0:
        return [box]
    out = []
    if b0 > y0:
        out.append((x0, y0, x1, b0))
    if b1 < y1:
        out.append((x0, b1, x1, y1))
    if a0 > x0:
        out.append((x0, max(y0, b0), a0, min(y1, b1)))
    if a1 < x1:
        out.append((a1, max(y0, b0), x1, min(y1, b1)))
    return out


def _cut_along(bar: Box, cut: Box) -> list[Box]:
    """A bar minus a keep-out, cut only along the bar's length: the pieces keep the bar's full width.

    (Cutting rectangles both ways would slice a bar into thin strips next to the keep-out's edges.)
    """
    x0, y0, x1, y1 = bar
    a0, b0, a1, b1 = cut
    if a0 >= x1 or a1 <= x0 or b0 >= y1 or b1 <= y0:
        return [bar]
    if x1 - x0 >= y1 - y0:  # horizontal bar: remove the keep-out's x interval
        return [p for p in ((x0, y0, a0, y1), (a1, y0, x1, y1)) if p[2] > p[0]]
    return [p for p in ((x0, y0, x1, b0), (x0, b1, x1, y1)) if p[3] > p[1]]


def _touch(a: Box, b: Box) -> bool:
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def mesh_bars(region: Box, strip: float, pitch: float, style: str = "mesh") -> list[Box]:
    """Frame along the region edge; for "mesh" also bars every `pitch` inside it (both directions).

    "ring" is the frame alone: the compact ground around one device (a cell's ground ring); "mesh" is for
    large areas, where a solid plate would break the maximum-width and density rules.
    """
    x0, y0, x1, y1 = region
    bars = [(x0, y0, x1, y0 + strip), (x0, y1 - strip, x1, y1), (x0, y0, x0 + strip, y1), (x1 - strip, y0, x1, y1)]
    if style == "ring":
        return bars
    y = y0 + pitch
    while y + strip <= y1 - strip - 1e-9:
        bars.append((x0, y, x1, y + strip))
        y += pitch
    x = x0 + pitch
    while x + strip <= x1 - strip - 1e-9:
        bars.append((x, y0, x + strip, y1))
        x += pitch
    return bars


def spec_hash(spec: dict[str, Any], keepouts: list[Box]) -> str:
    data = {"spec": spec, "keepouts": sorted(keepouts)}
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:16]


def _keepouts(layout: dict[str, Any], tech: dict[str, Any], spec: dict[str, Any], strip: float) -> tuple[list[Box], list[Box]]:
    """(boxes to keep clear, absorbed boxes of this net) on the spec's layer."""
    layer, net, grid = spec["layer"], spec["net"], tech["grid"]
    rule = tech.get("rules", {}).get(layer, {}).get("minSpacing")
    absorb = set(spec.get("absorb", []))
    others = [o for o in obstacles(_without(layout, spec["id"]), tech, layer, net)
              if not (o["what"].startswith("device ") and o["what"].split(" ")[1].split(".")[0] in absorb)]
    keep = []
    for o in others:
        grow = spacing(rule, strip, o["width"])
        x0, y0, x1, y1 = o["box"]
        keep.append(tuple(_grid(v, grid, up) for v, up in ((x0 - grow, False), (y0 - grow, False),
                                                         (x1 + grow, True), (y1 + grow, True))))
    for (a, b), (c, d) in spec.get("exclude", []):
        keep.append((min(a, c), min(b, d), max(a, c), max(b, d)))
    joined = []
    for inst in layout.get("instances", []):
        if inst.get("name") in absorb:
            shape = instance_geometry(inst, tech)
            for group in (shape or {}).get("layers", []):
                if group["layer"] == layer and group["purpose"] == "drawing":
                    joined += [tuple(v for c in s["box"] for v in c) for s in group["shapes"] if "box" in s]
    return keep, joined


def _without(layout: dict[str, Any], gid: str) -> dict[str, Any]:
    routing = dict(layout.get("routing", {}))
    routing["rects"] = [r for r in routing.get("rects", []) if r.get("generated") != gid]
    return {**layout, "routing": routing}


def generate_one(layout: dict[str, Any], tech: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    gid, layer, grid = spec.get("id"), spec.get("layer"), tech["grid"]
    refuse = lambda problem, fix: {"id": gid, "status": "refused", "problem": problem, "fix": fix}
    rules = tech.get("rules", {}).get(layer)
    if not rules or "minWidth" not in rules:
        return refuse(f"no width or spacing rule for layer {layer!r}", "use a metal layer; rerun vdraw layout setup")
    strip, pitch = float(spec.get("strip", 2.0)), float(spec.get("pitch", 4.0))
    max_width = float(spec.get("max_width", 3.6))
    if not rules["minWidth"] <= strip <= max_width or units(strip, grid) is None or units(pitch, grid) is None:
        return refuse(f"strip {strip} must lie in [{rules['minWidth']}, {max_width}] um and both strip and pitch on "
                      f"the {grid} um grid", "pick e.g. strip 2.0, pitch 4.0")
    if spec.get("style", "mesh") == "mesh" and pitch < 2 * strip:
        return refuse(f"pitch {pitch} under twice the strip: the bars would merge into a plate", "raise the pitch")
    (a, b), (c, d) = spec["region"]
    region = (min(a, c), min(b, d), max(a, c), max(b, d))
    keep, joined = _keepouts(layout, tech, spec, strip)

    style = spec.get("style", "mesh")
    if style not in ("mesh", "ring"):
        return refuse(f"style {style!r} is not mesh or ring", 'use "mesh" (large areas) or "ring" (around a device)')
    pieces = mesh_bars(region, strip, pitch, style)
    for cut in keep:
        pieces = [p for piece in pieces for p in _cut_along(piece, cut)]
    small = rules["minWidth"] - 1e-9
    pieces = [p for p in pieces if p[2] - p[0] >= small and p[3] - p[1] >= small]
    pieces = [tuple(round(v, 6) for v in p) for p in pieces]

    # One net: keep the pieces connected to the largest group that reaches an absorbed shape (or the largest).
    parent = list(range(len(pieces)))
    find = lambda i: i if parent[i] == i else find(parent[i])
    for i in range(len(pieces)):
        for j in range(i + 1, len(pieces)):
            if _touch(pieces[i], pieces[j]):
                parent[find(i)] = find(j)
    groups: dict[int, list[int]] = {}
    for i in range(len(pieces)):
        groups.setdefault(find(i), []).append(i)
    reaching = [g for g in groups.values() if any(_touch(pieces[i], j) for i in g for j in joined)]
    chosen = max(reaching or list(groups.values()) or [[]], key=len)
    dropped = len(pieces) - len(chosen)
    kept = [pieces[i] for i in sorted(chosen)]
    if not kept:
        return refuse("nothing of the mesh fits between the keep-outs", "enlarge the region or move the obstacles")

    area = (region[2] - region[0]) * (region[3] - region[1])
    covered = _union_area(kept)
    density = covered / area if area else 0.0
    rects = [{"id": f"{gid}_{n}", "layer": layer, "net": spec["net"], "box": [[p[0], p[1]], [p[2], p[3]]],
              "generated": gid, "intent": spec_hash(spec, keep)} for n, p in enumerate(kept)]
    receipt = {"id": gid, "status": "generated", "rects": rects, "pieces": len(rects), "dropped_islands": dropped,
               "density": round(density, 3), "joined_absorbed": bool(reaching)}
    # A mesh fills an area, so its own density approximates the PDK's windowed density; a ring
    # around one device is far smaller than a window, so its region density says nothing about the rule.
    if style == "mesh" and density > MAX_DENSITY:
        receipt["warning"] = f"mesh density {density:.2f} over {MAX_DENSITY}; raise the pitch or narrow the strip"
    if spec.get("absorb") and not reaching:
        receipt["warning"] = f"the mesh does not reach {spec['absorb']}: it is not joined to them"
    return receipt


def _union_area(boxes: list[Box]) -> float:
    """Area of a union of boxes (coordinate compression; meshes are small)."""
    xs = sorted({v for b in boxes for v in (b[0], b[2])})
    ys = sorted({v for b in boxes for v in (b[1], b[3])})
    area = 0.0
    for i in range(len(xs) - 1):
        for j in range(len(ys) - 1):
            cx, cy = (xs[i] + xs[i + 1]) / 2, (ys[j] + ys[j + 1]) / 2
            if any(b[0] <= cx <= b[2] and b[1] <= cy <= b[3] for b in boxes):
                area += (xs[i + 1] - xs[i]) * (ys[j + 1] - ys[j])
    return area


def generate(layout: dict[str, Any], tech: dict[str, Any], only: set[str] | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Generate every ground spec (or the chosen ones); earlier generated pieces of a spec are replaced."""
    layout = json.loads(json.dumps(layout))
    routing = layout.setdefault("routing", {})
    routing.setdefault("rects", [])
    receipts = []
    for spec in layout.get("ground", []):
        if only and spec.get("id") not in only:
            continue
        receipt = generate_one(layout, tech, spec)
        routing["rects"] = [r for r in routing["rects"] if r.get("generated") != spec.get("id")]
        if receipt["status"] == "generated":
            routing["rects"] += receipt["rects"]
        receipts.append(receipt)
    return layout, receipts


def check_ground(layout: dict[str, Any], tech: dict[str, Any] | None) -> list[dict[str, str]]:
    """Offline check: each ground spec is generated and current (its keep-outs have not moved since)."""
    issues = []
    for spec in layout.get("ground", []):
        where = f"ground {spec.get('id')}"
        pieces = [r for r in layout.get("routing", {}).get("rects", []) if r.get("generated") == spec.get("id")]
        if tech is None:
            issues.append({"where": where, "problem": "no technology cache", "fix": "run `vdraw layout setup`"})
        elif not pieces:
            issues.append({"where": where, "problem": "not generated yet", "fix": "run `vdraw layout ground CELL`"})
        else:
            keep, _ = _keepouts(layout, tech, spec, float(spec.get("strip", 2.0)))
            if pieces[0].get("intent") != spec_hash(spec, keep):
                issues.append({"where": where, "problem": "stale: the spec or a shape it keeps clear of moved",
                               "fix": "run `vdraw layout ground CELL` again"})
    return issues
