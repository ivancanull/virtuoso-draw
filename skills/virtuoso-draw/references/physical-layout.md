# Physical layout workflow

Use this workflow for `virtuoso-draw-layout/1` data. The detailed schema remains
in `docs/layout-format.md` in the Virtuoso Draw checkout; inspect the installed
command help before relying on a newer subcommand.

## Establish the contract

- Work from the project containing `vdraw.toml`; read its `designs`, symbol
  cache, run root, technology grid, layer, and via settings.
- Read the existing explicit OA cell/view and schematic interface before
  deriving a layout. Import an existing layout with
  `vdraw layout import LIB/CELL/VIEW --name DESIGN`; do not infer the source
  from an open window.
- For PCells, use the evaluated layout inventory captured for the explicit PDK
  parameters. It supplies the instance box, terminal pin figures, flattened
  shapes, and layer-purpose pairs used by offline connectivity checks.
- When combining existing implemented modules, retain their named layout views
  as hierarchical instances unless the task requires flattening. Place and
  connect them at the parent level; preserve their internal geometry.

## Author and review

`designs/<DESIGN>/layout.json` declares the target cell/view, source schematic
identity when applicable, instances, routing shapes, standard vias, pins, and
constraints. Coordinates and every shape edge must lie on the manufacturing
grid.

- The designer chooses device placement, metal layers, widths, via positions
  and cut arrays, symmetry, current capacity, and parasitic tradeoffs.
- `route` entries are deterministic, single-layer connection intents. Run
  `vdraw layout route DESIGN`; the router may add Manhattan paths but never
  vias. Review every length, bend, detour, or refusal receipt.
- Use `vdraw layout ground DESIGN` only for declared ground-ring or mesh
  generators. Review density warnings and the generated shapes.
- Run `vdraw layout open DESIGN` and inspect layer visibility, hierarchy,
  connectivity overlays, readback overlays, and unresolved comments. An
  offline pass does not establish electrical performance or signoff.

## Align tiled ground across modules

When modules share a tiled ground region, align tile edges across their
boundaries before routing and building. Manufacturing-grid placement alone
does not ensure alignment: equal tile pitches can still have different origins.

- Read the saved tile master dimensions, array origins, pitches, and module
  transforms. Choose an explicit reference module's ground lattice; do not
  infer it from screen pixels or hard-code a previous design's pitch.
- Transform tile geometry into parent coordinates, including rotation and
  mirroring. For a rectangular lattice, a 90-degree rotation exchanges its
  axes. Align compatible module tile edges to the reference edge phases
  `(x_ref, y_ref)` and pitches `(p_x, p_y)` by adjusting instance placement.
  Keep the intended floorplan and internal module geometry intact.
- For each transformed tile corner `(x, y)`, verify that
  `(x - x_ref) / p_x` and `(y - y_ref) / p_y` are integers within the declared
  numerical tolerance. Derive allowable edge phases from the actual tile
  geometry when tile width differs from pitch; a gapped mesh is not a solid
  array of abutting squares. If lattices are incompatible, report that rather
  than claiming alignment from matching bounding boxes.
- Align parent ground-fill outer edges with the adjoining tile lattice. Keep
  active-device openings and intentional shield gaps; inspect boundary
  abutments, gaps, and overlaps. Do not cover the mismatch with solid metal
  without considering the changed shielding, density, and parasitics.
- Compensate missing ground coverage between modules with instances or arrays
  of the existing GND grid/tile cell on that shared lattice. Reuse its saved
  master, dimensions, layer stack, and pitch rather than substituting a solid
  metal plate. Add tiles only at uncovered grid sites in the intended ground
  region; do not duplicate tiles already supplied by module instances. Exclude
  active-device windows, signal clearances, and intentional shield openings.
  A site that cannot accept a complete tile remains an explicit gap requiring
  review; do not clip the master or silently fill it with arbitrary metal.
  Check actual metal abutment or the required ground connections: sharing a
  grid or a cell name alone does not prove electrical continuity.
- After moving a module, update all dependent routes and parent pins. Retain
  the pitch, edge phases, transforms, and alignment-check result with the run
  evidence, then inspect the saved layout at the marked junction. Resolve the
  review comment only after the alignment check and saved OA equality pass.

