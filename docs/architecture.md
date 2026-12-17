# Architecture

Virtuoso Draw lets an LLM (or a person) place and route an analog schematic
offline, check it, and then build exactly that drawing in Cadence Virtuoso in a
single verified step. This document describes the pieces, the file formats and
the rules they share. Commands are in [usage.md](usage.md).

## Components

```
reference.sp ──from_spice──► place template
                                  │ (LLM chooses layout)
                                  ▼
               circuit.json ◄──── edit (actions) ◄──── LLM / browser
                    │
              check / readback ──► derived netlist, issues, PNG
                    │
              grade vs reference.sp
                    │
              build plan (export_virtuoso)
                    │
         backend: virtuoso-bridge worker ──► Virtuoso OA cell, verified + netlist + image
                    │
              grade the exported netlist vs reference.sp
```

| Part | Role |
| --- | --- |
| `model.py` | Wire-end references (pins and top-level pins), pin table with outward directions, grid helpers |
| `geometry.py` | Symbol loading and the eight Virtuoso orientation transforms |
| `connectivity.py` | Derives nets from geometry with Virtuoso's rules; drawing checks; comparison with declared terms |
| `edit.py` | Edit engine: atomic action batches, receipts, revisions, wires that follow moved parts, placement helpers, undo/redo |
| `route.py` | Orthogonal router for `connect`: straight/L/Z paths, T-joins; refuses unsafe paths and names the obstacle |
| `query.py`, `readback.py` | Read-only answers: pins, instances, nets, check; netlist JSON/text and PNG |
| `export_virtuoso.py` | Canvas circuit → backend-neutral build plan |
| `spice.py`, `grade.py`, `from_spice.py` | Netlist reading, name-insensitive grading, task scaffolding |
| `devices.py`, `pdk.py` | Device maps from `vdraw.toml`; PDK bring-up and checks |
| `backends/` | Virtuoso access. `bridge_worker.py` runs in the virtuoso-bridge Python: symbol export, library creation, build with verification, image capture, symbol generation |
| `cli.py` (`bin/vdraw`) | The `vdraw` command |
| `server.py`, `web/` (inside the package) | Local server (all designs on one port, live reload, action API, preview) and the browser editor |
| `skills/virtuoso-draw/` | Instructions for an LLM session |

Dependencies are listed in the README. The only Cadence-side dependency is
virtuoso-bridge (MIT) and a running Virtuoso session.

## File formats

### Circuit file (`circuit.json`)

- `instances[]`: `name`, `lib`, `cell`, `view`, `terms` (terminal → declared
  net), `params`, `placement.xy` and `placement.orientation`.
- `ports{}`: top-level pins, `name → {net, direction, placement}`. The pin name
  equals its net name.
- `routing.wires[]`: `id`, optional `net`, and `points`. A point is `[x, y]` or,
  at a wire end only, a reference `{"instance", "terminal"}` or `{"port"}` that
  follows the pin when it moves.
- `routing.labels[]`: `id`, `net`, `xy` (on a wire), `height`.
- `revision`: moves forward on every save, undo and redo.
- Unknown fields are preserved.

All coordinates are Virtuoso schematic units on the 0.0625 grid.

History lives next to the file in `.<name>.history/undo` and `/redo`.

### Symbol cache

`<root>/<lib>/<cell>/<view>.json`, exported read-only from Virtuoso, holding
shapes, labels, pin boxes and centres, and the box. It is PDK- and
Cadence-derived content: keep it out of Git.

### Build plan (`virtuoso-draw-build/1`)

What a backend builds:

- `library`, `cell`, `view`
- `instances` with placement and params
- `ports` with placement
- `wires`: resolved on-grid point lists
- `labels`: `net`, `xy`, and the `wire` and `segment` they sit on
- `provenance`: circuit and symbol hashes

The plan is refused while the vdraw check fails.

## Shared rules

- **Orientation.** One table, mirror before rotation, in `geometry.py` and
  `virtuoso_draw/web/geometry.js`. It is verified against `dbTransformPoint` for all eight
  orientations, and a test keeps both copies identical.
- **Connections (Virtuoso semantics).**
  - A wire end connects to any wire it touches, at a corner or a T.
  - A pin connects only at a wire end.
  - Touching pins connect; crossing wires do not.
  - Labels, top-level pins and global terminals (`gnd!`) with the same name are
    one net.
  - Trunks drawn by `connect_net` must be joined to every pin by wires, not
    only by name.
- **Top-level pins** connect at the pin origin. Their outward wire direction is
  E for ipin, W for opin and S for iopin at R0.
- **Correctness.** A drawing is correct when every terminal's drawn net joins
  exactly the terminals its declared net joins. Against a reference netlist, it
  is correct when the device/net graphs are isomorphic (names ignored, ground
  fixed).
- **Build gates (bridge backend).**
  - The target schematic must not exist.
  - Zero schCheck warnings.
  - Saved placement, terminal nets and pin nets equal the plan.
  - Parameters equal, or the same number written differently (`0.6` =
    `600.0m`).
  - Saved wires cover exactly the planned grid steps.
  - The netlist exports, and Virtuoso Draw then grades it against the reference.


## Persistent viewer

`hub.py` owns the user registry, fixed-port configuration and detached process
lifecycle. Registry changes and daemon starts/stops use file locks; registry
updates and checkpoints use atomic replacement. The loopback HTTP hub dispatches
each request by a stable project ID derived from its absolute root. Browser API
and SSE requests carry that ID, so tabs with identical cell names in different
projects cannot cross. Project registry objects are shared across requests to
retain schematic edit locks and preview caches. Configuration loading here does
not initialize the bridge. The home activity API reads drawing/build/checkpoint
files; CLI writers create immutable checkpoint sidecars in their own project.
Layout snapshots and retained versions use the same canvas and offline geometry
as the live view. Existing single-file/project server constructors remain for
embedded use and tests. The hub changes no OA view or layout data format.
