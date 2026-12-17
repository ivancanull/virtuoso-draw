"""Read back what the editor shows: derived netlist, check results, and a PNG image."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
from urllib.parse import quote

from .server import CanvasState, start_background

BROWSERS = ("google-chrome", "chromium", "chromium-browser")


def screenshot(url: str, output: Path, width: int, height: int) -> None:
    browser = next((shutil.which(name) for name in BROWSERS if shutil.which(name)), None)
    if browser is None:
        raise RuntimeError("no headless Chrome/Chromium found for the screenshot")
    with tempfile.TemporaryDirectory() as profile:
        subprocess.run([
            browser, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
            f"--user-data-dir={profile}", f"--window-size={width},{height}",
            "--virtual-time-budget=8000", f"--screenshot={output.resolve()}", url,
        ], check=True, capture_output=True, timeout=90)
    if not output.is_file():
        raise RuntimeError("browser did not write the screenshot")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("circuit", type=Path)
    parser.add_argument("--symbols", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="output directory")
    parser.add_argument("--no-image", action="store_true")
    parser.add_argument("--panel", action="store_true", help="include the side panel in the image")
    parser.add_argument("--size", default="1800x1100", help="image WIDTHxHEIGHT in pixels")
    parser.add_argument("--region", help="zoom the image to X0,Y0,X1,Y1 in schematic units")
    parser.add_argument("--theme", choices=["dark", "light"], default="dark", help="light for documents and slides")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    snapshot = CanvasState(args.circuit, args.symbols).snapshot()
    check = snapshot["check"]
    report = {
        "circuit": str(args.circuit.resolve()),
        "comparison": check["comparison"],
        "issues": check["issues"],
        "terminals": check["terminals"],
        "nets": check["nets"],
        "junctions": check["junctions"],
        "crossings": check["crossings"],
    }
    (args.out / "netlist.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out / "netlist.txt").write_text(check["netlist_text"], encoding="utf-8")

    summary = {
        "comparison": f"{check['comparison']['status']} ({check['comparison']['matched']}/{check['comparison']['total']})",
        "errors": sum(1 for i in check["issues"] if i["severity"] == "error"),
        "warnings": sum(1 for i in check["issues"] if i["severity"] == "warning"),
        "netlist": str(args.out / "netlist.json"),
    }
    if not args.no_image:
        width, height = (int(v) for v in args.size.lower().split("x"))
        server, url = start_background(args.circuit, args.symbols)
        try:
            image = args.out / "drawing.png"
            query = f"?design={quote(snapshot['circuit']['cell'])}&static=1&panel={'1' if args.panel else '0'}"
            if args.region:
                query += f"&region={args.region}"
            if args.theme == "light":
                query += "&theme=light"
            screenshot(url + query, image, width, height)
            summary["image"] = str(image)
        finally:
            server.shutdown()
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
