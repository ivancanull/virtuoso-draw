"""The offline demo, end to end: netlist -> scaffold -> place -> wire -> check -> grade (no Cadence)."""

from __future__ import annotations

import json
from pathlib import Path
import shutil

import pytest

from virtuoso_draw.cli import main

EXAMPLES = Path(__file__).parents[1] / "examples"


@pytest.fixture()
def demo(tmp_path: Path) -> Path:
    shutil.copytree(EXAMPLES, tmp_path / "examples")
    return tmp_path / "examples/demo"


def run(demo: Path, *args: str, capsys: pytest.CaptureFixture) -> tuple[int, dict]:
    code = main(["--project", str(demo), *args])
    return code, json.loads(capsys.readouterr().out)


def test_demo_draws_checks_and_grades_offline(demo: Path, capsys: pytest.CaptureFixture) -> None:
    code, scaffold = run(demo, "new", "OTA5T", "--from", str(demo / "ota5t.sp"), capsys=capsys)
    assert code == 0
    template = json.loads(Path(scaffold["place_template"]).read_text())
    assert {a["lib"] for a in template} == {"demo"}  # generic parts and devices from the demo library
    for batch in ("ota5t_place.json", "ota5t_wire.json"):
        code, receipt = run(demo, "edit", "OTA5T", str(demo / batch), capsys=capsys)
        assert code == 0 and receipt["applied"], receipt
    code, checked = run(demo, "check", "OTA5T", capsys=capsys)
    assert code == 0 and checked["comparison"]["status"] == "pass" and not checked["issues"]
    code, graded = run(demo, "grade", "OTA5T", capsys=capsys)
    assert code == 0 and graded["verdict"] == "match"


def test_virtuoso_commands_are_refused_without_a_backend(demo: Path) -> None:
    with pytest.raises(SystemExit, match="needs Virtuoso"):
        main(["--project", str(demo), "build", "OTA5T"])
