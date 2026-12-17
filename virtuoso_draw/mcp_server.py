"""Model Context Protocol server: Virtuoso Draw as typed tools for any MCP-capable agent.

    vdraw mcp [--project DIR]          (stdio; register e.g. `claude mcp add vdraw -- vdraw mcp --project DIR`)

Each tool runs the same code as the matching `vdraw` command and returns its JSON
result as text; image tools also return the PNG inline, so the agent can look at
the drawing. No third-party packages: the protocol's stdio JSON-RPC core is
implemented here (initialize, tools/list, tools/call, ping).
"""

from __future__ import annotations

import base64
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
from typing import Any

PROTOCOL = "2025-06-18"

INSTRUCTIONS = """Virtuoso Draw: draw an analog schematic as data, prove it, then build it exactly in Cadence Virtuoso.
Loop: vdraw_new (from a SPICE netlist) -> vdraw_master / vdraw_pins to learn symbols -> vdraw_edit with
place actions (prefer relative: near, mirror_of, pin_at) -> vdraw_edit with connect / connect_net -> vdraw_describe
(to-do list) until nothing is left -> vdraw_image to look at it -> vdraw_grade (must be match) -> vdraw_build.
A refused batch changes nothing and says why. Review comments from people appear in vdraw_describe; make the
change, then vdraw_resolve with a one-line note. Several drawings of one circuit: vdraw_score with sheet=true,
look at the sheet and judge it with the skill's rubric."""

S = {"type": "string"}
CELL = {"cell": {**S, "description": "design name"}}
ACTION_HELP = ("JSON action objects with 'op'. Ops: place, move, rotate, mirror, set_orientation, set_terms, "
               "set_params, delete, connect, connect_net, align, add_wire, label, add_port, move_port. "
               "See the skill's references/actions.md or `python3 -m virtuoso_draw.edit --help`.")


