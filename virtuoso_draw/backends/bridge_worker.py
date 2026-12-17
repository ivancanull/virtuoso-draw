"""Virtuoso operations for virtuoso-draw over virtuoso-bridge (MIT), run in the Bridge's Python.

  python -m virtuoso_draw.backends.bridge_worker --env-file F --profile P OPERATION ...

Operations (each prints one JSON object on the last line):
  probe
  export-symbols  KEYS_JSON CACHE_DIR           masters "lib/cell/view" -> symbol geometry JSON files
  create-library  NAME PATH TECHNOLOGY
  build           PLAN_JSON EVIDENCE_DIR [--replace]  exact placement and routing, with verification gates;
                  --replace first deletes the target's schematic view (the caller's own earlier build);
                  the plan's "view" names that view (default "schematic", e.g. "schematic_alt")
  capture         LIB CELL PNG [--keep-open] [--view VIEW]
  generate-symbol LIB CELL
  create-symbol   LIB CELL GEOMETRY_JSON            create a symbol view with exactly this geometry
  copy-cdf        LIB CELL SRC_LIB SRC_CELL DROP_JSON  give CELL the base CDF of SRC_CELL (parameters, defaults,
                  termOrder limited to CELL's symbol pins in the source order,
                  simInfo/termOrder), without the parameters named in DROP_JSON; never replaces a CDF
  read-schematic  LIB CELL OUT_JSON NETLIST_DIR      read an existing schematic (read-only) for import
  build-layout    PLAN_JSON EVIDENCE_DIR [--replace]  create a layout exactly as planned, then read it back
                  (the caller compares; see virtuoso_draw/layout.py)
  read-layout     LIB CELL VIEW OUT_JSON             read a saved layout (read-only)
  layout-tech     LIB OUT_JSON                       a library's technology: grid, layers, via definitions (read-only)
  simulate        LIB CELL SETTINGS_JSON RESULTS_DIR DC operating point via OCEAN (usability check);
                  SETTINGS_JSON: {"models": [{file, section}], "variables": {name: value}}

--switch-view-list VIEWS_JSON (build, read-schematic, simulate): the views the netlister descends into,
e.g. ["spectre", "schematic_alt", "schematic"], set on the OCEAN session after design().

Build gates: zero schCheck warnings; saved placement, parameters (SI-equivalent),
terminal nets and pin nets equal the plan; saved wires cover exactly the planned
grid steps; the netlist exports. The target schematic must not exist already, unless --replace.
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
import traceback
from typing import Any

GRID = 0.0625
PIN_CELLS = {"ipin", "opin", "iopin"}
_IDENT = re.compile(r"^[A-Za-z0-9_.!<>:\-]+$")


def _ident(value: str, what: str) -> str:
    if not _IDENT.fullmatch(value or ""):
        raise ValueError(f"unsafe {what}: {value!r}")
    return value


def _q(value: str) -> str:
    from virtuoso_bridge.virtuoso.ops import escape_skill_string

    return '"' + escape_skill_string(str(value)) + '"'


def connect(env_file: str, profile: str) -> Any:
    from virtuoso_bridge import VirtuosoClient
    from virtuoso_bridge.env import load_vb_env, set_runtime_env_file

    set_runtime_env_file(Path(env_file))
    load_vb_env()
    client = VirtuosoClient.from_env(profile=profile)
    probe = client.execute_skill("1+2", timeout=10)
    if probe.errors or str(probe.output or "").strip().strip('"') != "3":
        raise RuntimeError(f"Virtuoso does not answer on Bridge profile {profile!r}; is the session running?")
    return client


def _skill(client: Any, expr: str, timeout: int = 60) -> Any:
    from virtuoso_bridge.virtuoso.skill_output import parse_sexpr

    result = client.execute_skill(expr, timeout=timeout)
    if result.errors:
        raise RuntimeError(str(result.errors[0]))
    return parse_sexpr(str(result.output or ""))


def _flags(reply: Any, count: int) -> list[bool] | None:
    """A SKILL list of 1/0 flags, one per item, as booleans; None for any other reply."""
    if not isinstance(reply, list) or len(reply) != count or any(str(x) not in ("0", "1") for x in reply):
        return None
    return [str(x) == "1" for x in reply]


def _skill_flags(client: Any, expr: str, count: int, what: str, attempts: int = 2) -> list[bool]:
    """Run a check that answers one 1/0 flag per item. Any other reply (seen in practice: a bare t, right after
    windows were closed for a rebuild) is retried once, then raised, rather than read as "all present"."""
    reply: Any = None
    for _ in range(attempts):
        reply = _skill(client, expr)
        flags = _flags(reply, count)
        if flags is not None:
            return flags
    raise RuntimeError(f"{what}: expected {count} flags from Virtuoso, got {reply!r}")


def _pt(value: Any) -> list[float]:
    return [float(value[0]), float(value[1])]


def _box(value: Any) -> list[list[float]]:
    return [_pt(value[0]), _pt(value[1])]


# ------------------------------------------------------------------ symbols

def symbol_geometry(client: Any, lib: str, cell: str, view: str, *, parameters: dict | None = None, scratch_library: str = "") -> dict[str, Any]:
    opening = f'cv = dbOpenCellViewByType({_q(lib)} {_q(cell)} {_q(view)} nil "r")'
    closing = 'dbClose(cv)'
    if parameters:
        values = []
        for name, value in parameters.items():
            typ = "int" if isinstance(value, int) else "float" if isinstance(value, float) else "string"
            literal = str(value) if typ != "string" else _q(value)
            values.append(f'list({_q(_ident(name, "parameter"))} "{typ}" {literal})')
        opening = f'''unless(ddGetObj({_q(scratch_library)}) error("scratch library missing"))
  when(ddGetObj({_q(scratch_library)} "vdraw_symbol_evaluation") error("scratch cell already exists"))
  scratch = dbOpenCellViewByType({_q(scratch_library)} "vdraw_symbol_evaluation" "schematic" "schematic" "w")
  inst = dbCreateParamInstByMasterName(scratch {_q(lib)} {_q(cell)} {_q(view)} "EVAL" 0:0 "R0" 1 list({' '.join(values)}))
  cv = when(inst inst~>master)'''
        closing = 'dbClose(scratch)'
    expr = f'''let((cv out pin fig kind scratch inst)
  {opening}
  unless(cv error("cannot open symbol"))
  out = list(list("bbox" cv~>bBox))
  foreach(term cv~>terminals
    pin = car(term~>pins) fig = when(pin car(pin~>figs))
    out = cons(list("pin" term~>name term~>direction when(fig fig~>bBox)) out))
  foreach(shape cv~>shapes
    kind = shape~>objType
    cond(
      (member(kind list("line" "polygon" "path"))
        out = cons(list("points" kind shape~>layerName shape~>purpose shape~>points) out))
      (member(kind list("rect" "ellipse"))
        out = cons(list("box" kind shape~>layerName shape~>purpose shape~>bBox) out))
      ((kind == "arc")
        out = cons(list("arc" shape~>layerName shape~>purpose shape~>ellipseBBox shape~>startAngle shape~>stopAngle) out))
      ((kind == "label")
        out = cons(list("label" shape~>layerName shape~>purpose shape~>theLabel shape~>xy
          shape~>justify shape~>orient shape~>height shape~>labelType) out))))
  {closing}
  reverse(out))'''
    text = lambda v: "" if v is None else str(v)
    geometry: dict[str, Any] = {"bbox": None, "pins": [], "shapes": [], "labels": [], "text_displays": []}
    for row in _skill(client, expr):
        kind = row[0]
        if kind == "bbox":
            geometry["bbox"] = _box(row[1])
        elif kind == "pin":
            if row[3] is None:
                raise ValueError(f"{lib}/{cell}: terminal {row[1]} has no pin figure")
            b = _box(row[3])
            geometry["pins"].append({"terminal": str(row[1]), "direction": text(row[2]), "bbox": b,
                                     "center": [(b[0][0] + b[1][0]) / 2, (b[0][1] + b[1][1]) / 2]})
        elif kind == "points":
            geometry["shapes"].append({"type": str(row[1]), "layer": text(row[2]), "purpose": text(row[3]),
                                       "points": [_pt(p) for p in row[4]]})
        elif kind == "box":
            geometry["shapes"].append({"type": str(row[1]), "layer": text(row[2]), "purpose": text(row[3]),
                                       "bbox": _box(row[4])})
        elif kind == "arc":
            geometry["shapes"].append({"type": "arc", "layer": text(row[1]), "purpose": text(row[2]),
                                       "ellipse_bbox": _box(row[3]), "start_angle": float(row[4]),
                                       "stop_angle": float(row[5])})
        elif kind == "label":
            geometry["labels"].append({"layer": text(row[1]), "purpose": text(row[2]), "text": text(row[3]),
                                       "xy": _pt(row[4]), "justify": text(row[5]), "orientation": text(row[6]),
                                       "height": float(row[7]), "label_type": text(row[8])})
    geometry["pins"].sort(key=lambda p: p["terminal"])
    return geometry


def op_export_variant(client: Any, key: str, params_json: str, scratch_library: str, cache: str) -> dict[str, Any]:
    import hashlib
    lib, cell, view = (_ident(p, "master") for p in key.split("/"))
    params = json.loads(params_json)
    geometry = symbol_geometry(client, lib, cell, view, parameters=params, scratch_library=scratch_library)
    record = {"source": {"library": lib, "cell": cell, "view": view, "parameters": params}, "geometry": geometry,
              "geometry_sha256": hashlib.sha256(json.dumps(geometry, sort_keys=True).encode()).hexdigest()}
    path = Path(cache) / lib / cell / f"{view}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2) + "\n")
    return {"status": "complete", "pins": len(geometry["pins"]), "path": str(path)}


def op_export_symbols(client: Any, keys_json: str, cache: str) -> dict[str, Any]:
    import hashlib

    keys = json.loads(Path(keys_json).read_text(encoding="utf-8")) if Path(keys_json).is_file() else json.loads(keys_json)
    written = []
    for key in keys:
        lib, cell, view = (_ident(part, "master") for part in key.split("/"))
        geometry = symbol_geometry(client, lib, cell, view)
        record = {"source": {"library": lib, "cell": cell, "view": view}, "geometry": geometry,
                  "geometry_sha256": hashlib.sha256(json.dumps(geometry, sort_keys=True).encode()).hexdigest()}
        path = Path(cache) / lib / cell / f"{view}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        written.append(key)
    return {"status": "complete", "symbol_count": len(written), "symbols": written}


# ------------------------------------------------------------------ library and symbol

def op_create_library(client: Any, name: str, path: str, technology: str) -> dict[str, Any]:
    _ident(name, "library")
    _ident(technology, "technology library")
    if not Path(path).is_absolute() or Path(path).name != name:
        raise ValueError("library path must be absolute and end in the library name")
    existing = {str(getattr(item, "name", item)) for item in client.library.list()}
    if name in existing or Path(path).exists():
        raise FileExistsError(f"library {name!r} or its directory already exists")
    if technology not in existing:
        near = sorted(n for n in existing if "tech" in n.lower() or technology.split("_")[0].lower() in n.lower())
        raise ValueError(f"technology library {technology!r} is not defined in this session; use the library name "
                         f"(not its directory), e.g. one of {near[:6]}")
    info = client.library.create(name, path, technology_library=technology)
    return {"status": "created", "library": info.name, "path": info.path, "technology_library": info.technology_library}


def op_generate_symbol(client: Any, lib: str, cell: str) -> dict[str, Any]:
    exists = _skill(client, f'if(ddGetObj({_q(lib)} {_q(cell)} "symbol") t nil)')
    if exists:
        raise FileExistsError(f"{lib}/{cell}/symbol already exists; it is not overwritten")
    result = client.symbol.generate_from_schematic(lib, cell, sort_pins="geometric", overwrite=False, timeout=60)
    return {"status": "verified", "action": result.action, "pin_order": list(result.pin_order)}


def _num(v: float) -> str:
    return f"{float(v):.6f}"


def _box_expr(b: list[list[float]]) -> str:
    return f"list({_num(b[0][0])}:{_num(b[0][1])} {_num(b[1][0])}:{_num(b[1][1])})"


def op_copy_cdf(client: Any, lib: str, cell: str, src_lib: str, src_cell: str, drop_json: str) -> dict[str, Any]:
    """Copy a base cell CDF, so instances of a drawn cell take the same parameters as the cell it redraws.

    The source's spectre termOrder keeps its order but is limited to the drawn cell's symbol pins, so a redrawn cell
    that dropped a pin (e.g. a bias pin) gets a matching termOrder. A symbol pin the source does not have is refused
    before anything is saved."""
    lib, cell, src_lib, src_cell = (_ident(v, "name") for v in (lib, cell, src_lib, src_cell))
    drop = " ".join(_q(_ident(d, "parameter")) for d in json.loads(drop_json))
    expr = f'''let((src dst cellObj terms pins sym srcTerms simInfo spec)
  cellObj = ddGetObj({_q(lib)} {_q(cell)})
  unless(cellObj error("cell {lib}/{cell} not found"))
  src = cdfGetBaseCellCDF(ddGetObj({_q(src_lib)} {_q(src_cell)}))
  unless(src error("{src_lib}/{src_cell} has no base CDF"))
  when(cdfGetBaseCellCDF(cellObj) error("{lib}/{cell} already has a base CDF; it is not replaced"))
  sym = dbOpenCellViewByType({_q(lib)} {_q(cell)} "symbol" nil "r")
  pins = when(sym mapcar(lambda((x) x~>name) sym~>terminals))
  srcTerms = get(get(src->simInfo 'spectre) 'termOrder)
  when(pins && srcTerms
    foreach(p pins unless(member(p srcTerms)
      error(sprintf(nil "symbol pin %s of {lib}/{cell} is not in the termOrder of {src_lib}/{src_cell}" p)))))
  dst = cdfCreateBaseCellCDF(cellObj)
  foreach(p src~>parameters unless(member(p~>name list({drop}))
    cdfCreateParam(dst ?name p~>name ?prompt (p~>prompt || p~>name) ?defValue p~>defValue ?type p~>paramType
                   ?display (p~>display || "t") ?editable (p~>editable || "t")
                   ?parseAsNumber if(p~>parseAsNumber "yes" "no") ?parseAsCEL if(p~>parseAsCEL "yes" "no"))))
  simInfo = copy(src->simInfo)
  spec = copy(get(simInfo 'spectre))
  when(spec && pins && srcTerms
    putprop(spec setof(x srcTerms member(x pins)) 'termOrder)
    putprop(simInfo spec 'spectre))
  dst->simInfo = simInfo
  when(src->buttonFieldWidth dst->buttonFieldWidth = src->buttonFieldWidth)
  cdfSaveCDF(dst)
  terms = get(get(dst->simInfo 'spectre) 'termOrder)
  list(mapcar(lambda((p) list(p~>name p~>defValue)) dst~>parameters) terms srcTerms))'''
    result = _skill(client, expr, timeout=60)
    if not result:
        raise RuntimeError(f"CDF copy from {src_lib}/{src_cell} to {lib}/{cell} returned nothing")
    params, terms, src_terms = result
    pins = _skill(client, f'let((cv) cv = dbOpenCellViewByType({_q(lib)} {_q(cell)} "symbol" nil "r") '
                          f'when(cv mapcar(lambda((x) x~>name) cv~>terminals)))') or []
    if terms and pins and sorted(map(str, terms)) != sorted(map(str, pins)):
        raise RuntimeError(f"copied termOrder {terms} does not match the symbol pins of {lib}/{cell}: {pins}")
    dropped = [str(x) for x in (src_terms or []) if str(x) not in set(map(str, terms or []))]
    return {"status": "verified", "cell": f"{lib}/{cell}", "from": f"{src_lib}/{src_cell}",
            "parameters": {str(n): str(v) for n, v in params}, "term_order": [str(t) for t in terms or []],
            "dropped_terms": dropped}


def op_create_symbol(client: Any, lib: str, cell: str, geometry_json: str, replace: bool = False) -> dict[str, Any]:
    """Create a symbol view with exactly the given geometry (from Virtuoso Draw), so both sides place it identically.

    An existing symbol is replaced only with replace=True (the caller saves the old geometry first).
    """
    lib, cell = _ident(lib, "library"), _ident(cell, "cell")
    exists = _skill(client, f'if(ddGetObj({_q(lib)} {_q(cell)} "symbol") t nil)')
    if exists and not replace:
        raise FileExistsError(f"{lib}/{cell}/symbol already exists; it is not overwritten")
    if exists:
        _skill(client, f'progn(foreach(w hiGetWindowList() when(w~>cellView && w~>cellView~>libName == {_q(lib)} '
                       f'&& w~>cellView~>cellName == {_q(cell)} && w~>cellView~>viewName == "symbol" hiCloseWindow(w))) '
                       f'foreach(cv dbGetOpenCellViews() when(cv~>libName == {_q(lib)} && cv~>cellName == {_q(cell)} '
                       f'&& cv~>viewName == "symbol" dbPurge(cv))) ddDeleteObj(ddGetObj({_q(lib)} {_q(cell)} "symbol")))')
    geometry = json.loads(Path(geometry_json).read_text(encoding="utf-8"))["geometry"]
    forms = []
    for shape in geometry["shapes"]:
        lpp = f'list({_q(shape["layer"])} {_q(shape["purpose"])})'
        if shape["type"] == "rect" and shape["layer"] != "pin":
            forms.append(f"dbCreateRect(cv {lpp} {_box_expr(shape['bbox'])})")
        elif shape["type"] == "line":
            points = " ".join(f"{_num(x)}:{_num(y)}" for x, y in shape["points"])
            forms.append(f"dbCreateLine(cv {lpp} list({points}))")
        elif shape["type"] == "polygon" and shape["layer"] != "pin":
            points = " ".join(f"{_num(x)}:{_num(y)}" for x, y in shape["points"])
            forms.append(f"dbCreatePolygon(cv {lpp} list({points}))")
    for pin in geometry["pins"]:
        name = _q(_ident(pin["terminal"], "pin"))
        forms.append(f'let((fig net) fig = dbCreateRect(cv list("pin" "drawing") {_box_expr(pin["bbox"])}) '
                     f'net = dbCreateNet(cv {name}) dbCreateTerm(net {name} {_q(pin["direction"])}) '
                     f'dbCreatePin(net fig {name}))')
    for label in geometry["labels"]:
        lpp = f'list({_q(label["layer"])} {_q(label["purpose"])})'
        x, y = label["xy"]
        text = label["text"].replace('"', '')
        form = (f'dbCreateLabel(cv {lpp} {_num(x)}:{_num(y)} {_q(text)} {_q(label["justify"])} '
                f'{_q(label["orientation"])} "stick" {_num(label["height"])})')
        if label.get("label_type") == "ILLabel":
            form = f"let((l) l = {form} l~>labelType = \"ILLabel\" l)"
        forms.append(form)
    body = "\n  ".join(forms)
    expr = (f'let((cv) cv = dbOpenCellViewByType({_q(lib)} {_q(cell)} "symbol" "schematicSymbol" "w")\n'
            f'  unless(cv error("cannot create the symbol"))\n  {body}\n  dbSave(cv) dbClose(cv) t)')
    _skill(client, expr, timeout=120)
    return {"status": "verified", "action": ("replaced" if exists else "created") + " from the drawing's symbol geometry",
            "pins": [p["terminal"] for p in geometry["pins"]]}


# ------------------------------------------------------------------ build

def _si(value: str) -> Decimal | None:
    match = re.fullmatch(r"\s*([-+]?[0-9.]+(?:[eE][-+]?\d+)?)\s*(meg|[afpnumkKMGT])?\s*", str(value))
    if not match:
        return None
    scale = {"a": -18, "f": -15, "p": -12, "n": -9, "u": -6, "m": -3, "k": 3, "K": 3, "meg": 6, "M": 6, "G": 9, "T": 12}
    try:
        return Decimal(match.group(1)).scaleb(scale.get(match.group(2) or "", 0))
    except InvalidOperation:
        return None


def same_value(expected: str, observed: str) -> bool:
    """Equal, or the same number written differently (0.6 and 600.0m, 10k and 10K)."""
    if str(expected) == str(observed):
        return True
    a, b = _si(expected), _si(observed)
    return a is not None and b is not None and a == b


def _set_params_expr(name: str, params: dict[str, str]) -> str:
    """Set CDF values and run their callbacks (the pattern virtuoso-bridge uses for instance parameters)."""
    names = " ".join(_q(k) for k in params)
    values = " ".join(f"setarray(vals {_q(k)} {_q(v)})" for k, v in params.items())
    return f'''let((inst iCDF cCDF saved cdfgData cdfgForm p cb vals)
  vals = makeTable('vals) {values}
  inst = car(setof(x cv~>instances x~>name == {_q(name)}))
  unless(inst error("instance not found: {name}"))
  iCDF = cdfGetInstCDF(inst)
  unless(iCDF error("instance has no CDF: {name}"))
  cCDF = cdfGetCellCDF(ddGetObj(inst~>libName inst~>cellName))
  saved = makeTable('s)
  foreach(p cCDF~>parameters setarray(saved p~>name p~>value))
  foreach(p cCDF~>parameters when(get(iCDF p~>name) putpropq(p get(iCDF p~>name)~>value value)))
  cdfgData = cCDF cdfgForm = cCDF
  foreach(n list({names})
    p = get(cCDF n)
    unless(p error(sprintf(nil "unknown CDF parameter %s on {name}" n)))
    p~>value = if(p~>paramType == "int" atoi(arrayref(vals n)) arrayref(vals n)))
  foreach(n list({names}) p = get(cCDF n) cb = p~>callback when(cb && cb != "" errset(evalstring(cb) t)))
  cdfUpdateInstParam(inst)
  foreach(p cCDF~>parameters putpropq(p arrayref(saved p~>name) value))
  t)'''


def _segment_expr(a: list[float], b: list[float], labels: list[dict[str, Any]]) -> str:
    vertical = a[0] == b[0]
    label_calls = " ".join(
        f'schCreateWireLabel(cv w list({l["xy"][0]:.6f} {l["xy"][1]:.6f}) {_q(l["net"])} "lowerCenter" '
        f'{_q("R90" if vertical else "R0")} "stick" {float(l.get("height", 0.0625)):.6f} nil)' for l in labels)
    return (f'let((w) w = schCreateWire(cv "draw" "full" list(list({a[0]:.6f} {a[1]:.6f}) list({b[0]:.6f} {b[1]:.6f})) '
            f'{GRID} {GRID} 0.0) w = if(listp(w) car(w) w) unless(w error("schCreateWire failed {a} -> {b}")) {label_calls} t)')


def _transaction(client: Any, lib: str, cell: str, mode: str, commands: list[str], batch: int = 120,
                 view: str = "schematic") -> list[str]:
    """Run commands in batches, each followed by schCheck and dbSave; return any warnings."""
    from virtuoso_bridge.virtuoso.ops import open_cell_view, save_current_cellview
    from virtuoso_bridge.virtuoso.schematic.ops import schematic_check

    warnings: list[str] = []
    chunks = [commands[i:i + batch] for i in range(0, len(commands), batch)] or [[]]
    for index, chunk in enumerate(chunks):
        result = client.execute_operations(
            [open_cell_view(lib, cell, view=view, view_type="schematic", mode=mode if index == 0 else "a"),
             *chunk, schematic_check(), save_current_cellview()], timeout=120)
        if result.errors:
            raise RuntimeError(f"Virtuoso refused the edit: {result.errors[0]}")
        warnings += [str(w) for w in getattr(result, "warnings", []) or []]
    return warnings


def _readback(client: Any, lib: str, cell: str, params: dict[str, list[str]], view: str = "schematic") -> dict[str, Any]:
    param_reads = " ".join(
        f'when(inst~>name == {_q(name)} foreach(n list({" ".join(_q(k) for k in keys)}) '
        f'out = cons(list("param" inst~>name n when(get(cdfGetInstCDF(inst) n) get(cdfGetInstCDF(inst) n)~>value)) out)))'
        for name, keys in params.items() if keys)
    expr = f'''let((cv out)
  cv = dbOpenCellViewByType({_q(lib)} {_q(cell)} {_q(view)} "schematic" "r")
  unless(cv error("cannot open the saved schematic"))
  out = nil
  foreach(inst cv~>instances
    out = cons(list("inst" inst~>name inst~>libName inst~>cellName inst~>xy inst~>orient) out)
    foreach(it inst~>instTerms out = cons(list("term" inst~>name it~>name if(it~>net it~>net~>name "")) out))
    {param_reads})
  foreach(term cv~>terminals out = cons(list("pin" term~>name if(term~>net term~>net~>name "")) out))
  foreach(s cv~>shapes
    when(s~>objType == "line" && s~>net out = cons(list("wire" s~>net~>name s~>points) out))
    when(s~>objType == "label" && s~>net out = cons(list("label" s~>net~>name s~>theLabel) out)))
  reverse(out))'''
    saved: dict[str, Any] = {"instances": {}, "terms": {}, "params": {}, "pins": {}, "wires": [], "labels": []}
    for row in _skill(client, expr):
        kind = row[0]
        if kind == "inst":
            saved["instances"][str(row[1])] = {"lib": str(row[2]), "cell": str(row[3]), "xy": _pt(row[4]),
                                               "orientation": str(row[5])}
        elif kind == "term":
            saved["terms"].setdefault(str(row[1]), {})[str(row[2])] = str(row[3] or "")
        elif kind == "param":
            saved["params"].setdefault(str(row[1]), {})[str(row[2])] = "" if row[3] is None else str(row[3])
        elif kind == "pin":
            saved["pins"][str(row[1])] = str(row[2] or "")
        elif kind == "wire":
            saved["wires"].append({"net": str(row[1]), "points": [_pt(p) for p in row[2]]})
        elif kind == "label":
            saved["labels"].append({"net": str(row[1]), "text": str(row[2])})
    return saved


def _grid_steps(wires: list[dict[str, Any]]) -> set[tuple[int, int, int, int]]:
    steps = set()
    for wire in wires:
        pts = wire["points"]
        for a, b in zip(pts, pts[1:]):
            ax, ay, bx, by = (round(v / GRID) for v in (*a, *b))
            if ax == bx:
                steps |= {(ax, y, ax, y + 1) for y in range(min(ay, by), max(ay, by))}
            elif ay == by:
                steps |= {(x, ay, x + 1, ay) for x in range(min(ax, bx), max(ax, bx))}
            else:
                steps.add((ax, ay, bx, by))
    return steps


def _release_expr(lib: str, cell: str, view: str = "schematic") -> str:
    """Drop the saved cellview from memory so it is not held open for editing (it was just saved)."""
    return (f'progn(foreach(cv setof(x dbGetOpenCellViews() x~>libName == {_q(lib)} && x~>cellName == {_q(cell)} '
            f'&& x~>viewName == {_q(view)}) dbPurge(cv)) t)')


def _view_option(views: list[str] | None) -> str:
    """OCEAN option for the netlister's view list; it must follow design(), which resets it."""
    if not views:
        return ""
    return "envOption('switchViewList list(" + " ".join(_q(_ident(v, "view")) for v in views) + "))"


