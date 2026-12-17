# Layout style

Textbook (Razavi-style) defaults, adapted from analog-canvas's style notes.
They are visual defaults, never a reason to change connectivity.

## Placement

- **Supplies.** Positive supply rail along the top; grounds at the bottom, one
  local ground symbol per grounded pin, placed with
  `pin_at {terminal: "gnd!", to: PIN, offset: [0, -0.375]}`.
- **Bodies.** A MOS body pin sits only 0.0625 beside the source column, so a
  separate ground would collide. Join the body to its net's existing wire
  (`connect` to `{"net": ...}`). If it needs its own ground, offset it sideways
  (`[-0.375, -0.375]`, or `+0.375` for a mirrored device).
- **Signal flow** left to right: inputs on the left, stages in order, output
  and load on the right.
- **Differential pair.** Mirrored about a vertical axis (`mirror_of`), gates
  facing outward toward their inputs, drains up.
- **Tail current source** centred below the pair (`near` below with
  `align {pin: "d", to: <axis x>}`).
- **Loads.** Resistors or the mirror sit directly above the drains they load
  (`near` above, `align` the load pin to the drain).
- **Current mirror.** The two devices side by side with their gates facing each
  other; the diode-connected device on the reference side.
- **Bias branch** beside the device it biases, with gates on one line (`align`
  axis "y").
- **Sources** beside the pin they drive, with the driven pin aligned (`near`
  left/right, `align {pin: "PLUS", to: "M1.g"}`).
- **Compensation network** (RC between stages) in its own corridor, apart from
  the forward path.
- **Spacing.** Leave about 0.5 between neighbouring parts and 1.0 between
  stages; cramped layouts force detours. Virtuoso prints parameter text
  (w, l, nf) beside each transistor on the side away from its gate; the editor
  does not, so leave room there.

## Wiring

- **Supply pins of the cell** (GND, VCC, VDD) as a labelled stub on each pin
  (`label` with `pin`), not one wire joining them all. Use a trunk
  (`connect_net {"net": "vdd", "trunk": {"y": <above the top devices>}}`)
  only when the user asks for a drawn rail.
- **Shared tail** as a trunk below the pair, under any body-ground wires.
- **Diode connections and gate lines** with `connect_net`, or `connect` pin to
  pin.
- **Bodies.** NMOS bodies to a local ground (or the source, if the netlist says
  so); PMOS bodies to the supply.
- **Lines are horizontal or vertical only.** Different nets may cross (no dot);
  a dot appears only where three or more same-net branches meet.
- **No wire through a part or across unrelated pins.** If the router refuses,
  move the part or add `via` points rather than forcing it.

## Check the picture

After wiring, run `vdraw image CELL` and look:
- Are pairs symmetric?
- Is the supply a straight rail?
- Do labels sit on their wires?
- Do any wires make needless bends?

Fix with `move`, `align` or `near`; the wires follow.
