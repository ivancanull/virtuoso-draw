"""vdraw: one command for the Virtuoso Draw workflow, driven by a project's vdraw.toml.

  vdraw new CELL [--from ref.sp [--subckt NAME]]  start a design (optionally scaffolded from a netlist)
  vdraw edit CELL ACTIONS|-          apply an action batch (missing symbols are exported, then retried)
  vdraw undo CELL / redo CELL
  vdraw describe CELL [--json]        short state and to-do list (unwired nets, issues, open comments)
  vdraw comment CELL TEXT --on instance=M1   pin a review comment; vdraw comments CELL; vdraw resolve CELL ID NOTE
  vdraw pins CELL [INSTANCE...]      pin positions, directions and nets
  vdraw check CELL                   comparison with declared terms, plus issues
  vdraw image CELL [--region ...]    PNG and netlist readback into designs/CELL/readback/
  vdraw serve [--port N]             one server for every design (pick designs in the page)
  vdraw open CELL [--port N]         link to CELL; starts the server if it is not running
  vdraw grade CELL [--virtuoso]      graph comparison with designs/CELL/reference.sp
  vdraw build CELL [--name NAME]     build in Virtuoso (exact placement and routing), capture image, grade
  vdraw symbol CELL [--provisional]  the cell's symbol for other designs: provisional now (offline),
                                      then the identical one in Virtuoso after the build
  vdraw cdf CELL --like LIB/CELL [--drop P ...]  give a built cell the parameters (base CDF) of the cell it redraws
  vdraw sim CELL                     DC operating point of the built cell via Virtuoso (also run by build
                                      when [simulation] model_files is set)
  vdraw import LIB CELL [--as NAME]  read an existing Virtuoso schematic (read-only) into a design
  vdraw score CELL [CELL...]         rank drawings of one circuit (e.g. by several agents): correct first,
                                      then crossings, bends, wire length, area
  vdraw mcp                           serve these tools to an agent (Model Context Protocol, stdio)
  vdraw status                       designs with their latest check, grade and build
  vdraw init DIR --library L ...     new project for a PDK; Bridge settings; device map from --catalog or --device
  vdraw setup [--create-library]     live session: create the library if missing, export needed symbols
  vdraw devices                      list the device map and check it against the exported symbols
  vdraw master LIB/CELL [--orientation O]  a symbol's pins, outward directions and box per orientation

The project is found from --project, $VDRAW_PROJECT, or the nearest vdraw.toml
above the current directory.
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tomllib
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
VIRTUOSO_COMMANDS = {"build", "sim", "import", "setup"}


class Project:
    def __init__(self, path: Path) -> None:
        self.file = path
        self.root = path.parent
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        p = data["project"]
        resolve = lambda v: Path(v) if Path(v).is_absolute() else self.root / v
        self.library = p["library"]
        self.designs = resolve(p.get("designs", "designs"))
        self.symbols = resolve(p.get("symbols", "symbols"))
        self.evidence = resolve(p.get("evidence", "evidence"))
        from .backends import load_backend

        self.backend = load_backend(data, resolve, self.library)
        self.port = int(data.get("server", {}).get("port", 8765))
        self.keep_window_open = bool(data.get("build", {}).get("keep_window_open", True))
        # A build proves values, variables and connections; whether the circuit works is not its job.
        # The DC operating point runs after a build only when asked; `vdraw sim` runs it any time.
        self.dc_check = bool(data.get("build", {}).get("dc_check", False))
        self.model_files = [m if isinstance(m, dict) else {"file": m}
                            for m in data.get("simulation", {}).get("model_files", [])]
        # Global simulation variables some PDKs require (e.g. a metal-stack selector).
        self.sim_variables = {k: str(v) for k, v in data.get("simulation", {}).get("variables", {}).items()}
        from .devices import DeviceMap

        self.devices = DeviceMap.from_config(data)
        # Layout: the manufacturing grid (um) every coordinate must lie on, and optional layer colours.
        layout = data.get("layout", {})
        self.layout_grid = float(layout["grid"]) if "grid" in layout else None
        self.layout_colors = dict(layout.get("colors", {}))
        # Technology facts read from Virtuoso by `vdraw layout setup` (PDK-derived, like the symbol cache).
        self.layout_tech = self.symbols / "_layout" / "tech.json"

    def design(self, cell: str) -> Path:
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", cell):
            raise SystemExit(f"cell names use letters, digits and _: {cell!r}")
        return self.designs / cell

    def cell_ports(self, cell: str) -> list[str] | None:
        """Pin names of a design in this project (None if there is no such design)."""
        path = self.designs / cell / "circuit.json"
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", cell) or not path.is_file():
            return None
        return list(json.loads(path.read_text(encoding="utf-8")).get("ports", {}))

    def circuit(self, cell: str) -> Path:
        path = self.design(cell) / "circuit.json"
        if not path.is_file():
            raise SystemExit(f"no design {cell!r}; start one with: vdraw new {cell}")
        return path


PROJECT_FILES = ("vdraw.toml", "canvas.toml")  # canvas.toml: the name before the rename, still read


def _project_file(folder: Path) -> Path | None:
    for name in PROJECT_FILES:
        if (folder / name).is_file():
            if name != PROJECT_FILES[0]:
                print(f"note: {folder / name} uses the old name; rename it to {PROJECT_FILES[0]}", file=sys.stderr)
            return folder / name
    return None


def find_project(explicit: Path | None) -> Project:
    if explicit:
        if explicit.suffix == ".toml":
            return Project(explicit)
        found = _project_file(explicit)
        if not found:
            raise SystemExit(f"no {PROJECT_FILES[0]} in {explicit}")
        return Project(found)
    env = os.environ.get("VDRAW_PROJECT") or os.environ.get("CANVAS_PROJECT")
    if env:
        return find_project(Path(env))
    for folder in [Path.cwd(), *Path.cwd().parents]:
        found = _project_file(folder)
        if found:
            return Project(found)
    raise SystemExit("no vdraw.toml found; pass --project or set VDRAW_PROJECT")


def stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def show(value: Any) -> None:
    print(json.dumps(value, indent=2))


def export_symbols(project: Project, keys: list[str]) -> dict[str, Any]:
    """Export the named masters (lib/cell/view) read-only into the project's symbol cache."""
    record = project.backend.export_symbols(keys, project.symbols, project.evidence / f"symbol-request-{stamp()}.json")
    if record.get("status") != "complete":
        raise SystemExit(f"symbol export failed for {keys}: {record.get('error', record)}")
    return record


def missing_symbol_keys(message: str) -> list[str]:
    match = re.search(r"symbol geometry not exported for: (.+)$", message)
    return [k.strip() for k in match.group(1).split(",")] if match else []


# ------------------------------------------------------------------ commands

