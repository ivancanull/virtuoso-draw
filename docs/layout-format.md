# Layout format

Virtuoso Draw draws layouts the way it draws schematics: the layout is data, an
agent or a person edits it, the canvas shows it, a check runs offline, and
`vdraw layout build` creates exactly that layout in Virtuoso and reads it back.

This document defines the layout file and the build plan. The layout tool is
being built case by case (see *Status*); a section the builder does not support
yet is refused, never skipped.

## Layout file (`designs/<CELL>/layout.json`)

```json
{
  "format": "virtuoso-draw-layout/1",
  "cell": "L6_NPN",
  "view": "layout",
  "source": {"schematic": "L6_NPN/schematic", "hash": "sha256:..."},
  "units": "um",
  "instances": [
    {"name": "Q1", "master": "TECHLIB/npn/layout", "params": {"w": "1u"},
     "terms": {"c": "out", "b": "in", "e": "gnd"},
     "placement": {"xy": [0, 0], "orientation": "R0"}}
  ],
  "routing": {
    "rects": [{"id": "r1", "net": "gnd", "layer": "M2", "box": [[-6, -8], [6, -6]]}],
    "paths": [{"id": "p1", "net": "out", "layer": "M1", "width": 0.4,
               "points": [{"instance": "Q1", "pin": "c"}, [0, 5.0], [8.0, 5.0]]}],
    "vias":  [{"id": "v1", "net": "gnd", "def": "M1_M2", "xy": [0, -7.0], "rows": 2, "cols": 2}]
  },
  "pins": [{"net": "out", "layer": "M1", "box": [[7.6, 4.8], [8.4, 5.2]], "direction": "output"}],
  "constraints": [],
  "revision": 1
}
```

