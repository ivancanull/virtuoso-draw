# Offline demo

A five-transistor OTA drawn from its netlist, checked and graded, with no
Cadence installation. The symbols in `../symbols` are simple self-drawn ones
(`tools/make_demo_symbols.py`).

```bash
cd examples/demo
vdraw new OTA5T --from ota5t.sp        # scaffold: one place action per device
vdraw edit OTA5T ota5t_place.json      # placement: only M1 has coordinates, the rest is relative
vdraw edit OTA5T ota5t_wire.json       # wiring: rails with taps, then nets, then local grounds
vdraw check OTA5T                      # drawn connectivity vs the netlist: pass 42/42
vdraw grade OTA5T                      # graph comparison with ota5t.sp: match
vdraw image OTA5T                      # designs/OTA5T/readback/drawing.png (needs Chrome)
vdraw open OTA5T                       # edit in the browser
```

`vdraw build` and the other Virtuoso commands need a project with a
`[backend]`; see `docs/usage.md`.