BATCH_NETLIST_TIMEOUT_S = 600


def _batch_netlist_skill(run: str, script: str, log: str) -> str:
    """Start a separate windowless Virtuoso that runs `script`; it inherits the GUI's environment.

    It starts in its own run folder (a cds.lib that INCLUDEs the GUI's, no .cdsinit), so it does not
    read the GUI working directory's .cdsinit, which may start a Bridge daemon on the GUI's port.
    """
    command = (f"cd {run} && env -u CDS_MPS_SESSION -u DISPLAY virtuoso -nograph -replay {script} "
               f"-log {log} </dev/null >/dev/null 2>&1")
    return f'progn(ipcBeginProcess({_q(command)} "" nil nil) t)'


def _batch_netlist_script(lib: str, cell: str, view: str, views: list[str] | None, run: str) -> str:
    view_option = ("envOption('switchViewList list(" + " ".join(_q(_ident(v, "view")) for v in views) + "))"
                   if views else "")
    return "\n".join([
        'let((d f) d=getShellEnvVar("CDS_SEARCHDIR") '
        'when(d && isFile(f=strcat(d "/pdk.cdsinit")) load(f)))',
        f"envSetVal(\"asimenv.startup\" \"projectDir\" 'string {_q(run + '/sim')})",
        "simulator('spectre)",
        f"design({_q(lib)} {_q(cell)} {_q(view)} \"r\")",
        view_option,
        "vdrawNl = errset(createNetlist(?recreateAll t ?display nil))",
        f"let((p) p=outfile({_q(run + '/result.txt')}) fprintf(p \"%L\\n\" vdrawNl) close(p))",
        "exit()",
        "",
    ])


