"""Regression tests for the browser/editor/eval v11.2.5 review fixes.

Covers:
  * Reader Mode sanitizer + single-pass template substitution.
  * Origin-scoped loopback bearer injection (no port-unscoped cookies).
  * In-browser terminal token: authenticated /terminal-token route + WS subprotocol.
  * Harness task prompt references a token file instead of embedding the token.
  * BrowserApp loopback registry sync + legacy cookie cleanup.
  * main.py --json stdin prompt + flushed JSON events; VS Code extension parsing.
  * pyproject.toml runtime deps mirror requirements.txt.
  * coding eval baseline labeled as deterministic scripted smoke (not live LLM).
  * Browser README no longer advertises retired HQ/Workflows surfaces.
"""

from __future__ import annotations

import http.client
import io
import json
import re
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

_REPO_ROOT = Path(__file__).resolve().parent.parent
_BROWSER_DIR = _REPO_ROOT / "browser"
if str(_BROWSER_DIR) not in sys.path:
    sys.path.append(str(_BROWSER_DIR))

SENTINEL = "s3cr3t-sentinel-token-xyz"
TERM_SENTINEL = "term-secret-token-abc-123"


# ── Reader Mode sanitizer + template ─────────────────────────────────


def test_reader_sanitize_strips_active_content_and_dangerous_urls():
    from browser_core.reader import sanitize_html

    dirty = (
        '<p onclick="evil()">Hi '
        '<a href="javascript:alert(1)">x</a>'
        '<a href="java&#x09;script:alert(1)">sneaky</a>'
        '<a href="https://ok.example/a?b=1">ok</a>'
        '<img src="data:image/png;base64,AAA" onerror="evil()">'
        '<span style="background:url(javascript:x)">styled</span>'
        "<script>alert(1)</script>"
        '<iframe src="https://frames.example"></iframe>'
        "</p>"
    )
    clean = sanitize_html(dirty)
    low = clean.lower()
    assert "onclick" not in low
    assert "onerror" not in low
    assert "<script" not in low
    assert "alert(1)" not in clean
    assert "javascript:" not in low
    assert "data:" not in low
    assert "iframe" not in low
    assert "style=" not in low
    assert 'href="https://ok.example/a?b=1"' in clean
    assert "Hi " in clean
    assert "styled" in clean
    assert sanitize_html(None) == ""
    assert sanitize_html(123) == ""


def test_reader_html_single_pass_and_escaped_fields():
    from browser_core.reader import reader_html

    html = reader_html(
        "Title <script>",
        "<p>literal __WINDOW__ and __TITLE__ and __CONTENT__</p>"
        '<a href="https://ok.example/">ok</a>',
        "https://example.com/a?x=1&y=2",
        {"window": "#123456", "accent": "#abcdef"},
    )
    # Content placeholders survive verbatim (not re-expanded as theme tokens).
    assert "literal __WINDOW__ and __TITLE__ and __CONTENT__" in html
    assert html.count("#123456") == 1
    assert "Title &lt;script&gt;" in html
    assert "https://example.com/a?x=1&amp;y=2" in html
    assert 'href="https://ok.example/"' in html


# ── Loopback auth registry + interceptor ─────────────────────────────


def test_loopback_registry_is_exact_origin_and_first_party_scoped():
    from browser_core.loopback_auth import LoopbackAuthRegistry

    reg = LoopbackAuthRegistry()
    assert reg.register("http://example.com", "tok") is False
    assert reg.register("file:///C:/x", "tok") is False
    assert reg.register("http://127.0.0.1:9777", "") is False
    assert reg.register("http://127.0.0.1:9777", "tok") is True

    origin = "http://127.0.0.1:9777"
    assert reg.authorization_for(f"{origin}/tabs", f"{origin}/dashboard") == "Bearer tok"
    for fp in ("", "about:blank", "file:///C:/x.html", "data:text/html,x", "lucky://newtab"):
        assert reg.authorization_for(f"{origin}/status", fp) == "Bearer tok"

    # External pages and other loopback ports/aliases never see the token.
    for fp in (
        "https://evil.example",
        "http://127.0.0.1:9778",
        "http://localhost:9777",
        "blob:http://127.0.0.1:9777/abc",
        "javascript:void(0)",
    ):
        assert reg.authorization_for(f"{origin}/status", fp) is None
    for url, fp in (
        ("http://127.0.0.1:9778/status", "http://127.0.0.1:9778"),
        ("https://127.0.0.1:9777/status", "https://127.0.0.1:9777"),
        ("http://localhost:9777/status", "http://localhost:9777"),
        ("ws://127.0.0.1:9777/ws", origin),
    ):
        assert reg.authorization_for(url, fp) is None

    assert reg.authorization_for(f"{origin}/tabs", f"{origin}/dashboard", header=False) == "tok"
    reg.clear_origin(origin)
    assert reg.authorization_for(f"{origin}/tabs", origin) is None


