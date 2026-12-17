"""Symbol loading and Virtuoso placement transforms.

The orientation table must stay identical to virtuoso_draw/web/geometry.js; it was checked
against Virtuoso dbTransformPoint for all eight orientations.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

# (a, b, c, d): x' = a*x + b*y + X, y' = c*x + d*y + Y. Mirror before rotation.
ORIENTATIONS: dict[str, tuple[int, int, int, int]] = {
    "R0": (1, 0, 0, 1),
    "R90": (0, -1, 1, 0),
    "R180": (-1, 0, 0, -1),
    "R270": (0, 1, -1, 0),
    "MY": (-1, 0, 0, 1),
    "MX": (1, 0, 0, -1),
    "MYR90": (0, -1, -1, 0),
    "MXR90": (0, 1, 1, 0),
}


def transform_point(point: list[float], xy: list[float], orientation: str) -> list[float]:
    if orientation not in ORIENTATIONS:
        raise ValueError(f"unsupported orientation: {orientation}")
    a, b, c, d = ORIENTATIONS[orientation]
    x, y = float(point[0]), float(point[1])
    return [a * x + b * y + float(xy[0]), c * x + d * y + float(xy[1])]


def symbol_key(instance: dict[str, Any]) -> str:
    return f"{instance['lib']}/{instance['cell']}/{instance['view']}"


# Parsed symbol files, reused while the file is unchanged (checks run after every edit).
_CACHE: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}


def load_symbols(root: Path, instances: list[dict[str, Any]], ports: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """Load the cached symbol geometry for exactly the masters a circuit uses (and its pin masters)."""
    symbols: dict[str, dict[str, Any]] = {}
    missing = []
    pin_cells = {"input": "ipin", "output": "opin", "inputOutput": "iopin"}
    keys = [symbol_key(i) for i in instances] + [
        f"basic/{pin_cells[p.get('direction', 'inputOutput')]}/symbol" for p in (ports or {}).values()]
    for key in keys:
        if key in symbols:
            continue
        path = root / f"{key}.json"
        try:
            stat = path.stat()
        except FileNotFoundError:
            missing.append(key)
            continue
        cached = _CACHE.get(str(path))
        if cached is None or cached[0] != (stat.st_mtime_ns, stat.st_size):
            cached = ((stat.st_mtime_ns, stat.st_size), json.loads(path.read_text(encoding="utf-8")))
            _CACHE[str(path)] = cached
        symbols[key] = cached[1]  # shared and read-only
    if missing:
        raise FileNotFoundError(f"symbol geometry not exported for: {', '.join(sorted(set(missing)))}")
    return symbols


def terminal_anchors(instances: list[dict[str, Any]], symbols: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Return every instance terminal's pin centre in schematic coordinates."""
    anchors = []
    for instance in instances:
        placement = instance["placement"]
        for pin in symbols[symbol_key(instance)]["geometry"]["pins"]:
            anchors.append({
                "instance": instance["name"], "terminal": pin["terminal"],
                "point": transform_point(pin["center"], placement["xy"], placement["orientation"]),
            })
    return anchors
