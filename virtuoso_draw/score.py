"""Readability score of a drawing, to pick the best of several drawings of the same circuit.

Correctness is a gate, not a score: a drawing that fails the check or the grade
is ranked last whatever its looks. Among correct drawings, lower is better:

    crossings x 4 + bends x 1 + wire length x 2 + area x 0.5
    + parts touching or overlapping x 10 + wires through parts x 10 + warnings x 3

The weights are deliberately simple and printed with every score, so a person
can see why one drawing ranks above another.
"""

from __future__ import annotations

from typing import Any

from .geometry import load_symbols, symbol_key
from .model import placed_box

WEIGHTS = {"crossings": 4.0, "bends": 1.0, "wire_length": 2.0, "area": 0.5,
           "overlaps": 10.0, "wires_through_parts": 10.0, "warnings": 3.0}


def metrics(circuit: dict[str, Any], derived: dict[str, Any], symbol_root: Any) -> dict[str, float]:
    length = bends = 0.0
    xs: list[float] = []
    ys: list[float] = []
    for points in derived["wire_points"]:
        for (x0, y0), (x1, y1) in zip(points, points[1:]):
            length += abs(x1 - x0) + abs(y1 - y0)
        bends += max(0, len(points) - 2)
        xs += [p[0] for p in points]
        ys += [p[1] for p in points]
    symbols = load_symbols(symbol_root, circuit["instances"], circuit.get("ports"))
    for inst in circuit["instances"]:
        x0, y0, x1, y1 = placed_box(inst, symbols[symbol_key(inst)])
        xs += [x0, x1]
        ys += [y0, y1]
    kinds = [i["kind"] for i in derived["issues"]]
    return {
        "crossings": float(len(derived["crossings"])),
        "bends": bends,
        "wire_length": round(length, 4),
        "area": round((max(xs) - min(xs)) * (max(ys) - min(ys)), 4) if xs else 0.0,
        "overlaps": float(kinds.count("symbol_overlap")),
        "wires_through_parts": float(kinds.count("wire_through_symbol")),
        "warnings": float(sum(1 for i in derived["issues"] if i["severity"] == "warning")),
    }


def score(values: dict[str, float]) -> float:
    return round(sum(WEIGHTS[k] * values[k] for k in WEIGHTS), 3)