def _ensure_interceptor_base_class() -> None:
    """Headless tests stub PySide6 with MagicMock; give adblock a real base."""
    qt_core = sys.modules.get("PySide6.QtWebEngineCore")
    if qt_core is None:
        return
    current = getattr(qt_core, "QWebEngineUrlRequestInterceptor", None)
    if isinstance(current, type):
        return

    class _QtInterceptorStub:
        def __init__(self, *args, **kwargs):
            pass

    qt_core.QWebEngineUrlRequestInterceptor = _QtInterceptorStub


def test_adblock_interceptor_injects_bearer_only_for_registered_loopback(tmp_path):
    _ensure_interceptor_base_class()
    from browser_core.adblock import AdBlockInterceptor
    from browser_core.loopback_auth import LoopbackAuthRegistry

    reg = LoopbackAuthRegistry()
    assert reg.register("http://127.0.0.1:9777", "tok-123")
    # enabled=False + main-frame: injection must still happen (before both returns).
    interceptor = AdBlockInterceptor(
        enabled=False, list_path=tmp_path / "no-such-list.txt", loopback_auth=reg
    )

    class _Url:
        def __init__(self, value: str):
            self._value = value

        def host(self):
            return self._value.split("://", 1)[1].split("/", 1)[0].split(":")[0]

        def toString(self):  # noqa: N802 - mirrors QUrl
            return self._value

    class _Info:
        def __init__(self, url: str, first_party: str = "", rtype: int = 0):
            self._url = url
            self._fp = first_party
            self._rtype = rtype
            self.headers: dict = {}
            self.blocked = False

        def requestUrl(self):  # noqa: N802 - mirrors QWebEngine API
            return _Url(self._url)

        def firstPartyUrl(self):  # noqa: N802 - mirrors QWebEngine API
            return _Url(self._fp)

        def resourceType(self):  # noqa: N802 - mirrors QWebEngine API
            return self._rtype

        def setHttpHeader(self, name, value):  # noqa: N802 - mirrors Qt API
            self.headers[name] = value

        def block(self, flag):
            self.blocked = flag

    own = "http://127.0.0.1:9777"
    info = _Info(f"{own}/status", f"{own}/dashboard")
    interceptor.interceptRequest(info)
    assert info.headers == {b"Authorization": b"Bearer tok-123"}
    assert info.blocked is False

    internal = _Info(f"{own}/terminal-token", "about:blank", rtype=4)
    interceptor.interceptRequest(internal)
    assert internal.headers.get(b"Authorization") == b"Bearer tok-123"

    external = _Info(f"{own}/status", "https://evil.example/")
    interceptor.interceptRequest(external)
    assert external.headers == {}

    other_port = _Info("http://127.0.0.1:9999/status", "http://127.0.0.1:9999/")
    interceptor.interceptRequest(other_port)
    assert other_port.headers == {}

    reg.clear()
    cleared = _Info(f"{own}/status", f"{own}/dashboard")
    interceptor.interceptRequest(cleared)
    assert cleared.headers == {}


# ── Harness prompt: token file, not raw token ────────────────────────


