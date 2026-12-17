"""Read a structural SPICE or Spectre netlist into devices for drawing and grading.

Supported SPICE cards: R C L V I (two terminals), M (d g s b model), Q (c b e
[s] model), X (nodes... subckt), D (a k model), E/G (out+ out- in+ in- gain),
F/H (out+ out- controlling-source gain), S (n+ n- nc+ nc- model). `.subckt`
bodies are read one at a time; `.param` names are substituted. Spectre
instance lines `name (nodes) master params` are read from Virtuoso-exported
netlists. Node 0 and gnd! are ground.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

GROUND = "gnd!"


@dataclass
class Device:
    name: str
    kind: str          # resistor capacitor inductor vsource isource mos bjt subckt diode vcvs vccs cccs ccvs switch
    nodes: list[str]
    model: str = ""
    params: dict[str, str] = field(default_factory=dict)
    pins: list[str] | None = None  # terminal names in node order, when known (subcircuit instances)


def _node(name: str) -> str:
    return GROUND if name in ("0", "gnd", "gnd!", "GND!") else name


def _logical_lines(text: str) -> list[str]:
    lines: list[str] = []
    for raw in text.splitlines():
        line = raw.split(";")[0].rstrip()
        stripped = line.strip()
        if not stripped or stripped.startswith(("*", "//")):
            continue
        if stripped.startswith("+") and lines:
            lines[-1] += " " + stripped[1:].strip()
        elif lines and lines[-1].endswith("\\"):
            lines[-1] = lines[-1][:-1] + " " + stripped
        else:
            lines.append(stripped)
    return lines


def _params(tokens: list[str]) -> dict[str, str]:
    out = {}
    for token in tokens:
        if "=" in token:
            key, value = token.split("=", 1)
            out[key.lower()] = value
    return out


def _resolve(value: str, params: dict[str, str]) -> str:
    """Substitute `.param` names written as {NAME} or 'NAME'; other expressions are kept as written."""
    bare = value.strip("{}'")
    return params.get(bare.lower(), value) if bare != value else value


def _structure(text: str) -> tuple[list[str], dict[str, tuple[list[str], list[str]]], dict[str, str]]:
    """Split a netlist into top-level cards, subcircuits (ports, cards) and global parameters."""
    top: list[str] = []
    subckts: dict[str, tuple[list[str], list[str]]] = {}
    params: dict[str, str] = {}
    current: str | None = None
    for line in _logical_lines(text):
        lower = line.lower()
        if lower.startswith(".subckt"):
            words = line.split()
            ports = [w for w in words[2:] if "=" not in w and w.lower() != "params:"]
            current = words[1]
            subckts[current] = (ports, [])
            continue
        if lower.startswith(".ends"):
            current = None
            continue
        if lower.startswith(".param") and current is None:
            params.update({k.lower(): v for k, v in _params(line.split()[1:]).items()})
            continue
        if lower.startswith(".end") and current is None:
            break
        if line.startswith("."):
            if current is not None and lower.startswith(".param"):
                subckts[current][1].append(line)
            continue
        (subckts[current][1] if current is not None else top).append(line)
    return top, subckts, params


def subcircuits(text: str) -> dict[str, list[str]]:
    """Subcircuit name -> its ports in order."""
    return {name: ports for name, (ports, _) in _structure(text)[1].items()}


def parse_spice(text: str, subckt: str | None = None) -> list[Device]:
    """Devices of the top level, or of one named subcircuit's body."""
    top, subckts, params = _structure(text)
    if subckt is not None:
        if subckt not in subckts:
            raise ValueError(f"no .subckt {subckt} in the netlist (have: {', '.join(subckts) or 'none'})")
        cards = subckts[subckt][1]
    else:
        cards = top
    local = dict(params)
    devices = []
    for line in cards:
        if line.lower().startswith(".param"):
            local.update({k.lower(): _resolve(v, local) for k, v in _params(line.split()[1:]).items()})
            continue
        tokens = [_resolve(t, local) if "=" not in t else t.split("=", 1)[0] + "=" + _resolve(t.split("=", 1)[1], local)
                  for t in line.split()]
        name, letter = tokens[0], tokens[0][0].upper()
        plain = [t for t in tokens[1:] if "=" not in t]
        if letter in "RCL":
            kind = {"R": "resistor", "C": "capacitor", "L": "inductor"}[letter]
            value = tokens[3] if len(tokens) > 3 and "=" not in tokens[3] else ""
            devices.append(Device(name, kind, [_node(t) for t in tokens[1:3]], params={"value": value} if value else {}))
        elif letter in "VI":
            rest = [t for t in tokens[3:] if "=" not in t and t.lower() not in ("dc", "ac")]
            devices.append(Device(name, "vsource" if letter == "V" else "isource", [_node(t) for t in tokens[1:3]],
                                  params={"dc": rest[0]} if rest else {}))
        elif letter == "M":
            devices.append(Device(name, "mos", [_node(t) for t in tokens[1:5]], tokens[5], _params(tokens[6:])))
        elif letter == "Q":
            nodes, model = plain[:-1], plain[-1]
            devices.append(Device(name, "bjt", [_node(t) for t in nodes], model, _params(tokens[1:])))
        elif letter == "X":
            ports = subckts[plain[-1]][0] if plain[-1] in subckts else None
            devices.append(Device(name, "subckt", [_node(t) for t in plain[:-1]], plain[-1], _params(tokens[1:]), ports))
        elif letter == "D":
            devices.append(Device(name, "diode", [_node(t) for t in plain[:2]], plain[2], _params(tokens[1:])))
        elif letter in "EG":  # voltage-controlled: out+ out- in+ in- gain
            kind = "vcvs" if letter == "E" else "vccs"
            devices.append(Device(name, kind, [_node(t) for t in plain[:4]], params={"value": plain[4]} if len(plain) > 4 else {}))
        elif letter in "FH":  # current-controlled: out+ out- controlling-source gain
            kind = "cccs" if letter == "F" else "ccvs"
            devices.append(Device(name, kind, [_node(t) for t in plain[:2]],
                                  params={"vref": plain[2], **({"value": plain[3]} if len(plain) > 3 else {})}))
        elif letter == "S":  # voltage-controlled switch: n+ n- nc+ nc- model
            # A switch's .model is behavioural (thresholds); a generic switch symbol has no model, so it is
            # not part of the device's identity.
            devices.append(Device(name, "switch", [_node(t) for t in plain[:4]], "",
                                  {"model": plain[4]} if len(plain) > 4 else {}))
        else:
            raise ValueError(f"unsupported SPICE card: {line}")
    return devices


