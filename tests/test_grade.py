from __future__ import annotations

from virtuoso_draw.devices import DeviceMap
from virtuoso_draw.from_spice import scaffold
from virtuoso_draw.grade import grade
from virtuoso_draw.spice import parse_spectre, parse_spice

MOS_MODELS, BJT_MODELS = {"nfet", "pfet"}, {"npnx"}

CS = """* common source
VDD vdd 0 1.2
VIN in 0 0.6
RD vdd out 10k
M1 out in 0 0 nfet
CL out 0 1p
.end
"""


def verdict(text: str) -> str:
    return grade(parse_spice(text), parse_spice(CS))["verdict"]


def test_identical_and_renamed_nets_match() -> None:
    assert verdict(CS) == "match"
    assert verdict(CS.replace("out", "drain").replace("in ", "gate ").replace("vdd", "supply")) == "match"


def test_interchangeable_ends_match() -> None:
    assert verdict(CS.replace("M1 out in 0 0", "M1 0 in out 0")) == "match"      # drain/source swap
    assert verdict(CS.replace("RD vdd out", "RD out vdd")) == "match"           # resistor ends


def test_real_changes_mismatch() -> None:
    assert verdict(CS.replace("VIN in 0", "VIN 0 in")) == "mismatch"            # source polarity
    assert verdict(CS.replace("M1 out in 0 0", "M1 out vdd 0 0")) == "mismatch"  # gate rewired
    result = grade(parse_spice(CS.replace("CL out 0 1p\n", "")), parse_spice(CS))
    assert result["verdict"] == "mismatch" and result["device_kinds_missing"] == {"capacitor": 1}


def test_spectre_instances_and_subcircuits_are_read() -> None:
    text = """simulator lang=spectre
subckt ota vdd vout
M9 (vout vdd vdd vdd) pfet w=1u
ends ota
M1 (out in 0 0) nfet w=360n l=120n \\
    nf=1
RD (vdd out) resistor r=10K
I0 (vdd out) ota
"""
    devices = parse_spectre(text, MOS_MODELS, BJT_MODELS)
    assert [(d.name, d.kind, d.nodes) for d in devices] == [
        ("M1", "mos", ["out", "in", "gnd!", "gnd!"]), ("RD", "resistor", ["vdd", "out"]), ("I0", "subckt", ["vdd", "out"])]
    assert devices[2].pins == ["vdd", "vout"]


def test_spectre_subcircuit_pins_grade_against_a_spice_reference() -> None:
    reference = parse_spice(".subckt cell B C E\n.ends\nX1 a a e cell\n.end\n")    # B and C tied
    exported = parse_spectre("subckt cell B C E\nends cell\nI1 (a a e) cell\n", MOS_MODELS, BJT_MODELS)
    rewired = parse_spectre("subckt cell B C E\nends cell\nI1 (a e e) cell\n", MOS_MODELS, BJT_MODELS)  # C and E tied
    assert grade(exported, reference)["verdict"] == "match"
    assert grade(rewired, reference)["verdict"] == "mismatch"


def test_primitive_without_subckt_definition_takes_the_reference_port_order() -> None:
    reference = parse_spice(".subckt line a1 b1 s\n.ends\nX1 in out 0 line\n.end\n")
    assert grade(parse_spectre("T1 (in out 0) line\n", MOS_MODELS, BJT_MODELS), reference)["verdict"] == "match"
    assert grade(parse_spectre("T1 (0 out in) line\n", MOS_MODELS, BJT_MODELS), reference)["verdict"] == "mismatch"


