"""Validation harness: is every accepted connection built exactly, and does the built schematic work?

    python3 tools/validate.py --project PROJECT SUITE_DIR [--seeds 1 2] [--only NAME] [--offline]

For each SPICE netlist in SUITE_DIR and each seed:

1. Scaffold a design (`vdraw new --from`), then draw it with a fixed, layout-agnostic
   drawer: parts in a row with seeded random orientations (all eight occur), every pin
   led out on a private offset to a private vertical channel, and every net on its own
   rail below the row. Different nets never touch by construction, so a mismatch is a
   tool defect, not a layout choice. Optional `*ports: name:direction ...` lines add pins.
2. `vdraw check` (must pass) and `vdraw grade` against the netlist.
3. `vdraw build`: the Virtuoso build with its own gates, Virtuoso's netlist graded
   against the reference, and a DC operating point of the built cell.
4. A stand-alone Spectre run of the reference netlist itself (same models), and a
   node-by-node comparison with the built cell's operating point.

Results go to PROJECT/reports/validation-<time>.json and .md. Drawing quality is not
judged: that depends on whoever draws (an LLM or a person).
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import json
import math
import os
from pathlib import Path
import random
import re
import subprocess
import sys
import tomllib
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from virtuoso_draw.devices import DeviceMap  # noqa: E402
from virtuoso_draw.geometry import ORIENTATIONS, load_symbols, symbol_key, transform_point  # noqa: E402
from virtuoso_draw.model import GRID, PORT, pin_table, port_symbol_key, selection_box  # noqa: E402
from virtuoso_draw.spice import GROUND, parse_spice  # noqa: E402

CANVAS = [sys.executable, "-m", "virtuoso_draw.cli"]
STEP = 0.125          # lead offset step per pin
GAP = 0.375           # clear space between neighbouring parts' wiring
RAIL_PITCH = 0.25
TOLERANCE_V = 1e-3    # operating-point agreement between the built cell and the reference


def vdraw(project: Path, *args: str, stdin: str | None = None) -> tuple[int, Any]:
    run = subprocess.run([*CANVAS, "--project", str(project), *args], input=stdin, capture_output=True,
                         text=True, cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)})
    text = run.stdout.strip()
    try:
        return run.returncode, json.loads(text[text.index("{"):]) if "{" in text else {"output": text, "stderr": run.stderr[-2000:]}
    except json.JSONDecodeError:
        return run.returncode, {"output": text[-2000:], "stderr": run.stderr[-2000:]}


def floor_grid(v: float) -> float:
    return math.floor(v / GRID + 1e-9) * GRID


def ceil_grid(v: float) -> float:
    return math.ceil(v / GRID - 1e-9) * GRID


def box_at(box: list[list[float]], xy: list[float], orientation: str) -> tuple[float, float, float, float]:
    (x0, y0), (x1, y1) = box
    pts = [transform_point(p, xy, orientation) for p in ([x0, y0], [x0, y1], [x1, y0], [x1, y1])]
    return min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)


def ports_of(text: str) -> dict[str, str]:
    ports = {}
    for line in text.splitlines():
        if line.lower().startswith("*ports:"):
            for item in line.split(":", 1)[1].split():
                name, _, direction = item.partition(":")
                ports[name] = direction or "inputOutput"
    return ports


def place_actions(template: list[dict], ports: dict[str, str], symbols_root: Path, rng: random.Random) -> list[dict]:
    """Every part and pin in one row, each in a random orientation, spaced for its private wiring."""
    actions, cursor = [], 0.0
    items = [("inst", a) for a in template] + [("port", (n, d)) for n, d in ports.items()]
    for kind, item in items:
        orientation = rng.choice(sorted(ORIENTATIONS))
        if kind == "inst":
            key = f"{item['lib']}/{item['cell']}/{item.get('view', 'symbol')}"
        else:
            key = port_symbol_key({"direction": item[1]})
        symbol = json.loads((symbols_root / f"{key}.json").read_text(encoding="utf-8"))
        pins = len(symbol["geometry"]["pins"])
        margin = STEP * (pins + 1)
        x0, y0, x1, _ = box_at(selection_box(symbol), [0, 0], orientation)
        at = [ceil_grid(cursor + margin - x0), ceil_grid(-y0)]
        cursor = at[0] + x1 + margin + GAP
        if kind == "inst":
            actions.append({**{k: v for k, v in item.items() if k not in ("at", "comment")}, "at": at, "orientation": orientation})
        else:
            actions.append({"op": "add_port", "name": item[0], "direction": item[1], "at": at, "orientation": orientation})
    return actions


def wire_actions(circuit: dict, symbols_root: Path) -> list[dict]:
    """Private lead and channel per pin, one rail per net; nets never meet."""
    symbols = load_symbols(symbols_root, circuit["instances"], circuit.get("ports"))
    table = pin_table(circuit, symbols)
    owners: dict[str, tuple[float, float, float, float]] = {}
    for inst in circuit["instances"]:
        owners[inst["name"]] = box_at(selection_box(symbols[symbol_key(inst)]), inst["placement"]["xy"], inst["placement"]["orientation"])
    for name, port in circuit.get("ports", {}).items():
        sym = symbols[port_symbol_key(port)]
        owners[f"port:{name}"] = box_at(selection_box(sym), port["placement"]["xy"], port["placement"]["orientation"])
    by_owner: dict[str, list[tuple[Any, dict]]] = {}
    for key, info in table.items():
        owner = f"port:{key[1]}" if key[0] == PORT else key[0]
        by_owner.setdefault(owner, []).append((key, info))
    paths: dict[str, list[tuple[str, list[list[float]]]]] = {}
    lowest = 0.0
    for owner, pins in by_owner.items():
        bx0, by0, bx1, by1 = owners[owner]
        X0, Y0, X1, Y1 = floor_grid(bx0), floor_grid(by0), ceil_grid(bx1), ceil_grid(by1)
        for j, (key, info) in enumerate(sorted(pins, key=lambda p: str(p[0]))):
            net = info.get("declared")
            if not net:
                continue
            o = STEP * (j + 1)
            px, py = info["at"]
            xc = X1 + o
            d = info["direction"]
            if d == "E":
                pts = [[px, py], [xc, py]]
            elif d == "N":
                pts = [[px, py], [px, Y1 + o], [xc, Y1 + o]]
            elif d == "S":
                pts = [[px, py], [px, Y0 - o], [xc, Y0 - o]]
            else:  # W
                pts = [[px, py], [X0 - o, py], [X0 - o, Y0 - o], [xc, Y0 - o]]
            lowest = min(lowest, Y0 - o)
            ref = info["pin"]
            paths.setdefault(net, []).append((ref, pts))
    actions = []
    nets = sorted(n for n, members in paths.items() if len(members) > 1)
    for k, net in enumerate(nets):
        y = floor_grid(lowest) - 0.5 - RAIL_PITCH * k
        xs = []
        for ref, pts in paths[net]:
            route = [ref] + [p for p in pts[1:]] + [[pts[-1][0], y]]
            cleaned = [route[0]]
            for p in route[1:]:  # drop repeated points (a pin already level with its corner)
                prev = pts[0] if cleaned[-1] == ref else cleaned[-1]
                if abs(p[0] - prev[0]) > 1e-9 or abs(p[1] - prev[1]) > 1e-9:
                    cleaned.append(p)
            actions.append({"op": "add_wire", "points": cleaned})
            xs.append(pts[-1][0])
        actions.append({"op": "add_wire", "points": [[min(xs), y], [max(xs), y]]})
    return actions


# ------------------------------------------------------------------ reference simulation

def instance_parameters(netlist: Path) -> dict[str, str]:
    """Instance name -> parameter text, from Virtuoso's exported netlist (top level only)."""
    joined, out = [], {}
    for raw in netlist.read_text(errors="replace").splitlines():
        if joined and joined[-1].endswith("\\"):
            joined[-1] = joined[-1][:-1] + " " + raw.strip()
        else:
            joined.append(raw.strip())
    depth = 0
    for line in joined:
        if line.startswith("subckt "):
            depth += 1
        elif line.startswith("ends"):
            depth -= 1
        match = re.match(r"^(\S+)\s+\([^)]*\)\s+\S+\s*(.*)$", line)
        if depth == 0 and match:
            out[match.group(1)] = match.group(2)
    return out


