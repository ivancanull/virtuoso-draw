"""User-wide viewer lifecycle, project registration and immutable checkpoints.

Only CLI writers create checkpoints. The HTTP server never writes project files.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, UTC
import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import threading
import tomllib
import urllib.request
import uuid


def config_root():
    return Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config')) / 'vdraw'


def state_root():
    return Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) / 'vdraw'


def port():
    path = config_root() / 'config.toml'
    return int(tomllib.loads(path.read_text()).get('server', {}).get('port', 8765)) if path.exists() else 8765


def url():
    return f'http://127.0.0.1:{port()}/'


@contextmanager
def locked(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def project_id(root):
    return hashlib.sha256(os.path.abspath(root).encode()).hexdigest()[:16]


def roots():
    path = config_root() / 'projects.json'
    return json.loads(path.read_text()) if path.exists() else []


def register(root):
    root = str(Path(root).resolve())
    path = config_root() / 'projects.json'
    with locked(path.with_suffix('.lock')):
        values = roots()
        if root not in values:
            values.append(root)
            temporary = path.with_suffix('.tmp')
            temporary.write_text(json.dumps(values, indent=2) + '\n')
            temporary.replace(path)
    return project_id(root)


_registry_cache = {}
_registry_lock = threading.Lock()


def registries(only=None):
    # Load configuration without contacting or importing the Virtuoso bridge.
    from .server import Registry
    for root in roots():
        if only is not None and project_id(root) != only:
            continue
        try:
            root = Path(root)
            file = next(p for p in (root / 'vdraw.toml', root / 'canvas.toml') if p.exists())
            signature = (str(file), file.stat().st_mtime_ns)
            with _registry_lock:
                cached = _registry_cache.get(str(root))
                if cached is None or cached[0] != signature:
                    data = tomllib.loads(file.read_text())
                    project = data['project']
                    resolve = lambda p: Path(os.path.abspath(root / p))
                    symbols = resolve(project.get('symbols', 'symbols'))
                    layout = data.get('layout', {})
                    cached = (signature, Registry(symbols, designs=resolve(project.get('designs', 'designs')),
                        layout={'grid': layout.get('grid'), 'colors': layout.get('colors', {}),
                                'library': project['library'], 'tech_path': symbols / '_layout/tech.json'}))
                    _registry_cache[str(root)] = cached
            yield project_id(root), root, cached[1]
        except (OSError, ValueError, KeyError, StopIteration):
            continue


_checkpoint_cache = {}
_activity_cache = {}


def checkpoints(path):
    folder = path.parent / ('.vdraw-' + path.stem + '-checkpoints')
    records = []
    for file in sorted(folder.glob('*.json')):
        try:
            stamp = file.stat().st_mtime_ns
            cached = _checkpoint_cache.get(str(file))
            if cached is None or cached[0] != stamp:
                record = json.loads(file.read_text())
                cached = (stamp, {k: v for k, v in record.items() if k != 'data'})
                _checkpoint_cache[str(file)] = cached
            records.append(cached[1])
        except (OSError, ValueError):
            continue
    return records


def checkpoint(path, note='', status='data written'):
    if not path.is_file():
        return
    raw = path.read_bytes()
    data = json.loads(raw)
    folder = path.parent / ('.vdraw-' + path.stem + '-checkpoints')
    folder.mkdir(exist_ok=True)
    key = datetime.now(UTC).strftime('%Y%m%dT%H%M%S.%fZ') + '-' + uuid.uuid4().hex[:8]
    record = {'id': key, 'at': datetime.now(UTC).isoformat(), 'note': note,
              'author': os.environ.get('VDRAW_AUTHOR') or os.environ.get('USER'),
              'status': status, 'view': data.get('view', path.stem),
              'source_hash': hashlib.sha256(raw).hexdigest(), 'data': data}
    temporary = folder / (key + '.tmp')
    temporary.write_text(json.dumps(record) + '\n')
    temporary.replace(folder / (key + '.json'))
    return record


def read_checkpoint(path, key):
    if key not in {c['id'] for c in checkpoints(path)}:
        raise LookupError('unknown checkpoint')
    return json.loads((path.parent / ('.vdraw-' + path.stem + '-checkpoints') / (key + '.json')).read_text())


def activity():
    rows = []
    scanned = set()
    for key, root, registry in registries():
        # Per-cell configs can all point to the same shared designs directory.
        if str(registry.designs) in scanned:
            continue
        scanned.add(str(registry.designs))
        project_name = root.parent.parent.name if root.parent.name == 'designs' else root.name
        for kind, names in [('schematic', registry.names()), ('layout', registry.layout_names())]:
            for name in names:
                path = registry.path(name) if kind == 'schematic' else registry.designs / name / 'layout.json'
                try:
                    build_path = path.parent / ('layout-builds.json' if kind == 'layout' else 'builds.json')
                    checkpoint_folder = path.parent / ('.vdraw-' + path.stem + '-checkpoints')
                    signature = tuple((p.stat().st_mtime_ns, p.stat().st_size) if p.exists() else None
                                      for p in (path, build_path, checkpoint_folder))
                    cached = _activity_cache.get((str(path), key))
                    if cached is not None and cached[0] == signature:
                        rows.append(cached[1])
                        continue
                    data = json.loads(path.read_text())
                    builds = json.loads(build_path.read_text()) if build_path.exists() else []
                    saved = checkpoints(path)
                    last = saved[-1] if saved else {}
                    noted = next((c for c in reversed(saved) if c.get('note')), last)
                    build = builds[-1] if builds else {}
                    status = {'verified': 'readback ok', 'built': 'built'}.get(build.get('status'), 'failed' if build else 'data written')
                    if not build_path.exists() or path.stat().st_mtime_ns > build_path.stat().st_mtime_ns:
                        status = 'data written'
                    if last.get('source_hash') == hashlib.sha256(path.read_bytes()).hexdigest() and last.get('status') == 'failed':
                        status = 'failed'
                    rows.append({'name': name, 'project': project_name, 'project_id': key, 'kind': kind,
                        kind: True, 'view': data.get('view', kind), 'modified': max(p.stat().st_mtime for p in
                            (path, build_path, path.parent / ('.vdraw-' + path.stem + '-checkpoints')) if p.exists()),
                        'built_at': build.get('at'), 'status': status, 'note': noted.get('note') or build.get('note', ''), 'author': last.get('author') or build.get('author')})
                    _activity_cache[(str(path), key)] = (signature, rows[-1])
                except (OSError, ValueError, TypeError):
                    rows.append({'name': name, 'project': project_name, 'project_id': key, 'kind': kind, kind: True,
                                 'modified': path.stat().st_mtime, 'status': 'failed', 'note': 'Design file is unreadable'})
    return sorted(rows, key=lambda row: row['modified'], reverse=True)


def status():
    try:
        with urllib.request.urlopen(url() + 'api/hub-status', timeout=.5) as response:
            return json.load(response)
    except (OSError, ValueError):
        return {'running': False, 'url': url()}


def ensure():
    with locked(state_root() / 'lifecycle.lock'):
        current = status()
        if current.get('running'):
            return current
        with (state_root() / 'server.log').open('a') as log:
            env = dict(os.environ)
            env.pop('VDRAW_PROJECT', None)
            env.pop('CANVAS_PROJECT', None)
            env['PYTHONPATH'] = str(Path(__file__).resolve().parent.parent) + os.pathsep + env.get('PYTHONPATH', '')
            process = subprocess.Popen([sys.executable, '-m', 'virtuoso_draw.hub'], stdin=subprocess.DEVNULL,
                stdout=log, stderr=log, start_new_session=True, cwd=Path.home(), env=env)
        for _ in range(100):
            current = status()
            if current.get('running'):
                return current
            if process.poll() is not None:
                break
            time.sleep(.05)
        raise RuntimeError(f'viewer could not start on {url()}; see {state_root() / "server.log"}')


def _systemd_owner(pid):
    import shutil
    executable = shutil.which('systemctl')
    if executable:
        result = subprocess.run([executable, '--user', 'show', 'vdraw.service', '-p', 'MainPID', '--value'],
                                capture_output=True, text=True)
        if result.returncode == 0 and result.stdout.strip() == str(pid):
            return executable
    return None


def restart():
    current = status()
    manager = _systemd_owner(current['pid']) if current.get('running') else None
    if manager:
        subprocess.run([manager, '--user', 'restart', 'vdraw.service'], check=True)
        for _ in range(100):
            current = status()
            if current.get('running'):
                return current
            time.sleep(.05)
        raise RuntimeError('user service did not restart')
    stop()
    return ensure()


def stop():
    with locked(state_root() / 'lifecycle.lock'):
        current = status()
        pidfile = state_root() / 'server.pid'
        if not current.get('running'):
            return {'running': False, 'url': url()}
        # A pidfile alone never authorizes killing a possibly reused PID.
        if not pidfile.exists() or int(pidfile.read_text()) != current.get('pid'):
            raise RuntimeError('viewer PID does not match pidfile; refusing to stop an unrelated process')
        manager = _systemd_owner(current['pid'])
        if manager:
            subprocess.run([manager, '--user', 'stop', 'vdraw.service'], check=True)
        else:
            os.kill(current['pid'], signal.SIGTERM)
        for _ in range(100):
            if not status().get('running'):
                return {'running': False, 'url': url()}
            time.sleep(.05)
        raise RuntimeError('viewer did not stop')


def install_service():
    import shutil
    executable = shutil.which('systemctl')
    if not executable or subprocess.run([executable, '--user', 'show-environment'], capture_output=True).returncode:
        return {'installed': False, 'fallback': 'See docs/usage.md: cron @reboot or nohup vdraw serve'}
    folder = Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config')) / 'systemd/user'
    folder.mkdir(parents=True, exist_ok=True)
    unit = folder / 'vdraw.service'
    source = Path(__file__).resolve().parent.parent
    state_root().mkdir(parents=True, exist_ok=True)
    unit.write_text('[Unit]\nDescription=Virtuoso Draw live viewer\n\n[Service]\nType=simple\n'
        f'Environment="PYTHONPATH={source}"\nExecStart="{sys.executable}" -m virtuoso_draw.hub\n'
        f'StandardOutput=append:{state_root() / "server.log"}\nStandardError=inherit\n'
        'Restart=on-failure\nRestartSec=2\n\n[Install]\nWantedBy=default.target\n')
    subprocess.run([executable, '--user', 'daemon-reload'], check=True)
    return {'installed': True, 'unit': str(unit), 'next': 'vdraw serve --stop; systemctl --user enable --now vdraw.service'}


def main():
    from .server import make_hub_server
    state_root().mkdir(parents=True, exist_ok=True)
    server = make_hub_server(port())  # bind before publishing ownership
    pidfile = state_root() / 'server.pid'
    pidfile.write_text(str(os.getpid()))
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown, daemon=True).start())
    try:
        server.serve_forever()
    finally:
        server.server_close()
        if pidfile.exists() and pidfile.read_text() == str(os.getpid()):
            pidfile.unlink(missing_ok=True)


if __name__ == '__main__':
    main()