def export_netlist(client: Any, lib: str, cell: str, out_dir: Path, views: list[str] | None,
                   view: str = "schematic") -> str:
    """Netlist the saved schematic in a separate windowless Virtuoso and download the package.

    The netlister runs in-process in Virtuoso; on some hierarchies it aborts and takes the whole GUI
    session (every user's open windows) with it. A throwaway `virtuoso -nograph` started by the GUI
    (same environment, same cds.lib) runs `createNetlist` instead; a crash there only loses that run.
    Returns the local input.scs.
    """
    import time
    import uuid
    run_name = f"vdraw_netlist_{uuid.uuid4().hex[:12]}"
    made = client.execute_skill(
        f'let((run) run=strcat(getWorkingDir() "/.vdraw_netlist/" {_q(run_name)}) '
        f'createDirHier(run) '
        f'let((p) p=outfile(strcat(run "/cds.lib")) fprintf(p "INCLUDE %s/cds.lib\\n" getWorkingDir()) close(p)) run)',
        timeout=30)
    run = str(made.output or "").strip().strip('"')
    if made.errors or not run.startswith("/"):
        raise RuntimeError(f"cannot create the batch netlist run directory: {(made.errors or [run])[0]}")
    script_text = _batch_netlist_script(lib, cell, view, views, run)
    escaped = script_text.replace("\\", "\\\\").replace('"', '\\"')
    wrote = client.execute_skill(f'let((p) p=outfile({_q(run + "/netlist.il")}) fprintf(p "%s" "{escaped}") close(p) t)',
                                 timeout=30)
    if wrote.errors:
        raise RuntimeError(f"cannot write the batch netlist script: {wrote.errors[0]}")
    started = client.execute_skill(_batch_netlist_skill(run, f"{run}/netlist.il", f"{run}/batch.log"), timeout=30)
    if started.errors:
        raise RuntimeError(f"cannot start the batch Virtuoso: {started.errors[0]}")
    deadline = time.monotonic() + BATCH_NETLIST_TIMEOUT_S
    result = ""
    while time.monotonic() < deadline:
        probe = client.execute_skill(
            f'when(isFile({_q(run + "/result.txt")}) let((p l) p=infile({_q(run + "/result.txt")}) '
            f'gets(l p) close(p) l))', timeout=30)
        result = str(probe.output or "").strip()
        if result and result != "nil":
            break
        time.sleep(2)
    else:
        raise RuntimeError(f"batch netlist gave no result in {BATCH_NETLIST_TIMEOUT_S} s; see {run}/batch.log")
    match = re.search(r'\(\\?"([^"\\]+)\\?"\)', result)
    if not match:
        raise RuntimeError(f"createNetlist failed in the batch Virtuoso (switchViewList {views}): {result}; "
                           f"see {run}/batch.log")
    source = match.group(1)
    loaded = client.download_file(str(Path(source).parent), out_dir, timeout=120, recursive=True)
    if not (out_dir / "input.scs").is_file():
        raise RuntimeError(f"netlist download did not produce {out_dir / 'input.scs'}: {loaded}")
    return str(out_dir / "input.scs")


