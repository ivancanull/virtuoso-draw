# Decisions

Each entry gives the date, the decision and the reason. Add new entries at the
end; do not rewrite old ones. If a decision is reversed, add a new entry that
says so.

### 2026-10-08 Coordinates must match Virtuoso exactly
- **Decision:** the canvas draws real PDK symbols from exported geometry, in
  Virtuoso schematic units, with Virtuoso's orientation semantics.
- **Why:** the user wants "Virtuoso looks like the canvas". Proven on 61/61
  pins and all eight orientations before any canvas work started.

### 2026-10-12 Only symbols a circuit uses are exported, on demand
- **Why:** about 20 masters were in use against hundreds available. A bulk export
  goes stale (user cells change) and copies more PDK content than needed.

### 2026-10-13 analog-canvas is a reference; no code is copied
- **Why:** it is AGPL-3.0-only, tightly coupled, and uses a y-down,
  rotate-then-mirror convention that would mis-place mirrored parts.
- **Reimplemented ideas:**
  - connect by pin name
  - pin lookup with outward direction
  - atomic transactions with receipts
  - refusals that name the cause, the obstacle and a next step
  - wires that follow moved parts
  - L/Z routing
  - style rules and grading by graph isomorphism

### 2026-10-13 Connectivity is derived from geometry; wire ends may name pins
- **Why:** Virtuoso derives connectivity from geometry, and that is what the
  build must reproduce. Pin-referenced ends give analog-canvas's main benefit
  (wires follow moved parts) without storing connectivity separately.

### 2026-10-13 One edit engine in Python for the LLM and the browser
- **Why:** a single path for every change. The browser previews drags through the
  same engine, so a preview is exactly what gets saved.

### 2026-10-14 Explicit placement and routing; labels only name nets
- **Decision:** the build draws exactly the canvas wires (explicit placement
  and routing); no stub-and-label connections.
- **Why:** the user's instruction ("use placement and routing, not the previous
  place-and-label method").
- **Consequence:** the exporter labels unnamed nets so Virtuoso names them as
  declared.

### 2026-10-14 Local ground symbols per part
- **Decision:** each part gets its own ground symbol rather than one ground
  network wired across the schematic.
- **Why:** this is the textbook style, with short real wires and no ground
  buses tangling the drawing.

### 2026-10-14 Values in Virtuoso's stored form
- **Why:** the renderer accepts only the `k`/`K` rewrite. L2 v1 failed on `0.6`
  vs `600.0m` and is kept as a manifest-debug case.
- **Update:** the bridge backend (see below) accepts SI-equivalent values.

### 2026-10-14 Top-level pins connect at the pin origin, without stubs
- **Why:** consistent with the proven pin wiring of the earlier renderer. Confirmed by L6: all five
  pin nets bound.

### 2026-10-14 Cells of the design library are netlisted with alphabetical pin order
- **Why:** observed in the exported netlist
  (`subckt L6_OTA5T_CORE ibias vdd vinn vinp vout`). The exporter declares it.

### 2026-10-14 The canvas stays the main loop; Virtuoso draft mode is deferred
- **Why:** offline iteration is fast, leaves no saved cells behind, does not
  occupy the user's Virtuoso session, and needs no license. A Bridge draft mode
  is worth it only with a dedicated agent session.

