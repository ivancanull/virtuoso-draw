"""A source update must not mix browser assets with an older running backend."""
import json
import threading
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

import pytest

from virtuoso_draw import server


def test_running_server_refuses_changed_sources(tmp_path):
    with patch.object(server, "code_revision", return_value="original"):
        http = server.make_project_server(tmp_path, tmp_path)
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{http.server_port}"
        try:
            with urlopen(url + "/api/server") as response:
                assert json.load(response)["stale"] is False
            with urlopen(url + "/api/design-index") as response:
                assert json.load(response) == {"designs": []}
            with patch.object(server, "code_revision", return_value="updated"):
                with urlopen(url + "/api/server") as response:
                    assert json.load(response)["stale"] is True
                for path in ("/", "/browser.js", "/api/design-index"):
                    with pytest.raises(HTTPError) as error:
                        urlopen(url + path)
                    assert error.value.code == 503
                    assert b"Restart the vdraw server" in error.value.read()
                with pytest.raises(HTTPError) as error:
                    urlopen(Request(url + "/api/edit", data=b"{}"))
                assert error.value.code == 503
        finally:
            http.shutdown()
            http.server_close()
            thread.join()


def test_cli_rejects_legacy_server():
    from io import BytesIO
    from virtuoso_draw.cli import _running_designs

    with patch("urllib.request.urlopen", side_effect=[BytesIO(b'{"designs": ["STAGE"]}'),
                                                     HTTPError("url", 404, "missing", {}, None)]):
        with pytest.raises(SystemExit, match="outdated; restart"):
            _running_designs(8790)
