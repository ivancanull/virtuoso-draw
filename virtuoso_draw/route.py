"""Plan one orthogonal wire for a connect action, or refuse and name the obstacle.

Candidates are straight, L, and Z paths between the two ends, optionally
leaving a pin by a short escape along its outward direction. A candidate is
rejected if it enters any symbol box, touches a pin that is not on the target
net, or touches another net's wire (which would join the nets). Crossing
another net's wire is allowed but costs extra.
"""

from __future__ import annotations

from typing import Any

from .connectivity import _segment_enters_box, _segment_touches_box, derive_netlist, port_figures
from .edit import ESCAPE, _on_segment, _same
from .geometry import symbol_key
from .model import GRID, ActionError, DIRECTIONS, is_pin_lead, parse_pin, pin_table, ref_key, ref_name, placed_box, resolve_wires, snap

MAX_TARGETS = 16


def _target(editor: Any, value: Any, table: dict, derived: dict) -> dict[str, Any]:
    if isinstance(value, str):
        value = {"pin": value} if "." in value or value.startswith("port:") else {"net": value}
    if "pin" in value or "instance" in value or "port" in value:
        ref = editor.pin(value["pin"] if "pin" in value else value)
        info = table[ref_key(ref)]
        net = (ref["port"] if "port" in ref
               else derived["terminals"].get(ref["instance"], {}).get(ref["terminal"]))
        return {"kind": "pin", "ref": ref, "at": info["at"], "dir": info["direction"], "net": net,
                "name": ref_name(ref), "declared": {info["declared"]} - {None}}
    if "net" in value:
        name = value["net"]
        if name in derived["nets"] or name in derived["wire_nets"]:  # pins on it, or drawn wire only (a trunk)
            members = set(derived["nets"].get(name, []))
            declared = {v["declared"] for v in table.values() if v["pin"] in members} - {None}
            return {"kind": "net", "net": name, "declared": declared}
        # A declared net name that is drawn but not yet labelled: find it through its pins.
        drawn = sorted({derived["terminals"].get(i["name"], {}).get(t)
                        for i in editor.circuit["instances"] for t, n in i.get("terms", {}).items() if n == name} - {None},
                       key=lambda n: -len(derived["nets"].get(n, [])))
        drawn = [n for n in drawn if len(derived["nets"].get(n, [])) > 1 or n in derived["wire_nets"]]
        if not drawn:
            raise ActionError("unknown_net", f"no drawn wire or pin group carries net {name!r} yet",
                              "connect two of its pins first, or connect to one of its pins directly")
        return {"kind": "net", "net": drawn[0], "declared": {name}}
    if "point" in value:
        return {"kind": "point", "at": editor._point(value["point"], "point"), "net": None}
    raise ActionError("bad_target", f"unknown connect target {value!r}", 'use "R1.PLUS", {"net": "vout"} or {"point": [x, y]}')


def _net_points(net: str, start: list[float], derived: dict, anchors: dict, wires: list[dict]) -> list[list[float]]:
    """Places a new wire may end on to join a net: its pins, wire corners, and perpendicular feet."""
    points = [anchors[ref_key(parse_pin(m))] for m in derived["nets"].get(net, []) if ref_key(parse_pin(m)) in anchors]
    for index, wire in enumerate(wires):
        if derived["wire_nets"][index] != net:
            continue
        pts = wire["points"]
        points.extend(pts)
        for a, b in zip(pts, pts[1:]):
            horizontal = abs(a[1] - b[1]) < 1e-9
            base = start[0] if horizontal else start[1]
            for k in (0, 1, -1, 2, -2, 4, -4):
                v = base + k * 2 * GRID
                lo, hi = (min(a[0], b[0]), max(a[0], b[0])) if horizontal else (min(a[1], b[1]), max(a[1], b[1]))
                v = snap(min(max(v, lo), hi))
                foot = [v, a[1]] if horizontal else [a[0], v]
                if _on_segment(foot, a, b):
                    points.append(foot)
    unique = []
    for p in points:
        if not any(_same(p, q) for q in unique):
            unique.append(p)
    return sorted(unique, key=lambda p: abs(p[0] - start[0]) + abs(p[1] - start[1]))[:MAX_TARGETS]