def test_device_map_drives_scaffold_for_another_pdk() -> None:
    """The same SPICE netlist maps to a different PDK by configuration alone (here the substrate pin is sx)."""
    other_pdk = DeviceMap.from_config({"devices": {"npnx": {
        "master": "OTHERPDK/npn", "kind": "bjt", "terminals": ["c", "b", "e", "sx"]}}})
    netlist = "VCC vcc 0 2.5\nRC vcc out 2k\nQ1 out in e 0 npnx\nRE e 0 200\n.end\n"
    _, actions = scaffold(netlist, "L", "C", other_pdk)
    q1 = next(a for a in actions if a["name"] == "Q1")
    assert (q1["lib"], q1["cell"], q1["terms"]) == ("OTHERPDK", "npn", {"c": "out", "b": "in", "e": "e", "sx": "gnd!"})
    assert other_pdk.masters()["OTHERPDK/npn"]["terminals"] == ["c", "b", "e", "sx"]
    try:
        scaffold(netlist, "L", "C", DeviceMap())
    except ValueError as error:
        assert "[devices.npnx]" in str(error)
    else:
        raise AssertionError("an unmapped model must be refused")


HIER = """* hierarchy, parameters and the newer element cards
.param RB=4.7k
.subckt cell IN OUT VSS
RIN IN mid {RB}
DCL mid OUT DMOD
.ends cell
.subckt ctrl IN OUT VSS
VS sense VSS 0
E1 a VSS IN VSS 2
F1 b VSS VS 1.5
S1 a OUT IN VSS SWM
RA a sense 1k
RB2 b sense 2k
.ends ctrl
X1 in out 0 cell
.end
"""


def test_subcircuits_are_read_one_at_a_time_with_parameters() -> None:
    from virtuoso_draw.spice import subcircuits

    assert subcircuits(HIER) == {"cell": ["IN", "OUT", "VSS"], "ctrl": ["IN", "OUT", "VSS"]}
    assert [(d.name, d.kind) for d in parse_spice(HIER)] == [("X1", "subckt")]
    cell = parse_spice(HIER, "cell")
    assert cell[0].params == {"value": "4.7k"} and (cell[1].kind, cell[1].model) == ("diode", "DMOD")
    kinds = {d.name: d.kind for d in parse_spice(HIER, "ctrl")}
    assert kinds == {"VS": "vsource", "E1": "vcvs", "F1": "cccs", "S1": "switch", "RA": "resistor", "RB2": "resistor"}


def test_current_controlled_source_must_sense_the_right_source() -> None:
    ref = parse_spice(HIER, "ctrl")
    assert grade(parse_spice(HIER, "ctrl"), ref)["verdict"] == "match"
    extra = "VS sense VSS 0\nVX other VSS 0\nRX other OUT 5k"
    wrong = parse_spice(HIER.replace("F1 b VSS VS 1.5", "F1 b VSS VX 1.5").replace("VS sense VSS 0", extra), "ctrl")
    ref2 = parse_spice(HIER.replace("VS sense VSS 0", extra), "ctrl")
    assert grade(parse_spice(HIER.replace("VS sense VSS 0", extra), "ctrl"), ref2)["verdict"] == "match"
    assert grade(wrong, ref2)["verdict"] == "mismatch"


def test_device_map_renames_parameters_and_adds_units() -> None:
    devices = DeviceMap.from_config({"devices": {"foreign_nmos": {
        "master": "P/nch", "kind": "mos", "terminals": ["d", "g", "s", "b"],
        "parameters": {"mult": "m"}, "units": {"w": "u", "l": "u"}}}})
    _, actions = scaffold("XM1 d g 0 0 foreign_nmos w=24 l=0.5 mult=2 nf=4\n.end\n", "L", "C", devices)
    assert actions[0]["params"] == {"w": "24u", "l": "0.5u", "m": "2", "nf": "4"}
    assert actions[0]["lib"] == "P"


def test_tied_terminals_fill_what_the_netlist_leaves_out() -> None:
    devices = DeviceMap.from_config({"devices": {"q3": {"master": "P/npn", "kind": "bjt", "terminals": ["c", "b", "e", "sub"],
                                                        "ties": {"sub": "0"}}}})
    _, actions = scaffold("Q1 c b e q3\n.end\n", "L", "C", devices)
    assert actions[0]["terms"] == {"c": "c", "b": "b", "e": "e", "sub": "gnd!"}
    reference = devices.classify(parse_spice("Q1 c b e q3\n.end\n"))
    assert reference[0].nodes == ["c", "b", "e", "gnd!"]