def cmd_new(project: Project, args: argparse.Namespace) -> int:
    folder = project.design(args.cell)
    if (folder / "circuit.json").exists():
        raise SystemExit(f"design {args.cell} already exists at {folder}")
    folder.mkdir(parents=True, exist_ok=True)
    if args.source:
        from .from_spice import scaffold

        reference = Path(args.source).read_text(encoding="utf-8")
        circuit, actions = scaffold(reference, project.library, args.cell, project.devices, args.subckt)
        (folder / "reference.sp").write_text(reference, encoding="utf-8")
        if args.subckt:
            (folder / "reference.json").write_text(json.dumps({"subckt": args.subckt}) + "\n", encoding="utf-8")
        (folder / "place_template.json").write_text(json.dumps(actions, indent=2) + "\n", encoding="utf-8")
        needed = sorted({f"{a['lib']}/{a['cell']}/symbol" for a in actions if a["op"] == "place"})
        own = [k for k in needed if k.startswith(f"{project.library}/") and not (project.symbols / f"{k}.json").is_file()]
        missing = [k for k in needed if k not in own and not (project.symbols / f"{k}.json").is_file()]
        if missing:
            export_symbols(project, missing)
        if own:
            print("these cells need a symbol before they can be placed (draw each, then `vdraw symbol CELL`): "
                  + ", ".join(k.split("/")[1] for k in own), file=sys.stderr)
    else:
        circuit = {"library": project.library, "cell": args.cell, "view": "schematic", "instances": [],
                   "ports": {}, "routing": {"mode": "explicit", "wires": [], "labels": []}}
    (folder / "circuit.json").write_text(json.dumps(circuit, indent=2) + "\n", encoding="utf-8")
    show({"design": str(folder), "circuit": str(folder / "circuit.json"),
          **({"place_template": str(folder / "place_template.json"),
              "next": "fill in 'at'/'orientation' in place_template.json and run: vdraw edit "
                      f"{args.cell} {folder / 'place_template.json'}"} if args.source else {})})
    return 0


def cmd_edit(project: Project, args: argparse.Namespace) -> int:
    from .edit import apply_actions

    text = sys.stdin.read() if args.actions == "-" else Path(args.actions).read_text(encoding="utf-8")
    actions = json.loads(text)
    actions = actions if isinstance(actions, list) else [actions]
    actions = [{k: v for k, v in a.items() if k != "comment"} for a in actions]
    path = project.circuit(args.cell)
    receipt = apply_actions(path, project.symbols, actions, args.dry_run, args.expect_revision)
    for _ in range(3):  # export symbols on demand, then retry
        keys = missing_symbol_keys((receipt.get("error") or {}).get("message", ""))
        if not keys:
            break
        print(f"exporting symbols: {', '.join(keys)}", file=sys.stderr)
        export_symbols(project, keys)
        receipt = apply_actions(path, project.symbols, actions, args.dry_run, args.expect_revision)
    show(receipt)
    return 0 if receipt.get("applied") or receipt.get("dry_run") and not receipt.get("error") else 1


def cmd_history(project: Project, args: argparse.Namespace) -> int:
    from .edit import step_history

    result = step_history(project.circuit(args.cell), args.command)
    show(result)
    return 0 if result.get("applied") else 1


def cmd_pins(project: Project, args: argparse.Namespace) -> int:
    from .edit import check
    from .geometry import load_symbols
    from .model import pin_table

    circuit = json.loads(project.circuit(args.cell).read_text(encoding="utf-8"))
    symbols = load_symbols(project.symbols, circuit["instances"], circuit.get("ports"))
    derived = check(circuit, project.symbols)
    rows = []
    for (inst, term), info in pin_table(circuit, symbols).items():
        owner = term if inst == "<port>" else inst
        if args.names and owner not in args.names:
            continue
        net = term if inst == "<port>" else derived["terminals"].get(inst, {}).get(term)
        rows.append({**info, "net": net})
    show(rows)
    return 0


def cmd_check(project: Project, args: argparse.Namespace) -> int:
    from .edit import check

    derived = check(json.loads(project.circuit(args.cell).read_text(encoding="utf-8")), project.symbols)
    errors = [i for i in derived["issues"] if i["severity"] == "error"]
    show({"comparison": derived["comparison"], "issues": derived["issues"]})
    return 0 if derived["comparison"]["status"] == "pass" and not errors else 1


def cmd_image(project: Project, args: argparse.Namespace) -> int:
    out = project.design(args.cell) / "readback"
    command = [sys.executable, "-m", "virtuoso_draw.readback", str(project.circuit(args.cell)),
               "--symbols", str(project.symbols), "--out", str(out), "--size", args.size]
    if args.region:
        command.append(f"--region={args.region}")
    if args.panel:
        command.append("--panel")
    if args.theme != "dark":
        command += ["--theme", args.theme]
    run = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
    sys.stdout.write(run.stdout)
    sys.stderr.write(run.stderr)
    return run.returncode


def _running_designs(port: int) -> list[str] | None:
    """Designs served on this port by a vdraw server, or None if nothing answers."""
    import urllib.request

    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/designs", timeout=1.5) as response:
            designs = json.loads(response.read()).get("designs", [])
    except Exception:
        # A current server refuses its ordinary APIs after a source update.
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/server", timeout=1.5) as response:
                server = json.loads(response.read())
        except Exception:
            return None
        if server.get("stale"):
            raise SystemExit(f"vdraw code changed since the server on port {port} started; restart it before opening the editor")
        return None
    from .server import code_revision

    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/server", timeout=1.5) as response:
            server = json.loads(response.read())
    except Exception:
        raise SystemExit(f"vdraw server on port {port} is outdated; restart it before opening the editor")
    if server.get("stale") or server.get("revision") != code_revision():
        raise SystemExit(f"vdraw code changed since the server on port {port} started; restart it before opening the editor")
    return designs


