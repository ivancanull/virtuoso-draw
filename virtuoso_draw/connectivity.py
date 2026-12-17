"""Derive the electrical netlist from drawn geometry, with Virtuoso connection rules.

Rules:
- A wire endpoint connects to any wire it touches (endpoint or T-junction).
- A pin connects to a wire only at a wire endpoint; a pin lying on a wire's
  interior is reported and does not connect.
- Pins that touch each other connect (abutment).
- Two wire interiors that cross do not connect.
- An open wire end is reported only when no label names that wire's net.
- A net label names the wire under its point; a label within label_snap of a
  wire attaches with a warning (Virtuoso stores label attachment explicitly).
- Labels, top-level ports, and global terminals ("name!") with the same name
  are one net, even without a drawn connection.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from .geometry import symbol_key, terminal_anchors
from .model import anchor_map, is_pin_lead, pin_table, placed_box, resolve_wires

Point = tuple[float, float]


class _UnionFind:
    def __init__(self) -> None:
        self.parent: dict[str, str] = {}

    def add(self, node: str) -> None:
        self.parent.setdefault(node, node)

    def find(self, node: str) -> str:
        root = node
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[node] != root:
            self.parent[node], node = root, self.parent[node]
        return root

    def union(self, left: str, right: str) -> None:
        self.parent[self.find(left)] = self.find(right)


def _same(p: Point, q: Point, tol: float) -> bool:
    return abs(p[0] - q[0]) <= tol and abs(p[1] - q[1]) <= tol


def _on_segment(point: Point, start: Point, end: Point, tol: float) -> bool:
    (x, y), (x1, y1), (x2, y2) = point, start, end
    if abs((x2 - x1) * (y - y1) - (y2 - y1) * (x - x1)) > tol * max(1.0, abs(x2 - x1) + abs(y2 - y1)):
        return False
    return min(x1, x2) - tol <= x <= max(x1, x2) + tol and min(y1, y2) - tol <= y <= max(y1, y2) + tol


def _distance_to_segment(point: Point, start: Point, end: Point) -> float:
    (x, y), (x1, y1), (x2, y2) = point, start, end
    dx, dy = x2 - x1, y2 - y1
    length = dx * dx + dy * dy
    t = 0.0 if length == 0 else max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / length))
    return ((x - x1 - t * dx) ** 2 + (y - y1 - t * dy) ** 2) ** 0.5


def _interior_crossing(a: tuple[Point, Point], b: tuple[Point, Point], tol: float) -> Point | None:
    """Return the crossing point of two segments when neither touches at an endpoint."""
    (p1, p2), (q1, q2) = a, b
    d = (p2[0] - p1[0]) * (q2[1] - q1[1]) - (p2[1] - p1[1]) * (q2[0] - q1[0])
    if abs(d) <= tol:
        return None
    t = ((q1[0] - p1[0]) * (q2[1] - q1[1]) - (q1[1] - p1[1]) * (q2[0] - q1[0])) / d
    u = ((q1[0] - p1[0]) * (p2[1] - p1[1]) - (q1[1] - p1[1]) * (p2[0] - p1[0])) / d
    margin = 1e-9
    if margin < t < 1 - margin and margin < u < 1 - margin:
        return (p1[0] + t * (p2[0] - p1[0]), p1[1] + t * (p2[1] - p1[1]))
    return None


class _Buckets:
    """A coarse grid of cells for finding nearby items without comparing every pair.

    Each item is listed in every cell its box (grown by the tolerance) overlaps. A query returns candidate
    positions in their original order, so every exact test downstream runs in the same order as a full scan.
    """

    CELL = 1.0  # schematic units; symbols are a few units across

    def __init__(self, boxes: list[tuple[float, float, float, float]], grow: float) -> None:
        self.cells: dict[tuple[int, int], list[int]] = defaultdict(list)
        for position, box in enumerate(boxes):
            for key in self._keys(box, grow):
                self.cells[key].append(position)

    def _keys(self, box: tuple[float, float, float, float], grow: float) -> list[tuple[int, int]]:
        x0, y0, x1, y1 = box
        c = self.CELL
        return [(i, j) for i in range(int((x0 - grow) // c), int((x1 + grow) // c) + 1)
                for j in range(int((y0 - grow) // c), int((y1 + grow) // c) + 1)]

    def near(self, box: tuple[float, float, float, float], grow: float = 0.0) -> list[int]:
        found: set[int] = set()
        for key in self._keys(box, grow):
            found.update(self.cells.get(key, ()))
        return sorted(found)


def _segment_box(start: Point, end: Point) -> tuple[float, float, float, float]:
    return (min(start[0], end[0]), min(start[1], end[1]), max(start[0], end[0]), max(start[1], end[1]))


def _point_box(point: Point) -> tuple[float, float, float, float]:
    return (point[0], point[1], point[0], point[1])


def derive_netlist(
    circuit: dict[str, Any],
    symbols: dict[str, dict[str, Any]],
    tol: float = 1e-4,
    label_snap: float = 0.3,
) -> dict[str, Any]:
    routing = circuit.get("routing", {})
    labels = routing.get("labels", [])
    ports = circuit.get("ports", {})
    anchors = terminal_anchors(circuit["instances"], symbols)
    wires, issues = resolve_wires(circuit, anchor_map(circuit, symbols))
    uf = _UnionFind()

    segments: list[tuple[int, Point, Point]] = []
    for index, wire in enumerate(wires):
        node = f"w:{index}"
        uf.add(node)
        points = [tuple(map(float, point)) for point in wire["points"]]
        if len(points) < 2:
            issues.append({"severity": "error", "kind": "degenerate_wire", "wire": index})
        segments.extend((index, p, q) for p, q in zip(points, points[1:]))
    endpoints = [
        (index, tuple(map(float, wire["points"][position])))
        for index, wire in enumerate(wires) if len(wire["points"]) >= 2
        for position in (0, -1)
    ]

    # Indexes so each test looks only at nearby segments and points (same results, same order).
    near_segments = _Buckets([_segment_box(start, end) for _, start, end in segments], tol)
    near_endpoints = _Buckets([_point_box(point) for _, point in endpoints], tol)

    # Wire endpoints join every wire they touch, which covers corners and T-junctions.
    for index, point in endpoints:
        for position in near_segments.near(_point_box(point)):
            other, start, end = segments[position]
            if other != index and _on_segment(point, start, end, tol):
                uf.union(f"w:{index}", f"w:{other}")

    for anchor in anchors:
        uf.add(f"t:{anchor['instance']}.{anchor['terminal']}")
    for name, port in ports.items():
        if "placement" in port:
            uf.add(f"p:{name}")
    pin_points = [(f"t:{a['instance']}.{a['terminal']}", tuple(a["point"])) for a in anchors] + [
        (f"p:{name}", tuple(map(float, port["placement"]["xy"])))
        for name, port in ports.items() if "placement" in port
    ]
    near_pins = _Buckets([_point_box(point) for _, point in pin_points], tol)
    pin_touch: dict[str, int] = defaultdict(int)
    for node, point in pin_points:
        for position in near_endpoints.near(_point_box(point)):
            index, end = endpoints[position]
            if _same(point, end, tol):
                uf.union(node, f"w:{index}")
                pin_touch[node] += 1
        if not pin_touch[node]:
            for position in near_segments.near(_point_box(point)):
                index, start, end = segments[position]
                if _on_segment(point, start, end, tol):
                    issues.append({
                        "severity": "error", "kind": "pin_on_wire_interior", "pin": node[2:],
                        "wire": index, "point": list(point),
                        "detail": "a pin connects only at a wire endpoint; split the wire here",
                    })
    # Virtuoso joins a top-level pin to every wire that touches its pin figure, not only at its origin.
    for name, box in port_figures(circuit, symbols).items():
        node = f"p:{name}"
        for position in near_segments.near(box, tol):
            index, start, end = segments[position]
            if _segment_touches_box(start, end, box, tol) and uf.find(node) != uf.find(f"w:{index}"):
                uf.union(node, f"w:{index}")
                pin_touch[node] += 1
                issues.append({"severity": "warning", "kind": "wire_touches_pin_figure", "pin": f"port:{name}",
                               "wire": index, "detail": "Virtuoso connects a wire that touches a pin's figure; "
                               "keep other nets' wires clear of it"})
    for position, (node, point) in enumerate(pin_points):
        for later in near_pins.near(_point_box(point)):
            if later <= position:
                continue
            other, other_point = pin_points[later]
            if _same(point, other_point, tol):
                uf.union(node, other)
                pin_touch[node] += 1
                pin_touch[other] += 1

    # Names from labels, ports, and global terminals.
    names: dict[str, set[str]] = defaultdict(set)
    label_nets = []
    for index, label in enumerate(labels):
        point = tuple(map(float, label["xy"]))
        hits = [segments[p][0] for p in near_segments.near(_point_box(point))
                if _on_segment(point, segments[p][1], segments[p][2], tol)]
        # The nearest segment counts only within label_snap, so only segments that near are candidates.
        nearby = [segments[p] for p in near_segments.near(_point_box(point), label_snap)]
        if not hits and nearby:
            wire, start, end = min(nearby, key=lambda s: _distance_to_segment(point, s[1], s[2]))
            distance = _distance_to_segment(point, start, end)
            if distance <= label_snap:
                hits = [wire]
                issues.append({
                    "severity": "warning", "kind": "label_off_wire", "label": index,
                    "text": label["net"], "distance": round(distance, 6),
                })
        if not hits:
            issues.append({"severity": "error", "kind": "floating_label", "label": index, "text": label["net"]})
            label_nets.append(None)
            continue
        names[f"w:{hits[0]}"].add(label["net"])
        label_nets.append(hits[0])
    for name, port in ports.items():
        if "placement" in port:
            names[f"p:{name}"].add(port.get("net", name))
    for anchor in anchors:
        if anchor["terminal"].endswith("!"):
            names[f"t:{anchor['instance']}.{anchor['terminal']}"].add(anchor["terminal"])

    by_name: dict[str, list[str]] = defaultdict(list)
    for node, node_names in names.items():
        for name in node_names:
            by_name[name].append(node)
    for nodes in by_name.values():
        for node in nodes[1:]:
            uf.union(nodes[0], node)

    groups: dict[str, list[str]] = defaultdict(list)
    for node in uf.parent:
        groups[uf.find(node)].append(node)
    group_names: dict[str, set[str]] = defaultdict(set)
    for node, node_names in names.items():
        group_names[uf.find(node)].update(node_names)

    net_of: dict[str, str] = {}
    auto = 0
    for root in sorted(groups, key=lambda r: sorted(groups[r])[0]):
        found = sorted(group_names[root])
        if len(found) > 1:
            issues.append({"severity": "error", "kind": "short", "nets": found})
        if found:
            net_of[root] = found[0]
        else:
            auto += 1
            net_of[root] = f"net_auto_{auto}"

    terminals: dict[str, dict[str, str]] = defaultdict(dict)
    nets: dict[str, list[str]] = defaultdict(list)
    for anchor in anchors:
        node = f"t:{anchor['instance']}.{anchor['terminal']}"
        net = net_of[uf.find(node)]
        terminals[anchor["instance"]][anchor["terminal"]] = net
        nets[net].append(f"{anchor['instance']}.{anchor['terminal']}")
        if len(groups[uf.find(node)]) == 1 and net.startswith("net_auto_"):
            issues.append({"severity": "warning", "kind": "unconnected_terminal", "pin": node[2:]})

    # Top-level pins are members of their net like any terminal ("port:NAME").
    port_nets: dict[str, str] = {}
    for name, port in ports.items():
        if "placement" in port:
            net = net_of[uf.find(f"p:{name}")]
            port_nets[name] = net
            nets[net].append(f"port:{name}")

    wire_nets = [net_of[uf.find(f"w:{index}")] for index in range(len(wires))]
    for index, wire in enumerate(wires):
        declared = wire.get("net")
        if declared and declared != wire_nets[index]:
            issues.append({
                "severity": "error", "kind": "wire_net_mismatch", "wire": index,
                "declared": declared, "derived": wire_nets[index],
            })

    # Dangling ends and junction dots.
    pin_point_list = [point for _, point in pin_points]
    # A labeled stub may end in the open; Virtuoso accepts it without warning.
    label_roots = {uf.find(f"w:{wire}") for wire in label_nets if wire is not None}
    labeled_wires = {index for index in range(len(wires)) if uf.find(f"w:{index}") in label_roots}
    junctions = []
    seen: list[Point] = []
    for index, point in endpoints:
        # Degree at this point: each segment ending here counts once, each passing through counts twice.
        incident = sum(
            (1 if _same(point, start, tol) or _same(point, end, tol) else 2)
            for _, start, end in (segments[p] for p in near_segments.near(_point_box(point)))
            if _on_segment(point, start, end, tol)
        )
        touches_pin = any(_same(point, pin_point_list[p], tol) for p in near_pins.near(_point_box(point)))
        labeled = index in labeled_wires
        if incident == 1 and not touches_pin and not labeled:
            issues.append({"severity": "warning", "kind": "dangling_wire_end", "wire": index, "point": list(point)})
        if incident >= 3 and not any(_same(point, s, tol) for s in seen):
            seen.append(point)
            junctions.append(list(point))

    crossings = []
    for i, (wi, p1, p2) in enumerate(segments):
        for j in near_segments.near(_segment_box(p1, p2)):
            if j <= i:
                continue
            wj, q1, q2 = segments[j]
            if wire_nets[wi] != wire_nets[wj]:
                point = _interior_crossing((p1, p2), (q1, q2), tol)
                if point:
                    crossings.append({"point": list(point), "nets": [wire_nets[wi], wire_nets[wj]]})

    issues.extend(_drawing_checks(circuit, symbols, wires, terminals))

    return {
        "terminals": {key: dict(sorted(value.items())) for key, value in sorted(terminals.items())},
        "nets": {key: sorted(value) for key, value in sorted(nets.items())},
        "wire_nets": wire_nets,
        "wire_points": [wire["points"] for wire in wires],
        "label_wires": label_nets,
        "junctions": junctions,
        "crossings": crossings,
        "anchors": anchors,
        "port_nets": port_nets,
        "port_anchors": [{"port": name, "point": [float(v) for v in port["placement"]["xy"]]}
                         for name, port in ports.items() if "placement" in port],
        "issues": issues,
    }


def _segment_enters_box(start: Point, end: Point, box: list[float], inset: float) -> bool:
    """True when an orthogonal or general segment passes through the box interior."""
    x0, y0, x1, y1 = box[0] + inset, box[1] + inset, box[2] - inset, box[3] - inset
    if x0 >= x1 or y0 >= y1:
        return False
    # Liang-Barsky clip of the segment against the inset box.
    (sx, sy), (ex, ey) = start, end
    dx, dy = ex - sx, ey - sy
    low, high = 0.0, 1.0
    for p, q in ((-dx, sx - x0), (dx, x1 - sx), (-dy, sy - y0), (dy, y1 - sy)):
        if p == 0:
            if q < 0:
                return False
            continue
        t = q / p
        if p < 0:
            low = max(low, t)
        else:
            high = min(high, t)
        if low > high:
            return False
    return high - low > 1e-9


def _drawing_checks(
    circuit: dict[str, Any],
    symbols: dict[str, dict[str, Any]],
    wires: list[dict[str, Any]],
    terminals: dict[str, dict[str, str]],
) -> list[dict[str, Any]]:
    """Readability and safety checks that do not change connectivity."""
    issues = []
    boxes = {item["name"]: placed_box(item, symbols[symbol_key(item)]) for item in circuit["instances"]}
    leads: dict[str, list] = {}
    for (inst, _), info in pin_table(circuit, symbols).items():
        leads.setdefault(inst, []).append((info["at"], info["direction"]))
    box_names = list(boxes)
    near_boxes = _Buckets([tuple(boxes[name]) for name in box_names], 0.0)
    for index, wire in enumerate(wires):
        for start, end in zip(wire["points"], wire["points"][1:]):
            for position in near_boxes.near(_segment_box(tuple(start), tuple(end))):
                name = box_names[position]
                box = boxes[name]
                if _segment_enters_box(tuple(start), tuple(end), box, 0.02) and not is_pin_lead(start, end, leads.get(name, [])):
                    issues.append({"severity": "warning", "kind": "wire_through_symbol", "wire": index,
                                   "id": wire.get("id"), "instance": name,
                                   "point": [(start[0] + end[0]) / 2, (start[1] + end[1]) / 2]})
    names = sorted(boxes)
    near_sorted = _Buckets([tuple(boxes[name]) for name in names], 0.0)
    for i, left in enumerate(names):
        a = boxes[left]
        for j in near_sorted.near(tuple(a)):
            if j <= i:
                continue
            right = names[j]
            b = boxes[right]
            if min(a[2], b[2]) - max(a[0], b[0]) > 0.02 and min(a[3], b[3]) - max(a[1], b[1]) > 0.02:
                issues.append({"severity": "warning", "kind": "symbol_overlap", "instances": [left, right],
                               "point": [(max(a[0], b[0]) + min(a[2], b[2])) / 2,
                                         (max(a[1], b[1]) + min(a[3], b[3])) / 2]})
    for name, pins in terminals.items():
        if len(pins) == 2 and len(set(pins.values())) == 1:
            issues.append({"severity": "warning", "kind": "shorted_device", "instance": name,
                           "nets": sorted(set(pins.values()))})
    return issues


def port_figures(circuit: dict[str, Any], symbols: dict[str, Any]) -> dict[str, tuple[float, float, float, float]]:
    """Each placed top-level pin's figure box, in schematic coordinates (from its pin symbol)."""
    from .geometry import transform_point
    from .model import port_symbol_key

    boxes = {}
    for name, port in circuit.get("ports", {}).items():
        symbol = symbols.get(port_symbol_key(port)) if "placement" in port else None
        pin = (symbol or {}).get("geometry", {}).get("pins", [{}])[0] if symbol else {}
        if not pin.get("bbox"):
            continue
        (x0, y0), (x1, y1) = pin["bbox"]
        cx, cy = pin.get("center", [0.0, 0.0])
        corners = [transform_point([x - cx, y - cy], port["placement"]["xy"], port["placement"]["orientation"])
                   for x, y in ((x0, y0), (x0, y1), (x1, y0), (x1, y1))]
        boxes[name] = (min(c[0] for c in corners), min(c[1] for c in corners),
                       max(c[0] for c in corners), max(c[1] for c in corners))
    return boxes