def _middles(a: list[float], b: list[float]) -> list[list[list[float]]]:
    if abs(a[0] - b[0]) < 1e-9 or abs(a[1] - b[1]) < 1e-9:
        return [[]]
    xm, ym = snap((a[0] + b[0]) / 2), snap((a[1] + b[1]) / 2)
    return [[[b[0], a[1]]], [[a[0], b[1]]], [[xm, a[1]], [xm, b[1]]], [[a[0], ym], [b[0], ym]]]


def _clean(points: list[list[float]]) -> list[list[float]]:
    out: list[list[float]] = []
    for p in points:
        if out and _same(out[-1], p):
            continue
        out.append([round(p[0], 6), round(p[1], 6)])
    i = 1
    while i < len(out) - 1:
        a, b, c = out[i - 1], out[i], out[i + 1]
        if (abs(a[0] - b[0]) < 1e-9 and abs(b[0] - c[0]) < 1e-9) or (abs(a[1] - b[1]) < 1e-9 and abs(b[1] - c[1]) < 1e-9):
            del out[i]
        else:
            i += 1
    return out


def _escape(point: list[float], direction: str) -> list[float]:
    dx, dy = DIRECTIONS[direction]
    return [point[0] + dx * ESCAPE, point[1] + dy * ESCAPE]


def _detours(point: list[float], direction: str | None, box: list[float] | None) -> list[list[list[float]]]:
    """U-shaped exits for a pin that faces away from where it must go: out, then sideways past its part's box."""
    if not direction or box is None:
        return []
    dx, dy = DIRECTIONS[direction]
    x0, y0, x1, y1 = box
    out = []
    for step in (ESCAPE, 2 * ESCAPE, 3 * ESCAPE):
        q = [snap(point[0] + dx * step), snap(point[1] + dy * step)]
        for margin in (ESCAPE, 2 * ESCAPE):
            if dx == 0:  # leaving vertically: side-step left or right of the box
                sides = [[snap(x0 - margin), q[1]], [snap(x1 + margin), q[1]]]
            else:        # leaving horizontally: side-step below or above the box
                sides = [[q[0], snap(y0 - margin)], [q[0], snap(y1 + margin)]]
            out += [[point, q, r] for r in sides]
    return out


def _leads(table: dict) -> dict[str, list[tuple[list[float], str]]]:
    """Per instance: its pins and their outward directions (a lead from a pin may cross its own box)."""
    leads: dict[str, list[tuple[list[float], str]]] = {}
    for (inst, _), info in table.items():
        leads.setdefault(inst, []).append((info["at"], info["direction"]))
    return leads


def _violations(path: list[list[float]], nets: set[str], allowed_pins: set[str], ctx: dict) -> list[dict[str, Any]]:
    found = []
    segments = list(zip(path, path[1:]))
    for a, b in segments:
        if not (abs(a[0] - b[0]) < 1e-9 or abs(a[1] - b[1]) < 1e-9):
            found.append({"reason": "not_orthogonal", "at": a})
        for name, box in ctx["boxes"].items():
            if _segment_enters_box(tuple(a), tuple(b), box, 0.02) and not is_pin_lead(a, b, ctx["leads"].get(name, [])):
                found.append({"reason": "passes_through_symbol", "object": name, "at": [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2]})
    for name, (box, port_net) in ctx.get("port_figures", {}).items():
        if f"port:{name}" in allowed_pins or port_net in nets:
            continue
        if any(_segment_touches_box(tuple(a), tuple(b), box, 1e-9) for a, b in segments):
            found.append({"reason": "touches_pin_figure", "object": f"port:{name}", "at": [(box[0] + box[2]) / 2, (box[1] + box[3]) / 2]})
    for pin, point in ctx["pins"].items():
        if pin in allowed_pins:
            continue
        if any(_on_segment(point, a, b) for a, b in segments):
            found.append({"reason": "touches_pin", "object": pin, "at": point})
    for index, wire in enumerate(ctx["wires"]):
        wire_net = ctx["derived"]["wire_nets"][index]
        if wire_net in nets:
            continue
        pts = wire["points"]
        wire_id = wire.get("id", f"#{index}")
        hit = next((p for p in path if any(_on_segment(p, a, b) for a, b in zip(pts, pts[1:]))), None)
        hit = hit or next((p for p in (pts[0], pts[-1]) if any(_on_segment(p, a, b) for a, b in segments)), None)
        if hit is not None:
            found.append({"reason": "touches_other_net_wire", "object": f"wire {wire_id} ({wire_net})", "at": hit})
    return found


