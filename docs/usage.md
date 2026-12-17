# Usage

Everything runs through one command, `vdraw`, inside a design project that has
a `vdraw.toml`. The command reference is `vdraw --help`; this page covers the
workflows and the pitfalls.

## Setup

```bash
pip install .                      # or: export PATH=/path/to/virtuoso-draw/bin:$PATH
cd my_vdraw_project                # any folder below vdraw.toml works
```

`vdraw.toml` names:

- the OA library
- the `designs/`, `symbols/` and `evidence/` folders
- the `[backend]`: the virtuoso-bridge Python, Bridge `.env` file and profile
  of the Virtuoso session, the technology library, and the OA root for a new
  library
- the device map (`[devices]`)
- the server port and build options

`vdraw` uses the system `python3` itself and runs Virtuoso operations in the
Bridge's Python.

Each design lives in `designs/<CELL>/`:

- `circuit.json`: the drawing
- `reference.sp`: the reference netlist, when there is one
- `builds/` and `builds.json`: each Virtuoso build's manifest and outcome
- `readback/`: the latest image and netlist

## Bring up a new PDK

You need a Bridge profile for a Virtuoso session that has the PDK loaded, and
ideally a device catalog JSON for the PDK.

```bash
vdraw init ~/my_pdk_vdraw --library my_pdk_vdraw --catalog path/to/devices.json \
  --bridge-python /path/to/virtuoso-bridge/.venv/bin/python --env-file path/to/bridge.env --profile my_profile \
  --technology-library MY_TECH --oa-root /path/to/oa/my_pdk_vdraw
cd ~/my_pdk_vdraw
vdraw setup --create-library     # live session: create the OA library if missing, export the symbols the map needs
vdraw devices                    # every mapped device: symbol exported? terminals present?
```

- `init` writes `vdraw.toml`, with a `[devices]` map inferred from pin names:
  MOS `d g s` plus a body pin, BJT `c b e` plus a substrate pin (`s`, `sx`,
  `sub`). It never guesses: devices with bus pins or extra pins (thermal,
  sense) are listed as skipped, with the reason.
- Add a skipped device by writing its `[devices.MODEL]` table by hand.
- `--device LIB/CELL` maps a device from its already-exported symbol instead of
  a catalog.
- The same SPICE netlist then draws on the new PDK unchanged; only the device
  map differs (for example one PDK names a bipolar's substrate pin `sx`,
  another `s`). Pin positions differ too, so prefer relative placement to
  copied coordinates.
- Without Virtuoso, generic parts can come from a library of your own:
  `[project] generic_library = "demo"` (see `examples/demo`).

## Draw from a reference netlist

```bash
vdraw new MYCELL --from ref.sp       # scaffolds circuit.json and place_template.json; exports missing symbols
# fill in "at"/"orientation" in place_template.json, add local ground symbols
vdraw edit MYCELL designs/MYCELL/place_template.json
vdraw edit MYCELL wiring.json         # or: echo '[...]' | vdraw edit MYCELL -
vdraw pins MYCELL M1 M2               # pin positions, outward directions, nets
vdraw check MYCELL                    # declared-vs-drawn comparison and issues
vdraw image MYCELL [--region X0,Y0,X1,Y1] [--panel]
vdraw grade MYCELL                    # graph comparison with reference.sp
vdraw undo MYCELL / vdraw redo MYCELL
```

- Wire with `connect` from pin to pin, or from pin to net (`{"net": "out"}`).
- Name nets with `label` on a wire.

Placement and wiring helpers let a whole circuit be drawn with only the first
part at an absolute position:

```json
[{"op": "place", "name": "M1", ..., "at": [2.25, 0]},
 {"op": "place", "name": "M2", ..., "mirror_of": {"of": "M1", "about_x": 3.0}},
 {"op": "place", "name": "M3", ..., "orientation": "MY",
  "near": {"of": "M1", "side": "above", "gap": 0.5, "align": {"pin": "d", "to": "M1.d"}}},
 {"op": "place", "name": "M5", ..., "near": {"of": "M1", "side": "below", "gap": 1.0, "align": {"pin": "d", "to": 3.0}}},
 {"op": "place", "name": "G1", "lib": "analogLib", "cell": "gnd", "terms": {"gnd!": "gnd!"},
  "pin_at": {"terminal": "gnd!", "to": "M5.s", "offset": [0, -0.375]}},
 {"op": "align", "pins": ["M5.g", "M6.g"], "axis": "y"},
 {"op": "connect_net", "net": "vdd", "trunk": {"y": 1.375}},
 {"op": "connect_net", "net": "n1"}]
```

