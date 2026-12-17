"""Route a layout's declared connections: the LLM decides intent, the router draws geometry.

The layout's `route` list holds connections. Each joins two endpoints on ONE metal layer; every layer change is a
via the LLM (or a person) placed, so the router never adds vias. A connection is found by A* on that layer's
routing tracks (pitch = minimum width + minimum spacing, plus the endpoints' own x and y), with a penalty per
bend. Other nets' shapes on the layer are obstacles, grown by the width-dependent minimum spacing and half the
wire width, so a found centre line keeps its distance. Width and spacing come from the technology cache
(`vdraw layout setup`); the router uses them to route, it does not check rules (Calibre does).

  {"id": "c1", "net": "out", "layer": "M2", "width": 0.4, "from": {"via": "v1"}, "to": {"pin": "OUT"}}

Endpoints: {"via": ID} (the via must join the layer), {"pin": NET} (a top-level pin on the layer),
{"xy": [x, y]}. The result is written to routing.paths with "routed": ID and the intent's hash; a refused
connection returns a receipt naming what blocks it and what to change.
"""

from __future__ import annotations

from collections import defaultdict
import hashlib
import heapq
import json
import math
from typing import Any

from .layout import instance_geometry, path_boxes, units, via_geometry

BEND_COST = 2.0  # in pitches: a bend costs as much as two tracks of length
MAX_DETOUR = 2.0  # a route longer than this times the direct (Manhattan) distance, plus two tracks, is refused:
                  # on an analog net a long detour is a different circuit, so the LLM should decide (a via, a layer)


def _grid_up(value: float, step: float) -> float:
    return math.ceil(value / step - 1e-9) * step


def spacing(rule: dict[str, Any] | None, width_a: float, width_b: float) -> float:
    """Minimum spacing between two shapes of these widths (largest table entry both widths reach)."""
    if not rule:
        return 0.0
    value = float(rule.get("default", 0.0))
    for w1, w2, s in rule.get("table", []):
        if (width_a >= w1 and width_b >= w2) or (width_b >= w1 and width_a >= w2):
            value = max(value, s)
    return value


def intent_hash(connection: dict[str, Any], ends: tuple[list[float], list[float]]) -> str:
    """What a routed path was made from: the connection and where its ends were. A change makes it stale."""
    data = {k: connection.get(k) for k in ("net", "layer", "width", "end")} | {"ends": ends}
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:16]


# ---------------------------------------------------------------- endpoints and obstacles

def resolve_end(end: dict[str, Any], layout: dict[str, Any], tech: dict[str, Any], layer: str) -> tuple[list[float] | None, str | None, str | None]:
    """(point, net it belongs to, problem) for one endpoint on a layer."""
    routing = layout.get("routing", {})
    if "via" in end:
        via = next((v for v in routing.get("vias", []) if v.get("id") == end["via"]), None)
        if via is None:
            return None, None, f"no via {end['via']!r}"
        definition = tech.get("vias", {}).get(via.get("def"), {})
        if layer not in (definition.get("layer1"), definition.get("layer2")):
            return None, None, (f"via {end['via']} ({via.get('def')}) joins {definition.get('layer1')} and "
                                f"{definition.get('layer2')}, not {layer}")
        return [float(via["xy"][0]), float(via["xy"][1])], via.get("net"), None
    if "pin" in end:
        pin = next((p for p in layout.get("pins", []) if p.get("net") == end["pin"]), None)
        if pin is None:
            return None, None, f"no top-level pin {end['pin']!r}"
        if pin.get("layer") != layer:
            return None, None, f"pin {end['pin']} is on {pin.get('layer')}, not {layer}; place a via"
        (x0, y0), (x1, y1) = pin["box"]
        return [(x0 + x1) / 2, (y0 + y1) / 2], pin.get("net"), None
    if "instance" in end:
        inst = next((i for i in layout.get("instances", []) if i.get("name") == end["instance"]), None)
        if inst is None:
            return None, None, f"no instance {end['instance']!r}"
        shape = instance_geometry(inst, tech)
        if shape is None:
            return None, None, f"instance {end['instance']} has no layout inventory for its parameters"
        pins = [p for p in shape["pins"] if p["terminal"] == end.get("terminal") and p["layer"] == layer]
        if not pins:
            layers = sorted({p["layer"] for p in shape["pins"] if p["terminal"] == end.get("terminal")})
            return None, None, (f"{end['instance']}.{end.get('terminal')} has no pin on {layer} (it has: {layers or 'none'}); "
                                "place a via to reach it")
        index = int(end.get("index", 0))
        if not 0 <= index < len(pins):
            return None, None, f"{end['instance']}.{end.get('terminal')} has {len(pins)} pins on {layer}; index 0..{len(pins) - 1}"
        (x0, y0), (x1, y1) = pins[index]["box"]
        return [(x0 + x1) / 2, (y0 + y1) / 2], pins[index]["net"], None
    if "xy" in end:
        return [float(end["xy"][0]), float(end["xy"][1])], None, None
    return None, None, "an endpoint is {\"via\": ID}, {\"pin\": NET}, {\"instance\": NAME, \"terminal\": T} or {\"xy\": [x, y]}"