def _crossings(path: list[list[float]], nets: set[str], ctx: dict) -> int:
    count = 0
    for index, wire in enumerate(ctx["wires"]):
        if ctx["derived"]["wire_nets"][index] in nets:
            continue
        pts = wire["points"]
        for a, b in zip(path, path[1:]):
            for c, d in zip(pts, pts[1:]):
                horizontal = abs(a[1] - b[1]) < 1e-9
                if horizontal and abs(c[0] - d[0]) < 1e-9:
                    if min(a[0], b[0]) < c[0] < max(a[0], b[0]) and min(c[1], d[1]) < a[1] < max(c[1], d[1]):
                        count += 1
                elif not horizontal and abs(c[1] - d[1]) < 1e-9:
                    if min(c[0], d[0]) < a[0] < max(c[0], d[0]) and min(a[1], b[1]) < c[1] < max(a[1], b[1]):
                        count += 1
    return count


def _overlap(path: list[list[float]], nets: set[str], ctx: dict) -> float:
    """Length of the path that runs on top of wires it is allowed to touch (redundant ink)."""
    total = 0.0
    for index, wire in enumerate(ctx["wires"]):
        if ctx["derived"]["wire_nets"][index] not in nets:
            continue
        pts = wire["points"]
        for a, b in zip(path, path[1:]):
            for c, d in zip(pts, pts[1:]):
                if abs(a[1] - b[1]) < 1e-9 and abs(c[1] - d[1]) < 1e-9 and abs(a[1] - c[1]) < 1e-9:
                    total += max(0.0, min(max(a[0], b[0]), max(c[0], d[0])) - max(min(a[0], b[0]), min(c[0], d[0])))
                elif abs(a[0] - b[0]) < 1e-9 and abs(c[0] - d[0]) < 1e-9 and abs(a[0] - c[0]) < 1e-9:
                    total += max(0.0, min(max(a[1], b[1]), max(c[1], d[1])) - max(min(a[1], b[1]), min(c[1], d[1])))
    return total


def _cost(path: list[list[float]], start_dir: str | None, end_dir: str | None, crossings: int,
          overlap: float = 0.0) -> float:
    length = sum(abs(a[0] - b[0]) + abs(a[1] - b[1]) for a, b in zip(path, path[1:]))
    cost = length + 0.25 * (len(path) - 2) + 1.0 * crossings + 4.0 * overlap

    def leaves_wrong(p: list[float], q: list[float], direction: str | None) -> bool:
        if direction is None:
            return False
        dx, dy = DIRECTIONS[direction]
        return (q[0] - p[0]) * dx + (q[1] - p[1]) * dy <= 1e-9

    if leaves_wrong(path[0], path[1], start_dir):
        cost += 0.5
    if leaves_wrong(path[-1], path[-2], end_dir):
        cost += 0.5
    return cost


