"""Offline stress test: draw netlists the way an agent does, then try to break the connections.

    python3 tools/stress.py --project PROJECT NETLIST... [--seeds 1 2 3] [--edits 12] [--out report.json]

For every netlist (subcircuits first, each with pins and a provisional symbol,
then the top level) and every seed, in an isolated run folder:

1. Scaffold, then place every part on a 2D grid in a random orientation.
2. Wire every net with `connect_net`; if the router refuses, try a rail below,
   above, left and right of the net's pins. Refusals are counted, not failed:
   placement quality is the drawer's business.
3. Follow `describe`'s to-do list once, as an agent would.
4. Apply random edits (moves, rotations, mirrors), one batch each.

Invariants checked (any violation is a defect):
- an accepted edit never changes which pins are connected to which;
- a refused edit leaves the file byte-identical;
- undoing every accepted edit restores the exact earlier drawing, and redoing
  them restores the later one;
- a drawing that passes the check also grades `match` against the netlist.
"""

from __future__ import annotations

import argparse
import contextlib
from datetime import UTC, datetime
import io
import json
import math
from pathlib import Path
import random
import re
import sys
import tomllib
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from virtuoso_draw.cli import Project, main as vdraw  # noqa: E402
from virtuoso_draw.describe import describe  # noqa: E402
from virtuoso_draw.edit import apply_actions, check, step_history  # noqa: E402
from virtuoso_draw.geometry import ORIENTATIONS, load_symbols, symbol_key, transform_point  # noqa: E402
from virtuoso_draw.model import GRID, port_symbol_key, selection_box  # noqa: E402
from virtuoso_draw.spice import parse_spice, subcircuits  # noqa: E402

ORIENTS = sorted(ORIENTATIONS)


def quiet(argv: list[str]) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        try:
            code = vdraw(argv)
        except SystemExit as stop:
            code = stop.code if isinstance(stop.code, int) else 1
            out.write(str(stop.code))
    return int(code or 0), out.getvalue()


def up(v: float, step: float = GRID) -> float:
    return math.ceil(v / step - 1e-9) * step


def box_at(box: list[list[float]], xy: list[float], orientation: str) -> tuple[float, float, float, float]:
    (x0, y0), (x1, y1) = box
    pts = [transform_point(p, xy, orientation) for p in ([x0, y0], [x0, y1], [x1, y0], [x1, y1])]
    return min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)


def partition(circuit: dict[str, Any], symbols: Path) -> set[frozenset[str]]:
    """Which pins are joined to which (names of the drawn nets do not matter)."""
    derived = check(circuit, symbols)
    return {frozenset(members) for members in derived["nets"].values()}


def content(circuit: dict[str, Any]) -> str:
    return json.dumps({k: v for k, v in circuit.items() if k != "revision"}, sort_keys=True)


def order(text: str) -> list[str | None]:
    """Subcircuits children-first, then the top level (None) if it has devices."""
    cells = subcircuits(text)
    deps = {name: {d.model for d in parse_spice(text, name) if d.kind == "subckt" and d.model in cells} for name in cells}
    done: list[str | None] = []
    while len(done) < len(cells):
        ready = [n for n in cells if n not in done and deps[n] <= set(done)]
        if not ready:
            raise ValueError("circular subcircuits")
        done.extend(sorted(ready))
    if parse_spice(text):
        done.append(None)
    return done


def grid_place(template: list[dict], symbols_root: Path, rng: random.Random) -> list[dict]:
    items = []
    for action in template:
        orient = rng.choice(ORIENTS)
        key = (port_symbol_key({"direction": action.get("direction", "inputOutput")}) if action["op"] == "add_port"
               else f"{action['lib']}/{action['cell']}/{action.get('view', 'symbol')}")
        symbol = json.loads((symbols_root / f"{key}.json").read_text(encoding="utf-8"))
        items.append((action, orient, box_at(selection_box(symbol), [0, 0], orient)))
    pitch_x = up(max(b[2] - b[0] for _, _, b in items) + 1.25, 0.25)
    pitch_y = up(max(b[3] - b[1] for _, _, b in items) + 1.25, 0.25)
    cols = max(1, math.ceil(math.sqrt(len(items))))
    rng.shuffle(items)
    out = []
    for n, (action, orient, (x0, y0, _, _)) in enumerate(items):
        col, row = n % cols, n // cols
        at = [up(col * pitch_x - x0), up(-row * pitch_y - y0)]
        placed = {k: v for k, v in action.items() if k not in ("at", "comment")}
        out.append({**placed, "at": at, "orientation": orient})
    return out


