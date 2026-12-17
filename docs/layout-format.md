# Layout format

Virtuoso Draw draws layouts the way it draws schematics: the layout is data, an
agent or a person edits it, the canvas shows it, a check runs offline, and
`vdraw layout build` creates exactly that layout in Virtuoso and reads it back.

This document defines the layout file and the build plan. See [Status](#status)
for the scope of each check.

## Layout file (`designs/<CELL>/layout.json`)

The following synthetic example connects a pad to a pin with one path. Use the
layer names and manufacturing grid from your project.

```json
{
  "format": "virtuoso-draw-layout/1",
  "cell": "LINK",
  "view": "layout",
  "units": "um",
  "instances": [],
  "routing": {
    "rects": [{"id": "pad", "net": "OUT", "layer": "M1", "box": [[0, 0], [1, 1]]}],
    "paths": [{"id": "link", "net": "OUT", "layer": "M1", "width": 0.4,
               "points": [[0.5, 0.5], [4.5, 0.5]]}]
  },
  "pins": [{"net": "OUT", "layer": "M1", "box": [[4, 0], [5, 1]], "direction": "output"}],
  "constraints": [],
  "revision": 1
}
```

| Field | Meaning |
| --- | --- |
| `format` | Always `virtuoso-draw-layout/1`. |
| `cell`, `view` | The target cellview; `view` defaults to `layout`. |
| `source` | Optional metadata identifying a reference schematic and its hash. Use the project's LVS flow for electrical comparison. |
| `units` | Always `um`. Every coordinate and width lies on the project's manufacturing grid (`[layout] grid`). |
| `instances[]` | PCell or fixed-cell instances: `master` is `lib/cell/view`, `params` are CDF values, `terms` map each terminal to its declared net. |
| `routing.rects[]` | `id`, `layer`, optional `purpose` (default `drawing`), `box` as two corners, optional declared `net`. |
| `routing.paths[]` | `id`, `layer`, `width`, explicit `[x, y]` pairs in `points`, optional `end` and `net`. Use horizontal or vertical segments and a corner at every intermediate point. Half the width must lie on the grid. Ends default to `truncate`. Use `extend` for an extra half-width at each end. |
| `routing.polygons[]` | `id`, `layer` and at least three on-grid points. |
| `routing.vias[]` | `id`, `def` (a standard via definition of the technology), `xy` (centre of the cut array), optional `rows`/`cols` (default: the definition's) and `net`. R0 only. Its cuts and metal boxes are computed from the definition (`vdraw layout setup` reads them from Virtuoso). |
| `pins[]` | Top-level pins: `net` (the pin name), `layer`, `box`, `direction` (`input`, `output`, `inputOutput`). Built as the metal (drawing), the pin figure (pin purpose) with its terminal, and the name as text on the label purpose at the box centre: the text LVS reads as the port (LVS decks commonly read port names from text on the label purpose, not the pin purpose). |
| `constraints[]` | The offline checker lists the declared kinds under `constraints_declared_not_checked`. Verify these constraints separately. |
| `revision` | Moves forward on every save. Unknown fields are preserved. |

Layer and via names come from the technology; the project's bring-up records
which exist. Nothing PDK-specific is built into the code.

## Routing

A layout may carry a `route` list of connections. Each joins two endpoints of one
net on **one** metal layer:

```json
"route": [
  {"id": "a1", "net": "a", "layer": "M1", "from": {"via": "va1"}, "to": {"via": "va2"}},
  {"id": "o1", "net": "OUT", "layer": "M2", "width": 0.4, "from": {"pin": "OUT"}, "to": {"via": "v_out"}}
]
```

Endpoints are `{"via": ID}` (the via must join that layer), `{"pin": NET}` (a
top-level pin on that layer), `{"instance": NAME, "terminal": T, "index": i}` (a
device pin figure on that layer; `index` picks one of several, e.g. a gate's two
poly ends) or `{"xy": [x, y]}`. Device shapes are obstacles; a device shape that
touches one of its own pin figures carries that terminal's net.
Place vias explicitly at layer changes. The router keeps the designer's
choice of via position and cut count.

`vdraw layout route CELL [--only a1,o1]` routes the connections in order. Each
is an A* search on that layer's tracks (pitch = minimum width + minimum spacing,
plus the endpoints' own coordinates) with a cost per bend. Other nets' shapes on
the layer, and shapes without a declared net, are obstacles grown by the
width-dependent minimum spacing and half the wire width, so the centre line found
keeps its distance. Width (default: the layer's minimum, half on the grid) and
spacing come from `vdraw layout setup`. Use the project's DRC flow to check
the completed layout.

A routed connection becomes a path in `routing.paths` with `"routed": ID` and
the hash of its intent; the check reports a connection that is not routed, or
whose path is stale because the connection or an endpoint moved. Rerouting
replaces only router paths, never hand-drawn ones; the same intent always gives
the same layout.

Every connection gets a receipt: the length, bends and detour (length / direct
Manhattan distance), or a refusal with the problem, the blocking shapes and a
fix. A route longer than `max_detour` (default 2) times the direct distance plus
two tracks is refused. Adjust the endpoints or choose a different layer.
Set `max_detour` on the connection if the longer route is intentional.
The canvas shows connections still to route as dashed flight lines and a Route
list with each connection's state.

## Net declarations and connectivity

Use `net` to declare routing intent. The offline check resolves declared
route endpoints and flags missing or stale generated paths. It does not
extract a netlist from all shapes. Verify opens, shorts and schematic
equivalence separately with the project's connectivity and LVS checks.

## Build plan (`virtuoso-draw-layout-build/1`)

The backend receives `library`, `cell`, `view`, `grid`, resolved `rects`,
`paths`, `polygons`, `vias`, `instances`, `labels` and `pins`, plus
`provenance` (layout hash). The plan is refused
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

| Stage | Coverage | Evidence |
| --- | --- | --- |
| `layout check` | Structure, grid, instance and via definitions, generated routes and ground | Issues and unchecked constraints |
| `layout build` | Target identity, technology, creation and saved geometry | Build record, plan and readback |
| Project DRC | Manufacturing rules | DRC report for the selected view |
| Project LVS | Electrical equivalence to the chosen schematic | LVS report for that layout and schematic |