def path_violations(editor: Any, path: list[list[float]], net: str, allowed_pins: set[str]) -> list[dict[str, Any]]:
    """Check a proposed path (e.g. a label stub) with the same rules the router uses."""
    symbols = editor.symbols()
    table = pin_table(editor.circuit, symbols)
    derived = derive_netlist(editor.circuit, symbols)
    wires, _ = resolve_wires(editor.circuit, {k: v["at"] for k, v in table.items()})
    ctx = {"boxes": {i["name"]: placed_box(i, symbols[symbol_key(i)]) for i in editor.circuit["instances"]},
           "port_figures": {n: (b, editor.circuit["ports"][n].get("net", n))
                            for n, b in port_figures(editor.circuit, symbols).items()},
           "pins": {v["pin"]: v["at"] for v in table.values()}, "wires": wires, "derived": derived,
           "leads": _leads(table)}
    owner = next(iter(allowed_pins))
    if owner.startswith("port:"):
        owner_net = owner[5:]
    else:
        instance, terminal = owner.split(".", 1)
        owner_net = derived["terminals"].get(instance, {}).get(terminal)
    own_nets = {net} | {n for n in [owner_net] if n}
    return _violations(path, own_nets, allowed_pins | set(derived["nets"].get(net, [])), ctx)


def _physically_joined(editor: Any, start: dict[str, Any], end: dict[str, Any]) -> bool:
    """True when the two ends already share wires (labels ignored)."""
    import copy

    from .edit import check

    unlabeled = copy.deepcopy(editor.circuit)
    unlabeled["routing"]["labels"] = []
    terminals = check(unlabeled, editor.symbol_root)["terminals"]

    def net(target: dict[str, Any]) -> str | None:
        ref = target.get("ref") or {}
        if "port" in ref:
            return None
        return terminals.get(ref.get("instance"), {}).get(ref.get("terminal")) if ref else None

    if end["kind"] == "net":
        return False  # a net target means "join the net's wiring"; the router handles T-joins
    a, b = net(start), net(end)
    return a is not None and a == b  # labels removed, so a shared group means shared wires


