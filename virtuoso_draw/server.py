"""Serve the editor on one port for one circuit file or for every design of a project.

Every API call names its design with `?design=CELL` (optional when only one
design is served). The design list is re-read on each request, so designs
created while the server runs appear without a restart.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
from functools import partial
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

from .connectivity import compare_with_declared, derive_netlist, netlist_text
from . import comments as comment_store
from . import symbolgen
from .edit import Editor, apply_actions, history, restore, step_history
from .spice import parse_spice
from .model import ActionError, placed_box
from .geometry import load_symbols, symbol_key

WEB_ROOT = Path(__file__).resolve().parent / "web"


def code_revision() -> str:
    """Identify the backend and browser sources together, including uncommitted edits."""
    root = WEB_ROOT.parent
    digest = hashlib.sha256()
    paths = sorted(root.glob("*.py")) + sorted(WEB_ROOT.rglob("*"))
    for path in paths:
        if path.is_file():
            digest.update(str(path.relative_to(root)).encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()


class CanvasState:
    """Reads the circuit file from disk on every request so external edits show immediately."""

    def __init__(self, circuit_path: Path, symbol_root: Path) -> None:
        self.circuit_path = circuit_path.resolve()
        self.symbol_root = symbol_root.resolve()
        self.lock = threading.Lock()

    def circuit(self) -> dict[str, Any]:
        return json.loads(self.circuit_path.read_text(encoding="utf-8"))

    def mtime(self) -> float:
        """Changes to the drawing, its review comments or its symbol all refresh the page."""
        stamps = [self.circuit_path.stat().st_mtime]
        for extra in (comment_store.path_for(self.circuit_path), symbolgen.spec_path(self.circuit_path),
                      self.circuit_path.parent / "symbol.pending.json"):
            if extra.is_file():
                stamps.append(extra.stat().st_mtime)
        return max(stamps)

    def symbol(self) -> dict[str, Any]:
        """The design's own symbol (for a cell with pins): spec, geometry, and where it stands with Virtuoso."""
        circuit = self.circuit()
        library, cell = circuit.get("library", ""), circuit.get("cell", "")
        spec = symbolgen.load_spec(self.circuit_path)
        pending = self.circuit_path.parent / "symbol.pending.json"
        cached = symbolgen.cache_path(self.symbol_root, library, cell)
        if pending.is_file():
            source, status = json.loads(pending.read_text(encoding="utf-8")), "pending"
        elif cached.is_file():
            source = json.loads(cached.read_text(encoding="utf-8"))
            status = "provisional" if source.get("provisional") else "in Virtuoso"
        else:
            source, status = None, "none"
        pins = sorted(circuit.get("ports", {}))
        return {"status": status, "spec": spec, "pins": pins, "library": library, "cell": cell,
                "geometry": source["geometry"] if source else None,
                "notes": {"pending": "edited after it was put in Virtuoso; vdraw symbol CELL --replace updates Virtuoso",
                          "in Virtuoso": "as in Virtuoso", "provisional": "not in Virtuoso yet",
                          "none": "no symbol yet"}[status]}

    def reference(self) -> dict[str, Any] | None:
        """The reference netlist, device by device, for linking it with the drawing."""
        folder = self.circuit_path.parent
        path = folder / "reference.sp"
        if not path.is_file():
            return None
        meta = json.loads((folder / "reference.json").read_text()) if (folder / "reference.json").is_file() else {}
        try:
            devices = parse_spice(path.read_text(encoding="utf-8"), meta.get("subckt"))
        except ValueError as error:
            return {"error": str(error)}
        return {"subckt": meta.get("subckt"),
                "devices": [{"name": d.name, "kind": d.kind, "model": d.model, "nodes": d.nodes,
                             "line": " ".join([d.name, *d.nodes, *([d.model] if d.model else []),
                                               *[f"{k}={v}" for k, v in d.params.items()]])} for d in devices]}

    def snapshot(self, circuit: dict[str, Any] | None = None) -> dict[str, Any]:
        circuit = self.circuit() if circuit is None else circuit
        symbols = load_symbols(self.symbol_root, circuit["instances"], circuit.get("ports"))
        derived = derive_netlist(circuit, symbols)
        return {
            "file": str(self.circuit_path),
            "mtime": self.mtime(),
            "circuit": circuit,
            "symbols": {key: value["geometry"] for key, value in symbols.items()},
            "check": {
                **derived,
                "comparison": compare_with_declared(circuit, derived),
                "netlist_text": netlist_text(circuit, derived),
            },
            "comments": comment_store.load(self.circuit_path),
            "reference": self.reference(),
        }


