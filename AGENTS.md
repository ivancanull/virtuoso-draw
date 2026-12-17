# Virtuoso Draw

Agents draw analog schematics (and layout) as data with explicit placement and
real wires, check and grade them offline, then build them in Cadence Virtuoso
exactly as drawn through virtuoso-bridge. The `vdraw` command and the
`skills/virtuoso-draw` skill are the interfaces.

Usage: [README.md](README.md),
[docs/usage.md](docs/usage.md).

## Layout

- `virtuoso_draw/`: the package (CLI, connectivity, grading, backends, MCP
  server, browser editor in `web/`).
- `bin/vdraw`: run from a checkout without installing.
- `skills/virtuoso-draw/`: the agent skill shipped with the tool.
- `examples/`, `designs/`, `work/`: demo and scratch designs.
- `tools/`: browser check, capture, release export, stress and validation.
- `docs/`: architecture, decisions (append-only), development plan, layout
  format, usage.

## Commands

```bash
pip install -e '.[test]'              # Python 3.11+
python3 -m pytest                     # offline; no Cadence needed
node tools/browser_check.mjs URL OUT.png   # headless-Chrome editing test, on a scratch copy
```

Building, symbol export and import need a running Virtuoso session and the
Bridge Python (`/path/to/virtuoso-bridge/.venv/bin/python`).

## Rules

- The orientation tables in `virtuoso_draw/geometry.py` and
  `virtuoso_draw/web/geometry.js` must stay identical; a test checks this.
- Record a design decision in [docs/decisions.md](docs/decisions.md): append a
  dated entry, never rewrite an old one.
- Exported PDK symbols and evidence are PDK-derived: keep them in the design
  project, never in this repository.
- analog-canvas (AGPL) is a reference only; copy no code from it.