def spectre_reference(text: str, devices: DeviceMap, models: list[dict], folder: Path, settings: dict,
                      variables: dict[str, str], parameters: dict[str, str] | None = None) -> dict[str, Any]:
    """Simulate the reference netlist itself with Spectre: the functional ground truth.

    Connections always come from the reference. With `parameters` (instance name -> text, from the
    built cell's netlist), PDK devices take the same parameters as the built cell, so any remaining
    difference can only come from wiring.
    """
    node = lambda n: "0" if n == GROUND else n
    lines = ["simulator lang=spectre", "global 0"]
    if variables:
        lines.append("parameters " + " ".join(f"{k}={v}" for k, v in variables.items()))
    for m in models:
        lines.append(f'include "{m["file"]}"' + (f' section={m["section"]}' if m.get("section") else ""))
    generic = {"resistor": ("resistor", "r"), "capacitor": ("capacitor", "c"), "inductor": ("inductor", "l"),
               "vsource": ("vsource", "dc"), "isource": ("isource", "dc")}
    for d in devices.classify(parse_spice(text)):
        nodes = " ".join(node(n) for n in d.nodes)
        if d.model and devices.for_model(d.model):
            params = " ".join(f"{k}={v}" for k, v in d.params.items() if k != "value")
            if parameters and d.name in parameters:
                params = parameters[d.name]
            lines.append(f"{d.name} ({nodes}) {d.model} {params}".rstrip())
        else:
            master, key = generic[d.kind]
            value = d.params.get("value") or d.params.get("dc")
            extra = " type=dc" if d.kind in ("vsource", "isource") else ""
            lines.append(f"{d.name} ({nodes}) {master} {key}={value}{extra}")
    lines.append("dcop dc")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "reference.scs").write_text("\n".join(lines) + "\n", encoding="utf-8")
    env = {**os.environ, **settings.get("env", {})}
    env["PATH"] = str(Path(settings["spectre"]).parent) + ":" + env.get("PATH", "")
    run = subprocess.run([settings["spectre"], "reference.scs", "-format", "psfascii", "-raw", "psf", "+log", "spectre.log"],
                         cwd=folder, capture_output=True, text=True, env=env, timeout=600)
    log = (folder / "spectre.log").read_text(errors="replace") if (folder / "spectre.log").exists() else run.stdout
    errors = re.search(r"spectre completes with (\d+) errors?", log)
    result = next((folder / "psf").glob("dcop*.dc"), None) if (folder / "psf").exists() else None
    voltages = {}
    if result:
        in_values = False
        for line in result.read_text(errors="replace").splitlines():
            if line.startswith("VALUE"):
                in_values = True
                continue
            match = re.match(r'"([^"]+)"\s+"?V"?\s*([-+0-9.eE]+)', line) or re.match(r'"([^"]+)"\s+([-+0-9.eE]+)', line)
            if in_values and match:
                voltages[match.group(1)] = float(match.group(2))
    return {"status": "complete" if errors and errors.group(1) == "0" and voltages else "failed",
            "spectre_errors": int(errors.group(1)) if errors else None, "node_voltages": voltages,
            "messages": list(dict.fromkeys(re.findall(r"ERROR \([A-Z]+-\d+\):(.*)", log)))[:3]}


