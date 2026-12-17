"""Virtuoso backends: how a project reaches Cadence.

Every backend offers the same operations; `vdraw.toml` [backend] picks one:

  kind = "bridge"   virtuoso-bridge (MIT), the built-in backend
                    python = Bridge Python, env_file = Bridge .env, profile = Bridge profile,
                    technology_library = ..., oa_root = new library directory
                    [build] switch_view_list = [...]: the views the netlister descends into (builds,
                    imports, simulations), for hierarchies whose cells have no plain "schematic" view
  kind = "none"     offline only: drawing, checks, grading and images work; builds and exports do not

Operations: export_symbols, create_library, build, build_layout, capture, generate_symbol. Each returns a JSON-able
record with "status".
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
from typing import Any

WORKER = Path(__file__).resolve().parent / "bridge_worker.py"


def last_json(text: str) -> dict[str, Any]:
    """The trailing JSON object a tool prints."""
    for line in reversed(text.strip().splitlines()):
        if line.startswith("{"):
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                break
    start = text.rfind("\n{")
    try:
        return json.loads(text[start:] if start >= 0 else text)
    except (json.JSONDecodeError, ValueError):
        return {"status": "failed", "error": text.strip()[-1500:] or "no output"}


class OfflineBackend:
    kind = "none"

    def _refuse(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"status": "failed", "error": "this project has no Virtuoso backend ([backend] kind = \"none\")"}

    export_symbols = create_library = build = capture = generate_symbol = simulate = read_schematic = create_symbol = copy_cdf = _refuse
    build_layout = layout_tech = read_layout = _refuse


class BridgeBackend:
    """virtuoso-bridge operations, run in the Bridge's Python by bridge_worker."""

    kind = "bridge"

    def __init__(self, config: dict[str, Any], resolve: Any, library: str, views: list[str] | None = None) -> None:
        self.python = resolve(config["python"])
        self.env_file = resolve(config["env_file"])
        self.profile = config["profile"]
        self.technology = config.get("technology_library", "")
        self.oa_root = resolve(config["oa_root"]) if config.get("oa_root") else None
        self.library = library
        self.views = ["--switch-view-list", json.dumps(views)] if views else []

    def _run(self, *args: str, timeout: int = 900) -> dict[str, Any]:
        # The worker is a stand-alone script (standard library only), run in the Bridge's own Python.
        command = [str(self.python), str(WORKER), "--env-file", str(self.env_file), "--profile", self.profile, *args]
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
        return last_json(result.stdout + "\n" + result.stderr)

    def export_symbols(self, keys: list[str], cache: Path, request: Path) -> dict[str, Any]:
        request.parent.mkdir(parents=True, exist_ok=True)
        request.write_text(json.dumps(keys) + "\n", encoding="utf-8")
        return self._run("export-symbols", str(request), str(cache), timeout=300)

    def export_variant(self, key: str, parameters: dict, cache: Path) -> dict[str, Any]:
        return self._run("export-variant", key, json.dumps(parameters), self.library, str(cache), timeout=300)

    def create_library(self, evidence: Path) -> dict[str, Any]:
        if not self.oa_root or not self.technology:
            return {"status": "failed", "error": "set [backend] oa_root and technology_library in vdraw.toml"}
        return self._run("create-library", self.library, str(self.oa_root), self.technology, timeout=300)

    def build(self, plan: dict[str, Any], plan_path: Path, evidence: Path, replace: bool = False) -> dict[str, Any]:
        plan_path.parent.mkdir(parents=True, exist_ok=True)
        plan_path.write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
        record = self._run("build", str(plan_path), str(evidence), *self.views, *(["--replace"] if replace else []))
        if record.get("status") == "verified":
            record["netlist"] = str(evidence / "netlist" / "input.scs")
        steps = record.get("wire_grid_steps")
        if isinstance(steps, dict):
            record["wire_grid_steps"] = f"{steps['saved']}/{steps['declared']}"
        return record

    def build_layout(self, plan: dict[str, Any], plan_path: Path, evidence: Path, replace: bool = False) -> dict[str, Any]:
        plan_path.parent.mkdir(parents=True, exist_ok=True)
        plan_path.write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
        return self._run("build-layout", str(plan_path), str(evidence), *(["--replace"] if replace else []), timeout=300)

    def read_layout(self, lib: str, cell: str, view: str, out: Path) -> dict[str, Any]:
        return self._run("read-layout", lib, cell, view, str(out), timeout=300)

    def layout_tech(self, out: Path) -> dict[str, Any]:
        return self._run("layout-tech", self.library, str(out), timeout=120)

    def capture(self, cell: str, png: Path, keep_open: bool, view: str = "schematic") -> dict[str, Any]:
        return self._run("capture", self.library, cell, str(png), *(["--keep-open"] if keep_open else []),
                         "--view", view, timeout=300)

    def generate_symbol(self, cell: str, evidence: Path) -> dict[str, Any]:
        return self._run("generate-symbol", self.library, cell, timeout=300)

    def create_symbol(self, cell: str, geometry: Path, replace: bool = False) -> dict[str, Any]:
        return self._run("create-symbol", self.library, cell, str(geometry), *(["--replace"] if replace else []), timeout=300)

    def copy_cdf(self, cell: str, src_lib: str, src_cell: str, drop: list[str]) -> dict[str, Any]:
        return self._run("copy-cdf", self.library, cell, src_lib, src_cell, json.dumps(drop), timeout=300)

    def read_schematic(self, lib: str, cell: str, out_json: Path, netlist_dir: Path, *, view: str = "schematic") -> dict[str, Any]:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        return self._run("read-schematic", lib, cell, str(out_json), str(netlist_dir), *self.views, "--view", view, timeout=600)

    def simulate(self, cell: str, models: list[dict[str, str]], results: Path,
                 variables: dict[str, str] | None = None) -> dict[str, Any]:
        settings = {"models": models, "variables": variables or {}}
        return self._run("simulate", self.library, cell, json.dumps(settings), str(results), *self.views, timeout=900)


def load_backend(data: dict[str, Any], resolve: Any, library: str) -> Any:
    config = data.get("backend")
    if config is None:
        return OfflineBackend()
    kind = config.get("kind", "bridge")
    if kind == "bridge":
        views = data.get("build", {}).get("switch_view_list")
        if views is not None and not (isinstance(views, list) and views and all(isinstance(v, str) for v in views)):
            raise ValueError("[build] switch_view_list must be a non-empty list of view names")
        return BridgeBackend(config, resolve, library, views)
    if kind == "none":
        return OfflineBackend()
    raise ValueError(f"unknown [backend] kind {kind!r}; use bridge or none")
