# Actions

An action batch is a JSON list applied atomically by `vdraw edit CELL FILE|-`.
Coordinates are Virtuoso schematic units on the 0.0625 grid. Pins are written
`"INST.TERM"`; top-level pins are written `"port:NAME"`.

## Placing parts

| Op | Fields |
| --- | --- |
| `place` | `name`, `lib`, `cell`, `terms` {terminal: net}, `params`, `orientation` (R0 R90 R180 R270 MY MX MYR90 MXR90), plus one of the positions below |
| | `at: [x, y]` (origin) |
| | `near: {of, side: above\|below\|left\|right, gap: 0.5, align: {pin, to: "INST.TERM" or a coordinate}}` |
| | `mirror_of: {of, about_x}` (left-right twin; the orientation is computed) |
| | `pin_at: {terminal, at: [x, y]}` or `pin_at: {terminal, to: "INST.TERM", offset: [dx, dy]}` |
| `move` | `instance`, `to` or `by` or `pin_at` (wires follow; stubs move with their labels; blocked wires re-route) |
| `rotate` | `instance`, `angle` 90/180/270 (counter-clockwise) |
| `mirror` | `instance`, `axis` "y" (left-right) or "x" (top-bottom) |
| `align` | `pins: ["M1.g", "M2.g"]`, `axis` "y" (same y) or "x" (same x), optional `to` |
| `set_terms` | `instance`, `terms` |
| `set_params` | `instance`, `params` (null removes) |
| `delete` | `instance` or `wire` (id) or `label` (id) or `port` |

## Wiring

| Op | Fields |
| --- | --- |
| `connect` | `from`, `to`: `"M1.d"`, `{"net": "out"}`, `{"point": [x, y]}` or `"port:vin"`; optional `via` [[x, y], ...]. Routes a straight, L or Z orthogonal wire that never enters a part or touches another net, and may T-join the target net's wire. |
| `connect_net` | `net`. Wires every pin declared on the net, nearest first. Add `trunk: {"y": Y}` (or `{"x": X}`) to draw a rail first and tap every pin onto it; the result must be wired, not only labelled. |
| `add_wire` | `points` (ends may be pin names); use only when you need an exact path |
| `label` | `net` with `at: [x, y]` on a wire, or `pin` with optional `direction` N/S/E/W and `stub` length (a short labelled stub) |

## Pins and hierarchy

- **Top-level pins.** `add_port` (`name` = net name, `direction`
  input|output|inputOutput, `at`, `orientation`), then `move_port` to move one.
  Wire them as `"port:NAME"`; they connect at the pin origin.
- **Using the cell elsewhere.** Build it with `vdraw build`, then
  `vdraw symbol CELL` generates and exports its symbol. Place it in another
  design like any part (`lib` = the project library, `cell` = the built cell).
  In a reference netlist, list its pins in alphabetical order.

## Reading the design

- `vdraw pins CELL [INST...]`: each pin's position, outward direction (N/E/S/W),
  declared net and drawn net. Use the outward direction to choose where to put
  the next part.
- `vdraw check CELL`: the comparison with declared nets (mismatches list missing
  and extra pins) and issues: `wire_through_symbol`, `symbol_overlap`,
  `dangling_wire_end`, `pin_on_wire_interior`, `short`, `label_off_wire`,
  `shorted_device`.
- Receipts include `revision`. Pass `--expect-revision N` to refuse a batch if
  the user changed the design meanwhile.
