"""The persistent viewer works offline and isolates projects and user state."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
import threading
import urllib.request

import pytest
from virtuoso_draw import hub
from virtuoso_draw.cli import main
from virtuoso_draw.server import make_hub_server


@pytest.fixture
def project(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    (root / 'vdraw.toml').write_text('[project]\nlibrary="generic"\n[layout]\ngrid=0.1\n')
    folder = root / 'designs/CELL'
    folder.mkdir(parents=True)
    data = {'format': 'virtuoso-draw-layout/1', 'cell': 'CELL', 'view': 'layout', 'units': 'um',
            'instances': [], 'routing': {'rects': [{'id': 'r1', 'layer': 'metal1', 'net': 'OUT', 'box': [[0, 0], [10, 5]]}],
            'paths': [{'id': 'p1', 'layer': 'metal2', 'net': 'OUT', 'width': .4, 'points': [[0, 0], [10, 0]]}]},
            'pins': [{'net': 'OUT', 'layer': 'metal1', 'box': [[9, 1], [10, 2]], 'direction': 'output'}]}
    (folder / 'layout.json').write_text(json.dumps(data))
    return root


@pytest.fixture
def server(project):
    key = hub.register(project)
    server = make_hub_server(0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    yield base, key
    server.shutdown()
    server.server_close()
    thread.join()


def get(url):
    with urllib.request.urlopen(url, timeout=5) as response:
        return json.load(response)


def test_registry_concurrent_idempotence_and_duplicate_cells(project, tmp_path):
    other = tmp_path / 'other'
    other.mkdir()
    (other / 'vdraw.toml').write_text('[project]\nlibrary="generic"')
    (other / 'designs/CELL').mkdir(parents=True)
    (other / 'designs/CELL/circuit.json').write_text('{"cell":"CELL","instances":[],"ports":{},"routing":{}}')
    with ThreadPoolExecutor() as pool:
        list(pool.map(hub.register, [project, other] * 10))
    assert hub.roots().count(str(project.resolve())) == 1
    assert hub.project_id(project) != hub.project_id(other)
    rows = [r for r in hub.activity() if r['project_id'] in [hub.project_id(project), hub.project_id(other)]]
    assert {r['kind'] for r in rows} == {'layout', 'schematic'}
    # Repeated request registries share schematic editor locks.
    assert dict((k, r) for k, _, r in hub.registries())[hub.project_id(other)] is dict((k, r) for k, _, r in hub.registries())[hub.project_id(other)]


def test_offline_layout_checkpoint_notes_and_changes(project, server, monkeypatch):
    base, key = server
    source = project / 'designs/CELL/layout.json'
    monkeypatch.setenv('VDRAW_AUTHOR', 'agent-2')
    first = hub.checkpoint(source, 'stage 1: placed')
    query = f'?project={key}&design=CELL'
    live = get(base + '/api/layout' + query)
    assert live['layout']['routing']['rects'][0]['layer'] == 'metal1'
    assert live['readback'] is None
    registry = next(r for k, _, r in hub.registries() if k == key)
    before = registry.layout_mtime('CELL')
    data = json.loads(source.read_text())
    data['routing']['rects'][0]['box'][1][0] = 20
    source.write_text(json.dumps(data))
    hub.checkpoint(source, 'stage 2: extend OUT')
    assert registry.layout_mtime('CELL') != before
    assert get(base + '/api/layout' + query)['layout']['routing']['rects'][0]['box'][1][0] == 20
    old = get(base + '/api/layout' + query + '&checkpoint=' + first['id'])
    assert old['layout']['routing']['rects'][0]['box'][1][0] == 10
    assert old['checkpoint']['note'] == 'stage 1: placed'
    timeline = get(base + '/api/checkpoints' + query + '&kind=layout')['checkpoints']
    assert len(timeline) == 2
    assert timeline[-1]['author'] == 'agent-2'
    row = next(r for r in get(base + '/api/activity')['designs'] if r['project_id'] == key)
    assert row['note'] == 'stage 2: extend OUT'
    assert row['status'] == 'data written'
    with urllib.request.urlopen(base + '/layout.html' + query) as response:
        assert b'project.js' in response.read()


def test_build_states_and_corrupt_design(project):
    hub.register(project)
    source = project / 'designs/CELL/layout.json'
    builds = source.parent / 'layout-builds.json'
    for raw, expected in [('built', 'built'), ('verified', 'readback ok'), ('mismatch', 'failed')]:
        builds.write_text(json.dumps([{'status': raw, 'at': '20261130T000000Z'}]))
        row = next(r for r in hub.activity() if r['project_id'] == hub.project_id(project))
        assert row['status'] == expected
        assert row['built_at']
    hub.checkpoint(source, 'bridge offline', 'failed')
    assert next(r for r in hub.activity() if r['project_id'] == hub.project_id(project))['status'] == 'failed'
    source.write_text('{')
    assert next(r for r in hub.activity() if r['project_id'] == hub.project_id(project))['status'] == 'failed'


def test_daemon_start_stop_status_idempotent():
    hub.stop()
    assert not hub.status()['running']
    with ThreadPoolExecutor() as pool:
        results = list(pool.map(lambda _: hub.ensure(), range(4)))
    assert len({r['pid'] for r in results}) == 1
    assert int((hub.state_root() / 'server.pid').read_text()) == results[0]['pid']
    assert hub.status()['running']
    assert not hub.stop()['running']
    assert not hub.stop()['running']
    started = hub.ensure()
    assert started['running']
    restarted = hub.restart()
    assert restarted['running'] and restarted['pid'] != started['pid']


def test_cli_note_build_failure_and_lifecycle(project, capsys, monkeypatch):
    assert main(['--project', str(project), 'note', 'CELL', 'stage 3: next route']) == 0
    assert 'stage 3' in capsys.readouterr().out
    assert main(['serve', '--status']) == 0
    assert json.loads(capsys.readouterr().out)['running']
    with pytest.raises(SystemExit):
        main(['--project', str(project), 'layout', 'build', 'CELL', '--note', 'bridge down'])
    row = next(r for r in hub.activity() if r['project_id'] == hub.project_id(project))
    assert row['status'] == 'failed' and row['note'] == 'bridge down'


def test_browser_layout_render_and_live_refresh(project, server, tmp_path):
    import shutil
    if not shutil.which('google-chrome') or not shutil.which('node'):
        pytest.skip('Chrome and Node required for browser rendering test')
    base, key = server
    result = subprocess.run(['node', str(Path(__file__).parents[1] / 'tools/viewer_check.mjs'),
        f'{base}/layout.html?project={key}&design=CELL', str(project / 'designs/CELL/layout.json'),
        str(tmp_path / 'viewer.png')], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / 'viewer.png').stat().st_size > 1000


def test_user_service_install_and_fallback(monkeypatch):
    from types import SimpleNamespace
    calls = []
    monkeypatch.setattr('shutil.which', lambda _: '/usr/bin/systemctl')
    monkeypatch.setattr(subprocess, 'run', lambda args, **kw: calls.append(args) or SimpleNamespace(returncode=0))
    result = hub.install_service()
    assert result['installed']
    unit = Path(result['unit']).read_text()
    assert 'Restart=on-failure' in unit and '-m virtuoso_draw.hub' in unit
    assert calls[-1][-1] == 'daemon-reload'
    monkeypatch.setattr('shutil.which', lambda _: None)
    assert not hub.install_service()['installed']


def test_generic_example_has_named_instance_without_bridge():
    root = Path(__file__).parents[1] / 'examples/live-viewer'
    key = hub.register(root)
    registry = next(r for k, _, r in hub.registries() if k == key)
    snap = registry.layout_snapshot('LIVE')
    assert snap['instances'][0]['name'] == 'U1'
    assert snap['instances'][0]['bbox'] == [[0.0, 0.0], [4.0, 3.0]]
    assert snap['instances'][0]['terms'] == {'OUT': 'OUT'}
    assert snap['layout']['pins'][0]['net'] == 'OUT'
