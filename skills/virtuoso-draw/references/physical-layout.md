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
  shapes, and layer-purpose pairs used for offline placement and routing.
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
- Use `vdraw layout open DESIGN` to inspect layers, hierarchy, readback
  overlays and unresolved comments. An offline pass does not establish
  connectivity, electrical performance or signoff.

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

1. Run `vdraw layout check DESIGN`. Resolve unsupported geometry, grid errors
   and stale routes before building. Review `constraints_declared_not_checked`
   and identify which constraints need a separate check.
2. Run `vdraw layout build DESIGN`. The builder creates the explicit view and
   reads it back. Accept the build only when every saved instance, shape, via,
   pin, layer-purpose pair, and placement equals the plan on the technology
   grid.
3. Preserve the exact build run and any failed attempt. A rebuild may replace
   only the same design-owned cell/view according to the project policy.
4. For signoff, use the project's DRC and LVS workflows. Bind the DRC report
   to the exact layout view and the LVS report to both layout and schematic.
   Report checks outside the requested scope as unverified.

Report the design and target cell/view, layout-check status, verified readback
result, source schematic identity, and DRC/LVS verdict when those stages were
requested. Keep a failed build or signoff result visible rather than changing
the view identity to hide it.

## Redesign a structure under floorplan constraints

When tuning a passive or routed structure within a fixed floorplan, choose the
following steps according to the project's constraints and measurement goal.

1. **Measure the structure where it will be used.** Before redrawing, extract
   the structure together with its connecting metal in the parent. The value to
   tune is the one between the device contacts that use it, not the isolated
   cell's value. Feed wires can add as much as the structure itself.
2. **Identify fixed geometry.** Derive landing positions, layer choices,
   clearances and any ground lattice from saved geometry and applicable
   rules. Mark the regions that other routes occupy.
3. **Choose parameters.** Record ranges, steps and the constraints that
   affect them. Distinguish process rules from floorplan and user decisions.
   For generated layouts, check feasibility independently and report the
   margin to each limit. Flag any constraints that remain unchecked.
4. **Choose the extraction boundary.** A separate cell view can help when
   extracting a structure on its own. Include its landings, pins and local
   ground. Avoid duplicating those shapes in the parent. Refresh the
   inventory for the exact view after verifying its readback.
5. **Compare candidates consistently.** Record the geometry, ports, process
   settings, mesh, sweep and metric definition used for each comparison.
   If the setup changes, identify the change before comparing results.
   Preserve failed attempts. Exclude a result from the comparison if its
   target, readback or port mapping cannot be verified.

The project determines the candidate budget and stopping criteria. A
constraint map can help reviewers see the keepouts, available space and
limits that determined the chosen geometry.
