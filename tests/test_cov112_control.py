"""Coverage push for the remaining browser_core/control_server.py branches.

Earlier suites covered the auth model, host/origin defenses, the main
route table, and the Qt backend's core paths (test_night1_control.py,
test_night4_control_routes.py, test_cov_control_server.py). This file
covers the rest:

- every remaining GET/POST route handler — chat state/send/provider,
  handoff, cards, claw tasks, mesh doctor, onboarding, keys, the
  unsupported-backend 400s, adblock, passwords, translate, pip, notes,
  runs — driven through a real ThreadingHTTPServer on an ephemeral port
  against hand-written fake backends (a minimal one exposing only the
  core protocol, and a full one implementing every optional method);
- the QtBrowserBackend branches those routes delegate to (adblock,
  passwords, notes, runs, translate, pip, tab actions, undo) driven
  against a hand-written fake Qt app/window/tabs/page;
- small helpers: action_index, _on_gui_thread, ask bridge rebuilding.

The control_server import is LAZY on purpose: this file sorts before
test_cov_control_server.py during collection, and that module installs
its own real QObject stub before importing control_server. Importing
control_server at this module's import time would freeze GuiInvoker's
base class to this file's stub and break its issubclass assertions.
Deferring the import until test runtime means whichever stub won the
collection race is the one control_server sees — and standalone runs
use this file's stub.
"""

from __future__ import annotations

import http.client
import json
import os
import sys
import threading
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

# ── Qt stubs: real QObject base + working Signal (same trick as ──────
# test_cov_control_server.py; see the docstring above for why the
# control_server import itself is deferred).


class _QtObjectStub:
    """Instantiable, subclassable QObject stand-in."""

    def __init__(self, *args, **kwargs):
        pass

    def __getattr__(self, name):
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError(name)
        return MagicMock(name=f"qtstub.{name}")


class _FakeSignal:
    """Minimal synchronous signal: connect() stores slots, emit() calls them."""

    def __init__(self, *types):
        self._slots = []

    def connect(self, slot):
        self._slots.append(slot)

    def emit(self, *args):
        for slot in list(self._slots):
            slot(*args)


# Wholesale stub install only when no real PySide6 was preloaded by
# conftest (LUCKYD_TEST_REAL_QT=1); replacing sys.modules entries under a
# real install silently poisons every real-Qt suite collected afterwards.
if os.environ.get("LUCKYD_TEST_REAL_QT") != "1":
    for _mod in (
        "PySide6",
        "PySide6.QtCore",
        "PySide6.QtGui",
        "PySide6.QtWidgets",
        "PySide6.QtWebEngineCore",
        "PySide6.QtWebEngineWidgets",
    ):
        sys.modules[_mod] = MagicMock()
    sys.modules["PySide6.QtCore"].QObject = _QtObjectStub
    sys.modules["PySide6.QtCore"].Signal = lambda *types: _FakeSignal(*types)


# Real-Qt mode: see test_cov_control_server._fake_event_loop — a real
# QEventLoop.exec() without a QApplication never returns, and the scripted
# pages answer synchronously, so an instant fake loop preserves the
# timing contract the stub suites relied on.
class _FakeEventLoop:
    def exec(self):
        return 0

    def quit(self):
        pass


class _FakeTimer:
    @staticmethod
    def singleShot(_ms, _cb):  # noqa: N802 - Qt API name
        pass


@pytest.fixture(autouse=True)
def _fake_event_loop(monkeypatch):
    if os.environ.get("LUCKYD_TEST_REAL_QT") == "1":
        _qtcore = sys.modules["PySide6.QtCore"]
        monkeypatch.setattr(_qtcore, "QEventLoop", _FakeEventLoop, raising=False)
        monkeypatch.setattr(_qtcore, "QTimer", _FakeTimer, raising=False)


_REPO_ROOT = Path(__file__).resolve().parent.parent
_BROWSER_DIR = _REPO_ROOT / "browser"
if str(_BROWSER_DIR) not in sys.path:
    sys.path.append(str(_BROWSER_DIR))
if str(_REPO_ROOT) not in sys.path:
    sys.path.append(str(_REPO_ROOT))

_cs = None


def _load_cs():
    global _cs
    if _cs is None:
        import browser_core.control_server as cs_module

        _cs = cs_module
    return _cs


TOKEN = "cov112-control-token"


def _authz(extra=None):
    h = {"Authorization": f"Bearer {TOKEN}"}
    if extra:
        h.update(extra)
    return h


def _req(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    hdrs = dict(headers or {})
    payload = None
    if body is not None:
        payload = json.dumps(body).encode()
        hdrs.setdefault("Content-Type", "application/json")
    conn.request(method, path, body=payload, headers=hdrs)
    resp = conn.getresponse()
    data = resp.read()
    out = (
        resp.status,
        resp.getheader("Content-Type", ""),
        resp.getheader("Content-Disposition", ""),
        data,
    )
    conn.close()
    return out


@contextmanager
def _running(backend, **handler_kwargs):
    cs = _load_cs()
    handler = cs.make_handler(backend, token=TOKEN, **handler_kwargs)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    t = threading.Thread(target=lambda: srv.serve_forever(poll_interval=0.05), daemon=True)
    t.start()
    try:
        yield srv.server_address[1]
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=5)


# ── fake HTTP backends ────────────────────────────────────────────────


class _MinimalBackend:
    """Only the core make_handler protocol — no optional methods at all.

    Every ``hasattr(backend, ...)`` guard in the handler must take its
    unsupported branch against this backend.
    """

    def __init__(self):
        self.calls = []

    def _rec(self, name, *args):
        self.calls.append((name, *args))

    def status(self):
        return {"ok": True}

    def tabs(self):
        return [{"index": 0, "url": "https://a.com", "title": "A", "active": True}]

    def navigate(self, url, new_tab):
        self._rec("navigate", url, new_tab)
        return url

    def new_tab(self, url):
        return 3

    def activate_tab(self, index):
        return index

    def close_tab(self, index):
        return True

    def snapshot(self):
        return {"url": "https://a.com"}

    def act(self, body):
        return "acted"

    def eval_js(self, js):
        return {"echo": js}

    def screenshot(self, url):
        return "aGVsbG8="

    def ask(self, question, provider=None, use_page=None):
        self._rec("ask", question, provider, use_page)
        return "answer!"

    def extract(self, instruction, schema, provider):
        return {"field": "value"}

    def set_theme(self, name):
        return name

    def netmon_start(self, url):
        return {"started": True, "target": url}

    def netmon_stop(self):
        return {"stopped": True}

    def netmon_clear(self):
        return {"cleared": True}

    def netmon_events(self, since):
        return {"rows": [], "seq": since}

    def netmon_har(self):
        return {"log": {"entries": []}}


class _FullBackend(_MinimalBackend):
    """Every optional backend method, with scriptable results."""

    def __init__(self):
        super().__init__()
        self.onboarding_value = {"ready": True, "providers": ["fake"]}
        self.undo_stack_value = [{"kind": "scroll", "summary": "scroll down"}]
        self.tab_undo_stack_value = [{"op": "pin", "index": 0}]
        self.undo_tab_result = {"undone": True, "detail": "tab op undone"}
        self.undo_last_result = {"undone": True, "detail": "action undone"}
        self.tab_action_result = {"ok": True, "action": "pin", "index": 0}
        self.adblock_state_value = {"enabled": True, "ads_blocked": 3}
        self.adblock_site_result = {"state": "ok", "host": "example.com", "blocked": True}
        self.adblock_update_result = {"state": "ok", "results": [{"id": "easylist"}]}
        self.adblock_remove_result = {"state": "ok", "removed": True}
        self.passwords_state_value = {
            "entries": [{"origin_url": "https://a.com", "username": "alice"}],
            "supported": True,
        }
        self.passwords_add_result = {"state": "ok", "added": True}
        self.passwords_update_result = {"state": "ok", "updated": True}
        self.passwords_delete_result = {"state": "ok", "deleted": True}
        self.passwords_manage_value = True
        self.passwords_fill_result = {"state": "ok", "filled": True}
        self.translate_status_value = {"supported": True, "target": "en"}
        self.translate_page_result = {"state": "ok", "started": "yes"}
        self.pip_state_value = {"open": False, "kind": "", "url": ""}
        self.pip_pop_result = {"state": "ok", "kind": "direct", "url": "https://v/clip.mp4"}
        self.notes_state_value = {
            "notes": [{"id": 1, "title": "T"}],
            "count": 1,
            "supported": True,
        }
        self.notes_add_result = {"state": "ok", "id": 5}
        self.notes_update_result = {"state": "ok", "updated": True}
        self.notes_delete_result = {"state": "ok", "deleted": True}
        self.notes_manage_value = True
        self.runs_state_value = [{"id": 1, "state": "done"}]
        self.runs_submit_result = {"state": "ok", "id": 9}
        self.runs_log_result = {"state": "ok", "output": "hello", "total": 5}
        self.runs_cancel_result = {"state": "ok", "cancelled": True}

    def onboarding_status(self):
        return dict(self.onboarding_value)

    def undo_stack(self):
        return list(self.undo_stack_value)

    def tab_undo_stack(self):
        return list(self.tab_undo_stack_value)

    def undo_tab_action(self):
        self._rec("undo_tab_action")
        return dict(self.undo_tab_result)

    def undo_last(self):
        self._rec("undo_last")
        return dict(self.undo_last_result)

    def tab_action(self, body):
        self._rec("tab_action", body)
        return dict(self.tab_action_result)

    def adblock_state(self):
        return dict(self.adblock_state_value)

    def adblock_set_site(self, host, blocked):
        self._rec("adblock_set_site", host, blocked)
        return dict(self.adblock_site_result)

    def adblock_update(self, ids):
        self._rec("adblock_update", ids)
        return dict(self.adblock_update_result)

    def adblock_remove_list(self, list_id):
        self._rec("adblock_remove_list", list_id)
        return dict(self.adblock_remove_result)

    def passwords_state(self):
        return dict(self.passwords_state_value)

    def passwords_add(self, origin_url, username, password):
        self._rec("passwords_add", origin_url, username, password)
        return dict(self.passwords_add_result)

    def passwords_update(self, origin_url, username, new_origin, new_username, new_password):
        self._rec("passwords_update", origin_url, username, new_origin, new_username, new_password)
        return dict(self.passwords_update_result)

    def passwords_delete(self, origin_url, username):
        self._rec("passwords_delete", origin_url, username)
        return dict(self.passwords_delete_result)

    def passwords_manage(self):
        self._rec("passwords_manage")
        return self.passwords_manage_value

    def passwords_fill(self, origin_url, username):
        self._rec("passwords_fill", origin_url, username)
        return dict(self.passwords_fill_result)

    def translate_status(self):
        return dict(self.translate_status_value)

    def translate_page(self):
        self._rec("translate_page")
        return dict(self.translate_page_result)

    def pip_state(self):
        return dict(self.pip_state_value)

    def pip_pop(self, url=""):
        self._rec("pip_pop", url)
        return dict(self.pip_pop_result)

    def notes_state(self, query=""):
        self._rec("notes_state", query)
        return dict(self.notes_state_value)

    def notes_add(self, title, body):
        self._rec("notes_add", title, body)
        return dict(self.notes_add_result)

    def notes_update(self, note_id, title, body):
        self._rec("notes_update", note_id, title, body)
        return dict(self.notes_update_result)

    def notes_delete(self, note_id):
        self._rec("notes_delete", note_id)
        return dict(self.notes_delete_result)

    def notes_manage(self):
        self._rec("notes_manage")
        return self.notes_manage_value

    def runs_state(self):
        return list(self.runs_state_value)

    def runs_submit(self, prompt, name="", max_turns=8):
        self._rec("runs_submit", prompt, name, max_turns)
        return dict(self.runs_submit_result)

    def runs_log(self, run_id, since=0):
        self._rec("runs_log", run_id, since)
        return dict(self.runs_log_result)

    def runs_cancel(self, run_id):
        self._rec("runs_cancel", run_id)
        return dict(self.runs_cancel_result)


@pytest.fixture()
def minimal_server():
    backend = _MinimalBackend()
    with _running(backend) as port:
        yield port, backend


@pytest.fixture()
def full_server():
    backend = _FullBackend()
    with _running(backend) as port:
        yield port, backend


# ── action_index ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("action", "expected"),
    [
        ({}, -1),
        ({"index": None}, -1),
        ({"index": ""}, -1),
        ({"index": 0}, 0),  # regression: 0 is the first element, not "missing"
        ({"index": 7}, 7),
        ({"index": "3"}, 3),
    ],
)
def test_action_index(action, expected):
    assert _load_cs().action_index(action) == expected


# ── HTML pages & opener pages ─────────────────────────────────────────


def test_get_chat_page_is_html(full_server):
    port, _be = full_server
    status, ctype, _disp, data = _req(port, "GET", "/chat", headers=_authz())
    assert status == 200
    assert "text/html" in ctype
    assert b"LuckyD Chat" in data


def test_get_setup_page_is_html(full_server):
    port, _be = full_server
    status, ctype, _disp, data = _req(port, "GET", "/setup", headers=_authz())
    assert status == 200
    assert "text/html" in ctype
    assert b"Get Started" in data