def compare(built: dict[str, float], reference: dict[str, float]) -> dict[str, Any]:
    reference = {n: v for n, v in reference.items() if "." not in n and ":" not in n}  # skip model-internal nodes
    common = sorted(set(built) & set(reference))
    diffs = {n: abs(built[n] - reference[n]) for n in common}
    worst = max(diffs, key=diffs.get) if diffs else None
    return {"nets_compared": len(common), "max_abs_diff_V": diffs[worst] if worst else None, "worst_net": worst,
            "agree": bool(common) and diffs[worst] <= TOLERANCE_V,
            "only_in_built": sorted(set(built) - set(reference)), "only_in_reference": sorted(set(reference) - set(built))}


# ------------------------------------------------------------------ one case

def run_case(project: Path, cfg: dict, netlist: Path, seed: int, offline: bool, symbols_root: Path, devices: DeviceMap) -> dict[str, Any]:
    name = netlist.stem
    design = f"V_{name.upper()}_S{seed}"
    case: dict[str, Any] = {"circuit": name, "seed": seed, "design": design}
    text = netlist.read_text(encoding="utf-8")
    folder = project / cfg["project"].get("designs", "designs") / design
    if not (folder / "circuit.json").exists():
        code, out = vdraw(project, "new", design, "--from", str(netlist))
        if code:
            return {**case, "stage": "scaffold", "error": out}
        template = json.loads((folder / "place_template.json").read_text(encoding="utf-8"))
        rng = random.Random(f"{name}:{seed}")
        placement = place_actions(template, ports_of(text), symbols_root, rng)
        code, out = vdraw(project, "edit", design, "-", stdin=json.dumps(placement))
        if code or not out.get("applied"):
            return {**case, "stage": "place", "error": out.get("error", out)}
        circuit = json.loads((folder / "circuit.json").read_text(encoding="utf-8"))
        wiring = wire_actions(circuit, symbols_root)
        code, out = vdraw(project, "edit", design, "-", stdin=json.dumps(wiring))
        if code or not out.get("applied"):
            return {**case, "stage": "wire", "error": out.get("error", out)}
    circuit = json.loads((folder / "circuit.json").read_text(encoding="utf-8"))
    case["parts"] = len(circuit["instances"])
    case["pins"] = len(circuit.get("ports", {}))
    case["wires"] = len(circuit["routing"]["wires"])
    case["orientations"] = sorted({i["placement"]["orientation"] for i in circuit["instances"]})
    code, out = vdraw(project, "check", design)
    comparison = out.get("comparison", {})
    case["check"] = f"{comparison.get('status')} {comparison.get('matched')}/{comparison.get('total')}"
    case["check_errors"] = [i["kind"] for i in out.get("issues", []) if i.get("severity") == "error"]
    code, out = vdraw(project, "grade", design)
    case["grade_canvas"] = out.get("verdict")
    if offline or not case["check"].startswith("pass") or case["check_errors"]:
        return case
    case.update(functional(project, cfg, design, text, devices))
    return case