def _delete_schematic(client: Any, lib: str, cell: str, view: str = "schematic",
                      diagnostics: dict[str, Any] | None = None) -> list[Any]:
    """Close only the target view, drain close callbacks, then purge and delete it."""
    windows = _skill(client, f'setof(n mapcar(lambda((w) when(w~>cellView && w~>cellView~>libName == {_q(lib)} '
                             f'&& w~>cellView~>cellName == {_q(cell)} && w~>cellView~>viewName == {_q(view)} '
                             f'w~>windowNum)) hiGetWindowList()) n)')
    if windows is not None and not isinstance(windows, list):
        raise RuntimeError(f"expected a window list before replacement, got {windows!r}")
    stray: list[Any] = []
    for n in windows or []:
        result = client.execute_skill(f"let((w) foreach(x hiGetWindowList() when(x~>windowNum=={int(n)} w=x)) "
                                      f"when(w hiCloseWindow(w)))", timeout=30)
        if diagnostics is not None:
            diagnostics.setdefault("close_results", []).append(
                {"window": int(n), "output": result.output, "errors": result.errors})
        if result.errors:
            raise RuntimeError(f"could not close window {n}: {result.errors}")
        stray.extend(_settle(client))
    _skill(client, _release_expr(lib, cell, view), timeout=30)
    if not _skill(client, f'let((o) o = ddGetObj({_q(lib)} {_q(cell)} {_q(view)}) if(o ddDeleteObj(o) t))'):
        raise RuntimeError(f"could not delete {lib}/{cell}/{view} for the rebuild")
    stray.extend(_settle(client))
    return stray


def _settle(client: Any, attempts: int = 5) -> list[Any]:
    """Wait until Virtuoso answers a unique token, and return the stray replies seen before it.

    Closing a window whose cell had a sub-cell rebuilt underneath it has, in practice, made the next command answer a
    bare t instead of its own result. Echoing a token until it comes back absorbs that before the build continues."""
    import secrets

    stray: list[Any] = []
    for _ in range(attempts):
        token = f"vdraw-settle-{secrets.token_hex(6)}"
        reply = _skill(client, _q(token))
        if reply == token:
            return stray
        stray.append(reply)
    raise RuntimeError(f"Virtuoso did not echo a token after closing windows; replies: {stray!r}")


# ------------------------------------------------------------------ layout

# Path end styles: the layout file's names and the OA pathStyle values (dbCreatePath refuses "truncate").
PATH_STYLE = {"truncate": "truncateExtend", "extend": "extendExtend"}
LAYOUT_BATCH = 1000  # shapes per SKILL call when building a layout

def _numbers(value: Any) -> Any:
    """SKILL output parsed as strings: numbers back to int or float, inside nested lists too."""
    if isinstance(value, list):
        return [_numbers(v) for v in value]
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            try:
                return float(value)
            except ValueError:
                return value
    return value


def _spacing_rule(value: Any) -> dict[str, Any]:
    """minSpacing as {"default": s, "table": [[width1, width2, s], ...]} (a plain number has no table)."""
    if not isinstance(value, list):
        return {"default": float(value), "table": []}
    header, flat = value[0], value[1] if len(value) > 1 else []
    table = [[float(flat[i][0]), float(flat[i][1]), float(flat[i + 1])] for i in range(0, len(flat) - 1, 2)]
    return {"default": float(header[1]), "table": table}


def layout_tech(client: Any, lib: str) -> dict[str, Any]:
    """The technology facts a layout needs (read-only): manufacturing grid, layers by function, via definitions."""
    tf = f"techGetTechFile(ddGetObj({_q(_ident(lib, 'library'))}))"
    grid, layers, vias = _skill(client, f'''let((tf) tf = {tf}
  unless(tf error("library has no technology"))
  list(techGetMfgGridResolution(tf) techGetLayerFunctions(tf)
    mapcar(lambda((v) list(v~>name v~>objType when(v~>layer1 v~>layer1~>name) when(v~>layer2 v~>layer2~>name) v~>params
        when(v~>implant1 v~>implant1~>name) when(v~>implant2 v~>implant2~>name)))
      tf~>viaDefs)))''')
    # Width and spacing rules for routing (the foundry constraint group, walked with a stack): minWidth is a
    # number, minSpacing a number or a width-dependent table ((("width" "width") default) ((w1 w2) s ...)).
    found = _skill(client, f'''let((tf stack o r) tf = {tf}
  stack = list(cstFindConstraintGroupIn(tf "foundry"))
  while(stack o = car(stack) stack = cdr(stack)
    if(o~>objects then foreach(x o~>objects stack = cons(x stack))
      else when(member(o~>defName list("minWidth" "minSpacing")) && length(o~>layers) == 1
        r = cons(list(o~>defName car(o~>layers) o~>value) r))))
  r)''', timeout=120)
    rules: dict[str, dict[str, Any]] = {}
    for name, layer, value in found or []:
        rules.setdefault(str(layer), {})[str(name)] = _spacing_rule(_numbers(value)) if name == "minSpacing" else float(value)
    return {"library": lib, "grid": float(grid), "rules": rules,
            "layers": [{"name": str(row[0]), "function": str(row[1]),
                        "mask": int(row[2]) if len(row) > 2 and row[2] is not None else None} for row in layers],
            "vias": {str(v[0]): {"type": str(v[1]), "layer1": v[2] and str(v[2]), "layer2": v[3] and str(v[3]),
                                 "params": _numbers(v[4]), "implant1": v[5] and str(v[5]), "implant2": v[6] and str(v[6])}
                     for v in vias}}