def run_unit(project: Project, text: str, netlist: Path, cell: str, subckt: str | None, rng: random.Random,
             edits: int) -> dict[str, Any]:
    result: dict[str, Any] = {"design": cell, "subckt": subckt}
    argv = ["--project", str(project.file), "new", cell, "--from", str(netlist)] + (["--subckt", subckt] if subckt else [])
    code, out = quiet(argv)
    if code:
        return {**result, "stage": "scaffold", "error": out.strip()[-400:]}
    path = project.circuit(cell)
    symbols = project.symbols
    template = json.loads((project.design(cell) / "place_template.json").read_text(encoding="utf-8"))
    placement = grid_place(template, symbols, rng)
    receipt = apply_actions(path, symbols, placement)
    if not receipt.get("applied"):
        return {**result, "stage": "place", "error": receipt.get("error")}
    circuit = json.loads(path.read_text())
    result["parts"] = len(circuit["instances"])
    result["pins"] = len(circuit.get("ports", {}))

    # Wire like an agent: connect_net, then rails around the net's pins if the router refuses.
    members: dict[str, int] = {}
    for inst in circuit["instances"]:
        for net in inst.get("terms", {}).values():
            members[net] = members.get(net, 0) + 1
    for net in circuit.get("ports", {}):
        members[net] = members.get(net, 0) + 1
    nets = sorted((n for n, k in members.items() if k > 1), key=lambda n: (members[n], n))
    routed = {"connect_net": 0, "rail": 0, "refused": 0}
    refusals_unchanged = True
    for net in nets:
        before = path.read_bytes()
        attempts = [[{"op": "connect_net", "net": net}]]
        pins = [p for p in check(json.loads(path.read_text()), symbols)["anchors"]
                if json.loads(path.read_text())]  # positions for rails
        table = {f"{a['instance']}.{a['terminal']}": a["point"] for a in pins}
        here = [pt for inst in circuit["instances"] for t, n in inst.get("terms", {}).items() if n == net
                for pt in [table.get(f"{inst['name']}.{t}")] if pt]
        if here:
            ys, xs = [p[1] for p in here], [p[0] for p in here]
            attempts += [[{"op": "connect_net", "net": net, "trunk": {"y": up(min(ys) - 0.5) - 0.5}}],
                         [{"op": "connect_net", "net": net, "trunk": {"y": up(max(ys) + 0.5)}}],
                         [{"op": "connect_net", "net": net, "trunk": {"x": up(min(xs) - 0.5) - 0.5}}],
                         [{"op": "connect_net", "net": net, "trunk": {"x": up(max(xs) + 0.5)}}]]
        for i, batch in enumerate(attempts):
            r = apply_actions(path, symbols, batch)
            if r.get("applied"):
                routed["connect_net" if i == 0 else "rail"] += 1
                break
            refusals_unchanged &= path.read_bytes() == before
        else:
            routed["refused"] += 1
    result["nets"] = len(nets)
    result["routing"] = routed

    # Follow describe's to-do list once.
    report = describe(json.loads(path.read_text()), symbols, path)
    followed = 0
    for item in report["todo"]:
        if isinstance(item.get("suggested"), dict):
            before = path.read_bytes()
            r = apply_actions(path, symbols, [item["suggested"]])
            followed += bool(r.get("applied"))
            if not r.get("applied"):
                refusals_unchanged &= path.read_bytes() == before
    result["todo_followed"] = followed

    # Random edits: connections must never change; refusals must change nothing; undo/redo exact.
    start = json.loads(path.read_text())
    start_partition = partition(start, symbols)
    applied, refused, violations = 0, 0, []
    names = [i["name"] for i in start["instances"]]
    for _ in range(edits):
        name = rng.choice(names)
        kind = rng.choice(["move", "move", "rotate", "mirror"])
        if kind == "move":
            action = {"op": "move", "instance": name, "by": [rng.choice([-1, -0.5, -0.25, 0, 0.25, 0.5, 1]),
                                                             rng.choice([-1, -0.5, -0.25, 0.25, 0.5, 1])]}
        elif kind == "rotate":
            action = {"op": "rotate", "instance": name, "angle": rng.choice([90, 180, 270])}
        else:
            action = {"op": "mirror", "instance": name, "axis": rng.choice(["x", "y"])}
        before_bytes = path.read_bytes()
        before = partition(json.loads(path.read_text()), symbols)
        r = apply_actions(path, symbols, [action])
        if r.get("applied") and not r.get("unchanged"):
            applied += 1
            after = partition(json.loads(path.read_text()), symbols)
            if after != before:
                violations.append({"action": action, "joined_or_split": sorted(map(sorted, after ^ before))[:4]})
        elif not r.get("applied"):
            refused += 1
            if path.read_bytes() != before_bytes:
                violations.append({"action": action, "refused_but_changed": True})
    end = json.loads(path.read_text())
    for _ in range(applied):
        step_history(path, "undo")
    undo_ok = content(json.loads(path.read_text())) == content(start)
    for _ in range(applied):
        step_history(path, "redo")
    redo_ok = content(json.loads(path.read_text())) == content(end)
    result["edits"] = {"applied": applied, "refused": refused, "violations": violations,
                       "undo_exact": undo_ok, "redo_exact": redo_ok,
                       "connections_kept": partition(json.loads(path.read_text()), symbols) == start_partition or bool(violations)}

    final = json.loads(path.read_text())
    derived = check(final, symbols)
    errors = [i["kind"] for i in derived["issues"] if i["severity"] == "error"]
    result["check"] = f"{derived['comparison']['status']} {derived['comparison']['matched']}/{derived['comparison']['total']}"
    result["errors"] = errors
    code, out = quiet(["--project", str(project.file), "grade", cell])
    try:
        result["grade"] = json.loads(out[out.index("{"):])["verdict"]
    except (ValueError, KeyError):
        result["grade"] = f"error: {out.strip()[-200:]}"
    result["refusals_left_file_unchanged"] = refusals_unchanged
    if subckt:
        quiet(["--project", str(project.file), "symbol", cell, "--provisional"])
    return result


