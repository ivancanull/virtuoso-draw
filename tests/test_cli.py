from __future__ import annotations

import json
from pathlib import Path

import pytest

from virtuoso_draw.cli import main, missing_symbol_keys

RES = {"geometry": {"bbox": [[-0.25, -1], [0.25, 0]], "labels": [], "shapes": [], "pins": [
    {"terminal": "PLUS", "center": [0.0, 0.0]}, {"terminal": "MINUS", "center": [0.0, -1.0]}]}}


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    (tmp_path / "symbols/L/res").mkdir(parents=True)
    (tmp_path / "symbols/L/res/symbol.json").write_text(json.dumps(RES))
    (tmp_path / "vdraw.toml").write_text(
        '[project]\nlibrary = "T"\n[backend]\nkind = "none"\n')
    return tmp_path


def test_new_edit_check_undo_status(project: Path, capsys) -> None:
    run = lambda *a: main(["--project", str(project), *a])
    assert run("new", "C1") == 0
    actions = project / "a.json"
    actions.write_text(json.dumps([
        {"op": "place", "name": "R1", "lib": "L", "cell": "res", "at": [0, 0], "terms": {"PLUS": "a", "MINUS": "b"}},
        {"op": "place", "name": "R2", "lib": "L", "cell": "res", "at": [2, 0], "terms": {"PLUS": "a", "MINUS": "b"}},
        {"op": "connect", "from": "R1.PLUS", "to": "R2.PLUS"},
        {"op": "connect", "from": "R1.MINUS", "to": "R2.MINUS"}]))
    assert run("edit", "C1", str(actions)) == 0
    assert run("check", "C1") == 0
    assert run("undo", "C1") == 0
    assert json.loads((project / "designs/C1/circuit.json").read_text())["instances"] == []
    capsys.readouterr()
    assert run("status") == 0
    assert "design=C1" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        run("new", "C1")  # never overwrites a design


def test_missing_symbol_message_is_parsed() -> None:
    message = "symbol geometry not exported for: analogLib/ind/symbol, MYPDK/pnp/symbol"
    assert missing_symbol_keys(message) == ["analogLib/ind/symbol", "MYPDK/pnp/symbol"]


def test_bridge_worker_command_line_builds() -> None:
    """The worker runs in the Bridge's Python; a broken argument parser would fail every Virtuoso operation."""
    import subprocess
    import sys
    from pathlib import Path

    worker = Path(__file__).parents[1] / "virtuoso_draw/backends/bridge_worker.py"
    run = subprocess.run([sys.executable, str(worker), "--help"], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    assert "create-symbol" in run.stdout and "--replace" in run.stdout
