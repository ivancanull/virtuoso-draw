"""Edit engine: apply a batch of actions to a circuit file atomically and return a receipt.

The browser and an LLM use the same actions. A batch is applied to a copy;
any refused action leaves the file untouched. Every applied batch pushes the
previous file onto an on-disk undo stack next to the circuit file.

Actions (JSON objects with "op"):
  place          name, lib, cell, [view], at | pin_at {terminal, at | to "INST.TERM" [offset]} |
                 near {of, side above|below|left|right, [gap 0.5], [align {pin, to "INST.TERM" | coordinate}]} |
                 mirror_of {of, [about_x]}, [orientation], [terms], [params]
  align          pins ["M1.g", "M2.g"], axis "y" (same y) | "x" (same x), [to value]
  connect_net    net, [trunk {y} | {x}] — wire every pin declared on the net into one piece;
                 with a trunk, first draw a named rail across the pins, then tap each pin onto it
  move           instance, to | by | pin_at {terminal, at}
  rotate         instance, [angle 90|180|270, counter-clockwise; default 90]
  mirror         instance, axis "y" (left-right) | "x" (top-bottom)
  set_orientation instance, orientation
  set_terms      instance, terms {terminal: net}
  set_params     instance, params {name: value | null to remove}
  delete         instance | wire (id) | label (id)
  connect        from, to, [via [[x,y],...]], [net]     targets: "R1.PLUS" | {"pin"} | {"net"} | {"point"}
  add_wire       points [[x,y] | "R1.PLUS", ...], [net]
  label          net, at [x,y] | pin "R1.PLUS" [stub length] [direction N|S|E|W, default outward]
  add_port       name, direction input|output|inputOutput, at [x,y], [orientation]  (net = name)
  move_port      port, to | by, [orientation]
  (pins are referenced as "port:NAME" in connect, add_wire and label)
"""

from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
from typing import Any

from .connectivity import compare_with_declared, derive_netlist
from .geometry import ORIENTATIONS, load_symbols, symbol_key, transform_point
from .model import (
    PORT, PORT_MASTERS, ActionError, DIRECTIONS, GRID, ref_key, anchor_map, is_ref, on_grid, parse_pin, pin_table, placed_box,
    ref_name, resolve_point, snap,
)

ESCAPE = 2 * GRID
STUB = 4 * GRID
HISTORY_LIMIT = 100
_MATRIX_TO_NAME = {value: key for key, value in ORIENTATIONS.items()}


# ---------------------------------------------------------------- geometry helpers

def _compose(outer: str, inner: str) -> str:
    a, b, c, d = ORIENTATIONS[outer]
    e, f, g, h = ORIENTATIONS[inner]
    return _MATRIX_TO_NAME[(a * e + b * g, a * f + b * h, c * e + d * g, c * f + d * h)]


def _inverse_point(point: list[float], xy: list[float], orientation: str) -> list[float]:
    a, b, c, d = ORIENTATIONS[orientation]  # orthogonal: inverse is the transpose
    x, y = point[0] - xy[0], point[1] - xy[1]
    return [a * x + c * y, b * x + d * y]


def _same(p: list[float], q: list[float]) -> bool:
    return abs(p[0] - q[0]) < 1e-6 and abs(p[1] - q[1]) < 1e-6


def _on_segment(p: list[float], a: list[float], b: list[float]) -> bool:
    if abs((b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])) > 1e-6:
        return False
    return (min(a[0], b[0]) - 1e-6 <= p[0] <= max(a[0], b[0]) + 1e-6
            and min(a[1], b[1]) - 1e-6 <= p[1] <= max(a[1], b[1]) + 1e-6)


def _strictly_inside_segment(p: list[float], a: list[float], b: list[float]) -> bool:
    return _on_segment(p, a, b) and not _same(p, a) and not _same(p, b)


def _clean_polyline(points: list[Any], anchors: dict) -> list[Any]:
    """Drop duplicate points, collinear interior points, and fold-back spikes."""
    out: list[Any] = []
    for point in points:
        if out and _same(resolve_point(out[-1], anchors), resolve_point(point, anchors)):
            if is_ref(point) and not is_ref(out[-1]):
                out[-1] = point  # keep the pin reference over a bare coordinate
            continue
        out.append(point)
    changed = True
    while changed and len(out) > 2:
        changed = False
        for i in range(1, len(out) - 1):
            a, b, c = (resolve_point(out[j], anchors) for j in (i - 1, i, i + 1))
            if abs((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])) < 1e-9:
                del out[i]
                changed = True
                break
    return out


# ---------------------------------------------------------------- engine

