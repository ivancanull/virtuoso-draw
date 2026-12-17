# Development plan

Last updated 2026-10-14 (items 1 and 2). Current focus: **core function**. That means making the
single-agent loop (netlist → drawing → check → Virtuoso build → grade) easy and
dependable. Multi-agent drawing and other extensions are recorded under
[Deferred](#deferred) and are not being worked on.

## Status

| Area | State | Evidence |
| --- | --- | --- |
| Symbol geometry matches Virtuoso | Done | 61/61 pins and all 8 orientations against `dbTransformPoint` |
| Canvas drawing and checks | Done | X8 test bench: 61/61 terminals |
| Edit engine (actions, receipts, undo, wires follow parts, router) | Done | `tests/test_edit.py` |
| Browser editing | Done | `tools/browser_check.mjs`: 10/10 |
| Explicit placement-and-routing build in Virtuoso | Done | L1–L7: all gates verified, exact wire coverage |
| Top-level pins and hierarchy | Done | L6 core, generated symbol, L6 test bench |
| Drawing from a netlist and grading | Done | L1–L7 match on the canvas and in Virtuoso; L7 drawn blind |
| One `vdraw` command (core item 1) | Done 2026-10-14 | L8 RLC drawn and built with `vdraw` only (80/80, grade match); L1 rebuilt as `L1_RC_LOWPASS_V2` by automatic renaming |
| Device maps in `vdraw.toml`, PDK bring-up (`init`, `setup`, `devices`) | Done 2026-10-14 | First PDK's catalog inferred (matches the hand map); a second PDK's project initialised |
| Placement helpers (near, mirror_of, align, pin_at to, connect_net with trunk) | Done 2026-10-14 | `L4H_OTA_RELATIVE` |
| LLM skill (`skills/virtuoso-draw`, linked into `~/.claude/skills`) | Done 2026-10-14 | Blind agent drew and built L10 from the skill alone |
| Revision check for editing one design from two places | Done 2026-10-14 | `stale_revision` test; browser reloads |
| Cross-PDK build on a second PDK | Done 2026-10-14 | The unchanged L3 netlist drawn with relative placement and built: 107/107, grade match |
| One server port for all designs; build window kept open | Done 2026-10-14 | 10 designs on one port with a picker; L9 capture left open |
| Self-contained Virtuoso backend on virtuoso-bridge; no external renderer | Done 2026-10-14 | Bridge-exported symbols identical to the cache; L9 rebuilt as `L9_DIFFPAIR_DEMO_V2` (162/162, grade match); `vdraw symbol` generates symbols |
| Import an existing schematic (core item 7) | Done 2026-10-15 | L9 round trip identical (162/162, same operating point); a labelled-stub amplifier cell imported, rewired with real wires and built (266/266, grade match) |
| Usability check (editable window, DC operating point) | Done 2026-10-15 | L3 on one PDK; L4, L8, L9 on another |
| Agent and reviewer interfaces | Done 2026-10-15 | `vdraw mcp` (20 tools, inline images), `vdraw describe`, review comments, history slider and restore, reference netlist linked to the drawing; `tests/test_interactive.py`; browser test 16/16 |
| Best of several drawings | Done 2026-10-15 | `vdraw score --sheet`, judging rubric in the skill |
| Hierarchy from netlists | Done 2026-10-15 | `vdraw new --subckt`, provisional symbols recreated identically in Virtuoso (Virtuoso side to be validated) |
| Automatic symbol export (core item 2) | Done for the command line | `vdraw new --from` exported the inductor symbol; the browser path still refuses with the missing name |

The test circuits and results are kept in a private design project.

## Core work, in priority order

Each item has a done-when condition. Do them in order unless one blocks.

1. **[Done 2026-10-14] One `vdraw` command driven by the project config.**
   - Subcommands: `new CELL --from ref.sp`, `open CELL`, `check CELL`,
     `image CELL`, `grade CELL`, `build CELL`.
   - The project TOML gives the symbol root, library and backend settings, so
     no command repeats paths.
   - `build` does export → render → capture → grade. On a failed build it
     allocates a fresh cell name (`_V2`, …) instead of overwriting.
   - Done when L1–L7 can be rebuilt from scratch with only `vdraw` commands,
     and the usage guide shrinks to one page.
2. **[Done for the command line] Automatic symbol export.** Remaining: the browser and server path.
   - `place` (and `new --from`) export a missing master read-only through the
     backend, then continue.
   - Done when placing a never-used PDK device works without a manual step.
3. **[Done 2026-10-14] Instructions for the LLM (a skill file).** A fresh agent given only the skill drew
   L10 (cascode mirror) and built it: 29/29, 259/259, grade match, no refusals. Its 13 feedback points were folded
   back in, including the `vdraw master` command, vertical labels and carried-over sizes.
   - The workflow, the action reference, and the style rules from analog-canvas:
     supply on top, local grounds, mirrored pairs, centred tail,
     compensation in its own corridor.
   - The loop: check → image → grade → build, plus the pitfalls.
   - Done when a fresh session draws a new reference netlist to a Virtuoso
     `match` using only the skill.
4. **[Done 2026-10-14] Placement helpers.** L4 redrawn with only M1 absolute (`L4H_OTA_RELATIVE`): two batches,
   42/42, built 311/311, grade match.
   - `place` relative to another part (`above`, `below`, `left_of`, `right_of`,
     with a gap).
   - `mirror_of` (a symmetric pair about an axis), and `align` along an axis.
   - `connect_net`: wire all pins of a net, a trunk with T-joins.
   - Done when L4 can be drawn without any absolute coordinates except the
     first part.
5. **Parameter values in stored form.**
   - **[Done 2026-10-14]** The bridge backend accepts SI-equivalent values
     (`0.6` = `600.0m`).
   - Done when `vdc 0.6` builds on the first attempt.
6. **Close the cellview after render.**
   - **[Done 2026-10-14]** Bridge builds leave no lock; the read-only window
     stays open.
   - Done when a capture after a build shows the cell read-only.
7. **[Done 2026-10-15] Import an existing Virtuoso schematic** (`vdraw import`) through the bridge backend
   (read placement, wires and labels into a circuit file). The earlier
   readback-file importer was removed with the external renderer.
   - So existing designs (including labelled-stub ones) can be re-laid out with
     real wiring.
   - Done when one existing amplifier test bench is imported, rewired, graded as
     unchanged, and rebuilt under a new name.
8. **Hardening.**
   - **[Done 2026-10-15]** A test that runs a scaffolded task end to end
     offline (`tests/test_demo.py`).
   - Grader support for any further device families as they are added.

## Open-source release (published 2026-12-17)

Release only `virtuoso-draw`. The design projects and anything
PDK-derived stay private. `tools/export_release.sh DEST` makes the public
tree: the committed files minus the internal records (this plan, the decision
log), checked against a private denylist (`RELEASE_DENYLIST`, kept outside the
repository), as a new repository with
one commit, with the tests run in the export.

| Prerequisite | State |
| --- | --- |
| No PDK or Cadence content in the repo | Done 2026-10-15: no exported symbols, evidence or screenshots are tracked; the export refuses on site patterns |
| A generic symbol set | Done 2026-10-15: `examples/symbols` (`demo` parts and devices, pin symbols), self-drawn by `tools/make_demo_symbols.py`; `[project] generic_library` selects it |
| Device maps in configuration, not code | Done 2026-10-14 |
| Fresh history | Done 2026-10-15: `tools/export_release.sh` |
| No site paths in code or public docs; an example `vdraw.toml` | Done 2026-10-15: `examples/demo/vdraw.toml` |
| Offline quick start, and a test for it | Done 2026-10-15: `examples/demo`, `tests/test_demo.py` (42/42, grade match) |
| Packaging | Done 2026-10-15: `pyproject.toml` (`pip install .` gives `vdraw`; web assets inside the package) |
| CI | Open: run `pytest` on push (GitHub Actions) once the public repository exists |
| A licence of our own, third-party notices | Done 2026-12-17: MIT (`LICENSE`). No analog-canvas code was copied (credit it as inspiration); virtuoso-bridge is MIT and is not bundled |
| Approvals | **Open:** the foundry PDK agreement, only for any Virtuoso screenshots of PDK devices |

Promotion video: about 60 s, recorded automatically.
- Drive headless Chrome over the DevTools protocol, capture frames while the
  agent draws step by step, and assemble them with ffmpeg.
- Storyboard: netlist → scaffold → placement → routing → check badge → grade →
  `vdraw build` → Virtuoso window → grade match.
- Use analogLib-only or open-PDK circuits for anything public.

## Known issues

- The exporter adds net-name labels to nets the drawing left unnamed. They are
  correct but visible in Virtuoso.
- Some crossings are unavoidable (L5 bias line under M5). They are plain
  crossings with no dot.
- The stored-value rewriting in `from_spice` covers the cases seen so far: sub-1
  voltages and `k`.
- Two Python environments are still installed (system and Bridge venv), but
  `vdraw` hides this.
- Virtuoso images are grabbed from the screen, so a window lying over the
  Virtuoso window (on the same VNC display) can appear in the image.
- `vdraw sim` has no way yet to give design variables values, so cells that
  use them cannot be checked stand-alone.
- `vdraw symbol` would generate an empty symbol for a design without
  top-level pins; it now refuses. One empty symbol was made for L10 in the
  scratch library before the guard.

## Deferred

Recorded for later; not part of the current focus.

### Multiple agents drawing

The canvas allows parallel drawing that a Virtuoso session cannot. SKILL runs one
call at a time, each session needs its own license, and cellviews lock. Canvas
files are independent and need no license. Patterns:

- **One cell per agent.** Split by hierarchy; pins define the interfaces.
- **Several drafts, keep the best.** N agents draw the same netlist; grade
  each, score readability, build the best.
- **Drawer and reviewer.** One agent edits; another reads the image and
  issues and proposes fixes.
- **Several agents on one file.**

Prerequisites:

1. A revision number on the circuit file that every edit must match, so stale
   edits are refused (as analog-canvas's `expectedRevision`), plus a per-agent
   action log.
2. A readability score: crossings, bends, wire length, symmetry, label
   clearance.
3. A symbol made from a pin list before the cell is drawn (via the Bridge), so a
   parent and its children can be drawn in parallel.
4. A build queue, so all Virtuoso builds go through one session in order.

### Virtuoso draft mode through the Bridge

- Open a scratch cellview in a scratch library and keep it in memory.
- Apply action batches in one call, `schCheck` without saving, and read
  connectivity from the instance terminals.
- Discard with `dbPurge` and replay the log for undo. Commit through the verified
  renderer.
- Benefits: PDK truth (symbols, stored values) without a cache, and editing of
  existing schematics.
- Costs: it occupies the user's session unless the agent has its own session
  and license.
- Revisit once a dedicated agent session is available. Measure the Bridge
  round-trip time first.

### Other

- **Browser:** a part palette, a properties panel, and adding pins from the GUI.
- **MCP server** exposing place, connect, check, image and build as agent tools.
- **Batch benchmark** of netlist-to-drawing tasks with automatic grading, as
  analog-canvas does in batch.
- **Porting between PDKs** by remapping masters (from one PDK to another), then
  re-routing.
- **Overlaying** an agent's change on the previous drawing for review.