def schematic_card(circuit_path: Path, symbol_root: Path, limit: int = 600) -> dict[str, Any]:
    """A thumbnail's worth of a schematic: instance boxes, wires, devices, check and build state."""
    circuit = json.loads(circuit_path.read_text(encoding="utf-8"))
    instances, wires = circuit.get("instances", []), circuit.get("routing", {}).get("wires", [])
    card: dict[str, Any] = {"instances": len(instances), "wires": len(wires), "pins": len(circuit.get("ports", {})),
                            "devices": sorted({str(i.get("cell", "")) for i in instances})}
    symbols = load_symbols(symbol_root, instances, circuit.get("ports"))
    boxes = [placed_box(i, symbols[symbol_key(i)]) for i in instances]
    derived = derive_netlist(circuit, symbols)
    paths = [[[float(v) for v in p] for p in points] for points in derived["wire_points"] if len(points) >= 2]
    xs = [b[0] for b in boxes] + [b[2] for b in boxes] + [p[0] for points in paths for p in points]
    ys = [b[1] for b in boxes] + [b[3] for b in boxes] + [p[1] for points in paths for p in points]
    card["bbox"] = [[min(xs), min(ys)], [max(xs), max(ys)]] if xs else None
    card["boxes"] = sorted(boxes, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]), reverse=True)[:limit]
    card["paths"] = paths[:limit]
    card["check"] = compare_with_declared(circuit, derived)["status"]
    card["errors"] = sum(1 for issue in derived["issues"] if issue.get("severity") == "error")
    return card


