# Offline live layout example

This project uses generic metal1/metal2 layers and a data-only BLOCK instance;
no bridge, device inventory or foundry data is required.

```bash
vdraw --project examples/live-viewer layout open LIVE
vdraw --project examples/live-viewer note LIVE "stage 1: placed U1; next inspect OUT" --layout
```

Open the fixed home URL, choose LIVE, hover the shapes/pin, toggle layers and
Hierarchy, then choose a checkpoint. Edit a scratch copy of layout.json to watch
it refresh. Do not build this generic illustration into a foundry library.
