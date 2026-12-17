"""Read-only questions an LLM asks before editing: pins, instances, nets, check."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .edit import check
from .geometry import load_symbols, symbol_key
from .model import pin_table, placed_box


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("circuit", type=Path)
    parser.add_argument("--symbols", type=Path, required=True)
    parser.add_argument("what", choices=["pins", "instances", "nets", "check"])
    parser.add_argument("names", nargs="*", help="instances (pins) or nets (nets) to limit the answer to")
    args = parser.parse_args()
    circuit = json.loads(args.circuit.read_text(encoding="utf-8"))
    symbols = load_symbols(args.symbols, circuit["instances"], circuit.get("ports"))
    derived = check(circuit, args.symbols)
    if args.what == "pins":
        table = pin_table(circuit, symbols)
        rows = [{**info, "net": derived["terminals"].get(i, {}).get(t)}
                for (i, t), info in table.items() if not args.names or i in args.names]
        result = rows
    elif args.what == "instances":
        result = [{"name": i["name"], "master": symbol_key(i), "xy": i["placement"]["xy"],
                   "orientation": i["placement"]["orientation"],
                   "box": placed_box(i, symbols[symbol_key(i)])}
                  for i in circuit["instances"] if not args.names or i["name"] in args.names]
    elif args.what == "nets":
        result = {n: m for n, m in derived["nets"].items() if not args.names or n in args.names}
    else:
        result = {"comparison": derived["comparison"], "issues": derived["issues"]}
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