def test_get_passwords_page_opener_html(full_server):
    port, _be = full_server
    status, ctype, _disp, data = _req(port, "GET", "/passwords/page", headers=_authz())
    assert status == 200
    assert "text/html" in ctype
    assert b"/passwords/manage" in data
    assert b"Passwords" in data


def test_get_notes_page_opener_html(full_server):
    port, _be = full_server
    status, ctype, _disp, data = _req(port, "GET", "/notes/page", headers=_authz())
    assert status == 200
    assert "text/html" in ctype
    assert b"/notes/manage" in data
    assert b"Notes" in data


def test_get_runs_page_is_html(full_server):
    port, _be = full_server
    status, ctype, _disp, data = _req(port, "GET", "/runs/page", headers=_authz())
    assert status == 200
    assert "text/html" in ctype
    assert b"<html" in data.lower()
    assert len(data) > 1000


@pytest.mark.parametrize(
    "path",
    ["/", "/mesh", "/chat", "/setup", "/terminal", "/network", "/passwords/page"],
)
def test_unauthorized_nav_paths_get_html_401(full_server, path):
    port, _be = full_server
    status, ctype, _disp, data = _req(port, "GET", path)
    assert status == 401
    assert "text/html" in ctype
    assert b"Unauthorized" in data


def test_terminal_asset_unknown_suffix_is_octet_stream(full_server, monkeypatch, tmp_path):
    cs = _load_cs()
    asset = tmp_path / "data.bin"
    asset.write_bytes(b"\x00\x01\x02")
    monkeypatch.setattr(cs, "STATIC_DIR", tmp_path)
    port, _be = full_server
    status, ctype, _disp, data = _req(port, "GET", "/static/terminal/data.bin", headers=_authz())
    assert status == 200
    assert ctype == "application/octet-stream"
    assert data == b"\x00\x01\x02"


def test_status_route_calls_tile_autostart(full_server, monkeypatch):
    from browser_core import tile_registry

    calls = []
    monkeypatch.setattr(tile_registry, "ensure_autostart", lambda: calls.append(True))
    port, _be = full_server
    status, _ctype, _disp, data = _req(port, "GET", "/status", headers=_authz())
    assert status == 200
    assert json.loads(data)["ok"] is True
    assert calls == [True]


# ── /chat/state, /chat/tasks, /chat/task ──────────────────────────────


def _patch_chat_services(monkeypatch, hub=None, claw=None, puck=None, claw_tasks=None):
    """Stub every luckyd_services/provider function /chat/state touches."""
    cs = _load_cs()
    seen = {"claw_tasks_calls": []}
    monkeypatch.setattr(
        cs,
        "hub_state",
        lambda settings, timeout=None: hub or {"state": "ok", "last_seen": 111.0},
    )
    monkeypatch.setattr(
        cs,
        "claw_state",
        lambda settings, timeout=None: (
            claw or {"state": "ok", "last_seen": 222.0, "projects": ["alpha"]}
        ),
    )
    monkeypatch.setattr(
        cs,
        "puck_state",
        lambda settings, timeout=None: puck or {"state": "unconfigured", "last_seen": None},
    )

    def _claw_tasks(settings, timeout=None):
        seen["claw_tasks_calls"].append((settings, timeout))
        return claw_tasks or {"state": "ok", "tasks": []}

    monkeypatch.setattr(cs, "claw_tasks", _claw_tasks)
    monkeypatch.setattr(
        cs, "provider_state", lambda settings, backend=None: {"available": ["kimi"]}
    )
    monkeypatch.setattr(cs, "handoff_state", lambda: {"count": 3})
    monkeypatch.setattr(cs, "cards_state", lambda: {"count": 1})
    return seen


def test_chat_state_projects_from_claw_health(full_server, monkeypatch):
    port, _be = full_server
    seen = _patch_chat_services(monkeypatch)
    status, _ctype, _disp, data = _req(port, "GET", "/chat/state", headers=_authz())
    assert status == 200
    body = json.loads(data)
    assert body["ok"] is True
    assert body["projects"] == ["alpha"]
    assert body["components"]["hub"] == {"state": "ok", "last_seen": 111.0}
    assert body["components"]["claw"]["last_seen"] == 222.0
    assert body["components"]["puck"]["state"] == "unconfigured"
    assert body["components"]["browser"]["state"] == "ok"
    assert body["components"]["browser"]["last_seen"] > 0
    assert body["providers"] == {"available": ["kimi"]}
    assert body["handoff"] == {"count": 3}
    assert body["cards"] == {"count": 1}
    # Claw published an allowlist — no task-history fallback probe.
    assert seen["claw_tasks_calls"] == []


def test_chat_state_projects_fall_back_to_task_history(full_server, monkeypatch):
    port, _be = full_server
    _patch_chat_services(
        monkeypatch,
        claw={"state": "ok", "last_seen": 1.0, "projects": []},
        claw_tasks={
            "state": "ok",
            "tasks": [
                {"project": "beta"},
                {"project": "alpha"},
                {"project": "beta"},
                {"project": ""},
                {"other": 1},
                "junk-row",
            ],
        },
    )
    status, _ctype, _disp, data = _req(port, "GET", "/chat/state", headers=_authz())
    assert status == 200
    assert json.loads(data)["projects"] == ["alpha", "beta"]


def test_chat_state_fallback_stays_empty_when_tasks_unavailable(full_server, monkeypatch):
    port, _be = full_server
    _patch_chat_services(
        monkeypatch,
        claw={"state": "ok", "last_seen": 1.0, "projects": None},
        claw_tasks={"state": "error", "error": "claw down"},
    )
    status, _ctype, _disp, data = _req(port, "GET", "/chat/state", headers=_authz())
    assert status == 200
    assert json.loads(data)["projects"] == []


def test_chat_state_claw_down_skips_fallback(full_server, monkeypatch):
    port, _be = full_server
    seen = _patch_chat_services(
        monkeypatch, claw={"state": "down", "last_seen": None, "projects": None}
    )
    status, _ctype, _disp, data = _req(port, "GET", "/chat/state", headers=_authz())
    assert status == 200
    body = json.loads(data)
    assert body["projects"] == []
    assert body["components"]["claw"]["state"] == "down"
    assert seen["claw_tasks_calls"] == []


def test_chat_tasks_get_proxies_claw_tasks(full_server, monkeypatch):
    cs = _load_cs()
    monkeypatch.setattr(cs, "claw_tasks", lambda settings: {"state": "ok", "tasks": [{"id": "t1"}]})
    port, _be = full_server
    status, _ctype, _disp, data = _req(port, "GET", "/chat/tasks", headers=_authz())
    assert status == 200
    assert json.loads(data) == {"state": "ok", "tasks": [{"id": "t1"}]}


def test_chat_task_get_requires_id(full_server):
    port, _be = full_server
    for path in ("/chat/task", "/chat/task?id="):
        status, _ctype, _disp, data = _req(port, "GET", path, headers=_authz())
        assert status == 400, path
        assert json.loads(data)["error"] == "id required"


def test_chat_task_get_by_id(full_server, monkeypatch):
    cs = _load_cs()
    seen = []

    def _claw_task(settings, job_id):
        seen.append(job_id)
        return {"state": "ok", "task": {"id": job_id, "status": "done"}}

    monkeypatch.setattr(cs, "claw_task", _claw_task)
    port, _be = full_server
    status, _ctype, _disp, data = _req(port, "GET", "/chat/task?id=job-7", headers=_authz())
    assert status == 200
    assert json.loads(data)["task"] == {"id": "job-7", "status": "done"}
    assert seen == ["job-7"]


def test_chat_task_post_submit(full_server, monkeypatch):
    cs = _load_cs()
    seen = []

    def _submit(settings, project, prompt, profile):
        seen.append((project, prompt, profile))
        return {"state": "ok", "id": "job-1"}

    monkeypatch.setattr(cs, "claw_submit", _submit)
    port, _be = full_server
    status, _ctype, _disp, data = _req(
        port,
        "POST",
        "/chat/task",
        body={"project": "  proj ", "prompt": " do it ", "profile": "look"},
        headers=_authz(),
    )
    assert status == 200
    assert json.loads(data) == {"state": "ok", "id": "job-1"}
    assert seen == [("proj", "do it", "look")]


def test_chat_task_post_defaults_profile_to_build(full_server, monkeypatch):
    cs = _load_cs()
    seen = []
    monkeypatch.setattr(
        cs,
        "claw_submit",
        lambda settings, project, prompt, profile: seen.append(profile) or {"state": "ok"},
    )
    port, _be = full_server
    status, _ctype, _disp, _data = _req(
        port,
        "POST",
        "/chat/task",
        body={"project": "p", "prompt": "x"},
        headers=_authz(),
    )
    assert status == 200
    assert seen == ["build"]


@pytest.mark.parametrize(
    "body", [{}, {"project": "p"}, {"prompt": "x"}, {"project": " ", "prompt": "x"}]
)
def test_chat_task_post_requires_project_and_prompt(full_server, body):
    port, _be = full_server
    status, _ctype, _disp, data = _req(port, "POST", "/chat/task", body=body, headers=_authz())
    assert status == 400
    assert json.loads(data)["error"] == "project and prompt required"


def test_chat_task_cancel_roundtrip(full_server, monkeypatch):
    cs = _load_cs()
    seen = []
    monkeypatch.setattr(
        cs,
        "claw_cancel",
        lambda settings, job_id: seen.append(job_id) or {"state": "ok", "cancelled": True},
    )
    port, _be = full_server
    status, _ctype, _disp, data = _req(
        port, "POST", "/chat/task/cancel", body={"id": " job-9 "}, headers=_authz()
    )
    assert status == 200
    assert json.loads(data)["cancelled"] is True
    assert seen == ["job-9"]


def test_chat_task_cancel_requires_id(full_server):
    port, _be = full_server
    status, _ctype, _disp, data = _req(port, "POST", "/chat/task/cancel", body={}, headers=_authz())
    assert status == 400
    assert json.loads(data)["error"] == "id required"


# ── /chat/send, /chat/provider ────────────────────────────────────────


@pytest.mark.parametrize("body", [{}, {"messages": []}, {"messages": "nope"}, {"messages": None}])
def test_chat_send_requires_messages(full_server, body):
    port, _be = full_server
    status, _ctype, _disp, data = _req(port, "POST", "/chat/send", body=body, headers=_authz())
    assert status == 400
    payload = json.loads(data)
    assert payload["state"] == "error"
    assert payload["error"] == "messages required"


def test_chat_send_roundtrip_with_current_provider(full_server, monkeypatch):
    cs = _load_cs()
    seen = {}
    monkeypatch.setattr(cs, "current_provider", lambda settings: "kimi")

    def _hub_chat(settings, messages, provider=None):
        seen["messages"] = messages
        seen["provider"] = provider
        return {"state": "ok", "content": "hello there"}

    monkeypatch.setattr(cs, "hub_chat", _hub_chat)
    port, _be = full_server
    messages = [{"role": "user", "content": "hi"}]
    status, _ctype, _disp, data = _req(
        port, "POST", "/chat/send", body={"messages": messages}, headers=_authz()
    )
    assert status == 200
    assert json.loads(data) == {"state": "ok", "content": "hello there"}
    assert seen == {"messages": messages, "provider": "kimi"}


def test_mesh_doctor_counts_ready_backends(full_server, monkeypatch):
    cs = _load_cs()
    monkeypatch.setattr(
        cs,
        "mesh_doctor",
        lambda: [
            {"name": "a", "ready": True},
            {"name": "b", "ready": False},
            {"name": "c", "ready": 1},
            {"name": "d"},
        ],
    )
    port, _be = full_server
    status, _ctype, _disp, data = _req(port, "GET", "/mesh/doctor", headers=_authz())
    assert status == 200
    body = json.loads(data)
    assert body["ready_count"] == 2
    assert body["total_count"] == 4


def test_mesh_doctor_empty(full_server, monkeypatch):
    cs = _load_cs()
    monkeypatch.setattr(cs, "mesh_doctor", lambda: [])
    port, _be = full_server
    status, _ctype, _disp, data = _req(port, "GET", "/mesh/doctor", headers=_authz())
    assert status == 200
    body = json.loads(data)
    assert body["backends"] == []
    assert body["ready_count"] == 0
    assert body["total_count"] == 0


def test_chat_provider_pins_and_rerenders(full_server, monkeypatch):
    cs = _load_cs()
    seen = {}

    def _provider_state(settings, backend=None):
        return {"available": ["kimi", "auto"], "current": "kimi"}

    def _pin(settings, name, available=None):
        seen["pin"] = (name, available)
        return {"state": "ok"}

    monkeypatch.setattr(cs, "provider_state", _provider_state)
    monkeypatch.setattr(cs, "pin_provider", _pin)
    port, _be = full_server
    status, _ctype, _disp, data = _req(
        port, "POST", "/chat/provider", body={"provider": "kimi"}, headers=_authz()
    )
    assert status == 200
    body = json.loads(data)
    assert body["state"] == "ok"
    assert body["providers"]["available"] == ["kimi", "auto"]
    assert seen["pin"] == ("kimi", ["kimi", "auto"])


