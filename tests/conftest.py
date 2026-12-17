"""Keep CLI auto-start and registry writes out of the developer's user state."""
import socket
import pytest


@pytest.fixture(scope='session', autouse=True)
def viewer_user_state(tmp_path_factory):
    from virtuoso_draw import hub
    from _pytest.monkeypatch import MonkeyPatch
    patch = MonkeyPatch()
    root = tmp_path_factory.mktemp('viewer-user')
    patch.setenv('XDG_CONFIG_HOME', str(root / 'config'))
    patch.setenv('XDG_STATE_HOME', str(root / 'state'))
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    hub.config_root().mkdir(parents=True)
    (hub.config_root() / 'config.toml').write_text(f'[server]\nport = {port}\n')
    yield
    hub.stop()
    patch.undo()