def _schema(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


TOOLS: dict[str, dict[str, Any]] = {
    "vdraw_status": {"description": "Every design of the project: check, grade and last build.",
                     "inputSchema": _schema({}, [])},
    "vdraw_new": {"description": "Start a design, optionally scaffolded from a SPICE netlist (text or file); "
                                 "returns the place template (one place action per device, 'at' left empty).",
                  "inputSchema": _schema({**CELL, "netlist": {**S, "description": "SPICE netlist text"},
                                          "netlist_file": {**S, "description": "path to a SPICE netlist"},
                                          "subckt": {**S, "description": "scaffold this .subckt's body; its ports become pins"}},
                                         ["cell"])},
    "vdraw_describe": {"description": "Short state and to-do list of a design: unwired pins and nets (with the "
                                      "action to fix each), errors, warnings, open review comments, layout numbers.",
                       "inputSchema": _schema(CELL, ["cell"])},
    "vdraw_edit": {"description": "Apply a batch of actions atomically. Returns a receipt; a refusal changes "
                                  "nothing and names the cause, the objects and a next step. " + ACTION_HELP,
                   "inputSchema": _schema({**CELL, "actions": {"type": "array", "items": {"type": "object"}},
                                           "dry_run": {"type": "boolean"},
                                           "expect_revision": {"type": "integer"}}, ["cell", "actions"])},
    "vdraw_undo": {"description": "Undo the last applied batch.", "inputSchema": _schema(CELL, ["cell"])},
    "vdraw_redo": {"description": "Redo the last undone batch.", "inputSchema": _schema(CELL, ["cell"])},
    "vdraw_pins": {"description": "Placed pins: position, outward direction, declared and drawn net.",
                   "inputSchema": _schema({**CELL, "instances": {"type": "array", "items": S}}, ["cell"])},
    "vdraw_master": {"description": "A symbol's pins, outward directions and box per orientation, before placing it.",
                     "inputSchema": _schema({"master": {**S, "description": "LIB/CELL"}, "orientation": S}, ["master"])},
    "vdraw_check": {"description": "Drawn connectivity against the declared terminals, plus issues.",
                    "inputSchema": _schema(CELL, ["cell"])},
    "vdraw_grade": {"description": "Graph comparison with the reference netlist (the drawing, or Virtuoso's "
                                   "exported netlist with virtuoso=true).",
                    "inputSchema": _schema({**CELL, "virtuoso": {"type": "boolean"}}, ["cell"])},
    "vdraw_image": {"description": "Render the drawing and return the PNG (look at it: crossings, cramped labels).",
                    "inputSchema": _schema({**CELL, "region": {**S, "description": "X0,Y0,X1,Y1 in schematic units"},
                                            "theme": {"type": "string", "enum": ["dark", "light"]}}, ["cell"])},
    "vdraw_score": {"description": "Rank several drawings of the same circuit: correct first, then readability "
                                   "metrics; sheet=true returns a contact sheet image to judge with the rubric.",
                    "inputSchema": _schema({"cells": {"type": "array", "items": S}, "sheet": {"type": "boolean"}},
                                           ["cells"])},
    "vdraw_comments": {"description": "Review comments including hand-drawn guidance strokes in design coordinates. "
                                     "Use layout=true for layout comments. Sketches express intent, not electrical geometry.",
                       "inputSchema": _schema({**CELL, "all": {"type": "boolean"},
                                               "layout": {"type": "boolean"}}, ["cell"])},
    "vdraw_comment": {"description": "Pin a review comment to a part, wire, net, pin, port or point.",
                      "inputSchema": _schema({**CELL, "on": {**S, "description": "instance=M1 | wire=w4 | net=vout | "
                                                             "pin=M1.g | port=vin | point=X,Y"},
                                              "text": S}, ["cell", "on", "text"])},
    "vdraw_resolve": {"description": "Mark a review comment done, with a one-line note of what changed.",
                      "inputSchema": _schema({**CELL, "id": S, "note": S,
                                              "layout": {"type": "boolean"}}, ["cell", "id", "note"])},
    "vdraw_open": {"description": "Link to the design in the browser editor (starts the server if needed).",
                   "inputSchema": _schema(CELL, ["cell"])},
    "vdraw_build": {"description": "Build the drawing in Virtuoso exactly as drawn, verify it, simulate a DC "
                                   "operating point (if configured), capture an image and grade Virtuoso's netlist.",
                    "inputSchema": _schema({**CELL, "name": {**S, "description": "target cell name"}}, ["cell"])},
    "vdraw_sim": {"description": "DC operating point of the built cell through Virtuoso.",
                  "inputSchema": _schema({**CELL, "vars": {"type": "object", "additionalProperties": S}}, ["cell"])},
    "vdraw_symbol": {"description": "A cell's symbol. Offline: create or refresh it from the pins (provisional), "
                                    "change the style (block | amplifier), or edit it with actions (set_style, set_label, "
                                    "move_pin {pin, side, slot}, swap_pins {a, b}, reserve {side, slots}, compact); the "
                                    "picture comes back inline. Online: create it in Virtuoso with exactly that geometry, "
                                    "or replace=true to swap an existing one for the edited symbol.",
                     "inputSchema": _schema({**CELL, "provisional": {"type": "boolean"},
                                             "style": {"type": "string", "enum": ["block", "amplifier"]},
                                             "actions": {"type": "array", "items": {"type": "object"}},
                                             "compact": {"type": "boolean"}, "replace": {"type": "boolean"}},
                                            ["cell"])},
    "vdraw_import": {"description": "Read an existing Virtuoso schematic (read-only) into a new design.",
                     "inputSchema": _schema({"library": S, "cell": S, "as": S}, ["library", "cell"])},
}


class Server:
    def __init__(self, project: Path | None) -> None:
        self.project = project

    # ---- running a command in-process, capturing its JSON output
    def run(self, argv: list[str], stdin: str | None = None) -> tuple[int, str]:
        from . import cli

        args = (["--project", str(self.project)] if self.project else []) + argv
        out, err = io.StringIO(), io.StringIO()
        old_stdin = sys.stdin
        if stdin is not None:
            sys.stdin = io.StringIO(stdin)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    code = cli.main(args)
                except SystemExit as stop:
                    code = stop.code if isinstance(stop.code, int) else 1
                    if stop.code and not isinstance(stop.code, int):
                        err.write(str(stop.code))
        finally:
            sys.stdin = old_stdin
        text = out.getvalue().strip()
        if err.getvalue().strip():
            text = (text + "\n" if text else "") + err.getvalue().strip()
        return int(code or 0), text

    def call(self, name: str, a: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
        images: list[Path] = []
        if name == "vdraw_status":
            code, text = self.run(["status"])
        elif name == "vdraw_new":
            argv = ["new", a["cell"]]
            if a.get("netlist"):
                tmp = Path(tempfile.mkdtemp()) / "reference.sp"
                tmp.write_text(a["netlist"], encoding="utf-8")
                argv += ["--from", str(tmp)]
            elif a.get("netlist_file"):
                argv += ["--from", a["netlist_file"]]
            if a.get("subckt"):
                argv += ["--subckt", a["subckt"]]
            code, text = self.run(argv)
            template = self._design(a["cell"]) / "place_template.json"
            if code == 0 and template.is_file():
                text += "\nplace template:\n" + template.read_text(encoding="utf-8")
        elif name == "vdraw_describe":
            code, text = self.run(["describe", a["cell"]])
            code = 0  # "not done yet" is a normal answer here
        elif name == "vdraw_edit":
            argv = ["edit", a["cell"], "-"] + (["--dry-run"] if a.get("dry_run") else [])
            if a.get("expect_revision") is not None:
                argv += ["--expect-revision", str(a["expect_revision"])]
            code, text = self.run(argv, stdin=json.dumps(a["actions"]))
        elif name in ("vdraw_undo", "vdraw_redo", "vdraw_check", "vdraw_open"):
            code, text = self.run([name.split("_", 1)[1], a["cell"]])
        elif name == "vdraw_pins":
            code, text = self.run(["pins", a["cell"], *a.get("instances", [])])
        elif name == "vdraw_master":
            code, text = self.run(["master", a["master"]] + (["--orientation", a["orientation"]] if a.get("orientation") else []))
        elif name == "vdraw_grade":
            code, text = self.run(["grade", a["cell"]] + (["--virtuoso"] if a.get("virtuoso") else []))
        elif name == "vdraw_image":
            argv = ["image", a["cell"]] + ([f"--region={a['region']}"] if a.get("region") else [])
            if a.get("theme"):
                argv += ["--theme", a["theme"]]
            code, text = self.run(argv)
            images.append(self._design(a["cell"]) / "readback" / "drawing.png")
        elif name == "vdraw_score":
            argv = ["score", *a["cells"]]
            sheet = Path(tempfile.mkdtemp()) / "sheet.png"
            if a.get("sheet"):
                argv += ["--sheet", str(sheet)]
                images.append(sheet)
            code, text = self.run(argv)
        elif name == "vdraw_comments":
            code, text = self.run(["comments", a["cell"]] + (["--all"] if a.get("all") else [])
                                  + (["--layout"] if a.get("layout") else []))
        elif name == "vdraw_comment":
            code, text = self.run(["comment", a["cell"], a["text"], "--on", a["on"], "--author", "agent"])
        elif name == "vdraw_resolve":
            code, text = self.run(["resolve", a["cell"], a["id"], a["note"]]
                                  + (["--layout"] if a.get("layout") else []))
        elif name == "vdraw_build":
            code, text = self.run(["build", a["cell"]] + (["--name", a["name"]] if a.get("name") else []))
        elif name == "vdraw_sim":
            argv = ["sim", a["cell"]]
            for key, value in (a.get("vars") or {}).items():
                argv += ["--var", f"{key}={value}"]
            code, text = self.run(argv)
        elif name == "vdraw_symbol":
            argv = ["symbol", a["cell"]] + (["--provisional"] if a.get("provisional") else [])
            argv += (["--style", a["style"]] if a.get("style") else []) + (["--compact"] if a.get("compact") else [])
            argv += ["--replace"] if a.get("replace") else []
            stdin = None
            if a.get("actions"):
                argv += ["--edit", "-"]
                stdin = json.dumps(a["actions"])
            code, text = self.run(argv, stdin=stdin)
            if not a.get("replace"):
                images.append(self._design(a["cell"]) / "readback" / "symbol.png")
        elif name == "vdraw_import":
            code, text = self.run(["import", a["library"], a["cell"]] + (["--as", a["as"]] if a.get("as") else []))
        else:
            raise KeyError(name)
        content: list[dict[str, Any]] = [{"type": "text", "text": text or "(no output)"}]
        for image in images:
            if image.is_file():
                content.append({"type": "image", "mimeType": "image/png",
                                "data": base64.b64encode(image.read_bytes()).decode("ascii")})
        return content, code != 0

    def _design(self, cell: str) -> Path:
        from .cli import find_project

        return find_project(self.project).design(cell)

    # ---- JSON-RPC
    def handle(self, message: dict[str, Any]) -> dict[str, Any] | None:
        method, ident = message.get("method"), message.get("id")
        if ident is None:  # a notification (e.g. notifications/initialized): no reply
            return None
        try:
            if method == "initialize":
                version = message.get("params", {}).get("protocolVersion", PROTOCOL)
                result: Any = {"protocolVersion": version, "capabilities": {"tools": {"listChanged": False}},
                               "serverInfo": {"name": "virtuoso-draw", "version": "0.1.0"},
                               "instructions": INSTRUCTIONS}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": [{"name": n, **spec} for n, spec in TOOLS.items()]}
            elif method == "tools/call":
                params = message.get("params", {})
                if params.get("name") not in TOOLS:
                    return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32602, "message": f"unknown tool {params.get('name')}"}}
                content, failed = self.call(params["name"], params.get("arguments") or {})
                result = {"content": content, "isError": failed}
            else:
                return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": f"unknown method {method}"}}
        except Exception as error:  # report, keep serving
            result = {"content": [{"type": "text", "text": f"{type(error).__name__}: {error}"}], "isError": True}
        return {"jsonrpc": "2.0", "id": ident, "result": result}

    def serve(self, reader: Any = None, writer: Any = None) -> None:
        reader = reader or sys.stdin
        writer = writer or sys.stdout
        for line in reader:
            if not line.strip():
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                writer.write(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}) + "\n")
                writer.flush()
                continue
            reply = self.handle(message)
            if reply is not None:
                writer.write(json.dumps(reply) + "\n")
                writer.flush()


def main(project: Path | None) -> int:
    import os

    # Keep a private handle on the real stdout for the protocol, and send file descriptor 1 (which child
    # processes and stray prints use) to stderr, so nothing else can ever write into the JSON-RPC stream.
    protocol = os.fdopen(os.dup(1), "w", buffering=1, encoding="utf-8")
    os.dup2(2, 1)
    sys.stdout = io.TextIOWrapper(os.fdopen(os.dup(2), "wb"), encoding="utf-8", line_buffering=True)
    Server(project).serve(sys.stdin, protocol)
    return 0