def functional(project: Path, cfg: dict, design: str, text: str, devices: DeviceMap, build: bool = True) -> dict[str, Any]:
    """Build (if not built yet), then compare the built cell's operating point with Spectre on the netlist itself."""
    case: dict[str, Any] = {}
    folder = project / cfg["project"].get("designs", "designs") / design
    builds = folder / "builds.json"
    done = [b for b in json.loads(builds.read_text())] if builds.exists() else []
    record = next((b for b in reversed(done) if b.get("status") in ("verified", "built_not_usable")), None)
    if record is None and build:
        code, record = vdraw(project, "build", design)
    record = record or {}
    case["build"] = {k: record.get(k) for k in ("target", "status", "wire_grid_steps", "grade", "error")}
    simulation = record.get("simulation") or {}
    if simulation.get("status") != "complete" and record.get("target"):  # e.g. variables added since the build
        _, simulation = vdraw(project, "sim", design, "--target", record["target"])
    built = simulation.get("node_voltages") or {}
    case["sim_built"] = simulation.get("status")
    models = [m if isinstance(m, dict) else {"file": m} for m in cfg.get("simulation", {}).get("model_files", [])]
    variables = {k: str(v) for k, v in cfg.get("simulation", {}).get("variables", {}).items()}
    same = instance_parameters(Path(record["netlist"])) if record.get("netlist") else {}
    reference = spectre_reference(text, devices, models, project / "evidence" / f"reference-{design}", cfg["validation"],
                                  variables, same)
    plain = spectre_reference(text, devices, models, project / "evidence" / f"reference-plain-{design}", cfg["validation"],
                              variables)
    case["sim_reference"] = reference["status"]
    if reference["messages"]:
        case["reference_messages"] = reference["messages"]
    case["operating_point"] = compare(built, reference["node_voltages"])
    # Information only: the effect of the PDK's default layout parameters (not a wiring property).
    case["operating_point_netlist_parameters_only"] = compare(built, plain["node_voltages"])
    return case