def verdict(r: dict[str, Any]) -> str:
    if r.get("error"):
        return f"ERROR ({r.get('stage')})"
    e = r["edits"]
    defects = bool(e["violations"]) or not e["undo_exact"] or not e["redo_exact"] or not r["refusals_left_file_unchanged"]
    passed = r["check"].startswith("pass")
    if passed and r["grade"] != "match":
        defects = True  # the check and the grade disagree
    if defects:
        return "DEFECT"
    return "COMPLETE" if passed and not r["errors"] else "INCOMPLETE (drawing)"


def make_run(base: Path, name: str) -> Project:
    """An isolated project folder sharing the base project's settings and symbols."""
    config = tomllib.loads((base / "vdraw.toml").read_text(encoding="utf-8"))
    run = base / "runs" / name
    run.mkdir(parents=True, exist_ok=True)
    text = (base / "vdraw.toml").read_text(encoding="utf-8")
    symbols = (base / config["project"].get("symbols", "symbols")).resolve()
    text = re.sub(r'(?m)^symbols\s*=.*$', f'symbols = "{symbols}"', text)
    (run / "vdraw.toml").write_text(text, encoding="utf-8")
    return Project(run / "vdraw.toml")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--project", type=Path, required=True, help="base project (device map, symbols)")
    parser.add_argument("netlists", type=Path, nargs="+")
    parser.add_argument("--seeds", type=int, nargs="+", default=[1])
    parser.add_argument("--edits", type=int, default=12)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    base = args.project.resolve()
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    rows = []
    for netlist in args.netlists:
        text = netlist.read_text(encoding="utf-8")
        name = re.sub(r"[^A-Za-z0-9_]", "_", netlist.parent.name if netlist.stem == "circuit" else netlist.stem)
        for seed in args.seeds:
            project = make_run(base, f"{stamp}/{name}_s{seed}")
            rng = random.Random(f"{name}:{seed}")
            for unit in order(text):
                cell = unit or ("top_" + name)[:60]
                try:
                    r = run_unit(project, text, netlist.resolve(), cell, unit, rng, args.edits)
                except Exception as error:  # report and continue with the next unit
                    r = {"design": cell, "stage": "driver", "error": f"{type(error).__name__}: {error}"}
                r.update({"netlist": name, "seed": seed, "verdict": verdict(r)})
                rows.append(r)
                e = r.get("edits", {})
                print(f"{r['verdict']:<22} {name:<38} s{seed} {cell:<28} parts={r.get('parts', '-'):<3} "
                      f"nets={r.get('nets', '-'):<3} routing={r.get('routing')} check={r.get('check')} grade={r.get('grade')} "
                      f"edits={e.get('applied')}/{e.get('refused')} undo={e.get('undo_exact')} redo={e.get('redo_exact')}"
                      + (f" ERROR {r['error']}" if r.get("error") else ""), flush=True)
    out = args.out or base / "reports" / f"stress-{stamp}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rows, indent=2, default=str) + "\n", encoding="utf-8")
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["verdict"].split(" ")[0]] = counts.get(r["verdict"].split(" ")[0], 0) + 1
    print(json.dumps({"units": len(rows), **counts, "report": str(out)}))
    return 1 if counts.get("DEFECT") or counts.get("ERROR") else 0


if __name__ == "__main__":
    raise SystemExit(main())