def read_layout(client: Any, lib: str, cell: str, view: str) -> dict[str, Any]:
    """Every object of a saved layout: rects and paths in detail, anything else counted by kind."""
    expr = f'''let((cv out)
  cv = dbOpenCellViewByType({_q(lib)} {_q(cell)} {_q(view)} nil "r")
  unless(cv error("cannot open layout"))
  out = list(list("bbox" cv~>bBox))
  foreach(shape cv~>shapes
    cond(
      ((shape~>objType == "rect") out = cons(list("rect" shape~>layerName shape~>purpose shape~>bBox) out))
      ((shape~>objType == "label")
        out = cons(list("label" shape~>layerName shape~>purpose shape~>theLabel shape~>xy
          shape~>height shape~>justify shape~>orient shape~>font) out))
      ((shape~>objType == "polygon")
        out = cons(list("polygon" shape~>layerName shape~>purpose shape~>points) out))
      ((shape~>objType == "path")
        out = cons(list("path" shape~>layerName shape~>purpose shape~>width shape~>pathStyle shape~>points) out))
      (t out = cons(list("other" shape~>objType) out))))
  foreach(term cv~>terminals
    out = cons(list("term" term~>name term~>direction
      mapcar(lambda((p) list(p~>fig~>layerName p~>fig~>purpose p~>fig~>bBox)) term~>pins)) out))
  foreach(inst setof(i cv~>instances i~>objType == "mosaic")
    out = cons(list("mosaic" inst~>name inst~>libName inst~>cellName inst~>viewName inst~>xy
      inst~>rows inst~>columns inst~>uX inst~>uY inst~>bBox) out))
  foreach(inst setof(i cv~>instances i~>objType != "mosaic")
    out = cons(list("inst" inst~>name inst~>libName inst~>cellName inst~>viewName inst~>xy inst~>orient
      mapcar(lambda((p) list(p~>name p~>value)) inst~>prop) inst~>bBox) out))
  foreach(via cv~>vias
    out = cons(list("via" via~>viaHeader~>viaDefName via~>origin via~>orient via~>viaHeader~>overrideParams via~>bBox) out))
  dbClose(cv)
  reverse(out))'''
    readback: dict[str, Any] = {"bbox": None, "rects": [], "paths": [], "vias": [], "instances": [], "terms": [],
                                "labels": [], "polygons": [], "other": {}}
    for row in _skill(client, expr):
        if row[0] == "bbox":
            readback["bbox"] = _box(row[1]) if row[1] else None
        elif row[0] == "rect":
            readback["rects"].append({"layer": str(row[1]), "purpose": str(row[2]), "box": _box(row[3])})
        elif row[0] == "label":
            readback["labels"].append({"layer": str(row[1]), "purpose": str(row[2]), "text": str(row[3]), "xy": _pt(row[4]),
                                       "height": float(row[5]), "justify": str(row[6]), "orientation": str(row[7]),
                                       "font": str(row[8])})
        elif row[0] == "polygon":
            readback["polygons"].append({"layer": str(row[1]), "purpose": str(row[2]), "points": [_pt(q) for q in row[3]]})
        elif row[0] == "mosaic":
            readback["instances"].append({"name": str(row[1]), "lib": str(row[2]), "cell": str(row[3]), "view": str(row[4]),
                                          "xy": _pt(row[5]), "orientation": "R0", "params": {},
                                          "array": {"rows": int(row[6]), "cols": int(row[7]),
                                                    "pitch": [float(row[8]), float(row[9])]}, "bbox": _box(row[10])})
        elif row[0] == "term":
            readback["terms"].append({"name": str(row[1]), "direction": str(row[2]),
                                      "figs": [{"layer": str(f[0]), "purpose": str(f[1]), "box": _box(f[2])} for f in (row[3] or [])]})
        elif row[0] == "inst":
            readback["instances"].append({"name": str(row[1]), "lib": str(row[2]), "cell": str(row[3]), "view": str(row[4]),
                                          "xy": _pt(row[5]), "orientation": str(row[6]),
                                          "params": {str(k): str(v) for k, v in (row[7] or []) if str(k) != "instCdfVersion"},
                                          "bbox": _box(row[8])})
        elif row[0] == "via":
            readback["vias"].append({"def": str(row[1]), "xy": _pt(row[2]), "orientation": str(row[3]),
                                     "params": {str(k): _numbers(v) for k, v in (row[4] or [])}, "bbox": _box(row[5])})
        elif row[0] == "path":
            style = {oa: name for name, oa in PATH_STYLE.items()}.get(str(row[4]), str(row[4]))
            readback["paths"].append({"layer": str(row[1]), "purpose": str(row[2]), "width": float(row[3]),
                                      "end": style, "points": [_pt(p) for p in row[5]]})
        else:
            readback["other"][str(row[1])] = readback["other"].get(str(row[1]), 0) + 1
    return readback


def _copy_layout(client: Any, lib: str, cell: str, source: str, target: str) -> None:
    """Copy a layout without overwriting; retain the copy as recovery evidence."""
    result = _skill(client, f'''let((cv copy)
  when(ddGetObj({_q(lib)} {_q(cell)} {_q(target)}) error("backup destination exists"))
  cv = dbOpenCellViewByType({_q(lib)} {_q(cell)} {_q(source)} "maskLayout" "r")
  unless(cv error("cannot open layout copy source"))
  copy = dbCopyCellView(cv {_q(lib)} {_q(cell)} {_q(target)} nil nil nil)
  unless(copy error("layout copy failed"))
  dbClose(copy)
  dbClose(cv)
  list("copied"))''')
    if result != ["copied"]:
        raise RuntimeError(f"layout copy {source} -> {target}: unexpected reply {result!r}")


def _prepare_layout_close(client: Any, lib: str, cell: str, view: str) -> Any:
    """After backup, save modified in-memory state so closing does not ask to save it."""
    return _skill(client, f'''let((states)
  foreach(cv setof(x dbGetOpenCellViews() x~>libName == {_q(lib)} && x~>cellName == {_q(cell)}
    && x~>viewName == {_q(view)})
    states = cons(list(cv~>modifiedButNotSaved cv~>mode) states)
    when(cv~>modifiedButNotSaved unless(dbSave(cv) error("cannot save layout before closing"))))
  states)''')


