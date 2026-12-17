"""A short state report of a design with a to-do list: what an agent (or a person) needs next.

Example:

    OTA5T  revision 12  14 parts, 2 pins, 31 wires
    check: fail 38/42   errors 0   warnings 2
    to do:
      - net vinn is not wired: M2.g, VINN.PLUS   -> {"op": "connect_net", "net": "vinn"}
      - comment c3 on instance M5: "centre the tail under the pair"
    layout: 3 crossings, 22 bends, wire length 31.5, area 42.0
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any

from . import comments as comment_store
from .edit import check
from .score import metrics, score


def describe(circuit: dict[str, Any], symbol_root: Path, circuit_path: Path | None = None) -> dict[str, Any]:
    derived = check(circuit, symbol_root)
    comparison = derived["comparison"]
    errors = [i for i in derived["issues"] if i["severity"] == "error"]
    warnings = [i for i in derived["issues"] if i["severity"] == "warning"]
    todo: list[dict[str, Any]] = []

    # Pins with no connection at all, and nets drawn in more than one piece.
    unconnected: dict[str, set[str]] = defaultdict(set)
    split: dict[str, set[str]] = defaultdict(set)
    for row in comparison.get("mismatches", []):
        if not row.get("declared"):
            continue
        pin = row.get("pin") or f"{row['instance']}.{row['terminal']}"
        if row["status"] in ("unconnected", "missing_pin"):
            unconnected[row["declared"]].add(pin)
        else:
            split[row["declared"]].update([pin, *row.get("missing", [])])
    grounds = _ground_pins(circuit, symbol_root)
    table = _pins(circuit, symbol_root)
    for net, pins in sorted(unconnected.items()):
        if net.endswith("!") and grounds:
            for pin in sorted(pins):
                nearest = min(grounds, key=lambda g: _distance(table.get(pin), grounds[g]))
                todo.append({"kind": "unconnected_pin", "net": net, "pins": [pin],
                             "text": f"pin {pin} ({net}) has no wire; nearest ground symbol is {nearest}",
                             "suggested": {"op": "connect", "from": pin, "to": nearest}})
        else:
            todo.append({"kind": "unconnected_pin", "net": net, "pins": sorted(pins),
                         "text": f"net {net}: {', '.join(sorted(pins))} not wired yet",
                         "suggested": {"op": "connect_net", "net": net}})
    for net, pins in sorted(split.items()):
        if net in unconnected:
            continue
        todo.append({"kind": "split_net", "net": net, "pins": sorted(pins),
                     "text": f"net {net} is drawn in separate pieces: {', '.join(sorted(pins))}",
                     "suggested": {"op": "connect_net", "net": net}})
    for issue in errors:
        todo.append({"kind": issue["kind"], "text": f"error {issue['kind']}: {_where(issue)}", "issue": issue})
    for issue in warnings:
        if issue["kind"] == "unconnected_terminal":
            continue  # already listed with its net
        todo.append({"kind": issue["kind"], "text": f"warning {issue['kind']}: {_where(issue)}", "issue": issue})
    if circuit_path is not None:
        for comment in comment_store.load(circuit_path):
            if comment["status"] == "open":
                todo.append({"kind": "comment", "id": comment["id"], "target": comment["target"],
                             **({"sketch": comment["sketch"]} if "sketch" in comment else {}),
                             "text": f"comment {comment['id']} on {comment_store.describe_target(comment['target'])}: "
                                     f"\"{comment['text']}\"",
                             "suggested": "make the change, then resolve the comment with a one-line note"})

    values = metrics(circuit, derived, symbol_root)
    routing = circuit.get("routing", {})
    summary = {
        "cell": circuit.get("cell"),
        "revision": circuit.get("revision", 0),
        "parts": len(circuit["instances"]),
        "unplaced": [i["name"] for i in circuit["instances"] if not i.get("placement")],
        "pins": len(circuit.get("ports", {})),
        "wires": len(routing.get("wires", [])),
        "labels": len(routing.get("labels", [])),
        "check": f"{comparison['status']} {comparison.get('matched', 0)}/{comparison.get('total', 0)}",
        "errors": len(errors),
        "warnings": len(warnings),
        "layout": values,
        "layout_score": score(values),
        "todo": todo,
        "done": comparison["status"] == "pass" and not errors and not [t for t in todo if t["kind"] == "comment"],
    }
    summary["text"] = _text(summary)
    return summary


def _pins(circuit: dict[str, Any], symbol_root: Path) -> dict[str, list[float]]:
    from .geometry import load_symbols
    from .model import pin_table

    symbols = load_symbols(symbol_root, circuit["instances"], circuit.get("ports"))
    return {info["pin"]: info["at"] for info in pin_table(circuit, symbols).values()}


def _ground_pins(circuit: dict[str, Any], symbol_root: Path) -> dict[str, list[float]]:
    """Pins of ground symbols (parts whose only terminal is a global like gnd!)."""
    table = _pins(circuit, symbol_root)
    found = {}
    for inst in circuit["instances"]:
        terms = inst.get("terms", {})
        if len(terms) == 1 and next(iter(terms)).endswith("!"):
            pin = f"{inst['name']}.{next(iter(terms))}"
            found[pin] = table[pin]
    return found


def _distance(a: list[float] | None, b: list[float]) -> float:
    return float("inf") if a is None else abs(a[0] - b[0]) + abs(a[1] - b[1])


def _where(issue: dict[str, Any]) -> str:
    for key in ("pin", "instance", "label", "wire", "point", "objects", "message"):
        if key in issue:
            return f"{key} {issue[key]}"
    return ""


def _text(s: dict[str, Any]) -> str:
    lines = [f"{s['cell']}  revision {s['revision']}  {s['parts']} parts, {s['pins']} pins, "
             f"{s['wires']} wires, {s['labels']} labels",
             f"check: {s['check']}   errors {s['errors']}   warnings {s['warnings']}"]
    if s["todo"]:
        lines.append("to do:")
        for item in s["todo"][:30]:
            hint = f"   -> {item['suggested']}" if isinstance(item.get("suggested"), dict) else ""
            lines.append(f"  - {item['text']}{hint}")
        if len(s["todo"]) > 30:
            lines.append(f"  ... and {len(s['todo']) - 30} more")
    else:
        lines.append("to do: nothing; the drawing is complete")
    v = s["layout"]
    lines.append(f"layout: {int(v['crossings'])} crossings, {int(v['bends'])} bends, wire length {v['wire_length']}, "
                 f"area {v['area']}  (score {s['layout_score']}, lower is better)")
    return "\n".join(lines)