def test_chat_provider_rejects_unknown_pin(full_server, monkeypatch):
    cs = _load_cs()
    monkeypatch.setattr(
        cs, "provider_state", lambda settings, backend=None: {"available": ["kimi"]}
    )
    monkeypatch.setattr(
        cs,
        "pin_provider",
        lambda settings, name, available=None: {
            "state": "error",
            "error": "unknown provider",
        },
    )
    port, _be = full_server
    status, _ctype, _disp, data = _req(
        port, "POST", "/chat/provider", body={"provider": "nope"}, headers=_authz()
    )
    assert status == 400
    payload = json.loads(data)
    assert payload["state"] == "error"
    assert payload["error"] == "unknown provider"


# ── handoff & cards ───────────────────────────────────────────────────


class _FakeHandoffStore:
    def __init__(self):
        self.appended = []
        self.append_result = {"state": "ok", "entry": {"source": "chat", "text": "hi"}}
        self.entries = [{"source": "chat", "text": "hi"}]

    def latest(self):
        return self.entries[-1] if self.entries else None

    def count(self):
        return len(self.entries)

    def list(self, limit=10):
        return list(self.entries[-limit:])

    def append(self, source, text):
        self.appended.append((source, text))
        return dict(self.append_result)


class _FakeCardStore:
    def __init__(self):
        self.added = []
        self.dismissed = []
        self.add_result = {"state": "ok", "card": {"id": "c1"}}
        self.dismiss_result = {"state": "ok", "dismissed": True}
        self.cards = [{"id": "c1", "title": "Stars"}]

    def current(self):
        return list(self.cards)

    def count(self):
        return len(self.cards)

    def add(self, kind, title, detail):
        self.added.append((kind, title, detail))
        return dict(self.add_result)

    def dismiss(self, card_id):
        self.dismissed.append(card_id)
        return dict(self.dismiss_result)


def _patch_stores(monkeypatch, handoff=None, cards=None):
    cs = _load_cs()
    handoff = handoff or _FakeHandoffStore()
    cards = cards or _FakeCardStore()
    monkeypatch.setattr(cs, "HandoffStore", lambda: handoff)
    monkeypatch.setattr(cs, "CardStore", lambda: cards)
    return handoff, cards


def test_chat_handoff_get(full_server, monkeypatch):
    port, _be = full_server
    _patch_stores(monkeypatch)
    status, _ctype, _disp, data = _req(port, "GET", "/chat/handoff", headers=_authz())
    assert status == 200
    body = json.loads(data)
    assert body["latest"] == {"source": "chat", "text": "hi"}
    assert body["count"] == 1
    assert body["entries"] == [{"source": "chat", "text": "hi"}]


def test_chat_handoff_post_appends(full_server, monkeypatch):
    port, _be = full_server
    store, _cards = _patch_stores(monkeypatch)
    status, _ctype, _disp, data = _req(
        port,
        "POST",
        "/chat/handoff",
        body={"source": "terminal", "text": "note text"},
        headers=_authz(),
    )
    assert status == 200
    assert json.loads(data)["state"] == "ok"
    assert store.appended == [("terminal", "note text")]


def test_chat_handoff_post_defaults_and_error(full_server, monkeypatch):
    port, _be = full_server
    store, _cards = _patch_stores(monkeypatch)
    status, _ctype, _disp, _data = _req(port, "POST", "/chat/handoff", body={}, headers=_authz())
    assert status == 200
    assert store.appended == [("chat", "")]
    store.append_result = {"state": "error", "error": "text required"}
    status, _ctype, _disp, data = _req(
        port, "POST", "/chat/handoff", body={"text": ""}, headers=_authz()
    )
    assert status == 400
    assert json.loads(data)["error"] == "text required"


def test_chat_cards_get(full_server, monkeypatch):
    port, _be = full_server
    _patch_stores(monkeypatch)
    status, _ctype, _disp, data = _req(port, "GET", "/chat/cards", headers=_authz())
    assert status == 200
    body = json.loads(data)
    assert body["cards"] == [{"id": "c1", "title": "Stars"}]
    assert body["count"] == 1


def test_chat_cards_post_ingests_watch_change(full_server, monkeypatch):
    cs = _load_cs()
    port, _be = full_server
    _handoff, cards = _patch_stores(monkeypatch)
    seen = []

    def _build(body):
        seen.append(body)
        return {"state": "ok", "kind": "github_stars", "title": "Stars up", "detail": "+5"}

    monkeypatch.setattr(cs, "card_from_watch_change", _build)
    payload = {"type": "github_stars", "from": 10, "to": 15}
    status, _ctype, _disp, data = _req(port, "POST", "/chat/cards", body=payload, headers=_authz())
    assert status == 200
    assert json.loads(data)["state"] == "ok"
    assert seen == [payload]
    assert cards.added == [("github_stars", "Stars up", "+5")]


def test_chat_cards_post_rejects_malformed_change(full_server, monkeypatch):
    cs = _load_cs()
    port, _be = full_server
    _patch_stores(monkeypatch)
    monkeypatch.setattr(
        cs,
        "card_from_watch_change",
        lambda body: {"state": "error", "error": "unknown change type"},
    )
    status, _ctype, _disp, data = _req(
        port, "POST", "/chat/cards", body={"type": "mystery"}, headers=_authz()
    )
    assert status == 400
    assert json.loads(data)["error"] == "unknown change type"


def test_chat_cards_post_store_error_is_400(full_server, monkeypatch):
    cs = _load_cs()
    port, _be = full_server
    _handoff, cards = _patch_stores(monkeypatch)
    cards.add_result = {"state": "error", "error": "duplicate card"}
    monkeypatch.setattr(
        cs,
        "card_from_watch_change",
        lambda body: {"state": "ok", "kind": "discord_members", "title": "T", "detail": "D"},
    )
    status, _ctype, _disp, data = _req(
        port, "POST", "/chat/cards", body={"type": "discord_members"}, headers=_authz()
    )
    assert status == 400
    assert json.loads(data)["error"] == "duplicate card"


def test_chat_cards_dismiss_roundtrip_and_error(full_server, monkeypatch):
    port, _be = full_server
    _handoff, cards = _patch_stores(monkeypatch)
    status, _ctype, _disp, data = _req(
        port, "POST", "/chat/cards/dismiss", body={"id": "c1"}, headers=_authz()
    )
    assert status == 200
    assert json.loads(data)["dismissed"] is True
    assert cards.dismissed == ["c1"]
    cards.dismiss_result = {"state": "error", "error": "no such card"}
    status, _ctype, _disp, data = _req(
        port, "POST", "/chat/cards/dismiss", body={}, headers=_authz()
    )
    assert status == 400
    assert json.loads(data)["error"] == "no such card"
    assert cards.dismissed == ["c1", ""]


# ── onboarding status & ollama pull ───────────────────────────────────


class _FakeOnboardingBridge:
    def onboarding_status(self):
        return {"ollama_ready": False, "providers": ["fake"]}


def test_onboarding_status_via_backend_method(full_server):
    port, _be = full_server
    status, _ctype, _disp, data = _req(port, "GET", "/onboarding/status", headers=_authz())
    assert status == 200
    body = json.loads(data)
    assert body["ready"] is True
    assert body["providers"] == ["fake"]


def test_onboarding_status_falls_back_to_bridge(minimal_server, monkeypatch):
    import browser_core.ai_bridge as ai_bridge

    monkeypatch.setattr(ai_bridge, "AIBridge", _FakeOnboardingBridge)
    port, _be = minimal_server
    status, _ctype, _disp, data = _req(port, "GET", "/onboarding/status", headers=_authz())
    assert status == 200
    body = json.loads(data)
    assert body["ollama_ready"] is False
    assert body["providers"] == ["fake"]


class _FakePullBridge:
    calls = []
    next_result = None

    @staticmethod
    def start_ollama_pull(model):
        _FakePullBridge.calls.append(model)
        if _FakePullBridge.next_result is not None:
            return dict(_FakePullBridge.next_result)
        return {"started": True, "model": model}


@pytest.fixture()
def pull_bridge(monkeypatch):
    import browser_core.ai_bridge as ai_bridge

    _FakePullBridge.calls = []
    _FakePullBridge.next_result = None
    monkeypatch.setattr(ai_bridge, "AIBridge", _FakePullBridge)
    return _FakePullBridge


@pytest.mark.parametrize("path", ["/onboarding/ollama-pull", "/onboarding/ollama-setup"])
def test_ollama_pull_alias_routes(full_server, pull_bridge, path):
    port, _be = full_server
    status, _ctype, _disp, data = _req(
        port, "POST", path, body={"model": " llama3.2:3b "}, headers=_authz()
    )
    assert status == 200
    body = json.loads(data)
    assert body["started"] is True
    assert pull_bridge.calls == ["llama3.2:3b"]


@pytest.mark.parametrize("body", [{}, {"model": ""}, {"model": None}])
def test_ollama_pull_default_model(full_server, pull_bridge, body):
    port, _be = full_server
    status, _ctype, _disp, _data = _req(
        port, "POST", "/onboarding/ollama-pull", body=body, headers=_authz()
    )
    assert status == 200
    assert pull_bridge.calls == ["llama3.2:3b"]


def test_ollama_pull_invalid_model_is_400(full_server, pull_bridge):
    pull_bridge.next_result = {"started": False, "error": "invalid model name"}
    port, _be = full_server
    status, _ctype, _disp, data = _req(
        port,
        "POST",
        "/onboarding/ollama-pull",
        body={"model": "!!!"},
        headers=_authz(),
    )
    assert status == 400
    body = json.loads(data)
    assert body["ok"] is False
    assert body["started"] is False


def test_ollama_pull_other_failure_still_200_ok(full_server, pull_bridge):
    # Only "invalid ..." errors are client errors; a down Ollama daemon is
    # reported as a not-started ok response for the page to explain.
    pull_bridge.next_result = {"started": False, "error": "ollama not running"}
    port, _be = full_server
    status, _ctype, _disp, data = _req(
        port,
        "POST",
        "/onboarding/ollama-pull",
        body={"model": "llama3.2:3b"},
        headers=_authz(),
    )
    assert status == 200
    body = json.loads(data)
    assert body["ok"] is True
    assert body["started"] is False


# ── /keys ─────────────────────────────────────────────────────────────


def test_keys_get_lists_configured(full_server, monkeypatch, tmp_path):
    import core.credentials as credentials

    monkeypatch.setattr(
        credentials,
        "configured",
        lambda: [{"provider": "openrouter", "masked": "****9999"}],
    )
    monkeypatch.setattr(credentials, "user_env_path", lambda: tmp_path / "user.env")
    port, _be = full_server
    status, _ctype, _disp, data = _req(port, "GET", "/keys", headers=_authz())
    assert status == 200
    body = json.loads(data)
    assert body["keys"] == [{"provider": "openrouter", "masked": "****9999"}]
    assert body["env_path"].endswith("user.env")


def test_keys_post_saves_with_verify_flag(full_server, monkeypatch):
    import core.credentials as credentials

    seen = []

    def _set(provider, key, verify=True):
        seen.append((provider, key, verify))
        return {"ok": True, "provider": provider}

    monkeypatch.setattr(credentials, "set_api_key", _set)
    port, _be = full_server
    status, _ctype, _disp, _data = _req(
        port,
        "POST",
        "/keys",
        body={"provider": " openrouter ", "key": " k ", "verify": False},
        headers=_authz(),
    )
    assert status == 200
    assert seen == [("openrouter", "k", False)]
    status, _ctype, _disp, _data = _req(
        port,
        "POST",
        "/keys",
        body={"provider": "openrouter", "key": "k2"},
        headers=_authz(),
    )
    assert status == 200
    assert seen[-1] == ("openrouter", "k2", True)  # verify defaults to True


def test_keys_post_rejected_key_is_400(full_server, monkeypatch):
    import core.credentials as credentials

    monkeypatch.setattr(
        credentials,
        "set_api_key",
        lambda provider, key, verify=True: {"ok": False, "error": "bad key"},
    )
    port, _be = full_server
    status, _ctype, _disp, data = _req(
        port,
        "POST",
        "/keys",
        body={"provider": "openrouter", "key": "nope"},
        headers=_authz(),
    )
    assert status == 400
    assert json.loads(data)["error"] == "bad key"


# ── undo stacks & tab actions over HTTP ───────────────────────────────


def test_undo_stack_get_minimal_vs_full(minimal_server, full_server):
    port, _be = minimal_server
    status, _ctype, _disp, data = _req(port, "GET", "/undo/stack", headers=_authz())
    assert status == 200
    assert json.loads(data)["stack"] == []
    port, _be = full_server
    status, _ctype, _disp, data = _req(port, "GET", "/undo/stack", headers=_authz())
    assert status == 200
    assert json.loads(data)["stack"] == [{"kind": "scroll", "summary": "scroll down"}]


def test_tabs_undo_get_minimal_vs_full(minimal_server, full_server):
    port, _be = minimal_server
    status, _ctype, _disp, data = _req(port, "GET", "/tabs/undo", headers=_authz())
    assert status == 200
    assert json.loads(data)["stack"] == []
    port, _be = full_server
    status, _ctype, _disp, data = _req(port, "GET", "/tabs/undo", headers=_authz())
    assert status == 200
    assert json.loads(data)["stack"] == [{"op": "pin", "index": 0}]


