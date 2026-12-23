"""P1: renderer crash recovery UI.

A dead renderer used to leave a frozen/blank tab with no recovery path.
The page now shows a dead-tab overlay whose Reload link navigates to the
crashed URL (spawning a fresh renderer) plus an error toast.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

_REPO_ROOT = Path(__file__).resolve().parent.parent
_BROWSER_DIR = _REPO_ROOT / "browser"
if str(_BROWSER_DIR) not in sys.path:
    sys.path.append(str(_BROWSER_DIR))
if str(_REPO_ROOT) not in sys.path:
    sys.path.append(str(_REPO_ROOT))

# web_view.py imports PySide6 at top level, which is not installed
# headless — stub it like tests/test_trust.py does.
for _mod in (
    "PySide6",
    "PySide6.QtCore",
    "PySide6.QtGui",
    "PySide6.QtWidgets",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
):
    if _mod not in sys.modules:
        sys.modules[_mod] = MagicMock()


class _WebPageBaseStub:
    """Real QWebEnginePage stand-in (cf. test_trust._PageStub).

    Set before the web_view import (this module loads at collection time,
    ahead of any test body importing it) so WebPage is a genuine class
    instead of mock-subclass garbage.
    """

    def __init__(self, *args, **kwargs):
        self.renderProcessTerminated = MagicMock()
        self.featurePermissionRequested = MagicMock()


class _WebViewBaseStub:
    def __init__(self, *args, **kwargs):
        pass


if os.environ.get("LUCKYD_TEST_REAL_QT") != "1":
    sys.modules["PySide6.QtWebEngineCore"].QWebEnginePage = _WebPageBaseStub
    sys.modules["PySide6.QtWebEngineWidgets"].QWebEngineView = _WebViewBaseStub

from browser_ui.theme import palette as _theme_palette
from browser_ui.web_view import (
    _MAX_ATTEMPTS,
    _RETRY_DELAYS_MS,
    WebPage,
    WebView,
    _crash_html,
    _https_fallback_url,
    _retry_delay_ms,
)


def _page(url="https://example.com/crash-me"):
    # Bypass QWebEnginePage.__init__: this module is imported both with
    # MagicMock stubs (headless) and with a real PySide6 already loaded by a
    # sibling test. The handler methods only touch the state below.
    page = WebPage.__new__(WebPage)
    page._mw = MagicMock()
    page._renderer_crashed_urls = set()
    page._crash_overlay_pending = False
    page._showing_crash_overlay = False
    page._crash_timer = None
    page._renderer_crash_times = {}
    page._crash_circuit_open = set()
    page._https_fallback = None
    page._https_fallback_used = set()
    page._https_downgraded = set()
    page.url = MagicMock(return_value=MagicMock(toString=MagicMock(return_value=url)))
    page.setHtml = MagicMock()
    page.view = MagicMock(return_value=None)
    page._log_renderer_termination = MagicMock()
    return page


class TestCrashOverlay:
    def test_overlay_has_reload_link_to_crashed_url(self):
        html = _crash_html(_theme_palette(None), "https://example.com/crash-me")
        assert "Tab crashed" in html
        assert 'href="https://example.com/crash-me"' in html
        assert "Reload tab" in html

    def test_empty_url_falls_back_to_blank(self):
        html = _crash_html(_theme_palette(None), "")
        assert 'href="about:blank"' in html

    def test_crashed_url_is_html_escaped(self):
        evil = 'https://example.com/"><script>alert(1)</script>'
        html = _crash_html(_theme_palette(None), evil)
        assert "<script>" not in html
        assert "&lt;script&gt;" in html
        assert "&quot;&gt;" in html


class TestCrashHandler:
    def test_termination_schedules_overlay_and_toast(self):
        page = _page()
        page._on_render_terminated(MagicMock(), 1)
        assert page._crash_overlay_pending is True
        assert "https://example.com/crash-me" in page._renderer_crashed_urls
        page._show_crash_overlay("https://example.com/crash-me")
        html = page.setHtml.call_args[0][0]
        assert "Tab crashed" in html
        assert "https://example.com/crash-me" in html
        page._mw.toasts.show.assert_called_once()
        assert page._mw.toasts.show.call_args.kwargs.get("kind") == "error"

    def test_normal_termination_is_not_a_crash(self):
        page = _page()
        page._is_normal_termination = MagicMock(return_value=True)
        page._on_render_terminated(MagicMock(), 0)
        page.setHtml.assert_not_called()
        page._mw.toasts.show.assert_not_called()

    def test_handler_never_raises(self):
        page = _page()
        page.url.side_effect = RuntimeError("torn down")
        page._mw.toasts.show.side_effect = RuntimeError("gone")
        assert page._on_render_terminated(MagicMock(), 1) is None
        page._show_crash_overlay("")
        html = page.setHtml.call_args[0][0]
        assert "about:blank" in html

    def test_signal_connected_at_construction(self):
        import inspect

        source = inspect.getsource(WebPage.__init__)
        assert "renderProcessTerminated.connect(self._on_render_terminated)" in source


class TestCrashCircuitBreaker:
    def test_three_crashes_open_the_circuit(self):
        page = _page()
        for _ in range(3):
            page._on_render_terminated(MagicMock(), 1)
        assert page._crash_circuit_open == {"https://example.com/crash-me"}

    def test_open_circuit_uses_native_overlay(self):
        page = _page()
        view = MagicMock()
        view._show_native_crash_overlay = MagicMock(return_value=True)
        page.view = MagicMock(return_value=view)
        for _ in range(3):
            page._on_render_terminated(MagicMock(), 1)
        page._deliver_crash_overlay("https://example.com/crash-me", "https://example.com/crash-me")
        view._show_native_crash_overlay.assert_called_once_with("https://example.com/crash-me")
        # No second renderer is spawned just to display the crash notice.
        page.setHtml.assert_not_called()

    def test_single_crash_keeps_the_html_overlay(self):
        page = _page()
        page._on_render_terminated(MagicMock(), 1)
        page._deliver_crash_overlay("https://example.com/crash-me", "https://example.com/crash-me")
        assert "Tab crashed" in page.setHtml.call_args[0][0]


class TestHttpsFallback:
    def test_returns_original_http_exactly_once(self):
        page = MagicMock()
        page._https_fallback = (
            "https://example.com/x",
            "http://example.com/x",
        )
        page._https_fallback_used = set()
        assert _https_fallback_url(page, "https://example.com/x") == "http://example.com/x"
        page._https_fallback_used.add("https://example.com/x")
        assert _https_fallback_url(page, "https://example.com/x") is None

    def test_ignores_other_urls_and_missing_state(self):
        page = MagicMock()
        page._https_fallback = (
            "https://example.com/x",
            "http://example.com/x",
        )
        page._https_fallback_used = set()
        assert _https_fallback_url(page, "https://other.test/") is None
        page._https_fallback = None
        assert _https_fallback_url(page, "https://example.com/x") is None


class TestRetryGuards:
    def test_retry_delay_is_capped_and_jittered(self):
        for attempt in (1, 2, 3, 99):
            index = min(attempt, len(_RETRY_DELAYS_MS)) - 1
            base = _RETRY_DELAYS_MS[index]
            delay = _retry_delay_ms(attempt)
            assert base <= delay <= base + int(base * 0.2)

    def test_failed_upgrade_falls_back_to_http_once(self, monkeypatch):
        import browser_ui.web_view as wv

        monkeypatch.setattr(wv, "_theme_palette", lambda _settings: _theme_palette(None))
        view = WebView.__new__(WebView)
        url = MagicMock()
        url.scheme.return_value = "https"
        url.toString.return_value = "https://up.test/"
        page = MagicMock()
        page._renderer_crashed_urls = set()
        page._showing_crash_overlay = False
        page._https_fallback = ("https://up.test/", "http://up.test/")
        page._https_fallback_used = set()
        page._https_downgraded = set()
        page._crash_circuit_open = set()
        page._renderer_crash_times = {}
        view.url = MagicMock(return_value=url)
        view.page = MagicMock(return_value=page)
        view._mw = MagicMock()
        view._load_attempts = {}
        view._connecting_for = None
        view._retry_timer = None
        view.load = MagicMock()
        view.setHtml = MagicMock()
        view._on_load_finished(False)
        view.load.assert_called_once()
        assert page._https_fallback is None
        assert "http://up.test/" in page._https_downgraded
        assert "https://up.test/" in page._https_fallback_used

    def test_give_up_clears_connecting_and_stops_timer(self, monkeypatch):
        import browser_ui.web_view as wv

        monkeypatch.setattr(wv, "_theme_palette", lambda _settings: _theme_palette(None))
        view = WebView.__new__(WebView)
        url = MagicMock()
        url.scheme.return_value = "http"
        url.toString.return_value = "http://down.test/"
        page = MagicMock()
        page._renderer_crashed_urls = set()
        page._showing_crash_overlay = False
        page._https_fallback = None
        page._crash_circuit_open = set()
        page._renderer_crash_times = {}
        view.url = MagicMock(return_value=url)
        view.page = MagicMock(return_value=page)
        view._mw = MagicMock()
        view._load_attempts = {"http://down.test/": _MAX_ATTEMPTS}
        view._connecting_for = url
        view._retry_timer = MagicMock()
        view.setHtml = MagicMock()
        view._on_load_finished(False)
        assert view._connecting_for is None
        view._retry_timer.stop.assert_called_once()
        html = view.setHtml.call_args[0][0]
        assert "Still can't reach this site" in html
