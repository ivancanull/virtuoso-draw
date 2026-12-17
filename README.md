# Virtuoso Draw

Draw analog schematics as data, check them like Virtuoso would, and build them
in Cadence Virtuoso exactly as drawn.

An LLM (or a person in the browser) edits a circuit file with JSON actions:
place parts, route real wires between pins, name nets. Virtuoso Draw draws it with
the real PDK symbols, derives connectivity from the geometry with Virtuoso's
rules, and compares it with the declared netlist. `vdraw build` then creates
the same schematic in Virtuoso, with every part and wire where the drawing put
it, and verifies the saved result.

- **Explicit placement and routing.** Wires connect pins; labels only name
  nets. No stub-and-label schematics.
- **Actions with receipts.** Every edit is atomic. A refused edit names the
  cause, the objects and a next step, and changes nothing.
- **Grading.** A drawing, or Virtuoso's own exported netlist after a build, is
  compared with a reference netlist by graph isomorphism.
- **A verified build.** Placement, terminal nets, parameters, pins and every
  wire grid step are read back and compared. Virtuoso's check must be clean,
  and a DC operating point can be run to show the result is usable.
- **Import.** An existing Virtuoso schematic can be read in as a design,
  reworked and rebuilt under a new name.
- **Any PDK.** Device maps live in the project file; `vdraw init` infers them
  from symbol pin names.
- **Made for agents.** An MCP server (`vdraw mcp`) with typed tools and inline
  images; `vdraw describe` gives a to-do list with the action for each item.
- **Review on the drawing.** Comments pinned to parts and wires, resolved by an
  agent while you watch; the Virtuoso view is untouched until the build.
- **Pick the best of many.** Several agents draw the same circuit; `vdraw
  score` gates on correctness and ranks the rest for an AI or a person to judge.

## Quick start (offline, no Cadence)

```bash
pip install .                     # Python 3.11+; or run bin/vdraw from a checkout
cd examples/demo
vdraw new OTA5T --from ota5t.sp
vdraw edit OTA5T ota5t_place.json
vdraw edit OTA5T ota5t_wire.json
vdraw check OTA5T && vdraw grade OTA5T
vdraw open OTA5T                 # browser editor
```

See [examples/demo/README.md](examples/demo/README.md).

## With Virtuoso