def test_control_api_hint_uses_token_file_instead_of_raw_token(tmp_path):
    from browser_core.loopback_auth import build_control_api_hint

    token = "raw-browser-api-token-should-never-enter-prompt"
    hint = build_control_api_hint("http://127.0.0.1:9777", token, data_dir=tmp_path)
    assert token not in hint
    assert "http://127.0.0.1:9777" in hint
    token_file = tmp_path / "browser_api_token.txt"
    assert str(token_file) in hint
    assert token_file.read_text(encoding="utf-8") == token
    assert "Authorization: Bearer <token>" in hint

    # The sidebar delegates to this helper and never formats the raw token.
    src = (_REPO_ROOT / "browser" / "browser_ui" / "ai_sidebar.py").read_text(encoding="utf-8")
    assert "build_control_api_hint" in src
    assert "Bearer {token}" not in src


def test_control_api_hint_never_embeds_token_when_file_write_fails(monkeypatch, tmp_path):
    from browser_core import loopback_auth

    token = "raw-browser-api-token-should-never-enter-prompt"
    monkeypatch.setattr(loopback_auth, "write_control_token_file", lambda *a, **k: None)
    hint = loopback_auth.build_control_api_hint("http://127.0.0.1:9777", token, data_dir=tmp_path)
    assert token not in hint
    assert "could not be prepared" in hint


# ── /terminal-token endpoint + WebSocket subprotocol ─────────────────


