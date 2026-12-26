"""Contract tests for the HQ file gate + control-server fail-closed token.

These exercise the real boundaries (real HTTP server on loopback, real
path-denial logic) rather than mocking the handler internals, per the
11.3.4 push to replace mock-heavy boundary tests with contract tests.
"""

from __future__ import annotations

import http.client
import sys
from pathlib import Path
from types import SimpleNamespace

_REPO = Path(__file__).resolve().parent.parent
_BROWSER = _REPO / "browser"
for _p in (str(_REPO), str(_BROWSER)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def _handler():
    import web_server

    return web_server.HQHandler.__new__(web_server.HQHandler)


def test_path_denied_blocks_secret_files_anywhere_in_project():
    import web_server

    handler = _handler()
    root = web_server.PROJECT_DIR
    for rel in (
        ".env",
        ".env.local",
        ".env.production",
        "sub/.env",
        "id_rsa",
        "keys/id_ed25519",
        "cert.pem",
        "tls/server.key",
        "hq_token",
        "browser_api_token.txt",
        ".netrc",
        ".git/config",
        ".luckyd-code/state.json",
    ):
        assert handler._path_denied(root / rel) != "", rel


def test_path_denied_allows_normal_project_files():
    import web_server

    handler = _handler()
    root = web_server.PROJECT_DIR
    for rel in (".env.example", "README.md", "core/agent_loop.py", "docs/index.md"):
        assert handler._path_denied(root / rel) == "", rel


def test_path_denied_blocks_outside_project_and_sibling_prefix():
    import web_server

    handler = _handler()
    root = web_server.PROJECT_DIR
    assert handler._path_denied(root.parent / "outside.txt") != ""
    sibling = root.parent / (root.name + "-evil") / "x.py"
    assert handler._path_denied(sibling) != ""


def test_control_server_fail_closed_without_token():
    """No token passed -> server generates one; unauthenticated GET is denied."""
    from browser_core.control_server import BrowserControlServer

    backend = SimpleNamespace(status=lambda: {"ok": True})
    server = BrowserControlServer(backend, host="127.0.0.1", port=0)
    try:
        assert server._token, "fail-closed: a token must be generated"
        assert server.token == server._token, "cookie seeding needs the real token"
        server.start()
        conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
        conn.request("GET", "/status")
        resp = conn.getresponse()
        resp.read()
        conn.close()
        assert resp.status in (401, 403)
    finally:
        server.stop()


def test_control_server_explicit_token_still_works():
    from browser_core.control_server import BrowserControlServer

    backend = SimpleNamespace(status=lambda: {"ok": True})
    server = BrowserControlServer(backend, host="127.0.0.1", port=0, token="s3cret")
    try:
        assert server._token == "s3cret"
        server.start()
        conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
        conn.request("GET", "/status", headers={"Authorization": "Bearer s3cret"})
        resp = conn.getresponse()
        body = resp.read()
        conn.close()
        assert resp.status == 200, body[:200]
    finally:
        server.stop()
