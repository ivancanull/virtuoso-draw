"""Circuit-file helpers shared by the checker and the edit engine.

A wire point is either a coordinate [x, y] or, at a wire end only, a terminal
reference {"instance": "R1", "terminal": "PLUS"} that follows the pin when the
instance moves. All coordinates are Virtuoso schematic units.
"""

from __future__ import annotations

from typing import Any

from .geometry import ORIENTATIONS, symbol_key, transform_point

class ActionError(Exception):
    """A refused edit: names the cause, the objects involved, and a next step."""

    def __init__(self, code: str, message: str, hint: str = "", objects: list[str] | None = None) -> None:
        super().__init__(message)
        self.code, self.message, self.hint, self.objects = code, message, hint, objects or []


GRID = 0.0625
EPS = 1e-6
DIRECTIONS = {"E": (1, 0), "W": (-1, 0), "N": (0, 1), "S": (0, -1)}


PORT = "<port>"  # anchor key prefix for top-level pins
PORT_MASTERS = {"input": "ipin", "output": "opin", "inputOutput": "iopin"}
# Outward wire direction of each pin master at R0 (from the basic symbol geometry).
PORT_OUTWARD = {"ipin": (1, 0), "opin": (-1, 0), "iopin": (0, -1)}


def is_ref(point: Any) -> bool:
    return isinstance(point, dict)


def ref_key(point: dict[str, Any]) -> tuple[str, str]:
    return (PORT, point["port"]) if "port" in point else (point["instance"], point["terminal"])


def ref_name(point: dict[str, Any]) -> str:
    return f"port:{point['port']}" if "port" in point else f"{point['instance']}.{point['terminal']}"


def port_symbol_key(port: dict[str, Any]) -> str:
    return f"basic/{PORT_MASTERS[port.get('direction', 'inputOutput')]}/symbol"


def parse_pin(text: str) -> dict[str, str]:
    if text.startswith("port:"):
        return {"port": text[5:]}
    instance, sep, terminal = text.partition(".")
    if not sep or not instance or not terminal:
        raise ValueError(f"pin must be written INSTANCE.TERMINAL, got {text!r}")
    return {"instance": instance, "terminal": terminal}


def snap(value: float, grid: float = GRID) -> float:
    return round(round(value / grid) * grid, 6)


def on_grid(value: float, grid: float = GRID) -> bool:
    return abs(value / grid - round(value / grid)) < 1e-6


def anchor_map(circuit: dict[str, Any], symbols: dict[str, dict[str, Any]]) -> dict[tuple[str, str], list[float]]:
    anchors = {(PORT, name): [float(v) for v in port["placement"]["xy"]]
               for name, port in circuit.get("ports", {}).items() if "placement" in port}
    for instance in circuit["instances"]:
        placement = instance["placement"]
        for pin in symbols[symbol_key(instance)]["geometry"]["pins"]:
            anchors[(instance["name"], pin["terminal"])] = transform_point(
                pin["center"], placement["xy"], placement["orientation"])
    return anchors


def resolve_point(point: Any, anchors: dict[tuple[str, str], list[float]]) -> list[float]:
    if is_ref(point):
        key = ref_key(point)
        if key not in anchors:
            raise KeyError(f"wire references unknown pin {ref_name(point)}")
        return list(anchors[key])
    return [float(point[0]), float(point[1])]


def resolve_wires(circuit: dict[str, Any], anchors: dict[tuple[str, str], list[float]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return wires with coordinate-only points, plus errors for broken references."""
    resolved, errors = [], []
    for index, wire in enumerate(circuit.get("routing", {}).get("wires", [])):
        try:
            points = [resolve_point(point, anchors) for point in wire["points"]]
        except KeyError as error:
            errors.append({"severity": "error", "kind": "broken_pin_reference", "wire": index,
                           "id": wire.get("id"), "detail": str(error.args[0])})
            points = [p for p in (_safe(point, anchors) for point in wire["points"]) if p is not None]
        resolved.append({**wire, "points": points})
    return resolved, errors


def _safe(point: Any, anchors: dict[tuple[str, str], list[float]]) -> list[float] | None:
    try:
        return resolve_point(point, anchors)
    except KeyError:
        return None


def selection_box(symbol: dict[str, Any]) -> list[list[float]]:
    """The symbol's selection box (layer "instance"), else its full box."""
    boxes = [shape["bbox"] for shape in symbol["geometry"]["shapes"]
             if shape.get("layer") == "instance" and shape.get("type") == "rect" and shape.get("bbox")]
    return boxes[0] if boxes else symbol["geometry"]["bbox"]


def placed_box(instance: dict[str, Any], symbol: dict[str, Any]) -> list[float]:
    (x0, y0), (x1, y1) = selection_box(symbol)
    placement = instance["placement"]
    corners = [transform_point(p, placement["xy"], placement["orientation"])
               for p in ([x0, y0], [x0, y1], [x1, y0], [x1, y1])]
    xs, ys = [p[0] for p in corners], [p[1] for p in corners]
    return [min(xs), min(ys), max(xs), max(ys)]


def pin_direction(pin_center: list[float], box: list[list[float]], orientation: str) -> str:
    """Outward direction of a pin: the selection-box edge it is nearest, after placement."""
    (x0, y0), (x1, y1) = box
    x, y = pin_center
    local = min(
        (abs(x - x0), (-1, 0)), (abs(x1 - x), (1, 0)), (abs(y - y0), (0, -1)), (abs(y1 - y), (0, 1)),
        key=lambda item: item[0],
    )[1]
    a, b, c, d = ORIENTATIONS[orientation]
    vector = (a * local[0] + b * local[1], c * local[0] + d * local[1])
    return next(name for name, value in DIRECTIONS.items() if value == vector)


def pin_table(circuit: dict[str, Any], symbols: dict[str, dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    table = {}
    for instance in circuit["instances"]:
        symbol = symbols[symbol_key(instance)]
        placement = instance["placement"]
        box = selection_box(symbol)
        for pin in symbol["geometry"]["pins"]:
            table[(instance["name"], pin["terminal"])] = {
                "pin": f"{instance['name']}.{pin['terminal']}",
                "at": transform_point(pin["center"], placement["xy"], placement["orientation"]),
                "direction": pin_direction(pin["center"], box, placement["orientation"]),
                "declared": instance.get("terms", {}).get(pin["terminal"]),
            }
    for name, port in circuit.get("ports", {}).items():
        if "placement" not in port:
            continue
        a, b, c, d = ORIENTATIONS[port["placement"]["orientation"]]
        ox, oy = PORT_OUTWARD[PORT_MASTERS[port.get("direction", "inputOutput")]]
        vector = (a * ox + b * oy, c * ox + d * oy)
        table[(PORT, name)] = {
            "pin": f"port:{name}", "at": [float(v) for v in port["placement"]["xy"]],
            "direction": next(k for k, v in DIRECTIONS.items() if v == vector), "declared": port.get("net", name),
        }
    return table


def is_pin_lead(start: list[float], end: list[float], pins: list[tuple[list[float], str]]) -> bool:
    """True when the segment starts or ends at one of these pins and runs out along that pin's outward direction."""
    for point, direction in pins:
        dx, dy = DIRECTIONS[direction]
        for a, b in ((start, end), (end, start)):
            if abs(a[0] - point[0]) < 1e-6 and abs(a[1] - point[1]) < 1e-6:
                vx, vy = b[0] - a[0], b[1] - a[1]
                if abs(vx * dy - vy * dx) < 1e-9 and vx * dx + vy * dy > 0:
                    return True
    return False