def _serve_project(project: Project, port: int, cell: str | None, url: str | None = None) -> int:
    from urllib.parse import quote

    from .server import make_project_server

    try:
        server = make_project_server(project.designs, project.symbols, port,
                                     {"grid": project.layout_grid, "colors": project.layout_colors,
                                      "tech_path": project.layout_tech, "library": project.library})
    except OSError as error:
        raise SystemExit(f"port {port} is taken by another program ({error}); use --port or set [server] port")
    url = url or f"http://127.0.0.1:{server.server_address[1]}/" + (f"?design={quote(cell)}" if cell else "")
    print(f"vdraw: {url}  (all designs of {project.root.name}; Ctrl+C to stop)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def cmd_serve(project: Project | None, args: argparse.Namespace) -> int:
    from . import hub
    if args.port and args.port != hub.port():
        raise SystemExit("set the fixed port in ~/.config/vdraw/config.toml: [server] port = N")
    if args.install_user_service:
        show(hub.install_service())
    elif args.status:
        show(hub.status())
    elif args.stop:
        show(hub.stop())
    elif args.restart:
        show(hub.restart())
    elif args.daemon:
        show(hub.ensure())
    elif hub.status().get("running"):
        print(f"vdraw: {hub.url()} (server already running)")
    else:
        from .hub import main as run
        print(f"vdraw: {hub.url()}", flush=True)
        run()
    return 0


def cmd_open(project: Project, args: argparse.Namespace) -> int:
    from . import hub
    from urllib.parse import urlencode
    project.circuit(args.cell)
    if args.port and args.port != hub.port():
        raise SystemExit("set the fixed port in ~/.config/vdraw/config.toml")
    hub.ensure()
    print(f"vdraw: {hub.url()}index.html?" + urlencode({"project": hub.project_id(project.root), "design": args.cell}))
    return 0


def cmd_note(project: Project, args: argparse.Namespace) -> int:
    from . import hub
    folder = project.design(args.cell)
    path = folder / ("layout.json" if args.layout or (not args.schematic and (folder / "layout.json").exists()) else "circuit.json")
    if not path.exists():
        raise SystemExit(f"no design file at {path}")
    record = hub.checkpoint(path, args.text)
    show({k: v for k, v in record.items() if k != "data"})
    return 0


def _grade(project: Project, cell: str, spectre: Path | None) -> dict[str, Any]:
    from .edit import check
    from .grade import grade, read_spectre
    from .spice import devices_from_canvas, parse_spice

    from .spice import Device, _node, subcircuits

    folder = project.design(cell)
    reference_ports: list[str] = []
    if (folder / "reference.sp").is_file():
        meta = json.loads((folder / "reference.json").read_text()) if (folder / "reference.json").is_file() else {}
        text = (folder / "reference.sp").read_text(encoding="utf-8")
        reference = project.devices.classify(parse_spice(text, meta.get("subckt")))
        if meta.get("subckt"):
            reference_ports = subcircuits(text)[meta["subckt"]]
    elif (folder / "reference.scs").is_file():  # an imported schematic's own Virtuoso netlist
        reference = read_spectre(folder / "reference.scs", project.devices)
    else:
        raise SystemExit(f"{cell} has no reference.sp (or reference.scs) to grade against")
    circuit = json.loads(project.circuit(cell).read_text(encoding="utf-8"))
    if spectre is None:
        derived = check(circuit, project.symbols)
        actual = devices_from_canvas(circuit, derived["terminals"], project.devices.masters())
        drawn_ports = {name: derived.get("port_nets", {}).get(name) for name in circuit.get("ports", {})}
    else:
        actual = read_spectre(spectre, project.devices)
        for device in actual:  # cells of this library are netlisted with their pins in alphabetical order
            ports = project.cell_ports(device.model) if device.kind == "subckt" else None
            if ports:
                device.pins = sorted(ports)
        drawn_ports = {name: name for name in circuit.get("ports", {})}  # Virtuoso names a pin's net after the pin
    # Top-level pins are named: each must sit on the net its subcircuit port is on.
    if reference_ports:
        reference = reference + [Device(f"port:{p}", "port", [_node(p)], p) for p in reference_ports]
        actual = actual + [Device(f"port:{p}", "port", [net], p) for p, net in drawn_ports.items() if net]
    return grade(actual, reference)


def _builds(project: Project, cell: str) -> list[dict[str, Any]]:
    path = project.design(cell) / "builds.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []


def cmd_grade(project: Project, args: argparse.Namespace) -> int:
    spectre = None
    if args.virtuoso:
        # A build whose DC check failed (built_not_usable) still has its verified schematic and netlist.
        verified = [b for b in _builds(project, args.cell) if b.get("status") in ("verified", "built_not_usable")]
        if not verified:
            raise SystemExit(f"{args.cell} has no verified build; run: vdraw build {args.cell}")
        spectre = Path(verified[-1]["evidence"]) / "netlist" / "input.scs"
    result = _grade(project, args.cell, spectre)
    show({"against": "virtuoso netlist" if spectre else "drawing", **result})
    return 0 if result["verdict"] == "match" else 1


def cmd_build(project: Project, args: argparse.Namespace) -> int:
    from .export_virtuoso import build_plan

    folder = project.design(args.cell)
    circuit = json.loads(project.circuit(args.cell).read_text(encoding="utf-8"))
    builds = _builds(project, args.cell)
    # One cell per design: a rebuild replaces the schematic vdraw built earlier for this design (never a
    # _V2 copy). A cell vdraw did not build for this design is never touched.
    target = args.name or args.cell
    replace = target in {b["target"] for b in builds}
    when = stamp()
    try:
        plan = build_plan(circuit, project.symbols, project.library, target)
    except ValueError as error:
        raise SystemExit(f"export refused: {error}")
    plan_path = folder / "builds" / f"{target}-{when}.json"
    evidence = project.evidence / f"render-{target}-{when}"
    verb = "rebuilding (replacing its earlier build)" if replace else "building"
    print(f"{verb} {project.library}/{target} with the {project.backend.kind} backend ...", file=sys.stderr)
    outcome = project.backend.build(plan, plan_path, evidence, replace)
    record: dict[str, Any] = {"target": target, "at": when, "backend": project.backend.kind, "plan": str(plan_path),
                              "evidence": str(evidence), "status": outcome.get("status", "failed"),
                              "error": outcome.get("error"), "netlist": outcome.get("netlist"),
                              "wire_grid_steps": outcome.get("wire_grid_steps"), "replaced": replace,
                              "view": plan.get("view", "schematic"), "note": getattr(args, "note", ""),
                              "author": os.environ.get("VDRAW_AUTHOR") or os.environ.get("USER")}
    builds.append(record)
    (folder / "builds.json").write_text(json.dumps(builds, indent=2) + "\n", encoding="utf-8")
    if record["status"] == "failed" and "refusing to overwrite" in str(record["error"]):
        show({**record, "note": f"{target} exists in OA and was not built by vdraw for {args.cell}; it is left alone. "
                                "Ask the user before choosing another name with --name."})
        return 1
    if record.get("status") != "verified":
        show({**record, "note": "the evidence is kept on the run root; fix the drawing and build again (same cell)"})
        return 1
    if project.dc_check and project.model_files:  # optional: the built schematic simulates in Virtuoso
        sim = project.backend.simulate(record["target"], project.model_files, Path(record["evidence"]) / "simulation",
                                       project.sim_variables)
        record["simulation"] = {k: sim.get(k) for k in ("status", "node_voltages", "error", "spectre_messages", "hint")
                                if sim.get(k) is not None}
        if sim.get("status") != "complete":
            record["status"] = "built_not_usable"
    image = Path(record["evidence"]) / "virtuoso.png"
    capture = project.backend.capture(record["target"], image, project.keep_window_open, record["view"])
    record["image"] = str(image) if capture.get("status") == "complete" else None
    record["window_left_open"] = project.keep_window_open and record["image"] is not None
    if any((folder / f"reference.{x}").is_file() for x in ("sp", "scs")) and record.get("netlist"):
        record["grade"] = _grade(project, args.cell, Path(record["netlist"]))["verdict"]
    builds[-1] = record
    (folder / "builds.json").write_text(json.dumps(builds, indent=2) + "\n", encoding="utf-8")
    show(record)
    return 0 if record.get("grade", "match") == "match" and record["status"] == "verified" else 1


def _layout_builds(project: Project, cell: str) -> list[dict[str, Any]]:
    path = project.design(cell) / "layout-builds.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []


def cmd_layout(project: Project, args: argparse.Namespace) -> int:
    """Layouts as data: check offline, open in the canvas, build in Virtuoso and compare the readback."""
    from . import layout as lay

    if args.action == "setup":
        return _layout_setup(project)
    if args.action == "import":
        return _layout_import(project, args.cell, args.name)
    if not args.cell:
        raise SystemExit(f"vdraw layout {args.action} needs a CELL")
    if args.action == "open":
        from . import hub
        from urllib.parse import urlencode
        if args.port and args.port != hub.port():
            raise SystemExit("set the fixed port in ~/.config/vdraw/config.toml")
        hub.ensure()
        print(f"vdraw: {hub.url()}layout.html?" + urlencode({"project": hub.project_id(project.root), "design": args.cell}))
        return 0
    if project.layout_grid is None:
        raise SystemExit("set [layout] grid in vdraw.toml (the manufacturing grid in um, e.g. 0.005)")
    path = project.design(args.cell) / "layout.json"
    if not path.is_file():
        raise SystemExit(f"no layout {path}; write designs/{args.cell}/layout.json (docs/layout-format.md)")
    layout = lay.load(path)
    tech = lay.load_tech(project.layout_tech)
    if args.action == "route":
        return _layout_route(project, path, layout, tech, args.only)
    if args.action == "ground":
        return _layout_ground(project, path, layout, tech, args.only)
    if args.action == "check":
        result = lay.check(layout, project.layout_grid, tech)
        show(result)
        return 0 if result["status"] == "ok" else 1

    if project.backend.kind == "none":
        raise SystemExit("vdraw layout build needs Virtuoso ([backend] kind = \"bridge\")")
    folder = project.design(args.cell)
    builds = _layout_builds(project, args.cell)
    target = args.name or layout.get("cell") or args.cell
    replace = target in {b["target"] for b in builds}  # only the design's own earlier build is replaced
    when = stamp()
    try:
        plan = lay.build_plan(layout, project.library, target, project.layout_grid, tech)
    except ValueError as error:
        raise SystemExit(f"build refused, the check fails: {error}")
    plan_path = folder / "layout-builds" / f"{target}-{when}.json"
    evidence = project.evidence / f"layout-{target}-{when}"
    print(f"{'rebuilding' if replace else 'building'} {project.library}/{target}/{plan['view']} ...", file=sys.stderr)
    if tech is not None:
        plan["_technology_file"] = str(project.layout_tech)
    outcome = project.backend.build_layout(plan, plan_path, evidence, replace)
    record: dict[str, Any] = {"target": target, "view": plan["view"], "at": when, "plan": str(plan_path),
                              "evidence": str(evidence), "replaced": replace, "status": outcome.get("status", "failed"),
                              "error": outcome.get("error"), "note": getattr(args, "note", ""),
                              "author": os.environ.get("VDRAW_AUTHOR") or os.environ.get("USER")}
    if record["status"] == "built":
        readback = json.loads(Path(outcome["readback"]).read_text(encoding="utf-8"))
        problems = lay.compare(plan, readback, tech)
        record.update(status="verified" if not problems else "mismatch", readback=outcome["readback"],
                      differences=problems,
                      compared={"rects": len(plan["rects"]), "paths": len(plan.get("paths", [])),
                                "vias": len(plan.get("vias", [])), "instances": len(plan.get("instances", []))})
        image = evidence / "virtuoso.png"
        capture = project.backend.capture(target, image, project.keep_window_open, plan["view"])
        record["image"] = str(image) if capture.get("status") == "complete" else None
        if record["image"] is None:
            record["image_error"] = capture.get("error")
    builds.append(record)
    (folder / "layout-builds.json").write_text(json.dumps(builds, indent=2) + "\n", encoding="utf-8")
    show(record)
    return 0 if record["status"] == "verified" else 1


def _layout_route(project: Project, path: Path, layout: dict[str, Any], tech: dict[str, Any] | None,
                  only: str | None) -> int:
    """Route the layout's connections (its `route` list) and save the routed paths into layout.json."""
    from .router import route

    if tech is None:
        raise SystemExit("no technology cache; run `vdraw layout setup` once with Virtuoso running")
    if not layout.get("route"):
        raise SystemExit("this layout has no `route` list (connections to route); see docs/layout-format.md")
    chosen = set(only.split(",")) if only else None
    routed, receipts = route(layout, tech, project.layout_grid, chosen)
    if any(r["status"] == "routed" for r in receipts):
        routed["revision"] = int(layout.get("revision", 0)) + 1
        path.write_text(json.dumps(routed, indent=2) + "\n", encoding="utf-8")
    for receipt in receipts:
        receipt.pop("path", None) if receipt["status"] == "routed" else None
    show({"routed": sum(r["status"] == "routed" for r in receipts), "refused": sum(r["status"] != "routed" for r in receipts),
          "receipts": receipts, "saved": any(r["status"] == "routed" for r in receipts)})
    return 0 if all(r["status"] == "routed" for r in receipts) else 1


def _layout_ground(project: Project, path: Path, layout: dict[str, Any], tech: dict[str, Any] | None,
                   only: str | None) -> int:
    """Generate the layout's ground meshes (its `ground` list) and save them into layout.json."""
    from .ground import generate

    if tech is None:
        raise SystemExit("no technology cache; run `vdraw layout setup` once with Virtuoso running")
    if not layout.get("ground"):
        raise SystemExit("this layout has no `ground` list; see virtuoso_draw/ground.py for the spec")
    out, receipts = generate(layout, tech, set(only.split(",")) if only else None)
    if any(r["status"] == "generated" for r in receipts):
        out["revision"] = int(layout.get("revision", 0)) + 1
        path.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    show([{k: v for k, v in r.items() if k != "rects"} for r in receipts])
    return 0 if all(r["status"] == "generated" and "warning" not in r for r in receipts) else 1


def _layout_import(project: Project, source: str | None, name: str | None) -> int:
    """Load an existing Virtuoso layout (LIB/CELL) into designs/NAME/layout.json, read-only on the source."""
    from . import layout as lay
    from .layout_import import from_readback, missing_inventory

    parts = (source or "").split("/")
    if len(parts) not in (2, 3) or not all(parts) or not name:
        raise SystemExit("usage: vdraw layout import LIB/CELL[/VIEW] --name NEW_CELL")
    view = parts[2] if len(parts) == 3 else "layout"
    if project.backend.kind == "none":
        raise SystemExit("vdraw layout import needs Virtuoso")
    folder = project.design(name)
    path = folder / "layout.json"
    if path.exists():
        raise SystemExit(f"{path} exists; import into a new name")
    raw = project.evidence / f"import-{parts[1]}-{stamp()}" / "readback.json"
    raw.parent.mkdir(parents=True, exist_ok=False)
    result = project.backend.read_layout(parts[0], parts[1], view, raw)
    if result.get("status") != "complete":
        show(result)
        return 1
    readback = json.loads(raw.read_text(encoding="utf-8"))
    layout = from_readback(readback, name, f"{parts[0]}/{parts[1]}/{view}")
    folder.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(layout, indent=2) + "\n", encoding="utf-8")
    tech = lay.load_tech(project.layout_tech)
    missing = missing_inventory(layout, tech)
    summary = {"layout": str(path), "readback": str(raw), "instances": len(layout["instances"]),
               "rects": len(layout["routing"]["rects"]), "vias": len(layout["routing"]["vias"]),
               "labels": len(layout["labels"]), "pins": len(layout["pins"]),
               "polygons": len(layout["routing"]["polygons"]), "paths": len(layout["routing"]["paths"]),
               "unread": readback.get("other", {})}
    if missing:
        sets = folder / "inventory-sets.json"
        sets.write_text(json.dumps({k.split("/")[1]: v for k, v in missing.items()}, indent=2) + "\n", encoding="utf-8")
        summary["inventory_missing"] = {k: [s["values"] for s in v] for k, v in missing.items()}
        summary["next"] = (f"capture them with Codify's capture_layout_inventory (--library per master, "
                           f"--parameter-sets {sets}) into {project.layout_tech.parent}/devices_<name>")
    show(summary)
    return 0