def test_tabs_undo_post_defaults(minimal_server, full_server):
    port, _be = minimal_server
    status, _ctype, _disp, data = _req(port, "POST", "/tabs/undo", body={}, headers=_authz())
    assert status == 200
    body = json.loads(data)
    assert body["undone"] is False
    assert body["detail"] == "nothing to undo"
    port, _be = full_server
    status, _ctype, _disp, data = _req(port, "POST", "/tabs/undo", body={}, headers=_authz())
    assert status == 200
    assert json.loads(data)["detail"] == "tab op undone"


def test_undo_post_defaults(minimal_server, full_server):
    port, _be = minimal_server
    status, _ctype, _disp, data = _req(port, "POST", "/undo", body={}, headers=_authz())
    assert status == 200
    assert json.loads(data)["undone"] is False
    port, _be = full_server
    status, _ctype, _disp, data = _req(port, "POST", "/undo", body={}, headers=_authz())
    assert status == 200
    assert json.loads(data)["detail"] == "action undone"


def test_tab_action_requires_action(full_server):
    port, _be = full_server
    status, _ctype, _disp, data = _req(port, "POST", "/tab/action", body={}, headers=_authz())
    assert status == 400
    assert json.loads(data)["error"] == "action required"


def test_tab_action_unsupported_backend(minimal_server):
    port, _be = minimal_server
    status, _ctype, _disp, data = _req(
        port, "POST", "/tab/action", body={"action": "pin"}, headers=_authz()
    )
    assert status == 400
    assert json.loads(data)["error"] == "tab_action not supported by backend"


def test_tab_action_roundtrip(full_server):
    port, be = full_server
    status, _ctype, _disp, data = _req(
        port,
        "POST",
        "/tab/action",
        body={"action": "pin", "index": 2},
        headers=_authz(),
    )
    assert status == 200
    body = json.loads(data)
    assert body["action"] == "pin"
    assert ("tab_action", {"action": "pin", "index": 2}) in be.calls


def test_tab_action_backend_failure_is_400(full_server):
    port, be = full_server
    be.tab_action_result = {"ok": False, "error": "tab index 9 out of range"}
    status, _ctype, _disp, data = _req(
        port,
        "POST",
        "/tab/action",
        body={"action": "pin", "index": 9},
        headers=_authz(),
    )
    assert status == 400
    payload = json.loads(data)
    assert payload["ok"] is False
    assert "out of range" in payload["error"]


# ── /ask use_page handling ────────────────────────────────────────────


@pytest.mark.parametrize(
    ("use_page", "expected"),
    [(True, True), (False, False), (None, None), ("yes", None), (1, None)],
)
def test_ask_use_page_passthrough(full_server, use_page, expected):
    port, be = full_server
    body = {"question": "q?"}
    if use_page is not None or expected is None:
        body["use_page"] = use_page
    status, _ctype, _disp, data = _req(port, "POST", "/ask", body=body, headers=_authz())
    assert status == 200
    assert json.loads(data)["answer"] == "answer!"
    assert ("ask", "q?", None, expected) in be.calls


def test_ask_falls_back_to_two_arg_backend():
    class _LegacyBackend(_MinimalBackend):
        def ask(self, question, provider=None):
            self._rec("ask2", question, provider)
            return "legacy answer"

    backend = _LegacyBackend()
    with _running(backend) as port:
        status, _ctype, _disp, data = _req(
            port,
            "POST",
            "/ask",
            body={"question": "q?", "provider": "kimi", "use_page": True},
            headers=_authz(),
        )
    assert status == 200
    assert json.loads(data)["answer"] == "legacy answer"
    assert ("ask2", "q?", "kimi") in backend.calls


# ── unsupported-backend 400s (minimal backend) ────────────────────────


@pytest.mark.parametrize(
    ("path", "needle"),
    [
        ("/adblock", "adblock not supported"),
        ("/passwords", "passwords not supported"),
        ("/translate/status", "translate not supported"),
        ("/pip/state", "pip not supported"),
        ("/notes", "notes not supported"),
        ("/runs", "runs not supported"),
        ("/runs/log?id=1", "runs not supported"),
    ],
)
def test_unsupported_get_routes_are_400(minimal_server, path, needle):
    port, _be = minimal_server
    status, _ctype, _disp, data = _req(port, "GET", path, headers=_authz())
    assert status == 400, path
    assert needle in json.loads(data)["error"]


@pytest.mark.parametrize(
    ("path", "body", "needle"),
    [
        ("/adblock/site", {"host": "x.com", "blocked": True}, "adblock not supported"),
        ("/adblock/update", {}, "adblock not supported"),
        ("/adblock/list/remove", {"id": "easylist"}, "adblock not supported"),
        (
            "/passwords/add",
            {"origin_url": "https://a.com", "username": "u", "password": "p"},
            "passwords not supported",
        ),
        (
            "/passwords/update",
            {"origin_url": "https://a.com", "username": "u"},
            "passwords not supported",
        ),
        (
            "/passwords/delete",
            {"origin_url": "https://a.com", "username": "u"},
            "passwords not supported",
        ),
        ("/passwords/manage", {}, "passwords not supported"),
        (
            "/passwords/fill",
            {"origin_url": "https://a.com", "username": "u"},
            "passwords not supported",
        ),
        ("/translate/page", {}, "translate not supported"),
        ("/pip/pop", {}, "pip not supported"),
        ("/notes/add", {"title": "t"}, "notes not supported"),
        ("/notes/update", {"id": 1}, "notes not supported"),
        ("/notes/delete", {"id": 1}, "notes not supported"),
        ("/notes/manage", {}, "notes not supported"),
        ("/runs/submit", {"prompt": "x"}, "runs not supported"),
        ("/runs/cancel", {"id": "1"}, "runs not supported"),
    ],
)
def test_unsupported_post_routes_are_400(minimal_server, path, body, needle):
    port, _be = minimal_server
    status, _ctype, _disp, data = _req(port, "POST", path, body=body, headers=_authz())
    assert status == 400, path
    assert needle in json.loads(data)["error"]


# ── adblock routes ────────────────────────────────────────────────────


def test_adblock_get_state(full_server):
    port, _be = full_server
    status, _ctype, _disp, data = _req(port, "GET", "/adblock", headers=_authz())
    assert status == 200
    assert json.loads(data)["adblock"] == {"enabled": True, "ads_blocked": 3}


def test_adblock_site_roundtrip_and_blocked_coercion(full_server):
    port, be = full_server
    status, _ctype, _disp, data = _req(
        port,
        "POST",
        "/adblock/site",
        body={"host": " example.com ", "blocked": 0},
        headers=_authz(),
    )
    assert status == 200
    body = json.loads(data)
    assert body["state"] == "ok"
    assert ("adblock_set_site", "example.com", False) in be.calls


def test_adblock_site_requires_host_and_blocked(full_server):
    port, _be = full_server
    s1, _c, _d, d1 = _req(port, "POST", "/adblock/site", body={"blocked": True}, headers=_authz())
    assert s1 == 400
    assert json.loads(d1)["error"] == "host required"
    s2, _c, _d, d2 = _req(port, "POST", "/adblock/site", body={"host": "x.com"}, headers=_authz())
    assert s2 == 400
    assert json.loads(d2)["error"] == "blocked required"


def test_adblock_site_backend_error_is_400(full_server):
    port, be = full_server
    be.adblock_site_result = {"state": "error", "error": "bad host"}
    status, _ctype, _disp, data = _req(
        port,
        "POST",
        "/adblock/site",
        body={"host": "x.com", "blocked": True},
        headers=_authz(),
    )
    assert status == 400
    payload = json.loads(data)
    assert payload["ok"] is False
    assert payload["error"] == "bad host"


def test_adblock_update_ids_normalisation(full_server):
    port, be = full_server
    for body, expected_ids in [
        ({}, None),
        ({"ids": []}, None),
        ({"ids": "easylist"}, None),
        ({"ids": ["easylist", 42]}, ["easylist", "42"]),
    ]:
        status, _ctype, _disp, _data = _req(
            port, "POST", "/adblock/update", body=body, headers=_authz()
        )
        assert status == 200, body
        assert ("adblock_update", expected_ids) in be.calls


def test_adblock_update_unknown_ids_is_400(full_server):
    port, be = full_server
    be.adblock_update_result = {
        "state": "error",
        "results": [
            {"id": "nope", "state": "error", "error": "unknown list id 'nope'"},
            {"id": "nah", "state": "error", "error": "unknown list id 'nah'"},
        ],
    }
    status, _ctype, _disp, data = _req(
        port, "POST", "/adblock/update", body={"ids": ["nope"]}, headers=_authz()
    )
    assert status == 400
    assert json.loads(data)["state"] == "error"


def test_adblock_update_download_failure_is_500(full_server):
    port, be = full_server
    be.adblock_update_result = {
        "state": "error",
        "results": [{"id": "easylist", "state": "error", "error": "network down"}],
    }
    status, _ctype, _disp, _data = _req(port, "POST", "/adblock/update", body={}, headers=_authz())
    assert status == 500
    be.adblock_update_result = {
        "state": "error",
        "results": [
            {"id": "nope", "state": "error", "error": "unknown list id 'nope'"},
            {"id": "easylist", "state": "error", "error": "network down"},
        ],
    }
    status, _ctype, _disp, _data = _req(port, "POST", "/adblock/update", body={}, headers=_authz())
    assert status == 500  # mixed failures are server-side, not client error
    be.adblock_update_result = {"state": "error", "results": []}
    status, _ctype, _disp, _data = _req(port, "POST", "/adblock/update", body={}, headers=_authz())
    assert status == 500


def test_adblock_update_partial_is_200(full_server):
    port, be = full_server
    be.adblock_update_result = {
        "state": "partial",
        "results": [{"id": "easylist", "state": "ok"}],
    }
    status, _ctype, _disp, data = _req(port, "POST", "/adblock/update", body={}, headers=_authz())
    assert status == 200
    assert json.loads(data)["state"] == "partial"


def test_adblock_list_remove_roundtrip_and_errors(full_server):
    port, be = full_server
    status, _ctype, _disp, data = _req(
        port,
        "POST",
        "/adblock/list/remove",
        body={"id": " easylist "},
        headers=_authz(),
    )
    assert status == 200
    assert json.loads(data)["removed"] is True
    assert ("adblock_remove_list", "easylist") in be.calls
    status, _ctype, _disp, data = _req(
        port, "POST", "/adblock/list/remove", body={}, headers=_authz()
    )
    assert status == 400
    assert json.loads(data)["error"] == "id required"
    be.adblock_remove_result = {"state": "error", "error": "unknown list id 'x'"}
    status, _ctype, _disp, data = _req(
        port, "POST", "/adblock/list/remove", body={"id": "x"}, headers=_authz()
    )
    assert status == 400
    payload = json.loads(data)
    assert payload["ok"] is False
    assert "unknown list id" in payload["error"]


# ── passwords routes ──────────────────────────────────────────────────


def test_passwords_get_state(full_server):
    port, _be = full_server
    status, _ctype, _disp, data = _req(port, "GET", "/passwords", headers=_authz())
    assert status == 200
    body = json.loads(data)
    assert body["passwords"]["supported"] is True
    assert body["passwords"]["entries"][0]["username"] == "alice"


def test_passwords_add_roundtrip_and_validation(full_server):
    port, be = full_server
    status, _ctype, _disp, data = _req(
        port,
        "POST",
        "/passwords/add",
        body={
            "origin_url": " https://a.com ",
            "username": " alice ",
            "password": " pw ",
        },
        headers=_authz(),
    )
    assert status == 200
    assert json.loads(data)["added"] is True
    # origin/username are stripped; the password is passed verbatim.
    assert ("passwords_add", "https://a.com", "alice", " pw ") in be.calls
    for body in (
        {"username": "u", "password": "p"},
        {"origin_url": "https://a.com", "password": "p"},
        {"origin_url": "https://a.com", "username": "u"},
    ):
        status, _ctype, _disp, data = _req(
            port, "POST", "/passwords/add", body=body, headers=_authz()
        )
        assert status == 400, body
        assert "required" in json.loads(data)["error"]


def test_passwords_add_backend_error_is_400(full_server):
    port, be = full_server
    be.passwords_add_result = {"state": "error", "error": "duplicate login"}
    status, _ctype, _disp, data = _req(
        port,
        "POST",
        "/passwords/add",
        body={"origin_url": "https://a.com", "username": "u", "password": "p"},
        headers=_authz(),
    )
    assert status == 400
    payload = json.loads(data)
    assert payload["ok"] is False
    assert payload["error"] == "duplicate login"


def test_passwords_update_roundtrip_defaults_and_errors(full_server):
    port, be = full_server
    status, _ctype, _disp, data = _req(
        port,
        "POST",
        "/passwords/update",
        body={
            "origin_url": "https://a.com",
            "username": "alice",
            "new_username": "alice2",
            "new_password": "newpw",
        },
        headers=_authz(),
    )
    assert status == 200
    assert json.loads(data)["updated"] is True
    assert (
        "passwords_update",
        "https://a.com",
        "alice",
        "",
        "alice2",
        "newpw",
    ) in be.calls
    status, _ctype, _disp, data = _req(
        port, "POST", "/passwords/update", body={"username": "u"}, headers=_authz()
    )
    assert status == 400
    assert json.loads(data)["error"] == "origin_url and username required"
    be.passwords_update_result = {"state": "error", "error": "not found"}
    status, _ctype, _disp, data = _req(
        port,
        "POST",
        "/passwords/update",
        body={"origin_url": "https://a.com", "username": "ghost"},
        headers=_authz(),
    )
    assert status == 400
    assert json.loads(data)["error"] == "not found"


