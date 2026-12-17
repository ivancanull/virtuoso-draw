"""Write the demo symbol set: simple, self-drawn symbols for offline use (no Cadence content).

    python3 tools/make_demo_symbols.py examples/symbols

Library `demo` holds the generic parts and devices; `basic` holds the pin symbols,
which connect only at their origin, so they place the same as Virtuoso's pins.
The demo parts are for drawing and grading offline. To build in Virtuoso, use a
project whose symbols are exported from the session (`vdraw setup`).
"""

from __future__ import annotations

import json
from pathlib import Path
import sys

PIN = 0.0234375


def line(*points: tuple[float, float], layer: str = "device") -> dict:
    return {"type": "line", "layer": layer, "purpose": "drawing", "points": [list(p) for p in points]}


def polygon(*points: tuple[float, float], layer: str = "device") -> dict:
    return {"type": "polygon", "layer": layer, "purpose": "drawing", "points": [list(p) for p in points]}


def ellipse(x0: float, y0: float, x1: float, y1: float) -> dict:
    return {"type": "ellipse", "layer": "device", "purpose": "drawing", "bbox": [[x0, y0], [x1, y1]]}


def symbol(cell: str, lib: str, pins: list[tuple[str, tuple[float, float], str]], box: list[list[float]],
           shapes: list[dict], name_at: tuple[float, float], justify: str = "centerLeft") -> dict:
    pin_shapes = [{"type": "rect", "layer": "pin", "purpose": "drawing",
                   "bbox": [[x - PIN, y - PIN], [x + PIN, y + PIN]]} for _, (x, y), _ in pins]
    every = shapes + pin_shapes
    xs = [p[0] for s in every for p in s.get("points") or s["bbox"]] + [box[0][0], box[1][0]]
    ys = [p[1] for s in every for p in s.get("points") or s["bbox"]] + [box[0][1], box[1][1]]
    labels = [{"text": "cdsName()", "label_type": "ILLabel", "layer": "annotate", "purpose": "drawing7",
               "xy": list(name_at), "height": 0.0625, "justify": justify, "orientation": "R0"}] if name_at else []
    geometry = {
        "bbox": [[min(xs), min(ys)], [max(xs), max(ys)]],
        "labels": labels,
        "pins": [{"terminal": t, "center": list(c), "direction": d,
                  "bbox": [[c[0] - PIN, c[1] - PIN], [c[0] + PIN, c[1] + PIN]], "pin_count": 1} for t, c, d in pins],
        "shapes": every + [{"type": "rect", "layer": "instance", "purpose": "drawing", "bbox": box}],
        "text_displays": [],
    }
    return {"geometry": geometry, "source": {"library": lib, "cell": cell, "view": "symbol"},
            "note": "self-drawn demo symbol (virtuoso-draw), not exported from Virtuoso"}


def two_terminal(cell: str, body: list[dict]) -> dict:
    """Vertical part: PLUS at the origin, MINUS 0.375 below, leads to the body between."""
    return symbol(cell, "demo", [("PLUS", (0, 0), "inputOutput"), ("MINUS", (0, -0.375), "inputOutput")],
                  [[-0.125, -0.375], [0.125, 0]], body, (0.15625, -0.1875))


def transistor(cell: str, pins: dict[str, tuple[float, float]], body: list[dict]) -> dict:
    return symbol(cell, "demo", [(t, xy, "input" if t in ("g", "b") and xy[0] == 0 else "inputOutput")
                                 for t, xy in pins.items()],
                  [[0, -0.1875], [0.3125, 0.1875]], body, (0.34375, 0.125))


