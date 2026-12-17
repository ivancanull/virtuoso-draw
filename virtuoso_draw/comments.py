"""Review comments pinned to a design: a person writes them, an agent resolves them with edits.

Stored next to the drawing in `comments.json` (a layout's in `layout-comments.json`). A schematic comment points
at a part, a wire, a net, a pin or a point, so it stays attached when the drawing changes. A layout comment
points at a point or a box in um, with the context the canvas saw there (view, layers, shape ids).

    {"id": "c3", "target": {"instance": "M1"} | {"wire": "w4"} | {"net": "vout"} | {"pin": "M1.g"}
                           | {"point": [x, y]} | {"box": [[x0, y0], [x1, y1]]},
     "context": {"view": "layout_v2", "layers": ["M1"], "shapes": ["rect r1"]},   (layout only)
     "text": "move the tail current source under the pair", "author": "reviewer",
     "created": "...", "status": "open" | "resolved", "resolution": "...", "revision": 12}
"""

from __future__ import annotations

from datetime import UTC, datetime
import json
import math
from pathlib import Path
from typing import Any

TARGETS = ("instance", "wire", "net", "pin", "point", "port", "box")


def path_for(circuit_path: Path) -> Path:
    """`circuit_path` is the design file: circuit.json, or layout.json for layout comments."""
    return circuit_path.parent / ("layout-comments.json" if circuit_path.name == "layout.json" else "comments.json")


def load(circuit_path: Path) -> list[dict[str, Any]]:
    path = path_for(circuit_path)
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []


def _save(circuit_path: Path, comments: list[dict[str, Any]]) -> None:
    path = path_for(circuit_path)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(comments, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def add(circuit_path: Path, target: dict[str, Any], text: str, author: str = "reviewer",
        context: dict[str, Any] | None = None, sketch: dict[str, Any] | None = None) -> dict[str, Any]:
    if not text.strip():
        raise ValueError("a comment needs text")
    if len(target) != 1 or next(iter(target)) not in TARGETS:
        raise ValueError(f"target must be one of {', '.join(TARGETS)}, e.g. {{\"instance\": \"M1\"}}")
    if sketch is not None:
        validate_sketch(circuit_path, sketch)
    comments = load(circuit_path)
    number = max([int(c["id"][1:]) for c in comments] + [0]) + 1
    revision = json.loads(circuit_path.read_text(encoding="utf-8")).get("revision", 0)
    comment = {"id": f"c{number}", "target": target, "text": text.strip(), "author": author,
               "created": _now(), "status": "open", "revision": revision}
    if context:
        comment["context"] = context
    if sketch is not None:
        comment["sketch"] = sketch
    comments.append(comment)
    _save(circuit_path, comments)
    return comment


def validate_sketch(circuit_path: Path, sketch: dict[str, Any]) -> None:
    """Guidance uses design coordinates, never electrical routing or build geometry."""
    units = "um" if circuit_path.name == "layout.json" else "schematic"
    if not isinstance(sketch, dict) or sketch.get("units") != units:
        raise ValueError(f"sketch units must be {units}")
    strokes = sketch.get("strokes")
    if not isinstance(strokes, list) or not strokes:
        raise ValueError("a sketch needs at least one stroke")
    for stroke in strokes:
        if not isinstance(stroke, list) or len(stroke) < 2:
            raise ValueError("a sketch stroke needs at least two points")
        for point in stroke:
            if (not isinstance(point, list) or len(point) != 2
                    or any(type(v) not in (int, float) or not math.isfinite(v) for v in point)):
                raise ValueError("sketch points must be finite [x, y] pairs")


def resolve(circuit_path: Path, comment_id: str, resolution: str, author: str = "agent") -> dict[str, Any]:
    comments = load(circuit_path)
    for comment in comments:
        if comment["id"] == comment_id:
            comment.update({"status": "resolved", "resolution": resolution.strip() or "done", "resolved_by": author,
                            "resolved": _now(),
                            "resolved_at_revision": json.loads(circuit_path.read_text(encoding="utf-8")).get("revision", 0)})
            _save(circuit_path, comments)
            return comment
    raise ValueError(f"no comment {comment_id}")


def reopen(circuit_path: Path, comment_id: str, text: str = "") -> dict[str, Any]:
    comments = load(circuit_path)
    for comment in comments:
        if comment["id"] == comment_id:
            comment["status"] = "open"
            if text:
                comment.setdefault("replies", []).append({"text": text, "created": _now()})
            _save(circuit_path, comments)
            return comment
    raise ValueError(f"no comment {comment_id}")


def describe_target(target: dict[str, Any]) -> str:
    kind, value = next(iter(target.items()))
    if kind == "point":
        return f"point ({value[0]}, {value[1]})"
    if kind == "box":
        return f"box ({value[0][0]}, {value[0][1]}) - ({value[1][0]}, {value[1][1]})"
    return f"{kind} {value}"
