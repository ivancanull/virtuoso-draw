"""Agent and reviewer interfaces: describe's to-do list, review comments, and the MCP server."""

from __future__ import annotations

import io
import json
from pathlib import Path
import shutil

import pytest

from virtuoso_draw.cli import main
from virtuoso_draw.mcp_server import TOOLS, Server

ROOT = Path(__file__).parents[1]


@pytest.fixture()
def half_drawn(tmp_path: Path, capsys) -> Path:
    shutil.copytree(ROOT / "examples", tmp_path / "examples")
    demo = tmp_path / "examples/demo"
    main(["--project", str(demo), "new", "OTA5T", "--from", str(demo / "ota5t.sp")])
    main(["--project", str(demo), "edit", "OTA5T", str(demo / "ota5t_place.json")])
    capsys.readouterr()
    return demo


def test_describe_lists_what_is_left_and_its_fixes_finish_the_drawing(half_drawn: Path, capsys) -> None:
    from virtuoso_draw.describe import describe
    from virtuoso_draw.edit import apply_actions

    path = half_drawn / "designs/OTA5T/circuit.json"
    symbols = ROOT / "examples/symbols"
    report = describe(json.loads(path.read_text()), symbols, path)
    assert not report["done"] and report["todo"]
    # Applying the suggested actions, as an agent would, completes the drawing.
    for _ in range(3):
        report = describe(json.loads(path.read_text()), symbols, path)
        for item in report["todo"]:
            if isinstance(item.get("suggested"), dict):
                apply_actions(path, symbols, [item["suggested"]])
    report = describe(json.loads(path.read_text()), symbols, path)
    assert report["done"], report["text"]


def test_review_comment_round_trip(half_drawn: Path, capsys) -> None:
    project = ["--project", str(half_drawn)]
    assert main([*project, "comment", "OTA5T", "centre the tail under the pair", "--on", "instance=M5"]) == 0
    comment = json.loads(capsys.readouterr().out)
    main([*project, "describe", "OTA5T"])
    assert "comment c1 on instance M5" in capsys.readouterr().out
    assert main([*project, "resolve", "OTA5T", comment["id"], "moved M5 to x=3"]) == 0
    capsys.readouterr()
    main([*project, "comments", "OTA5T"])
    assert json.loads(capsys.readouterr().out) == []


def test_mcp_server_speaks_json_rpc_and_runs_tools(half_drawn: Path) -> None:
    server = Server(half_drawn)
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "vdraw_edit", "arguments": {"cell": "OTA5T", "actions": [{"op": "connect_net", "net": "vinp"}]}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
         "params": {"name": "vdraw_edit", "arguments": {"cell": "OTA5T", "actions": [{"op": "connect", "from": "M1.g", "to": "M2.g"}]}}},
        {"jsonrpc": "2.0", "id": 5, "method": "nonsense"},
    ]
    out = io.StringIO()
    server.serve(io.StringIO("\n".join(json.dumps(r) for r in requests) + "\n"), out)
    replies = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [r["id"] for r in replies] == [1, 2, 3, 4, 5]  # no reply to the notification
    assert replies[0]["result"]["serverInfo"]["name"] == "virtuoso-draw"
    assert {t["name"] for t in replies[1]["result"]["tools"]} == set(TOOLS)
    assert replies[2]["result"]["isError"] is False
    assert replies[3]["result"]["isError"] is True and "would_short" in replies[3]["result"]["content"][0]["text"]  # vinp to vinn
    assert replies[4]["error"]["code"] == -32601