class Registry:
    """The designs a server offers: one fixed file, or every designs/<CELL>/circuit.json."""

    def __init__(self, symbol_root: Path, designs: Path | None = None, single: Path | None = None,
                 layout: dict[str, Any] | None = None) -> None:
        self.symbol_root = symbol_root
        self.layout = layout or {}
        self._master_files: dict[str, tuple[float, dict[str, Any]]] = {}
        self._index: dict[tuple[str, str], tuple[tuple[float | None, ...], dict[str, Any]]] = {}
        self.designs = designs
        self.single = single
        self._states: dict[str, CanvasState] = {}
        self._lock = threading.Lock()

    def names(self) -> list[str]:
        if self.single is not None:
            return [self.single.parent.name or "design"]
        return sorted(p.parent.name for p in self.designs.glob("*/circuit.json"))

    def path(self, name: str) -> Path:
        if self.single is not None:
            return self.single
        return self.designs / name / "circuit.json"

    def design_index(self) -> list[dict[str, Any]]:
        """One card per schematic for the design browser. Re-read only when its files change."""
        cards = []
        for name in self.names():
            path = self.path(name)
            builds_path = path.parent / "builds.json"
            stamp = tuple(p.stat().st_mtime if p.is_file() else None for p in (path, builds_path))
            cached = self._index.get(("schematic", name))
            if cached is None or cached[0] != stamp:
                try:
                    card = {"name": name, **schematic_card(path, self.symbol_root)}
                except Exception as error:  # a design that cannot be read still gets a card that says so
                    card = {"name": name, "check": "unreadable", "error": f"{type(error).__name__}: {error}",
                            "bbox": None, "boxes": [], "paths": [], "devices": [], "instances": 0, "wires": 0}
                builds = json.loads(builds_path.read_text(encoding="utf-8")) if builds_path.is_file() else []
                card["build"] = builds[-1].get("status") if builds else None
                card["built_at"] = builds[-1].get("at") if builds else None
                card["modified"] = stamp[0]
                with self._lock:
                    self._index[("schematic", name)] = (stamp, card)
            cards.append(self._index[("schematic", name)][1])
        return cards

    def layout_names(self) -> list[str]:
        return sorted(p.parent.name for p in self.designs.glob("*/layout.json")) if self.designs else []

    def layout_files(self, name: str | None, version: str | None = None) -> tuple[Path, Path]:
        """The active layout.json, or with `version` the frozen designs/<CELL>/versions/<version>.layout.json."""
        if name not in self.layout_names():
            raise LookupError(f"no layout named {name!r}")
        folder = self.designs / name
        if version:
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", version) or version not in self.layout_versions(name)["versions"]:
                raise LookupError(f"{name} has no layout version {version!r}")
            return folder / "versions" / f"{version}.layout.json", folder / "layout-builds.json"
        return folder / "layout.json", folder / "layout-builds.json"

    def layout_versions(self, name: str) -> dict[str, Any]:
        """designs/<CELL>/versions.json layouts, each with its frozen file and the latest build of its OA view."""
        folder = self.designs / name
        registry_path = folder / "versions.json"
        registry = json.loads(registry_path.read_text(encoding="utf-8")) if registry_path.is_file() else {}
        builds_path = folder / "layout-builds.json"
        builds = json.loads(builds_path.read_text(encoding="utf-8")) if builds_path.is_file() else []
        active_path = folder / "layout.json"
        active = json.loads(active_path.read_text(encoding="utf-8")).get("view") if active_path.is_file() else None
        versions = {}
        for key, record in (registry.get("layouts") or {}).items():
            view = record.get("view")
            built = [b for b in builds if b.get("view") == view]
            versions[key] = {**record, "frozen": (folder / "versions" / f"{key}.layout.json").is_file(),
                             "active": view == active, "build": built[-1] if built else None}
        return {"design": name, "active_view": active, "versions": versions}

    def build_image(self, name: str, at: str) -> Path:
        """The Virtuoso capture of one recorded build; only paths written in layout-builds.json are served."""
        _, builds_path = self.layout_files(name)
        builds = json.loads(builds_path.read_text(encoding="utf-8")) if builds_path.is_file() else []
        for build in builds:
            if build.get("at") == at and build.get("image") and Path(build["image"]).is_file():
                return Path(build["image"])
        raise LookupError(f"{name} has no captured build at {at!r}")

    def layout_snapshot(self, name: str | None, version: str | None = None, checkpoint: str | None = None) -> dict[str, Any]:
        """The layout, its offline check, the canvas settings and the latest build with its readback.

        With `version`, the frozen version file is drawn and the build shown is the latest one of that version's view."""
        from . import layout as lay

        path, builds_path = self.layout_files(name, version)
        data = lay.load(path)
        saved = None
        if checkpoint:
            from .hub import read_checkpoint
            saved = read_checkpoint(path, checkpoint)
            data = saved["data"]
        grid = self.layout.get("grid")
        tech = lay.load_tech(self.layout.get("tech_path"))
        snapshot: dict[str, Any] = {"design": name, "layout": data, "grid": grid, "colors": self.layout.get("colors", {}),
                                    "check": lay.check(data, grid, tech) if grid else None, "build": None, "readback": None,
                                    "vias": self._via_shapes(data, tech), "connections": self._connections(data, tech),
                                    "instances": self._instance_shapes(data, tech),
                                    "comments": comment_store.load(path)}
        builds = json.loads(builds_path.read_text(encoding="utf-8")) if builds_path.is_file() else []
        if version:
            builds = [b for b in builds if b.get("view") == data.get("view")]
            snapshot["version"] = version
        if saved:
            snapshot["checkpoint"] = {k: v for k, v in saved.items() if k != "data"}
            builds = [b for b in builds if b.get("at", "") <= saved["id"].split(".")[0] + "Z"]
        if builds:
            snapshot["build"] = builds[-1]
            readback = builds[-1].get("readback")
            if readback and Path(readback).is_file():
                snapshot["readback"] = json.loads(Path(readback).read_text(encoding="utf-8"))
        return snapshot

    def layout_index(self) -> list[dict[str, Any]]:
        """One card per layout for the design browser: outline, check and build state. Re-read only on change."""
        from . import layout as lay

        cards = []
        for name in self.layout_names():
            stamp = self.layout_mtime(name)
            cached = self._index.get(("layout", name))
            if cached is None or cached[0] != stamp:
                path, builds_path = self.layout_files(name)
                try:
                    data = lay.load(path)
                    grid = self.layout.get("grid")
                    tech = lay.load_tech(self.layout.get("tech_path"))
                    check = lay.check(data, grid, tech)["status"] if grid else None
                    card = {"name": name, "check": check, **lay.outline(data, tech=tech)}
                except (ValueError, OSError) as error:
                    card = {"name": name, "check": "unreadable", "error": str(error), "bbox": None, "layers": {},
                            "shapes": [], "shape_count": 0}
                builds = json.loads(builds_path.read_text(encoding="utf-8")) if builds_path.is_file() else []
                card["build"] = builds[-1].get("status") if builds else None
                card["built_at"] = builds[-1].get("at") if builds else None
                card["modified"] = stamp[0]
                with self._lock:
                    self._index[("layout", name)] = (stamp, card)
            cards.append(self._index[("layout", name)][1])
        return cards

    def resolve_master(self, lib: str, cell: str, view: str) -> tuple[Any, dict[str, Any]] | None:
        """vdraw data that is exactly one project-library master view: designs/<cell>/versions/*.layout.json first
        (the frozen record of a built view), then the active designs/<cell>/layout.json, matched by its `view`."""
        if not self.designs or not lib or lib != self.layout.get("library"):
            return None
        folder = self.designs / cell
        if not folder.is_dir():
            return None
        candidates = sorted((folder / "versions").glob("*.layout.json")) + [folder / "layout.json"]
        for path in candidates:
            if not path.is_file():
                continue
            stamp = path.stat().st_mtime
            cached = self._master_files.get(str(path))
            if cached is None or cached[0] != stamp:
                try:
                    cached = (stamp, json.loads(path.read_text(encoding="utf-8")))
                except (OSError, ValueError):
                    continue
                self._master_files[str(path)] = cached
            if cached[1].get("view") == view:
                return (str(path), stamp), cached[1]
        return None

    def _instance_shapes(self, data: dict[str, Any], tech: dict[str, Any] | None) -> list[dict[str, Any]]:
        """Each instance as the canvas draws it: project modules from their own vdraw data for that exact view,
        PCells from the device layout inventory."""
        from . import layout as lay

        out = []
        for inst in data.get("instances", []):
            try:
                shape = lay.instance_geometry(inst, tech, self.resolve_master)
            except (KeyError, TypeError, ValueError, IndexError):
                shape = None
            out.append({"name": inst.get("name"), "master": inst.get("master"), "terms": inst.get("terms", {}),
                        "placement": inst.get("placement"), **({k: shape[k] for k in ("bbox", "layers", "pins")} if shape else
                                                               {"bbox": None, "layers": [], "pins": []})})
        return out

    @staticmethod
    def _connections(data: dict[str, Any], tech: dict[str, Any] | None) -> list[dict[str, Any]]:
        """Each declared connection with its end points and state, for the canvas's flight lines."""
        from . import router

        if not tech:
            return []
        routed = {p.get("routed"): p for p in data.get("routing", {}).get("paths", []) if p.get("routed")}
        out = []
        for connection in data.get("route", []):
            ends = [router.resolve_end(connection.get(side) or {}, data, tech, connection.get("layer"))[0]
                    for side in ("from", "to")]
            if None in ends:
                state = "broken"
            elif connection.get("id") not in routed:
                state = "unrouted"
            elif routed[connection["id"]].get("intent") != router.intent_hash(connection, (ends[0], ends[1])):
                state = "stale"
            else:
                state = "routed"
            out.append({"id": connection.get("id"), "net": connection.get("net"), "layer": connection.get("layer"),
                        "ends": ends, "state": state})
        return out

    @staticmethod
    def _via_shapes(data: dict[str, Any], tech: dict[str, Any] | None) -> list[dict[str, Any]]:
        """Each via as the canvas draws it (cuts and metal boxes), computed from the technology."""
        from . import layout as lay

        shapes = []
        for via in data.get("routing", {}).get("vias", []):
            try:
                shape = lay.via_geometry(via, tech) if tech else None
            except (KeyError, TypeError, ValueError, IndexError):
                shape = None
            if shape:
                shapes.append({"id": via.get("id"), "def": via.get("def"), "net": via.get("net"), "xy": via.get("xy"),
                               **shape})
        return shapes

    def layout_mtime(self, name: str | None) -> tuple[float | None, ...]:
        files = self.layout_files(name)
        return tuple(p.stat().st_mtime if p.is_file() else None for p in (*files, comment_store.path_for(files[0]), files[0].parent / ".vdraw-layout-checkpoints",
                           files[0].parent / "versions.json"))

    def state(self, name: str | None) -> CanvasState:
        names = self.names()
        if name is None:
            if len(names) != 1:
                raise LookupError("choose a design with ?design=NAME")
            name = names[0]
        if name not in names:
            raise LookupError(f"no design named {name!r}")
        with self._lock:
            if name not in self._states:
                self._states[name] = CanvasState(self.path(name), self.symbol_root)
            return self._states[name]