def _segment_touches_box(a: Point, b: Point, box: tuple[float, float, float, float], tol: float) -> bool:
    x0, y0, x1, y1 = box
    sx0, sx1 = sorted((a[0], b[0]))
    sy0, sy1 = sorted((a[1], b[1]))
    return sx0 <= x1 + tol and sx1 >= x0 - tol and sy0 <= y1 + tol and sy1 >= y0 - tol


def compare_with_declared(circuit: dict[str, Any], derived: dict[str, Any]) -> dict[str, Any]:
    """Compare drawn connectivity with each instance's declared terms.

    A terminal matches only when its drawn net joins exactly the terminals its
    declared net joins, and a named drawn net also carries the declared name.
    """
    declared_members: dict[str, set[str]] = {}
    for instance in circuit["instances"]:
        for terminal, net in instance.get("terms", {}).items():
            declared_members.setdefault(net, set()).add(f"{instance['name']}.{terminal}")
    placed_ports = {name: port for name, port in circuit.get("ports", {}).items() if "placement" in port}
    for name, port in placed_ports.items():
        declared_members.setdefault(port.get("net", name), set()).add(f"port:{name}")
    drawn_members = {net: set(members) for net, members in derived["nets"].items()}
    rows = []
    # Each top-level pin must sit on exactly the pins its net declares.
    for name, port in sorted(placed_ports.items()):
        declared, got = port.get("net", name), derived.get("port_nets", {}).get(name)
        if got is None:
            status = "missing_pin"
        elif drawn_members.get(got, set()) != declared_members[declared]:
            status = "unconnected" if len(drawn_members.get(got, set())) == 1 else "mismatch"
        else:
            status = "match"
        row = {"instance": "port", "terminal": name, "pin": f"port:{name}", "declared": declared, "derived": got,
               "status": status}
        if got is not None and status != "match":
            row["missing"] = sorted(declared_members[declared] - drawn_members.get(got, set()))
            row["extra"] = sorted(drawn_members.get(got, set()) - declared_members[declared])
        rows.append(row)
    for instance in circuit["instances"]:
        drawn = derived["terminals"].get(instance["name"], {})
        for terminal, declared in sorted(instance.get("terms", {}).items()):
            got = drawn.get(terminal)
            if got is None:
                status = "missing_pin"
            elif not got.startswith("net_auto_") and got != declared:
                status = "mismatch"
            elif drawn_members[got] != declared_members[declared]:
                status = "unconnected" if len(drawn_members[got]) == 1 else "mismatch"
            else:
                status = "match"
            row = {"instance": instance["name"], "terminal": terminal, "declared": declared,
                   "derived": got, "status": status}
            if got is not None and status != "match":
                row["missing"] = sorted(declared_members[declared] - drawn_members[got])
                row["extra"] = sorted(drawn_members[got] - declared_members[declared])
            rows.append(row)
        for terminal in sorted(set(drawn) - set(instance.get("terms", {}))):
            rows.append({"instance": instance["name"], "terminal": terminal, "declared": None,
                         "derived": drawn[terminal], "status": "undeclared_pin"})
    bad = [row for row in rows if row["status"] != "match"]
    return {
        "status": "pass" if rows and not bad else "fail",
        "matched": len(rows) - len(bad), "total": len(rows),
        "mismatches": bad,
    }


def netlist_text(circuit: dict[str, Any], derived: dict[str, Any]) -> str:
    """Readable instance-per-line netlist for an LLM or a human to review."""
    lines = [f"// {circuit.get('library', '')}/{circuit.get('cell', '')} derived from drawing"]
    for instance in circuit["instances"]:
        terms = derived["terminals"].get(instance["name"], {})
        pins = " ".join(f"{t}={n}" for t, n in terms.items())
        lines.append(f"{instance['name']} {instance['lib']}/{instance['cell']} {pins}")
    return "\n".join(lines) + "\n"