def op_build_layout(client: Any, plan_json: str, evidence: str, replace: bool = False) -> dict[str, Any]:
    plan = json.loads(Path(plan_json).read_text(encoding="utf-8"))
    lib, cell = _ident(plan["library"], "library"), _ident(plan["cell"], "cell")
    view = _ident(plan.get("view", "layout"), "view")
    out = Path(evidence)
    out.mkdir(parents=True, exist_ok=False)
    record: dict[str, Any] = {"kind": "virtuoso_draw_layout_build", "backend": "virtuoso-bridge",
                              "target": f"{lib}/{cell}/{view}", "started_at_utc": datetime.now(UTC).isoformat(),
                              "status": "running", "stage": "preflight"}
    write = lambda: (out / "manifest.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    write()
    backup = None
    replacement_started = False
    try:
        if not _skill(client, f'if(ddGetObj({_q(lib)}) t nil)'):
            raise ValueError(f"library {lib} is not defined in this session")

        record["stage"] = "technology"
        # Every layer-purpose pair, via definition and master must exist before the old view is deleted, so a failed
        # check leaves the existing view in place. Each answer must be one flag per item (see _skill_flags).
        shapes_planned = [r for r in plan["rects"] if not r.get("pin_figure")] + plan.get("paths", [])
        pairs = sorted({(_ident(r["layer"], "layer"), _ident(r["purpose"], "purpose"))
                        for r in plan["rects"] + plan.get("paths", []) + plan.get("polygons", []) + plan.get("labels", [])})
        if pairs:
            known = _skill_flags(client, f'''let((tf) tf = techGetTechFile(ddGetObj({_q(lib)}))
  mapcar(lambda((p) if(techGetLayerNum(tf car(p)) && techGetPurposeNum(tf cadr(p)) 1 0))
    list({" ".join(f"list({_q(l)} {_q(p)})" for l, p in pairs)})))''', len(pairs), "layer-purpose check")
            unknown = [f"{l}/{p}" for (l, p), ok in zip(pairs, known) if not ok]
            if unknown:
                raise ValueError(f"not in the technology of {lib}: {unknown}")

        vias = plan.get("vias", [])
        if vias:
            names = sorted({_ident(v["def"], "via definition") for v in vias})
            found = _skill_flags(client, f'''let((tf) tf = techGetTechFile(ddGetObj({_q(lib)}))
  mapcar(lambda((n) if(techFindViaDefByName(tf n) 1 0)) list({" ".join(_q(n) for n in names)})))''', len(names), "via check")
            missing = [n for n, ok in zip(names, found) if not ok]
            if missing:
                raise ValueError(f"via definitions not in the technology of {lib}: {missing}")

        instances = plan.get("instances", [])
        if instances:
            masters = sorted({(_ident(i["lib"], "library"), _ident(i["cell"], "cell"), _ident(i["view"], "view")) for i in instances})
            found = _skill_flags(client, "list(" + " ".join(f"if(ddGetObj({_q(l)} {_q(c)} {_q(v)}) 1 0)" for l, c, v in masters) + ")",
                                 len(masters), "master check")
            missing = [f"{l}/{c}/{v}" for (l, c, v), ok in zip(masters, found) if not ok]
            if missing:
                raise ValueError(f"masters not found: {missing}")

        record["stage"] = "replace"
        if _skill(client, f'if(ddGetObj({_q(lib)} {_q(cell)} {_q(view)}) t nil)'):
            if not replace:
                raise FileExistsError(f"refusing to overwrite {lib}/{cell}/{view}")
            import secrets
            backup = f"vdraw_backup_{secrets.token_hex(8)}"
            _copy_layout(client, lib, cell, view, backup)
            record["backup_view"] = backup
            write()  # Recovery identity is durable before any destructive operation.
            backup_readback = read_layout(client, lib, cell, backup)
            (out / "backup-readback.json").write_text(json.dumps(backup_readback, indent=2) + "\n", encoding="utf-8")
            record["cellviews_before_close"] = _prepare_layout_close(client, lib, cell, view)
            replacement_started = True
            stray = _delete_schematic(client, lib, cell, view, record)
            record["replaced"] = True
            if stray:
                record["stray_replies_after_close"] = [repr(s) for s in stray]

        record["stage"] = "create"
        plain_rects = [r for r in plan["rects"] if not r.get("pin_figure")]  # pin figures come with their terminal
        shapes = [f'dbCreateRect(cv list({_q(r["layer"])} {_q(r["purpose"])}) {_box_expr(r["box"])})'
                  for r in plain_rects]
        for p in plan.get("paths", []):
            if p["end"] not in PATH_STYLE:
                raise ValueError(f"path {p['id']}: unsupported end style {p['end']!r}")
            points = " ".join(f"{_num(x)}:{_num(y)}" for x, y in p["points"])
            shapes.append(f'dbCreatePath(cv list({_q(p["layer"])} {_q(p["purpose"])}) list({points}) '
                          f'{_num(p["width"])} {_q(PATH_STYLE[p["end"]])})')
        for v in vias:
            enc = "".join(f' list({_q(key)} list({_num(v["enclosure"][side][0])} {_num(v["enclosure"][side][1])}))'
                          for side, key in (("layer1", "layer1Enc"), ("layer2", "layer2Enc")) if side in (v.get("enclosure") or {}))
            shapes.append(f'dbCreateVia(cv techFindViaDefByName(techGetTechFile(ddGetObj({_q(lib)})) {_q(v["def"])}) '
                          f'{_num(v["xy"][0])}:{_num(v["xy"][1])} "R0" '
                          f'list(list("cutRows" {int(v["rows"])}) list("cutColumns" {int(v["cols"])}){enc}))')
        shapes_planned = shapes_planned + vias
        for i in instances:
            if i.get("array"):  # a mosaic of a fixed cell (e.g. ground tiles)
                a = i["array"]
                shapes.append(f'let((m) m = dbOpenCellViewByType({_q(i["lib"])} {_q(i["cell"])} {_q(i["view"])} nil "r") '
                              f'm && dbCreateSimpleMosaic(cv m {_q(_ident(i["name"], "instance"))} '
                              f'{_num(i["xy"][0])}:{_num(i["xy"][1])} {_q(_ident(i["orientation"], "orientation"))} '
                              f'{int(a["rows"])} {int(a["cols"])} {_num(a["pitch"][1])} {_num(a["pitch"][0])}))')
                continue
            if not i["params"]:  # a fixed cell
                shapes.append(f'dbCreateInstByMasterName(cv {_q(i["lib"])} {_q(i["cell"])} {_q(i["view"])} '
                              f'{_q(_ident(i["name"], "instance"))} {_num(i["xy"][0])}:{_num(i["xy"][1])} '
                              f'{_q(_ident(i["orientation"], "orientation"))})')
                continue
            params = " ".join(f'list({_q(_ident(p["name"], "parameter"))} {_q(_ident(p["type"], "parameter type"))} {_q(p["value"])})'
                              for p in i["params"])
            shapes.append(f'dbCreateParamInstByMasterName(cv {_q(i["lib"])} {_q(i["cell"])} {_q(i["view"])} '
                          f'{_q(_ident(i["name"], "instance"))} {_num(i["xy"][0])}:{_num(i["xy"][1])} '
                          f'{_q(_ident(i["orientation"], "orientation"))} 1 list({params}))')
        shapes_planned = shapes_planned + [{"id": i["name"]} for i in instances]
        for pin in plan.get("pins", []):
            # Pin shape on the pin purpose, its net/terminal/pin, and the port name as text on the label purpose
            # (LVS reads port names from text on the label purpose; see docs/layout-format.md).
            name, layer = _q(_ident(pin["net"], "net")), _q(pin["layer"])
            direction = _q(_ident(pin["direction"], "direction"))
            access = " ".join(_q(side) for side in pin.get("access", []))
            x, y = pin["label"]
            shapes.append(f'''let((fig net term lab p)
  fig = dbCreateRect(cv list({layer} "pin") {_box_expr(pin["box"])})
  net = dbMakeNet(cv {name})
  term = dbCreateTerm(net {name} {direction})
  when(fig && term p = dbCreatePin(net fig))
  when(p && list({access}) p~>accessDir = list({access}))
  lab = dbCreateLabel(cv list({layer} "label") {_num(x)}:{_num(y)} {name} "centerCenter" "R0" "roman" {_num(0.1)})
  fig && term && lab)''')
        shapes_planned = shapes_planned + [{"id": f"pin {p['net']}"} for p in plan.get("pins", [])]
        for q in plan.get("polygons", []):
            points = " ".join(f"{_num(x)}:{_num(y)}" for x, y in q["points"])
            shapes.append(f'dbCreatePolygon(cv list({_q(q["layer"])} {_q(q["purpose"])}) list({points}))')
        for l in plan.get("labels", []):
            shapes.append(f'dbCreateLabel(cv list({_q(l["layer"])} {_q(l["purpose"])}) {_num(l["xy"][0])}:{_num(l["xy"][1])} '
                          f'{_q(l["text"])} {_q(_ident(l["justify"], "justify"))} {_q(_ident(l["orientation"], "orientation"))} '
                          f'{_q(_ident(l["font"], "font"))} {_num(l["height"])})')
        shapes_planned = shapes_planned + [{"id": q["id"]} for q in plan.get("polygons", [])] + \
            [{"id": f"label {l['text']}"} for l in plan.get("labels", [])]
        # Each shape in errset: a refused shape (nil or a SKILL error) is counted, and nothing is saved.
        # One SKILL expression fails to load past a few thousand shapes ("error while loading file"), so the view is
        # opened once and the shapes go in batches; it is saved only when every shape was made.
        created: Any = []
        _skill(client, f'''progn(_vdrawLayoutCv = dbOpenCellViewByType({_q(lib)} {_q(cell)} {_q(view)} "maskLayout" "w")
  unless(_vdrawLayoutCv error("cannot create the layout view")) t)''', timeout=60)
        try:
            for k in range(0, len(shapes), LAYOUT_BATCH):
                part = shapes[k:k + LAYOUT_BATCH]
                made = _skill(client, f'let((cv) cv = _vdrawLayoutCv list({" ".join(f"if(car(errset({s})) 1 0)" for s in part)}))',
                              timeout=120)
                if not isinstance(made, list):
                    created = made
                    break
                created += made
            if isinstance(created, list) and len(created) == len(shapes) and all(str(x) == "1" for x in created):
                _skill(client, "progn(dbSave(_vdrawLayoutCv) t)", timeout=120)
        finally:
            client.execute_skill("progn(when(_vdrawLayoutCv dbClose(_vdrawLayoutCv)) _vdrawLayoutCv = nil t)", timeout=60)
        if created is not None and not isinstance(created, list):
            raise RuntimeError(f"create: expected one flag per shape from Virtuoso, got {created!r}")
        refused = [shapes_planned[i]["id"] for i, ok in enumerate(created or []) if str(ok) != "1"]
        if refused or len(created or []) != len(shapes):
            _delete_schematic(client, lib, cell, view)  # the half-made view is removed, never kept
            raise ValueError(f"Virtuoso refused these shapes: {refused}")
        client.execute_skill(_release_expr(lib, cell, view), timeout=30)

        record["stage"] = "readback"
        readback = read_layout(client, lib, cell, view)
        (out / "readback.json").write_text(json.dumps(readback, indent=2) + "\n", encoding="utf-8")
        from virtuoso_draw.layout import compare
        problems = compare(plan, readback, json.loads(Path(plan["_technology_file"]).read_text())
                           if plan.get("_technology_file") else None)
        if problems:
            record["differences"] = problems
            raise RuntimeError(f"saved layout differs from plan: {problems}")
        record.update(status="built", stage="done", readback=str(out / "readback.json"))
    except Exception as error:
        record.update(status="failed", error=f"{type(error).__name__}: {error}")
        if backup and replacement_started:
            try:
                _delete_schematic(client, lib, cell, view)
                _copy_layout(client, lib, cell, backup, view)
                restored = read_layout(client, lib, cell, view)
                (out / "restored-readback.json").write_text(json.dumps(restored, indent=2) + "\n", encoding="utf-8")
                # OA enumeration order can change when copying; object geometry order is otherwise retained.
                canonical = lambda data: {k: sorted((json.dumps(v, sort_keys=True) for v in values))
                                         if isinstance(values, list) else values for k, values in data.items()}
                if canonical(restored) != canonical(backup_readback):
                    raise RuntimeError("restored layout readback differs from backup")
                record["restored_from_backup"] = True
            except Exception as restore_error:
                record["restore_error"] = f"{type(restore_error).__name__}: {restore_error}"
    record["finished_at_utc"] = datetime.now(UTC).isoformat()
    write()
    return record


def op_build(client: Any, plan_json: str, evidence: str, views: list[str] | None = None,
             replace: bool = False) -> dict[str, Any]:
    from virtuoso_bridge.virtuoso.schematic.ops import schematic_create_inst_by_master_name, schematic_create_pin

    plan = json.loads(Path(plan_json).read_text(encoding="utf-8"))
    lib, cell = _ident(plan["library"], "library"), _ident(plan["cell"], "cell")
    view = _ident(plan.get("view", "schematic"), "view")
    out = Path(evidence)
    out.mkdir(parents=True, exist_ok=False)
    record: dict[str, Any] = {"kind": "virtuoso_draw_build", "backend": "virtuoso-bridge", "target": f"{lib}/{cell}", "view": view,
                              "started_at_utc": datetime.now(UTC).isoformat(), "status": "running", "stage": "preflight"}
    write = lambda: (out / "manifest.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    write()
    try:
        exists = _skill(client, f'if(ddGetObj({_q(lib)} {_q(cell)} {_q(view)}) t nil)')
        if exists and replace:
            _delete_schematic(client, lib, cell, view)
            record["replaced"] = True
        elif exists:
            raise FileExistsError(f"refusing to overwrite {lib}/{cell}/{view}")
        if not _skill(client, f'if(ddGetObj({_q(lib)}) t nil)'):
            raise ValueError(f"library {lib} is not defined in this session")

        record["stage"] = "place"
        commands = []
        for inst in plan["instances"]:
            x, y = inst["placement"]["xy"]
            commands.append(schematic_create_inst_by_master_name(
                _ident(inst["lib"], "lib"), _ident(inst["cell"], "cell"), _ident(inst.get("view", "symbol"), "view"),
                _ident(inst["name"], "instance"), x, y, inst["placement"]["orientation"]))
            if inst.get("params"):
                commands.append(_set_params_expr(inst["name"], inst["params"]))
        warnings = _transaction(client, lib, cell, "w", commands, view=view)

        record["stage"] = "route"
        by_segment: dict[tuple[int, int], list[dict[str, Any]]] = {}
        for label in plan["labels"]:
            by_segment.setdefault((label["wire"], label["segment"]), []).append(label)
        commands = [_segment_expr(a, b, by_segment.get((w, s), []))
                    for w, wire in enumerate(plan["wires"]) for s, (a, b) in enumerate(zip(wire["points"], wire["points"][1:]))]
        for name, port in plan["ports"].items():
            commands.append(schematic_create_pin(_ident(name, "pin"), *port["placement"]["xy"],
                                                 port["placement"]["orientation"], direction=port["direction"]))
        warnings += _transaction(client, lib, cell, "a", commands, view=view)
        record["schcheck_warnings"] = warnings
        if warnings:
            raise RuntimeError(f"schCheck reported {len(warnings)} warning(s): {warnings[:3]}")

        record["stage"] = "verify"
        saved = _readback(client, lib, cell, {i["name"]: list(i.get("params", {})) for i in plan["instances"]}, view)
        problems = []
        for inst in plan["instances"]:
            got = saved["instances"].get(inst["name"])
            if got is None:
                problems.append(f"{inst['name']} missing")
                continue
            if got["xy"] != [float(v) for v in inst["placement"]["xy"]] or got["orientation"] != inst["placement"]["orientation"]:
                problems.append(f"{inst['name']} placed at {got['xy']} {got['orientation']}")
            for terminal, net in inst["terms"].items():
                if saved["terms"].get(inst["name"], {}).get(terminal) != net:
                    problems.append(f"{inst['name']}.{terminal} on {saved['terms'].get(inst['name'], {}).get(terminal)!r}, expected {net!r}")
            for key, value in inst.get("params", {}).items():
                observed = saved["params"].get(inst["name"], {}).get(key, "")
                if not same_value(value, observed):
                    problems.append(f"{inst['name']}.{key} = {observed!r}, expected {value!r}")
        for name, port in plan["ports"].items():
            if saved["pins"].get(name) != port["net"]:
                problems.append(f"pin {name} on {saved['pins'].get(name)!r}, expected {port['net']!r}")
        expected, observed = _grid_steps(plan["wires"]), _grid_steps(saved["wires"])
        record["wire_grid_steps"] = {"declared": len(expected), "saved": len(observed),
                                     "missing": len(expected - observed), "extra": len(observed - expected)}
        if expected != observed:
            problems.append(f"saved wires differ: {len(expected - observed)} missing, {len(observed - expected)} extra grid steps")
        record["saved"] = saved
        if problems:
            raise RuntimeError("saved schematic differs from the plan: " + "; ".join(problems[:6]))

        record["stage"] = "netlist"
        record["netlist"] = export_netlist(client, lib, cell, out / "netlist", views, view)
        if views:
            record["switch_view_list"] = views
        record["status"] = "verified"
        record["stage"] = "done"
    except Exception as error:
        record["status"] = "failed"
        record["error"] = f"{type(error).__name__}: {error}"
        record["traceback"] = traceback.format_exc()[-3000:]
    # Release the cellview the edit transactions opened, so the cell is not left locked for editing.
    released = client.execute_skill(_release_expr(lib, cell, view), timeout=30)
    record["cellview_released"] = not released.errors
    record["finished_at_utc"] = datetime.now(UTC).isoformat()
    write()
    result = {"status": record["status"], "stage": record["stage"], "evidence": str(out)}
    if "error" in record:
        result["error"] = record["error"]
    if "wire_grid_steps" in record:
        result["wire_grid_steps"] = record["wire_grid_steps"]
    return result


# ------------------------------------------------------------------ import

def op_read_schematic(client: Any, lib: str, cell: str, out_json: str, netlist_dir: str,
                      views: list[str] | None = None, view: str = "schematic") -> dict[str, Any]:
    """Read a saved schematic (read-only): parts, terminal nets, changed parameters, wires, labels, pins."""
    lib, cell = _ident(lib, "library"), _ident(cell, "cell")
    expr = f'''let((cv out cdf)
  cv = dbOpenCellViewByType({_q(lib)} {_q(cell)} {_q(view)} "schematic" "r")
  unless(cv error("cannot open the schematic read-only"))
  out = nil
  foreach(inst cv~>instances
    unless(inst~>libName == "basic" && member(inst~>cellName list("ipin" "opin" "iopin"))
      out = cons(list("inst" inst~>name inst~>libName inst~>cellName inst~>viewName inst~>xy inst~>orient) out)
      foreach(it inst~>instTerms out = cons(list("term" inst~>name it~>name if(it~>net it~>net~>name "")) out))
      cdf = cdfGetInstCDF(inst)
      when(cdf foreach(p cdf~>parameters
        when(p~>value != p~>defValue && stringp(p~>value) && p~>paramType != "button"
          out = cons(list("param" inst~>name p~>name p~>value) out))))))
  foreach(term cv~>terminals
    foreach(pin term~>pins
      when(pin~>fig && pin~>fig~>objType == "inst"
        out = cons(list("pin" term~>name term~>direction pin~>fig~>cellName pin~>fig~>xy pin~>fig~>orient) out))))
  foreach(s cv~>shapes
    when(s~>objType == "line" && s~>net out = cons(list("wire" s~>net~>name s~>points) out))
    when(s~>objType == "label" && s~>net out = cons(list("label" s~>net~>name s~>theLabel s~>xy) out)))
  dbClose(cv)
  reverse(out))'''
    data: dict[str, Any] = {"library": lib, "cell": cell, "instances": {}, "params": {}, "pins": [], "wires": [], "labels": []}
    for row in _skill(client, expr, timeout=120):
        kind = row[0]
        if kind == "inst":
            data["instances"][str(row[1])] = {"lib": str(row[2]), "cell": str(row[3]), "view": str(row[4]),
                                              "xy": _pt(row[5]), "orientation": str(row[6]), "terms": {}}
        elif kind == "term":
            if row[3]:
                data["instances"][str(row[1])]["terms"][str(row[2])] = str(row[3])
        elif kind == "param":
            data["params"].setdefault(str(row[1]), {})[str(row[2])] = str(row[3])
        elif kind == "pin":
            data["pins"].append({"name": str(row[1]), "direction": str(row[2]), "cell": str(row[3]),
                                 "xy": _pt(row[4]), "orientation": str(row[5])})
        elif kind == "wire":
            data["wires"].append({"net": str(row[1]), "points": [_pt(p) for p in row[2]]})
        elif kind == "label":
            data["labels"].append({"net": str(row[1]), "text": str(row[2]), "xy": _pt(row[3])})
    try:
        data["netlist"] = export_netlist(client, lib, cell, Path(netlist_dir), views, view=view)
    except Exception as error:  # the import still works without the reference netlist
        data["netlist_error"] = f"{type(error).__name__}: {error}"
    Path(out_json).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return {"status": "complete", "instances": len(data["instances"]), "wires": len(data["wires"]),
            "labels": len(data["labels"]), "pins": len(data["pins"]), "netlist": data.get("netlist"),
            **({"netlist_error": data["netlist_error"]} if "netlist_error" in data else {})}


# ------------------------------------------------------------------ simulation

def op_simulate(client: Any, lib: str, cell: str, models_json: str, results: str,
                views: list[str] | None = None) -> dict[str, Any]:
    """DC operating point through OCEAN on the saved schematic: the schematic is usable if this runs."""
    settings = json.loads(models_json)
    if isinstance(settings, list):  # older form: the model files alone
        settings = {"models": settings}
    models, variables = settings.get("models", []), settings.get("variables", {})
    files = " ".join(f"list({_q(m['file'])} {_q(m.get('section', ''))})" for m in models)
    Path(results).mkdir(parents=True, exist_ok=True)
    setup = ["simulator('spectre)", f'design({_q(lib)} {_q(cell)} "schematic")', f"resultsDir({_q(results)})",
             f"modelFile({files})", "analysis('dc ?saveOppoint t)"]
    if views:
        setup.insert(2, _view_option(views))
    setup += [f"desVar({_q(_ident(name, 'variable'))} {_q(str(value))})" for name, value in variables.items()]
    for expr in setup:
        r = client.execute_skill(expr, timeout=60)
        if r.errors:
            raise RuntimeError(f"simulation setup failed at {expr[:40]}: {r.errors[0]}")
    run = client.execute_skill("run()", timeout=600)
    if run.errors or not str(run.output or "").strip().strip('"'):
        raise RuntimeError(f"simulation did not run: {(run.errors or ['no results'])[0]}")
    net_query = (f'let((cv) cv = dbOpenCellViewByType({_q(lib)} {_q(cell)} "schematic" "schematic" "r") '
                 'mapcar(lambda((n) n~>name) setof(n cv~>nets !n~>isGlobal && !rexMatchp("^net[0-9]+$" n~>name))))')
    voltages: dict[str, Any] = {}
    for net in _skill(client, net_query) or []:
        value = client.execute_skill(f'VDC({_q("/" + str(net))})', timeout=30)
        text = str(value.output or "").strip()
        try:
            voltages[str(net)] = float(text)
        except ValueError:
            voltages[str(net)] = text
    # A net Spectre did not store (e.g. held at 0 V by a source and merged with ground) is not an error.
    unsaved = sorted(n for n, v in voltages.items() if not isinstance(v, float))
    voltages = {n: v for n, v in voltages.items() if isinstance(v, float)}
    log = next(Path(results).rglob("spectre.out"), None)
    text = log.read_text(errors="replace") if log else ""
    summary = re.search(r"spectre completes with (\d+) errors?", text)
    messages = list(dict.fromkeys(m.strip() for m in re.findall(r"ERROR \([A-Z]+-\d+\):(.*)", text)))[:3]
    errors = int(summary.group(1)) if summary else None
    result = {"status": "complete" if errors == 0 and voltages else "failed", "analysis": "dc operating point",
              "results": results, "spectre_errors": errors, "node_voltages": voltages}
    if unsaved:
        result["nets_not_saved"] = unsaved
    if result["status"] != "complete":
        result["error"] = "Spectre did not complete without errors" if errors != 0 else "no node voltages were saved"
        if messages:
            result["spectre_messages"] = messages
        if "has been used but no value has been assigned" in text or "Unknown parameter" in text:
            result["hint"] = ("the schematic or the PDK models use variables without values; give them with "
                              "vdraw sim --var NAME=VALUE, or [simulation] variables in vdraw.toml")
    return result


# ------------------------------------------------------------------ image

def op_capture(client: Any, lib: str, cell: str, png: str, keep_open: bool, view: str = "schematic") -> dict[str, Any]:
    window = lambda n: f"let((w) foreach(x hiGetWindowList() when(x~>windowNum=={int(n)} w=x)) w)"
    existing = _skill(client, f'let((n) foreach(w hiGetWindowList() when(w~>cellView && w~>cellView~>libName == {_q(lib)} '
                              f'&& w~>cellView~>cellName == {_q(cell)} && w~>cellView~>viewName == {_q(view)} '
                              f'n = w~>windowNum)) n)')
    opened = existing is None or not str(existing).strip().isdigit()
    if opened:
        # Open in the mode the cellview already has in memory, read-only when it has none. A different mode (or
        # geChangeEditMode) makes Virtuoso raise its modal "Change Edit Mode" dialog, which blocks the session until
        # someone clicks it; an edit-mode window left behind also triggers that dialog for every later read-only
        # open (other sessions, scripts). The user makes a window editable themselves when they want to edit.
        held = _skill(client, f'let((m) foreach(cv dbGetOpenCellViews() when(cv~>libName == {_q(lib)} '
                              f'&& cv~>cellName == {_q(cell)} && cv~>viewName == {_q(view)} m = cv~>mode)) m)')
        mode = "a" if str(held or "").strip('"') in ("a", "w") else "r"
        existing = _skill(client, f'geOpen(?lib {_q(lib)} ?cell {_q(cell)} ?view {_q(_ident(view, "view"))} '
                                  f'?mode {_q(mode)})~>windowNum')
    if not str(existing).strip().isdigit():
        raise RuntimeError(f"cannot open {lib}/{cell}/{view} (got {existing!r})")
    number = int(str(existing).strip())
    keep_open = keep_open or not opened  # never close a window the user already had (its mode is left as it is)
    try:
        # Virtuoso's own "fit": schZoomFit in a schematic; in a layout, what its f key runs.
        layout = _skill(client, f'{window(number)}~>cellView~>cellViewType') == "maskLayout"
        fit = f"hiZoomAbsoluteScale({window(number)} 0.9)" if layout else "schZoomFit(1.0 0.9)"
        for expr in (f"hiResizeWindow({window(number)} list(0:0 1800:1100))", "hiRedraw()",
                     f"hiSetCurrentWindow({window(number)})", fit, "hiRedraw()"):
            _skill(client, expr, timeout=30)
        target = Path(png).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        # Virtuoso on this machine can write the file directly. (The Bridge's screenshot helper does not create
        # its own folder in local mode.) For a remote session, fall back to the helper, which downloads the file.
        saved = client.execute_skill(f"hiWindowSaveImage(?target {window(number)} ?path {_q(str(target))} "
                                     f'?format "png" ?toplevel t)', timeout=60)
        if saved.errors or not target.is_file():
            shot = client.screenshot(target, target=number, timeout=60)
            if shot.errors or not target.is_file():
                raise RuntimeError(f"image not saved: {(shot.errors or ['no file'])[0]}")
    finally:
        if not keep_open:
            client.execute_skill(f"hiCloseWindow({window(number)})", timeout=30)
    return {"status": "complete", "image": str(png), "window": number, "left_open": keep_open}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--env-file", required=True)
    parser.add_argument("--profile", required=True)
    parser.add_argument("operation", choices=["probe", "export-symbols", "export-variant", "create-library", "build", "capture",
                                              "generate-symbol", "windows", "close-window", "release", "simulate", "read-schematic", "create-symbol",
                                              "copy-cdf", "build-layout", "read-layout", "layout-tech"])
    parser.add_argument("args", nargs="*")
    parser.add_argument("--keep-open", action="store_true")
    parser.add_argument("--view", default="schematic", help="capture: the schematic view to open")
    parser.add_argument("--switch-view-list", help="JSON list of views for the netlister")
    parser.add_argument("--replace", action="store_true", help="build: replace the target's existing schematic; create-symbol: replace its symbol")
    args = parser.parse_args()
    try:
        client = connect(args.env_file, args.profile)
        a = args.args
        views = json.loads(args.switch_view_list) if args.switch_view_list else None
        if args.operation == "probe":
            result = {"status": "complete", "probe": "3"}
        elif args.operation == "export-symbols":
            result = op_export_symbols(client, a[0], a[1])
        elif args.operation == "export-variant":
            result = op_export_variant(client, a[0], a[1], a[2], a[3])
        elif args.operation == "create-library":
            result = op_create_library(client, a[0], a[1], a[2])
        elif args.operation == "build":
            result = op_build(client, a[0], a[1], views, args.replace)
        elif args.operation == "windows":
            rows = _skill(client, 'mapcar(lambda((w) list(w~>windowNum when(w~>cellView list(w~>cellView~>libName '
                                  'w~>cellView~>cellName w~>cellView~>mode)))) hiGetWindowList())')
            result = {"status": "complete", "windows": rows}
        elif args.operation == "build-layout":
            result = op_build_layout(client, a[0], a[1], args.replace)
        elif args.operation == "read-layout":
            readback = read_layout(client, a[0], a[1], a[2])
            Path(a[3]).write_text(json.dumps(readback, indent=2) + "\n", encoding="utf-8")
            result = {"status": "complete", "readback": a[3]}
        elif args.operation == "layout-tech":
            Path(a[1]).parent.mkdir(parents=True, exist_ok=True)
            Path(a[1]).write_text(json.dumps(layout_tech(client, a[0]), indent=2) + "\n", encoding="utf-8")
            result = {"status": "complete", "tech": a[1]}
        elif args.operation == "create-symbol":
            result = op_create_symbol(client, a[0], a[1], a[2], args.replace)
        elif args.operation == "copy-cdf":
            result = op_copy_cdf(client, a[0], a[1], a[2], a[3], a[4])
        elif args.operation == "read-schematic":
            result = op_read_schematic(client, a[0], a[1], a[2], a[3], views, view=args.view)
        elif args.operation == "simulate":
            result = op_simulate(client, a[0], a[1], a[2], a[3], views)
        elif args.operation == "release":
            windows = _skill(client, f'setof(n mapcar(lambda((w) when(w~>cellView && w~>cellView~>libName == {_q(a[0])} '
                                     f'&& w~>cellView~>cellName == {_q(a[1])} w~>windowNum)) hiGetWindowList()) n)')
            for n in windows or []:
                client.execute_skill(f"let((w) foreach(x hiGetWindowList() when(x~>windowNum=={int(n)} w=x)) "
                                     f"when(w hiCloseWindow(w)))", timeout=30)
            client.execute_skill(_release_expr(a[0], a[1]), timeout=30)
            result = {"status": "complete", "closed_windows": windows or []}
        elif args.operation == "close-window":
            closed = _skill(client, f"let((w) foreach(x hiGetWindowList() when(x~>windowNum=={int(a[0])} w=x)) "
                                    f"if(w hiCloseWindow(w) nil))")
            result = {"status": "complete", "closed": bool(closed)}
        elif args.operation == "capture":
            result = op_capture(client, a[0], a[1], a[2], args.keep_open, args.view)
        else:
            result = op_generate_symbol(client, a[0], a[1])
    except Exception as error:
        result = {"status": "failed", "error": f"{type(error).__name__}: {error}"}
    print(json.dumps(result))
    return 0 if result.get("status") in ("complete", "created", "verified", "built") else 1


if __name__ == "__main__":
    raise SystemExit(main())