class Handler(SimpleHTTPRequestHandler):
    registry: Registry
    revision: str

    def end_headers(self) -> None:
        # Editor assets must not survive a server/code update in an existing tab.
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def send_head(self):
        path = Path(self.translate_path(self.path))
        if path.is_dir():
            path = path / "index.html"
        if path.suffix == ".html" and path.is_file():
            text = path.read_text(encoding="utf-8")
            text = text.replace("<head>", '<head><script src="project.js"></script>')
            text = re.sub(r'((?:src|href)="[^"?]+\.(?:js|css))"',
                          lambda m: f'{m[1]}?v={self.revision}"', text)
            body = text.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            return io.BytesIO(body)
        return super().send_head()

    def log_message(self, format: str, *args: Any) -> None:  # quiet
        pass

    def _json(self, payload: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _design(self) -> str | None:
        return (parse_qs(urlparse(self.path).query).get("design") or [None])[0]

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/api/server":
            self._json({"revision": self.revision, "stale": self.revision != code_revision(),
                        "designs_root": str(self.registry.designs)})
            return
        if self.revision != code_revision():
            self.send_error(HTTPStatus.SERVICE_UNAVAILABLE,
                            "Vdraw code changed. Restart the vdraw server, then reload this page.")
            return
        if path == "/api/designs":
            self._json({"designs": self.registry.names()})
            return
        if path == "/api/catalog":
            schematics = set(self.registry.names())
            layouts = set(self.registry.layout_names())
            self._json({"designs": [{"name": name, "schematic": name in schematics,
                                      "layout": name in layouts}
                                     for name in sorted(schematics | layouts)]})
            return
        if path == "/api/design-preview":
            try:
                name = self._design()
                view = (parse_qs(urlparse(self.path).query).get("view") or ["schematic"])[0]
                if view == "layout":
                    from . import layout as lay
                    source, _ = self.registry.layout_files(name)
                    self._json(lay.outline(lay.load(source)))
                elif view == "schematic" and name in self.registry.names():
                    self._json(schematic_card(self.registry.path(name), self.registry.symbol_root))
                else:
                    raise LookupError("unknown design or view")
            except Exception as error:
                self._json({"error": str(error)}, HTTPStatus.UNPROCESSABLE_ENTITY)
            return
        if path == "/api/design-index":
            self._json({"designs": self.registry.design_index()})
            return
        if path == "/api/layouts":
            self._json({"layouts": self.registry.layout_names()})
            return
        if path == "/api/layout-index":
            self._json({"designs": self.registry.layout_index(), "colors": self.registry.layout.get("colors", {})})
            return
        if path == "/api/layout":
            try:
                version = (parse_qs(urlparse(self.path).query).get("version") or [None])[0]
                self._json(self.registry.layout_snapshot(self._design(), version,
                    (parse_qs(urlparse(self.path).query).get("checkpoint") or [None])[0]))
            except Exception as error:
                self._json({"error": f"{type(error).__name__}: {error}"}, HTTPStatus.UNPROCESSABLE_ENTITY)
            return
        if path == "/api/layout-versions":
            try:
                self.registry.layout_files(self._design())
                self._json(self.registry.layout_versions(self._design()))
            except LookupError as error:
                self._json({"error": str(error)}, HTTPStatus.NOT_FOUND)
            return
        if path == "/api/build-image":
            try:
                at = (parse_qs(urlparse(self.path).query).get("at") or [""])[0]
                body = self.registry.build_image(self._design(), at).read_bytes()
            except LookupError as error:
                self._json({"error": str(error)}, HTTPStatus.NOT_FOUND)
                return
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "image/png")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/layout-events":
            try:
                name = self._design()
                self.registry.layout_files(name)
            except LookupError as error:
                self._json({"error": str(error)}, HTTPStatus.NOT_FOUND)
                return
            self._poll(lambda: self.registry.layout_mtime(name))
            return
        if path == "/api/state":
            try:
                self._json(self.registry.state(self._design()).snapshot())
            except Exception as error:  # report, never crash the server
                self._json({"error": f"{type(error).__name__}: {error}"}, HTTPStatus.UNPROCESSABLE_ENTITY)
            return
        if path == "/api/symbol":
            try:
                self._json(self.registry.state(self._design()).symbol())
            except Exception as error:
                self._json({"error": f"{type(error).__name__}: {error}"}, HTTPStatus.UNPROCESSABLE_ENTITY)
            return
        if path == "/api/history":
            try:
                state = self.registry.state(self._design())
                states = history(state.circuit_path)
                index = (parse_qs(urlparse(self.path).query).get("index") or [None])[0]
                if index is None:
                    self._json({"states": [{k: v for k, v in s.items() if k != "circuit"} for s in states]})
                else:  # one earlier state, drawn read-only
                    self._json({**state.snapshot(states[int(index)]["circuit"]), "history_index": int(index)})
            except (LookupError, ValueError, IndexError) as error:
                self._json({"error": f"{type(error).__name__}: {error}"}, HTTPStatus.NOT_FOUND)
            return
        if path == "/api/events":
            try:
                state = self.registry.state(self._design())
            except LookupError as error:
                self._json({"error": str(error)}, HTTPStatus.NOT_FOUND)
                return
            self._events(state)
            return
        if path == "/":
            self.path = "/index.html" if self._design() else "/home.html"
        super().do_GET()

    def do_POST(self) -> None:
        if self.revision != code_revision():
            self._json({"error": "Vdraw code changed. Restart the vdraw server, then reload this page."},
                       HTTPStatus.SERVICE_UNAVAILABLE)
            return
        path = urlparse(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError as error:
            self._json({"error": f"bad JSON: {error}"}, HTTPStatus.BAD_REQUEST)
            return
        if path.startswith("/api/layout-comments"):
            self._layout_comment(path, body)
            return
        try:
            state = self.registry.state(self._design())
        except LookupError as error:
            self._json({"error": {"code": "unknown_design", "message": str(error)}}, HTTPStatus.NOT_FOUND)
            return
        with state.lock:
            if path == "/api/actions":
                actions = body.get("actions", [])
                self._json(apply_actions(state.circuit_path, state.symbol_root, actions, bool(body.get("dry_run")),
                                         body.get("expected_revision")))
            elif path == "/api/preview":
                self._json(self._preview(state, body.get("actions", [])))
            elif path in ("/api/undo", "/api/redo"):
                self._json(step_history(state.circuit_path, path.rsplit("/", 1)[1]))
            elif path == "/api/symbol":  # {actions} edits the spec; {create: true, style} starts one
                try:
                    if not state.circuit().get("ports"):
                        raise ValueError("this design has no pins; add pins before making a symbol")
                    spec = symbolgen.load_spec(state.circuit_path)
                    if body.get("actions"):
                        if spec is None:
                            raise ValueError("no symbol yet; create one first")
                        spec = symbolgen.apply_symbol_actions(spec, body["actions"])
                    report = symbolgen.refresh(state.circuit_path, state.symbol_root, spec, create=bool(body.get("create")),
                                               style=body.get("style"))
                    self._json({"ok": True, "report": report, "symbol": state.symbol()})
                except (ValueError, KeyError) as error:
                    self._json({"ok": False, "error": {"code": "bad_symbol_edit", "message": str(error)}})
            elif path == "/api/restore":
                self._json(restore(state.circuit_path, int(body.get("index", -1))))
            elif path in ("/api/comments", "/api/comments/resolve", "/api/comments/reopen"):
                try:
                    if path == "/api/comments":
                        result = comment_store.add(state.circuit_path, body.get("target") or {}, body.get("text", ""),
                                                   body.get("author") or "reviewer", sketch=body.get("sketch"))
                    elif path.endswith("resolve"):
                        result = comment_store.resolve(state.circuit_path, body.get("id", ""), body.get("note", ""),
                                                       body.get("author") or "reviewer")
                    else:
                        result = comment_store.reopen(state.circuit_path, body.get("id", ""), body.get("text", ""))
                    self._json({"ok": True, "comment": result})
                except ValueError as error:
                    self._json({"ok": False, "error": {"code": "bad_comment", "message": str(error)}})
            else:
                self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)

    def _layout_comment(self, path: str, body: dict[str, Any]) -> None:
        """Add, resolve or reopen a review comment pinned to a point or box of a layout."""
        try:
            layout_path = self.registry.layout_files(self._design())[0]
        except LookupError as error:
            self._json({"error": {"code": "unknown_design", "message": str(error)}}, HTTPStatus.NOT_FOUND)
            return
        try:
            if path == "/api/layout-comments":
                result = comment_store.add(layout_path, body.get("target") or {}, body.get("text", ""),
                                           body.get("author") or "reviewer", body.get("context"), body.get("sketch"))
            elif path == "/api/layout-comments/resolve":
                result = comment_store.resolve(layout_path, body.get("id", ""), body.get("note", ""),
                                               body.get("author") or "reviewer")
            elif path == "/api/layout-comments/reopen":
                result = comment_store.reopen(layout_path, body.get("id", ""), body.get("text", ""))
            else:
                self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)
                return
            self._json({"ok": True, "comment": result})
        except ValueError as error:
            self._json({"ok": False, "error": {"code": "bad_comment", "message": str(error)}})

    def _preview(self, state: CanvasState, actions: list[dict[str, Any]]) -> dict[str, Any]:
        """Apply actions to a copy and return the would-be state; nothing is written."""
        editor = Editor(state.circuit(), state.symbol_root)
        try:
            editor.normalize()
            for action in actions:
                editor.apply(action)
        except ActionError as error:
            return {"error": {"code": error.code, "message": error.message, "hint": error.hint}}
        except (KeyError, TypeError, ValueError) as error:
            return {"error": {"code": "bad_action", "message": f"{type(error).__name__}: {error}"}}
        return {**state.snapshot(editor.circuit), "preview": True, "notes": editor.notes}

    def _events(self, state: CanvasState) -> None:
        self._poll(state.mtime)

    def _poll(self, mtime: Any) -> None:
        """Server-sent events: one message whenever mtime() changes."""
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        last = None
        try:
            while True:
                try:
                    current = mtime()
                except FileNotFoundError:
                    current = None
                if current != last:
                    last = current
                    self.wfile.write(f"data: {current}\n\n".encode())
                    self.wfile.flush()
                time.sleep(0.4)
        except (BrokenPipeError, ConnectionResetError):
            return


