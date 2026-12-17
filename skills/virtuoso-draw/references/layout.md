# Layout style

These drawing suggestions follow common textbook conventions and draw on
analog-canvas's style notes. Adapt them to the project and symbol geometry.
Keep the declared connectivity and pin assignments intact.

## Placement

- **Supplies.** A supply rail along the top and ground near the bottom can
  make the current path easier to follow. For local ground symbols, use
  `pin_at` with an offset that clears nearby pins.
- **Bodies.** Inspect the pin positions with `vdraw master LIB/CELL`. If a
  body shares a net with the source, a branch to its existing wire can avoid
  crowding the pins. Preserve separate body bias connections.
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
- **Spacing.** Leave room for routing, labels and the parameter text that
  Virtuoso may display beside a transistor. Check the symbol bounds and
  pin positions before choosing gaps between parts or stages.

## Wiring

- **Supply pins of the cell.** Choose labelled stubs (`label` with `pin`)
  or a continuous supply rail (`connect_net` with `trunk`). Check the
  connections at the ports as well as the devices.
- **Shared tail** as a trunk below the pair, under any body-ground wires.
- **Diode connections and gate lines** with `connect_net`, or `connect` pin to
  pin.
- **Lines are horizontal or vertical only.** Different nets may cross (no dot);
  a dot appears only where three or more same-net branches meet.
- **No wire through a part or across unrelated pins.** If the router refuses,
  move the part or add `via` points rather than forcing it.

## Check the picture

After wiring, run `vdraw image CELL` and look:
- Are pairs symmetric?
- Can a reader identify each supply and return path?
- Do labels sit on their wires?
- Do any wires make needless bends?

Fix with `move`, `align` or `near`; the wires follow.