| Field | Meaning |
| --- | --- |
| `format` | Always `virtuoso-draw-layout/1`. |
| `cell`, `view` | The target cellview; `view` defaults to `layout`. |
| `source` | Optional: the schematic this layout implements, and its hash. Connectivity is graded against it. |
| `units` | Always `um`. Every coordinate and width lies on the project's manufacturing grid (`[layout] grid`). |
| `instances[]` | PCell or fixed-cell instances: `master` is `lib/cell/view`, `params` are CDF values, `terms` map each terminal to its declared net. |
| `routing.rects[]` | `id`, `layer`, optional `purpose` (default `drawing`), `box` as two corners, optional declared `net`. |
| `routing.paths[]` | `id`, `layer`, `width`, `points`; an end may be `{"instance", "pin"}`, which follows the pin (from L4). Optional `end` (`truncate`, the default, or `extend`: half the width past each end point) and `net`. Manhattan only: segments horizontal or vertical, every point a real corner, and half the width on the grid so every edge is. |
| `routing.vias[]` | `id`, `def` (a standard via definition of the technology), `xy` (centre of the cut array), optional `rows`/`cols` (default: the definition's) and `net`. R0 only. Its cuts and metal boxes are computed from the definition (`vdraw layout setup` reads them from Virtuoso). |
| `pins[]` | Top-level pins: `net` (the pin name), `layer`, `box`, `direction` (`input`, `output`, `inputOutput`). Built as the metal (drawing), the pin figure (pin purpose) with its terminal, and the name as text on the label purpose at the box centre: the text LVS reads as the port (LVS decks commonly read port names from text on the label purpose, not the pin purpose). |
| `constraints[]` | Reserved for design constraints (symmetry, net width, matched length, alignment, keep-out). A kind without a checker is kept and reported as "declared, not checked". |
| `revision` | Moves forward on every save. Unknown fields are preserved. |

Layer and via names come from the technology; the project's bring-up records
which exist. Nothing PDK-specific is built into the code.

## Routing: the LLM decides, the router draws

A layout may carry a `route` list of connections. Each joins two endpoints of one
net on **one** metal layer:

```json
"route": [
  {"id": "a1", "net": "a", "layer": "M1", "from": {"via": "va1"}, "to": {"via": "va2"}},
  {"id": "o1", "net": "out", "layer": "M2", "width": 0.4, "from": {"pin": "OUT"}, "to": {"via": "v_out"}}
]
```

Endpoints are `{"via": ID}` (the via must join that layer), `{"pin": NET}` (a
top-level pin on that layer), `{"instance": NAME, "terminal": T, "index": i}` (a
device pin figure on that layer; `index` picks one of several, e.g. a gate's two
poly ends) or `{"xy": [x, y]}`. Device shapes are obstacles; a device shape that
touches one of its own pin figures carries that terminal's net.
Every layer change is a via the LLM or the designer places: in analog layout a
via's position and cut count set parasitics, current capacity and symmetry, so
**the router never adds vias**.

`vdraw layout route CELL [--only a1,o1]` routes the connections in order. Each
is an A* search on that layer's tracks (pitch = minimum width + minimum spacing,
plus the endpoints' own coordinates) with a cost per bend. Other nets' shapes on
the layer, and shapes without a declared net, are obstacles grown by the
width-dependent minimum spacing and half the wire width, so the centre line found
keeps its distance. Width (default: the layer's minimum, half on the grid) and
spacing come from `vdraw layout setup`; the router uses the rules to route, it
does not check them (Calibre does).

A routed connection becomes a path in `routing.paths` with `"routed": ID` and
the hash of its intent; the check reports a connection that is not routed, or
whose path is stale because the connection or an endpoint moved. Rerouting
replaces only router paths, never hand-drawn ones; the same intent always gives
the same layout.

Every connection gets a receipt: the length, bends and detour (length / direct
Manhattan distance), or a refusal with the problem, the blocking shapes and a
fix. A route longer than `max_detour` (default 2) times the direct distance plus
two tracks is refused, not returned: on an analog net a long detour is a
different circuit, so the LLM should cross on another layer or move an endpoint.
The canvas shows connections still to route as dashed flight lines and a Route
list with each connection's state.

## Nets: declared and derived

A shape's `net` is what the author meant. The check derives the real net from
geometry (same-layer overlap and abutment, vias between their two layers,
instance pin shapes) and reports every difference as an open or a short with
its layer and location. Width and spacing rules are not checked offline;
Calibre DRC is the authority.

## Build plan (`virtuoso-draw-layout-build/1`)

What a backend builds: `library`, `cell`, `view`, `grid`, and the resolved
`rects`, `paths`, `vias`, `instances` and `pins` (instance pin references
replaced by coordinates), plus `provenance` (layout hash). The plan is refused
while the offline check fails.

## Build gates

- The target layout view must not exist, unless it is the design's own earlier build.
- Every shape is created (a refused layer or via definition fails the build).
- The saved layout is read back and must equal the plan: same objects, layers,
  purposes, boxes, points, widths, via definitions, cut arrays and placements,
  compared on the manufacturing grid. Anything extra or missing fails.

## Canvas

`vdraw layout open CELL` shows the layout in the browser: layers in colour
(`[layout.colors]` in `vdraw.toml` overrides the default palette), layer
visibility, hover details, the check result, and after a build the read-back
shapes overlaid on the drawing. Shapes are drawn on one canvas, one path per
layer, skipping what is off screen; above 3000 shapes pan and zoom move a cached
bitmap and redraw sharply once the motion stops.

Both canvases share a design browser (`browser.js`; `o` opens it, `[` `]` step):
a searchable grid of thumbnails (name, layer or device), filtered by state and
drawn only as cards scroll into view. The server keeps one card per design and
re-reads a design only when its files change.

## Commands

```bash
vdraw layout setup          # Virtuoso, once: grid, layers and via definitions into <symbols>/_layout/tech.json
vdraw layout check CELL     # offline: structure, grid, supported sections
vdraw layout open CELL      # canvas: http://127.0.0.1:<port>/layout.html?design=CELL (?static=1 for pictures)
vdraw layout build CELL     # Virtuoso: create, read back, compare, capture (a rebuild replaces only its own build)
vdraw layout route CELL     # offline: route the `route` connections into routing.paths, with receipts
```

## Status

| Case | Content | State |
| --- | --- | --- |
| L1 | rect | verified 2026-11-05: built, read back equal; unknown layer refused before anything is created |
| L2 | path | verified 2026-11-05: Manhattan, `truncate`/`extend` (OA `truncateExtend`/`extendExtend`), width and points read back equal |
| L3 | via | verified 2026-11-05: standard vias (cut rows/columns), each saved via box equal to the geometry vdraw draws; `vdraw layout setup` caches grid, layers and via definitions |
| L4 | PCell instance | verified 2026-11-06: geometry and pins from Codify's layout inventory (`<symbols>/_layout/devices`), any orientation; each saved instance box equals vdraw's geometry |
| L5 | top-level pin | verified 2026-11-06: metal on drawing, pin figure on the pin purpose with its terminal, port name as text on the label purpose (what LVS reads) |
| L6 | inverter, Calibre DRC + LVS | passed 2026-11-06: INV (NMOS + PMOS PCells, routed) DRC clean, LVS CORRECT against the vdraw-built schematic |
| R1 | router: connections between LLM-placed vias and pins | verified 2026-11-05: R1_TWO_NETS routed (detour around another net, crossing on the other layer) and built equal; pins are routed offline, built from L5 |