- `near` places a part beside another; `align` lines a pin up with another pin
  or a coordinate.
- `mirror_of` makes a symmetric twin.
- `pin_at` with `to` places a part by one of its pins relative to another pin;
  this is ideal for local grounds.
- `connect_net` wires all of a net's pins, nearest first. With `trunk`, it draws
  a named rail first and taps every pin onto it with real wires; the result is
  refused if any pin would only be joined by the label.
- Connecting two pins that are already wired together adds nothing (the
  receipt says so).
- Action reference: `python3 -m virtuoso_draw.edit --help` (or the top of
  `virtuoso_draw/edit.py`).

## Edit with the mouse

```bash
vdraw serve --daemon                  # persistent viewer for all registered projects
vdraw open MYCELL                     # prints the link to MYCELL; starts the server if it is not running
```

- One port serves all designs. Switch with the design picker at the top left;
  the design is in the URL (`?design=MYCELL`), so links can be shared or
  bookmarked.
- New designs appear in the picker without a restart.

- Keys: R, M, Del, W (wire), L (label), C (comment), `,` / `.` (history),
  Ctrl+Z / Ctrl+Y.
- Edits share the engine and history with `vdraw edit`.
- `?theme=light` gives the light theme (for documents and slides).
- **Symbol button (or Y):** for a cell with pins, the canvas shows the cell's
  symbol instead of the schematic; click again for the schematic. The panel
  shows whether the symbol is in Virtuoso, provisional or pending, and edits
  it directly: style, label, each pin's side, ↑/↓ to reorder on its side, and
  Compact; with no symbol yet, "Create symbol". Edits from the panel, from
  `vdraw symbol --edit` and from pin changes in the schematic all show live.
  `?view=symbol` opens a design in symbol view.

## Review with an agent

Ask for changes on the drawing instead of in chat; the agent picks them up.

1. **Comment.** In the browser, select a part, wire, label or pin and press C
   (or click Comment, then a spot). A numbered marker appears. From the
   command line: `vdraw comment CELL "move the tail under the pair" --on instance=M5`.

   For hand-drawn guidance, choose **Sketch** beside **Comment** in the schematic
   or layout editor. A 50% translucent drawing sheet opens over the design.
   Draw multiple strokes, use **Undo stroke** or **Clear** as needed, and enter
   an instruction. **Confirm sketch** saves all strokes as one review comment;
   **Cancel** or Escape discards the draft. Nothing is saved before confirmation.
   A failed save preserves the draft for retry. Resolve or reopen the guidance
   through the review panel; resolved strokes are hidden.

   Strokes persist in `comments.json` or `layout-comments.json` as
   `sketch: {units: "schematic" | "um", strokes: [[[x,y], ...], ...]}`. Coordinates
   use the drawing's origin and positive y upward; they remain aligned while
   panning and zooming. Layout comments retain their source view in `context.view`;
   inspect that view and revision before acting on guidance. A stroke indicates
   intent, not exact dimensions, connectivity, a PDK-valid route, or signoff.

   Agents read the full guidance with `vdraw comments CELL` or
   `vdraw comments CELL --layout` (MCP: `vdraw_comments`, `layout=true` for layouts).
   `vdraw describe CELL --json` also includes open schematic sketch comments.
   Resolve with `vdraw resolve CELL ID "what changed" [--layout]`, or
   `vdraw_resolve` with `layout=true`. No OA edit or build happens when sketching.
2. **The agent sees it** in `vdraw describe CELL` (with every other open item),
   makes the change, and closes it: `vdraw resolve CELL c1 "moved M5 to x = 3"`.
3. **You check** the result in the browser (it updates live), and reopen the
   comment if it is not right.

The Virtuoso cellview is not touched during review; only `vdraw build` writes it.

## See what is left: `vdraw describe`

`vdraw describe CELL` prints the state and a to-do list: pins with no wire
(with the action that connects each, e.g. to the nearest ground symbol), nets
drawn in separate pieces, errors and warnings, open review comments, and the
layout numbers. `--json` gives the same for programs. An agent can work
through the list until it is empty.