### 2026-10-14 Focus on core function; multi-agent drawing deferred
- **Decision:** the user's direction. Multi-agent ideas and prerequisites are in
  [development-plan.md](development-plan.md#multiple-agents-drawing).

### 2026-10-14 One `vdraw` command; project file; build history per design
- **Decision:** `vdraw.toml` in the design project holds the library, folders
  and Virtuoso access settings. Each design keeps
  `builds.json` and one manifest per build.
- **Build naming:** `vdraw build` never overwrites. If the renderer refuses an
  existing target (before any OA write), or the name was used by an earlier
  build, it takes the next free name (`_V2`, …).
- **Why:** removes repeated paths and the two-Python friction, keeps every
  build's input and outcome next to the design, and never overwrites a cell.

### 2026-10-14 One server port for all designs
- **Decision:** `vdraw serve` serves every design of a project on one port; the
  page has a design picker and the design is in the URL.
- **Why:** the user found switching ports per design awkward.

### 2026-10-14 Keep the built schematic open in Virtuoso
- **Decision:** after a verified build, `vdraw build` leaves the read-only
  window open (`[build] keep_window_open`, default true).
- **Why:** the user's request, so the result can be inspected right away.

### 2026-10-14 Device maps live in the project, inferred but never guessed
- **Decision:** `[devices.MODEL]` in `vdraw.toml`; only analogLib generics
  are built in. `vdraw init` infers maps from catalog or symbol pin names, and
  skips (with a reason) devices with bus pins or extra pins.
- **Why:** cross-PDK support without code changes (two PDKs name the
  substrate pin differently), no PDK names in the code (needed for an open-source
  release), and a wrong terminal map would silently mis-wire a device.

### 2026-10-14 Revisions move forward on every save, undo and redo
- **Why:** you and the LLM can edit the same design at once; a stale edit is
  refused instead of overwriting the other's work. Undo also bumps the revision,
  so an edit based on the undone state is refused too.

### 2026-10-14 Relative placement, and trunks that must be physically wired
- **Decision:** placement helpers express layout intent (beside, mirrored,
  aligned) instead of coordinates. `connect_net` with a trunk taps every pin onto
  the rail and refuses if any pin would be joined only by the rail's label.
- **Why:** the user wants placement and routing, not label connections. The
  first trunk attempt left pins "connected" only by the label, and the check
  could not tell. Re-applying a connection between already-wired pins once
  produced redundant stubs; that is now a no-op.

### 2026-10-14 The canvas reaches Virtuoso only through virtuoso-bridge
- **Decision:** a built-in backend on virtuoso-bridge (MIT) does symbol export,
  library creation, the verified build, image capture and symbol generation.
  The earlier external, private renderer and its manifest format are removed
  from this repository. A backend contract (`[backend] kind`) remains, so other
  tools can integrate the canvas later, not the other way round.
- **Why:** the user keeps that renderer private and wants the canvas
  self-contained and releasable.
- **Verified:** symbol export identical to the earlier cache; a build through
  the bridge passed all gates (162/162, grade match).

### 2026-10-14 Cross-PDK lessons from a second PDK
- **Technology library.** `technology_library` is the library *name* in the
  session, not its installed directory (which may carry a version
  suffix). The worker's error now lists likely names.
- **Pin leads.** A bipolar device's substrate pin can sit inside its own symbol
  box. A wire may cross a part's own box only on the lead from that part's pin,
  leaving in the pin's outward direction; every other crossing is still refused
  or reported.
- **Same netlist, different symbols.** The unchanged L3 netlist was drawn on
  the second PDK with relative placement, not copied coordinates, because pin
  positions differ between PDKs.
- **Images.** The Bridge's screenshot helper does not create its folder in
  local mode, so the worker saves the window image directly when Virtuoso runs
  on this machine and falls back to the helper otherwise.
- **Fit.** Virtuoso's fit is `schZoomFit(1.0 0.9)` on the current window;
  `hiZoomAbsoluteScale` is an absolute zoom, so some captures were tiny.
- **Cell release.** A build releases its cellview (`dbPurge` after save) so the
  cell is not left locked. Expressions sent to the Bridge must be a single
  form (`progn(...)`).

### 2026-12-02 No edit-mode changes when opening the built view
- **Decision:** the window left open after a build opens in the mode the
  cellview already has in memory (read-only when none), and vdraw never calls
  `geChangeEditMode`. This replaces "the window left open for the user is
  editable" of 2026-10-15.
- **Why:** the user found Virtuoso's modal "Change Edit Mode" dialog popping up
  again and again ("it is a bug"). CDS.log shows it each time a view is opened
  in a mode different from the one held in memory: vdraw left built views open
  in edit mode, so every later read-only open (other sessions, scripts, an
  agent opening it for review) raised the dialog and blocked the session until
  someone clicked it (a Bridge call timed out on it).

### 2026-10-15 "Verified" means usable, not only matching
- **Decision:** a build also proves the schematic can be used.
  - The window left open for the user is editable.
  - Virtuoso's check is clean.
  - When model files are configured, a DC operating point runs through
    Virtuoso (`vdraw sim`, run automatically by `vdraw build`).
- **Why:** the user found a built schematic "cannot be used". The cell itself
  was sound: it was editable, schCheck reported 0/0, its parameters were set,
  and it simulated, with an operating point consistent with hand analysis. But the window left open was read-only.

### 2026-10-15 Import keeps the drawing; grading uses the source's own netlist
- **Decision:** `vdraw import` copies a saved schematic as drawn (read-only
  on the source) and keeps the source's exported netlist as `reference.scs`.
  Labels drawn beside their wire are moved onto it. Rewiring is then ordinary
  editing.
- **Why:** existing designs, including labelled-stub ones, can be re-laid out
  with real wires, and the grade proves nothing changed electrically.
- **Verified:** `L9_DIFFPAIR_DEMO_V2` imported and rebuilt with identical
  placement, 162/162 grid steps and the same operating point. A hand-built
  amplifier cell (labelled stubs, a hierarchical sub-cell, design variables) imported clean,
  was rewired with real wires and built: 266/266, grade match.
- **Found on the way:** `t` is reserved in SKILL, so it cannot be a loop
  variable. The build's pin readback used it, which means no Bridge build with
  top-level pins had run before this; it is fixed. Trunks now end at their
  outermost tap, so Virtuoso shows no dangling rail end.

### 2026-10-15 Release preparation: own demo symbols, configurable generic library
- **Decision:** the public tree ships self-drawn demo symbols (library `demo`,
  plus pin symbols under `basic`) and an offline demo project. The library for
  generic parts and ground is `[project] generic_library` (default
  `analogLib`).
- **Why:** analogLib and basic geometry is Cadence's and cannot be shipped. A
  look-alike stored under the analogLib name would build in Virtuoso with wrong
  pin positions. Pin symbols are the exception: they connect only at their
  origin, so self-drawn ones place exactly like Virtuoso's.
- **Packaging:** the browser files moved into the package
  (`virtuoso_draw/web`). The Bridge worker runs as a stand-alone script, so
  the canvas's own site-packages never reach the Bridge's Python.
- **History:** the public repository starts from one commit made by
  `tools/export_release.sh`. It leaves out this log and the plan, which name
  sites, PDKs and the earlier private renderer.

### 2026-10-15 Renamed to Virtuoso Draw (`vdraw`)
- **Decision:** the user's choice. Package `virtuoso_draw`, command `vdraw`,
  project file `vdraw.toml`; the old project file and environment variable
  are still read, with a notice.
- **Note:** "Virtuoso" is a Cadence trademark; the README describes the tool
  as working with Cadence Virtuoso through virtuoso-bridge.

### 2026-10-15 Agents get typed tools; people review on the drawing
- **MCP server without a dependency.** `vdraw mcp` implements the protocol's
  stdio JSON-RPC core itself and runs the same command code in-process.
  File descriptor 1 is redirected to stderr while serving, because child
  processes (the PNG renderer) wrote straight into the protocol stream and
  broke it.
- **`vdraw describe`** turns the check into a to-do list with the action for
  each item; a test shows that applying the suggestions alone completes a
  drawing. Unconnected ground pins are pointed at their nearest ground
  symbol, not wired as one net, to keep the local-ground style.
- **Review comments** live next to the drawing (`comments.json`), pinned to a
  part, wire, net, pin or point, so they survive edits; the agent resolves
  them with a note. The schematic view in Virtuoso is not involved.
- **History is browsable,** and a restore is a new revision, so it can be
  undone like any edit.
- **A batch that changes nothing is accepted** (`unchanged: true`), not
  refused: a repeated `connect_net` on a wired net is not an error.
- **Best of several drawings:** correctness is a gate; readability is judged
  by an AI (or a person) with a written rubric on a contact sheet, with the
  metrics as evidence and tie-breakers.

### 2026-10-15 A geometry edit never changes connections
- **Found by** the offline stress driver: moving, rotating or mirroring a part
  sometimes split or joined nets (a rotated PMOS lost its body connection),
  and the batch was still accepted.
- **Decision:** connectivity is an engine guarantee, not a check the drawer
  must remember. For move, rotate, mirror, set_orientation, move_port and
  align, the engine compares which pins are joined before and after. A split
  net is re-joined with the router; if that fails, or if two nets would join,
  the batch is refused (`would_break_connection`) and the file is unchanged.
- **Why:** the user's requirement that connections stay stable whatever the
  drawer does; drawing quality may vary with the model, correctness may not.

### 2026-10-16 Private tool; no open-source release
- **Decision:** the owner's choice. Virtuoso Draw stays private.
- **Consequences:** the release checklist (licence, fresh-history export,
  public-asset rules) is shelved, not deleted; the export script and denylist
  stay as a guard in case code is ever shared. Work focuses on validation and
  everyday use. The demo symbols and offline demo remain useful for tests.

### 2026-10-16 Integrated into codify-virtuoso
- **Decision:** the owner's choice, now that both tools are private.
  codify-virtuoso gains a `virtuoso-draw-workflow` skill (merged into this
  repo's `virtuoso-draw` skill on 2026-10-17) and `scripts/workspace/create_vdraw_project.py`,
  which creates a vdraw project inside a Codify design workspace from its
  configuration. Virtuoso Draw itself stays a separate package that Codify
  calls; it does not import Codify.
- **Why:** one setup per workspace, the same library and Bridge identities,
  and agents routed to the right schematic workflow (manifest render versus
  explicit drawing).

### 2026-10-18 One cell per design; no `_V2` copies
- **Decision:** the owner's rule ("never" versioned cells in OA). `vdraw build`
  builds into the design's cell and a rebuild deletes and rebuilds the
  schematic vdraw built earlier for that design. A cell vdraw did not build is
  refused, not renamed around. Supersedes the 2026-10-14 automatic `_V2`
  naming.
- **Why:** one session left `CELL_V2` and `CELL_V3` copies next to
  their originals; nobody can tell such copies apart.
- **Consequences:** failed builds keep their evidence on the run root and in
  `builds.json`, not as OA cells. Only the schematic view is replaced; a
  symbol made with `vdraw symbol` stays.

### 2026-10-18 A build checks the drawing, not the circuit
- **Decision:** the owner's scope: drawing sets values, variables and
  connections; circuit operation is not its job. The DC operating point after
  a build is off by default (`[build] dc_check = true` turns it on); `vdraw sim`
  still runs it on request.
- **Why:** parameterized subcells (all sizes `pPar`) always failed the
  standalone DC check and were labelled `built_not_usable` although every build
  gate and the netlist grade passed; with undriven pins the voltages meant
  nothing anyway.

### 2026-10-18 `vdraw cdf`: parameters for drawn subcells
- **Decision:** a drawn cell that parents parameterize gets the base CDF of
  the cell it redraws with `vdraw cdf CELL --like LIB/CELL [--drop P ...]`.
- **Why:** the build sets instance parameters through the master's CDF; the
  first redraw of a parameterized hierarchy failed on every parameterized parent
  because the new cells had none. The originals had each been given a CDF by a
  hand-written SKILL script, so this is the second use of the same step.
- **Consequences:** only cells vdraw built are edited; an existing CDF is never
  replaced; the copied term order is checked against the symbol pins.

### 2026-10-19 Top-level pins connect through their whole figure, as in Virtuoso
- **Found** by a live build: a wire of net `vinp` passed over the figure of pin
  `vinn` (0.0625 from its origin). Virtuoso joined them; Virtuoso Draw, which
  connected pins only at their origin, did not, so the drawing passed and the
  build failed its net gate.
- **Decision:** connectivity joins a top-level pin to every wire touching its
  pin figure (the box from its pin symbol), with a `wire_touches_pin_figure`
  warning, so such a drawing shows the short before any build; the router
  treats pin figures of other nets as obstacles.

### 2026-10-19 Cell symbols are specs
- A cell's symbol is a small spec (style, label, side and slot per pin); the
  geometry is generated from it, for the editor and for Virtuoso alike.
  Pins keep their slot when others are added or removed, so parents stay
  wired; Virtuoso's copy is replaced only on request, the old one saved first.

### 2026-11-21 Preserve integer CDF values
- **Decision:** when applying schematic parameters, convert values declared
  as integer by the native CDF to integers before running callbacks. Passing
  the drawing's text value through unchanged can leave a parameterized symbol
  at its default terminal count, even when the intended count was supplied.
- Native saved-terminal and connectivity checks remain mandatory after a build.

## 2026-11-21 — Explicit physical pin access

Physical layout pins may declare `access` as a list of `left`, `right`, `top`,
and `bottom`. The builder passes these to the native pin's accessDir metadata.
This preserves an extraction boundary's edge direction instead of having an
EM solver interpret every pin as an internal area port. Omitting access keeps
the existing behavior, useful for an internal reference-ground contact.

## 2026-11-21 — Evaluate parameterized symbol variants natively

`vdraw master --parameters` evaluates the requested symbol in an unsaved
scratch schematic and caches the resulting native terminal geometry in the
calling project's symbol store. Variable-port components must use their real
parameterized master before placement; expanding a default symbol's terminal
list offline does not prove its geometry or native netlisting behavior.
The scratch schematic is closed without saving. Default symbol caches in
other projects remain unchanged.

## 2026-11-27 — Check before replacing a layout view

`layout build` runs its technology, via-definition and master checks before it
deletes the view it replaces, and each check must answer one 1/0 flag per
item. Twice, the first parent build after a sub-cell rebuild got a bare `t`
from Virtuoso for a check (right after its windows were closed) and failed
after the old view was already deleted. A reply of the wrong shape is now
retried once and otherwise raised, while the old view still exists.

Replacement now copies the in-memory layout to a uniquely named backup view
before deleting anything, records that identity immediately, and retains the
backup. Modified in-memory state is saved after that copy so closing does not
ask whether to save it. Only windows displaying the exact target view are
closed; other views of the cell remain open. Close results and the pre-close
modified/mode state are recorded. A unique-token echo after each close and
after deletion absorbs unexpected replies before another operation proceeds.
The original source of the intermittent extra reply remains unproven.

Creation and saved-layout comparison run inside the recovery boundary. Any
failure after replacement starts attempts restoration from the backup and
checks the restored readback against the backup, ignoring object enumeration
order. A recovery failure is reported separately with the retained backup
identity. This also covers a deletion call that fails after removing the view.
The CLI supplies its technology cache path so the worker performs the same
via-box comparison before committing the replacement outcome.

Live verification on 2026-11-27: parent → sub-cell → parent rebuilt with equal
saved geometry. The sub-cell rebuild marked the open parent modified in mode
`a`; saving before close produced a successful close with no stray response.
An intentionally injected creation failure after deletion restored the target
and its readback matched the backup. Offline regression tests cover preflight
preservation and recovery on deletion, creation, readback and comparison
failures. No DRC/LVS or electrical behavior is established by these checks.


## 2026-11-30 — One user-wide viewer entrance

The viewer uses one loopback port from user configuration (8765 by default),
rather than project ports: concurrent projects need one stable bookmark.
Project IDs travel in each tab's requests rather than a shared cookie, preserving
project identity across parallel sessions with duplicate cell names. Checkpoints
are immutable sidecars in the consuming project, written only by CLI writers;
the viewer never creates design snapshots and has no bridge dependency. This
keeps PDK-derived data within the project's existing storage boundary without
creating extra OA views or changing the layout format.

### 2026-12-17 Public under MIT
- **Decision:** the owner's choice. Virtuoso Draw is public under the MIT
  licence, with a fresh history; this reverses "Private tool; no open-source
  release" (2026-10-16).
- **Why:** the earlier history held PDK-derived and site-specific material, so
  it was withdrawn rather than cleaned commit by commit.
- **Consequences:** tests use made-up devices, layers and values only; real-PDK
  checks stay in private projects. The release denylist lives outside the
  repository (`RELEASE_DENYLIST`).