def test_passwords_delete_roundtrip_and_errors(full_server):
    port, be = full_server
    status, _ctype, _disp, data = _req(
        port,
        "POST",
        "/passwords/delete",
        body={"origin_url": "https://a.com", "username": "alice"},
        headers=_authz(),
    )
    assert status == 200
    assert json.loads(data)["deleted"] is True
    status, _ctype, _disp, data = _req(port, "POST", "/passwords/delete", body={}, headers=_authz())
    assert status == 400
    assert json.loads(data)["error"] == "origin_url and username required"
    be.passwords_delete_result = {"state": "error", "error": "not found"}
    status, _ctype, _disp, data = _req(
        port,
        "POST",
        "/passwords/delete",
        body={"origin_url": "https://a.com", "username": "alice"},
        headers=_authz(),
    )
    assert status == 400
    assert json.loads(data)["ok"] is False


def test_passwords_manage_opened_flag(full_server):
    port, be = full_server
    status, _ctype, _disp, data = _req(port, "POST", "/passwords/manage", body={}, headers=_authz())
    assert status == 200
    assert json.loads(data)["opened"] is True
    be.passwords_manage_value = False
    status, _ctype, _disp, data = _req(port, "POST", "/passwords/manage", body={}, headers=_authz())
    assert status == 200
    assert json.loads(data)["opened"] is False


def test_passwords_fill_roundtrip_and_errors(full_server):
    port, be = full_server
    status, _ctype, _disp, data = _req(
        port,
        "POST",
        "/passwords/fill",
        body={"origin_url": "https://a.com", "username": "alice"},
        headers=_authz(),
    )
    assert status == 200
    assert json.loads(data)["filled"] is True
    status, _ctype, _disp, data = _req(
        port, "POST", "/passwords/fill", body={"origin_url": "https://a.com"}, headers=_authz()
    )
    assert status == 400
    assert json.loads(data)["error"] == "origin_url and username required"
    be.passwords_fill_result = {"state": "error", "error": "no saved login"}
    status, _ctype, _disp, data = _req(
        port,
        "POST",
        "/passwords/fill",
        body={"origin_url": "https://a.com", "username": "alice"},
        headers=_authz(),
    )
    assert status == 400
    assert json.loads(data)["error"] == "no saved login"


# ── translate & pip routes ────────────────────────────────────────────


def test_translate_status_get(full_server):
    port, _be = full_server
    status, _ctype, _disp, data = _req(port, "GET", "/translate/status", headers=_authz())
    assert status == 200
    assert json.loads(data)["translate"] == {"supported": True, "target": "en"}


def test_translate_page_roundtrip_and_error(full_server):
    port, be = full_server
    status, _ctype, _disp, data = _req(port, "POST", "/translate/page", body={}, headers=_authz())
    assert status == 200
    assert json.loads(data)["started"] == "yes"
    be.translate_page_result = {"state": "error", "error": "bridge unavailable"}
    status, _ctype, _disp, data = _req(port, "POST", "/translate/page", body={}, headers=_authz())
    assert status == 400
    payload = json.loads(data)
    assert payload["ok"] is False
    assert payload["error"] == "bridge unavailable"


def test_pip_state_get(full_server):
    port, _be = full_server
    status, _ctype, _disp, data = _req(port, "GET", "/pip/state", headers=_authz())
    assert status == 200
    assert json.loads(data)["pip"] == {"open": False, "kind": "", "url": ""}


def test_pip_pop_roundtrip_default_url_and_error(full_server):
    port, be = full_server
    status, _ctype, _disp, data = _req(
        port,
        "POST",
        "/pip/pop",
        body={"url": "https://v/clip.mp4"},
        headers=_authz(),
    )
    assert status == 200
    assert json.loads(data)["kind"] == "direct"
    assert ("pip_pop", "https://v/clip.mp4") in be.calls
    status, _ctype, _disp, _data = _req(port, "POST", "/pip/pop", body={}, headers=_authz())
    assert status == 200
    assert ("pip_pop", "") in be.calls
    be.pip_pop_result = {"state": "error", "error": "no video"}
    status, _ctype, _disp, data = _req(
        port, "POST", "/pip/pop", body={"url": None}, headers=_authz()
    )
    assert status == 400
    assert json.loads(data)["error"] == "no video"


# ── notes routes ──────────────────────────────────────────────────────


def test_notes_get_state_and_query(full_server):
    port, be = full_server
    status, _ctype, _disp, data = _req(port, "GET", "/notes", headers=_authz())
    assert status == 200
    assert json.loads(data)["notes"]["count"] == 1
    assert ("notes_state", "") in be.calls
    status, _ctype, _disp, _data = _req(port, "GET", "/notes?query=hello+world", headers=_authz())
    assert status == 200
    assert ("notes_state", "hello world") in be.calls


def test_notes_add_update_delete_roundtrips(full_server):
    port, be = full_server
    status, _ctype, _disp, data = _req(
        port,
        "POST",
        "/notes/add",
        body={"title": "T", "body": "B"},
        headers=_authz(),
    )
    assert status == 200
    assert json.loads(data)["id"] == 5
    assert ("notes_add", "T", "B") in be.calls
    status, _ctype, _disp, _data = _req(
        port,
        "POST",
        "/notes/add",
        body={"title": None, "body": 7},
        headers=_authz(),
    )
    assert status == 200
    assert ("notes_add", "", "7") in be.calls
    status, _ctype, _disp, data = _req(
        port,
        "POST",
        "/notes/update",
        body={"id": 5, "title": "T2", "body": "B2"},
        headers=_authz(),
    )
    assert status == 200
    assert json.loads(data)["updated"] is True
    assert ("notes_update", 5, "T2", "B2") in be.calls
    status, _ctype, _disp, _data = _req(
        port, "POST", "/notes/delete", body={"id": 5}, headers=_authz()
    )
    assert status == 200
    assert ("notes_delete", 5) in be.calls


def test_notes_backend_errors_are_400(full_server):
    port, be = full_server
    be.notes_add_result = {"state": "error", "error": "title required"}
    status, _ctype, _disp, data = _req(port, "POST", "/notes/add", body={}, headers=_authz())
    assert status == 400
    assert json.loads(data)["error"] == "title required"
    be.notes_update_result = {"state": "error", "error": "no such note"}
    status, _ctype, _disp, data = _req(
        port, "POST", "/notes/update", body={"id": 99}, headers=_authz()
    )
    assert status == 400
    assert json.loads(data)["error"] == "no such note"
    be.notes_delete_result = {"state": "error", "error": "no such note"}
    status, _ctype, _disp, data = _req(
        port, "POST", "/notes/delete", body={"id": 99}, headers=_authz()
    )
    assert status == 400
    assert json.loads(data)["ok"] is False


def test_notes_manage_opened_flag(full_server):
    port, be = full_server
    status, _ctype, _disp, data = _req(port, "POST", "/notes/manage", body={}, headers=_authz())
    assert status == 200
    assert json.loads(data)["opened"] is True
    be.notes_manage_value = 0
    status, _ctype, _disp, data = _req(port, "POST", "/notes/manage", body={}, headers=_authz())
    assert status == 200
    assert json.loads(data)["opened"] is False


# ── runs routes ───────────────────────────────────────────────────────


def test_runs_get_state(full_server):
    port, _be = full_server
    status, _ctype, _disp, data = _req(port, "GET", "/runs", headers=_authz())
    assert status == 200
    assert json.loads(data)["runs"] == [{"id": 1, "state": "done"}]


def test_runs_log_ok_and_query_parsing(full_server):
    port, be = full_server
    status, _ctype, _disp, data = _req(port, "GET", "/runs/log?id=9&since=5", headers=_authz())
    assert status == 200
    body = json.loads(data)
    assert body["output"] == "hello"
    assert ("runs_log", "9", 5) in be.calls
    status, _ctype, _disp, _data = _req(port, "GET", "/runs/log?id=9&since=abc", headers=_authz())
    assert status == 200
    assert ("runs_log", "9", 0) in be.calls
    status, _ctype, _disp, _data = _req(port, "GET", "/runs/log", headers=_authz())
    assert status == 200
    assert ("runs_log", "", 0) in be.calls


def test_runs_log_error_state_is_400(full_server):
    port, be = full_server
    be.runs_log_result = {"state": "error", "error": "no such run"}
    status, _ctype, _disp, data = _req(port, "GET", "/runs/log?id=404", headers=_authz())
    assert status == 400
    payload = json.loads(data)
    assert payload["ok"] is False
    assert payload["error"] == "no such run"


def test_runs_submit_parsing(full_server):
    port, be = full_server
    status, _ctype, _disp, data = _req(
        port,
        "POST",
        "/runs/submit",
        body={"prompt": "do it", "name": "job", "max_turns": 3},
        headers=_authz(),
    )
    assert status == 200
    assert json.loads(data)["id"] == 9
    assert ("runs_submit", "do it", "job", 3) in be.calls
    for body, expected_turns in [
        ({"prompt": "x"}, 8),
        ({"prompt": "x", "max_turns": None}, 8),
        ({"prompt": "x", "max_turns": 0}, 8),
        ({"prompt": "x", "max_turns": "abc"}, 8),
        ({"prompt": "x", "max_turns": "4"}, 4),
    ]:
        status, _ctype, _disp, _data = _req(
            port, "POST", "/runs/submit", body=body, headers=_authz()
        )
        assert status == 200, body
        assert ("runs_submit", "x", "", expected_turns) in be.calls


def test_runs_submit_and_cancel_errors_are_400(full_server):
    port, be = full_server
    be.runs_submit_result = {"state": "error", "error": "prompt required"}
    status, _ctype, _disp, data = _req(port, "POST", "/runs/submit", body={}, headers=_authz())
    assert status == 400
    assert json.loads(data)["error"] == "prompt required"
    status, _ctype, _disp, data = _req(
        port, "POST", "/runs/cancel", body={"id": 9}, headers=_authz()
    )
    assert status == 200
    assert ("runs_cancel", "9") in be.calls  # numeric ids are stringified
    be.runs_cancel_result = {"state": "error", "error": "no such run"}
    status, _ctype, _disp, data = _req(
        port, "POST", "/runs/cancel", body={"id": "9"}, headers=_authz()
    )
    assert status == 400
    assert json.loads(data)["ok"] is False


# ── QtBrowserBackend against a fake Qt app ────────────────────────────


class _FakeQUrl:
    def __init__(self, spec):
        self.spec = spec


_snapshot_full_cache = None
_click_templates_cache = None


def _snapshot_full():
    global _snapshot_full_cache
    if _snapshot_full_cache is None:
        cs = _load_cs()
        _snapshot_full_cache = cs._SNAPSHOT_JS.replace("__MAXELS__", str(cs._MAX_ELS)).replace(
            "__MAXTEXT__", str(cs._MAX_TEXT)
        )
    return _snapshot_full_cache


def _click_templates():
    global _click_templates_cache
    if _click_templates_cache is None:
        cs = _load_cs()
        _click_templates_cache = [cs._with_find(cs._CLICK_JS, i=i) for i in range(64)]
    return _click_templates_cache


class _ScriptedPage:
    """Stand-in for QWebEnginePage: runJavaScript dispatches scripted answers."""

    def __init__(self):
        self.calls = []
        self._settle_n = 0
        self._settle_fixed = None
        self._raise_on = ()
        self._never_cb = False
        self._ready_state = "complete"
        self._exact_results = {}
        self._snapshot_doc = {
            "url": "https://example.com/",
            "title": "Example",
            "elements": [],
            "text": "hello",
        }

    def runJavaScript(self, js, cb):  # noqa: N802
        self.calls.append(js)
        if self._never_cb:
            return
        if any(sub in js for sub in self._raise_on):
            raise TimeoutError("page JavaScript timed out")
        if js == "document.readyState":
            cb(self._ready_state)
        elif js == _snapshot_full():
            cb(json.dumps(self._snapshot_doc))
        elif js == _load_cs()._SETTLE_JS:
            if self._settle_fixed is not None:
                cb(self._settle_fixed)
            else:
                self._settle_n += 1
                cb(f"state-{self._settle_n}")
        elif js in self._exact_results:
            cb(self._exact_results[js])
        elif js in _click_templates():
            cb("clicked")
        else:
            cb("ok")


class _FakeView:
    def __init__(self, url="https://example.com/", page=None):
        self._url_text = url
        self._page = page or _ScriptedPage()

    def url(self):
        return SimpleNamespace(toString=lambda: self._url_text)

    def page(self):
        return self._page


class _FakeTabBar:
    def __init__(self):
        self.moves = []

    def moveTab(self, src, dest):  # noqa: N802
        self.moves.append((src, dest))


