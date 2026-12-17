"""Device maps: which symbol draws each SPICE device, and how its nodes map to terminals.

Generic parts (res, cap, ind, vdc, idc and the gnd symbol) are built in and drawn
from analogLib, or from the library named by `[project] generic_library`. PDK
devices come from the project's vdraw.toml, one table per SPICE model name, for
example:

    [devices.nch]
    master = "MYPDK/nch"             # lib/cell of the symbol
    kind = "mos"                     # mos | bjt | resistor | capacitor | ...
    terminals = ["d", "g", "s", "b"] # symbol terminal for each SPICE node, in node order

    [devices.npn]
    master = "MYPDK/npn"
    kind = "bjt"
    terminals = ["c", "b", "e", "sub"]

    [devices.other_nmos]               # another PDK's model name, drawn with this PDK's device
    master = "MYPDK/nch"
    kind = "mos"
    terminals = ["d", "g", "s", "b"]
    parameters = { mult = "m" }        # netlist parameter -> CDF parameter
    units = { w = "u", l = "u" }       # unit added to bare numbers (w=24 -> 24u)

    [devices.three_pin_npn]            # a 3-node netlist BJT on a device with a substrate pin
    master = "MYPDK/npn"
    kind = "bjt"
    terminals = ["c", "b", "e", "sub"]
    ties = { sub = "gnd!" }            # net for terminals the netlist leaves out

`spectre_model` (default: the cell name) is the master name in Virtuoso's
exported Spectre netlist, used when grading a build.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
import tomllib
from typing import Any


@dataclass(frozen=True)
class DeviceSpec:
    model: str           # SPICE model name (or the element kind for generic parts)
    lib: str
    cell: str
    kind: str
    terminals: tuple[str, ...]
    parameter: str = ""  # CDF parameter that takes the SPICE value (generic parts)
    spectre_model: str = ""
    rename: tuple[tuple[str, str], ...] = ()  # netlist parameter name -> CDF parameter name
    units: tuple[tuple[str, str], ...] = ()   # CDF parameter -> unit suffix added to bare numbers
    ties: tuple[tuple[str, str], ...] = ()    # terminal -> net, for terminals the netlist does not give

    def cdf_params(self, params: dict[str, str]) -> dict[str, str]:
        """Netlist parameters as the symbol's CDF expects them (renamed, with units on bare numbers)."""
        rename, units = dict(self.rename), dict(self.units)
        out = {}
        for key, value in params.items():
            name = rename.get(key, key)
            if name in units:
                try:
                    float(value)
                    value = value + units[name]
                except ValueError:
                    pass
            out[name] = value
        return out

    @property
    def master(self) -> str:
        return f"{self.lib}/{self.cell}"


GENERIC: dict[str, DeviceSpec] = {
    "resistor": DeviceSpec("resistor", "analogLib", "res", "resistor", ("PLUS", "MINUS"), "r", "resistor"),
    "capacitor": DeviceSpec("capacitor", "analogLib", "cap", "capacitor", ("PLUS", "MINUS"), "c", "capacitor"),
    "inductor": DeviceSpec("inductor", "analogLib", "ind", "inductor", ("PLUS", "MINUS"), "l", "inductor"),
    "vsource": DeviceSpec("vsource", "analogLib", "vdc", "vsource", ("PLUS", "MINUS"), "vdc", "vsource"),
    "isource": DeviceSpec("isource", "analogLib", "idc", "isource", ("PLUS", "MINUS"), "idc", "isource"),
    "diode": DeviceSpec("diode", "analogLib", "diode", "diode", ("PLUS", "MINUS"), "model", "diode"),
    "vcvs": DeviceSpec("vcvs", "analogLib", "vcvs", "vcvs", ("PLUS", "MINUS", "NC+", "NC-"), "egain", "vcvs"),
    "vccs": DeviceSpec("vccs", "analogLib", "vccs", "vccs", ("PLUS", "MINUS", "NC+", "NC-"), "ggain", "vccs"),
    "cccs": DeviceSpec("cccs", "analogLib", "cccs", "cccs", ("PLUS", "MINUS"), "fgain", "cccs"),
    "ccvs": DeviceSpec("ccvs", "analogLib", "ccvs", "ccvs", ("PLUS", "MINUS"), "hgain", "ccvs"),
    "switch": DeviceSpec("switch", "analogLib", "switch", "switch", ("N+", "N-", "NC+", "NC-"), "", "relay"),
}
# Other analogLib masters that draw the same generic kinds.
GENERIC_ALIASES = {"analogLib/vsource": "vsource", "analogLib/isource": "isource"}