_SPECTRE_KINDS = {"resistor": "resistor", "capacitor": "capacitor", "inductor": "inductor",
                  "vsource": "vsource", "isource": "isource", "vcvs": "vcvs", "vccs": "vccs",
                  "cccs": "cccs", "ccvs": "ccvs", "relay": "switch"}
_SPECTRE_LINE = re.compile(r"^(\S+)\s+\(([^)]*)\)\s+(\S+)(.*)$")


def parse_spectre(text: str, mos_models: set[str], bjt_models: set[str], subckt: str | None = None) -> list[Device]:
    """Read instance lines of a Virtuoso-exported Spectre netlist: the top level, or one named subckt body.

    An instance of a subckt defined in the netlist carries that subckt's port names, so it is
    graded pin by pin like a drawn instance.
    """
    devices = []
    stack: list[str] = []
    ports = {w[1]: [p.strip("()") for p in w[2:] if p.strip("()")]
             for w in (line.split() for line in _logical_lines(text)) if w[0] == "subckt" and len(w) > 1}
    for line in _logical_lines(text):
        words = line.split()
        if words[0] in ("subckt", "inline"):
            stack.append(words[2] if words[0] == "inline" and len(words) > 2 else words[1])
            continue
        if words[0] == "ends":
            stack.pop()
            continue
        match = _SPECTRE_LINE.match(line)
        inside = stack == [subckt] if subckt else not stack
        if not match or not inside:
            continue
        name, nodes, master, rest = match.groups()
        nodes = [_node(n) for n in nodes.split()]
        params = _params(rest.split())
        if master in _SPECTRE_KINDS:
            kind, master = _SPECTRE_KINDS[master], ""  # generic parts carry no model
        elif master in mos_models:
            kind = "mos"
        elif master in bjt_models:
            kind = "bjt"
        else:
            kind = "subckt"
        pins = ports.get(master) if kind == "subckt" and len(ports.get(master, [])) == len(nodes) else None
        devices.append(Device(name, kind, nodes, master, params, pins))
    return devices


def devices_from_canvas(circuit: dict[str, Any], terminals: dict[str, dict[str, str]],
                        masters: dict[str, dict[str, Any]]) -> list[Device]:
    """Turn a drawing (derived terminal nets) into devices, using the master map."""
    devices = []
    for inst in circuit["instances"]:
        key = f"{inst['lib']}/{inst['cell']}"
        if masters.get(key, {}).get("kind") == "ground" or key == "analogLib/gnd":
            continue
        spec = masters.get(key) or {"kind": "subckt", "model": inst["cell"], "terminals": sorted(terminals.get(inst["name"], {})),
                                    "pins": sorted(terminals.get(inst["name"], {}))}
        nets = terminals.get(inst["name"], {})
        devices.append(Device(inst["name"], spec["kind"], [_node(nets.get(t, f"?{inst['name']}.{t}")) for t in spec["terminals"]],
                              spec.get("model", "") or (inst.get("params", {}).get("model", "") if spec["kind"] == "diode" else ""),
                              dict(inst.get("params", {})), spec.get("pins")))
    return devices