def _get(port: int, path: str, headers: dict | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request("GET", path, headers=headers or {})
    resp = conn.getresponse()
    body = resp.read().decode("utf-8", "replace")
    conn.close()
    return resp.status, body


def test_terminal_token_route_requires_auth_and_returns_token():
    from browser_core.control_server import make_handler

    handler = make_handler(
        SimpleNamespace(),
        token=SENTINEL,
        settings={"terminal_token": TERM_SENTINEL},
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_port
        status, body = _get(port, "/terminal-token")
        assert status == 401
        assert TERM_SENTINEL not in body

        status, _ = _get(port, "/terminal-token", {"Authorization": "Bearer wrong"})
        assert status == 401

        # Cross-origin browser fetch is rejected even with a valid bearer.
        status, _ = _get(
            port,
            "/terminal-token",
            {"Authorization": f"Bearer {SENTINEL}", "Origin": "https://evil.example"},
        )
        assert status == 403

        status, body = _get(
            port,
            "/terminal-token",
            {"Authorization": f"Bearer {SENTINEL}", "Origin": f"http://127.0.0.1:{port}"},
        )
        assert status == 200
        data = json.loads(body)
        assert data == {"ok": True, "token": TERM_SENTINEL}

        # Legacy cookie compatibility kept for older in-browser tabs/tests.
        status, body = _get(port, "/terminal-token", {"Cookie": f"luckyd_ctl={SENTINEL}"})
        assert status == 200
        assert json.loads(body)["token"] == TERM_SENTINEL

        status, body = _get(port, "/help", {"Authorization": f"Bearer {SENTINEL}"})
        assert status == 200
        routes = [r["route"] for r in json.loads(body)["routes"]]
        assert any("/terminal-token" in r for r in routes)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_terminal_ws_accepts_subprotocol_token_and_legacy_cookie():
    from browser_core.terminal_server import (
        TerminalServer,
        _client_token,
        _select_subprotocol,
    )

    class _WS:
        def __init__(self, headers):
            self.request = SimpleNamespace(headers=headers)

    ws = _WS({"Sec-WebSocket-Protocol": "luckyd-term.abc123"})
    assert _client_token(ws) == "abc123"
    assert TerminalServer(token="abc123")._authorized(ws) is True
    assert TerminalServer(token="wrong")._authorized(ws) is False
    assert TerminalServer()._authorized(ws) is False  # empty token fails closed

    multi = _WS({"sec-websocket-protocol": "foo, luckyd-term.xyz"})
    assert _client_token(multi) == "xyz"

    cookie_ws = _WS({"Cookie": "a=b; luckyd_term=legacy"})
    assert _client_token(cookie_ws) == "legacy"
    assert TerminalServer(token="legacy")._authorized(cookie_ws) is True
    assert _client_token(_WS({})) == ""

    assert _select_subprotocol(None, ["foo", "luckyd-term.xyz"]) == "luckyd-term.xyz"
    assert _select_subprotocol(None, ["foo"]) is None
    assert _select_subprotocol(None, None) is None


def test_terminal_page_fetches_token_same_origin_and_never_embeds_it(tmp_path):
    from browser_core.settings import SettingsStore
    from browser_core.terminal_page import terminal_html

    settings = SettingsStore(tmp_path / "settings.json")
    token = str(settings.get("terminal_token"))
    page = terminal_html(settings)
    assert "fetch('/terminal-token'" in page
    assert "luckyd-term." in page
    assert "new WebSocket(base, ['luckyd-term.' + token])" in page
    assert "?token=" not in page
    assert token not in page


# ── BrowserApp: loopback sync + legacy cookie cleanup ────────────────


def test_browser_app_syncs_loopback_origin_and_deletes_legacy_cookies():
    from browser_core.loopback_auth import (
        LoopbackAuthRegistry,
        clear_legacy_loopback_cookies,
        sync_control_server_auth,
    )

    reg = LoopbackAuthRegistry()
    server = SimpleNamespace(running=True, token="ctl-tok", base_url="http://127.0.0.1:9777")
    assert sync_control_server_auth(reg, server) is True
    assert (
        reg.authorization_for("http://127.0.0.1:9777/tabs", "http://127.0.0.1:9777/dashboard")
        == "Bearer ctl-tok"
    )
    assert sync_control_server_auth(reg, SimpleNamespace(running=False)) is False
    assert (
        reg.authorization_for("http://127.0.0.1:9777/tabs", "http://127.0.0.1:9777/dashboard")
        is None
    )
    assert sync_control_server_auth(reg, server) is True
    assert sync_control_server_auth(reg, None) is False

    specs: list[tuple[str, str, str]] = []

    class _FakeCookie:
        def __init__(self, name: bytes, value: bytes):
            self._name = name.decode("utf-8")
            self._domain = ""
            self._path = ""

        def setDomain(self, domain):  # noqa: N802 - mirrors QNetworkCookie
            self._domain = domain

        def setPath(self, path):  # noqa: N802 - mirrors QNetworkCookie
            self._path = path

        def spec(self):
            return (self._name, self._domain, self._path)

    class _Store:
        def deleteCookie(self, cookie):  # noqa: N802 - mirrors QNetworkCookieStore
            specs.append(cookie.spec())

    class _Profile:
        def cookieStore(self):  # noqa: N802 - mirrors QWebEngineProfile
            return _Store()

    removed = clear_legacy_loopback_cookies(_Profile(), _FakeCookie)
    assert removed == 4
    assert specs == [
        ("luckyd_ctl", "127.0.0.1", "/"),
        ("luckyd_ctl", "localhost", "/"),
        ("luckyd_term", "127.0.0.1", "/"),
        ("luckyd_term", "localhost", "/"),
    ]

    src = (_REPO_ROOT / "browser" / "browser_app.py").read_text(encoding="utf-8")
    assert "def install_local_auth_cookies(self, profile)" in src
    assert "profile.setUrlRequestInterceptor(self.adblock)" in src
    assert "clear_legacy_loopback_cookies(profile, QNetworkCookie)" in src
    assert "sync_control_server_auth" in src


# ── main.py --json + VS Code extension ───────────────────────────────


def test_main_json_stdin_prompt_resolution(monkeypatch):
    import main

    class _Stdin(io.StringIO):
        def __init__(self, text: str, tty: bool = False):
            super().__init__(text)
            self._tty = tty

        def isatty(self):
            return self._tty

    monkeypatch.setattr(main.sys, "stdin", _Stdin("  fix the bug \n"))
    assert main._resolve_json_stdin_prompt("", True) == "fix the bug"
    assert main._resolve_json_stdin_prompt("", False) == ""
    assert main._resolve_json_stdin_prompt("explicit", True) == "explicit"

    monkeypatch.setattr(main.sys, "stdin", _Stdin("x", tty=True))
    assert main._resolve_json_stdin_prompt("", True) == ""

    monkeypatch.setattr(main.sys, "stdin", _Stdin("   \n"))
    assert main._resolve_json_stdin_prompt("", True) == ""


def test_emit_agent_event_flushes_json_line(monkeypatch):
    import main

    class _Out:
        def __init__(self):
            self.writes = []
            self.flushes = 0

        def write(self, text):
            self.writes.append(text)

        def flush(self):
            self.flushes += 1

    out = _Out()
    monkeypatch.setattr(main.sys, "stdout", out)
    main._emit_agent_event({"type": "token", "text": "hi"})
    assert out.flushes == 1
    assert out.writes[0].endswith("\n")
    assert json.loads(out.writes[0]) == {"type": "token", "text": "hi"}


def test_vscode_extension_uses_json_mode_and_handles_stream_events():
    src = (_REPO_ROOT / "vscode-extension" / "extension.js").read_text(encoding="utf-8")
    assert "const args = ['--json'];" in src
    assert "spawn(pythonCmd, ['main.py', ...args]" in src
    for event in ("token", "thinking", "tool_call", "tool_result", "result", "error", "done"):
        assert f"case '{event}':" in src
    assert "type: 'addChunk'" in src
    assert "type: 'setWaiting'" in src
    assert "type: 'error'" in src
    # Never pipes raw JSON lines into the panel as stream text anymore.
    assert "type: 'stream'" not in src


# ── Dependency manifest parity ───────────────────────────────────────


def test_pyproject_runtime_dependencies_cover_requirements():
    try:
        import tomllib
    except ImportError:  # Python 3.10
        import tomli as tomllib

    pyproject = tomllib.loads((_REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    declared_specs = pyproject["project"]["dependencies"]

    def _name(spec: str) -> str:
        raw = re.split(r"[<>=!~;\[\s]", spec.strip(), maxsplit=1)[0]
        return re.sub(r"[-_.]+", "-", raw).lower()

    declared = {_name(spec) for spec in declared_specs if _name(spec)}
    required: set[str] = set()
    for line in (_REPO_ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name = _name(line)
        if name:
            required.add(name)
    missing = required - declared
    assert not missing, f"requirements.txt deps missing from pyproject.toml: {sorted(missing)}"


# ── Coding eval baseline provenance ──────────────────────────────────


def test_coding_eval_baseline_is_labeled_scripted_smoke():
    data = json.loads(
        (_REPO_ROOT / "docs" / "coding_eval_baseline.json").read_text(encoding="utf-8")
    )
    meta = data["metadata"]
    assert meta["mode"] == "deterministic-scripted"
    assert meta["live_llm"] is False
    assert "scripted" in meta["llm"].lower()
    assert "not model" in meta["note"].lower() or "model or answer quality" in meta["note"].lower()
    assert data["total_tokens"] == 0
    assert data["total_cost_usd"] == 0.0


def test_benchmark_report_metadata_roundtrips(tmp_path):
    from tests.benchmarks import BenchmarkReport, BenchmarkRunner

    report = BenchmarkReport(
        suite_name="coding",
        total_tasks=1,
        succeeded=1,
        failed=0,
        success_rate=1.0,
        total_latency_ms=1.0,
        avg_latency_ms=1.0,
        total_tokens=0,
        total_cost_usd=0.0,
        avg_quality_score=0.0,
        metadata={"mode": "deterministic-scripted", "live_llm": False},
    )
    runner = BenchmarkRunner(output_dir=str(tmp_path))
    runner.save_report(report, "report.json")
    loaded = runner.load_baseline("report.json")
    assert loaded is not None
    assert loaded.metadata == {"mode": "deterministic-scripted", "live_llm": False}
    # Older baselines without metadata still load (default empty dict).
    old = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    old.pop("metadata")
    (tmp_path / "old.json").write_text(json.dumps(old), encoding="utf-8")
    old_loaded = runner.load_baseline("old.json")
    assert old_loaded is not None
    assert old_loaded.metadata == {}


# ── Browser README drift ─────────────────────────────────────────────


def test_browser_readme_does_not_advertise_retired_surfaces():
    text = (_REPO_ROOT / "README-LuckyD-Browser.md").read_text(encoding="utf-8")
    assert "Coding Agent HQ" not in text
    assert "Ctrl+Shift+H" not in text
    assert "Workflows" not in text
    assert "/trust" in text
    assert "WebMCP" in text
    assert "Skills marketplace" in text
