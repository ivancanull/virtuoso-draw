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
- `examples/` contains synthetic demos. Use ignored `work/` for local scratch work.
- `tools/`: browser check, capture, release export, stress and validation.
- `docs/` covers architecture, layout format and usage.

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
- Public tests and examples use synthetic data and run without private fixtures.
  Keep PDK-dependent tests, symbols, netlists, measurements and project details
  in the local design workspace. Review the actual files going into each commit.
- Document tool behavior and its limits. Keep personal preferences, project
  recipes and internal decision logs local. Explain any required step by the
  operation that depends on it.
- Bound temporary output and clean up scratch files created by the current
  invocation. Preserve user files and evidence. Avoid duplicating snapshots
  when an edit made no change.
- analog-canvas (AGPL) is a reference only; copy no code from it.