def build() -> dict[str, dict]:
    zig = [(0, -0.0625), (0.0625, -0.09375), (-0.0625, -0.15625), (0.0625, -0.21875), (-0.0625, -0.28125), (0, -0.3125)]
    bumps = [(0, -0.0625)] + [(0.04 * (i % 2 == 1), -0.0625 - 0.03125 * i) for i in range(1, 9)] + [(0, -0.3125)]
    mos_body = [
        line((0, 0), (0.125, 0)), line((0.125, -0.09375), (0.125, 0.09375)),
        line((0.15625, -0.125), (0.15625, 0.125)),
        line((0.15625, 0.09375), (0.25, 0.09375), (0.25, 0.1875)),
        line((0.15625, -0.09375), (0.25, -0.09375), (0.25, -0.1875)),
        line((0.15625, 0), (0.3125, 0)),
    ]
    return {
        "demo/res": two_terminal("res", [line((0, 0), (0, -0.0625)), line(*zig), line((0, -0.3125), (0, -0.375))]),
        "demo/cap": two_terminal("cap", [line((0, 0), (0, -0.15625)), line((-0.09375, -0.15625), (0.09375, -0.15625)),
                                         line((-0.09375, -0.21875), (0.09375, -0.21875)), line((0, -0.21875), (0, -0.375))]),
        "demo/ind": two_terminal("ind", [line((0, 0), (0, -0.0625)), line(*bumps), line((0, -0.3125), (0, -0.375))]),
        "demo/vdc": two_terminal("vdc", [line((0, 0), (0, -0.09375)), ellipse(-0.09375, -0.28125, 0.09375, -0.09375),
                                         line((0, -0.28125), (0, -0.375)), line((-0.03125, -0.140625), (0.03125, -0.140625)),
                                         line((0, -0.171875), (0, -0.109375)), line((-0.03125, -0.234375), (0.03125, -0.234375))]),
        "demo/idc": two_terminal("idc", [line((0, 0), (0, -0.09375)), ellipse(-0.09375, -0.28125, 0.09375, -0.09375),
                                         line((0, -0.28125), (0, -0.375)), line((0, -0.125), (0, -0.25)),
                                         polygon((-0.03125, -0.21875), (0.03125, -0.21875), (0, -0.25))]),
        "demo/gnd": symbol("gnd", "demo", [("gnd!", (0, 0), "inputOutput")], [[-0.0625, -0.125], [0.0625, 0]],
                           [line((0, 0), (0, -0.0625)), polygon((-0.0625, -0.0625), (0.0625, -0.0625), (0, -0.125))], None),
        "demo/nmos": transistor("nmos", {"d": (0.25, 0.1875), "g": (0, 0), "s": (0.25, -0.1875), "b": (0.3125, 0)},
                                mos_body + [polygon((0.21875, -0.0625), (0.25, -0.09375), (0.21875, -0.125))]),
        "demo/pmos": transistor("pmos", {"d": (0.25, -0.1875), "g": (0, 0), "s": (0.25, 0.1875), "b": (0.3125, 0)},
                                mos_body + [polygon((0.1875, 0.0625), (0.15625, 0.09375), (0.1875, 0.125)),
                                            ellipse(0.0625, -0.03125, 0.125, 0.03125)]),
        "demo/npn": transistor("npn", {"c": (0.25, 0.1875), "b": (0, 0), "e": (0.25, -0.1875)}, [
            line((0, 0), (0.125, 0)), line((0.125, -0.09375), (0.125, 0.09375)),
            line((0.125, 0.0625), (0.25, 0.125), (0.25, 0.1875)), line((0.125, -0.0625), (0.25, -0.125), (0.25, -0.1875)),
            polygon((0.1875, -0.125), (0.25, -0.125), (0.21875, -0.078125))]),
        # Pins connect at the origin; the wire leaves ipin to the east, opin to the west, iopin downward.
        "basic/ipin": symbol("ipin", "basic", [("ipin", (0, 0), "input")], [[-0.1875, -0.0625], [0, 0.0625]],
                             [polygon((-0.1875, 0.0625), (-0.0625, 0.0625), (0, 0), (-0.0625, -0.0625), (-0.1875, -0.0625), layer="pin")], None),
        "basic/opin": symbol("opin", "basic", [("opin", (0, 0), "output")], [[0, -0.0625], [0.1875, 0.0625]],
                             [polygon((0, 0.0625), (0.125, 0.0625), (0.1875, 0), (0.125, -0.0625), (0, -0.0625), layer="pin")], None),
        "basic/iopin": symbol("iopin", "basic", [("iopin", (0, 0), "inputOutput")], [[-0.0875, -0.0625], [0.0875, 0.0625]],
                              [polygon((0.0875, 0), (0.03125, 0.05625), (-0.03125, 0.05625), (-0.0875, 0), (-0.03125, -0.05625),
                                       (0.03125, -0.05625), layer="pin")], None),
    }


def main() -> int:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else "examples/symbols")
    for master, data in build().items():
        path = root / master / "symbol.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {len(build())} symbols under {root}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