class _FakeTabs:
    """Core tab-bar surface; optional capabilities are instance attributes
    assigned only when requested, so hasattr() guards see a truthful shape."""

    def __init__(self, views, **capabilities):
        self._views = list(views)
        self._current = 0
        self.closed = []
        self._pinned = set()
        self._muted = set()
        self.tab_bar = _FakeTabBar()
        self.close_dup_count = 0
        self.reopened_index = 0
        self.undo_tab_result = {"undone": True, "detail": "tab op undone"}
        self.tab_undo_entries = [{"op": "pin", "index": 0}]
        if capabilities.get("pin"):
            self.toggle_pin = self._toggle_pin
            self.is_pinned = lambda i: i in self._pinned
        if capabilities.get("mute"):
            self.toggle_mute = self._toggle_mute
        if capabilities.get("query_muted"):
            self.is_muted = lambda i: i in self._muted
        if capabilities.get("duplicate"):
            self.duplicate_tab = self._duplicate_tab
        if capabilities.get("move"):
            self.move_tab = self._move_tab
        if capabilities.get("close_duplicates"):
            self.close_duplicates = lambda: self.close_dup_count
        if capabilities.get("reopen"):
            self.reopen_last_closed = lambda: self.reopened_index
        if capabilities.get("undo"):
            self.undo_last_tab_action = lambda: dict(self.undo_tab_result)
        if capabilities.get("tab_undo"):
            self.tab_undo_stack = lambda: list(self.tab_undo_entries)
        if capabilities.get("tab_bar"):
            self.tabBar = lambda: self.tab_bar

    def _toggle_pin(self, i):
        self._pinned.discard(i) if i in self._pinned else self._pinned.add(i)

    def _toggle_mute(self, i):
        self._muted.discard(i) if i in self._muted else self._muted.add(i)

    def _duplicate_tab(self, i):
        self._views.append(_FakeView(self.view_url(self._views[i])))
        self._current = len(self._views) - 1
        return self._current

    def _move_tab(self, src, dest):
        dest = max(0, min(dest, len(self._views) - 1))
        view = self._views.pop(src)
        self._views.insert(dest, view)
        self._current = dest
        return dest

    def count(self):
        return len(self._views)

    def current_view(self):
        return self._views[self._current] if self._views else None

    def currentIndex(self):  # noqa: N802
        return self._current

    def setCurrentIndex(self, i):  # noqa: N802
        self._current = i

    def widget(self, i):
        return self._views[i]

    def tabText(self, i):  # noqa: N802
        return f"Tab {i}"

    def view_url(self, view):
        """Mirror BrowserTabWidget.view_url: pending URL wins while deferred."""
        if view is None:
            return ""
        pending = getattr(view, "_ld_pending_url", "")
        if pending:
            return pending
        url = getattr(view, "url", lambda: None)()
        to_string = getattr(url, "toString", None)
        return to_string() if callable(to_string) else (url or "")

    def close_tab(self, i):
        self.closed.append(i)
        del self._views[i]
        self._current = min(self._current, len(self._views) - 1)


class _FakeWindow:
    def __init__(self, views, tabs=None):
        self.tabs = tabs or _FakeTabs(views)
        self.loaded = []
        self.new_tabs = []
        self.themed = 0

    def load_in_current_tab(self, qurl):
        self.loaded.append(qurl)

    def open_in_new_tab(self, qurl):
        self.new_tabs.append(qurl)
        view = _FakeView()
        self.tabs._views.append(view)
        self.tabs._current = len(self.tabs._views) - 1
        return view

    def new_tab(self, qurl):
        self.new_tabs.append(qurl)

    def _apply_theme(self):
        self.themed += 1


class _FakeSettings:
    def __init__(self, data=None):
        self._data = dict(data or {})
        self.set_calls = []

    def get(self, key, default=None):
        return self._data.get(key, default)

    def set(self, key, value):
        self.set_calls.append((key, value))
        self._data[key] = value


class _FakeAdblockEngine:
    def __init__(self):
        self.blocked_count = 7
        self._enabled = True
        self._exceptions = ["ads.example.com"]
        self._filters = SimpleNamespace(rule_count=42)
        self.reload_calls = 0
        self.reload_raises = False

    def is_enabled(self):
        return self._enabled

    def site_exceptions(self):
        return list(self._exceptions)

    def reload(self):
        self.reload_calls += 1
        if self.reload_raises:
            raise RuntimeError("reload exploded")


class _FakePasswordManager:
    def __init__(self):
        self.entries = [
            {
                "origin_url": "https://a.com",
                "username": "alice",
                "password": "pw-alice",
            },
            {
                "origin_url": "https://a.com",
                "username": "bob",
                "password": "pw-bob",
            },
        ]
        self.calls = []
        self.add_result = {"state": "ok", "added": True}
        self.update_result = {"state": "ok", "updated": True}
        self.delete_result = {"state": "ok", "deleted": True}

    def list_entries(self):
        # Mirror the real manager: the masked listing never carries passwords.
        return [{k: v for k, v in e.items() if k != "password"} for e in self.entries]

    def add(self, origin_url, username, password):
        self.calls.append(("add", origin_url, username, password))
        return dict(self.add_result)

    def update(self, origin_url, username, new_origin, new_username, new_password):
        self.calls.append(("update", origin_url, username, new_origin, new_username, new_password))
        return dict(self.update_result)

    def delete(self, origin_url, username):
        self.calls.append(("delete", origin_url, username))
        return dict(self.delete_result)

    def find_for_url(self, origin_url):
        return [dict(e) for e in self.entries if e["origin_url"] == origin_url]


class _FakeNotesStore:
    def __init__(self):
        self.notes = [
            {"id": 1, "title": "Alpha", "body": "one"},
            {"id": 2, "title": "Beta", "body": "two"},
        ]
        self.calls = []
        self.add_result = {"state": "ok", "id": 99}
        self.update_result = {"state": "ok", "updated": True}
        self.delete_result = {"state": "ok", "deleted": True}

    def list(self, query=""):
        q = (query or "").lower()
        return [dict(n) for n in self.notes if q in n["title"].lower() or q in n["body"].lower()]

    def count(self):
        return len(self.notes)

    def add(self, title, body):
        self.calls.append(("add", title, body))
        return dict(self.add_result)

    def update(self, note_id, title, body):
        self.calls.append(("update", note_id, title, body))
        return dict(self.update_result)

    def delete(self, note_id):
        self.calls.append(("delete", note_id))
        return dict(self.delete_result)


class _FakeRunManager:
    def __init__(self):
        self.calls = []
        self.list_result = [{"id": 1, "state": "done"}]
        self.submit_result = {"state": "ok", "id": 9}
        self.log_result = {"state": "ok", "output": "hello"}
        self.cancel_result = {"state": "ok", "cancelled": True}

    def list(self):
        self.calls.append(("list",))
        return list(self.list_result)

    def submit(self, prompt, name="", max_turns=8):
        self.calls.append(("submit", prompt, name, max_turns))
        return dict(self.submit_result)

    def log_tail(self, run_id, since_chars=0):
        self.calls.append(("log_tail", run_id, since_chars))
        return dict(self.log_result)

    def cancel(self, run_id):
        self.calls.append(("cancel", run_id))
        return dict(self.cancel_result)


class _FakeApp:
    def __init__(self, windows):
        self.windows = list(windows)
        self._active = self.windows[0] if self.windows else None
        self.qapp = SimpleNamespace(activeWindow=lambda: self._active)
        self.settings = _FakeSettings()
        self.adblock = _FakeAdblockEngine()
        self.passwords = None
        self.notes = None
        self.detached = None
        self.codec_support = None
        self.pip_window = None
        self.pip_state_result = {"open": False, "kind": "", "url": ""}
        self.pip_state_raises = False
        self.pip_decision_result = True
        self.opened_decisions = []
        self.passwords_dialog_result = True
        self.notes_dialog_result = True
        self.adblock_site_result = {"state": "ok", "host": "example.com"}
        self.adblock_site_calls = []

    def set_adblock_site_exception(self, host, blocked):
        self.adblock_site_calls.append((host, blocked))
        return dict(self.adblock_site_result)

    def open_passwords_dialog(self):
        return self.passwords_dialog_result

    def open_notes_dialog(self):
        return self.notes_dialog_result

    def pip_state(self):
        if self.pip_state_raises:
            raise RuntimeError("pip probe exploded")
        return dict(self.pip_state_result)

    def open_pip_decision(self, decision):
        self.opened_decisions.append(decision)
        return self.pip_decision_result


class _FakeAI:
    def __init__(self, reply="the answer", providers_list=("fake",), default="fake"):
        self.reply = reply
        self._providers = list(providers_list)
        self._default = default
        self.seen = []
        self.onboarding = {"ready": True}

    def providers(self):
        return list(self._providers)

    def usable_providers(self):
        return ["fake-usable"]

    def default_provider(self):
        return self._default

    def local_status(self):
        return {"fake": "ok"}

    def onboarding_status(self):
        return dict(self.onboarding)

    async def chat(self, messages, provider=None):
        self.seen.append((list(messages), provider))
        return self.reply, "fake"


class _FakeAIPlain(_FakeAI):
    """No usable_providers — ai_info must fall back to providers()."""

    usable_providers = None


def _qt_backend(monkeypatch=None, tabs=None, url="https://example.com/"):
    """Real QtBrowserBackend driving the fake Qt app.

    Returns (backend, app, window, view, page). A fresh signal is wired
    per backend: the class-level one accumulates slots across instances.
    """
    cs = _load_cs()
    if monkeypatch is not None:
        monkeypatch.setattr(sys.modules["PySide6.QtCore"], "QUrl", _FakeQUrl, raising=False)
    page = _ScriptedPage()
    view = _FakeView(url, page)
    win = _FakeWindow([view], tabs=tabs)
    app = _FakeApp([win])
    be = cs.QtBrowserBackend(app)
    be._invoker.invoke = _FakeSignal()
    be._invoker.invoke.connect(be._invoker._execute)
    return be, app, win, view, page


class _Raising:
    def __init__(self, exc):
        self._exc = exc

    def __call__(self, *args, **kwargs):
        raise self._exc


def _httpx_down(monkeypatch):
    class _Down:
        def __call__(self, *a, **k):
            raise ConnectionError("no harness in unit tests")

    monkeypatch.setattr("httpx.get", _Down())


# ── _on_gui_thread ────────────────────────────────────────────────────


def test_on_gui_thread_false_without_app(monkeypatch):
    cs = _load_cs()
    monkeypatch.setattr(
        sys.modules["PySide6.QtWidgets"],
        "QApplication",
        SimpleNamespace(instance=lambda: None),
        raising=False,
    )
    assert cs._on_gui_thread() is False


def test_on_gui_thread_false_on_probe_error(monkeypatch):
    cs = _load_cs()
    monkeypatch.setattr(
        sys.modules["PySide6.QtWidgets"],
        "QApplication",
        SimpleNamespace(instance=_Raising(RuntimeError("qt exploded"))),
        raising=False,
    )
    assert cs._on_gui_thread() is False


def test_on_gui_thread_true_on_gui_thread(monkeypatch):
    cs = _load_cs()
    sentinel = object()
    fake_app = SimpleNamespace(thread=lambda: sentinel)
    monkeypatch.setattr(
        sys.modules["PySide6.QtWidgets"],
        "QApplication",
        SimpleNamespace(instance=lambda: fake_app),
        raising=False,
    )
    monkeypatch.setattr(
        sys.modules["PySide6.QtCore"],
        "QThread",
        SimpleNamespace(currentThread=lambda: sentinel),
        raising=False,
    )
    assert cs._on_gui_thread() is True


# ── backend status(): codecs + ads suppression ────────────────────────


def test_status_codecs_missing_adds_explainer_note(monkeypatch):
    from browser_core.codecs import CODEC_EXPLAINER

    _httpx_down(monkeypatch)
    be, app, _win, _view, _page = _qt_backend()
    app.codec_support = {"probed": True, "h264": False, "aac": True, "vp9": True}
    info = be.status()
    assert info["codecs"]["h264"] is False
    assert info["codecs"]["note"] == CODEC_EXPLAINER
    assert "note" not in app.codec_support  # the report is copied, not mutated


def test_status_codecs_present_no_note(monkeypatch):
    _httpx_down(monkeypatch)
    be, app, _win, _view, _page = _qt_backend()
    app.codec_support = {"probed": True, "h264": True, "aac": True, "vp9": True}
    info = be.status()
    assert info["codecs"] == {"probed": True, "h264": True, "aac": True, "vp9": True}


def test_status_codecs_unprobed_omitted(monkeypatch):
    _httpx_down(monkeypatch)
    be, app, _win, _view, _page = _qt_backend()
    app.codec_support = {"probed": False, "h264": False}
    info = be.status()
    assert "codecs" not in info
    app.codec_support = None
    assert "codecs" not in be.status()


def test_status_ads_blocked_suppressed_when_engine_broken(monkeypatch):
    _httpx_down(monkeypatch)
    be, app, _win, _view, _page = _qt_backend()
    app.adblock = SimpleNamespace()  # no blocked_count attribute
    info = be.status()
    assert "ads_blocked" not in info
    assert info["harness"] is False