def plan_connection(editor: Any, action: dict[str, Any]) -> None:
    symbols = editor.symbols()
    table = pin_table(editor.circuit, symbols)
    derived = derive_netlist(editor.circuit, symbols)
    anchors = {key: value["at"] for key, value in table.items()}
    wires, _ = resolve_wires(editor.circuit, {k: v for k, v in anchors.items()})
    start = _target(editor, action["from"], table, derived)
    end = _target(editor, action["to"], table, derived)
    if start["kind"] == "net":
        start, end = end, start
    if start["kind"] == "net":
        raise ActionError("bad_target", "connect needs at least one pin or point end")

    def named(net: str | None) -> bool:
        return bool(net) and not net.startswith("net_auto_")

    end_net = end["net"] if end["kind"] != "net" else end["net"]
    if start.get("net") and start["net"] == end_net and _physically_joined(editor, start, end):
        editor.notes.append(f"{start.get('name')} is already wired to {end.get('name', end_net)}; nothing added")
        return
    # Pins declared on different nets must never be joined, whether or not they are wired yet.
    clash = start.get("declared", set()) and end.get("declared", set()) and start["declared"] != end["declared"]
    if clash:
        raise ActionError("would_short", f"{start.get('name', 'start')} is declared on {', '.join(sorted(start['declared']))} "
                          f"but {end.get('name', end_net)} is on {', '.join(sorted(end['declared']))}",
                          "connect it to a pin or wire of its own net", [start.get("name", ""), end.get("name", end_net or "")])
    if named(start.get("net")) and named(end_net) and start["net"] != end_net:
        raise ActionError("would_short", f"{start.get('name', 'start')} is on {start['net']} but the target is on {end_net}",
                          "this would join two named nets; delete the existing connection first if that is intended",
                          [start.get("name", ""), end_net])
    net = end_net if named(end_net) else start.get("net")
    ctx = {"boxes": {i["name"]: placed_box(i, symbols[symbol_key(i)]) for i in editor.circuit["instances"]},
           "port_figures": {n: (b, editor.circuit["ports"][n].get("net", n))
                            for n, b in port_figures(editor.circuit, symbols).items()},
           "pins": {v["pin"]: v["at"] for v in table.values()}, "wires": wires, "derived": derived,
           "leads": _leads(table)}
    allowed = {start.get("name"), end.get("name")} | set(derived["nets"].get(net, []) if net else [])
    # The start pin's existing net members are also safe to touch.
    if start.get("net"):
        allowed |= set(derived["nets"].get(start["net"], []))
    own_nets = {n for n in (net, end_net, start.get("net")) if n}
    if end_net:
        allowed |= set(derived["nets"].get(end_net, []))

    if end["kind"] == "net":
        ends = [{"at": p, "dir": None, "ref": None} for p in _net_points(end["net"], start["at"], derived, anchors, wires)
                if not _same(p, start["at"])]  # never the start itself (a pin is a member of its own net)
    else:
        ends = [{"at": end["at"], "dir": end.get("dir"), "ref": end.get("ref")}]
        # A pin already wired into its net may also be reached by a T-join on that net's wire.
        # Only when the pin is already wired; otherwise the named pin itself must be reached.
        pin_wired = any(_same(w["points"][0], end["at"]) or _same(w["points"][-1], end["at"]) for w in wires)
        if end["kind"] == "pin" and pin_wired and end.get("net") and any(n == end["net"] for n in derived["wire_nets"]):
            ends += [{"at": p, "dir": None, "ref": None, "tap": True}
                     for p in _net_points(end["net"], start["at"], derived, anchors, wires)
                     if not _same(p, end["at"])]
    via = [editor._point(p, "via") for p in action.get("via", [])]
    best, best_bad = None, None

    def owner_box(ref: Any) -> list[float] | None:
        return ctx["boxes"].get(ref.get("instance")) if isinstance(ref, dict) else None

    def search(detour: bool) -> None:
        nonlocal best, best_bad
        for target in ends:
            heads = [[start["at"]]] + ([[start["at"], _escape(start["at"], start["dir"])]] if start["kind"] == "pin" else [])
            tails = [[target["at"]]] + ([[_escape(target["at"], target["dir"]), target["at"]]] if target["dir"] else [])
            if detour:  # only when nothing simpler was clean
                heads = _detours(start["at"], start.get("dir"), owner_box(start.get("ref"))) + heads
                tails = tails + [list(reversed(d)) for d in _detours(target["at"], target["dir"], owner_box(target.get("ref")))]
            for head in heads:
                for tail in tails:
                    stops = [head[-1]] + via + [tail[0]]
                    chains = [[]]
                    for a, b in zip(stops, stops[1:]):
                        options = _middles(a, b) if not via else _middles(a, b)[:2]
                        chains = [c + m + [b] for c in chains for m in options][:64]
                    for chain in chains:
                        path = _clean(head + chain[:-1] + tail if chain else head + tail)
                        if len(path) < 2:
                            continue
                        bad = _violations(path, own_nets, allowed, ctx)
                        if bad:
                            if best_bad is None or len(bad) < len(best_bad[1]):
                                best_bad = (path, bad)
                            continue
                        cost = _cost(path, start.get("dir"), target["dir"], _crossings(path, own_nets, ctx),
                                     _overlap(path, own_nets, ctx))
                        if best is None or cost < best[0]:
                            best = (cost, path, target)

    search(False)
    if best is None and not via:
        search(True)
    if best is None:
        reasons = best_bad[1] if best_bad else []
        objects = sorted({r.get("object", "") for r in reasons} - {""})
        first = reasons[0] if reasons else {"reason": "no_candidate", "at": start["at"]}
        raise ActionError("no_route", f"no clean orthogonal path: {first['reason']} at {first['at']}",
                          "add via waypoints around the obstacle, move a part, or use a net label instead",
                          objects)
    _, path, target = best
    points: list = [path[0] if start["kind"] == "point" else start["ref"]] + path[1:-1]
    points.append(target["ref"] if target["ref"] else path[-1])
    wire = {"id": editor._next_id("w", editor.wires), "points": points}
    if action.get("net") or named(net):
        wire["net"] = action.get("net") or net
    editor.wires.append(wire)
    editor.changed.add(wire["id"])