def _serve(registry: Registry, port: int) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"registry": registry, "revision": code_revision()})
    server = ThreadingHTTPServer(("127.0.0.1", port), partial(handler, directory=str(WEB_ROOT)))
    server.daemon_threads = True
    return server


def make_server(circuit: Path, symbols: Path, port: int = 0) -> ThreadingHTTPServer:
    """Serve one circuit file."""
    return _serve(Registry(symbols.resolve(), single=circuit.resolve()), port)


def make_project_server(designs: Path, symbols: Path, port: int = 0,
                        layout: dict[str, Any] | None = None) -> ThreadingHTTPServer:
    """Serve every designs/<CELL>/circuit.json (and layout.json) of a project on one port."""
    return _serve(Registry(symbols.resolve(), designs=designs.resolve(), layout=layout), port)


def start_background(circuit: Path, symbols: Path) -> tuple[ThreadingHTTPServer, str]:
    server = make_server(circuit, symbols)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("circuit", type=Path)
    parser.add_argument("--symbols", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    CanvasState(args.circuit, args.symbols).snapshot()  # fail fast on a bad file
    server = make_server(args.circuit, args.symbols, args.port)
    print(f"vdraw: http://127.0.0.1:{server.server_address[1]}/  (circuit: {args.circuit})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


class HubHandler(Handler):
    """Bind a project per request, never on the shared handler class."""

    def _select_project(self):
        from . import hub
        key = (parse_qs(urlparse(self.path).query).get('project') or [None])[0]
        projects = list(hub.registries(key))
        selected = next((r for k, _, r in projects if k == key), None)
        if selected is None and key is None and len(projects) == 1:
            selected = projects[0][2]
        if selected is None:
            self._json({'error': 'choose a registered project with ?project=ID'}, HTTPStatus.NOT_FOUND)
            return False
        self.registry = selected
        return True

    def do_GET(self):
        from . import hub
        path = urlparse(self.path).path
        if path == '/api/hub-status':
            import os
            self._json({'running': True, 'pid': os.getpid(), 'url': hub.url()})
            return
        if path == '/api/activity':
            self._json({'designs': hub.activity()})
            return
        if path.startswith('/api/'):
            if not self._select_project():
                return
            if path == '/api/checkpoints':
                query = parse_qs(urlparse(self.path).query)
                try:
                    name = self._design()
                    source = (self.registry.layout_files(name)[0] if query.get('kind') == ['layout']
                              else self.registry.path(name))
                    self._json({'checkpoints': hub.checkpoints(source),
                                'versions': self.registry.layout_versions(name) if source.stem == 'layout' else {}})
                except (LookupError, OSError, ValueError) as error:
                    self._json({'error': str(error)}, HTTPStatus.NOT_FOUND)
                return
        super().do_GET()

    def do_POST(self):
        if self._select_project():
            super().do_POST()


def make_hub_server(port: int = 8765) -> ThreadingHTTPServer:
    handler = type('BoundHubHandler', (HubHandler,), {'revision': code_revision()})
    server = ThreadingHTTPServer(('127.0.0.1', port), partial(handler, directory=str(WEB_ROOT)))
    server.daemon_threads = True
    return server