def obstacles(layout: dict[str, Any], tech: dict[str, Any], layer: str, net: str,
              skip_routed: str | None = None) -> list[dict[str, Any]]:
    """Every shape on `layer` that is not on `net`: its box, width (for spacing) and a name for receipts.

    A shape without a declared net is an obstacle too: the router cannot know it is safe to touch.
    """
    found = []
    routing = layout.get("routing", {})

    def add(kind: str, ident: Any, shape_net: Any, box: list[list[float]], width: float) -> None:
        if shape_net == net:
            return
        (x0, y0), (x1, y1) = box
        found.append({"what": f"{kind} {ident}", "net": shape_net, "width": width,
                      "box": (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))})

    for rect in routing.get("rects", []):
        if rect.get("layer") == layer:
            (x0, y0), (x1, y1) = rect["box"]
            add("rect", rect.get("id"), rect.get("net"), rect["box"], min(abs(x1 - x0), abs(y1 - y0)))
    for path in routing.get("paths", []):
        if path.get("layer") != layer or (skip_routed and path.get("routed") == skip_routed):
            continue
        pts = [[float(x), float(y)] for x, y in path["points"]]
        for box in path_boxes(pts, float(path["width"]), path.get("end", "truncate")):
            add("path", path.get("id"), path.get("net"), box, float(path["width"]))
    for via in routing.get("vias", []):
        shape = via_geometry(via, tech)
        for item in (shape or {}).get("layers", []):
            if item["layer"] == layer:
                (x0, y0), (x1, y1) = item["box"]
                add("via", via.get("id"), via.get("net"), item["box"], min(x1 - x0, y1 - y0))
    for inst in layout.get("instances", []):
        shape = instance_geometry(inst, tech)
        if not shape:
            continue
        pins = [p for p in shape["pins"] if p["layer"] == layer]
        for group in shape["layers"]:
            if group["layer"] != layer or group["purpose"] != "drawing":
                continue
            for item in group["shapes"]:
                box = item.get("box") or _points_box(item["points"])
                # A device shape touching one of its own pin figures carries that terminal's net (e.g. the gate
                # poly between the two gate pins); any other device shape is an obstacle of unknown net.
                owner = next((p for p in pins if _touch(p["box"], box)), None)
                (x0, y0), (x1, y1) = box
                add("device", f"{inst['name']}.{owner['terminal'] if owner else '?'}", owner["net"] if owner else None,
                    box, min(x1 - x0, y1 - y0))
    for pin in layout.get("pins", []):
        if pin.get("layer") == layer:
            (x0, y0), (x1, y1) = pin["box"]
            add("pin", pin.get("net"), pin.get("net"), pin["box"], min(abs(x1 - x0), abs(y1 - y0)))
    return found


def _points_box(points: list[list[float]]) -> list[list[float]]:
    return [[min(p[0] for p in points), min(p[1] for p in points)], [max(p[0] for p in points), max(p[1] for p in points)]]


def _touch(a: list[list[float]], b: list[list[float]]) -> bool:
    return a[0][0] <= b[1][0] and b[0][0] <= a[1][0] and a[0][1] <= b[1][1] and b[0][1] <= a[1][1]