Tile alignment proves geometric consistency only; connectivity, density rules,
DRC/LVS, and extracted electrical behavior require their own checks.

## Check and build

1. Run `vdraw layout check DESIGN`. Resolve unsupported sections, off-grid
   geometry, stale routes, opens, and shorts before live work.
2. Run `vdraw layout build DESIGN`. The builder creates the explicit view and
   reads it back. Accept the build only when every saved instance, shape, via,
   pin, layer-purpose pair, and placement equals the plan on the technology
   grid.
3. Preserve the exact build run and any failed attempt. A rebuild may replace
   only the same design-owned cell/view according to the project policy.
4. Run the project's explicit DRC/LVS workflow against that exact cell/view.
   Calibre is the physical-rule and schematic-equivalence authority; the vdraw
   checker is not.

Report the design and target cell/view, layout-check status, verified readback
result, source schematic identity, and DRC/LVS verdict when those stages were
requested. Keep a failed build or signoff result visible rather than changing
the view identity to hide it.

## Redesign a structure under floorplan constraints

Use this when a passive or routing structure (an inductor loop, a line, a feed)
must be redrawn inside an existing floorplan and then tuned, by an agent or by
hand, through build-and-extract iterations. First worked example: an
inductor-loop task in a private design workspace.

1. **Measure the structure where it will be used.** Before redrawing, extract
   the structure together with its connecting metal in the parent. The value to
   tune is the one between the device contacts that use it, not the isolated
   cell's value. Feed wires can add as much as the structure itself.
2. **Pin the anchors.** Fix what the floorplan decides: the end points (device
   pads or landings), the layer stack, the ground lattice, the side that faces
   the devices. Derive each anchor from saved geometry and a named rule. Do not
   take it from screen positions.
3. **Choose a few free parameters.** Two or three is typical. Give each a
   range and a step, and say what it costs, for example extent in the
   direction that sets the parent's size. Exclude regions that are needed for
   other routes, and write down why.
4. **Write each constraint as an inequality on the parameters**, in one
   machine-readable file: module keepouts with clearances, ground margins
   inside the envelope, minimum width and spacing between different nets,
   placement of LVS split devices, the grid, enclosure or topology conditions,
   and current density. Each entry names its basis: PDK rule, floorplan, or a
   user decision. A constraint without a value is declared and reported as
   unchecked, never silently skipped.
5. **Give the structure its own cell view** when it is extracted or modeled on
   its own, such as an inductor for EM extraction. Each candidate is a new
   layout version of that cell, holding the structure, its landings and pins,
   any LVS split device and the ground under it. Put the cell origin on the
   parent's ground lattice. The parent instantiates it and keeps only what the
   cell does not supply, with total ground coverage unchanged and no duplicate
   tiles. vdraw keys layout inventories by cell, not view, so capture the new
   view's inventory from its verified readback before the parent uses it.
6. **Separate the generator from the checker.** A deterministic generator turns
   parameters into the layout data and changes only the structure's own
   shapes. The checker prints every constraint with its margin, and the
   generator refuses to write an infeasible point. Then `vdraw layout check`
   must pass. The checker does not replace DRC: corner and notch rules remain
   Calibre's.
7. **Freeze the protocol.** The constraint file, the extraction settings
   (process file, ports, mesh, sweep) and the metric formula are fixed for the
   loop. Widening a range or changing one of these is a new protocol and needs
   the user's OK.
8. **Run each candidate the same way.** Write a record with the parameters,
   the prediction with an interval and the reason before anything runs. Then:
   check, apply, offline layout check, show the canvas and a figure, build
   into one probe view that is replaced each time, compare the readback,
   DRC/LVS, extract, compute the metric, decide, and add one ledger line.
   Failed runs stay as evidence.
9. **Stop and report** on an identity, readback or port mismatch; on two
   prediction misses in a row (the local slopes are wrong); on the candidate
   budget; or when no feasible point reaches the target. The accepted candidate
   becomes a named layout version; probes do not.

Show a constraint map with each candidate: keepouts, allowed parameter bands,
binding constraints and the current geometry. The reviewer can then see why a
point is feasible, not only that it is.
