"""Frames and animations of a design's drawing process, for review and presentation.

    python3 tools/capture.py frames DESIGN_DIR --symbols SYMBOLS --out FRAMES [--size 1920x1080] [--theme light]
    python3 tools/capture.py animate FRAMES --out drawing.gif [--seconds 0.8] [--hold 3]

`frames` renders every saved state of the design (its undo history, oldest first,
then the current file) with one fixed framing, so the drawing grows in place.
`animate` joins the frames into an animated GIF or WebP (by the file extension).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from virtuoso_draw.geometry import load_symbols, symbol_key  # noqa: E402
from virtuoso_draw.model import placed_box  # noqa: E402


def states(design: Path) -> list[dict]:
    history = sorted((design / ".circuit.json.history" / "undo").glob("*.json"))
    found = [json.loads(p.read_text(encoding="utf-8")) for p in history]
    found.append(json.loads((design / "circuit.json").read_text(encoding="utf-8")))
    return [s for s in found if s.get("instances")]  # skip the empty start


def region(circuit: dict, symbols_root: Path, margin: float = 0.4) -> str:
    symbols = load_symbols(symbols_root, circuit["instances"], circuit.get("ports"))
    xs, ys = [], []
    for inst in circuit["instances"]:
        x0, y0, x1, y1 = placed_box(inst, symbols[symbol_key(inst)])
        xs += [x0, x1]
        ys += [y0, y1]
    for wire in circuit.get("routing", {}).get("wires", []):
        for p in wire["points"]:
            if isinstance(p, list):
                xs.append(p[0])
                ys.append(p[1])
    return f"{min(xs) - margin},{min(ys) - margin},{max(xs) + margin},{max(ys) + margin}"


def frames(design: Path, symbols: Path, out: Path, size: str, theme: str) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    seq = states(design)
    framing = region(seq[-1], symbols)
    written = []
    with tempfile.TemporaryDirectory() as tmp:
        for n, state in enumerate(seq, 1):
            path = Path(tmp) / "circuit.json"
            path.write_text(json.dumps(state), encoding="utf-8")
            target = Path(tmp) / f"r{n}"
            width, height = (int(v) for v in size.lower().split("x"))
            # Headless Chrome's viewport is shorter than its window: render taller, then crop exactly.
            command = [sys.executable, "-m", "virtuoso_draw.readback", str(path), "--symbols", str(symbols),
                       "--out", str(target), "--size", f"{width}x{height + 160}", f"--region={framing}"]
            if theme:
                command += ["--theme", theme]
            subprocess.run(command, check=True, cwd=ROOT, capture_output=True)
            frame = out / f"frame_{n:03d}.png"
            from PIL import Image

            with Image.open(target / "drawing.png") as image:
                top = max(0, (image.height - 160 - height) // 2)
                image.crop((0, top, width, top + height)).save(frame)
            written.append(frame)
    return written


def animate(folder: Path, out: Path, seconds: float, hold: float) -> Path:
    from PIL import Image

    images = [Image.open(p).convert("RGB") for p in sorted(folder.glob("frame_*.png"))]
    if not images:
        raise SystemExit(f"no frames in {folder}")
    durations = [int(seconds * 1000)] * len(images)
    durations[-1] = int(hold * 1000)
    out.parent.mkdir(parents=True, exist_ok=True)
    images[0].save(out, save_all=True, append_images=images[1:], duration=durations, loop=0,
                   **({"optimize": True} if out.suffix == ".gif" else {"quality": 90}))
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("frames")
    p.add_argument("design", type=Path)
    p.add_argument("--symbols", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--size", default="1920x1080")
    p.add_argument("--theme", default="", help="light or dark (default: the editor default)")
    p = sub.add_parser("animate")
    p.add_argument("frames", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--seconds", type=float, default=0.8)
    p.add_argument("--hold", type=float, default=3.0)
    args = parser.parse_args()
    if args.command == "frames":
        written = frames(args.design, args.symbols, args.out, args.size, args.theme)
        print(json.dumps({"frames": len(written), "folder": str(args.out)}))
    else:
        print(json.dumps({"animation": str(animate(args.frames, args.out, args.seconds, args.hold))}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