def _layout_setup(project: Project) -> int:
    """Read the technology a layout needs (grid, layers, via definitions) from Virtuoso into the project cache."""
    if project.backend.kind == "none":
        raise SystemExit("vdraw layout setup needs Virtuoso ([backend] kind = \"bridge\")")
    result = project.backend.layout_tech(project.layout_tech)
    if result.get("status") != "complete":
        show(result)
        return 1
    tech = json.loads(project.layout_tech.read_text(encoding="utf-8"))
    by_function: dict[str, list[str]] = {}
    for layer in tech["layers"]:
        by_function.setdefault(layer["function"], []).append(layer["name"])
    summary = {"tech": str(project.layout_tech), "library": tech["library"], "grid": tech["grid"],
               "metal": by_function.get("metal", []), "cut": by_function.get("cut", []),
               "vias": {name: f"{v['layer1']} - {v['layer2']}" for name, v in sorted(tech["vias"].items())}}
    if project.layout_grid is not None and abs(project.layout_grid - tech["grid"]) > 1e-12:
        summary["warning"] = f"[layout] grid = {project.layout_grid} in vdraw.toml, the technology says {tech['grid']}"
    show(summary)
    return 0 if "warning" not in summary else 1


def _open_layout(project: Project, cell: str, port: int) -> int:
    from urllib.parse import quote

    if not (project.design(cell) / "layout.json").is_file():
        raise SystemExit(f"no layout designs/{cell}/layout.json")
    url = f"http://127.0.0.1:{port}/layout.html?design={quote(cell)}"
    running = _running_designs(port)
    if running is not None:
        print(f"vdraw: {url}  (server already running)")
        return 0
    return _serve_project(project, port, None, url)


