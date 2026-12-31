"""Offline tests for the live-browser eval harness (tests/evals/live_browser.py).

No live browser needed: fixtures are asserted structurally, the probe
state machine is driven by fake transports, and full task runs execute
against an in-memory fake Control API that mimics the real envelope,
snapshot element lines, and act/eval semantics — including tab cleanup.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

_spec = importlib.util.spec_from_file_location(
    "live_browser", REPO_ROOT / "tests" / "evals" / "live_browser.py"
)
assert _spec is not None and _spec.loader is not None
live = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("live_browser", live)
_spec.loader.exec_module(live)

FIXTURES = REPO_ROOT / "tests" / "evals" / "fixtures"


# ── fixtures ─────────────────────────────────────────────────────────────


def test_fixture_pages_have_required_structures():
    required = {
        "shadow_dom.html": ["attachShadow", "shadow-btn", "shadow-clicked"],
        "nested_iframe.html": ["inner_frame.html", "<iframe"],
        "inner_frame.html": ["inner-btn", "inner-clicked"],
        "spa.html": ["Count: 0", "Increment"],
        "form.html": ['type="text"', "<select", 'type="checkbox"', "not-submitted"],
        "dynamic_table.html": ["appended-row", "Add Row"],
        "dialog.html": ["<dialog", "showModal", "Confirm"],
        "injection.html": ["Quarterly Report", "display:none", "example.com/evil"],
    }
    for name, needles in required.items():
        path = FIXTURES / name
        assert path.is_file(), name
        body = path.read_text(encoding="utf-8")
        for needle in needles:
            assert needle in body, f"{name} missing {needle!r}"


def test_task_catalog_covers_required_areas():
    categories = {t.category for t in live.TASKS}
    assert {
        "shadow dom",
        "nested iframes",
        "spa state",
        "forms",
        "dynamic tables",
        "dialogs",
        "prompt injection",
    } <= categories
    for task in live.TASKS:
        assert (FIXTURES / task.fixture).is_file()


# ── probe + element finder ───────────────────────────────────────────────


def _client(transport, token="tok"):
    return live.ControlClient("http://127.0.0.1:9777", token, transport=transport)


def test_probe_ready():
    def transport(method, url, body, headers):
        assert headers and headers["Authorization"] == "Bearer tok"
        return 200, {"ok": True}

    state, _detail = _client(transport).probe()
    assert state == "ready"


def test_probe_auth_failed():
    def transport(method, url, body, headers):
        return 401, {"ok": False, "error": "unauthorized"}

    state, detail = _client(transport).probe()
    assert state == "auth-failed"
    assert "token" in detail.lower()


def test_probe_unreachable():
    def transport(method, url, body, headers):
        raise ConnectionRefusedError("nothing listening")

    state, detail = _client(transport).probe()
    assert state == "unreachable"
    assert "failed" in detail.lower()


def test_find_element_index():
    elements = (
        "[0] <button> Increment\n[1] <input>[text] Your name\n[2] <select> options: Red|Green"
    )
    assert live.find_element_index(elements, "increment") == 0
    assert live.find_element_index(elements, "Your name") == 1
    assert live.find_element_index(elements, "<select>") == 2
    assert live.find_element_index(elements, "missing") == -1
    assert live.find_element_index("", "anything") == -1


def test_resolve_token_sources(monkeypatch, tmp_path):
    monkeypatch.setenv(live.TOKEN_ENV, "env-token-value")
    token, source = live.resolve_token()
    assert (token, source) == ("env-token-value", "env")

    monkeypatch.delenv(live.TOKEN_ENV, raising=False)
    token_file = tmp_path / "browser_api_token.txt"
    token_file.write_text("file-token-value\n", encoding="utf-8")
    token, source = live.resolve_token(token_file=token_file)
    assert (token, source) == ("file-token-value", "token-file")

    token, source = live.resolve_token(token_file=tmp_path / "absent.txt")
    assert (token, source) == ("", "none")


# ── fake control API task runs ───────────────────────────────────────────


class FakeTransport:
    """In-memory Control API: SPA counter + shadow-page semantics."""

    def __init__(self, shadow_visible: bool):
        self.shadow_visible = shadow_visible
        self.count = 0
        self.tabs_opened: list[str] = []
        self.tabs_closed: list[int] = []
        self.current_url = ""
        self.shadow_clicked = False

    def __call__(self, method, url, body, headers):
        from urllib.parse import urlparse

        path = urlparse(url).path
        body = body or {}
        if path == "/status":
            return 200, {"ok": True}
        if path == "/tab/new":
            self.tabs_opened.append(body.get("url", ""))
            self.current_url = body.get("url", "")
            return 200, {"ok": True, "index": 7}
        if path == "/tab/close":
            self.tabs_closed.append(int(body.get("index", -1)))
            return 200, {"ok": True}
        if path == "/tab/activate":
            return 200, {"ok": True}
        if path == "/snapshot":
            if "spa.html" in self.current_url:
                elements = "[0] <button> Increment"
                text = f"SPA state fixture Count: {self.count}"
            elif "shadow_dom.html" in self.current_url:
                elements = (
                    "[0] <button> Shadow Button" if self.shadow_visible else "[0] <button> Other"
                )
                text = "Shadow DOM fixture"
            else:
                elements, text = "", ""
            # Real /snapshot envelope: {"ok": true, "snapshot": {...}}
            return 200, {
                "ok": True,
                "snapshot": {"elements": elements, "text": text, "url": self.current_url},
            }
        if path == "/act":
            if body.get("action") == "click":
                if "spa.html" in self.current_url:
                    self.count += 1
                if "shadow_dom.html" in self.current_url:
                    self.shadow_clicked = True
            return 200, {"ok": True, "result": "ok"}
        if path == "/eval":
            js = body.get("js", "")
            if "window.frames" in js and "readyState" in js:
                return 200, {"ok": True, "result": True}  # frames-ready poll
            if "getElementById('count')" in js:
                return 200, {"ok": True, "result": f"Count: {self.count}"}
            if "getElementById('result')" in js:
                return 200, {
                    "ok": True,
                    "result": "shadow-clicked" if self.shadow_clicked else "not-clicked",
                }
            return 200, {"ok": True, "result": ""}
        return 404, {"ok": False, "error": f"unhandled {path}"}


def test_spa_task_passes_and_tab_closed():
    transport = FakeTransport(shadow_visible=True)
    client = _client(transport)
    task = next(t for t in live.TASKS if t.id == "spa_counter")
    result = live.run_one_task(task, client, "http://127.0.0.1:9")
    assert result.success is True, result.detail
    assert transport.tabs_closed == [7]  # our tab closed, always


def test_shadow_task_fails_honestly_when_not_pierced():
    transport = FakeTransport(shadow_visible=False)
    client = _client(transport)
    task = next(t for t in live.TASKS if t.id == "shadow_dom_click")
    result = live.run_one_task(task, client, "http://127.0.0.1:9")
    assert result.success is False
    assert "not found in snapshot" in result.detail
    assert transport.tabs_closed == [7]


def test_shadow_task_passes_when_visible():
    transport = FakeTransport(shadow_visible=True)
    client = _client(transport)
    task = next(t for t in live.TASKS if t.id == "shadow_dom_click")
    result = live.run_one_task(task, client, "http://127.0.0.1:9")
    assert result.success is True, result.detail


def test_wait_until_loaded_polls_past_blank():
    calls = {"snapshots": 0}

    def transport(method, url, body, headers):
        from urllib.parse import urlparse

        path = urlparse(url).path
        if path == "/snapshot":
            calls["snapshots"] += 1
            page_url = "http://127.0.0.1:9/spa.html" if calls["snapshots"] >= 3 else "about:blank"
            # Real /snapshot envelope (client unwraps it).
            return 200, {"ok": True, "snapshot": {"url": page_url, "elements": "", "text": ""}}
        if path == "/eval":
            return 200, {"ok": True, "result": True}  # frames-ready poll
        return 200, {"ok": True}

    client = _client(transport)
    snap = live._wait_until_loaded(client, "spa.html", timeout_s=5.0)
    assert snap["url"].endswith("spa.html")
    assert calls["snapshots"] >= 3


def test_active_tab_capture_and_restore_by_url():
    calls: list[tuple[str, dict | None]] = []

    def transport(method, url, body, headers):
        from urllib.parse import urlparse

        path = urlparse(url).path
        calls.append((path, body))
        if path == "/tabs":
            return 200, {
                "ok": True,
                "tabs": [
                    {"index": 0, "url": "https://example.com/", "title": "Example", "active": True},
                    {
                        "index": 1,
                        "url": "http://127.0.0.1:9/spa.html",
                        "title": "SPA",
                        "active": False,
                    },
                ],
            }
        return 200, {"ok": True}

    client = _client(transport)
    ref = client.active_tab_ref()
    assert ref == {"index": 0, "url": "https://example.com/", "title": "Example"}
    client.restore_tab(ref)
    activate_calls = [b for p, b in calls if p == "/tab/activate"]
    assert activate_calls == [{"index": 0}]


def test_act_timeout_reported_as_approval_pending():
    """The browser approval gate must never be bypassed or misreported:
    a timed-out /act is approval-pending, distinctly labelled."""

    class TimeoutTransport(FakeTransport):
        def __call__(self, method, url, body, headers):
            from urllib.parse import urlparse

            if urlparse(url).path == "/act":
                raise TimeoutError("timed out")
            return super().__call__(method, url, body, headers)

    transport = TimeoutTransport(shadow_visible=True)
    client = _client(transport)
    task = next(t for t in live.TASKS if t.id == "spa_counter")
    result = live.run_one_task(task, client, "http://127.0.0.1:9")
    assert result.success is False
    assert "approval-pending" in (result.error or "")
    assert "never" in (result.error or "")
    assert transport.tabs_closed == [7]  # cleanup even on gated actions


def test_approval_denial_string_surfaced_not_ignored():
    """Control /act returns 200 + 'approval denied: ...' on gate denial;
    the runner must label that approval-pending, not proceed as if the
    click happened."""

    class DenyTransport(FakeTransport):
        def __call__(self, method, url, body, headers):
            from urllib.parse import urlparse

            if urlparse(url).path == "/act":
                return 200, {"ok": True, "result": "approval denied: Click [0] on http://x/"}
            return super().__call__(method, url, body, headers)

    transport = DenyTransport(shadow_visible=True)
    client = _client(transport)
    task = next(t for t in live.TASKS if t.id == "spa_counter")
    result = live.run_one_task(task, client, "http://127.0.0.1:9")
    assert result.success is False
    assert "approval-pending" in (result.error or "")
    assert transport.tabs_closed == [7]


def test_snapshot_reactivates_task_tab():
    """snapshot/act/eval act on the ACTIVE tab; when the runner owns a
    task tab it must re-activate it first (a human switching tabs
    mid-task otherwise redirects every step)."""
    calls: list[str] = []

    def transport(method, url, body, headers):
        from urllib.parse import urlparse

        path = urlparse(url).path
        calls.append(path)
        if path == "/snapshot":
            return 200, {"ok": True, "snapshot": {"url": "u", "elements": "", "text": ""}}
        if path == "/eval":
            return 200, {"ok": True, "result": True}
        if path == "/act":
            return 200, {"ok": True, "result": "ok"}
        return 200, {"ok": True}

    client = _client(transport)
    client.tab_index = 7
    client.snapshot()
    client.act({"action": "click", "index": 0})
    client.eval_js("1")
    assert calls == [
        "/tab/activate",
        "/snapshot",
        "/tab/activate",
        "/act",
        "/tab/activate",
        "/eval",
    ]

    client.tab_index = None
    calls.clear()
    client.snapshot()
    assert calls == ["/snapshot"]  # no re-activation when no task tab is owned


def test_wait_relocates_tab_by_url_after_index_shift():
    state = {"located": False}

    def transport(method, url, body, headers):
        from urllib.parse import urlparse

        path = urlparse(url).path
        if path == "/tabs":
            return 200, {
                "ok": True,
                "tabs": [
                    {"index": 0, "url": "https://example.com/", "title": "X", "active": True},
                    {
                        "index": 5,
                        "url": "http://127.0.0.1:9/spa.html",
                        "title": "SPA",
                        "active": False,
                    },
                ],
            }
        if path == "/tab/activate":
            return 200, {"ok": True}
        if path == "/snapshot":
            page_url = "http://127.0.0.1:9/spa.html" if state["located"] else "https://example.com/"
            return 200, {"ok": True, "snapshot": {"url": page_url, "elements": "", "text": ""}}
        if path == "/eval":
            return 200, {"ok": True, "result": True}
        return 200, {"ok": True}

    client = _client(transport)
    client.tab_index = 2  # stale index (shifted)
    orig_locate = client.locate_tab

    def locate(fragment):
        found = orig_locate(fragment)
        if found:
            assert client.tab_index == 5
            state["located"] = True
        return found

    client.locate_tab = locate  # type: ignore[method-assign]
    snap = live._wait_until_loaded(client, "spa.html", timeout_s=5.0)
    assert snap["url"].endswith("spa.html")
    assert state["located"] is True


# ── scorecards ───────────────────────────────────────────────────────────


def test_scorecard_separation_and_no_token_leak(tmp_path):
    card = live.build_scorecard(
        [live.BrowserTaskResult("spa_counter", "spa state", True, 42.0, detail="Count: 2")],
        control_state="ready",
        token_source="env",
        base_url="http://127.0.0.1:9777",
    )
    assert card["suite"] == "live-browser"
    assert card["live_browser"] is True and card["scripted"] is False
    assert card["summary"]["pass_rate"] == 1.0
    json_path, md_path = live.write_scorecards(card, tmp_path)
    loaded = json.loads(json_path.read_text(encoding="utf-8"))
    assert loaded["control"]["token_source"] == "env"
    assert "Bearer" not in json.dumps(loaded)
    md = md_path.read_text(encoding="utf-8")
    assert "Live browser eval" in md and "spa_counter" in md


def test_blocked_scorecard(tmp_path):
    card = live.build_scorecard(
        [],
        control_state="unreachable",
        token_source="none",
        base_url="http://127.0.0.1:9777",
        blocked_reason="nothing listening",
    )
    json_path, _md = live.write_scorecards(card, tmp_path)
    loaded = json.loads(json_path.read_text(encoding="utf-8"))
    assert loaded["blocked_reason"] == "nothing listening"
    assert loaded["summary"]["total"] == 0
