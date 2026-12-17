import pytest

from virtuoso_draw.backends import bridge_worker as bw


def test_flags_accepts_only_one_flag_per_item():
    assert bw._flags(["1", "0", "1"], 3) == [True, False, True]
    assert bw._flags(True, 3) is None          # a bare t, as seen after a rebuild closed windows
    assert bw._flags(None, 1) is None
    assert bw._flags(["1"], 2) is None
    assert bw._flags(["1", "x"], 2) is None


def test_skill_flags_retries_a_stray_reply(monkeypatch):
    replies = iter([True, ["1", "1"]])
    monkeypatch.setattr(bw, "_skill", lambda client, expr: next(replies))
    assert bw._skill_flags(object(), "expr", 2, "check") == [True, True]


def test_skill_flags_raises_instead_of_reading_all_present(monkeypatch):
    monkeypatch.setattr(bw, "_skill", lambda client, expr: True)
    with pytest.raises(RuntimeError, match="expected 2 flags"):
        bw._skill_flags(object(), "expr", 2, "master check")


def test_settle_absorbs_a_stray_reply(monkeypatch):
    calls = []

    def fake(client, expr):
        calls.append(expr)
        return True if len(calls) == 1 else expr.strip('"')
    monkeypatch.setattr(bw, "_skill", fake)
    monkeypatch.setattr(bw, "_q", lambda v: f'"{v}"')
    assert bw._settle(object()) == [True]
    assert len(calls) == 2


def test_settle_gives_up(monkeypatch):
    monkeypatch.setattr(bw, "_skill", lambda client, expr: True)
    monkeypatch.setattr(bw, "_q", lambda v: f'"{v}"')
    with pytest.raises(RuntimeError, match="did not echo"):
        bw._settle(object(), attempts=3)


@pytest.mark.parametrize("failure", ["create", "readback", "compare", "delete"])
def test_layout_failure_restores_backup(tmp_path, monkeypatch, failure):
    import json
    from virtuoso_draw import layout

    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"library": "demo", "cell": "parent", "view": "layout",
                                "grid": 0.005, "rects": [], "instances": []}))
    events = []
    monkeypatch.setattr(bw, "_q", lambda v: f'"{v}"')
    monkeypatch.setattr(bw, "_copy_layout", lambda c, l, cell, src, dst: events.append(("copy", src, dst)))
    monkeypatch.setattr(bw, "_prepare_layout_close", lambda *a: [])

    def delete(*args):
        events.append(("delete", args[3]))
        if failure == "delete" and len([e for e in events if e[0] == "delete"]) == 1:
            raise RuntimeError("delete failed after removal")
        return []

    monkeypatch.setattr(bw, "_delete_schematic", delete)
    def skill(c, expr, **kw):
        if failure == "create" and "_vdrawLayoutCv = dbOpenCellViewByType" in expr:
            raise RuntimeError("cannot create the layout view")
        return True

    monkeypatch.setattr(bw, "_skill", skill)

    class Client:
        def execute_skill(self, *a, **kw):
            pass

    reads = []

    def read(*a):
        reads.append(a[3])
        if failure == "readback" and len(reads) == 2:
            raise RuntimeError("read failed")
        return {}

    monkeypatch.setattr(bw, "read_layout", read)
    monkeypatch.setattr(layout, "compare", lambda *a: ["different"] if failure == "compare" else [])
    result = bw.op_build_layout(Client(), str(plan), str(tmp_path / "evidence"), replace=True)
    assert result["status"] == "failed"
    assert result["restored_from_backup"] is True
    assert events[0][0:2] == ("copy", "layout")
    backup = result["backup_view"]
    assert events[-1] == ("copy", backup, "layout")
    assert json.loads((tmp_path / "evidence" / "manifest.json").read_text())["backup_view"] == backup


def test_layout_preflight_failure_never_deletes(tmp_path, monkeypatch):
    import json

    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"library": "demo", "cell": "parent", "rects": [
        {"layer": "metal", "purpose": "drawing"}]}))
    monkeypatch.setattr(bw, "_q", lambda v: f'"{v}"')
    monkeypatch.setattr(bw, "_skill", lambda *a, **kw: True)
    monkeypatch.setattr(bw, "_skill_flags", lambda *a: [False])
    monkeypatch.setattr(bw, "_delete_schematic", lambda *a: pytest.fail("preflight deleted the saved view"))
    result = bw.op_build_layout(object(), str(plan), str(tmp_path / "evidence"), replace=True)
    assert result["status"] == "failed"
    assert result["stage"] == "technology"
    assert "backup_view" not in result
