"""Hand-drawn guidance stays attached to review comments, outside design geometry."""

import json

import pytest

from virtuoso_draw import comments


@pytest.mark.parametrize("filename,units", [("layout.json", "um"), ("circuit.json", "schematic")])
def test_sketch_survives_comment_lifecycle_without_editing_design(tmp_path, filename, units):
    path = tmp_path / filename
    original = '{"revision": 7}'
    path.write_text(original)
    sketch = {"units": units, "strokes": [[[1, 2], [3, 4], [-2, 6]]]}

    added = comments.add(path, {"point": [1, 2]}, "route around this region", sketch=sketch)
    assert comments.load(path)[0]["sketch"] == sketch
    assert added["revision"] == 7
    comments.resolve(path, added["id"], "rerouted")
    assert comments.load(path)[0]["status"] == "resolved"
    comments.reopen(path, added["id"], "check spacing")
    assert comments.load(path)[0]["sketch"] == sketch
    assert path.read_text() == original


@pytest.mark.parametrize("sketch", [
    {"units": "px", "strokes": [[[0, 0], [1, 1]]]},
    {"units": "um", "strokes": []},
    {"units": "um", "strokes": [[[0, 0]]]},
    {"units": "um", "strokes": [[[0, 0], [float("nan"), 1]]]},
])
def test_bad_sketch_does_not_write_comment(tmp_path, sketch):
    path = tmp_path / "layout.json"
    path.write_text(json.dumps({"revision": 1}))
    with pytest.raises(ValueError):
        comments.add(path, {"point": [0, 0]}, "guidance", sketch=sketch)
    assert not comments.path_for(path).exists()