def test_ai_info_falls_back_to_providers_without_usable(monkeypatch):
    be, *_rest = _qt_backend()
    be._ai = _FakeAIPlain(providers_list=("p1", "p2"))
    info = be.ai_info()
    assert info["ai_providers"] == ["p1", "p2"]
    assert info["ai_default"] == "fake"


def test_onboarding_status_builds_bridge_lazily(monkeypatch):
    import browser_core.ai_bridge as ai_bridge

    be, *_rest = _qt_backend()
    assert be._ai is None
    fake = _FakeAI()
    fake.onboarding = {"ollama_ready": True}
    monkeypatch.setattr(ai_bridge, "AIBridge", lambda: fake)
    assert be.onboarding_status() == {"ollama_ready": True}
    assert be._ai is fake


def test_onboarding_status_reuses_cached_bridge():
    be, *_rest = _qt_backend()
    fake = _FakeAI()
    fake.onboarding = {"ollama_ready": False}
    be._ai = fake
    assert be.onboarding_status() == {"ollama_ready": False}
    assert be._ai is fake


def test_undo_stack_lists_pushed_entries():
    be, *_rest = _qt_backend()
    assert be.undo_stack() == []
    be._undo_stack.push({"kind": "scroll", "dy": 700, "summary": "scroll down"})
    entries = be.undo_stack()
    assert len(entries) == 1
    assert entries[0]["kind"] == "scroll"
    assert entries[0]["summary"] == "scroll down"


# ── backend adblock ───────────────────────────────────────────────────


def test_adblock_state_aggregates(monkeypatch):
    import browser_core.filter_lists as filter_lists

    monkeypatch.setattr(filter_lists, "list_state", lambda: [{"id": "easylist", "installed": True}])
    be, _app, _win, _view, _page = _qt_backend()
    state = be.adblock_state()
    assert state["enabled"] is True
    assert state["ads_blocked"] == 7
    assert state["site_exceptions"] == ["ads.example.com"]
    assert state["lists"] == [{"id": "easylist", "installed": True}]
    assert state["engine_rules"] == 42


def test_adblock_set_site_delegates():
    be, app, _win, _view, _page = _qt_backend()
    app.adblock_site_result = {"state": "ok", "host": "x.com", "blocked": False}
    assert be.adblock_set_site("x.com", False) == {
        "state": "ok",
        "host": "x.com",
        "blocked": False,
    }
    assert app.adblock_site_calls == [("x.com", False)]


def test_adblock_update_reloads_engine(monkeypatch):
    import browser_core.filter_lists as filter_lists

    seen = {}
    monkeypatch.setattr(
        filter_lists,
        "update_lists",
        lambda ids: seen.update(ids=ids) or {"state": "ok", "results": []},
    )
    be, app, _win, _view, _page = _qt_backend()
    assert be.adblock_update(["easylist"])["state"] == "ok"
    assert seen["ids"] == ["easylist"]
    assert app.adblock.reload_calls == 1


def test_adblock_update_survives_reload_failure(monkeypatch):
    import browser_core.filter_lists as filter_lists

    monkeypatch.setattr(filter_lists, "update_lists", lambda ids: {"state": "ok", "results": []})
    be, app, _win, _view, _page = _qt_backend()
    app.adblock.reload_raises = True
    assert be.adblock_update(None)["state"] == "ok"  # reload error suppressed
    assert app.adblock.reload_calls == 1


def test_adblock_remove_list_reloads_engine(monkeypatch):
    import browser_core.filter_lists as filter_lists

    monkeypatch.setattr(
        filter_lists,
        "remove_list",
        lambda list_id: {"state": "ok", "removed": True, "id": list_id},
    )
    be, app, _win, _view, _page = _qt_backend()
    result = be.adblock_remove_list("easylist")
    assert result["removed"] is True
    assert app.adblock.reload_calls == 1
    app.adblock.reload_raises = True
    assert be.adblock_remove_list("easylist")["state"] == "ok"


# ── backend passwords ─────────────────────────────────────────────────


def test_passwords_backend_unavailable():
    be, app, _win, _view, _page = _qt_backend()
    app.passwords = None
    assert be.passwords_state() == {"entries": [], "supported": False}
    unavailable = {"state": "error", "error": "password manager unavailable"}
    assert be.passwords_add("https://a.com", "u", "p") == unavailable
    assert be.passwords_update("https://a.com", "u", "", "", "p") == unavailable
    assert be.passwords_delete("https://a.com", "u") == unavailable
    assert be.passwords_fill("https://a.com", "u") == unavailable


def test_passwords_backend_passthrough():
    be, app, _win, _view, _page = _qt_backend()
    manager = _FakePasswordManager()
    app.passwords = manager
    state = be.passwords_state()
    assert state["supported"] is True
    assert state["entries"][0]["username"] == "alice"
    assert all("password" not in e for e in state["entries"])
    assert be.passwords_add("https://b.com", "carol", "pw") == {"state": "ok", "added": True}
    assert ("add", "https://b.com", "carol", "pw") in manager.calls
    assert be.passwords_update("https://a.com", "alice", "", "alice2", "x") == {
        "state": "ok",
        "updated": True,
    }
    assert ("update", "https://a.com", "alice", "", "alice2", "x") in manager.calls
    assert be.passwords_delete("https://a.com", "alice") == {
        "state": "ok",
        "deleted": True,
    }
    assert ("delete", "https://a.com", "alice") in manager.calls


def test_passwords_manage_opens_dialog():
    be, app, _win, _view, _page = _qt_backend()
    app.passwords_dialog_result = True
    assert be.passwords_manage() is True
    app.passwords_dialog_result = False
    assert be.passwords_manage() is False


def test_passwords_fill_injects_login_js():
    be, app, _win, _view, page = _qt_backend()
    app.passwords = _FakePasswordManager()
    assert be.passwords_fill("https://a.com", "alice") == {
        "state": "ok",
        "filled": True,
    }
    fill_calls = [c for c in page.calls if "pw-alice" in c]
    assert fill_calls, page.calls
    assert "alice" in fill_calls[-1]


def test_passwords_fill_no_match():
    be, app, _win, _view, page = _qt_backend()
    app.passwords = _FakePasswordManager()
    expected = {"state": "error", "error": "no saved login for that site and user"}
    assert be.passwords_fill("https://a.com", "mallory") == expected
    assert be.passwords_fill("https://unknown.example", "alice") == expected
    assert not any("pw-" in c for c in page.calls)


# ── backend notes ─────────────────────────────────────────────────────


def test_notes_backend_unavailable():
    be, app, *_rest = _qt_backend()
    app.notes = None
    assert be.notes_state() == {"notes": [], "count": 0, "supported": False}
    unavailable = {"state": "error", "error": "notes unavailable"}
    assert be.notes_add("t", "b") == unavailable
    assert be.notes_update(1, "t", "b") == unavailable
    assert be.notes_delete(1) == unavailable


def test_notes_backend_passthrough():
    be, app, *_rest = _qt_backend()
    store = _FakeNotesStore()
    app.notes = store
    state = be.notes_state("alp")
    assert state["count"] == 2
    assert [n["title"] for n in state["notes"]] == ["Alpha"]
    assert be.notes_add("Gamma", "three") == {"state": "ok", "id": 99}
    assert ("add", "Gamma", "three") in store.calls
    assert be.notes_update(7, "T", "B") == {"state": "ok", "updated": True}
    assert ("update", 7, "T", "B") in store.calls
    assert be.notes_delete(7) == {"state": "ok", "deleted": True}
    assert ("delete", 7) in store.calls


def test_notes_manage_opens_panel():
    be, app, *_rest = _qt_backend()
    app.notes_dialog_result = True
    assert be.notes_manage() is True
    app.notes_dialog_result = 0
    assert be.notes_manage() is False


# ── backend runs ──────────────────────────────────────────────────────


def test_runs_backend_uses_app_manager():
    be, app, *_rest = _qt_backend()
    manager = _FakeRunManager()
    app.detached = manager
    assert be.runs_state() == [{"id": 1, "state": "done"}]
    assert be.runs_submit("do it", name="job", max_turns=3) == {"state": "ok", "id": 9}
    assert ("submit", "do it", "job", 3) in manager.calls
    assert be.runs_log("9", 5) == {"state": "ok", "output": "hello"}
    assert ("log_tail", "9", 5) in manager.calls
    assert be.runs_cancel("9") == {"state": "ok", "cancelled": True}
    assert ("cancel", "9") in manager.calls


def test_runs_backend_falls_back_to_global_manager(monkeypatch):
    cs = _load_cs()
    be, app, *_rest = _qt_backend()
    app.detached = None
    manager = _FakeRunManager()
    monkeypatch.setattr(cs, "get_run_manager", lambda: manager)
    assert be.runs_state() == [{"id": 1, "state": "done"}]
    assert be.runs_cancel("3")["cancelled"] is True


def test_runs_backend_unavailable():
    be, app, *_rest = _qt_backend()
    app.detached = None
    # The real global manager is replaced per-test by the fallback test
    # above; here get_run_manager is patched to None explicitly.
    be._runs_manager = lambda: None
    unavailable = {"state": "error", "error": "runs unavailable"}
    assert be.runs_state() == []
    assert be.runs_submit("x") == unavailable
    assert be.runs_log("1") == unavailable
    assert be.runs_cancel("1") == unavailable


# ── backend translate ─────────────────────────────────────────────────


def test_translate_status_reads_settings():
    from browser_core.translate import ENDPOINT

    be, app, *_rest = _qt_backend()
    app.settings = _FakeSettings(
        {
            "translate_target_lang": "de",
            "translate_site_exceptions": ["x.com"],
        }
    )
    status = be.translate_status()
    assert status["supported"] is True
    assert status["endpoint"] == ENDPOINT
    assert status["target"] == "de"
    assert status["site_exceptions"] == ["x.com"]


def test_translate_status_defaults_without_settings():
    be, app, *_rest = _qt_backend()
    app.settings = None
    status = be.translate_status()
    assert status["supported"] is True
    assert "target" not in status
    app.settings = _FakeSettings({})
    status = be.translate_status()
    assert status["target"] == "en"
    assert status["site_exceptions"] == []


def test_translate_status_survives_broken_settings():
    be, app, *_rest = _qt_backend()

    class _BrokenSettings:
        def get(self, *args, **kwargs):
            raise RuntimeError("settings exploded")

    app.settings = _BrokenSettings()
    status = be.translate_status()  # must not raise
    assert status["supported"] is True
    assert "target" not in status


def test_translate_page_starts_on_http_page():
    be, *_rest = _qt_backend()
    assert be.translate_page() == {"state": "ok", "started": "ok"}


def test_translate_page_refuses_non_http_page():
    be, *_rest = _qt_backend(url="about:blank")
    result = be.translate_page()
    assert result["state"] == "error"
    assert "translate pipeline unavailable" in result["error"]


def test_translate_page_reports_view_errors():
    be, _app, win, _view, _page = _qt_backend()
    win.tabs._views = []
    result = be.translate_page()
    assert result == {"state": "error", "error": "no active tab"}


# ── backend pip ───────────────────────────────────────────────────────


def test_pip_state_closed():
    be, app, *_rest = _qt_backend()
    app.pip_state_result = {"open": False, "kind": "", "url": ""}
    assert be.pip_state() == {"open": False, "kind": "", "url": ""}


def test_pip_state_open_with_window_probes_playing():
    be, app, *_rest = _qt_backend()
    probed = []

    class _PipWindow:
        def eval_js(self, js):
            probed.append(js)
            return True

    app.pip_window = _PipWindow()
    app.pip_state_result = {"open": True, "kind": "direct", "url": "https://v/clip.mp4"}
    state = be.pip_state()
    assert state["playing"] is True
    assert probed and "document.getElementById('v')" in probed[0]


def test_pip_state_open_without_window_has_no_playing_probe():
    be, app, *_rest = _qt_backend()
    app.pip_window = None
    app.pip_state_result = {"open": True, "kind": "direct", "url": "https://v/clip.mp4"}
    state = be.pip_state()
    assert state["open"] is True
    assert "playing" not in state


def test_pip_state_probe_error_is_suppressed():
    be, app, *_rest = _qt_backend()
    app.pip_window = SimpleNamespace(eval_js=_Raising(RuntimeError("window gone")))
    app.pip_state_result = {"open": True, "kind": "embed", "url": "https://embed/x"}
    state = be.pip_state()
    assert state["open"] is True
    assert "playing" not in state


def test_pip_state_app_error_returns_closed_default():
    be, app, *_rest = _qt_backend()
    app.pip_state_raises = True
    assert be.pip_state() == {"open": False, "kind": "", "url": ""}


def test_pip_pop_direct_url_opens_decision():
    be, app, *_rest = _qt_backend()
    result = be.pip_pop("https://cdn.example.com/clip.mp4")
    assert result == {
        "state": "ok",
        "kind": "direct",
        "url": "https://cdn.example.com/clip.mp4",
    }
    assert app.opened_decisions[0]["title"] == "Pop-out video"
    assert app.opened_decisions[0]["kind"] == "direct"


def test_pip_pop_direct_url_refused_reason():
    be, app, *_rest = _qt_backend()
    app.pip_decision_result = False
    result = be.pip_pop("https://cdn.example.com/clip.mp4")
    assert result == {"state": "error", "error": "couldn't open"}