def verdict(case: dict) -> str:
    if case.get("error"):
        return f"FAIL ({case.get('stage')})"
    ok = case.get("check", "").startswith("pass") and not case.get("check_errors") and case.get("grade_canvas") == "match"
    if "build" not in case:
        return "PASS (offline)" if ok else "FAIL (drawing)"
    b = case["build"]
    ok = ok and b.get("status") in ("verified", "built_not_usable") and case.get("sim_built") == "complete" \
        and b.get("grade") == "match"
    steps = (b.get("wire_grid_steps") or "0/1").split("/")
    ok = ok and steps[0] == steps[1]
    op = case.get("operating_point", {})
    return "PASS" if ok and op.get("agree") else "FAIL"


def main_functional(argv: list[str]) -> int:
    """tools/validate.py functional --project RUN_DIR DESIGN NETLIST: build (if needed) and compare with Spectre."""
    parser = argparse.ArgumentParser(prog="validate.py functional")
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("design")
    parser.add_argument("netlist", type=Path)
    args = parser.parse_args(argv)
    project = args.project.resolve()
    cfg = tomllib.loads((project / "vdraw.toml").read_text(encoding="utf-8"))
    result = functional(project, cfg, args.design, args.netlist.read_text(encoding="utf-8"), DeviceMap.from_config(cfg))
    print(json.dumps(result, indent=2))
    op = result.get("operating_point", {})
    b = result["build"]
    steps = (b.get("wire_grid_steps") or "0/1").split("/")
    ok = b.get("status") in ("verified", "built_not_usable") and b.get("grade") == "match" and steps[0] == steps[1] and op.get("agree")
    return 0 if ok else 1


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "functional":
        return main_functional(sys.argv[2:])
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("suite", type=Path)
    parser.add_argument("--seeds", type=int, nargs="+", default=[1])
    parser.add_argument("--only", nargs="*")
    parser.add_argument("--offline", action="store_true", help="draw, check and grade only")
    args = parser.parse_args()
    project = args.project.resolve()
    cfg = tomllib.loads((project / "vdraw.toml").read_text(encoding="utf-8"))
    symbols_root = project / cfg["project"].get("symbols", "symbols")
    devices = DeviceMap.from_config(cfg)
    cases = []
    for netlist in sorted(args.suite.glob("*.sp")):
        if args.only and netlist.stem not in args.only:
            continue
        for seed in args.seeds:
            case = run_case(project, cfg, netlist, seed, args.offline, symbols_root, devices)
            case["verdict"] = verdict(case)
            cases.append(case)
            op = case.get("operating_point", {})
            print(f"{case['verdict']:<16} {case['design']:<34} check={case.get('check')} grade={case.get('grade_canvas')} "
                  f"build={case.get('build', {}).get('status')} {case.get('build', {}).get('wire_grid_steps')} "
                  f"vgrade={case.get('build', {}).get('grade')} op_diff={op.get('max_abs_diff_V')}", flush=True)
    when = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    reports = project / "reports"
    reports.mkdir(exist_ok=True)
    (reports / f"validation-{when}.json").write_text(json.dumps(cases, indent=2) + "\n", encoding="utf-8")
    passed = sum(c["verdict"].startswith("PASS") for c in cases)
    print(f"{passed}/{len(cases)} passed; report {reports / f'validation-{when}.json'}")
    return 0 if passed == len(cases) else 1


if __name__ == "__main__":
    raise SystemExit(main())