## History

Every saved state is kept (up to the history limit). In the browser, the
History slider (or `,` and `.`) shows any earlier state read-only; "Restore
this state" makes it current as a new revision, which Undo reverts. The
reference netlist panel links each netlist line to its part: green when
placed and connected as declared, orange when its connections are incomplete,
red when not placed; click a line to select the part and highlight its nets.

## Agents over MCP

`vdraw mcp` serves the commands as typed tools over the Model Context
Protocol (stdio), so an agent calls `vdraw_edit`, `vdraw_describe`,
`vdraw_image` (the PNG comes back inline), `vdraw_score`, `vdraw_comment`,
`vdraw_build` and the rest directly, without files or shell quoting.

```bash
claude mcp add vdraw -- vdraw mcp --project /path/to/my_vdraw_project
```

Other MCP clients use the same command line (`vdraw mcp --project DIR`).

## Several drawings, pick the best

Draw the same circuit as several designs (by several agents, or several
attempts), then `vdraw score A B C --sheet sheet.png`. Incorrect drawings are
ranked last; the correct ones are ranked by crossings, bends, wire length and
area, and the contact sheet shows them side by side for judging by eye (the
skill's rubric, `references/judging.md`).

## Build in Virtuoso

```bash
vdraw build MYCELL                    # export → render → Virtuoso image → grade of Virtuoso's netlist
vdraw grade MYCELL --virtuoso         # re-grade the latest verified build
vdraw status                          # every design: check, grade, last build
```

- Refused while the vdraw check fails.
- One cell per design: a rebuild replaces the schematic vdraw built earlier for
  that design (recorded in `builds.json`). A cell vdraw did not build for this
  design is refused, never renamed around. `--name` sets the cell name.
- A failed build's error and evidence stay in `builds.json` and on the run root.
- **DC check (optional).** A build proves values, variables and connections,
  not that the circuit works. With `[build] dc_check = true` and the PDK's
  Spectre model files under `[simulation] model_files`, a build also runs a DC
  operating point through Virtuoso (OCEAN) and reports a schematic that cannot
  be simulated as `built_not_usable`. Off by default; run it any time with
  `vdraw sim CELL`. A parameterized subcell (`pPar` values) needs its values
  given with `--var`.
- Some PDKs need global variables before their models load (for example a
  metal-stack selector). Set them once in `vdraw.toml`:

  ```toml
  [simulation]
  model_files = [...]
  variables = { metal_stack = "1" }
  ```

  or for one run: `vdraw sim CELL --var NAME=VALUE`. A failed operating
  point lists Spectre's first errors and says when a variable is missing.
- After a verified build, the view is left open in a Virtuoso window in the mode
  the cellview already has in memory, read-only when it has none (a build releases
  it, so normally read-only); make it editable yourself to edit. vdraw never changes
  a window's edit mode: a mode change raises Virtuoso's modal "Change Edit Mode"
  dialog. Set `[build] keep_window_open = false` in `vdraw.toml` to close it after
  the image is captured.

## Import an existing schematic

```bash
vdraw import SOURCE_LIB CELL [--as NAME]   # read-only; the source cell is never changed
vdraw grade NAME                           # against the source's own Virtuoso netlist (reference.scs)
```

- Reads the saved schematic through the Bridge: parts with their positions,
  orientations, terminal nets and changed parameters, every wire, net labels
  and top-level pins. Missing symbols are exported.
- The drawing is kept as it is. Labels that Virtuoso drew beside their wire
  are moved onto it (the receipt says how many).
- The source's netlist is saved as `reference.scs`, so `vdraw grade` proves
  the import (and any later rewiring) is unchanged.
- To replace labelled stubs with real wires: delete the stubs and their
  labels, move the pins next to what they drive (`move_port`), then `connect`
  or `connect_net` (with `trunk` for shared nets such as ground). Grade, then
  build under a new name.
- A cell that uses design variables (for example `w=Wt_out`) builds and grades,
  but its stand-alone operating point fails until the variables have values;
  `vdraw sim` says which ones.

## Hierarchy

1. **Draw the cell.** From a netlist with subcircuits:
   `vdraw new MYCELL --from f.sp --subckt MYCELL` (its ports become pins).
   By hand: `add_port` actions (`direction` input, output or inputOutput),
   wired as `port:NAME`.
2. **Give it a symbol now.** `vdraw symbol MYCELL --provisional` draws one from
   the pins, offline, so parents can place the cell before it is built. Pins
   are placed by name: positive supplies on top, grounds and bias pins at the
   bottom, outputs right, inputs left (+ above -, buses in natural order,
   control pins after signals); a cell with a differential input pair gets an
   amplifier triangle, others a block. The picture is
   `designs/MYCELL/readback/symbol.png`.
   - **Edit it** with `vdraw symbol MYCELL --edit actions.json` (or `-`):
     `set_style {style: block|amplifier}`, `set_label {text}`,
     `move_pin {pin, side, [slot]}`, `swap_pins {a, b}`,
     `reserve {side, slots}`, `compact`. The spec lives in
     `designs/MYCELL/symbol.json`; the geometry is always generated from it.
   - **Pins follow the schematic.** Adding or deleting a pin (`add_port`,
     `delete port`) updates the symbol in the same batch. Existing pins keep
     their place, so parents stay wired; a removed pin leaves a gap
     (`--compact` closes gaps and moves pins). The receipt lists parent
     designs and any that still use a removed pin.
   - **After the cell is in Virtuoso**, an edited symbol is kept as pending
     (`symbol.pending.json`) so the editor never shows pins Virtuoso lacks;
     `vdraw symbol MYCELL --replace` puts it in Virtuoso (the old symbol is
     saved in the evidence first).
3. **Use it.** Scaffold the parent from the same netlist; its `X` instances
   place your cells. Subcircuit pins are graded by name.
4. **Build.** `vdraw build MYCELL`, then `vdraw symbol MYCELL`: Virtuoso gets
   exactly the provisional geometry, and the export is compared pin by pin, so
   parents drawn against it stay correct. Without a provisional symbol,
   Virtuoso generates one. An existing symbol is never overwritten.
5. **Parameters.** If parents set parameters on the cell, it needs a base CDF:
   `vdraw cdf MYCELL --like LIB/CELL [--drop P ...]` copies the base CDF of an
   existing cell (parameters, defaults, simInfo and term order), leaving out the
   dropped parameters. It only edits a cell vdraw built and never replaces an
   existing CDF; the copied term order must match the symbol's pins.
6. **Grade a subcircuit body.** Use
   `python3 -m virtuoso_draw.grade ref.sp --spectre input.scs --subckt MYCELL`.

## New device families

Add a `[devices.MODEL]` table to `vdraw.toml` (`master`, `kind`, `terminals`
in SPICE node order), or re-run inference with `vdraw init --device`. Symbols
are exported automatically; `vdraw devices` checks the map.

## Pitfalls

- **Stored value forms.** analogLib callbacks rewrite values: `0.6` becomes
  `600.0m`, `10k` becomes `10K`. The build accepts the same number written
  either way; a different number fails the parameter check.
- **No `_V2` cells.** A failed build leaves its evidence; the next build
  replaces the same cell.
- **Virtuoso operations go through `vdraw`** (the bridge backend). Don't
  improvise SKILL against a design session.
- **Symbols are exported automatically only from the command line** (`new`,
  `edit`). In the browser, a part whose symbol is missing is refused with the
  missing name; run any `vdraw edit` that places it, or export it.
- **Editing the same design from two places** (you in the browser, the LLM on
  the command line) is safe: each save moves the design's revision forward, and
  an edit based on an older revision is refused (`stale_revision`). The browser
  reloads; the LLM re-reads the design (`vdraw edit --expect-revision N`).
- **The browser smoke test edits the file it serves.** Run
  `node tools/browser_check.mjs URL OUT.png` only on a scratch copy.

## Low-level commands

The modules behind `vdraw` can still be run directly (`python3 -m
virtuoso_draw.<module>`): `edit`, `query`, `readback`, `server`,
`export_virtuoso`, `from_spice`, `grade`. See the [README](../README.md).


## Following an agent's drawing

Bookmark **http://127.0.0.1:8765/** once. It is the entrance for every registered
project, layout and schematic, across agent sessions. The home list updates every
2.5 seconds, newest changes first, with project, cell, view, last build time,
status, checkpoint note and author when known. It reads local files and cached
geometry; neither the bridge nor Virtuoso needs to be running to view them.
An unavailable or invalid project is skipped; an unreadable drawing is listed as
failed and can be retried after the writer finishes saving.

```bash
vdraw serve --daemon                  # detached, idempotent start
vdraw serve --status                  # running, PID and fixed URL
vdraw serve --stop                    # idempotent stop
vdraw serve --restart                 # stop, then detached start
vdraw serve --install-user-service    # install a systemd --user unit if available
vdraw open CELL                      # start if needed, print a project-specific schematic link
vdraw layout open CELL               # project-specific live layout link
vdraw layout build CELL --note "stage 2: termination wired; next check pins"
vdraw build CELL --note "stage 1: schematic wired"
vdraw note CELL "stage 3: placement saved; next route OUT" --layout
```

`serve` also runs outside a project; inside a project it registers that project.
Other commands register their project automatically. Design-writing CLI commands
start the viewer and print its fixed home URL once to stderr (so JSON receipts
on stdout stay parseable). Set `VDRAW_AUTHOR=agent-name` to identify a session;
otherwise the local username is recorded. Add a short note at every checkpoint,
including what changed and what is next. `note` chooses the layout if one exists;
use `--schematic` to choose the schematic explicitly when both exist.

The layout canvas has coloured layers, a legend and layer visibility toggles,
instance names and outlines, pin/net hover details, wheel zoom, drag pan and Fit.
The drawing refreshes automatically as files change. The Checkpoints selector
opens immutable snapshots from CLI saves/builds or a frozen retained version;
choose **Live drawing** to follow the agent again. Older schematic revisions
remain available through the existing History control. Layout geometry remains
read-only; review comments and schematic editing continue as before.

Configuration and state are user-wide (respecting XDG_CONFIG_HOME and
XDG_STATE_HOME):

- `~/.config/vdraw/config.toml`: `[server]` followed by `port = 8765` (default).
  This replaces project-specific `[server] port` for the shared entrance. Change
  it before starting, then keep it fixed. `--port` cannot create another hub.
- `~/.config/vdraw/projects.json`: registered absolute project roots. Remove a
  root here to hide a project. No design data is copied to this file.
- `~/.local/state/vdraw/server.pid`, `server.log`: process ownership and logs.
- `designs/CELL/.vdraw-layout-checkpoints/` and
  `.vdraw-circuit-checkpoints/`: immutable JSON data snapshots, note, time,
  author and state. These stay inside the consuming project and follow its
  storage and backup policy, including for PDK-derived data. No layout format
  change or new OA version is needed. Direct file edits refresh live; call
  `vdraw note` to retain a checkpoint for them.

States mean: **data written** (drawing newer than its last build), **built**
(build completed without a verified readback), **readback ok** (verified), or
**failed** (last build/refusal or unreadable file). The last known build time
remains visible even when Virtuoso is down. A note is a progress report, not
verification evidence.

For restart on failure and login startup, install the user unit, then run the
reported commands:

```bash
vdraw serve --install-user-service
vdraw serve --stop
systemctl --user enable --now vdraw.service
```

The unit uses `Restart=on-failure`. When using it, manage the process with
`systemctl --user stop/restart vdraw.service`; `vdraw serve --status` still works.
User services normally start at login. For startup before login, ask your system
administrator whether user lingering is available (`loginctl enable-linger USER`).
On a host without systemd --user, a crontab entry with an absolute installed
command path can start the daemon at reboot, for example
`@reboot /home/USER/.local/bin/vdraw serve --daemon`. Or run
`nohup /absolute/path/to/vdraw serve > ~/.local/state/vdraw/nohup.log 2>&1 &`
after creating that directory. The daemon survives SSH/agent exit; cron/nohup
do not restart a crashed process. A later writing command starts it again.
If the port belongs to another program, vdraw refuses to replace that process;
check server.log and select a free fixed port in user configuration.

**VS Code Remote-SSH:** open the **Ports** tab in the remote window, choose
**Forward a Port**, and enter the configured remote port (8765 by default).
Keep visibility private. Open the forwarded localhost address in your browser;
set its local port to the same number if free, and enable VS Code's port
restoration (`remote.restoreForwardedPorts`) to reuse it on reconnect. If VS Code
chooses a different local port, use the address it reports. The server binds
only to remote loopback; no public listener or bridge connection is needed.