def test_pip_pop_blob_stream_refused_with_reason():
    be, app, *_rest = _qt_backend()
    app.pip_decision_result = False
    result = be.pip_pop("blob:https://example.com/1234")
    assert result["state"] == "error"
    assert "media-source" in result["error"]


def test_pip_pop_without_url_uses_page_bridge():
    be, *_rest = _qt_backend()
    assert be.pip_pop("") == {"state": "ok", "started": "ok"}


def test_pip_pop_without_url_refuses_non_http_page():
    be, *_rest = _qt_backend(url="about:blank")
    result = be.pip_pop("")
    assert result["state"] == "error"
    assert "no pop-out candidate" in result["error"]


def test_pip_pop_without_url_reports_view_errors():
    be, _app, win, _view, _page = _qt_backend()
    win.tabs._views = []
    assert be.pip_pop("") == {"state": "error", "error": "no active tab"}


# ── backend undo_last / act-undo ──────────────────────────────────────


def test_undo_last_empty_stack():
    be, *_rest = _qt_backend()
    assert be.undo_last() == {"undone": False, "detail": "nothing to undo"}


def test_undo_last_unknown_kind_cannot_undone():
    be, *_rest = _qt_backend()
    be._undo_stack.push({"kind": "mystery"})
    assert be.undo_last() == {"undone": False, "detail": "cannot undo last action"}
    assert be.undo_stack() == []  # the entry was popped either way


def test_undo_last_scroll_entry():
    be, *_rest = _qt_backend()
    be._undo_stack.push({"kind": "scroll", "dy": 700, "summary": "scroll down"})
    result = be.undo_last()
    assert result["undone"] is True
    assert result["detail"] == "ok"
    assert result["entry"]["kind"] == "scroll"


def test_perform_act_undo_reports_detail():
    be, *_rest = _qt_backend()
    assert be._perform_act({"action": "undo"}) == "nothing to undo"
    be._undo_stack.push({"kind": "scroll", "dy": -700, "summary": "scroll up"})
    assert be._perform_act({"action": "undo"}) == "ok"


# ── backend tab undo / tab actions ────────────────────────────────────


def test_tab_undo_stack_plain_tabs():
    be, *_rest = _qt_backend()
    assert be.tab_undo_stack() == []
    assert be.undo_tab_action() == {"undone": False, "detail": "nothing to undo"}


def test_tab_undo_stack_capable_tabs():
    tabs = _FakeTabs([_FakeView()], tab_undo=True, undo=True)
    be, *_rest = _qt_backend(tabs=tabs)
    tabs.tab_undo_entries = [{"op": "close", "index": 1}]
    tabs.undo_tab_result = {"undone": True, "detail": "reopened"}
    assert be.tab_undo_stack() == [{"op": "close", "index": 1}]
    assert be.undo_tab_action() == {"undone": True, "detail": "reopened"}


def test_tab_action_pin_and_mute():
    tabs = _FakeTabs([_FakeView()], pin=True, mute=True, query_muted=True)
    be, *_rest = _qt_backend(tabs=tabs)
    assert be.tab_action({"action": "PIN", "index": 0}) == {
        "action": "pin",
        "index": 0,
        "pinned": True,
    }
    # index -1 targets the current tab.
    assert be.tab_action({"action": "mute"})["muted"] is True


def test_tab_action_mute_without_query_support():
    tabs = _FakeTabs([_FakeView()], mute=True)  # no is_muted capability
    be, *_rest = _qt_backend(tabs=tabs)
    result = be.tab_action({"action": "mute", "index": 0})
    assert result == {"action": "mute", "index": 0, "muted": False}


def test_tab_action_duplicate_with_tab_method():
    tabs = _FakeTabs([_FakeView("https://a.com/")], duplicate=True)
    be, *_rest = _qt_backend(tabs=tabs)
    result = be.tab_action({"action": "duplicate", "index": 0})
    assert result["index"] == 1
    assert tabs.count() == 2


def test_tab_action_duplicate_fallback_opens_new_tab(monkeypatch):
    tabs = _FakeTabs([_FakeView("https://a.com/")])  # no duplicate_tab method
    be, _app, win, _view, _page = _qt_backend(monkeypatch=monkeypatch, tabs=tabs)
    result = be.tab_action({"action": "duplicate", "index": 0})
    assert result["index"] == 1
    assert win.new_tabs[-1].spec == "https://a.com/"


def test_tab_action_move_with_tab_method():
    views = [_FakeView("https://a.com/"), _FakeView("https://b.com/")]
    tabs = _FakeTabs(views, move=True)
    be, *_rest = _qt_backend(tabs=tabs)
    result = be.tab_action({"action": "move", "index": 0, "to_index": 1})
    assert result == {"action": "move", "from_index": 0, "to_index": 1}
    assert tabs.view_url(tabs.widget(1)) == "https://a.com/"


def test_tab_action_move_fallback_uses_tab_bar():
    views = [_FakeView("https://a.com/"), _FakeView("https://b.com/")]
    tabs = _FakeTabs(views, tab_bar=True)  # no move_tab method
    be, *_rest = _qt_backend(tabs=tabs)
    result = be.tab_action({"action": "move", "index": 1, "to_index": 99})
    # The fallback clamps the destination into range.
    assert result == {"action": "move", "from_index": 1, "to_index": 1}
    assert tabs.tab_bar.moves == [(1, 1)]


def test_tab_action_close_duplicates_and_reopen_bypass_range():
    tabs = _FakeTabs([_FakeView()], close_duplicates=True, reopen=True)
    tabs.close_dup_count = 2
    tabs.reopened_index = 0
    be, *_rest = _qt_backend(tabs=tabs)
    # Range validation is skipped for these whole-list operations.
    assert be.tab_action({"action": "close_duplicates", "index": 99}) == {
        "action": "close_duplicates",
        "closed": 2,
    }
    assert be.tab_action({"action": "reopen_closed"}) == {
        "action": "reopen_closed",
        "reopened": 0,
        "index": 0,
    }


def test_tab_action_undo_op():
    tabs = _FakeTabs([_FakeView()], undo=True)
    be, *_rest = _qt_backend(tabs=tabs)
    result = be.tab_action({"action": "undo", "index": 99})
    assert result["action"] == "undo"
    assert result["undone"] is True


def test_tab_action_unknown_op():
    be, *_rest = _qt_backend()
    result = be.tab_action({"action": " EXPLODE ", "index": 0})
    assert result == {"ok": False, "error": "unknown tab action: 'explode'"}


def test_tab_action_out_of_range_raises():
    tabs = _FakeTabs([_FakeView()], pin=True)
    be, *_rest = _qt_backend(tabs=tabs)
    with pytest.raises(IndexError, match=r"tab index 9 out of range"):
        be.tab_action({"action": "pin", "index": 9})


# ── _perform_act failure-record branches ──────────────────────────────


def test_perform_act_click_pushes_nav_entry_when_url_changes():
    be, *_rest = _qt_backend()
    assert be._perform_act({"action": "click", "index": 0}) == "clicked"
    entries = be.undo_stack()
    assert entries and entries[0]["kind"] == "click_nav"


def test_perform_act_click_no_push_when_url_unchanged():
    be, *_rest, page = _qt_backend()
    page._settle_fixed = "https://a.com/|complete"
    # Pin the settle wait off: with a static page it would otherwise
    # burn the full timeout polling for a change that never comes.
    be._wait_settled = lambda prev, timeout=4.0: None
    assert be._perform_act({"action": "click", "index": 0}) == "clicked"
    assert be.undo_stack() == []


def test_perform_act_type_element_not_found_not_recorded():
    cs = _load_cs()
    be, *_rest, page = _qt_backend()
    type_js = cs._with_find(cs._TYPE_JS, i=1, text=json.dumps("hi"))
    page._exact_results[type_js] = "element not found: [1]"
    result = be._perform_act({"action": "type", "index": 1, "text": "hi"})
    assert result == "element not found: [1]"
    assert be.undo_stack() == []


def test_perform_act_type_success_recorded():
    be, *_rest = _qt_backend()
    result = be._perform_act({"action": "type", "index": 1, "text": "hello"})
    assert result == "ok"  # scripted page answers every generic JS with "ok"
    entries = be.undo_stack()
    assert entries[0]["kind"] == "type"
    assert entries[0]["new_value"] == "hello"


@pytest.mark.parametrize(
    "select_result",
    [
        # The strings _SELECT_JS actually returns on failure (agent.py):
        # a missing/not-<select> element, and text that matches no option.
        "not a select",
        "no matching option",
        # Anything else must not be recorded either: the recording
        # contract is the "selected " success prefix, not a blacklist.
        "element not found: [1]",
        "no option matching 'zz'",
    ],
)
def test_perform_act_select_failure_not_recorded(select_result):
    cs = _load_cs()
    be, *_rest, page = _qt_backend()
    select_js = cs._with_find(cs._SELECT_JS, i=1, text=json.dumps("zz"))
    page._exact_results[select_js] = select_result
    result = be._perform_act({"action": "select", "index": 1, "text": "zz"})
    assert result == select_result
    assert be.undo_stack() == []


def test_perform_act_select_success_recorded():
    cs = _load_cs()
    be, *_rest, page = _qt_backend()
    select_js = cs._with_find(cs._SELECT_JS, i=1, text=json.dumps("b"))
    page._exact_results[select_js] = "selected Beta"
    assert be._perform_act({"action": "select", "index": 1, "text": "b"}) == "selected Beta"
    entries = be.undo_stack()
    assert entries[0]["kind"] == "select"
    assert entries[0]["new_value"] == "b"


def test_perform_act_select_failure_leaves_undo_useful():
    """Regression: the pre-fix failure-prefix pair matched nothing
    _SELECT_JS returns, so a failed select pushed a phantom reversible
    entry — the next "undo" burned itself reverting an action that never
    happened instead of reporting nothing (or reaching the genuinely
    previous one)."""
    cs = _load_cs()
    be, *_rest, page = _qt_backend()
    select_js = cs._with_find(cs._SELECT_JS, i=1, text=json.dumps("zz"))
    page._exact_results[select_js] = "no matching option"
    assert be._perform_act({"action": "select", "index": 1, "text": "zz"}) == "no matching option"
    assert be._perform_act({"action": "undo"}) == "nothing to undo"


# ── backend ask(): bridge rebuilding, empty answers, forced modes ─────


def test_ask_rebuilds_bridge_when_no_providers(monkeypatch):
    import browser_core.ai_bridge as ai_bridge

    be, *_rest = _qt_backend()
    be._ai = _FakeAI(reply="old answer", providers_list=())
    fresh = _FakeAI(reply="rebuilt answer")
    monkeypatch.setattr(ai_bridge, "AIBridge", lambda: fresh)
    assert be.ask("what is 2+2?") == "rebuilt answer"
    assert be._ai is fresh


def test_ask_rebuilds_bridge_when_default_provider_missing(monkeypatch):
    import browser_core.ai_bridge as ai_bridge

    be, *_rest = _qt_backend()
    be._ai = _FakeAI(reply="old answer", providers_list=("fake",), default=None)
    fresh = _FakeAI(reply="rebuilt answer")
    monkeypatch.setattr(ai_bridge, "AIBridge", lambda: fresh)
    assert be.ask("what is 2+2?") == "rebuilt answer"
    assert be._ai is fresh


def test_ask_keeps_old_bridge_when_rebuild_fails(monkeypatch):
    import browser_core.ai_bridge as ai_bridge

    be, *_rest = _qt_backend()
    old = _FakeAI(reply="old answer", providers_list=())
    be._ai = old

    def _boom():
        raise RuntimeError("bridge construction exploded")

    monkeypatch.setattr(ai_bridge, "AIBridge", _boom)
    assert be.ask("what is 2+2?") == "old answer"
    assert be._ai is old


def test_ask_empty_model_answer_raises():
    be, *_rest = _qt_backend()
    be._ai = _FakeAI(reply="   ")
    with pytest.raises(RuntimeError, match="empty answer"):
        be.ask("what is 2+2?")


def test_ask_use_page_false_forces_general_mode():
    cs = _load_cs()
    be, *_rest = _qt_backend()
    ai = _FakeAI(reply="general answer")
    be._ai = ai
    snapshot_calls = []
    be.snapshot = lambda: (
        snapshot_calls.append(True)
        or {
            "title": "T",
            "url": "https://x.com",
            "text": "body",
        }
    )
    assert be.ask("summarize this page", use_page=False) == "general answer"
    assert snapshot_calls == []
    messages, _provider = ai.seen[0]
    assert messages[0]["content"] == cs._ASK_GENERAL_SYSTEM


def test_ask_use_page_true_forces_page_mode():
    cs = _load_cs()
    be, *_rest = _qt_backend()
    ai = _FakeAI(reply="page answer")
    be._ai = ai
    be.snapshot = lambda: {
        "title": "Example Title",
        "url": "https://example.com/",
        "text": "page body text",
    }
    assert be.ask("what is 2+2?", use_page=True) == "page answer"
    messages, _provider = ai.seen[0]
    assert messages[0]["content"] == cs._ASK_SYSTEM
    assert "Example Title" in messages[1]["content"]
    assert "page body text" in messages[1]["content"]