# ---------------------------------------------------------------- search

class _Blocked:
    """Obstacles grown by spacing + half width, bucketed so a segment test looks only at nearby ones."""

    def __init__(self, items: list[dict[str, Any]], rule: dict[str, Any] | None, width: float, cell: float) -> None:
        self.cell = cell
        self.items = []
        self.buckets: dict[tuple[int, int], list[int]] = defaultdict(list)
        for item in items:
            grow = spacing(rule, width, item["width"]) + width / 2
            x0, y0, x1, y1 = item["box"]
            box = (x0 - grow, y0 - grow, x1 + grow, y1 + grow)
            self.items.append({**item, "keepout": box})
            for key in self._keys(box):
                self.buckets[key].append(len(self.items) - 1)

    def _keys(self, box: tuple[float, float, float, float]) -> list[tuple[int, int]]:
        x0, y0, x1, y1 = box
        c = self.cell
        return [(i, j) for i in range(int(x0 // c), int(x1 // c) + 1) for j in range(int(y0 // c), int(y1 // c) + 1)]

    def hits(self, a: tuple[float, float], b: tuple[float, float]) -> list[int]:
        """Obstacles whose keep-out the centre-line segment a-b enters (touching the edge is allowed)."""
        eps = 1e-9
        box = (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
        seen, out = set(), []
        for key in self._keys(box):
            for index in self.buckets.get(key, ()):
                if index in seen:
                    continue
                seen.add(index)
                x0, y0, x1, y1 = self.items[index]["keepout"]
                if box[0] < x1 - eps and box[2] > x0 + eps and box[1] < y1 - eps and box[3] > y0 + eps:
                    out.append(index)
        return sorted(out)


def _search(start: tuple[float, float], goal: tuple[float, float], blocked: _Blocked,
            xs: list[float], ys: list[float], pitch: float) -> list[tuple[float, float]] | None:
    """A* over the track grid; state is (column, row, direction). Returns centre-line points or None."""
    xi, yi = {x: i for i, x in enumerate(xs)}, {y: i for i, y in enumerate(ys)}
    s, g = (xi[start[0]], yi[start[1]]), (xi[goal[0]], yi[goal[1]])
    heuristic = lambda i, j: abs(xs[i] - goal[0]) + abs(ys[j] - goal[1])
    bend = BEND_COST * pitch
    frontier = [(heuristic(*s), 0.0, s[0], s[1], -1)]
    best: dict[tuple[int, int, int], float] = {(s[0], s[1], -1): 0.0}
    came: dict[tuple[int, int, int], tuple[int, int, int]] = {}
    free: dict[tuple[int, int, int, int], bool] = {}
    while frontier:
        _, cost, i, j, d = heapq.heappop(frontier)
        if (i, j) == g:
            node, points = (i, j, d), []
            while node in came:
                points.append((xs[node[0]], ys[node[1]]))
                node = came[node]
            points.append(start)
            return _corners(points[::-1])
        if cost > best.get((i, j, d), math.inf):
            continue
        for nd, (di, dj) in enumerate(((1, 0), (-1, 0), (0, 1), (0, -1))):
            ni, nj = i + di, j + dj
            if not (0 <= ni < len(xs) and 0 <= nj < len(ys)):
                continue
            edge = (min(i, ni), min(j, nj), max(i, ni), max(j, nj))
            if edge not in free:
                free[edge] = not blocked.hits((xs[i], ys[j]), (xs[ni], ys[nj]))
            if not free[edge]:
                continue
            step = abs(xs[ni] - xs[i]) + abs(ys[nj] - ys[j])
            new = cost + step + (bend if d not in (-1, nd) else 0.0)
            state = (ni, nj, nd)
            if new < best.get(state, math.inf) - 1e-12:
                best[state] = new
                came[state] = (i, j, d)
                heapq.heappush(frontier, (new + heuristic(ni, nj), new, ni, nj, nd))
    return None


def _corners(points: list[tuple[float, float]]) -> list[list[float]]:
    """Drop points that are not corners (straight through), so the path matches what Virtuoso keeps."""
    out = [list(points[0])]
    for p, q in zip(points[1:], points[2:]):
        a = out[-1]
        if not ((a[0] == p[0] == q[0]) or (a[1] == p[1] == q[1])):
            out.append(list(p))
    out.append(list(points[-1]))
    return out


def _tracks(low: float, high: float, pitch: float, extra: list[float], grid: float) -> list[float]:
    first = math.floor(low / pitch) * pitch
    values = {round(first + k * pitch, 9) for k in range(int((high - first) / pitch) + 2)}
    values |= {round(v, 9) for v in extra}
    return sorted(v for v in values if units(v, grid) is not None)


# ---------------------------------------------------------------- routing a layout

def route(layout: dict[str, Any], tech: dict[str, Any], grid: float,
          only: set[str] | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Route the layout's connections in order. Returns the new layout and one receipt per connection.

    Paths the router made earlier for a connection it routes again are replaced; hand-drawn paths are never
    touched. A connection routed later sees earlier ones as obstacles (other nets) or as its own net.
    """
    layout = json.loads(json.dumps(layout))
    routing = layout.setdefault("routing", {})
    routing.setdefault("paths", [])
    receipts = []
    for connection in layout.get("route", []):
        cid = connection.get("id")
        if only and cid not in only:
            continue
        receipt = route_one(layout, tech, grid, connection)
        receipts.append(receipt)
        routing["paths"] = [p for p in routing["paths"] if p.get("routed") != cid]
        if receipt["status"] == "routed":
            routing["paths"].append(receipt["path"])
    return layout, receipts


def route_one(layout: dict[str, Any], tech: dict[str, Any], grid: float, connection: dict[str, Any]) -> dict[str, Any]:
    cid, net, layer = connection.get("id"), connection.get("net"), connection.get("layer")
    refuse = lambda problem, fix, **extra: {"id": cid, "status": "refused", "problem": problem, "fix": fix, **extra}
    rule = tech.get("rules", {}).get(layer)
    if not rule or "minWidth" not in rule:
        return refuse(f"no width or spacing rule for layer {layer!r}", "route on a metal layer; rerun vdraw layout setup")
    width = float(connection.get("width") or _grid_up(rule["minWidth"], 2 * grid))
    if width < rule["minWidth"] - 1e-9 or units(width / 2, grid) is None:
        return refuse(f"width {width} is below {rule['minWidth']} or its half is off the {grid} um grid",
                      f"use a multiple of {2 * grid} of at least {rule['minWidth']}")
    ends, nets = [], set()
    for side in ("from", "to"):
        point, end_net, problem = resolve_end(connection.get(side) or {}, layout, tech, layer)
        if problem:
            return refuse(f"{side}: {problem}", "fix the endpoint in the connection")
        if any(units(v, grid) is None for v in point):
            return refuse(f"{side} point {point} is off the {grid} um grid", "move that via or pin onto the grid")
        if end_net and end_net != net:
            return refuse(f"{side} belongs to net {end_net}, the connection is {net}", "connect endpoints of one net")
        ends.append(point)
    if ends[0] == ends[1]:
        return refuse("both ends are the same point", "nothing to route; remove the connection")

    items = obstacles(layout, tech, layer, net, skip_routed=cid)
    pitch = _grid_up(rule["minWidth"] + spacing(rule.get("minSpacing"), rule["minWidth"], rule["minWidth"]), grid)
    blocked = _Blocked(items, rule.get("minSpacing"), width, cell=max(pitch * 8, 1.0))
    for side, point in zip(("from", "to"), ends):
        inside = blocked.hits((point[0], point[1]), (point[0], point[1]))
        inside = [i for i in inside if _contains(blocked.items[i]["keepout"], point)]
        if inside:
            what = ", ".join(f"{blocked.items[i]['what']} (net {blocked.items[i]['net']})" for i in inside)
            return refuse(f"{side} end {point} is too close to {what} for a {width} um {layer} wire",
                          "move the endpoint, or narrow the wire", blockers=[blocked.items[i]["what"] for i in inside])

    boxes = [i["keepout"] for i in blocked.items]
    lo_x = min([p[0] for p in ends] + [b[0] for b in boxes]) - 4 * pitch
    hi_x = max([p[0] for p in ends] + [b[2] for b in boxes]) + 4 * pitch
    lo_y = min([p[1] for p in ends] + [b[1] for b in boxes]) - 4 * pitch
    hi_y = max([p[1] for p in ends] + [b[3] for b in boxes]) + 4 * pitch
    xs = _tracks(lo_x, hi_x, pitch, [ends[0][0], ends[1][0]], grid)
    ys = _tracks(lo_y, hi_y, pitch, [ends[0][1], ends[1][1]], grid)
    points = _search((ends[0][0], ends[0][1]), (ends[1][0], ends[1][1]), blocked, xs, ys, pitch)
    direct = abs(ends[1][0] - ends[0][0]) + abs(ends[1][1] - ends[0][1])
    straight = blocked.hits((ends[0][0], ends[0][1]), (ends[1][0], ends[0][1])) + \
        blocked.hits((ends[1][0], ends[0][1]), (ends[1][0], ends[1][1]))
    names = sorted({blocked.items[i]["what"] for i in straight}) or sorted({i["what"] for i in blocked.items})[:5]
    if points is None:
        return refuse(f"no {layer} route from {ends[0]} to {ends[1]} keeps clear of the other nets",
                      "move a via or pin, or route part of the way on another layer through a via you place",
                      blockers=names)
    length = sum(abs(b[0] - a[0]) + abs(b[1] - a[1]) for a, b in zip(points, points[1:]))
    limit = float(connection.get("max_detour", MAX_DETOUR)) * direct + 2 * pitch
    if length > limit + 1e-9:
        return refuse(f"the only {layer} route is {length:.3f} um long, {length / direct:.1f} times the direct "
                      f"{direct:.3f} um (limit {limit:.3f} um)",
                      "cross the blocking net on another layer through vias you place, or move an endpoint; "
                      'set "max_detour" on the connection if the long route is intended',
                      blockers=names, length=round(length, 6))
    path = {"id": f"route_{cid}", "layer": layer, "purpose": "drawing", "net": net, "width": width,
            "end": connection.get("end", "truncate"), "points": points, "routed": cid,
            "intent": intent_hash(connection, (ends[0], ends[1]))}
    return {"id": cid, "status": "routed", "path": path, "length": round(length, 6), "bends": len(points) - 2,
            "detour": round(length / direct, 3)}


def _contains(box: tuple[float, float, float, float], point: list[float]) -> bool:
    eps = 1e-9
    return box[0] + eps < point[0] < box[2] - eps and box[1] + eps < point[1] < box[3] - eps


def check_routes(layout: dict[str, Any], tech: dict[str, Any] | None) -> list[dict[str, str]]:
    """Offline check of the route list: ids, endpoints, and whether each connection's path is current."""
    issues = []
    issue = lambda where, problem, fix: issues.append({"where": where, "problem": problem, "fix": fix})
    connections = layout.get("route", [])
    ids = [c.get("id") for c in connections]
    for duplicate in sorted({i for i in ids if i and ids.count(i) > 1}):
        issue(f"route {duplicate}", "id used more than once", "give every connection its own id")
    routed = {p.get("routed"): p for p in layout.get("routing", {}).get("paths", []) if p.get("routed")}
    for connection in connections:
        where = f"route {connection.get('id')}"
        if tech is None:
            issue(where, "no technology cache", "run `vdraw layout setup` once with Virtuoso running")
            continue
        ends = []
        for side in ("from", "to"):
            point, _, problem = resolve_end(connection.get(side) or {}, layout, tech, connection.get("layer"))
            if problem:
                issue(where, f"{side}: {problem}", "fix the endpoint")
            ends.append(point)
        path = routed.get(connection.get("id"))
        if path is None:
            issue(where, "not routed yet", "run `vdraw layout route CELL`")
        elif None not in ends and path.get("intent") != intent_hash(connection, (ends[0], ends[1])):
            issue(where, "its path is stale: the connection or an endpoint moved since it was routed",
                  "run `vdraw layout route CELL` again")
    for cid in sorted(set(routed) - set(ids), key=str):
        issue(f"path route_{cid}", f"routed for connection {cid}, which no longer exists", "route again or delete it")
    return issues