class Editor:
    def __init__(self, circuit: dict[str, Any], symbol_root: Path) -> None:
        self.circuit = copy.deepcopy(circuit)
        self.symbol_root = symbol_root
        self.changed: set[str] = set()
        self.notes: list[str] = []
        routing = self.circuit.setdefault("routing", {"mode": "explicit"})
        routing.setdefault("mode", "explicit")
        routing.setdefault("wires", [])
        routing.setdefault("labels", [])

    # ----- state access
    @property
    def wires(self) -> list[dict[str, Any]]:
        return self.circuit["routing"]["wires"]

    @property
    def labels(self) -> list[dict[str, Any]]:
        return self.circuit["routing"]["labels"]

    def symbols(self) -> dict[str, dict[str, Any]]:
        try:
            return load_symbols(self.symbol_root, self.circuit["instances"], self.circuit.get("ports"))
        except FileNotFoundError as error:
            raise ActionError("symbol_not_exported", str(error),
                              "run the same edit with `vdraw edit` (it exports missing symbols), or `vdraw setup`") from error

    def anchors(self) -> dict[tuple[str, str], list[float]]:
        return anchor_map(self.circuit, self.symbols())

    def instance(self, name: str) -> dict[str, Any]:
        for item in self.circuit["instances"]:
            if item["name"] == name:
                return item
        known = ", ".join(sorted(i["name"] for i in self.circuit["instances"])[:30])
        raise ActionError("unknown_instance", f"no instance named {name!r}", f"known instances: {known}", [name])

    def pin(self, text: Any) -> dict[str, str]:
        ref = parse_pin(text) if isinstance(text, str) else dict(text)
        if "port" in ref:
            if ref["port"] not in self.circuit.get("ports", {}):
                known = ", ".join(sorted(self.circuit.get("ports", {})))
                raise ActionError("unknown_port", f"no top-level pin named {ref['port']!r}", f"pins: {known or 'none'}")
            return {"port": ref["port"]}
        self.instance(ref["instance"])
        if (ref["instance"], ref["terminal"]) not in self.anchors():
            terminals = sorted(t for (i, t) in self.anchors() if i == ref["instance"])
            raise ActionError("unknown_pin", f"{ref_name(ref)} is not a pin", f"pins: {', '.join(terminals)}",
                              [ref["instance"]])
        return ref

    def _next_id(self, prefix: str, items: list[dict[str, Any]]) -> str:
        used = {item.get("id") for item in items}
        n = 1
        while f"{prefix}{n}" in used:
            n += 1
        return f"{prefix}{n}"

    def _point(self, value: Any, what: str) -> list[float]:
        if not (isinstance(value, list) and len(value) == 2):
            raise ActionError("bad_point", f"{what} must be [x, y]")
        x, y = float(value[0]), float(value[1])
        if not (on_grid(x) and on_grid(y)):
            def near(v: float) -> float:
                return snap(v) if snap(v) or not v else (GRID if v > 0 else -GRID)
            raise ActionError("off_grid", f"{what} {value} is off the {GRID} grid",
                              f"nearest grid point is [{near(x)}, {near(y)}]")
        return [x, y]

    # ----- normalization
    def normalize(self) -> None:
        anchors = self.anchors()
        by_point = {}
        for key, point in anchors.items():
            by_point.setdefault((round(point[0], 6), round(point[1], 6)), key)
        for wire in self.wires:
            for position in (0, -1):
                point = wire["points"][position]
                if not is_ref(point):
                    key = by_point.get((round(float(point[0]), 6), round(float(point[1]), 6)))
                    if key:
                        wire["points"][position] = ({"port": key[1]} if key[0] == PORT
                                                    else {"instance": key[0], "terminal": key[1]})
            wire["points"] = _clean_polyline(wire["points"], anchors)
            if "id" not in wire:
                wire["id"] = self._next_id("w", self.wires)
        self.circuit["routing"]["wires"] = [w for w in self.wires if len(w["points"]) >= 2]
        for label in self.labels:
            if "id" not in label:
                label["id"] = self._next_id("l", self.labels)

    # ----- placement changes with wires that follow
    def _transform_instance(self, name: str, xy: list[float], orientation: str) -> None:
        instance = self.instance(name)
        old_xy, old_orient = instance["placement"]["xy"], instance["placement"]["orientation"]
        old_anchors = self.anchors()
        resolved = {id(w): [resolve_point(p, old_anchors) for p in w["points"]] for w in self.wires}
        instance["placement"] = {"xy": [float(xy[0]), float(xy[1])], "orientation": orientation}
        new_anchors = self.anchors()
        self.changed.add(name)

        def carry(point: list[float]) -> list[float]:
            local = _inverse_point(point, old_xy, old_orient)
            return [round(v, 6) for v in transform_point(local, xy, orientation)]

        stretched = []
        for wire in self.wires:
            ends = [wire["points"][0], wire["points"][-1]]
            mine = [is_ref(p) and p.get("instance") == name for p in ends]
            if not any(mine):
                continue
            others = [p for p, m in zip(ends, mine) if not m]
            points = resolved[id(wire)]
            free_end = not others or (not is_ref(others[0]) and self._is_dangling(others[0], wire, old_anchors, resolved))
            if free_end:
                # Stub hanging from this instance only: carry it, with its labels, rigidly.
                for label in self.labels:
                    if any(_on_segment(label["xy"], a, b) for a, b in zip(points, points[1:])):
                        label["xy"] = carry(label["xy"])
                        self.changed.add(label.get("id", "label"))
                wire["points"] = [p if is_ref(p) else carry(p) for p in wire["points"]]
            else:
                for position, own in ((0, mine[0]), (-1, mine[1])):
                    if own:
                        self._stretch(wire, position, new_anchors)
                stretched.append((wire, points, mine))
            self.changed.add(wire.get("id", "wire"))
        for wire, old_points, mine in stretched:
            self._reroute_if_blocked(wire, old_points, mine)

    def _reroute_if_blocked(self, wire: dict[str, Any], old_points: list[list[float]], mine: list[bool]) -> None:
        """Replace a stretched wire that now runs through a symbol or another pin with a fresh route."""
        from .connectivity import _segment_enters_box
        from .route import plan_connection

        symbols = self.symbols()
        anchors = anchor_map(self.circuit, symbols)
        points = [resolve_point(p, anchors) for p in wire["points"]]
        ends = {ref_name(p) for p in (wire["points"][0], wire["points"][-1]) if is_ref(p)}
        boxes = [placed_box(i, symbols[symbol_key(i)]) for i in self.circuit["instances"]]
        blocked = any(_segment_enters_box(tuple(a), tuple(b), box, 0.02)
                      for a, b in zip(points, points[1:]) for box in boxes)
        blocked = blocked or any(
            f"{i}.{t}" not in ends and any(_on_segment(p, a, b) for a, b in zip(points, points[1:]))
            for (i, t), p in anchors.items())
        if not blocked:
            return
        own = wire["points"][0] if mine[0] else wire["points"][-1]
        other = wire["points"][-1] if mine[0] else wire["points"][0]
        target = ref_name(other) if is_ref(other) else (
            {"net": wire["net"]} if wire.get("net") else {"point": resolve_point(other, anchors)})
        index = self.wires.index(wire)
        del self.wires[index]
        try:
            plan_connection(self, {"from": ref_name(own), "to": target, "net": wire.get("net")})
        except ActionError as error:
            self.wires.insert(index, wire)
            self.notes.append(f"wire {wire.get('id')} now passes through a symbol or pin; "
                              f"automatic re-route failed ({error.message}). {error.hint}")
            return
        new = self.wires.pop()
        new["id"] = wire.get("id", new["id"])
        self.wires.insert(index, new)
        self.notes.append(f"wire {new['id']} was re-routed around the moved part")
        new_points = [resolve_point(p, anchors) for p in new["points"]]
        segment = max(zip(new_points, new_points[1:]), key=lambda s: abs(s[0][0] - s[1][0]) + abs(s[0][1] - s[1][1]))
        middle = [snap((segment[0][0] + segment[1][0]) / 2), snap((segment[0][1] + segment[1][1]) / 2)]
        for label in self.labels:
            if any(_on_segment(label["xy"], a, b) for a, b in zip(old_points, old_points[1:])):
                label["xy"] = middle
                self.changed.add(label.get("id", "label"))

    def _is_dangling(self, point: Any, wire: dict[str, Any], anchors: dict, resolved: dict) -> bool:
        p = resolve_point(point, anchors)
        if any(_same(p, a) for a in anchors.values()):
            return False
        for other in self.wires:
            if other is wire:
                continue
            pts = resolved[id(other)]
            if any(_on_segment(p, a, b) for a, b in zip(pts, pts[1:])):
                return False
        return True

    def _stretch(self, wire: dict[str, Any], position: int, anchors: dict) -> None:
        """Keep a wire attached to a moved pin while staying orthogonal (rubber band)."""
        points = wire["points"]
        end = resolve_point(points[position], anchors)
        if len(points) >= 3:
            n = 1 if position == 0 else -2
            neighbour = list(map(float, points[n]))
            far = resolve_point(points[2 if position == 0 else -3], anchors)
            if abs(neighbour[1] - far[1]) < 1e-9 and abs(neighbour[0] - far[0]) > 1e-9:
                neighbour[0] = end[0]  # next leg horizontal: keep this leg vertical
            else:
                neighbour[1] = end[1]  # next leg vertical: keep this leg horizontal
            points[n] = neighbour
            return
        other = resolve_point(points[-1 if position == 0 else 0], anchors)
        if abs(end[0] - other[0]) < 1e-9 or abs(end[1] - other[1]) < 1e-9:
            return
        direction = self._pin_direction(points[position])
        elbow = [other[0], end[1]] if direction in ("E", "W") else [end[0], other[1]]
        if position == 0:
            points.insert(1, elbow)
        else:
            points.insert(-1, elbow)

    def _pin_direction(self, ref: dict[str, str]) -> str:
        return pin_table(self.circuit, self.symbols())[ref_key(ref)]["direction"]

    # ----- actions
    def apply(self, action: dict[str, Any]) -> None:
        op = action.get("op")
        handler = getattr(self, f"op_{op}", None)
        if handler is None:
            raise ActionError("unknown_op", f"unknown op {op!r}",
                              "ops: place, move, rotate, mirror, set_orientation, set_terms, set_params, delete, connect, connect_net, align, add_wire, label, add_port, move_port")
        guard = op in GEOMETRY_OPS
        before = self._partition() if guard else None
        attached = self._attached_wires() if guard else set()
        handler(action)
        self.normalize()
        if guard:
            self._keep_connections(before, action)
            self._drop_severed(attached)

    # ----- connections never change on a geometry-only edit
    def _partition(self) -> dict[str, frozenset[str]]:
        """Pin -> the set of pins it is joined to (net names do not matter)."""
        derived = check(self.circuit, self.symbol_root)
        return {pin: frozenset(members) for members in derived["nets"].values() for pin in members}

    def _attached_wires(self) -> set[str]:
        """Ids of wires whose piece of wiring reaches at least one pin."""
        derived = check(self.circuit, self.symbol_root)
        with_pins = {net for net, members in derived["nets"].items() if members}
        return {w.get("id") for w, net in zip(self.wires, derived["wire_nets"]) if net in with_pins}

    def _drop_severed(self, attached: set[str]) -> None:
        """Remove wire pieces this edit cut off from every pin (left-over fragments, not wires being drawn),
        and refresh the remembered net name of wires whose net changed (a free end a pin landed on)."""
        derived = check(self.circuit, self.symbol_root)
        for wire, net in zip(self.wires, derived["wire_nets"]):
            if wire.get("net") and wire["net"] != net:
                if net.startswith("net_auto_"):
                    del wire["net"]
                else:
                    wire["net"] = net
                self.changed.add(wire.get("id", "wire"))
        now = self._attached_wires()
        severed = [w for w in self.wires if w.get("id") in attached and w.get("id") not in now]
        if severed:
            ids = {w.get("id") for w in severed}
            self.circuit["routing"]["wires"] = [w for w in self.wires if w.get("id") not in ids]
            self.changed.update(ids)
            self.notes.append(f"removed {len(ids)} wire piece(s) left unattached by the edit: {', '.join(sorted(ids))}")

    def _keep_connections(self, before: dict[str, frozenset[str]], action: dict[str, Any]) -> None:
        """After a move, rotate or mirror: re-join any net the wires no longer join; refuse shorts."""
        from .route import plan_connection

        groups_before = set(before.values())
        for _ in range(16):
            after = self._partition()
            if set(after.values()) == groups_before:
                return
            for group in set(after.values()):
                owners = {before[p] for p in group if p in before}
                if len(owners) > 1:
                    nets = sorted({min(o) for o in owners})
                    raise ActionError("would_break_connection",
                                      f"this {action.get('op')} would join pins that are not connected: "
                                      + "; ".join(", ".join(sorted(o)[:4]) for o in owners),
                                      "move the part elsewhere (a pin or wire end landed on another net)", nets)
            repaired = False
            for group in groups_before:
                pieces = list({after[p] for p in group if p in after})
                if len(pieces) < 2:
                    continue
                anchors = {ref_name(self.pin(p)): resolve_point(self.pin(p), self.anchors()) for p in group}
                joined = set(pieces[0])
                for piece in pieces[1:]:
                    a, b = min(((x, y) for x in joined for y in piece),
                               key=lambda xy: abs(anchors[xy[0]][0] - anchors[xy[1]][0]) + abs(anchors[xy[0]][1] - anchors[xy[1]][1]))
                    try:
                        plan_connection(self, {"from": b, "to": a})
                        self.normalize()
                    except ActionError as error:
                        raise ActionError("would_break_connection",
                                          f"this {action.get('op')} would disconnect {b} from {a}, and no wire can re-join them: "
                                          f"{error.message}", "move the part elsewhere, or reconnect by hand after the move",
                                          sorted(group)[:6]) from error
                    joined |= set(piece)
                    repaired = True
                if repaired:
                    self.notes.append(f"re-joined {', '.join(sorted(group)[:4])} after the {action.get('op')}")
                    break
        raise ActionError("would_break_connection", f"this {action.get('op')} changes connections and they could not be restored",
                          "move the part elsewhere")

    def op_place(self, a: dict[str, Any]) -> None:
        name = a["name"]
        if any(i["name"] == name for i in self.circuit["instances"]):
            raise ActionError("duplicate_name", f"instance {name!r} already exists", objects=[name])
        orientation = a.get("orientation", "R0")
        mirror = a.get("mirror_of")
        if mirror:
            source = self.instance(mirror["of"])
            orientation = _compose("MY", source["placement"]["orientation"])
        if orientation not in ORIENTATIONS:
            raise ActionError("bad_orientation", f"unknown orientation {orientation!r}", ", ".join(ORIENTATIONS))
        instance = {"name": name, "lib": a["lib"], "cell": a["cell"], "view": a.get("view", "symbol"),
                    "terms": dict(a.get("terms", {})), "params": dict(a.get("params", {})),
                    "placement": {"xy": [0.0, 0.0], "orientation": orientation}}
        self.circuit["instances"].append(instance)
        self.symbols()
        if "pin_at" in a:
            spec = a["pin_at"]
            if "to" in spec:  # relative to another pin, plus an offset
                base = self._pin_point(spec["to"])
                offset = self._point(spec.get("offset", [0, 0]), "pin_at.offset")
                target = [base[0] + offset[0], base[1] + offset[1]]
            else:
                target = self._point(spec["at"], "pin_at.at")
            pin = self.anchors().get((name, a["pin_at"]["terminal"]))
            if pin is None:
                raise ActionError("unknown_pin", f"{name}.{a['pin_at']['terminal']} is not a pin")
            xy = [target[0] - pin[0], target[1] - pin[1]]
        elif mirror:
            # Mirror image about the vertical line x = about_x (default: keep the source's own x).
            axis = float(mirror.get("about_x", source["placement"]["xy"][0]))
            xy = [snap(2 * axis - source["placement"]["xy"][0]), source["placement"]["xy"][1]]
        elif "near" in a:
            xy = self._near(instance, a["near"])
        elif "at" in a:
            xy = self._point(a["at"], "at")
        else:
            raise ActionError("bad_action", "place needs at, near, mirror_of, or pin_at")
        instance["placement"]["xy"] = [round(xy[0], 6), round(xy[1], 6)]
        self.changed.add(name)

    def _pin_point(self, text: str) -> list[float]:
        ref = self.pin(text)
        return self.anchors()[ref_key(ref)]

    def _near(self, instance: dict[str, Any], near: dict[str, Any]) -> list[float]:
        """Place next to another part: side above/below/left/right, a gap, and optional pin alignment."""
        side = near.get("side", "right")
        if side not in ("above", "below", "left", "right"):
            raise ActionError("bad_side", "near.side must be above, below, left or right")
        gap = float(near.get("gap", 0.5))
        symbols = self.symbols()
        ref_box = placed_box(self.instance(near["of"]), symbols[symbol_key(self.instance(near["of"]))])
        own = placed_box(instance, symbols[symbol_key(instance)])  # instance is still at the origin
        cx = (ref_box[0] + ref_box[2]) / 2 - (own[0] + own[2]) / 2
        cy = (ref_box[1] + ref_box[3]) / 2 - (own[1] + own[3]) / 2
        if side == "above":
            x, y = cx, ref_box[3] + gap - own[1]
        elif side == "below":
            x, y = cx, ref_box[1] - gap - own[3]
        elif side == "right":
            x, y = ref_box[2] + gap - own[0], cy
        else:
            x, y = ref_box[0] - gap - own[2], cy
        align = near.get("align")
        if align:
            # Line one of this part's pins up with another pin, across the stacking direction.
            mine = self.anchors().get((instance["name"], align["pin"]))
            if mine is None:
                raise ActionError("unknown_pin", f"{instance['name']}.{align['pin']} is not a pin")
            k = 0 if side in ("above", "below") else 1
            if isinstance(align["to"], (int, float)):  # a coordinate, e.g. a symmetry axis
                wanted = float(align["to"])
            else:
                wanted = self._pin_point(align["to"])[k]
            if k == 0:
                x = wanted - mine[0]
            else:
                y = wanted - mine[1]
        # Keep pins on the grid: snap the origin (pins of these symbols sit on grid relative to it).
        return [snap(x), snap(y)]

    def op_align(self, a: dict[str, Any]) -> None:
        """Move parts so the listed pins share one x (axis "x") or one y (axis "y"); wires follow."""
        axis = a.get("axis", "y")
        if axis not in ("x", "y"):
            raise ActionError("bad_axis", 'axis must be "x" (same x) or "y" (same y)')
        pins = [self.pin(p) for p in a["pins"]]
        k = 0 if axis == "x" else 1
        value = float(a["to"]) if "to" in a else self.anchors()[ref_key(pins[0])][k]
        for ref in pins:
            if "port" in ref:
                raise ActionError("bad_action", "align moves parts; move pins with move_port")
            point = self.anchors()[ref_key(ref)]
            delta = value - point[k]
            if abs(delta) < 1e-9:
                continue
            inst = self.instance(ref["instance"])
            xy = list(inst["placement"]["xy"])
            xy[k] = snap(xy[k] + delta)
            self._transform_instance(inst["name"], xy, inst["placement"]["orientation"])

    def _trunk(self, name: str, trunk: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        """Draw a named rail (horizontal at y, or vertical at x) spanning the net's pins; taps are routed after."""
        anchors = self.anchors()
        members = [f"{i['name']}.{t}" for i in self.circuit["instances"] for t, n in i.get("terms", {}).items() if n == name]
        if name in self.circuit.get("ports", {}):
            members.append(f"port:{name}")
        points = [anchors[ref_key(self.pin(m))] for m in members]
        if len(points) < 2:
            raise ActionError("bad_action", f"net {name!r} needs at least two pins for a trunk")
        if "y" in trunk:
            y = self._point([0, trunk["y"]], "trunk.y")[1]
            xs = [p[0] for p in points]
            ends = [[min(xs), y], [max(xs), y]]
        elif "x" in trunk:
            x = self._point([trunk["x"], 0], "trunk.x")[0]
            ys = [p[1] for p in points]
            ends = [[x, min(ys)], [x, max(ys)]]
        else:
            raise ActionError("bad_action", 'trunk needs "y" (horizontal rail) or "x" (vertical rail)')
        if _same(ends[0], ends[1]):
            raise ActionError("bad_action", "the trunk would have zero length; choose y (or x) across the pins")
        from .route import path_violations

        wire = {"id": self._next_id("w", self.wires), "net": name, "points": ends}
        bad = [v for v in path_violations(self, ends, name, {"port:" + name} if name in self.circuit.get("ports", {}) else set(members))
               if v["reason"] != "touches_pin"]
        if bad:
            raise ActionError("no_route", f"the {name} trunk hits {bad[0].get('object', bad[0]['reason'])} at {bad[0]['at']}",
                              "choose another trunk position", [bad[0].get("object", "")])
        self.wires.append(wire)
        mid = [snap((ends[0][0] + ends[1][0]) / 2), snap((ends[0][1] + ends[1][1]) / 2)]
        label = {"id": self._next_id("l", self.labels), "net": name, "xy": mid, "height": 0.0625}
        self.labels.append(label)
        self.changed.add(wire["id"])
        return wire, label

    def _trim_trunk(self, wire: dict[str, Any], label: dict[str, Any]) -> None:
        """Shorten the rail to its outermost tap or pin, so it leaves no dangling end; re-centre its label."""
        anchors = self.anchors()
        a, b = (resolve_point(p, anchors) for p in wire["points"])
        axis = 0 if _same([0, a[1]], [0, b[1]]) else 1  # 0: horizontal rail (varies in x)
        fixed = a[1 - axis]
        lo, hi = sorted((a[axis], b[axis]))
        touches = [p[axis] for p in anchors.values() if abs(p[1 - axis] - fixed) < 1e-6 and lo - 1e-6 <= p[axis] <= hi + 1e-6]
        for other in self.wires:
            if other is wire:
                continue
            for p in (resolve_point(q, anchors) for q in other["points"]):
                if abs(p[1 - axis] - fixed) < 1e-6 and lo - 1e-6 <= p[axis] <= hi + 1e-6:
                    touches.append(p[axis])
        if len(touches) < 2:
            return
        new_lo, new_hi = min(touches), max(touches)
        ends = []
        for value, point in ((new_lo, wire["points"][0] if a[axis] <= b[axis] else wire["points"][1]),
                             (new_hi, wire["points"][1] if a[axis] <= b[axis] else wire["points"][0])):
            at = resolve_point(point, anchors)
            ends.append(point if abs(at[axis] - value) < 1e-6 else ([value, fixed] if axis == 0 else [fixed, value]))
        wire["points"] = ends
        stops = sorted(set(round(t, 6) for t in touches))
        gap = max(zip(stops, stops[1:]), key=lambda pair: pair[1] - pair[0])  # label the longest free stretch
        mid = snap((gap[0] + gap[1]) / 2)
        label["xy"] = [mid, fixed] if axis == 0 else [fixed, mid]

    def _net_members(self, name: str) -> list[str]:
        members = [f"{i['name']}.{t}" for i in self.circuit["instances"] for t, n in i.get("terms", {}).items() if n == name]
        if name in self.circuit.get("ports", {}):
            members.append(f"port:{name}")
        return members

    def _tap_all(self, name: str) -> None:
        """Route each pin of the net onto the net's drawn wiring (a trunk), nearest-first."""
        from .route import plan_connection

        errors = []
        for pin in self._net_members(name):
            derived = check(self.circuit, self.symbol_root)
            if pin.startswith("port:"):
                wired = any(is_ref(p) and p.get("port") == pin[5:] for w in self.wires for p in (w["points"][0], w["points"][-1]))
            else:
                inst, term = pin.split(".", 1)
                wired = derived["terminals"].get(inst, {}).get(term) == name and len(derived["nets"].get(name, [])) > 1 \
                    and any(is_ref(p) and p.get("instance") == inst and p.get("terminal") == term
                            for w in self.wires for p in (w["points"][0], w["points"][-1]))
            if wired:
                continue
            try:
                plan_connection(self, {"from": pin, "to": {"net": name}})
                self.normalize()
            except ActionError as error:
                errors.append(f"{pin}: {error.message}")
        if errors:
            raise ActionError("no_route", f"cannot tap every {name} pin onto its trunk: " + "; ".join(errors[:3]),
                              "move the trunk or a part, or connect the remaining pin by hand", [name])

    def _require_wired(self, name: str) -> None:
        """All pins of the net must be joined by wires alone; a shared label is not a connection here."""
        unlabeled = copy.deepcopy(self.circuit)
        unlabeled["routing"]["labels"] = []
        derived = check(unlabeled, self.symbol_root)
        groups = set()
        for pin in self._net_members(name):
            if pin.startswith("port:"):
                continue
            inst, term = pin.split(".", 1)
            groups.add(derived["terminals"].get(inst, {}).get(term))
        if len(groups) > 1:
            raise ActionError("not_wired", f"pins of {name} are only joined by a label, not by wires",
                              "connect the remaining pins to the trunk", [name])

    def op_connect_net(self, a: dict[str, Any]) -> None:
        """Wire every pin declared on a net into one connected piece, nearest pieces first."""
        from .route import plan_connection

        name = a["net"]
        if "trunk" in a:
            rail, label = self._trunk(name, a["trunk"])
            self._tap_all(name)
            self._trim_trunk(rail, label)
            self.normalize()
            self._require_wired(name)
            return
        for _ in range(64):
            derived = check(self.circuit, self.symbol_root)
            members = [f"{i['name']}.{t}" for i in self.circuit["instances"] for t, n in i.get("terms", {}).items() if n == name]
            if name in self.circuit.get("ports", {}):
                members.append(f"port:{name}")
            if not members:
                raise ActionError("unknown_net", f"no pin is declared on net {name!r}")
            def group(pin: str) -> str:
                if pin.startswith("port:"):
                    return name
                inst, term = pin.split(".", 1)
                return derived["terminals"].get(inst, {}).get(term, pin)
            groups: dict[str, list[str]] = {}
            for pin in members:
                groups.setdefault(group(pin), []).append(pin)
            if len(groups) <= 1:
                return
            anchors = self.anchors()
            main = max(groups, key=lambda g: (len(derived["nets"].get(g, [])), g in derived["wire_nets"]))
            main_points = [anchors[ref_key(self.pin(p))] for p in groups[main]]
            others = [(min(abs(anchors[ref_key(self.pin(p))][0] - q[0]) + abs(anchors[ref_key(self.pin(p))][1] - q[1])
                           for q in main_points), p) for g, pins in groups.items() if g != main for p in pins]
            errors = []
            for _, pin in sorted(others):
                target = {"net": main} if main in derived["nets"] and (main in derived["wire_nets"] or len(derived["nets"][main]) > 1) else groups[main][0]
                try:
                    plan_connection(self, {"from": pin, "to": target})
                    self.normalize()
                    break
                except ActionError as error:
                    errors.append(f"{pin}: {error.message}")
            else:
                raise ActionError("no_route", f"cannot join all pins of {name}: " + "; ".join(errors[:3]),
                                  "move a part, add a via, or connect the remaining pin by hand", [name])
        raise ActionError("no_route", f"gave up joining {name} after many steps")

    def op_move(self, a: dict[str, Any]) -> None:
        instance = self.instance(a["instance"])
        xy, orientation = instance["placement"]["xy"], instance["placement"]["orientation"]
        if "to" in a:
            new = self._point(a["to"], "to")
        elif "by" in a:
            delta = self._point(a["by"], "by")
            new = [xy[0] + delta[0], xy[1] + delta[1]]
        elif "pin_at" in a:
            target = self._point(a["pin_at"]["at"], "pin_at.at")
            pin = self.anchors()[(instance["name"], a["pin_at"]["terminal"])]
            new = [xy[0] + target[0] - pin[0], xy[1] + target[1] - pin[1]]
        else:
            raise ActionError("bad_action", "move needs to, by, or pin_at")
        self._transform_instance(instance["name"], new, orientation)

    def op_rotate(self, a: dict[str, Any]) -> None:
        angle = int(a.get("angle", 90)) % 360
        if angle not in (90, 180, 270):
            raise ActionError("bad_angle", "angle must be 90, 180 or 270")
        instance = self.instance(a["instance"])
        orientation = _compose(f"R{angle}", instance["placement"]["orientation"])
        self._transform_instance(instance["name"], instance["placement"]["xy"], orientation)

    def op_mirror(self, a: dict[str, Any]) -> None:
        axis = a.get("axis", "y")
        if axis not in ("x", "y"):
            raise ActionError("bad_axis", 'axis must be "y" (left-right) or "x" (top-bottom)')
        instance = self.instance(a["instance"])
        orientation = _compose("MY" if axis == "y" else "MX", instance["placement"]["orientation"])
        self._transform_instance(instance["name"], instance["placement"]["xy"], orientation)

    def op_set_orientation(self, a: dict[str, Any]) -> None:
        if a.get("orientation") not in ORIENTATIONS:
            raise ActionError("bad_orientation", f"unknown orientation {a.get('orientation')!r}", ", ".join(ORIENTATIONS))
        instance = self.instance(a["instance"])
        self._transform_instance(instance["name"], instance["placement"]["xy"], a["orientation"])

    def op_set_terms(self, a: dict[str, Any]) -> None:
        instance = self.instance(a["instance"])
        pins = {t for (i, t) in self.anchors() if i == instance["name"]}
        unknown = sorted(set(a["terms"]) - pins)
        if unknown:
            raise ActionError("unknown_pin", f"{instance['name']} has no pins {unknown}", f"pins: {sorted(pins)}")
        instance.setdefault("terms", {}).update(a["terms"])
        self.changed.add(instance["name"])

    def op_add_port(self, a: dict[str, Any]) -> None:
        name = a["name"]
        ports = self.circuit.setdefault("ports", {})
        if name in ports:
            raise ActionError("duplicate_port", f"top-level pin {name!r} already exists")
        if any(i["name"] == name for i in self.circuit["instances"]):
            raise ActionError("name_clash", f"{name!r} is an instance name; pin and net names must differ from instances")
        direction = a.get("direction", "inputOutput")
        if direction not in PORT_MASTERS:
            raise ActionError("bad_direction", "direction must be input, output or inputOutput")
        orientation = a.get("orientation", "R0")
        if orientation not in ORIENTATIONS:
            raise ActionError("bad_orientation", f"unknown orientation {orientation!r}", ", ".join(ORIENTATIONS))
        ports[name] = {"net": name, "direction": direction,
                       "placement": {"xy": self._point(a["at"], "at"), "orientation": orientation}}
        self.symbols()
        self.changed.add(f"port:{name}")

    def op_move_port(self, a: dict[str, Any]) -> None:
        name = a["port"]
        port = self.circuit.get("ports", {}).get(name)
        if port is None:
            raise ActionError("unknown_port", f"no top-level pin named {name!r}")
        xy = port["placement"]["xy"]
        if "to" in a:
            new = self._point(a["to"], "to")
        else:
            delta = self._point(a["by"], "by")
            new = [xy[0] + delta[0], xy[1] + delta[1]]
        if "orientation" in a:
            port["placement"]["orientation"] = a["orientation"]
        port["placement"]["xy"] = [round(new[0], 6), round(new[1], 6)]
        anchors = self.anchors()
        for wire in self.wires:
            for position in (0, -1):
                point = wire["points"][position]
                if is_ref(point) and point.get("port") == name:
                    self._stretch(wire, position, anchors)
                    self.changed.add(wire.get("id", "wire"))
        self.changed.add(f"port:{name}")

    def op_set_params(self, a: dict[str, Any]) -> None:
        instance = self.instance(a["instance"])
        params = instance.setdefault("params", {})
        for name, value in a["params"].items():
            if value is None:
                params.pop(name, None)
            else:
                params[name] = value
        self.changed.add(instance["name"])

    def op_delete(self, a: dict[str, Any]) -> None:
        if "instance" in a:
            name = self.instance(a["instance"])["name"]
            anchors = self.anchors()
            resolved = {id(w): [resolve_point(p, anchors) for p in w["points"]] for w in self.wires}
            keep = []
            for wire in self.wires:
                ends = [wire["points"][0], wire["points"][-1]]
                mine = [is_ref(p) and p.get("instance") == name for p in ends]
                if not any(mine):
                    keep.append(wire)
                    continue
                others = [p for p, m in zip(ends, mine) if not m]
                if not others or (not is_ref(others[0]) and self._is_dangling(others[0], wire, anchors, resolved)):
                    pts = resolved[id(wire)]
                    self.circuit["routing"]["labels"] = [
                        l for l in self.labels if not any(_on_segment(l["xy"], p, q) for p, q in zip(pts, pts[1:]))]
                    self.changed.add(wire.get("id", "wire"))
                    continue  # a stub that only served this instance goes with it
                wire["points"] = [resolve_point(p, anchors) if is_ref(p) and p.get("instance") == name else p
                                  for p in wire["points"]]
                keep.append(wire)
            self.circuit["routing"]["wires"] = keep
            self.circuit["instances"] = [i for i in self.circuit["instances"] if i["name"] != name]
            self.changed.add(name)
        elif "port" in a:
            if self.circuit.get("ports", {}).pop(a["port"], None) is None:
                raise ActionError("unknown_port", f"no top-level pin named {a['port']!r}")
            self.circuit["routing"]["wires"] = [
                w for w in self.wires if not any(is_ref(p) and p.get("port") == a["port"] for p in w["points"])]
            self.changed.add(f"port:{a['port']}")
        elif "wire" in a:
            before = len(self.wires)
            self.circuit["routing"]["wires"] = [w for w in self.wires if w.get("id") != a["wire"]]
            if len(self.wires) == before:
                raise ActionError("unknown_wire", f"no wire with id {a['wire']!r}")
            self.changed.add(a["wire"])
        elif "label" in a:
            before = len(self.labels)
            self.circuit["routing"]["labels"] = [l for l in self.labels if l.get("id") != a["label"]]
            if len(self.labels) == before:
                raise ActionError("unknown_label", f"no label with id {a['label']!r}")
            self.changed.add(a["label"])
        else:
            raise ActionError("bad_action", "delete needs instance, wire, or label")

    def op_add_wire(self, a: dict[str, Any]) -> None:
        points = []
        for index, value in enumerate(a["points"]):
            if isinstance(value, (str, dict)):
                if index not in (0, len(a["points"]) - 1):
                    raise ActionError("bad_point", "only wire ends may name a pin")
                points.append(self.pin(value))
            else:
                points.append(self._point(value, f"points[{index}]"))
        if len(points) < 2:
            raise ActionError("bad_action", "a wire needs at least two points")
        wire = {"id": self._next_id("w", self.wires), "points": points}
        if a.get("net"):
            wire["net"] = a["net"]
        self.wires.append(wire)
        self.changed.add(wire["id"])

    def op_label(self, a: dict[str, Any]) -> None:
        net = a["net"]
        if "pin" in a:
            ref = self.pin(a["pin"])
            table = pin_table(self.circuit, self.symbols())
            info = table[ref_key(ref)]
            length = float(a.get("stub", STUB))
            direction = a.get("direction", info["direction"])
            if direction not in DIRECTIONS:
                raise ActionError("bad_direction", f"direction must be one of {', '.join(DIRECTIONS)}")
            dx, dy = DIRECTIONS[direction]
            start = info["at"]
            end = [round(start[0] + dx * length, 6), round(start[1] + dy * length, 6)]
            from .route import path_violations

            bad = path_violations(self, [start, end], net, {ref_name(ref)})
            if bad:
                raise ActionError("stub_blocked", f"a {direction} stub from {ref_name(ref)} hits "
                                  f"{bad[0].get('object', bad[0]['reason'])} at {bad[0]['at']}",
                                  "try another direction (N, S, E, W) or a shorter stub", [bad[0].get("object", "")])
            wire = {"id": self._next_id("w", self.wires), "net": net, "points": [ref, end]}
            self.wires.append(wire)
            at = [round((start[0] + end[0]) / 2, 6), round((start[1] + end[1]) / 2, 6)]
            self.changed.add(wire["id"])
        else:
            at = self._point(a["at"], "at")
        label = {"id": self._next_id("l", self.labels), "net": net, "xy": at, "height": a.get("height", 0.0625)}
        self.labels.append(label)
        self.changed.add(label["id"])

    def op_connect(self, a: dict[str, Any]) -> None:
        from .route import plan_connection

        plan_connection(self, a)


GEOMETRY_OPS = {"move", "rotate", "mirror", "set_orientation", "move_port", "align"}


# ---------------------------------------------------------------- batches, history, receipts

def _issue_key(issue: dict[str, Any]) -> str:
    return json.dumps({k: v for k, v in issue.items() if k not in ("wire", "label", "distance")}, sort_keys=True)


def check(circuit: dict[str, Any], symbol_root: Path) -> dict[str, Any]:
    symbols = load_symbols(symbol_root, circuit["instances"], circuit.get("ports"))
    derived = derive_netlist(circuit, symbols)
    derived["comparison"] = compare_with_declared(circuit, derived)
    return derived


def _history_dir(path: Path) -> Path:
    return path.parent / f".{path.name}.history"


def _stack(path: Path, kind: str) -> list[Path]:
    folder = _history_dir(path) / kind
    return sorted(folder.glob("*.json")) if folder.is_dir() else []


def _push(path: Path, kind: str, content: str) -> None:
    folder = _history_dir(path) / kind
    folder.mkdir(parents=True, exist_ok=True)
    existing = _stack(path, kind)
    number = int(existing[-1].stem) + 1 if existing else 1
    (folder / f"{number:06d}.json").write_text(content, encoding="utf-8")
    for old in _stack(path, kind)[:-HISTORY_LIMIT]:
        old.unlink()


def _write(path: Path, circuit: dict[str, Any]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(circuit, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


class _FileLock:
    """Exclusive lock beside the circuit file, so two processes cannot interleave a save."""

    def __init__(self, path: Path) -> None:
        self.path = path.parent / f".{path.name}.lock"
        self.handle = None

    def __enter__(self) -> "_FileLock":
        self.handle = open(self.path, "a+")
        try:
            import fcntl

            fcntl.flock(self.handle, fcntl.LOCK_EX)
        except ImportError:  # no fcntl (Windows): the revision check still catches stale edits
            pass
        return self

    def __exit__(self, *exc: Any) -> None:
        self.handle.close()


def revision_of(circuit: dict[str, Any]) -> int:
    return int(circuit.get("revision", 0))


def apply_actions(path: Path, symbol_root: Path, actions: list[dict[str, Any]], dry_run: bool = False,
                  expected_revision: int | None = None) -> dict[str, Any]:
    with _FileLock(path):
        return _apply_actions(path, symbol_root, actions, dry_run, expected_revision)


def _apply_actions(path: Path, symbol_root: Path, actions: list[dict[str, Any]], dry_run: bool,
                   expected_revision: int | None) -> dict[str, Any]:
    original_text = path.read_text(encoding="utf-8")
    original = json.loads(original_text)
    revision = revision_of(original)
    if expected_revision is not None and int(expected_revision) != revision:
        return {"applied": False, "revision": revision, "error": {
            "code": "stale_revision",
            "message": f"the design changed since you read it (now revision {revision}, you had {expected_revision})",
            "hint": "read the design again and re-apply your change"}}
    before = check(original, symbol_root)
    editor = Editor(original, symbol_root)
    try:
        editor.normalize()  # bind wire ends that sit on pins, so they follow moves
    except ActionError as error:
        return {"applied": False, "error": {"code": error.code, "message": error.message, "hint": error.hint}}
    for index, action in enumerate(actions):
        try:
            editor.apply(action)
        except ActionError as error:
            return {"applied": False, "error": {"code": error.code, "message": error.message, "hint": error.hint,
                                                "objects": error.objects, "action_index": index, "action": action}}
        except (KeyError, TypeError, ValueError) as error:
            return {"applied": False, "error": {"code": "bad_action", "message": f"{type(error).__name__}: {error}",
                                                "action_index": index, "action": action}}
    after = check(editor.circuit, symbol_root)
    old_keys = {_issue_key(i) for i in before["issues"]}
    new_keys = {_issue_key(i) for i in after["issues"]}
    receipt = {
        "applied": not dry_run,
        "dry_run": dry_run,
        "changed": sorted(editor.changed),
        "comparison": {k: after["comparison"][k] for k in ("status", "matched", "total")},
        "mismatches": after["comparison"]["mismatches"],
        "issues_added": [i for i in after["issues"] if _issue_key(i) not in old_keys],
        "issues_removed": [i for i in before["issues"] if _issue_key(i) not in new_keys],
        "wires": [w for w in editor.wires if w.get("id") in editor.changed],
        "notes": editor.notes,
    }
    receipt["revision"] = revision
    if not dry_run:
        if editor.circuit == original:  # accepted, but there was nothing to do (e.g. already wired)
            receipt["unchanged"] = True
            receipt["notes"].append("nothing changed")
        else:
            _push(path, "undo", original_text)
            for stale in _stack(path, "redo"):
                stale.unlink()
            editor.circuit["revision"] = revision + 1
            _write(path, editor.circuit)
            receipt["revision"] = revision + 1
            if any(a.get("op") == "add_port" or (a.get("op") == "delete" and "port" in a) for a in actions):
                _follow_pins_on_symbol(path, symbol_root, receipt)
    return receipt


def _follow_pins_on_symbol(path: Path, symbol_root: Path, receipt: dict[str, Any]) -> None:
    """A pin added to or deleted from the schematic is added to or removed from the cell's symbol."""
    from . import symbolgen

    if symbolgen.load_spec(path) is None:
        return
    try:
        report = symbolgen.refresh(path, symbol_root)
    except Exception as error:  # the schematic edit stands; say why the symbol did not follow
        receipt["notes"].append(f"symbol not updated: {type(error).__name__}: {error}")
        return
    receipt["symbol"] = report
    parts = [f"symbol {report['symbol']}"]
    if report.get("added"):
        parts.append(f"pins added {', '.join(report['added'])}")
    if report.get("removed"):
        parts.append(f"pins removed {', '.join(report['removed'])}")
    stale = [p["design"] for p in report.get("parents", []) if p.get("pins_no_longer_on_the_symbol")]
    if stale:
        parts.append(f"parents using removed pins: {', '.join(stale)}")
    receipt["notes"].append("; ".join(parts))


def step_history(path: Path, direction: str) -> dict[str, Any]:
    with _FileLock(path):
        source, target = ("undo", "redo") if direction == "undo" else ("redo", "undo")
        stack = _stack(path, source)
        if not stack:
            return {"applied": False, "error": {"code": f"nothing_to_{direction}", "message": f"nothing to {direction}"}}
        current_text = path.read_text(encoding="utf-8")
        _push(path, target, current_text)
        restored = json.loads(stack[-1].read_text(encoding="utf-8"))
        # Revisions only move forward, so an undo also invalidates edits based on the undone state.
        restored["revision"] = revision_of(json.loads(current_text)) + 1
        _write(path, restored)
        stack[-1].unlink()
        return {"applied": True, direction: True, "remaining": len(stack) - 1, "revision": restored["revision"]}


def history(path: Path) -> list[dict[str, Any]]:
    """Every saved state, oldest first, ending with the current file (each with an index and a summary)."""
    files = _stack(path, "undo")
    states = [json.loads(f.read_text(encoding="utf-8")) for f in files] + [json.loads(path.read_text(encoding="utf-8"))]
    return [{"index": i, "revision": revision_of(c), "parts": len(c.get("instances", [])),
             "wires": len(c.get("routing", {}).get("wires", [])), "current": i == len(states) - 1,
             "circuit": c} for i, c in enumerate(states)]


def restore(path: Path, index: int) -> dict[str, Any]:
    """Make an earlier state current again, as a new revision (so the restore itself can be undone)."""
    with _FileLock(path):
        states = history(path)
        if not 0 <= index < len(states) - 1:
            return {"applied": False, "error": {"code": "bad_index", "message": f"no earlier state {index}"}}
        current_text = path.read_text(encoding="utf-8")
        _push(path, "undo", current_text)
        for stale in _stack(path, "redo"):
            stale.unlink()
        restored = dict(states[index]["circuit"])
        restored["revision"] = revision_of(json.loads(current_text)) + 1
        _write(path, restored)
        return {"applied": True, "restored": index, "revision": restored["revision"]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("circuit", type=Path)
    parser.add_argument("--symbols", type=Path, required=True)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--actions", help="JSON file with a list of actions, or - for stdin")
    group.add_argument("--undo", action="store_true")
    group.add_argument("--redo", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--expect-revision", type=int, help="refuse the batch if the design has moved past this revision")
    args = parser.parse_args()
    if args.undo or args.redo:
        result = step_history(args.circuit, "undo" if args.undo else "redo")
    else:
        import sys

        text = sys.stdin.read() if args.actions == "-" else Path(args.actions).read_text(encoding="utf-8")
        actions = json.loads(text)
        result = apply_actions(args.circuit, args.symbols, actions if isinstance(actions, list) else [actions],
                               args.dry_run, args.expect_revision)
    print(json.dumps(result, indent=2))
    return 0 if result.get("applied") or result.get("dry_run") else 1


if __name__ == "__main__":
    raise SystemExit(main())
