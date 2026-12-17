---
name: virtuoso-draw
description: Draw or import an analog schematic or physical layout as reviewable data, check connectivity and structure, and build it with saved Virtuoso readback evidence. Use for explicit schematic placement and wiring, PCell-based layout, metal routing, vias, pins, ground structures, or a Virtuoso Draw project and PDK bring-up.
---

# Virtuoso Draw

You draw offline, prove the drawing is right, then build it in Virtuoso with
saved readback evidence. Schematics use JSON actions through `vdraw edit`;
physical layouts use a versioned `layout.json` and the `vdraw layout` commands.

## Ground rules

- Run everything through the `vdraw` command (installed, or `bin/vdraw` in
  the virtuoso-draw checkout) from inside a project folder that has a
  `vdraw.toml`. `vdraw status` lists its designs.
- Never run ad hoc SKILL or edit OA directly. `vdraw build` runs the verified
  build through virtuoso-bridge.
- **One cell per design, never `_V2` copies.** `vdraw build` builds into the
  design's own cell and a rebuild replaces the schematic vdraw built for that
  design earlier. It refuses a cell it did not build; ask the user then, never
  pick another name yourself. Failed-build evidence stays on the run root.
- Signal connections are **real wires**. A label only names a net that already
  has wires. Do not connect signal pins by giving them the same label.
- **Supplies are the exception.** Supply and ground nets that are pins of the
  cell (GND, VCC, VDD, ...) are not wired together. Give each pin a short
  labelled stub, `{"op": "label", "net": "GND", "pin": "I0.GND"}`, and do the
  same on the port. Same-name labels are one net, so `check` and `grade` still
  pass. Global ground (`gnd!`) keeps its local ground symbols. Bias rails stay
  wired unless the user asks otherwise.
- Parameter values may be written plainly (`0.6`) or in Virtuoso's stored form
  (`600.0m`); the build accepts the same number either way.

## The loop

1. **Start.** `vdraw new CELL --from reference.sp` scaffolds the task. Then
   run `vdraw serve --daemon` and print its fixed home URL *before* placing,
   so the user can watch every project from one bookmark. The default is
   `http://127.0.0.1:8765/`; use the URL printed by `vdraw serve --status`
   because user configuration may choose a different port. `vdraw open CELL`
   also prints a project-specific link and returns immediately. If you cannot open a
   browser for them, the link alone is enough.
   - `designs/CELL/place_template.json` has one `place` action per device, with
     master, terminal-to-net map and values.
   - Values are already in stored form, and MOS/BJT sizes (w, l, nf, m) are
     copied from the netlist.
   - A transistor without sizes gets the PDK defaults.
   - Without a netlist, use `vdraw new CELL` and write `place` actions
     yourself.
