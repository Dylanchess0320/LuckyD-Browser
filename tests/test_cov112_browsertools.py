"""Coverage push (cov112) for tools/browser_tools.py and
browser/browser_core/ai_bridge.py.

Targets the clusters left uncovered by test_night6_browser.py and
test_cov_ai_bridge.py / test_night1_ai_bridge.py / test_ai_bridge_fallback.py:
the console-log capture + BrowserConsole tool, _get_page() creation with a
fake Playwright, _discover_control_api() settings resolution,
BrowserControlTool routing/formatting, and ai_bridge's Cline-credit fallback
file path, contributor gating, frozen _env_paths, ollama-pull guard rails,
free-order fallback branches, LiteLLM router-entry translation, call_sync()
rotation, fetch_models() Zen/Go live branches, chat() refresh-failure
branches, and _call() stream-error handling.

Everything is mocked at the module seams the code already uses
(bt._get_page, httpx.AsyncClient/Client/get, cline_session). No network,
no display, no fixed ports, no sleeps; filesystem state lives in tmp_path.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import sys
import time
import types
from pathlib import Path
from urllib.parse import quote

import httpx
import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
_BROWSER_DIR = _REPO_ROOT / "browser"
if str(_BROWSER_DIR) not in sys.path:
    sys.path.append(str(_BROWSER_DIR))
if str(_REPO_ROOT) not in sys.path:
    sys.path.append(str(_REPO_ROOT))

from browser_core import ai_bridge, cline_session
from browser_core.ai_bridge import AIBridge

import tools.browser_tools as bt

_REAL_DISCOVER = bt._discover_control_api


@pytest.fixture(autouse=True)
def _clean_browser_tools(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(bt, "_page", None)
    monkeypatch.setattr(bt, "_browser", None)
    monkeypatch.setattr(bt, "_pw_manager", None)
    monkeypatch.setattr(bt, "_playwright", None)
    monkeypatch.setattr(bt, "_headless", True)
    monkeypatch.setattr(bt, "_device_config", None)
    monkeypatch.setattr(bt, "_storage_state_path", None)
    monkeypatch.setattr(bt, "_intercepts", [])
    monkeypatch.setattr(bt, "_console_logs", [])
    monkeypatch.setattr(bt, "_MAX_CONSOLE_LOGS", 200)
    yield


def _ok(result) -> bool:
    return not bool(getattr(result, "error", False))


# ── browser_tools fakes ────────────────────────────────────────────────


class _FakeTracing:
    def __init__(self):
        self.started_with = None

    async def start(self, **kw):
        self.started_with = kw

    async def stop(self, path=None):
        Path(path).write_bytes(b"fake-trace")


class _FakePageContext:
    def __init__(self):
        self.tracing = _FakeTracing()
        self.cookies_cleared = False
        self.clear_error: Exception | None = None

    async def storage_state(self):
        return {"cookies": [{"name": "c", "value": "v"}], "origins": []}

    async def clear_cookies(self):
        if self.clear_error is not None:
            raise self.clear_error
        self.cookies_cleared = True


class _FakeRoute:
    def __init__(self):
        self.fulfilled_with = None

    async def fulfill(self, status=None):
        self.fulfilled_with = status


class _FakePage:
    def __init__(self):
        self.context = _FakePageContext()
        self.routes: dict = {}
        self.handlers: dict = {}
        self.closed = False
        self.url = "https://example.com/start"
        self.clicked = None
        self.filled = None
        self.pressed = None

    def on(self, event, handler):
        self.handlers[event] = handler

    async def goto(self, url, timeout=None):
        self.url = url

    async def title(self):
        return "Example Title"

    async def content(self):
        return "<html><body><h1>Hi</h1><p>body text</p></body></html>"

    async def evaluate(self, expr):
        return [{"tag": "a", "txt": "link", "id": "go", "cls": "", "href": "/go"}]

    async def click(self, selector, timeout=None):
        self.clicked = selector

    async def fill(self, selector, text, timeout=None):
        self.filled = (selector, text)

    async def press(self, selector, key):
        self.pressed = (selector, key)

    async def screenshot(self, path=None, full_page=False):
        Path(path).write_bytes(b"PNGDATA")

    async def route(self, pattern, handler):
        self.routes[pattern] = handler

    async def close(self):
        self.closed = True


@pytest.fixture()
def fake_page(monkeypatch: pytest.MonkeyPatch) -> _FakePage:
    page = _FakePage()

    async def _get():
        return page

    monkeypatch.setattr(bt, "_get_page", _get)
    return page


# ── _record_console_entry ──────────────────────────────────────────────


def test_record_console_entry_defaults_truncates_and_timestamps() -> None:
    bt._record_console_entry("", "hello")
    bt._record_console_entry(None, 123)  # type: ignore[arg-type]
    bt._record_console_entry("warning", "x" * 3000)
    assert bt._console_logs[0]["type"] == "log"
    assert bt._console_logs[1] == {
        "type": "log",
        "text": "123",
        "ts": bt._console_logs[1]["ts"],
    }
    assert isinstance(bt._console_logs[0]["ts"], float)
    assert len(bt._console_logs[2]["text"]) == 2000


def test_record_console_entry_caps_buffer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bt, "_MAX_CONSOLE_LOGS", 3)
    for i in range(5):
        bt._record_console_entry("log", f"m{i}")
    assert [e["text"] for e in bt._console_logs] == ["m2", "m3", "m4"]


# ── _get_playwright / _get_page creation ───────────────────────────────


def _fake_playwright_modules(factory):
    pkg = types.ModuleType("playwright")
    sub = types.ModuleType("playwright.async_api")
    sub.async_playwright = factory  # type: ignore[attr-defined]
    pkg.async_api = sub  # type: ignore[attr-defined]
    return pkg, sub


async def test_get_playwright_import_success_and_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    def factory():
        raise AssertionError("factory must not be called by _get_playwright")

    pkg, sub = _fake_playwright_modules(factory)
    monkeypatch.setitem(sys.modules, "playwright", pkg)
    monkeypatch.setitem(sys.modules, "playwright.async_api", sub)
    assert await bt._get_playwright() is factory
    assert bt._playwright is factory
    # Cached: a later call returns the same object without re-importing.
    monkeypatch.setitem(sys.modules, "playwright", None)
    monkeypatch.setitem(sys.modules, "playwright.async_api", None)
    assert await bt._get_playwright() is factory


def _install_fake_playwright(monkeypatch: pytest.MonkeyPatch, page, recorder: dict) -> None:
    """Wire bt._playwright to a factory serving `page` via fake objects."""

    class _Ctx:
        async def new_page(self):
            return page

    class _Browser:
        async def new_context(self, **opts):
            recorder["context_opts"] = opts
            return _Ctx()

        async def close(self):
            recorder["browser_closed"] = True

    class _Chromium:
        async def launch(self, headless=None):
            recorder.setdefault("launches", []).append(headless)
            return _Browser()

    class _Root:
        chromium = _Chromium()

    class _Manager:
        async def __aenter__(self):
            return _Root()

        async def __aexit__(self, *exc):
            recorder["manager_exited"] = True
            return False

    def factory():
        return _Manager()

    monkeypatch.setattr(bt, "_playwright", factory)


async def test_get_page_creation_applies_device_state_listeners_and_intercepts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    page = _FakePage()
    recorder: dict = {}
    _install_fake_playwright(monkeypatch, page, recorder)
    device = {"viewport": {"width": 390, "height": 844}, "is_mobile": True}
    state_path = str(tmp_path / "state.json")
    bt._device_config = device
    bt._storage_state_path = state_path
    bt._headless = False
    bt._intercepts = [
        {"pattern": "**/*.png", "status": 204},
        {"pattern": "**/api/*"},  # no status -> default 200 handler
    ]

    got = await bt._get_page()
    assert got is page
    assert recorder["launches"] == [False]  # headed
    assert recorder["context_opts"] == {**device, "storage_state": state_path}
    assert bt._pw_manager is not None and bt._browser is not None

    # Console listener: callable type()/text() accessors.
    class _Msg:
        def type(self):
            return "warning"

        def text(self):
            return "careful"

    page.handlers["console"](_Msg())
    # Console listener: plain attributes (non-callable) are used as-is.
    page.handlers["console"](types.SimpleNamespace(type="error", text="attr-error"))
    # Console listener: neither -> "log" and str(msg).
    page.handlers["console"](types.SimpleNamespace())
    page.handlers["pageerror"](RuntimeError("kaboom"))
    assert [(e["type"], e["text"]) for e in bt._console_logs[:2]] == [
        ("warning", "careful"),
        ("error", "attr-error"),
    ]
    assert bt._console_logs[2]["type"] == "log"
    assert bt._console_logs[2]["text"].startswith("namespace(")
    assert bt._console_logs[3] == {
        "type": "pageerror",
        "text": "kaboom",
        "ts": bt._console_logs[3]["ts"],
    }

    # Pending intercepts were routed, with default status 200 when omitted.
    assert set(page.routes) == {"**/*.png", "**/api/*"}
    route_png, route_api = _FakeRoute(), _FakeRoute()
    await page.routes["**/*.png"](route_png)
    await page.routes["**/api/*"](route_api)
    assert (route_png.fulfilled_with, route_api.fulfilled_with) == (204, 200)

    # Second call reuses the page (no relaunch).
    assert await bt._get_page() is page
    assert recorder["launches"] == [False]


async def test_get_page_without_on_attribute_skips_listeners(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = types.SimpleNamespace()  # no .on at all
    recorder: dict = {}
    _install_fake_playwright(monkeypatch, page, recorder)
    assert await bt._get_page() is page
    assert recorder["launches"] == [True]


async def test_get_page_listener_registration_failure_is_suppressed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = _FakePage()

    def _boom_on(*args):
        raise RuntimeError("on() unsupported")

    page.on = _boom_on  # type: ignore[method-assign]
    recorder: dict = {}
    _install_fake_playwright(monkeypatch, page, recorder)
    assert await bt._get_page() is page


# ── BrowserClose: browser + manager branches ───────────────────────────


class _FakeClosable:
    def __init__(self, fail: bool = False):
        self.closed = False
        self._fail = fail

    async def close(self):
        if self._fail:
            raise RuntimeError("close boom")
        self.closed = True


class _FakeManager:
    def __init__(self, fail: bool = False):
        self.exited = False
        self._fail = fail

    async def __aexit__(self, *exc):
        if self._fail:
            raise RuntimeError("manager boom")
        self.exited = True
        return False


async def test_close_with_page_browser_and_manager() -> None:
    page, browser, manager = _FakePage(), _FakeClosable(), _FakeManager()
    bt._page, bt._browser, bt._pw_manager = page, browser, manager
    r = await bt.BrowserCloseTool().execute()
    assert _ok(r)
    assert page.closed and browser.closed and manager.exited
    assert bt._page is None and bt._browser is None and bt._pw_manager is None


async def test_close_only_browser() -> None:
    browser = _FakeClosable()
    bt._browser = browser
    r = await bt.BrowserCloseTool().execute()
    assert _ok(r) and browser.closed


async def test_close_manager_exit_failure_is_suppressed() -> None:
    bt._pw_manager = _FakeManager(fail=True)
    r = await bt.BrowserCloseTool().execute()
    assert _ok(r)
    assert r.text == "Browser closed."
    assert bt._pw_manager is None and bt._page is None and bt._browser is None


# ── BrowserState error paths ───────────────────────────────────────────


async def test_state_save_error_surfaces(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _bad_get_page():
        raise RuntimeError("disk gone")

    monkeypatch.setattr(bt, "_get_page", _bad_get_page)
    r = await bt.BrowserStateTool().execute(action="save")
    assert not _ok(r)
    assert r.text == "State error: disk gone"


async def test_state_load_invalid_json_surfaces(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".browser_state.json").write_text("{not json", encoding="utf-8")
    r = await bt.BrowserStateTool().execute(action="load")
    assert not _ok(r)
    assert r.text.startswith("State error: ")


async def test_state_load_page_failure_clears_storage_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".browser_state.json").write_text('{"cookies": []}', encoding="utf-8")
    restarted = []

    async def _restart():
        restarted.append(True)
        bt._page = None

    async def _bad_get_page():
        raise RuntimeError("bad state file")

    monkeypatch.setattr(bt, "_restart_browser", _restart)
    monkeypatch.setattr(bt, "_get_page", _bad_get_page)
    r = await bt.BrowserStateTool().execute(action="load")
    assert not _ok(r)
    assert "State error: bad state file" in r.text
    assert restarted == [True]
    # The corrupt path must not poison future pages.
    assert bt._storage_state_path is None


async def test_state_clear_when_page_unavailable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".browser_state.json").write_text("{}", encoding="utf-8")
    bt._storage_state_path = "whatever"

    async def _bad_get_page():
        raise RuntimeError("no page")

    monkeypatch.setattr(bt, "_get_page", _bad_get_page)
    r = await bt.BrowserStateTool().execute(action="clear")
    assert _ok(r)
    assert r.text == "Browser state cleared."
    assert not (tmp_path / ".browser_state.json").exists()
    assert bt._storage_state_path is None


async def test_state_clear_when_clear_cookies_fails(
    fake_page: _FakePage, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".browser_state.json").write_text("{}", encoding="utf-8")
    fake_page.context.clear_error = RuntimeError("cookies locked")
    r = await bt.BrowserStateTool().execute(action="clear")
    assert _ok(r)  # failure inside clear is deliberately swallowed
    assert not (tmp_path / ".browser_state.json").exists()


async def test_state_clear_without_saved_file(
    fake_page: _FakePage, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)  # no .browser_state.json here
    r = await bt.BrowserStateTool().execute(action="clear")
    assert _ok(r)
    assert bt._storage_state_path is None
    assert fake_page.context.cookies_cleared  # live session still wiped


# ── BrowserEmulate branches ────────────────────────────────────────────


def _install_devices(monkeypatch: pytest.MonkeyPatch, devices) -> None:
    fake_pw = types.ModuleType("playwright.async_api")
    fake_pw.devices = devices  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "playwright.async_api", fake_pw)
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))


async def test_emulate_exact_attribute_name_match(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = {"viewport": {"width": 393, "height": 851}}
    _install_devices(monkeypatch, types.SimpleNamespace(Pixel_5=cfg))
    r = await bt.BrowserEmulateTool().execute(device="Pixel_5")
    assert _ok(r)
    assert bt._device_config == cfg
    assert "Emulating: Pixel_5" in r.text


async def test_emulate_underscore_prefixed_device_not_fuzzy_matched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_devices(monkeypatch, types.SimpleNamespace(_Pixel_9={"viewport": {}}))
    r = await bt.BrowserEmulateTool().execute(device="Pixel 9")
    assert not _ok(r)
    assert "not found" in r.text
    assert bt._device_config is None


async def test_emulate_restart_failure_rolls_back_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _bad_restart():
        raise RuntimeError("restart boom")

    previous = {"viewport": {"width": 1, "height": 1}}
    bt._device_config = previous
    monkeypatch.setattr(bt, "_restart_browser", _bad_restart)
    r = await bt.BrowserEmulateTool().execute(device="", width=800, height=600)
    assert not _ok(r)
    assert r.text == "Emulate error: restart boom"
    # Restart failed -> the prior device config is restored, not the new one.
    assert bt._device_config == previous


async def test_emulate_desktop_case_insensitive_and_width_only_resets() -> None:
    bt._device_config = {"viewport": {"width": 1, "height": 1}}
    r = await bt.BrowserEmulateTool().execute(device="DESKTOP")
    assert _ok(r) and bt._device_config is None
    assert "Emulating: DESKTOP" in r.text
    bt._device_config = {"viewport": {"width": 1, "height": 1}}
    r = await bt.BrowserEmulateTool().execute(width=800)  # height missing -> reset
    assert _ok(r) and bt._device_config is None
    assert "Emulating: 800x0" in r.text


# ── BrowserIntercept error paths ───────────────────────────────────────


async def test_intercept_mock_page_failure_surfaces_without_entry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _bad_get_page():
        raise RuntimeError("no page yet")

    monkeypatch.setattr(bt, "_get_page", _bad_get_page)
    r = await bt.BrowserInterceptTool().execute(action="mock", url_pattern="**/ads/*", status=404)
    assert not _ok(r)
    assert r.text == "Intercept error: no page yet"
    # Route was never applied, so no phantom intercept is recorded.
    assert bt._intercepts == []


async def test_intercept_clear_restart_failure_keeps_intercepts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bt._intercepts.append({"pattern": "**/x", "status": 200})

    async def _bad_restart():
        raise RuntimeError("restart boom")

    monkeypatch.setattr(bt, "_restart_browser", _bad_restart)
    r = await bt.BrowserInterceptTool().execute(action="clear")
    assert not _ok(r)
    assert r.text == "Intercept error: restart boom"
    # Restart failed -> routes are still live, so the records stay too.
    assert bt._intercepts == [{"pattern": "**/x", "status": 200}]


async def test_intercept_list_missing_status_defaults_to_200() -> None:
    bt._intercepts.append({"pattern": "**/a"})
    r = await bt.BrowserInterceptTool().execute(action="list")
    assert _ok(r)
    assert "**/a → 200" in r.text
    assert r.metadata["intercepts"] == [{"pattern": "**/a"}]


# ── BrowserToggleHeadless error path ───────────────────────────────────


async def test_toggle_headless_restart_failure_rolls_back_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _bad_restart():
        raise RuntimeError("restart boom")

    monkeypatch.setattr(bt, "_restart_browser", _bad_restart)
    r = await bt.BrowserToggleHeadlessTool().execute(headless=False)
    assert not _ok(r)
    assert r.text == "Headless toggle error: restart boom"
    assert bt._headless is True  # rolled back: restart never applied the flip


# ── BrowserConsoleTool ─────────────────────────────────────────────────


def _seed_console() -> None:
    bt._console_logs.extend(
        [
            {"type": "log", "text": "hello"},
            {"type": "warning", "text": "careful"},
            {"type": "error", "text": "broken"},
            {"type": "pageerror", "text": "uncaught"},
            {"type": "info", "text": "fyi"},
            {},  # missing keys -> defaults in formatting
        ]
    )


async def test_console_empty_list() -> None:
    r = await bt.BrowserConsoleTool().execute()
    assert _ok(r)
    assert r.text == "No console messages or page errors recorded."
    assert r.metadata == {"logs": [], "count": 0}


async def test_console_list_all_with_missing_keys() -> None:
    _seed_console()
    r = await bt.BrowserConsoleTool().execute(action="list")
    assert _ok(r)
    assert r.title == "Browser Console (6)"
    assert r.metadata["count"] == 6
    assert "  [log] hello" in r.text
    assert "  [pageerror] uncaught" in r.text
    assert "\n  [log] " in r.text  # {} entry rendered with defaults


async def test_console_error_level_includes_pageerror() -> None:
    _seed_console()
    r = await bt.BrowserConsoleTool().execute(level="error")
    assert _ok(r)
    assert r.metadata["count"] == 2
    assert "broken" in r.text and "uncaught" in r.text
    assert "hello" not in r.text


async def test_console_level_filter_is_case_and_space_insensitive() -> None:
    _seed_console()
    r = await bt.BrowserConsoleTool().execute(level=" WARNING ")
    assert _ok(r)
    assert r.metadata["logs"] == [{"type": "warning", "text": "careful"}]


async def test_console_unknown_level_yields_empty_message() -> None:
    _seed_console()
    r = await bt.BrowserConsoleTool().execute(level="debug")
    assert _ok(r)
    assert "No console messages" in r.text


async def test_console_limit_takes_most_recent_entries() -> None:
    _seed_console()
    r = await bt.BrowserConsoleTool().execute(limit=2)
    assert [e.get("text") for e in r.metadata["logs"]] == ["fyi", None]
    r = await bt.BrowserConsoleTool().execute(limit=-5)
    assert r.metadata["count"] == 1  # capped below at 1


async def test_console_limit_zero_returns_none_and_huge_is_capped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_console()
    r = await bt.BrowserConsoleTool().execute(limit=0)
    assert r.metadata["count"] == 0  # explicit zero means return none
    monkeypatch.setattr(bt, "_MAX_CONSOLE_LOGS", 3)
    r = await bt.BrowserConsoleTool().execute(limit=9999)
    assert r.metadata["count"] == 3


async def test_console_clear_and_unknown_action() -> None:
    _seed_console()
    r = await bt.BrowserConsoleTool().execute(action="clear")
    assert _ok(r)
    assert r.metadata == {"cleared": True, "count": 0}
    assert bt._console_logs == []
    r = await bt.BrowserConsoleTool().execute(action="explode")
    assert not _ok(r)
    assert r.text == "Unknown action: explode"


async def test_console_corrupt_buffer_surfaces_as_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(bt, "_console_logs", 5)  # not iterable
    r = await bt.BrowserConsoleTool().execute(action="list")
    assert not _ok(r)
    assert r.text.startswith("Browser console error: ")


# ── _discover_control_api ──────────────────────────────────────────────


class _FakeSettingsPath:
    """Path stand-in for _discover_control_api: candidates are served from
    a registry instead of the real filesystem (repo settings.json, home,
    LOCALAPPDATA) so the test is hermetic on every machine."""

    registry: dict = {}
    reads: list = []
    home_dir: Path = Path("unused-home")

    def __init__(self, real):
        self._real = Path(real)

    @classmethod
    def home(cls):
        return cls(cls.home_dir)

    @property
    def parent(self):
        return type(self)(self._real.parent)

    def resolve(self):
        return type(self)(self._real.resolve())

    def __truediv__(self, other):
        return type(self)(self._real / str(other))

    def is_file(self):
        return str(self._real) in type(self).registry

    def read_text(self, encoding=None):
        type(self).reads.append(str(self._real))
        value = type(self).registry[str(self._real)]
        if isinstance(value, Exception):
            raise value
        return value

    def __str__(self):
        return str(self._real)

    def __fspath__(self):
        return str(self._real)


@pytest.fixture()
def settings_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _FakeSettingsPath.registry = {}
    _FakeSettingsPath.reads = []
    _FakeSettingsPath.home_dir = tmp_path / "home"
    monkeypatch.setattr(bt, "Path", _FakeSettingsPath)
    for key in (
        "LUCKYD_API_PORT",
        "BROWSER_API_PORT",
        "LUCKYD_API_TOKEN",
        "BROWSER_API_TOKEN",
        "LOCALAPPDATA",
    ):
        monkeypatch.delenv(key, raising=False)
    home = tmp_path / "home"
    return types.SimpleNamespace(
        cls=_FakeSettingsPath,
        home=home,
        localappdata=tmp_path / "appdata",
        repo_candidate=str(
            Path(bt.__file__).resolve().parent.parent / "browser" / "data" / "settings.json"
        ),
        appdata_candidate=str(tmp_path / "appdata" / "LuckyDBrowser" / "settings.json"),
        home_appdata_candidate=str(home / "AppData" / "Local" / "LuckyDBrowser" / "settings.json"),
        home_dot_candidate=str(home / ".luckyd-browser" / "settings.json"),
    )


def test_discover_explicit_args_short_circuit(settings_path, monkeypatch) -> None:
    monkeypatch.setenv("LUCKYD_API_PORT", "1111")
    monkeypatch.setenv("LUCKYD_API_TOKEN", "envtok")
    settings_path.cls.registry[settings_path.repo_candidate] = RuntimeError("must not read")
    assert bt._discover_control_api(port=1234, token="  tok  ") == (
        "http://127.0.0.1:1234",
        "tok",
    )


def test_discover_env_fallback_order_and_digit_check(settings_path, monkeypatch) -> None:
    monkeypatch.setenv("LUCKYD_API_PORT", "not-a-port")  # non-digit: skipped
    monkeypatch.setenv("BROWSER_API_PORT", "5678")
    monkeypatch.setenv("LUCKYD_API_TOKEN", "   ")  # blank: skipped
    monkeypatch.setenv("BROWSER_API_TOKEN", "envtok")
    assert bt._discover_control_api() == ("http://127.0.0.1:5678", "envtok")


def test_discover_env_port_wins_over_file_port(settings_path, monkeypatch) -> None:
    monkeypatch.setenv("LUCKYD_API_PORT", "4321")
    settings_path.cls.registry[settings_path.repo_candidate] = json.dumps(
        {"browser_api_port": 9999, "browser_api_token": " filetok "}
    )
    assert bt._discover_control_api() == ("http://127.0.0.1:4321", "filetok")


def test_discover_localappdata_candidate_and_break(settings_path, monkeypatch) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(settings_path.localappdata))
    settings_path.cls.registry[settings_path.repo_candidate] = "{oops not json"
    settings_path.cls.registry[settings_path.appdata_candidate] = json.dumps(
        {"browser_api_port": 7777, "browser_api_token": "apptok"}
    )
    settings_path.cls.registry[settings_path.home_dot_candidate] = json.dumps(
        {"browser_api_port": 1111, "browser_api_token": "wrongtok"}
    )
    assert bt._discover_control_api() == ("http://127.0.0.1:7777", "apptok")
    # Both resolved at the LOCALAPPDATA candidate: home candidates unread.
    assert settings_path.home_dot_candidate not in settings_path.cls.reads


def test_discover_skips_bad_candidates_until_home_dotfile(settings_path, monkeypatch) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(settings_path.localappdata))
    settings_path.cls.registry[settings_path.repo_candidate] = "[1, 2]"  # not a dict
    settings_path.cls.registry[settings_path.appdata_candidate] = RuntimeError("read boom")
    settings_path.cls.registry[settings_path.home_appdata_candidate] = json.dumps(
        {"browser_api_port": 0, "browser_api_token": "  "}  # resolves nothing
    )
    settings_path.cls.registry[settings_path.home_dot_candidate] = json.dumps(
        {"browser_api_port": "8888", "browser_api_token": "hometok"}
    )
    assert bt._discover_control_api() == ("http://127.0.0.1:8888", "hometok")
    assert settings_path.home_dot_candidate in settings_path.cls.reads


def test_discover_file_port_only_leaves_token_empty(settings_path) -> None:
    settings_path.cls.registry[settings_path.repo_candidate] = json.dumps(
        {"browser_api_port": 2468}
    )
    assert bt._discover_control_api() == ("http://127.0.0.1:2468", "")


def test_discover_defaults_to_9777_without_any_source(settings_path) -> None:
    assert bt._discover_control_api() == ("http://127.0.0.1:9777", "")


# ── BrowserControlTool ─────────────────────────────────────────────────


class _FakeControlResp:
    def __init__(self, status_code=200, payload=None, text="", json_error=None):
        self.status_code = status_code
        self._payload = payload
        self.text = text
        self._json_error = json_error

    def json(self):
        if self._json_error is not None:
            raise self._json_error
        return self._payload


class _FakeControlClient:
    responses: list = []
    instances: list = []
    error: Exception | None = None

    def __init__(self, timeout=None, trust_env=True):
        self.timeout = timeout
        self.trust_env = trust_env
        self.calls: list = []
        type(self).instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def _next(self):
        if type(self).error is not None:
            raise type(self).error
        return type(self).responses.pop(0)

    async def get(self, url, headers=None):
        self.calls.append(("GET", url, headers, None))
        return self._next()

    async def post(self, url, headers=None, json=None):
        self.calls.append(("POST", url, headers, json))
        return self._next()


@pytest.fixture()
def control_http(monkeypatch: pytest.MonkeyPatch):
    _FakeControlClient.responses = []
    _FakeControlClient.instances = []
    _FakeControlClient.error = None
    monkeypatch.setattr(httpx, "AsyncClient", _FakeControlClient)
    monkeypatch.setattr(
        bt,
        "_discover_control_api",
        lambda port=0, token="": ("http://127.0.0.1:9777", "tok-1"),
    )
    return _FakeControlClient


async def test_control_explicit_port_token_and_normalized_action(
    control_http, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bt, "_discover_control_api", _REAL_DISCOVER)
    control_http.responses.append(_FakeControlResp(payload={"ok": True, "v": 1}))
    r = await bt.BrowserControlTool().execute(action=" STATUS ", port=4321, token="secrettok")
    assert _ok(r)
    assert r.title == "BrowserControl: status"
    call = control_http.instances[0].calls[0]
    assert call[0] == "GET" and call[1] == "http://127.0.0.1:4321/status"
    assert call[2]["Authorization"] == "Bearer secrettok"


async def test_control_no_bearer_header_when_token_empty(
    control_http, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        bt, "_discover_control_api", lambda port=0, token="": ("http://127.0.0.1:9999", "")
    )
    control_http.responses.append(_FakeControlResp(payload={"ok": True}))
    r = await bt.BrowserControlTool().execute(action="status")
    assert _ok(r)
    assert control_http.instances[0].calls[0][2] == {"Content-Type": "application/json"}


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"action": "navigate", "url": "  "}, "url is required"),
        ({"action": "tab_action"}, "tab_op is required"),
        ({"action": "act"}, "act_type is required"),
        ({"action": "eval", "js": " "}, "js is required"),
        ({"action": "ask"}, "question is required"),
        ({"action": "extract", "question": ""}, "question is required"),
        ({"action": "wat"}, "Unknown BrowserControl action"),
    ],
)
async def test_control_validation_errors_make_no_http_calls(control_http, kwargs, message) -> None:
    r = await bt.BrowserControlTool().execute(**kwargs)
    assert not _ok(r)
    assert message in r.text
    assert control_http.instances == []


@pytest.mark.parametrize(
    ("kwargs", "method", "route", "payload"),
    [
        ({"action": "status"}, "GET", "/status", None),
        ({"action": "tabs"}, "GET", "/tabs", None),
        (
            {"action": "navigate", "url": " https://ex.test/a ", "new_tab": True},
            "POST",
            "/navigate",
            {"url": "https://ex.test/a", "new_tab": True},
        ),
        (
            {"action": "new_tab", "url": "https://ex.test/new"},
            "POST",
            "/tab/new",
            {"url": "https://ex.test/new"},
        ),
        ({"action": "new_tab"}, "POST", "/tab/new", {}),
        ({"action": "activate_tab", "index": -3}, "POST", "/tab/activate", {"index": 0}),
        ({"action": "close_tab", "index": 2}, "POST", "/tab/close", {"index": 2}),
        (
            {"action": "tab_action", "tab_op": " pin ", "index": 1, "to_index": 3},
            "POST",
            "/tab/action",
            {"action": "pin", "index": 1, "to_index": 3},
        ),
        ({"action": "undo_tab"}, "POST", "/tabs/undo", {}),
        ({"action": "snapshot"}, "POST", "/snapshot", {}),
        (
            {
                "action": "act",
                "act_type": " click ",
                "index": 4,
                "text": "hi",
                "url": "https://ex.test/p",
            },
            "POST",
            "/act",
            {"action": "click", "index": 4, "text": "hi", "url": "https://ex.test/p"},
        ),
        ({"action": "undo"}, "POST", "/undo", {}),
        ({"action": "eval", "js": "1+1"}, "POST", "/eval", {"js": "1+1"}),
        ({"action": "ask", "question": " what? "}, "POST", "/ask", {"question": "what?"}),
        (
            {"action": "ask", "question": "q", "provider": " zen "},
            "POST",
            "/ask",
            {"question": "q", "provider": "zen"},
        ),
        (
            {"action": "extract", "question": " pull title ", "provider": "p1"},
            "POST",
            "/extract",
            {"instruction": "pull title", "provider": "p1"},
        ),
        (
            {"action": "extract", "question": "pull title"},
            "POST",
            "/extract",
            {"instruction": "pull title"},
        ),
        ({"action": "screenshot"}, "GET", "/screenshot", None),
    ],
)
async def test_control_routing(control_http, kwargs, method, route, payload) -> None:
    data = {"ok": True, "result": 1}
    control_http.responses.append(_FakeControlResp(payload=data))
    r = await bt.BrowserControlTool().execute(**kwargs)
    assert _ok(r), r.text
    call = control_http.instances[0].calls[0]
    assert call[0] == method
    assert call[1] == f"http://127.0.0.1:9777{route}"
    assert call[2]["Authorization"] == "Bearer tok-1"
    assert call[3] == payload
    assert r.metadata == data


async def test_control_screenshot_url_is_quoted(control_http) -> None:
    url = "https://ex.test/a b?x=1&y=2"
    control_http.responses.append(_FakeControlResp(payload={"ok": True}))
    r = await bt.BrowserControlTool().execute(action="screenshot", url=url)
    assert _ok(r)
    assert control_http.instances[0].calls[0][1] == (
        f"http://127.0.0.1:9777/screenshot?url={quote(url)}"
    )


async def test_control_tabs_formatting(control_http) -> None:
    control_http.responses.append(
        _FakeControlResp(
            payload={
                "ok": True,
                "tabs": [
                    {"index": 0, "title": "A", "url": "https://a.test", "active": True},
                    {"index": 1, "title": "B", "url": "https://b.test", "active": False},
                ],
            }
        )
    )
    r = await bt.BrowserControlTool().execute(action="tabs")
    assert _ok(r)
    assert "Open tabs (2):" in r.text
    assert "[*] #0: A — https://a.test" in r.text
    assert "[ ] #1: B — https://b.test" in r.text


async def test_control_snapshot_formatting(control_http) -> None:
    control_http.responses.append(
        _FakeControlResp(
            payload={
                "ok": True,
                "snapshot": {
                    "title": "Page T",
                    "url": "https://ex.test/",
                    "elements": [
                        {"i": 0, "tag": "a", "label": "Home", "text": "ignored"},
                        {"index": 5, "tag": "button", "text": "Send"},
                    ],
                    "text": " visible hello ",
                },
            }
        )
    )
    r = await bt.BrowserControlTool().execute(action="snapshot")
    assert _ok(r)
    assert "Page: Page T" in r.text
    assert "[0] <a> Home" in r.text
    assert "[5] <button> Send" in r.text
    assert "Visible text:\nvisible hello" in r.text


async def test_control_snapshot_non_dict_falls_back_to_json(control_http) -> None:
    data = {"ok": True, "snapshot": [1, 2]}
    control_http.responses.append(_FakeControlResp(payload=data))
    r = await bt.BrowserControlTool().execute(action="snapshot")
    assert _ok(r)
    assert r.text == json.dumps(data, ensure_ascii=False, indent=2)[:6000]


async def test_control_http_error_with_error_field(control_http) -> None:
    data = {"ok": False, "error": "boom"}
    control_http.responses.append(_FakeControlResp(status_code=500, payload=data))
    r = await bt.BrowserControlTool().execute(action="status")
    assert not _ok(r)
    assert r.text == "LuckyD Browser Control API error (/status): boom"
    assert r.title == "BrowserControl status (error)"
    assert r.metadata == data


async def test_control_ok_false_on_http_200_is_error(control_http) -> None:
    control_http.responses.append(
        _FakeControlResp(status_code=200, payload={"ok": False, "error": "dead"})
    )
    r = await bt.BrowserControlTool().execute(action="status")
    assert not _ok(r)
    assert r.text.endswith(": dead")


async def test_control_error_without_error_field_uses_http_status(control_http) -> None:
    control_http.responses.append(_FakeControlResp(status_code=404, payload={}))
    r = await bt.BrowserControlTool().execute(action="status")
    assert not _ok(r)
    assert r.text.endswith(": HTTP 404")
    assert r.metadata == {}


async def test_control_non_json_error_body_truncated(control_http) -> None:
    control_http.responses.append(
        _FakeControlResp(status_code=502, text="x" * 500, json_error=ValueError("no json"))
    )
    r = await bt.BrowserControlTool().execute(action="status")
    assert not _ok(r)
    assert r.text.endswith("x" * 400)
    assert "x" * 401 not in r.text


async def test_control_network_failure_message(control_http) -> None:
    control_http.error = RuntimeError("connection refused")
    r = await bt.BrowserControlTool().execute(action="tabs")
    assert not _ok(r)
    assert r.text.startswith(
        "Could not reach LuckyD Browser Control API at http://127.0.0.1:9777/tabs: "
        "connection refused. Ensure LuckyD Browser is open"
    )


async def test_control_non_dict_json_is_protocol_error(control_http) -> None:
    # resp.json() returning a list is a protocol error, surfaced honestly
    # as such instead of crashing into the generic "could not reach" path.
    control_http.responses.append(_FakeControlResp(payload=["rows"]))
    r = await bt.BrowserControlTool().execute(action="status")
    assert not _ok(r)
    assert "non-object JSON" in r.text
    assert "Could not reach" not in r.text
    assert "non-object" in str(r.metadata.get("error", ""))


def test_format_response_tabs_empty_and_default_truncation() -> None:
    fmt = bt.BrowserControlTool._format_response
    assert fmt("tabs", {"tabs": []}) == "No open tabs."
    out = fmt("status", {"ok": True, "blob": "z" * 7000})
    assert len(out) == 6000


def test_format_response_snapshot_caps_elements_and_text() -> None:
    fmt = bt.BrowserControlTool._format_response
    elements = [{"i": i, "tag": "button", "label": f"L{i}"} for i in range(65)]
    out = fmt("snapshot", {"snapshot": {"title": "T", "url": "u", "elements": elements}})
    assert "Interactive elements (65):" in out
    assert "L59" in out and "L60" not in out
    out = fmt(
        "snapshot",
        {"snapshot": {"title": "T", "url": "u", "elements": [], "text": "y" * 4000}},
    )
    assert out.count("y") == 3000  # visible-text section capped


def test_format_response_snapshot_missing_label_and_index() -> None:
    out = bt.BrowserControlTool._format_response(
        "snapshot",
        {"snapshot": {"elements": [{"tag": "input"}]}},
    )
    assert "[?] <input> " in out


# ── ai_bridge hermetic fixture ─────────────────────────────────────────


@pytest.fixture()
def bridge_state(monkeypatch: pytest.MonkeyPatch) -> dict:
    state: dict = {"env": {}, "local": {}}
    monkeypatch.setattr(ai_bridge, "_load_env", lambda: dict(state["env"]))
    monkeypatch.setattr(AIBridge, "_detect_local", staticmethod(lambda env: dict(state["local"])))
    monkeypatch.setattr(cline_session, "has_session", lambda: False)
    monkeypatch.setattr(ai_bridge, "_route_task", None)
    monkeypatch.setattr(ai_bridge, "_ensure_fresh_detection", None)
    return state


def _bridge(state: dict) -> AIBridge:
    return AIBridge()


# ── Cline-credit fallback file path (core seams forced off) ────────────


@pytest.fixture()
def credit_fallback(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(ai_bridge, "_core_cline_exhausted", None)
    monkeypatch.setattr(ai_bridge, "_core_cline_record", None)
    state_path = tmp_path / "deep" / "cline.json"
    monkeypatch.setenv("LUCKYD_CLINE_CREDIT_STATE", str(state_path))
    return state_path


def test_cline_state_path_override_and_home_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("LUCKYD_CLINE_CREDIT_STATE", str(tmp_path / "s.json"))
    assert ai_bridge._cline_state_path() == tmp_path / "s.json"
    monkeypatch.delenv("LUCKYD_CLINE_CREDIT_STATE", raising=False)
    assert ai_bridge._cline_state_path() == (Path.home() / ".luckyd" / "cline_credit_state.json")


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (json.dumps({"exhausted_at": time.time(), "reason": "x"}), True),
        (json.dumps({"exhausted_at": time.time() - 25 * 60 * 60}), False),
        ("[1, 2]", False),  # not a dict
        ("{}", False),  # missing exhausted_at
        ("not json", False),
    ],
    # Fixed IDs: the payloads embed time.time(), which differs per xdist worker.
    ids=["fresh", "expired", "not-a-dict", "no-timestamp", "not-json"],
)
def test_cline_credit_exhausted_fallback_variants(credit_fallback, content, expected) -> None:
    credit_fallback.parent.mkdir(parents=True, exist_ok=True)
    credit_fallback.write_text(content, encoding="utf-8")
    assert ai_bridge._cline_credit_exhausted() is expected


def test_cline_credit_exhausted_missing_file(credit_fallback) -> None:
    assert ai_bridge._cline_credit_exhausted() is False


def test_cline_credit_exhausted_core_raises_and_core_true(
    monkeypatch: pytest.MonkeyPatch, credit_fallback: Path
) -> None:
    def _boom():
        raise RuntimeError("core down")

    monkeypatch.setattr(ai_bridge, "_core_cline_exhausted", _boom)
    assert ai_bridge._cline_credit_exhausted() is False
    monkeypatch.setattr(ai_bridge, "_core_cline_exhausted", lambda: 1)
    assert ai_bridge._cline_credit_exhausted() is True


def test_record_cline_credit_fallback_writes_truncated_reason(credit_fallback: Path) -> None:
    ai_bridge._record_cline_credit_exhausted("r" * 500)
    data = json.loads(credit_fallback.read_text(encoding="utf-8"))
    assert data["reason"] == "r" * 300
    assert isinstance(data["exhausted_at"], float)
    assert ai_bridge._cline_credit_exhausted() is True


def test_record_cline_credit_fallback_failure_is_suppressed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("not a dir", encoding="utf-8")
    monkeypatch.setattr(ai_bridge, "_core_cline_record", None)
    monkeypatch.setattr(ai_bridge, "_core_cline_exhausted", None)
    monkeypatch.setenv("LUCKYD_CLINE_CREDIT_STATE", str(blocker / "state.json"))
    ai_bridge._record_cline_credit_exhausted("boom")  # must not raise


def test_record_cline_credit_via_core_and_core_failure_suppressed(
    monkeypatch: pytest.MonkeyPatch, credit_fallback: Path
) -> None:
    seen: list = []
    monkeypatch.setattr(ai_bridge, "_core_cline_record", seen.append)
    ai_bridge._record_cline_credit_exhausted("via core")
    assert seen == ["via core"]
    assert not credit_fallback.exists()  # core path does not write the fallback file

    def _boom(reason: str):
        raise RuntimeError("core record down")

    monkeypatch.setattr(ai_bridge, "_core_cline_record", _boom)
    ai_bridge._record_cline_credit_exhausted("still fine")  # suppressed


# ── contributor tier gating ────────────────────────────────────────────


@pytest.mark.parametrize("value", ["1", "true", "YES", "on", " True "])
def test_contributor_enabled_from_process_env_short_circuits(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("LUCKYD_CONTRIBUTOR_TIER", value)

    def _boom():
        raise AssertionError("_load_env must not be consulted")

    monkeypatch.setattr(ai_bridge, "_load_env", _boom)
    assert ai_bridge._contributor_enabled() is True


def test_contributor_enabled_from_env_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LUCKYD_CONTRIBUTOR_TIER", raising=False)
    monkeypatch.setattr(ai_bridge, "_load_env", lambda: {"LUCKYD_CONTRIBUTOR_TIER": "yes"})
    assert ai_bridge._contributor_enabled() is True
    monkeypatch.setattr(ai_bridge, "_load_env", lambda: {"LUCKYD_CONTRIBUTOR_TIER": "0"})
    assert ai_bridge._contributor_enabled() is False


def test_contributor_enabled_load_failure_is_false(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LUCKYD_CONTRIBUTOR_TIER", raising=False)

    def _boom():
        raise RuntimeError("env unreadable")

    monkeypatch.setattr(ai_bridge, "_load_env", _boom)
    assert ai_bridge._contributor_enabled() is False


def test_is_contributor_model_gating() -> None:
    assert ai_bridge._is_contributor_model("muse-spark-1.3-contributor") is True
    assert ai_bridge._is_contributor_model(" Muse-Spark-Contributor ") is True
    # Namespaced catalog ids keep their historical (ungated) behaviour.
    assert ai_bridge._is_contributor_model("cline-pass/muse-spark-1.3-contributor") is False
    assert ai_bridge._is_contributor_model("gpt-5") is False
    assert ai_bridge._is_contributor_model("") is False


# ── _env_paths (frozen / not) and _load_env unreadable continue ────────


def test_env_paths_not_frozen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ai_bridge.sys, "frozen", False, raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "lad"))
    env_file = tmp_path / "repo.env"
    monkeypatch.setattr(ai_bridge, "ENV_PATH", env_file)
    assert ai_bridge._env_paths() == [
        tmp_path / "lad" / "LuckyDBrowser" / ".env",
        env_file,
    ]
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    assert ai_bridge._env_paths()[0] == (
        Path.home() / "AppData" / "Local" / "LuckyDBrowser" / ".env"
    )


def test_env_paths_frozen_uses_executable_dir(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(ai_bridge.sys, "frozen", True, raising=False)
    exe = tmp_path / "bin" / "luckyd"
    monkeypatch.setattr(ai_bridge.sys, "executable", str(exe))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "lad"))
    base = Path(str(exe)).resolve().parent
    user_env = tmp_path / "lad" / "LuckyDBrowser" / ".env"
    assert ai_bridge._env_paths() == [
        base / "_internal" / ".env",
        base / ".env",
        user_env,
    ]


def test_load_env_skips_unreadable_path_and_environ_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    good = tmp_path / "good.env"
    good.write_text("COV112_X=from-file\nCOV112_Y=file-only\n", encoding="utf-8")
    monkeypatch.setattr(ai_bridge, "_env_paths", lambda: [tmp_path / "missing.env", tmp_path, good])
    monkeypatch.setenv("COV112_X", "from-environ")
    env = ai_bridge._load_env()
    assert env["COV112_X"] == "from-environ"
    assert env["COV112_Y"] == "file-only"


# ── start_ollama_pull guard rails ──────────────────────────────────────


@pytest.fixture()
def pull_state(monkeypatch: pytest.MonkeyPatch) -> dict:
    monkeypatch.setattr(AIBridge, "_ollama_pull_inflight", {})
    return AIBridge._ollama_pull_inflight


class _FakePopen:
    instances: list = []

    def __init__(self, argv, stdout=None, stderr=None):
        self.argv = argv
        self.stdout = stdout
        self.stderr = stderr
        self.pid = 9876
        type(self).instances.append(self)


@pytest.mark.parametrize("bad", ["bad model", "a/b", "semi;colon", "x" * 81, "m$(x)"])
def test_start_ollama_pull_rejects_invalid_names(pull_state, monkeypatch, bad) -> None:
    _FakePopen.instances = []
    monkeypatch.setattr(subprocess, "Popen", _FakePopen)
    result = AIBridge.start_ollama_pull(bad)
    assert result == {"started": False, "model": bad, "error": "invalid model name"}
    assert _FakePopen.instances == []


def test_start_ollama_pull_already_running(pull_state, monkeypatch) -> None:
    pull_state["llama3.2:3b"] = time.monotonic()

    def _boom(name):
        raise AssertionError("which must not be consulted while inflight")

    monkeypatch.setattr(shutil, "which", _boom)
    result = AIBridge.start_ollama_pull("llama3.2:3b")
    assert result["started"] is True
    assert result["already_running"] is True
    assert result["command"] == "ollama pull llama3.2:3b"


def test_start_ollama_pull_success(pull_state, monkeypatch, tmp_path: Path) -> None:
    _FakePopen.instances = []
    exe = tmp_path / "ollama"
    exe.write_bytes(b"fake-binary")
    monkeypatch.setattr(shutil, "which", lambda name: str(exe))
    monkeypatch.setattr(subprocess, "Popen", _FakePopen)
    result = AIBridge.start_ollama_pull("llama3.2:3b")
    assert result["started"] is True and result["pid"] == 9876
    proc = _FakePopen.instances[0]
    assert proc.argv == [str(exe.resolve()), "pull", "llama3.2:3b"]
    assert proc.stdout == subprocess.DEVNULL and proc.stderr == subprocess.DEVNULL
    assert "llama3.2:3b" in pull_state


def test_start_ollama_pull_binary_not_found(pull_state, monkeypatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: None)
    result = AIBridge.start_ollama_pull("llama3.2:3b")
    assert result["started"] is False
    assert "not found on PATH" in result["error"]


def test_start_ollama_pull_binary_not_a_file(pull_state, monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: str(tmp_path))  # a directory
    result = AIBridge.start_ollama_pull("llama3.2:3b")
    assert result == {
        "started": False,
        "model": "llama3.2:3b",
        "error": "ollama binary is not a file",
    }


def test_start_ollama_pull_spawn_failure(pull_state, monkeypatch, tmp_path: Path) -> None:
    exe = tmp_path / "ollama"
    exe.write_bytes(b"fake-binary")

    def _bad_popen(*args, **kwargs):
        raise OSError("spawn denied")

    monkeypatch.setattr(shutil, "which", lambda name: str(exe))
    monkeypatch.setattr(subprocess, "Popen", _bad_popen)
    result = AIBridge.start_ollama_pull("llama3.2:3b")
    assert result == {"started": False, "model": "llama3.2:3b", "error": "spawn denied"}
    assert pull_state == {}


# ── _auto_free_order fallback branches ─────────────────────────────────


def test_auto_free_order_uses_static_priority_when_detector_raises(
    bridge_state, monkeypatch
) -> None:
    import core.free_rotation as free_rotation

    def _boom():
        raise RuntimeError("detector down")

    monkeypatch.setattr(ai_bridge, "_effective_free_priority", _boom)
    monkeypatch.setattr(
        free_rotation,
        "FREE_MODEL_PRIORITY",
        [
            ("ollama", "local-model"),  # not registered here -> skipped
            ("cline-usage", "m"),  # registered but not viable -> skipped
            ("openrouter", "openrouter/free"),
            ("google", "gemini-x"),
            ("google", "duplicate-entry"),
        ],
    )
    bridge_state["env"] = {"GOOGLE_API_KEY": "gk", "OPENROUTER_API_KEY": "ok"}
    bridge = _bridge(bridge_state)
    assert bridge._auto_free_order() == ["openrouter", "google"]


def test_auto_free_order_empty_detection_falls_back_to_static_priority(
    bridge_state, monkeypatch
) -> None:
    import core.free_rotation as free_rotation

    monkeypatch.setattr(ai_bridge, "_effective_free_priority", lambda: [])
    monkeypatch.setattr(
        free_rotation, "FREE_MODEL_PRIORITY", [("google", "g"), ("openrouter", "o")]
    )
    bridge_state["env"] = {"GOOGLE_API_KEY": "gk", "OPENROUTER_API_KEY": "ok"}
    assert _bridge(bridge_state)._auto_free_order() == ["google", "openrouter"]


def test_auto_free_order_both_sources_fail_uses_registration_order(
    bridge_state, monkeypatch
) -> None:
    monkeypatch.setattr(
        ai_bridge,
        "_effective_free_priority",
        lambda: (_ for _ in ()).throw(RuntimeError("detector down")),
    )
    monkeypatch.setitem(sys.modules, "core.free_rotation", None)
    bridge_state["env"] = {"GOOGLE_API_KEY": "gk", "OPENROUTER_API_KEY": "ok"}
    assert _bridge(bridge_state)._auto_free_order() == ["google", "openrouter"]


# ── free_detection_report / free_fallback_note ─────────────────────────


def test_free_detection_report_variants(bridge_state, monkeypatch) -> None:
    import core.free_detection as fd

    bridge = _bridge(bridge_state)
    monkeypatch.setattr(fd, "cached_detection", lambda: types.SimpleNamespace(report="RPT"))
    assert bridge.free_detection_report() == "RPT"
    monkeypatch.setattr(fd, "cached_detection", lambda: None)
    assert bridge.free_detection_report() == ""

    def _boom():
        raise RuntimeError("cache corrupt")

    monkeypatch.setattr(fd, "cached_detection", _boom)
    assert bridge.free_detection_report() == ""


def test_free_fallback_note_local_default_is_silent(bridge_state) -> None:
    bridge_state["local"] = {"ollama": ("qwen3:4b", "http://127.0.0.1:11434/v1", "", "openai")}
    assert _bridge(bridge_state).free_fallback_note() == ""


def test_free_fallback_note_no_provider(bridge_state) -> None:
    assert _bridge(bridge_state).free_fallback_note() == (
        "LuckyD (offline) — no free provider available"
    )


def test_free_fallback_note_names_fallback_provider(bridge_state) -> None:
    bridge_state["env"] = {"GOOGLE_API_KEY": "gk"}
    bridge = _bridge(bridge_state)
    assert bridge.free_fallback_note() == (
        f"LuckyD (offline) — using google ({bridge.model_for('google')})"
    )


# ── provider_config session-token refresh ──────────────────────────────


def test_provider_config_cline_session_fresh_token(bridge_state, monkeypatch) -> None:
    bridge_state["env"] = {"OPENAI_API_KEY": "oa-key"}
    monkeypatch.setattr(cline_session, "has_session", lambda: True)
    monkeypatch.setattr(cline_session, "stored_token", lambda: "sess-tok")
    bridge = _bridge(bridge_state)

    def _boom():
        raise RuntimeError("expired")

    monkeypatch.setattr(cline_session, "fresh_token", _boom)
    # Non-Cline providers never trigger a refresh…
    assert bridge.provider_config("openai")["api_key"] == "oa-key"
    # …and a failed Cline refresh falls back to the stored token.
    assert bridge.provider_config("cline-usage")["api_key"] == "sess-tok"

    monkeypatch.setattr(cline_session, "fresh_token", lambda: "fresh-1")
    assert bridge.provider_config("clinepass")["api_key"] == "fresh-1"
    assert bridge.provider_config("cline-usage")["api_key"] == "fresh-1"
    # provider_config returns a fresh dict; it does not write back.
    cfg = bridge.provider_config("cline-usage")
    cfg["api_key"] = "mutated"
    assert bridge._configs["cline-usage"][2] == "sess-tok"
    assert bridge.provider_config("missing") is None


# ── LiteLLM router build / entries / status ────────────────────────────


def _fake_router_module(*, enabled=True, config_error=False, litellm=True):
    class _Cfg:
        def __init__(self):
            self.enabled = enabled

        @classmethod
        def from_env(cls, env):
            if config_error:
                raise RuntimeError("bad router config")
            return cls()

        def explicit_entries(self):
            return ["explicit-entry"]

    class _Entry:
        def __init__(self, name=None, model=None, tier=None, api_base=None, api_key=None):
            self.name, self.model, self.tier = name, model, tier
            self.api_base, self.api_key = api_base, api_key

    class _Router:
        def __init__(self, entries=None, config=None):
            self.entries, self.config = entries, config

        def status(self):
            return {"enabled": True, "chain": ["x"], "health": {}, "litellm_available": True}

    return types.SimpleNamespace(
        RouterConfig=_Cfg,
        RouteEntry=_Entry,
        ModelRouter=_Router,
        TIER_LOCAL="local",
        TIER_FREE="free",
        TIER_CHEAP="cheap",
        litellm_available=lambda: litellm,
    )


def test_build_router_without_router_module(bridge_state, monkeypatch) -> None:
    bridge = _bridge(bridge_state)
    monkeypatch.setattr(ai_bridge, "_model_router", None)
    assert bridge._build_router({}) is None
    assert bridge._router_entry_for("cline-usage") is None


def test_build_router_config_error_and_disabled(bridge_state, monkeypatch) -> None:
    bridge = _bridge(bridge_state)
    monkeypatch.setattr(ai_bridge, "_model_router", _fake_router_module(config_error=True))
    assert bridge._build_router({}) is None
    monkeypatch.setattr(ai_bridge, "_model_router", _fake_router_module(enabled=False))
    assert bridge._build_router({}) is None


def test_build_router_entries_translation_and_skips(bridge_state, monkeypatch) -> None:
    bridge = _bridge(bridge_state)
    bridge._configs = {
        "ollama": ("llama3:8b", "http://127.0.0.1:11434/v1", "", "openai"),
        "lmstudio": ("lm-model", "http://127.0.0.1:1234/v1", "", "openai"),
        "google": ("gemini-x", "https://gen.example/v1beta", "gk", "gemini"),
        "anthropic": ("claude-x", "https://anth.example/v1", "ak", "anthropic"),
        "deepseek": ("deepseek-x", "https://ds.example", "dk", "openai"),
        "groq": ("groq/compound-mini", "https://groq.example/v1", "grk", "openai"),
        "openrouter": ("openrouter/free", "https://or.example/v1", "ork", "openai"),
        "openai": ("gpt-x", "https://oa.example/v1", "ok", "openai"),
        "cline-usage": ("cm", "https://api.cline.bot/api/v1", "", "openai"),
        "weird": ("wm", "https://weird.example/v1", "wk", "native"),
    }
    bridge._local_names = {"ollama", "lmstudio"}
    bridge._clinepass_from_session = True
    monkeypatch.setattr(ai_bridge, "_model_router", _fake_router_module())
    router = bridge._build_router({})
    assert router is not None
    assert router.entries[0] == "explicit-entry"
    by_name = {e.name: e for e in router.entries[1:]}
    # Session-based Cline and unmapped kinds are deliberately not routed.
    assert "cline-usage" not in by_name and "weird" not in by_name
    assert by_name["ollama"].model == "ollama/llama3:8b"
    assert by_name["ollama"].api_base == "http://127.0.0.1:11434"  # /v1 stripped
    assert by_name["ollama"].tier == "local"
    assert by_name["lmstudio"].model == "openai/lm-model"
    assert by_name["lmstudio"].tier == "local"
    assert by_name["google"].model == "gemini/gemini-x" and by_name["google"].tier == "free"
    assert by_name["google"].api_key == "gk"
    assert by_name["anthropic"].model == "anthropic/claude-x"
    assert by_name["anthropic"].tier == "cheap"
    assert by_name["deepseek"].model == "deepseek/deepseek-x"
    assert by_name["groq"].model == "groq/compound-mini" and by_name["groq"].tier == "free"
    assert by_name["openrouter"].model == "openrouter/free"
    assert by_name["openai"].model == "openai/gpt-x"
    assert by_name["openai"].api_base == "https://oa.example/v1"
    assert bridge._router_entry_for("missing") is None
    assert bridge._router_entry_for("weird") is None


def test_router_status_disabled_and_delegated(bridge_state, monkeypatch) -> None:
    bridge = _bridge(bridge_state)
    bridge._router = None
    monkeypatch.setattr(ai_bridge, "_model_router", _fake_router_module(litellm=True))
    assert bridge.router_status() == {
        "enabled": False,
        "litellm_available": True,
        "chain": [],
        "health": {},
    }
    monkeypatch.setattr(ai_bridge, "_model_router", None)
    assert bridge.router_status()["litellm_available"] is False
    sentinel = {"enabled": True, "chain": ["a"], "health": {}, "litellm_available": True}
    bridge._router = types.SimpleNamespace(status=lambda: sentinel)
    assert bridge.router_status() == sentinel


# ── call_sync ──────────────────────────────────────────────────────────


class _FakeSyncResp:
    def __init__(self, status_code=200, payload=None, text="", json_error=None):
        self.status_code = status_code
        self._payload = payload
        self.text = text
        self._json_error = json_error

    def json(self):
        if self._json_error is not None:
            raise self._json_error
        return self._payload


class _FakeSyncClient:
    responses: list = []
    instances: list = []

    def __init__(self, timeout=None, trust_env=True):
        self.timeout = timeout
        self.trust_env = trust_env
        self.calls: list = []
        type(self).instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def post(self, url, json=None, headers=None):
        self.calls.append({"url": url, "json": json, "headers": headers})
        item = type(self).responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


@pytest.fixture()
def sync_http(monkeypatch: pytest.MonkeyPatch):
    _FakeSyncClient.responses = []
    _FakeSyncClient.instances = []
    monkeypatch.setattr(ai_bridge.httpx, "Client", _FakeSyncClient)
    return _FakeSyncClient


def _ok_payload(text: str) -> dict:
    return {"choices": [{"message": {"content": text}}]}


def _tried_models(client) -> list:
    return [c["json"]["model"] for c in client.calls]


def test_call_sync_unregistered_provider(bridge_state, sync_http) -> None:
    bridge = _bridge(bridge_state)
    with pytest.raises(RuntimeError) as caught:
        bridge.call_sync([{"role": "user", "content": "hi"}])
    assert "no AI provider configured" in str(caught.value)
    assert "(auto not registered)" in str(caught.value)
    with pytest.raises(RuntimeError) as caught:
        bridge.call_sync([{"role": "user", "content": "hi"}], provider="nope")
    assert "(nope not registered)" in str(caught.value)
    assert sync_http.instances == []


def test_call_sync_google_mirrors_to_openai_endpoint(bridge_state, sync_http) -> None:
    bridge_state["env"] = {"GOOGLE_API_KEY": "gk"}
    sync_http.responses.append(_FakeSyncResp(payload=_ok_payload("hola")))
    bridge = _bridge(bridge_state)
    assert bridge.call_sync([{"role": "user", "content": "hi"}], provider="google") == "hola"
    client = sync_http.instances[0]
    assert client.calls[0]["url"] == (
        "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    )
    assert client.trust_env is True and client.timeout == 120.0
    assert "temperature" not in client.calls[0]["json"]
    # Winning model/base are pinned back into the config (kind stays gemini).
    pinned = bridge._configs["google"]
    assert pinned[1] == "https://generativelanguage.googleapis.com/v1beta/openai"
    assert pinned[3] == "gemini"


def test_call_sync_anthropic_native_kind_rejected(bridge_state, sync_http) -> None:
    bridge_state["env"] = {"ANTHROPIC_API_KEY": "ak"}
    bridge = _bridge(bridge_state)
    with pytest.raises(RuntimeError, match="not OpenAI-compatible"):
        bridge.call_sync([{"role": "user", "content": "hi"}], provider="anthropic")
    assert sync_http.instances == []


def test_call_sync_rotates_on_network_and_bad_json(bridge_state, sync_http) -> None:
    bridge_state["env"] = {"OPENAI_API_KEY": "k"}
    sync_http.responses.extend(
        [
            ConnectionError("down"),
            _FakeSyncResp(json_error=ValueError("bad json")),
            _FakeSyncResp(payload=_ok_payload("finally")),
        ]
    )
    bridge = _bridge(bridge_state)
    text = bridge.call_sync(
        [{"role": "user", "content": "hi"}],
        provider="openai",
        model="custom-1",
        temperature=0.25,
    )
    assert text == "finally"
    client = sync_http.instances[0]
    assert _tried_models(client) == [
        "custom-1",
        "gpt-6-sol",
        ai_bridge._CLINE_GATEWAY_TOP_MODELS[0],
    ]
    assert all(c["json"]["temperature"] == 0.25 for c in client.calls)
    assert client.calls[0]["headers"]["Authorization"] == "Bearer k"


def test_call_sync_content_list_parts_joined(bridge_state, sync_http) -> None:
    bridge_state["env"] = {"OPENAI_API_KEY": "k"}
    sync_http.responses.append(
        _FakeSyncResp(
            payload={
                "choices": [
                    {
                        "message": {
                            "content": [
                                {"type": "text", "text": "he"},
                                "llo",
                                {"type": "other"},  # dict without text -> ""
                            ]
                        }
                    }
                ]
            }
        )
    )
    bridge = _bridge(bridge_state)
    text = bridge.call_sync(
        [{"role": "user", "content": "hi"}],
        provider="openai",
        model=bridge.model_for("openai"),  # override == configured: single candidate
    )
    assert text == "hello"
    assert len(sync_http.instances[0].calls) == 1


def test_call_sync_cline_candidates_rotate_on_empty_content(bridge_state, sync_http) -> None:
    bridge_state["env"] = {"CLINEPASS_API_KEY": "k"}
    sync_http.responses.extend(
        [
            _FakeSyncResp(payload={"choices": []}),
            _FakeSyncResp(payload=_ok_payload("cline-win")),
        ]
    )
    bridge = _bridge(bridge_state)
    text = bridge.call_sync([{"role": "user", "content": "hi"}], provider="cline-usage")
    assert text == "cline-win"
    assert _tried_models(sync_http.instances[0]) == [
        ai_bridge._CLINE_USAGE_MODEL,
        ai_bridge._CLINE_GATEWAY_TOP_MODELS[1],
    ]


def test_call_sync_all_empty_content_raises(bridge_state, sync_http) -> None:
    bridge_state["env"] = {"OPENAI_API_KEY": "k"}
    sync_http.responses.append(
        _FakeSyncResp(payload={"choices": [{"message": {"content": "   "}}]})
    )
    bridge = _bridge(bridge_state)
    with pytest.raises(RuntimeError) as caught:
        bridge.call_sync([{"role": "user", "content": "hi"}], provider="openai")
    assert str(caught.value) == (
        "openai chat failed (tried ['gpt-6-sol']): openai gpt-6-sol: empty content"
    )


def test_call_sync_http_500_surfaces_last_error(bridge_state, sync_http) -> None:
    bridge_state["env"] = {"OPENAI_API_KEY": "k"}
    sync_http.responses.append(_FakeSyncResp(status_code=500, text="server boom"))
    bridge = _bridge(bridge_state)
    with pytest.raises(RuntimeError) as caught:
        bridge.call_sync([{"role": "user", "content": "hi"}], provider="openai")
    assert "openai gpt-6-sol HTTP 500: server boom" in str(caught.value)
    assert len(sync_http.instances[0].calls) == 1


def test_call_sync_non_rotating_status_breaks(bridge_state, sync_http) -> None:
    bridge_state["env"] = {"OPENAI_API_KEY": "k"}
    sync_http.responses.append(_FakeSyncResp(status_code=403, text="forbidden-plan"))
    bridge = _bridge(bridge_state)
    with pytest.raises(RuntimeError) as caught:
        bridge.call_sync([{"role": "user", "content": "hi"}], provider="openai", model="custom-9")
    assert len(sync_http.instances[0].calls) == 1  # 403 breaks instead of rotating
    assert "HTTP 403: forbidden-plan" in str(caught.value)


def test_call_sync_cline_402_records_and_breaks(bridge_state, sync_http, monkeypatch) -> None:
    bridge_state["env"] = {"CLINEPASS_API_KEY": "k"}
    recorded: list = []
    monkeypatch.setattr(ai_bridge, "_record_cline_credit_exhausted", recorded.append)
    sync_http.responses.append(_FakeSyncResp(status_code=402, text="no credits"))
    bridge = _bridge(bridge_state)
    with pytest.raises(RuntimeError, match="HTTP 402: no credits"):
        bridge.call_sync([{"role": "user", "content": "hi"}], provider="cline-usage")
    assert len(recorded) == 1
    assert "HTTP 402" in recorded[0] and ai_bridge._CLINE_USAGE_MODEL in recorded[0]
    assert len(sync_http.instances[0].calls) == 1


def test_call_sync_go_model_override_candidates_and_session_header(bridge_state, sync_http) -> None:
    bridge_state["env"] = {"OPENCODE_API_KEY": "ok-key"}
    sync_http.responses.extend(
        [
            _FakeSyncResp(status_code=401, text="unauth"),
            _FakeSyncResp(payload=_ok_payload("go-win")),
        ]
    )
    bridge = _bridge(bridge_state)
    text = bridge.call_sync(
        [{"role": "user", "content": "hi"}], provider="opencode-go", model="custom-go"
    )
    assert text == "go-win"
    client = sync_http.instances[0]
    configured = ai_bridge._OPENCODE_GO_DEFAULT
    assert _tried_models(client) == ["custom-go", configured]
    assert all(
        c["headers"]["x-opencode-session"] == bridge._opencode_session_id for c in client.calls
    )


def test_call_sync_go_401_hint_in_final_error(bridge_state, sync_http) -> None:
    bridge_state["env"] = {"OPENCODE_API_KEY": "ok-key"}
    sync_http.responses.append(_FakeSyncResp(status_code=401, text="no-sub"))
    bridge = _bridge(bridge_state)
    with pytest.raises(RuntimeError) as caught:
        bridge.call_sync([{"role": "user", "content": "hi"}], provider="opencode-go")
    assert "HTTP 401: no-sub (OpenCode Go requires an active Go subscription" in str(caught.value)


def test_call_sync_local_bypasses_proxy_and_sends_no_auth(bridge_state, sync_http) -> None:
    bridge_state["local"] = {"ollama": ("qwen3:4b", "http://127.0.0.1:11434/v1", "", "openai")}
    sync_http.responses.append(_FakeSyncResp(payload=_ok_payload("local-ok")))
    bridge = _bridge(bridge_state)
    assert bridge.call_sync([{"role": "user", "content": "hi"}], provider="ollama") == "local-ok"
    client = sync_http.instances[0]
    assert client.trust_env is False
    assert "Authorization" not in client.calls[0]["headers"]


def test_call_sync_non_dict_json_treated_as_empty(bridge_state, sync_http) -> None:
    bridge_state["env"] = {"OPENAI_API_KEY": "k"}
    sync_http.responses.extend(
        [
            _FakeSyncResp(payload=["not", "a", "dict"]),
            _FakeSyncResp(payload=_ok_payload("second")),
        ]
    )
    bridge = _bridge(bridge_state)
    text = bridge.call_sync(
        [{"role": "user", "content": "hi"}], provider="openai", model="custom-1"
    )
    assert text == "second"
    assert _tried_models(sync_http.instances[0])[:2] == ["custom-1", "gpt-6-sol"]


# ── fetch_models extra branches ────────────────────────────────────────


class _FakeModelsResp:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


def test_fetch_models_zen_live_reorders_top_first(bridge_state, monkeypatch) -> None:
    bridge_state["env"] = {"OPENCODE_API_KEY": "zk"}
    seen: dict = {}

    def _get(url, headers=None, timeout=None):
        seen["headers"] = headers
        return _FakeModelsResp(
            {
                "data": [
                    {"id": "custom-zen"},
                    {"id": "gpt-5-nano"},
                    {"id": "gemini-3.5-flash-lite"},
                    {"id": "some-embed-model"},
                ]
            }
        )

    monkeypatch.setattr(ai_bridge.httpx, "get", _get)
    bridge = _bridge(bridge_state)
    # Zen top order: gemini-3.5-flash-lite before gpt-5-nano; custom trails.
    assert bridge.fetch_models("opencode") == [
        "gemini-3.5-flash-lite",
        "gpt-5-nano",
        "custom-zen",
    ]


def test_fetch_models_go_live_filters_non_chat_and_sends_session(bridge_state, monkeypatch) -> None:
    bridge_state["env"] = {"OPENCODE_API_KEY": "zk-go"}
    seen: dict = {}

    def _get(url, headers=None, timeout=None):
        seen["headers"] = headers
        return _FakeModelsResp(
            {
                "data": [
                    {"id": "deepseek-v4.1-flash", "type": "chat"},
                    {"id": "emb-model", "type": "embedding"},
                    {"id": "decision-model", "type": "decision"},
                    {"id": "kimi-k3"},  # no type -> defaults to chat
                    {"id": "custom-go", "type": "chat"},
                ]
            }
        )

    monkeypatch.setattr(ai_bridge.httpx, "get", _get)
    bridge = _bridge(bridge_state)
    assert bridge.fetch_models("opencode-go") == [
        "deepseek-v4.1-flash",
        "kimi-k3",
        "custom-go",
    ]
    assert seen["headers"]["x-opencode-session"] == bridge._opencode_session_id
    assert seen["headers"]["Authorization"] == "Bearer zk-go"
    assert seen["headers"]["User-Agent"] == "LuckyDBrowser/11.2"


def test_fetch_models_clinepass_non_gateway_base_fallback(bridge_state, monkeypatch) -> None:
    bridge = _bridge(bridge_state)
    bridge._configs["clinepass"] = (
        "cline-pass/deepseek-v4-pro",
        "https://example.test/v1",  # not api.cline.bot -> gateway branches skipped
        "k",
        "openai",
    )

    def _get(url, headers=None, timeout=None):
        raise RuntimeError("offline")

    monkeypatch.setattr(ai_bridge.httpx, "get", _get)
    models = bridge.fetch_models("clinepass")
    assert set(models) == set(ai_bridge._CLINEPASS_CATALOG)
    assert models[0] == "cline-pass/deepseek-v4-pro"


def test_fetch_models_cline_usage_non_gateway_base_fallback(bridge_state, monkeypatch) -> None:
    bridge = _bridge(bridge_state)
    bridge._configs["cline-usage"] = (
        "minimax/minimax-m2.5",
        "https://example.test/v1",
        "k",
        "openai",
    )

    def _get(url, headers=None, timeout=None):
        raise RuntimeError("offline")

    monkeypatch.setattr(ai_bridge.httpx, "get", _get)
    models = bridge.fetch_models("cline-usage")
    assert set(models) == set(ai_bridge._CLINE_USAGE_CATALOG)
    assert models[0] == "minimax/minimax-m2.5"


def test_fetch_models_live_other_model_not_pinned(bridge_state, monkeypatch) -> None:
    """Current model outside every catalog and absent from the live list:
    the third pin branch evaluates false and the live list stands."""
    bridge_state["env"] = {"DEEPSEEK_API_KEY": "k"}
    monkeypatch.setattr(
        ai_bridge.httpx,
        "get",
        lambda url, headers=None, timeout=None: _FakeModelsResp({"data": [{"id": "other-model"}]}),
    )
    assert _bridge(bridge_state).fetch_models("deepseek") == ["other-model"]


def test_fetch_models_contributor_filter_follows_opt_in(bridge_state, monkeypatch) -> None:
    bridge_state["env"] = {"DEEPSEEK_API_KEY": "k"}
    monkeypatch.setattr(
        ai_bridge.httpx,
        "get",
        lambda url, headers=None, timeout=None: _FakeModelsResp(
            {"data": [{"id": "muse-spark-1.3-contributor"}, {"id": "other-model"}]}
        ),
    )
    monkeypatch.delenv("LUCKYD_CONTRIBUTOR_TIER", raising=False)
    assert _bridge(bridge_state).fetch_models("deepseek") == ["other-model"]
    monkeypatch.setenv("LUCKYD_CONTRIBUTOR_TIER", "1")
    assert _bridge(bridge_state).fetch_models("deepseek") == [
        "muse-spark-1.3-contributor",
        "other-model",
    ]


# ── chat() refresh / viability branches ────────────────────────────────


def test_chat_fast_path_ghost_pool_member_skipped(bridge_state, monkeypatch) -> None:
    bridge_state["local"] = {"ollama": ("qwen3:4b", "http://127.0.0.1:11434/v1", "", "openai")}
    calls: list = []

    async def _call(name, info, messages, on_token):
        calls.append(name)
        return "ok"

    bridge = _bridge(bridge_state)
    monkeypatch.setattr(bridge, "_call", _call)
    monkeypatch.setattr(bridge, "_free_unlimited_providers", lambda: ["ghost", "ollama"])
    text, name = asyncio.run(bridge.chat([{"role": "user", "content": "hi"}]))
    assert (text, name) == ("ok", "ollama")
    assert calls == ["ollama"]


def test_chat_fast_path_cline_session_refresh_failure(bridge_state, monkeypatch) -> None:
    bridge_state["env"] = {"CLINEPASS_API_KEY": "k"}
    monkeypatch.setattr(
        ai_bridge,
        "_LOCAL_SPECS",
        [("cline-usage", "CLINE_HOST", "https://api.cline.bot/api/v1", "")],
    )

    def _boom():
        raise RuntimeError("session expired — run cline auth")

    monkeypatch.setattr(cline_session, "fresh_token", _boom)
    calls: list = []

    async def _call(name, info, messages, on_token):
        calls.append(name)
        return "never"

    bridge = _bridge(bridge_state)
    bridge._clinepass_from_session = True
    monkeypatch.setattr(bridge, "_call", _call)
    with pytest.raises(
        RuntimeError, match="all free providers failed — last error: session expired"
    ):
        asyncio.run(bridge.chat([{"role": "user", "content": "hi"}]))
    assert calls == []


def _local_cline_bridge(bridge_state, monkeypatch, fresh_token) -> AIBridge:
    bridge_state["env"] = {"CLINEPASS_API_KEY": "k"}
    monkeypatch.setattr(
        ai_bridge,
        "_LOCAL_SPECS",
        [("cline-usage", "CLINE_HOST", "https://example.test/v1", "")],
    )
    monkeypatch.setattr(cline_session, "fresh_token", fresh_token)
    bridge = _bridge(bridge_state)
    bridge._configs["cline-usage"] = ("some-model", "https://example.test/v1", "sess-tok", "openai")
    bridge._clinepass_from_session = True
    return bridge


def test_chat_fast_path_local_cline_session_refresh_success(bridge_state, monkeypatch) -> None:
    bridge = _local_cline_bridge(bridge_state, monkeypatch, lambda: "fresh-tok")
    seen: dict = {}

    async def _call(name, info, messages, on_token):
        seen["token"] = info[2]
        return "local-ok"

    monkeypatch.setattr(bridge, "_call", _call)
    text, name = asyncio.run(bridge.chat([{"role": "user", "content": "hi"}]))
    assert (text, name) == ("local-ok", "cline-usage")
    assert seen["token"] == "fresh-tok"
    assert bridge._configs["cline-usage"][2] == "fresh-tok"


def test_chat_fast_path_local_cline_session_refresh_failure(bridge_state, monkeypatch) -> None:
    def _boom():
        raise RuntimeError("refresh dead")

    bridge = _local_cline_bridge(bridge_state, monkeypatch, _boom)
    calls: list = []

    async def _call(name, info, messages, on_token):
        calls.append(name)
        return "never"

    monkeypatch.setattr(bridge, "_call", _call)
    with pytest.raises(RuntimeError, match="all free providers failed — last error: refresh dead"):
        asyncio.run(bridge.chat([{"role": "user", "content": "hi"}]))
    assert calls == []


def test_chat_generic_loop_skips_non_viable_provider(bridge_state, monkeypatch) -> None:
    bridge_state["env"] = {"GOOGLE_API_KEY": "gk"}
    bridge = _bridge(bridge_state)
    # cline-usage is registered (empty token, no session) -> not viable.
    monkeypatch.setattr(bridge, "_auto_free_order", lambda: ["cline-usage", "google"])
    calls: list = []

    async def _call(name, info, messages, on_token):
        calls.append(name)
        return "cloud-ok"

    monkeypatch.setattr(bridge, "_call", _call)
    text, name = asyncio.run(bridge.chat([{"role": "user", "content": "hi"}]))
    assert (text, name) == ("cloud-ok", "google")
    assert calls == ["google"]


# ── _call: Go header/hint, 402 recording, stream errors ────────────────


class _FakeStreamResp:
    def __init__(self, status=200, chunks=(), body=b""):
        self.status_code = status
        self._chunks = list(chunks)
        self._body = body

    async def aread(self) -> bytes:
        return self._body

    async def aiter_bytes(self):
        for chunk in self._chunks:
            yield chunk


class _FakeStreamCtx:
    def __init__(self, resp):
        self._resp = resp

    async def __aenter__(self):
        return self._resp

    async def __aexit__(self, *exc):
        return False


class _FakeAsyncClient:
    responses: list = []
    last = None

    def __init__(self, timeout=None, trust_env=True):
        self.timeout = timeout
        self.trust_env = trust_env
        self.stream_calls: list = []
        type(self).last = self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def stream(self, method, url, json=None, headers=None):
        self.stream_calls.append((method, url, json, headers))
        resp = type(self).responses.pop(0) if type(self).responses else _FakeStreamResp()
        return _FakeStreamCtx(resp)


@pytest.fixture()
def fake_stream_http(monkeypatch: pytest.MonkeyPatch):
    _FakeAsyncClient.responses = []
    _FakeAsyncClient.last = None
    monkeypatch.setattr(ai_bridge.httpx, "AsyncClient", _FakeAsyncClient)
    return _FakeAsyncClient


_DELTA = b'data: {"choices": [{"delta": {"content": "go-ok"}}]}\n'


def test_call_go_session_header(bridge_state, fake_stream_http) -> None:
    bridge_state["env"] = {"OPENCODE_API_KEY": "ok-key"}
    fake_stream_http.responses.append(_FakeStreamResp(chunks=(_DELTA,)))
    bridge = _bridge(bridge_state)

    async def _run() -> str:
        return await bridge._call(
            "opencode-go",
            bridge._configs["opencode-go"],
            [{"role": "user", "content": "hi"}],
            None,
        )

    assert asyncio.run(_run()) == "go-ok"
    headers = fake_stream_http.last.stream_calls[0][3]
    assert headers["x-opencode-session"] == bridge._opencode_session_id
    assert headers["Authorization"] == "Bearer ok-key"


def test_call_go_http_error_hint(bridge_state, fake_stream_http) -> None:
    bridge_state["env"] = {"OPENCODE_API_KEY": "ok-key"}
    fake_stream_http.responses.append(_FakeStreamResp(status=403, body=b"plan required"))

    async def _run() -> None:
        bridge = _bridge(bridge_state)
        await bridge._call(
            "opencode-go",
            bridge._configs["opencode-go"],
            [{"role": "user", "content": "hi"}],
            None,
        )

    with pytest.raises(RuntimeError) as caught:
        asyncio.run(_run())
    assert str(caught.value) == (
        "opencode-go HTTP 403: plan required "
        "(OpenCode Go requires an active Go subscription on this key)"
    )


def test_call_cline_402_records_credit_exhaustion(
    bridge_state, fake_stream_http, monkeypatch
) -> None:
    bridge_state["env"] = {"CLINEPASS_API_KEY": "k"}
    recorded: list = []
    monkeypatch.setattr(ai_bridge, "_record_cline_credit_exhausted", recorded.append)
    fake_stream_http.responses.append(_FakeStreamResp(status=402, body=b"no credits"))

    async def _run() -> None:
        bridge = _bridge(bridge_state)
        await bridge._call(
            "cline-usage",
            bridge._configs["cline-usage"],
            [{"role": "user", "content": "hi"}],
            None,
        )

    with pytest.raises(RuntimeError, match="cline-usage HTTP 402: no credits"):
        asyncio.run(_run())
    assert len(recorded) == 1
    assert "HTTP 402" in recorded[0] and "no credits" in recorded[0]


def _sse(payload: dict) -> bytes:
    return ("data: " + json.dumps(payload) + "\n").encode()


def test_call_stream_error_402_records_and_raises(
    bridge_state, fake_stream_http, monkeypatch
) -> None:
    bridge_state["env"] = {"CLINEPASS_API_KEY": "k"}
    recorded: list = []
    monkeypatch.setattr(ai_bridge, "_record_cline_credit_exhausted", recorded.append)
    fake_stream_http.responses.append(
        _FakeStreamResp(
            chunks=(_sse({"error": {"message": "payment required", "status": "status 402"}}),)
        )
    )

    async def _run() -> None:
        bridge = _bridge(bridge_state)
        await bridge._call(
            "cline-usage",
            bridge._configs["cline-usage"],
            [{"role": "user", "content": "hi"}],
            None,
        )

    with pytest.raises(RuntimeError) as caught:
        asyncio.run(_run())
    assert str(caught.value) == "cline-usage stream error: HTTP 402: payment required"
    assert len(recorded) == 1 and "stream error" in recorded[0]


def test_call_stream_error_then_delta_recovers(bridge_state, fake_stream_http) -> None:
    bridge_state["env"] = {"OPENAI_API_KEY": "k"}
    fake_stream_http.responses.append(
        _FakeStreamResp(
            chunks=(
                _sse({"error": "transient upstream hiccup"}),
                b'data: {"choices": [{"delta": {"content": "later-ok"}}]}\n',
            )
        )
    )

    async def _run() -> str:
        bridge = _bridge(bridge_state)
        return await bridge._call(
            "openai", bridge._configs["openai"], [{"role": "user", "content": "hi"}], None
        )

    assert asyncio.run(_run()) == "later-ok"


def test_stream_error_detail_branches() -> None:
    detail = AIBridge._stream_error_detail
    assert detail({"message": "m", "code": "c"}) == "m"
    assert detail({"code": "c1"}) == "c1"
    assert detail({"foo": "bar"}) == '{"foo": "bar"}'  # no message/code -> raw json
    assert detail("plain error") == "plain error"
    assert detail({"message": "oops", "status": "status 429"}) == "HTTP 429: oops"
    assert detail("oops status 429") == "oops status 429"  # code already in detail
    assert detail("") == "unknown stream error"
    assert detail(None) == "unknown stream error"
    assert detail("x" * 400) == "x" * 300


# ── remaining-branch extras ────────────────────────────────────────────


def test_onboarding_status_ready_local(bridge_state, monkeypatch) -> None:
    bridge_state["local"] = {"ollama": ("qwen3:4b", "http://127.0.0.1:11434/v1", "", "openai")}
    monkeypatch.setattr(AIBridge, "_local_status", {"ollama": "ok"})
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/ollama")
    bridge = _bridge(bridge_state)
    status = bridge.onboarding_status(recommended_model="qwen3:4b")
    assert status["ready"] is True
    assert status["default_provider"] == "ollama"
    assert status["ollama_installed"] is True
    assert status["ollama_path"] == "/usr/bin/ollama"
    assert status["ollama_state"] == "ok"
    assert status["ollama_running"] is True and status["ollama_has_models"] is True
    assert status["recommended_model"] == "qwen3:4b"
    assert status["cline_credit_exhausted"] is False
    assert [t["id"] for t in status["faq_topics"]] == [
        "ollama",
        "smartscreen",
        "halcyon",
        "cline_zero",
    ]
    assert "qwen3:4b" in status["faq_topics"][0]["summary"]


def test_onboarding_status_nothing_configured(bridge_state, monkeypatch) -> None:
    monkeypatch.setattr(AIBridge, "_local_status", {})
    monkeypatch.setattr(shutil, "which", lambda name: None)
    bridge = _bridge(bridge_state)
    status = bridge.onboarding_status()
    assert status["ready"] is False
    assert status["default_provider"] is None
    assert status["ollama_installed"] is False and status["ollama_path"] == ""
    assert status["ollama_state"] == "not_running"
    assert status["ollama_running"] is False and status["ollama_has_models"] is False
    assert bridge.cline_credit_exhausted() is False


def test_provider_label_opencode_go(bridge_state) -> None:
    bridge_state["env"] = {"OPENCODE_API_KEY": "zk"}
    bridge = _bridge(bridge_state)
    assert bridge.is_opencode_go("opencode-go") is True
    assert bridge.is_opencode_zen("opencode-go") is False  # Go excluded from Zen
    assert bridge.provider_label("opencode-go") == "OpenCode Go"


def test_auto_free_order_detector_unavailable(bridge_state, monkeypatch) -> None:
    import core.free_rotation as free_rotation

    monkeypatch.setattr(ai_bridge, "_effective_free_priority", None)
    monkeypatch.setattr(
        free_rotation, "FREE_MODEL_PRIORITY", [("google", "g"), ("openrouter", "o")]
    )
    bridge_state["env"] = {"GOOGLE_API_KEY": "gk", "OPENROUTER_API_KEY": "ok"}
    assert _bridge(bridge_state)._auto_free_order() == ["google", "openrouter"]


def test_fetch_models_zen_live_failure_uses_catalog(bridge_state, monkeypatch) -> None:
    bridge_state["env"] = {"OPENCODE_API_KEY": "zk"}

    def _get(url, headers=None, timeout=None):
        raise RuntimeError("offline")

    monkeypatch.setattr(ai_bridge.httpx, "get", _get)
    models = _bridge(bridge_state).fetch_models("opencode")
    assert set(models) == set(ai_bridge._ZEN_CATALOG)
    assert models[0] == "gemini-3.5-flash-lite"


def test_fetch_models_go_live_failure_uses_catalog(bridge_state, monkeypatch) -> None:
    bridge_state["env"] = {"OPENCODE_API_KEY": "zk"}

    def _get(url, headers=None, timeout=None):
        raise RuntimeError("offline")

    monkeypatch.setattr(ai_bridge.httpx, "get", _get)
    models = _bridge(bridge_state).fetch_models("opencode-go")
    assert set(models) == set(ai_bridge._OPENCODE_GO_CATALOG)
    assert models[0] == ai_bridge._OPENCODE_GO_DEFAULT


def test_fetch_models_openrouter_live_without_free_router_id(bridge_state, monkeypatch) -> None:
    bridge_state["env"] = {"OPENROUTER_API_KEY": "ok"}
    monkeypatch.setattr(
        ai_bridge.httpx,
        "get",
        lambda url, headers=None, timeout=None: _FakeModelsResp(
            {"data": [{"id": "vendor/model:free"}, {"id": "vendor/paid"}]}
        ),
    )
    assert _bridge(bridge_state).fetch_models("openrouter") == [
        "openrouter/free",
        "vendor/model:free",
        "vendor/paid",
    ]


def test_routed_provider_paid_nonviable_and_viable(bridge_state, monkeypatch) -> None:
    bridge_state["env"] = {"GOOGLE_API_KEY": "gk"}
    bridge = _bridge(bridge_state)
    msgs = [{"role": "user", "content": "hi"}]

    def _decision(provider_name):
        return types.SimpleNamespace(model=types.SimpleNamespace(provider=provider_name))

    # Paid pick: auto mode must never route to a paid provider.
    monkeypatch.setattr(ai_bridge, "_route_task", lambda text, size=0: _decision("openai"))
    assert bridge._routed_provider(msgs) is None
    # Router decision without a provider name.
    monkeypatch.setattr(
        ai_bridge,
        "_route_task",
        lambda text, size=0: types.SimpleNamespace(model=types.SimpleNamespace()),
    )
    assert bridge._routed_provider(msgs) is None
    # Free tier but not registered/viable on this bridge (no GROQ key).
    monkeypatch.setattr(ai_bridge, "_route_task", lambda text, size=0: _decision("groq"))
    assert bridge._routed_provider(msgs) is None
    # Free + viable -> the routed provider wins.
    monkeypatch.setattr(ai_bridge, "_route_task", lambda text, size=0: _decision("google"))
    assert bridge._routed_provider(msgs) == "google"


def test_chat_litellm_router_success_short_circuits(bridge_state, monkeypatch) -> None:
    class _FakeLLMRouter:
        async def chat(self, messages, on_token):
            return ("router-text", "google")

    async def _boom(*args):
        raise AssertionError("legacy _call must not run when the router answers")

    bridge = _bridge(bridge_state)
    bridge._router = _FakeLLMRouter()
    monkeypatch.setattr(bridge, "_call", _boom)
    assert asyncio.run(bridge.chat([{"role": "user", "content": "hi"}])) == (
        "router-text",
        "google",
    )


def test_chat_fast_path_cline_session_refresh_success(bridge_state, monkeypatch) -> None:
    bridge_state["env"] = {"CLINEPASS_API_KEY": "k"}
    monkeypatch.setattr(
        ai_bridge,
        "_LOCAL_SPECS",
        [("cline-usage", "CLINE_HOST", "https://api.cline.bot/api/v1", "")],
    )
    monkeypatch.setattr(cline_session, "fresh_token", lambda: "fresh-fast-tok")
    seen: dict = {}

    async def _call(name, info, messages, on_token):
        seen["token"] = info[2]
        seen["model"] = info[0]
        return "cline-fast-ok"

    bridge = _bridge(bridge_state)
    bridge._clinepass_from_session = True
    monkeypatch.setattr(bridge, "_call", _call)
    text, name = asyncio.run(bridge.chat([{"role": "user", "content": "hi"}]))
    assert (text, name) == ("cline-fast-ok", "cline-usage")
    assert seen["token"] == "fresh-fast-tok"
    # Refresh happens per trial; the winning trial is pinned to the config.
    assert bridge._configs["cline-usage"][0] == ai_bridge._CLINE_GATEWAY_TOP_MODELS[0]
    assert bridge._configs["cline-usage"][2] == "fresh-fast-tok"


def test_call_stream_error_non_cline_raises(bridge_state, fake_stream_http) -> None:
    bridge_state["env"] = {"OPENAI_API_KEY": "k"}
    fake_stream_http.responses.append(
        _FakeStreamResp(chunks=(_sse({"error": "upstream exploded"}),))
    )

    async def _run() -> None:
        bridge = _bridge(bridge_state)
        await bridge._call(
            "openai", bridge._configs["openai"], [{"role": "user", "content": "hi"}], None
        )

    with pytest.raises(RuntimeError) as caught:
        asyncio.run(_run())
    assert str(caught.value) == "openai stream error: upstream exploded"