def cmd_sim(project: Project, args: argparse.Namespace) -> int:
    """DC operating point of a built cell through Virtuoso: proves the schematic netlists and simulates."""
    if not project.model_files:
        raise SystemExit("set [simulation] model_files in vdraw.toml (the PDK's Spectre model includes)")
    target = args.target or next((b["target"] for b in reversed(_builds(project, args.cell))
                                  if b.get("status") in ("verified", "built_not_usable")), args.cell)
    variables = {**project.sim_variables, **dict(v.split("=", 1) for v in args.var or [])}
    result = project.backend.simulate(target, project.model_files, project.evidence / f"sim-{target}-{stamp()}", variables)
    show({"target": target, **result})
    return 0 if result.get("status") == "complete" else 1


def cmd_cdf(project: Project, args: argparse.Namespace) -> int:
    """Copy the base CDF of an existing cell onto a cell vdraw built, so parents can set its parameters."""
    if project.backend.kind == "none":
        raise SystemExit("vdraw cdf needs Virtuoso")
    if args.cell not in {b["target"] for b in _builds(project, args.cell)}:
        raise SystemExit(f"{args.cell} was not built by vdraw; build it first (vdraw only edits its own cells)")
    src_lib, _, src_cell = args.like.partition("/")
    if not src_cell:
        raise SystemExit("--like takes LIB/CELL")
    record = project.backend.copy_cdf(args.cell, src_lib, src_cell, args.drop or [])
    show(record)
    return 0 if record.get("status") == "verified" else 1


def cmd_symbol(project: Project, args: argparse.Namespace) -> int:
    """A cell's symbol: an editable spec, geometry generated from it, and the identical symbol in Virtuoso.

    Offline: --provisional (create or refresh from the pins), --style, --edit ACTIONS, --sync, --compact,
    --image. Online (no offline option): create the symbol in Virtuoso with exactly that geometry, or with
    --replace swap an existing Virtuoso symbol for the edited one (the old one is saved first).
    """
    from . import symbolgen

    circuit_path = project.circuit(args.cell)
    circuit = json.loads(circuit_path.read_text(encoding="utf-8"))
    if not circuit.get("ports"):
        raise SystemExit(f"{args.cell} has no top-level pins (add_port); a symbol would have no terminals")
    offline = args.provisional or args.style or args.edit or args.sync or args.compact
    if offline:
        spec = symbolgen.load_spec(circuit_path)
        if spec is None and not args.provisional and not args.style:
            raise SystemExit(f"{args.cell} has no symbol yet; start one with: vdraw symbol {args.cell} --provisional")
        if args.edit:
            text = sys.stdin.read() if args.edit == "-" else Path(args.edit).read_text(encoding="utf-8")
            try:
                spec = symbolgen.apply_symbol_actions(spec, json.loads(text))
            except (ValueError, KeyError) as error:
                raise SystemExit(f"symbol edit refused: {error}")
        if args.compact:
            spec = symbolgen.compact(spec)
        report = symbolgen.refresh(circuit_path, project.symbols, spec, create=True, style=args.style)
        report["place_as"] = {"lib": project.library, "cell": args.cell}
        report["image"] = str(_symbol_image(project, args.cell))
        show(report)
        return 0
    if args.image:
        show({"image": str(_symbol_image(project, args.cell))})
        return 0
    if project.backend.kind == "none":
        raise SystemExit("vdraw symbol needs Virtuoso; use --provisional to draw against a vdraw symbol meanwhile")
    target = args.target or next((b["target"] for b in reversed(_builds(project, args.cell))
                                  if b.get("status") in ("verified", "built_not_usable")), args.cell)
    path = project.symbols / project.library / args.cell / "symbol.json"
    pending = circuit_path.parent / "symbol.pending.json"
    cached = json.loads(path.read_text()) if path.is_file() else None
    if args.replace:
        if not pending.is_file():
            raise SystemExit(f"nothing to replace: {args.cell}'s symbol in Virtuoso already matches its spec")
        geometry = json.loads(pending.read_text())
    elif cached and cached.get("provisional"):
        geometry = cached
    else:
        geometry = None  # no vdraw symbol: let Virtuoso generate one
    if geometry is not None and target != args.cell:
        raise SystemExit(f"parents place {args.cell}, but the latest build is {target}; build under {args.cell} first")
    evidence = project.evidence / f"symbol-{target}-{stamp()}"
    evidence.mkdir(parents=True, exist_ok=True)
    if geometry is not None:
        (evidence / "geometry.json").write_text(json.dumps(geometry))
        if args.replace and cached:
            (evidence / "previous_symbol.json").write_text(json.dumps(cached))  # the symbol being replaced
        record = project.backend.create_symbol(target, evidence / "geometry.json", replace=bool(args.replace))
    else:
        record = project.backend.generate_symbol(target, evidence)
    if record.get("status") != "verified":
        show(record)
        return 1
    if cached and cached.get("provisional"):
        path.rename(path.with_name("symbol.provisional.json"))
    record["exported"] = export_symbols(project, [f"{project.library}/{target}/symbol"])["symbol_count"]
    if geometry is not None:
        exported = json.loads(path.read_text())["geometry"]["pins"]
        want = {(p["terminal"], tuple(p["center"])) for p in geometry["geometry"]["pins"]}
        got = {(p["terminal"], tuple(round(v, 6) for v in p["center"])) for p in exported}
        record["pins_identical"] = want == got
        if want != got:
            record["status"] = "failed"
            record["error"] = f"Virtuoso symbol pins differ from the vdraw symbol: {sorted(want ^ got)}"
        elif args.replace:
            pending.unlink()
    record["place_as"] = {"lib": project.library, "cell": target}
    record["parents"] = symbolgen.parents(project.designs, project.library, target, project.symbols, set(circuit["ports"]))
    show(record)
    return 0 if record["status"] == "verified" else 1


def _symbol_image(project: Project, cell: str) -> Path:
    """A picture of the cell's symbol as the editor (and Virtuoso) draws it."""
    import tempfile

    folder = project.design(cell) / "readback"
    folder.mkdir(parents=True, exist_ok=True)
    pending = project.design(cell) / "symbol.pending.json"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "symbols"
        source = pending if pending.is_file() else project.symbols / project.library / cell / "symbol.json"
        target = root / project.library / cell / "symbol.json"
        target.parent.mkdir(parents=True)
        target.write_text(source.read_text())
        preview = {"library": project.library, "cell": f"{cell}_symbol", "view": "schematic",
                   "instances": [{"name": "I0", "lib": project.library, "cell": cell, "view": "symbol", "terms": {},
                                  "placement": {"xy": [0, 0], "orientation": "R0"}}],
                   "ports": {}, "routing": {"mode": "explicit", "wires": [], "labels": []}}
        (Path(tmp) / "circuit.json").write_text(json.dumps(preview))
        (x0, y0), (x1, y1) = json.loads(target.read_text())["geometry"]["bbox"]
        pad = 0.25
        region = f"{x0 - pad},{y0 - pad},{x1 + pad},{y1 + pad}"
        run = subprocess.run([sys.executable, "-m", "virtuoso_draw.readback", str(Path(tmp) / "circuit.json"),
                              "--symbols", str(root), "--out", str(Path(tmp) / "out"), "--size", "900x760",
                              f"--region={region}", "--theme", "light"], cwd=ROOT, capture_output=True, text=True)
        if run.returncode:
            raise SystemExit(f"symbol image failed: {run.stderr[-400:]}")
        image = folder / "symbol.png"
        from PIL import Image

        with Image.open(Path(tmp) / "out" / "drawing.png") as shot:  # the headless viewport is shorter than the window
            shot.crop((0, 0, 900, 600)).save(image)
    return image


