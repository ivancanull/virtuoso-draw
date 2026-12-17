"""Load an existing Virtuoso layout as a vdraw layout: the starting point for reworking someone's cell.

Everything the readback sees becomes data: PCell and fixed-cell instances (arrays included), rects, paths,
polygons, vias with their cut arrays and enclosure overrides, labels, and top-level pins. Nets are not
invented: imported shapes carry no `net` (the check and the router treat them as of unknown net) unless a
pin names one. Instances whose layout geometry is not in the inventory are listed, so it can be captured.
"""

from __future__ import annotations

from typing import Any

from . import layout as lay


def from_readback(readback: dict[str, Any], cell: str, source: str) -> dict[str, Any]:
    pins, pin_labels = [], set()
    for term in readback.get("terms", []):
        for fig in term.get("figs", []):
            if fig.get("purpose") == "pin":
                (x0, y0), (x1, y1) = fig["box"]
                pins.append({"net": term["name"], "layer": fig["layer"], "box": fig["box"],
                             "direction": term.get("direction", "inputOutput")})
                pin_labels.add((term["name"], fig["layer"], round((x0 + x1) / 2, 6), round((y0 + y1) / 2, 6)))
                break
    instances = []
    for inst in readback.get("instances", []):
        item = {"name": inst["name"], "master": f"{inst['lib']}/{inst['cell']}/{inst['view']}",
                "params": dict(inst.get("params", {})), "terms": {},
                "placement": {"xy": inst["xy"], "orientation": inst.get("orientation") or "R0"}}
        if inst.get("array"):
            item["array"] = inst["array"]
        instances.append(item)
    vias = []
    for n, via in enumerate(readback.get("vias", [])):
        item = {"id": f"v{n}", "def": via["def"], "xy": via["xy"]}
        params = via.get("params", {})
        if "cutRows" in params:
            item["rows"] = int(params["cutRows"])
        if "cutColumns" in params:
            item["cols"] = int(params["cutColumns"])
        enclosure = {side: [float(v) for v in params[key]] for side, key in (("layer1", "layer1Enc"), ("layer2", "layer2Enc"))
                     if key in params}
        if enclosure:
            item["enclosure"] = enclosure
        vias.append(item)
    labels = [{k: l[k] for k in ("text", "layer", "purpose", "xy", "height", "justify", "orientation", "font") if k in l}
              for l in readback.get("labels", [])
              if (l["text"], l["layer"], round(l["xy"][0], 6), round(l["xy"][1], 6)) not in pin_labels]
    return {
        "format": lay.FORMAT, "cell": cell, "view": "layout", "units": "um", "source": {"imported": source},
        "instances": instances, "pins": pins, "labels": labels,
        "routing": {
            "rects": [{"id": f"r{n}", "layer": r["layer"], "purpose": r["purpose"], "box": r["box"]}
                      for n, r in enumerate(readback.get("rects", []))],
            "paths": [{"id": f"p{n}", "layer": p["layer"], "purpose": p["purpose"], "width": p["width"],
                       "end": p["end"], "points": p["points"]} for n, p in enumerate(readback.get("paths", []))],
            "polygons": [{"id": f"g{n}", "layer": q["layer"], "purpose": q["purpose"], "points": q["points"]}
                         for n, q in enumerate(readback.get("polygons", []))],
            "vias": vias,
        },
        "constraints": [], "revision": 1,
    }


def missing_inventory(layout: dict[str, Any], tech: dict[str, Any] | None) -> dict[str, list[dict[str, Any]]]:
    """Per master cell, the parameter sets the inventory does not have yet (Codify parameter-sets form)."""
    wanted: dict[str, list[dict[str, Any]]] = {}
    for inst in layout.get("instances", []):
        lib, cell, _ = inst["master"].split("/")
        inventory = lay.device_inventory(tech, lib, cell)
        if inventory is None or lay.device_evaluation(inventory, inst.get("params", {})) is None:
            sets = wanted.setdefault(f"{lib}/{cell}", [])
            values = dict(inst.get("params", {}))
            if values not in [s["values"] for s in sets]:
                sets.append({"name": f"import_{len(sets)}", "values": values})
    return wanted