Building, symbol export and import run through
[virtuoso-bridge](https://github.com/Arcadia-1/virtuoso-bridge-lite) (MIT) in
its own Python, against a running Virtuoso session that has the PDK loaded.

```bash
vdraw init ~/my_vdraw --library my_vdraw --catalog devices.json \
  --bridge-python /path/to/virtuoso-bridge/.venv/bin/python --env-file bridge.env --profile my_profile \
  --technology-library MY_TECH --oa-root /path/to/oa/my_vdraw
cd ~/my_vdraw
vdraw setup --create-library     # create the OA library, export the symbols the device map needs
vdraw new MYCELL --from ref.sp   # ... place and wire ...
vdraw build MYCELL               # build, verify, simulate (optional), capture, grade
vdraw import SOMELIB SOMECELL --as REWORK   # read an existing schematic
```

## Commands

`vdraw --help` lists them all:

| Command | Purpose |
| --- | --- |
| `new CELL [--from ref.sp [--subckt NAME]]` | Start a design, optionally scaffolded from a netlist |
| `edit CELL ACTIONS.json\|-` | Apply an action batch (`--dry-run`, `--expect-revision N`) |
| `undo CELL`, `redo CELL` | Step through the design's history |
| `pins CELL [INST...]`, `master LIB/CELL` | Pin positions and outward directions, placed or per orientation |
| `check CELL`, `grade CELL [--virtuoso]` | Connectivity against the netlist; graph comparison with the reference |
| `image CELL` | PNG and netlist readback for review |
| `serve --daemon`, `serve --status/--stop/--restart` | Persistent fixed entrance for all registered projects |
| `serve --install-user-service` | Install a systemd user unit with restart on failure |
| `open CELL`, `layout open CELL` | Open a live schematic or layout in the shared viewer |
| `layout build CELL --note TEXT`, `build CELL --note TEXT`, `note CELL TEXT` | Save checkpoint notes and snapshots |
| `build CELL`, `sim CELL`, `symbol CELL [--provisional]` | Build in Virtuoso; DC operating point; the cell's symbol |
| `import LIB CELL [--as NAME]` | Read an existing Virtuoso schematic into a design |
| `describe CELL` | Short state and to-do list (what is left, with the action for each) |
| `comment`, `comments`, `resolve` | Review comments pinned to the drawing, resolved by an agent |
| `score CELL... [--sheet]` | Rank several drawings of one circuit: correct first, then readability |
| `mcp` | Serve the tools to an agent over the Model Context Protocol |
| `init`, `setup`, `devices`, `status` | Project and PDK bring-up; overview |

Actions: `place` (absolute or relative: `near`, `mirror_of`, `pin_at`),
`move`, `rotate`, `mirror`, `set_orientation`, `set_terms`, `set_params`,
`delete`, `connect`, `connect_net` (optionally with a `trunk`), `align`,
`add_wire`, `label`, `add_port`, `move_port`. Reference:
`python3 -m virtuoso_draw.edit --help` and
[skills/virtuoso-draw/references/actions.md](skills/virtuoso-draw/references/actions.md).

## Documents

- [docs/usage.md](docs/usage.md): workflows step by step, with pitfalls.
- [docs/architecture.md](docs/architecture.md): components, file formats and
  shared rules.
- [skills/virtuoso-draw](skills/virtuoso-draw/SKILL.md): instructions
  for an LLM agent.

## Editing in the browser

| Input | Effect |
| --- | --- |
| Drag a part | Move on the 0.0625 grid; attached wires preview live (same engine as `vdraw edit`) |
| Click / Shift+click | Select / add to selection (parts, wires, labels) |
| Drag on empty space | Box select: left-to-right selects whole objects, right-to-left anything touched |
| R / Shift+R | Rotate 90° counter-clockwise / clockwise |
| M / Shift+M | Mirror left-right / top-bottom |
| Del | Delete the selection |
| W | Wire tool: click a pin or point, click corners, finish on a pin or wire, Enter or double-click |
| L | Label tool: click a wire to name it, or a pin to add a labelled stub |
| C | Comment on the selection (or a clicked spot) for the drawer to resolve |
| Symbol button / Y | Show the cell's symbol and edit it in the panel (style, label, pin sides and order); click again for the schematic |
| , / . | Step back / forward through the saved states (read-only; Restore makes one current) |
| Ctrl+Z / Ctrl+Y | Undo / redo (shared with the command line) |
| Wheel, Space+drag, middle-drag, F | Zoom, pan, fit |

Every browser edit is an action, so it is checked and refused exactly like an
LLM edit. You and an agent can edit the same design at once; an edit based on
an older revision is refused instead of overwriting.

## Connection rules (same as Virtuoso)

- A wire endpoint connects to any wire it touches (corner or T-junction).
- A pin connects only at a wire endpoint; a pin on a wire's middle is an error.
- Touching pins connect. Crossing wire interiors do not.
- Labels, global terminals (`gnd!`) and pins with the same name are one net.

The orientation tables in `virtuoso_draw/geometry.py` and
`virtuoso_draw/web/geometry.js` must stay identical (a test checks this);
they were verified against Virtuoso's `dbTransformPoint` for all eight
orientations.

## Development

```bash
pip install -e '.[test]'
python3 -m pytest
node tools/browser_check.mjs URL OUT.png   # headless-Chrome editing test; run on a scratch copy
python3 tools/make_demo_symbols.py examples/symbols
```

Requirements: Python 3.11+ and networkx. Chrome or Chromium for PNG readback,
Node.js 22+ for the browser test. Exported PDK symbols and evidence are
PDK-derived; keep them in your design project, not in this repository.

Inspired by [analog-canvas](https://github.com/cascode-ai/analog-canvas); no
code is shared.

## Follow drawings live

Bookmark **http://127.0.0.1:8765/**. `vdraw serve --daemon` starts the persistent
viewer; writing commands start it automatically. The home page lists layouts and
schematics across registered projects in last-change order. Layouts refresh live
and have a checkpoint/version timeline with agent notes. Viewing needs no
Virtuoso connection. Set a different fixed port in `~/.config/vdraw/config.toml`
under `[server]` if needed.

With **VS Code Remote-SSH**, forward that port from the remote window's **Ports**
tab and open its forwarded localhost address. Keep the local port the same when
available and enable `remote.restoreForwardedPorts` to restore it on reconnect.
See [Following an agent's drawing](docs/usage.md#following-an-agents-drawing)
for process management, configuration, notes and startup fallbacks. The
[generic layout example](examples/live-viewer/README.md) runs without Cadence.