def cmd_init(args: argparse.Namespace) -> int:
    """Create a project for a PDK: Bridge backend settings and an inferred device map."""
    from .pdk import catalog_devices, device_table, infer

    root = args.directory.resolve()
    target = root / "vdraw.toml"
    if target.exists():
        raise SystemExit(f"{target} already exists")
    backend: dict[str, str] = {}
    if args.like:
        backend = {k: str(v) for k, v in tomllib.loads(args.like.read_text(encoding="utf-8")).get("backend", {}).items()}
    given = {"python": args.bridge_python, "env_file": args.env_file, "profile": args.profile,
             "technology_library": args.technology_library, "oa_root": args.oa_root}
    backend.update({k: str(v) for k, v in given.items() if v})
    backend["kind"] = "bridge"
    missing = [k for k in ("python", "env_file", "profile") if not backend.get(k)]
    if missing:
        raise SystemExit(f"Bridge settings missing: {missing}; give --bridge-python/--env-file/--profile or --like")
    if args.like and not args.oa_root:
        backend.pop("oa_root", None)  # the library directory belongs to the new project
    sources = []
    if args.catalog:
        sources += catalog_devices(args.catalog)
    for master in args.device or []:
        lib, _, cell = master.partition("/")
        symbol = root / "symbols" / lib / cell / "symbol.json"
        pins = ([p["terminal"] for p in json.loads(symbol.read_text())["geometry"]["pins"]]
                if symbol.is_file() else [])
        sources.append((lib, cell, pins))
    entries, skipped = {}, []
    for lib, cell, terminals in sources:
        if not terminals:
            skipped.append({"master": f"{lib}/{cell}", "reason": "terminals unknown (export its symbol, then re-run)"})
            continue
        entry, reason = infer(lib, cell, terminals)
        if entry is None:
            skipped.append({"master": f"{lib}/{cell}", "reason": reason})
        else:
            entries[cell] = entry
    backend_text = "".join(f'{k} = "{backend[k]}"\n' for k in
                           ("kind", "python", "env_file", "profile", "technology_library", "oa_root") if backend.get(k))
    text = (
        "# Virtuoso Draw project file: read by the `vdraw` command.\n"
        "# Paths are relative to this file unless absolute.\n\n"
        f'[project]\nlibrary = "{args.library}"\ndesigns = "designs"\nsymbols = "symbols"\nevidence = "evidence"\n\n'
        f"[backend]\n{backend_text}\n"
        f"[server]\nport = {args.port}\n\n[build]\nkeep_window_open = true\n\n" + device_table(entries))
    root.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    show({"project_file": str(target), "library": args.library, "devices_mapped": sorted(entries),
          "skipped": skipped,
          "next": ["vdraw setup [--create-library]   (live session: create the library, export symbols)",
                   "vdraw devices                     (check the map against the exported symbols)"]})
    return 0


def cmd_setup(project: Project, args: argparse.Namespace) -> int:
    """With a live session: create the OA library if asked, and export every symbol the device map needs."""
    steps: dict[str, Any] = {"backend": project.backend.kind}
    if args.create_library:
        steps["library"] = project.backend.create_library(project.evidence / f"library-create-{stamp()}.json")
        if steps["library"].get("status") not in ("created",):
            show(steps)
            return 1
    keys = sorted({f"{s.lib}/{s.cell}/symbol" for s in project.devices.models.values()}
                  | project.devices.generic_symbol_keys()
                  | {f"basic/{c}/symbol" for c in ("ipin", "opin", "iopin")})
    missing = [k for k in keys if not (project.symbols / f"{k}.json").is_file()]
    steps["symbols_exported"] = export_symbols(project, missing)["symbol_count"] if missing else 0
    from .pdk import check_devices

    steps["devices"] = check_devices(project.devices, project.symbols)
    show(steps)
    return 0 if all(r["status"] == "ok" for r in steps["devices"]) else 1


def cmd_devices(project: Project, args: argparse.Namespace) -> int:
    from .pdk import check_devices

    rows = check_devices(project.devices, project.symbols)
    for row in rows:
        extra = {k: v for k, v in row.items() if k in ("missing_on_symbol", "symbol_pins_not_mapped")}
        print(f"{row['status']:<20} {row['model']:<14} {row['master']:<28} {row['kind']:<4} {' '.join(row['terminals'])}"
              + (f"  {extra}" if extra else ""))
    return 0 if all(r["status"] == "ok" for r in rows) else 1


def cmd_master(project: Project, args: argparse.Namespace) -> int:
    """Pins, outward directions and box of a master in each orientation, before placing it."""
    from .geometry import ORIENTATIONS, transform_point
    from .model import pin_direction, selection_box

    key = args.master if args.master.count("/") == 2 else f"{args.master}/symbol"
    path = project.symbols / f"{key}.json"
    if getattr(args, "parameters", None):
        receipt = project.backend.export_variant(key, json.loads(args.parameters), project.symbols)
        if receipt.get("status") != "complete":
            show(receipt)
            return 1
    if not path.is_file():
        export_symbols(project, [key])
    symbol = json.loads(path.read_text(encoding="utf-8"))
    box = selection_box(symbol)
    rows = {}
    for orientation in ([args.orientation] if args.orientation else ORIENTATIONS):
        corners = [transform_point(p, [0, 0], orientation) for p in ([box[0][0], box[0][1]], [box[1][0], box[1][1]])]
        rows[orientation] = {
            "box": [[min(c[0] for c in corners), min(c[1] for c in corners)],
                    [max(c[0] for c in corners), max(c[1] for c in corners)]],
            "pins": {p["terminal"]: {"at": [round(v, 6) for v in transform_point(p["center"], [0, 0], orientation)],
                                     "faces": pin_direction(p["center"], box, orientation)}
                     for p in symbol["geometry"]["pins"]},
        }
    show({"master": key, "origin": [0, 0], "orientations": rows})
    return 0


def cmd_status(project: Project, args: argparse.Namespace) -> int:
    from .edit import check

    rows = []
    for folder in sorted(p for p in project.designs.iterdir() if (p / "circuit.json").is_file()):
        cell = folder.name
        row: dict[str, Any] = {"design": cell}
        try:
            derived = check(json.loads((folder / "circuit.json").read_text(encoding="utf-8")), project.symbols)
            row["check"] = f"{derived['comparison']['status']} {derived['comparison']['matched']}/{derived['comparison']['total']}"
            if (folder / "reference.sp").is_file():
                row["grade"] = _grade(project, cell, None)["verdict"]
        except Exception as error:  # report, keep listing
            row["check"] = f"error: {error}"
        builds = _builds(project, cell)
        if builds:
            row["last_build"] = f"{builds[-1]['target']} {builds[-1]['status']}"
        rows.append(row)
    for row in rows:
        print("  ".join(f"{k}={v}" for k, v in row.items()))
    return 0


def cmd_describe(project: Project, args: argparse.Namespace) -> int:
    """Short state and to-do list: what is left to do on a design."""
    from .describe import describe

    path = project.circuit(args.cell)
    report = describe(json.loads(path.read_text(encoding="utf-8")), project.symbols, path)
    if args.json:
        show({k: v for k, v in report.items() if k != "text"})
    else:
        print(report["text"])
    return 0 if report["done"] else 1


def _target(text: str) -> dict[str, Any]:
    kind, _, value = text.partition("=")
    if kind == "point":
        x, y = (float(t) for t in value.split(","))
        return {"point": [x, y]}
    return {kind: value}


def cmd_comment(project: Project, args: argparse.Namespace) -> int:
    from . import comments

    show(comments.add(project.circuit(args.cell), _target(args.on), args.text, args.author))
    return 0