@dataclass
class DeviceMap:
    models: dict[str, DeviceSpec] = field(default_factory=dict)
    generic_library: str = "analogLib"

    @classmethod
    def from_config(cls, data: dict[str, Any]) -> "DeviceMap":
        generic_library = data.get("project", {}).get("generic_library", "analogLib")
        models = {}
        for model, entry in data.get("devices", {}).items():
            lib, _, cell = entry["master"].partition("/")
            if not lib or not cell:
                raise ValueError(f"devices.{model}.master must be LIB/CELL, got {entry['master']!r}")
            models[model] = DeviceSpec(model, lib, cell, entry["kind"], tuple(entry["terminals"]),
                                       entry.get("parameter", ""), entry.get("spectre_model", cell),
                                       tuple(entry.get("parameters", {}).items()), tuple(entry.get("units", {}).items()),
                                       tuple(entry.get("ties", {}).items()))
        return cls(models, generic_library)

    @classmethod
    def from_file(cls, path: Path | None) -> "DeviceMap":
        if path is None:
            return cls()
        return cls.from_config(tomllib.loads(path.read_text(encoding="utf-8")))

    def for_model(self, model: str) -> DeviceSpec | None:
        return self.models.get(model)

    def generic(self, kind: str) -> DeviceSpec | None:
        """The built-in part for a generic SPICE element kind, drawn from the generic library."""
        spec = GENERIC.get(kind)
        return replace(spec, lib=self.generic_library) if spec else None

    @property
    def ground(self) -> str:
        return f"{self.generic_library}/gnd"

    def generic_symbol_keys(self) -> set[str]:
        return {f"{self.generic(k).master}/symbol" for k in GENERIC} | {f"{self.ground}/symbol"}

    def masters(self) -> dict[str, dict[str, Any]]:
        """lib/cell -> {kind, model, terminals} for reading a drawing as devices."""
        table: dict[str, dict[str, Any]] = {self.ground: {"kind": "ground", "terminals": ["gnd!"]}}
        for kind in GENERIC:
            spec = self.generic(kind)
            table[spec.master] = {"kind": spec.kind, "terminals": list(spec.terminals)}
        for master, kind in GENERIC_ALIASES.items():
            table[master] = {"kind": kind, "terminals": ["PLUS", "MINUS"]}
        for spec in self.models.values():
            table[spec.master] = {"kind": spec.kind, "model": spec.master, "terminals": list(spec.terminals)}
        return table

    def classify(self, devices: list[Any]) -> list[Any]:
        """Give netlist devices with a mapped model their mapped kind (e.g. a 3-terminal PDK resistor)."""
        for device in devices:
            spec = self.models.get(device.model) if device.model else None
            if spec:
                device.kind = spec.kind
                device.model = spec.master  # identity is the PDK device: several model names may draw it
                # Terminals the netlist leaves out (e.g. a 3-node BJT on a device with a substrate pin) take their tie.
                ties = dict(spec.ties)
                for terminal in spec.terminals[len(device.nodes):]:
                    if terminal in ties:
                        device.nodes = [*device.nodes, "gnd!" if ties[terminal] in ("0", "gnd", "gnd!") else ties[terminal]]
        return devices

    def spectre_kinds(self) -> tuple[set[str], set[str], dict[str, str]]:
        """Master names in an exported Spectre netlist: MOS set, BJT set, and name -> model."""
        mos = {s.spectre_model for s in self.models.values() if s.kind == "mos"}
        bjt = {s.spectre_model for s in self.models.values() if s.kind == "bjt"}
        rename = {s.spectre_model: s.model for s in self.models.values()}  # Spectre master -> a model name
        return mos, bjt, rename