2. **Learn the symbols before placing.**
   - `vdraw master LIB/CELL [--orientation MY]` prints each pin's position
     relative to the origin, the direction it faces, and the box, for each
     orientation.
   - Pick orientations from it. For example, a MOS at R0 has its gate facing W;
     MY flips it to face E.
   - `mirror_of` gives the left-right twin (MY of the source's orientation).
3. **Place.** Fill in placement (see [layout.md](references/layout.md)). Prefer
   relative placement: put the first part `at` a coordinate, then use `near`,
   `mirror_of` and `pin_at` with `to`. Add a local ground symbol per grounded
   pin. Apply with `vdraw edit CELL file.json` (or `-` for stdin).
4. **Wire.**
   - `connect_net` per net, for nets whose 2–4 pins are close together. Use
     `trunk` for supply rails and shared tails; a trunk adds its own net-name
     label.
   - Use `connect` for single links (`"M1.d"` → `"RD1.MINUS"` or
     `{"net": "out"}`).
   - Ground pins go to their local ground symbol; supply pins of the cell get
     labelled stubs (see Ground rules).
   - **Diode ties:** `connect` the gate to `{"net": "<declared net>"}` once
     that net has a wire (declared net names resolve through their pins).
   - **Bodies:** when the netlist ties a body to the source's net (e.g. ground),
     `connect` the body to `{"net": "gnd!"}` after the source is grounded; it
     T-joins the source's ground wire, and no extra ground symbol is needed.
   - See [actions.md](references/actions.md).
5. **Name nets.** Add `label` actions at the middle of a straight wire
   segment. Virtuoso turns labels on vertical wires vertical, and the editor
   shows them the same way.
6. **See what is left.** `vdraw describe CELL` lists unwired pins and nets
   (each with the action that fixes it), errors, warnings and open review
   comments. Work through it until it says nothing is left.
7. **Check.**
   - `vdraw check CELL` must say `pass N/N` with no errors.
   - `vdraw grade CELL` must say `match` when there is a `reference.sp`. It
     grades the drawing; after a build, `vdraw grade CELL --virtuoso`
     grades Virtuoso's exported netlist.
   - `vdraw image CELL` gives a PNG; **look at it** and fix crossings through
     parts, cramped labels, or wires that wander.
   - The editor hides the parameter text Virtuoso prints beside each
     transistor (w, l, nf). Leave about 0.75 clear on that side.
8. **Build.** `vdraw build CELL`. The build proves values, variables and
   connections only; whether the circuit works is not part of drawing. A DC
   operating point runs only with `[build] dc_check = true` or `vdraw sim CELL`,
   when the user asks. The cell is named after the design; rebuilding replaces it. Report `status` (must be `verified`),
   `wire_grid_steps` (saved/declared, must be equal) and `grade` (must be
   `match`). The Virtuoso window is left open for the user.

Before a risky batch, add `--dry-run` to see the receipt without saving. Read
each receipt. A refusal names the cause, the objects involved and a next
step, and **nothing in that batch was saved**. Fix the cause and re-apply the
batch. `vdraw undo CELL` reverts the last batch.

## When something fails

| Symptom | Meaning and fix |
| --- | --- |
| `check` mismatch with `missing` pins | A connection is not drawn; connect the listed pins |
| `grade` mismatch, net count too high | A net is split; often a diode tie or a feedback wire is missing |
| `grade` mismatch, device kinds differ | A device is missing or uses the wrong master; check the place batch and `vdraw devices` |
| `no_route` naming an object | Move that part (`move`, `near`), add `via` points, or use a `trunk` |
| `would_short` | You are joining two named nets; this is almost always wrong |
| `would_break_connection` | A move, rotate or mirror would split or join nets and the wires could not follow; move the part elsewhere (nothing was changed) |
| `stale_revision` | Someone (the user in the browser) edited meanwhile; re-read with `vdraw check`/`pins` and redo |
| `symbol_not_exported` (browser only) | Run the same `vdraw edit` from the command line; it exports the symbol |
| Build fails on a parameter | The PDK changed the value (not just its spelling); check it with the user, `set_params`, build again (it replaces the same cell) |

## Review comments

People comment on the drawing in the browser (or with `vdraw comment`). They
appear in `vdraw describe`. For each: make the change with an edit batch,
check, then `vdraw resolve CELL ID "one line saying what changed"`. If a
comment is unclear or would break the circuit, resolve it with that reason
instead of guessing.

## Tools over MCP

If the `vdraw_*` tools are available (`vdraw mcp`), use them instead of shell
commands: `vdraw_edit` takes the action list directly, `vdraw_image` returns
the picture, `vdraw_describe` the to-do list.

## Other tasks

- **Look at an existing design:** `vdraw status`, `vdraw pins CELL M1 M2`
  (placed pins with the direction each faces, to plan the next part),
  `vdraw check CELL`, `vdraw image CELL [--region X0,Y0,X1,Y1]`.
- **Let the user watch or edit:** `vdraw open CELL` prints the browser link
  (one server for all designs).
- **Hierarchy:** see [actions.md](references/actions.md#pins-and-hierarchy).
- **Several drawings of one circuit (several agents or attempts): pick the
  best.** Gate on correctness with `vdraw score A B C --sheet sheet.png`,
  then look at the sheet and judge the correct ones with the rubric in
  [judging.md](references/judging.md). The metrics are evidence and break
  ties; your judgement of the picture decides. Report the winner with one line
  of evidence per rubric item.
- **A cell's symbol** (`vdraw symbol CELL --provisional`) is placed smartly
  from the pin names: positive supplies on top, grounds and bias at the bottom,
  outputs right, inputs left (+ above -, buses in natural order, control pins
  after signals); a cell with a differential input pair becomes an amplifier
  triangle. Look at `designs/CELL/readback/symbol.png`, then adjust with
  `vdraw symbol CELL --edit -` (`set_style`, `set_label`, `move_pin {pin, side,
  slot}`, `swap_pins`, `reserve`, `compact`). Adding or deleting a pin in the
  schematic updates the symbol automatically; existing pins never move (a
  removed pin leaves a gap until `--compact`), and the receipt names parent
  designs that still use a removed pin. After the cell is in Virtuoso, an
  edited symbol waits as pending until `vdraw symbol CELL --replace`. People
  can see and edit the symbol in the browser (Symbol button).
- **Hierarchy from a netlist with `.subckt`s:** draw each subcircuit first
  (`vdraw new CELL --from f.sp --subckt CELL`; its ports become pins), give
  it a symbol with `vdraw symbol CELL --provisional`, then scaffold the
  parent; its `X` instances place those cells. After `vdraw build CELL`,
  `vdraw symbol CELL` creates the identical symbol in Virtuoso. When parents
  set parameters on the cell (e.g. `pPar("Mul")` values), give it a base CDF
  before building them: `vdraw cdf CELL --like LIB/ORIGINAL [--drop P ...]`
  copies the parameters, defaults and term order of the cell it redraws.
- **Rework an existing Virtuoso schematic:** `vdraw import LIB CELL --as NAME`
  (read-only on the source). `vdraw grade NAME` compares with the source's
  own netlist. To replace labelled stubs with real wires, delete the stubs and
  their labels, `move_port` the pins next to what they drive, then `connect` /
  `connect_net`; grade must stay `match`. Build under the `--as` name (ask the user for it).
- **A new PDK:**
  - `vdraw init DIR --library L --catalog C --like OTHER/vdraw.toml` (or give
    `--bridge-python`, `--env-file`, `--profile`, `--technology-library`,
    `--oa-root`; the technology library is the library name in the session,
    not its directory)
  - On a new PDK, check each device with `vdraw master LIB/CELL`: pin positions
    differ between PDKs, so use relative placement rather than copied
    coordinates.
  - then, with a live session, `vdraw setup --create-library` and
    `vdraw devices`
  - details: `docs/usage.md` in the virtuoso-draw repository.

## Physical layout

When composing modules with tiled ground, align their transformed tile pitches
and edge phases, and compensate uncovered ground with the existing GND tile
cell on that lattice. Check tile corners and junctions before building; see
[ground alignment](references/physical-layout.md#align-tiled-ground-across-modules).

Read [physical-layout.md](references/physical-layout.md) before creating,
importing, routing, reviewing, or building a layout. Layout support covers
technology layers and standard vias, PCell instances captured from an explicit
layout inventory, Manhattan rectangles and paths, top-level pins, deterministic
single-layer routing, tiled or meshed ground structures, browser review, and
saved-layout equality readback. Unsupported content is refused rather than
silently omitted.

`vdraw layout check` proves the declared data is structurally valid, on-grid,
and geometrically connected as intended. It is not a DRC or LVS signoff: use
the consuming project's explicit Calibre workflow after a verified build.

## In a Codify design workspace

When the project has a Codify `config/project.toml`, these rules apply too
(read the `codify-core` skill for storage, provenance and failure policy).

- **Set up once:** from the codify-virtuoso checkout,
  `scripts/workspace/create_vdraw_project.py --config <workspace>/config/project.toml --catalog <device catalog JSON> --model-file <models.scs> --model-file <library.scs>:<section> [--var NAME=VALUE]`,
  then `cd <workspace>/vdraw && vdraw setup && vdraw devices`. Library,
  Bridge profile, technology library, OA root and run root come from the
  Codify configuration; it never overwrites an existing project.
- **Storage:** drawings, reference netlists, comments, edit history and
  `builds.json` stay in the project path declared by `vdraw.toml` (commonly
  `<workspace>/vdraw/`, or a shared `<workspace>/designs/` root). Build output
  (plan, Virtuoso readback, netlist, simulation, image) goes to
  `<[runs] root>/vdraw/`. Never delete failed builds.
- **Identity:** report the exact built cell name, never "latest".
- **Failure classes:** a refused edit changes nothing and is fixed by another
  edit; a check or grade mismatch is a drawing error; a build gate failure on
  a passing drawing is an `implementation_error`. Keep the evidence and
  rebuild into the same cell.
- **Which tool:** this skill for readable, wire-connected schematics;
  `schematic-manifest-workflow` for manifest-owned renders.

## Report back

Tell the user:
- the design name
- the check and grade results
- what you placed where, in one or two sentences
- for builds, the target cell, `verified`, the grid steps and the grade
- for layouts, the exact cell/view, layout-check and readback result, followed
  separately by any DRC/LVS result
- any issue you could not resolve, with the receipt's message

Show the vdraw image when layout matters.


## Live drawing checkpoints

Keep the fixed viewer entrance available throughout every schematic and layout
session. Design-writing commands start it automatically and print the fixed URL;
print that URL to the user when starting work. Do not start a per-session server
or choose another port. All projects register automatically, and the home page
orders their layouts and schematics by last change. Viewing works while the
bridge or Virtuoso is down; it reads local drawing files and saved evidence.

At **every checkpoint**, add a short note saying what changed and what is next:
`vdraw layout build CELL --note "stage 2: termination wired; next verify pins"`,
`vdraw build CELL --note "schematic wired; next verify"`, or for data saved before
a build, `vdraw note CELL "placement ready; next route OUT" --layout`.
Use `--schematic` for a schematic when a layout also exists. Set `VDRAW_AUTHOR`
to the session/agent name when known. These commands retain immutable drawing
snapshots inside the consuming project; never copy foundry data into this repo.
The layout Checkpoints selector lets the user step back or return to Live.
For Remote-SSH, forward the configured fixed port in VS Code's Ports tab.