def cmd_comments(project: Project, args: argparse.Namespace) -> int:
    from . import comments

    target = project.design(args.cell) / "layout.json" if args.layout else project.circuit(args.cell)
    found = comments.load(target)
    show([c for c in found if args.all or c["status"] == "open"])
    return 0


def cmd_resolve(project: Project, args: argparse.Namespace) -> int:
    from . import comments

    target = project.design(args.cell) / "layout.json" if args.layout else project.circuit(args.cell)
    show(comments.resolve(target, args.id, args.note, args.author))
    return 0


def cmd_score(project: Project, args: argparse.Namespace) -> int:
    """Rank drawings of the same circuit: correct ones first, then by readability (lower is better)."""
    from .edit import check
    from .score import WEIGHTS, metrics, score

    rows = []
    for cell in args.cells:
        circuit = json.loads(project.circuit(cell).read_text(encoding="utf-8"))
        derived = check(circuit, project.symbols)
        errors = [i for i in derived["issues"] if i["severity"] == "error"]
        correct = derived["comparison"]["status"] == "pass" and not errors
        has_reference = any((project.design(cell) / f"reference.{x}").is_file() for x in ("sp", "scs"))
        if correct and has_reference:
            correct = _grade(project, cell, None)["verdict"] == "match"
        values = metrics(circuit, derived, project.symbols)
        rows.append({"design": cell, "correct": correct, "score": score(values), **values})
    rows.sort(key=lambda r: (not r["correct"], r["score"]))
    result = {"ranking": rows, "best_by_metrics": rows[0]["design"] if rows and rows[0]["correct"] else None,
              "weights": WEIGHTS}
    if args.sheet:
        result["sheet"] = str(_contact_sheet(project, [r["design"] for r in rows], rows, Path(args.sheet)))
        result["next"] = ("look at the sheet and judge the correct candidates with the rubric in the skill "
                          "(references/judging.md); metrics break ties, they do not decide alone")
    show(result)
    return 0 if rows and rows[0]["correct"] else 1


def _contact_sheet(project: Project, cells: list[str], rows: list[dict[str, Any]], out: Path) -> Path:
    """One labelled tile per candidate (light theme), side by side, for a person or an AI to compare."""
    from PIL import Image, ImageDraw

    tiles = []
    for cell, row in zip(cells, rows):
        folder = project.design(cell) / "readback"
        subprocess.run([sys.executable, "-m", "virtuoso_draw.readback", str(project.circuit(cell)),
                        "--symbols", str(project.symbols), "--out", str(folder), "--size", "960x700",
                        "--theme", "light"], check=True, cwd=ROOT, capture_output=True)
        with Image.open(folder / "drawing.png") as image:
            tile = image.convert("RGB").crop((0, 0, 960, 620))
        draw = ImageDraw.Draw(tile)
        verdict = "correct" if row["correct"] else "NOT CORRECT"
        draw.rectangle((0, 0, 960, 34), fill=(246, 247, 249))
        draw.text((12, 10), f"{cell}   {verdict}   metrics {row['score']}   crossings {int(row['crossings'])}", fill=(29, 35, 48))
        tiles.append(tile)
    columns = 2 if len(tiles) > 1 else 1
    rows_n = (len(tiles) + columns - 1) // columns
    sheet = Image.new("RGB", (960 * columns + 8 * (columns - 1), 620 * rows_n + 8 * (rows_n - 1)), (200, 204, 210))
    for i, tile in enumerate(tiles):
        sheet.paste(tile, ((i % columns) * 968, (i // columns) * 628))
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out)
    return out


def cmd_import(project: Project, args: argparse.Namespace) -> int:
    """Read an existing Virtuoso schematic (read-only) into a design, drawing kept as it is."""
    import shutil

    from .edit import check
    from .importer import to_circuit
    from .model import port_symbol_key

    name = args.as_name or args.cell
    folder = project.design(name)
    if (folder / "circuit.json").exists():
        raise SystemExit(f"design {name} already exists at {folder}; choose another with --as")
    when = stamp()
    raw = project.evidence / f"import-{args.library}-{args.cell}-{when}"
    read = project.backend.read_schematic(args.library, args.cell, raw / "schematic.json", raw / "netlist", view=args.view)
    if read.get("status") != "complete":
        show(read)
        return 1
    data = json.loads((raw / "schematic.json").read_text(encoding="utf-8"))
    circuit, notes = to_circuit(data, project.library, name)
    needed = sorted({f"{i['lib']}/{i['cell']}/{i['view']}" for i in circuit["instances"]}
                    | {port_symbol_key(p) for p in circuit["ports"].values()})
    missing = [k for k in needed if not (project.symbols / f"{k}.json").is_file()]
    if missing:
        export_symbols(project, missing)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "circuit.json").write_text(json.dumps(circuit, indent=2) + "\n", encoding="utf-8")
    if read.get("netlist"):
        shutil.copyfile(read["netlist"], folder / "reference.scs")
    derived = check(circuit, project.symbols)
    errors = [i for i in derived["issues"] if i["severity"] == "error"]
    show({"design": name, "from": f"{args.library}/{args.cell}", **{k: read[k] for k in ("instances", "wires", "labels", "pins")},
          "check": f"{derived['comparison']['status']} {derived['comparison'].get('summary', '')}".strip(),
          "issues": [{k: v for k, v in i.items()} for i in derived["issues"]],
          "notes": notes, "reference": "reference.scs" if read.get("netlist") else read.get("netlist_error"),
          "next": f"vdraw grade {name}; vdraw open {name}"})
    return 0 if derived["comparison"]["status"] == "pass" and not errors else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="vdraw", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--project", type=Path, help="vdraw.toml or the folder holding it")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("new"); p.add_argument("cell"); p.add_argument("--from", dest="source")
    p.add_argument("--subckt", help="with --from: scaffold this .subckt's body; its ports become pins")
    p = sub.add_parser("edit"); p.add_argument("cell"); p.add_argument("actions"); p.add_argument("--dry-run", action="store_true")
    p.add_argument("--expect-revision", type=int, help="refuse if the design moved past this revision")
    for name in ("undo", "redo"):
        p = sub.add_parser(name); p.add_argument("cell")
    p = sub.add_parser("pins"); p.add_argument("cell"); p.add_argument("names", nargs="*")
    p = sub.add_parser("check"); p.add_argument("cell")
    p = sub.add_parser("image"); p.add_argument("cell"); p.add_argument("--region"); p.add_argument("--panel", action="store_true")
    p.add_argument("--size", default="1600x1000")
    p.add_argument("--theme", choices=["dark", "light"], default="dark")
    p = sub.add_parser("open"); p.add_argument("cell"); p.add_argument("--port", type=int)
    p = sub.add_parser("serve"); p.add_argument("--port", type=int)
    lifecycle = p.add_mutually_exclusive_group()
    for flag in ("daemon", "status", "stop", "restart", "install-user-service"):
        lifecycle.add_argument("--" + flag, action="store_true")
    p = sub.add_parser("note"); p.add_argument("cell"); p.add_argument("text");
    choice = p.add_mutually_exclusive_group()
    choice.add_argument("--layout", action="store_true"); choice.add_argument("--schematic", action="store_true")
    p = sub.add_parser("grade"); p.add_argument("cell"); p.add_argument("--virtuoso", action="store_true")
    p = sub.add_parser("build"); p.add_argument("--note", default=""); p.add_argument("cell"); p.add_argument("--name", help="target cell name (default: the design name)")
    p = sub.add_parser("layout", help="layouts as data: check, open in the canvas, build in Virtuoso (docs/layout-format.md)")
    p.add_argument("action", choices=["setup", "check", "route", "ground", "import", "open", "build"]); p.add_argument("cell", nargs="?")
    p.add_argument("--name", help="build: target cell name; import: the new design name")
    p.add_argument("--note", default="", help="checkpoint note for this build")
    p.add_argument("--only", help="route / ground: these ids only (comma-separated)")
    p.add_argument("--port", type=int)
    p = sub.add_parser("sim", help="DC operating point of a built cell through Virtuoso (usability check)")
    p.add_argument("cell"); p.add_argument("--target", help="built cell name (default: the latest build)")
    p.add_argument("--var", action="append", metavar="NAME=VALUE", help="design variable for this run (repeatable)")
    p = sub.add_parser("symbol", help="a cell's symbol: provisional offline, or in Virtuoso (identical to the provisional one)")
    p.add_argument("cell"); p.add_argument("--target", help="built cell name (default: the latest verified build)")
    p.add_argument("--provisional", action="store_true", help="create or refresh the symbol from the pins, offline")
    p.add_argument("--style", choices=["block", "amplifier"], help="body style")
    p.add_argument("--edit", metavar="ACTIONS|-", help="symbol actions: set_style, set_label, move_pin, swap_pins, reserve, compact")
    p.add_argument("--sync", action="store_true", help="follow the schematic's pins (new pins added, removed ones dropped)")
    p.add_argument("--compact", action="store_true", help="close gaps left by removed pins (moves pins)")
    p.add_argument("--image", action="store_true", help="picture of the symbol (designs/CELL/readback/symbol.png)")
    p.add_argument("--replace", action="store_true", help="replace the cell's symbol in Virtuoso with the edited one")
    p = sub.add_parser("cdf", help="give a built cell the base CDF (parameters, defaults, term order) of another cell")
    p.add_argument("cell"); p.add_argument("--like", required=True, help="LIB/CELL whose base CDF is copied")
    p.add_argument("--drop", nargs="*", help="parameters to leave out")
    sub.add_parser("status")
    sub.add_parser("mcp", help="serve the tools to an agent over the Model Context Protocol (stdio)")
    p = sub.add_parser("describe", help="short state and to-do list of a design (for agents and people)")
    p.add_argument("cell"); p.add_argument("--json", action="store_true")
    p = sub.add_parser("comment", help="pin a review comment to a part, wire, net, pin or point")
    p.add_argument("cell"); p.add_argument("text")
    p.add_argument("--on", required=True, help="instance=M1 | wire=w4 | net=vout | pin=M1.g | port=vin | point=X,Y")
    p.add_argument("--author", default="reviewer")
    p = sub.add_parser("comments", help="open review comments (--all for resolved ones too)")
    p.add_argument("cell"); p.add_argument("--all", action="store_true")
    p.add_argument("--layout", action="store_true", help="the layout's comments (layout-comments.json)")
    p = sub.add_parser("resolve", help="mark a review comment done, with a one-line note")
    p.add_argument("cell"); p.add_argument("id"); p.add_argument("note"); p.add_argument("--author", default="agent")
    p.add_argument("--layout", action="store_true", help="a layout comment")
    p = sub.add_parser("score", help="rank drawings of the same circuit: correct first, then by readability")
    p.add_argument("cells", nargs="+")
    p.add_argument("--sheet", help="also write a labelled contact sheet PNG of the candidates, for judging by eye")
    p = sub.add_parser("import", help="read an existing Virtuoso schematic (read-only) into a new design")
    p.add_argument("library"); p.add_argument("cell"); p.add_argument("--as", dest="as_name", help="design name (default: the cell)")
    p.add_argument("--view", default="schematic", help="explicit source schematic view")
    p = sub.add_parser("init", help="create a project for a PDK")
    p.add_argument("directory", type=Path)
    p.add_argument("--library", required=True, help="OA library the project builds into")
    p.add_argument("--catalog", type=Path, help="device catalog JSON to map devices from")
    p.add_argument("--device", action="append", help="LIB/CELL to map from its exported symbol (repeatable)")
    p.add_argument("--like", type=Path, help="copy [backend] settings from another vdraw.toml")
    p.add_argument("--bridge-python", type=Path, help="Python of the virtuoso-bridge installation")
    p.add_argument("--env-file", type=Path, help="Bridge .env file")
    p.add_argument("--profile", help="Bridge profile of the Virtuoso session")
    p.add_argument("--technology-library", help="technology library for a new OA library")
    p.add_argument("--oa-root", type=Path, help="directory of the new OA library (for setup --create-library)")
    p.add_argument("--port", type=int, default=8790)
    p = sub.add_parser("setup", help="create the OA library if missing and export needed symbols (live session)")
    p.add_argument("--create-library", action="store_true")
    sub.add_parser("devices", help="list the device map and check it against exported symbols")
    p = sub.add_parser("master", help="pins, outward directions and box of a symbol in each orientation")
    p.add_argument("master", help="LIB/CELL[/VIEW]"); p.add_argument("--orientation")
    p.add_argument("--parameters", help="evaluate native symbol PCell parameters as JSON into this project's symbol cache")
    args = parser.parse_args(argv)
    if args.command == "init":
        result = cmd_init(args)
        if result == 0:
            from . import hub
            hub.register(args.directory)
        return result
    if args.command == "mcp":
        from .mcp_server import main as serve_mcp

        from . import hub
        hub.register(find_project(args.project).root)
        return serve_mcp(args.project)
    from . import hub
    if args.command == "serve":
        # Lifecycle commands also work outside any project.
        try:
            project = find_project(args.project)
        except SystemExit:
            project = None
        if project:
            hub.register(project.root)
        return cmd_serve(project, args)
    project = find_project(args.project)
    hub.register(project.root)
    handlers = {"note": cmd_note, "new": cmd_new, "edit": cmd_edit, "undo": cmd_history, "redo": cmd_history, "pins": cmd_pins,
                "check": cmd_check, "layout": cmd_layout, "image": cmd_image, "open": cmd_open, "serve": cmd_serve, "grade": cmd_grade, "build": cmd_build,
                "status": cmd_status, "setup": cmd_setup, "devices": cmd_devices, "master": cmd_master, "symbol": cmd_symbol, "cdf": cmd_cdf, "sim": cmd_sim,
                "import": cmd_import, "score": cmd_score, "describe": cmd_describe, "comment": cmd_comment,
                "comments": cmd_comments, "resolve": cmd_resolve}
    writes = args.command in {"new", "edit", "undo", "redo", "build", "import", "note", "symbol"} or (
        args.command == "layout" and args.action in {"build", "route", "ground", "import"})
    writes = writes and not getattr(args, "dry_run", False)
    if writes:
        hub.ensure()
        print(f"vdraw: {hub.url()}", file=sys.stderr, flush=True)
    result = 1
    try:
        if args.command in VIRTUOSO_COMMANDS and project.backend.kind == "none":
            raise SystemExit(f"vdraw {args.command} needs Virtuoso, and {project.file} has no [backend] "
                             '(set kind = "bridge"; see docs/usage.md)')
        result = handlers[args.command](project, args)
        return result
    finally:
        if writes and args.command != "note":
            cell = getattr(args, "as_name", None) or getattr(args, "cell", None)
            if args.command == "layout" and args.action == "import":
                cell = args.name
            if cell:
                path = project.design(cell) / ("layout.json" if args.command == "layout" else "circuit.json")
                if path.exists():
                    is_build = args.command == "build" or (args.command == "layout" and args.action == "build")
                    state = ("readback ok" if result == 0 else "failed") if is_build else "data written"
                    hub.checkpoint(path, getattr(args, "note", ""), state)


if __name__ == "__main__":
    raise SystemExit(main())
