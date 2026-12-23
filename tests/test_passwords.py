"""Password-manager UI + autofill bridge (continuation round, item 3).

Builds on Dylan's import workstream (storage.py logins + DPAPI at rest)
without touching it: CRUD via browser_core/password_manager.py, the
manager dialog (browser_ui/passwords_dialog.py) via the Control API,
and the in-page autofill prompt (browser_core/autofill.py +
assets/userscripts/autofill.user.js + the vendored LGPL
assets/vendor/qwebchannel.js).

DPAPI-dependent paths run for real on Windows (the shipped platform);
masked-listing invariants (no password ever crosses the control API)
are pinned by tests.
"""

from __future__ import annotations

import http.client
import json
import os
import sqlite3
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
_BROWSER_DIR = _REPO_ROOT / "browser"
for _p in (_BROWSER_DIR, _REPO_ROOT):
    if str(_p) not in sys.path:
        sys.path.append(str(_p))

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


if os.environ.get("LUCKYD_TEST_REAL_QT") == "1":
    # Real mode: production bridges call QObject.__init__(parent) — only a
    # genuine QObject is accepted as a parent.
    from PySide6.QtCore import QObject as _QtObjectStub
else:

    class _QtObjectStub:  # type: ignore[no-redef]
        """Instantiable QObject stand-in (subclassing a MagicMock degrades)."""

        def __init__(self, *args, **kwargs):
            pass


class _FakeSignal:
    def __init__(self, *types):
        self._slots = []

    def connect(self, slot):
        self._slots.append(slot)

    def emit(self, *args):
        for slot in list(self._slots):
            slot(*args)


class _ScriptStub:
    """QWebEngineScript stand-in with a REAL name() (dedupe must work)."""

    class ScriptWorldId:
        MainWorld = 0

    class InjectionPoint:
        DocumentCreation = 0
        DocumentReady = 1

    def __init__(self, *args, **kwargs):
        self._name = ""
        self._source = ""
        self._injection_point = None

    def setName(self, name):  # noqa: N802 (Qt API mirror)
        self._name = str(name)

    def name(self):
        return self._name

    def setSourceCode(self, source):  # noqa: N802 (Qt API mirror)
        self._source = str(source)

    def sourceCode(self):  # noqa: N802 (Qt API mirror)
        return self._source

    def setWorldId(self, world):  # noqa: N802 (Qt API mirror)
        pass

    def setRunsOnSubFrames(self, runs):  # noqa: N802 (Qt API mirror)
        pass

    def setInjectionPoint(self, point):  # noqa: N802 (Qt API mirror)
        self._injection_point = point


if os.environ.get("LUCKYD_TEST_REAL_QT") != "1":
    sys.modules["PySide6.QtCore"].QObject = _QtObjectStub
    sys.modules["PySide6.QtCore"].Signal = lambda *types: _FakeSignal(*types)
# AutofillBridge decorates slots with @Slot: under the stub it must be an
# identity decorator or the methods degrade to MagicMock instances.
if os.environ.get("LUCKYD_TEST_REAL_QT") != "1":
    sys.modules["PySide6.QtCore"].Slot = lambda *types, **kwargs: lambda fn: fn
    sys.modules["PySide6.QtWebEngineCore"].QWebEngineScript = _ScriptStub

from browser_core.autofill import AutofillBridge, new_token
from browser_core.password_manager import (
    PasswordManager,
    fill_js,
    host_of,
    normalize_origin,
)
from browser_core.storage import Storage

IS_WINDOWS = sys.platform == "win32"


# ── pure helpers ────────────────────────────────────────────────────────


class TestNormalize:
    def test_full_url(self):
        assert normalize_origin("https://example.com/login?next=/x") == "https://example.com"

    def test_bare_host_gets_https(self):
        assert normalize_origin("example.com") == "https://example.com"

    def test_port_kept(self):
        assert normalize_origin("http://example.com:8080/x") == "http://example.com:8080"

    def test_default_ports_dropped(self):
        assert normalize_origin("https://example.com:443/x") == "https://example.com"
        assert normalize_origin("http://example.com:80/x") == "http://example.com"

    def test_junk(self):
        assert normalize_origin("") == ""
        assert normalize_origin("   ") == ""
        assert host_of("") == ""

    def test_malformed_input_never_raises(self):
        """Unbalanced IPv6 brackets / bad ports are junk, not exceptions.

        urlsplit raises ValueError("Invalid IPv6 URL") for unbalanced
        brackets, and ``.port`` raises for a non-numeric or out-of-range
        port (a bare ``about:blank`` even parses as host "about" +
        port "blank"). normalize_origin feeds the Add/Edit login dialogs
        and the autofill QWebChannel slots — a raise there escapes the
        Qt slot and Save silently does nothing, so malformed input must
        normalize to "" exactly like every other unparsable string.
        """
        for bad in (
            "http://[::1",
            "https://[::1x",
            "[::1",
            "http://example.com:99999",
            "example.com:abc",
            "about:blank",
        ):
            assert normalize_origin(bad) == "", bad
            assert host_of(bad) == "", bad

    def test_host_of(self):
        assert host_of("https://EXAMPLE.com/p") == "example.com"

    def test_ipv6_literal_keeps_brackets(self):
        """IPv6-literal origins must round-trip (brackets are part of it).

        The old form dropped the brackets urlsplit had stripped
        ("http://[::1]:9777/x" -> "http://::1:9777"), which urlsplit can
        never parse back — host_of returned "" for the very page the
        login was saved on, so find_for_url/autofill went dark on every
        IPv6-literal site, and "http://2001:db8::1:8080" even degraded
        to host "2001" so distinct IPv6 sites collided in matching.
        permissions.origin_of established the bracket convention.
        """
        assert normalize_origin("http://[::1]:9777/x") == "http://[::1]:9777"
        assert normalize_origin("https://[2001:db8::1]:8443/login") == "https://[2001:db8::1]:8443"
        assert normalize_origin("http://[::1]:80/x") == "http://[::1]"  # default port dropped
        assert host_of("http://[::1]:9777/x") == "::1"
        assert host_of("https://[2001:db8::1]:8443/login") == "2001:db8::1"
        # A stored origin re-normalizes to itself (round-trip).
        saved = normalize_origin("http://[2001:db8::1]:8443/login")
        assert normalize_origin(saved) == saved


# ── PasswordManager (real SQLite; DPAPI real on Windows) ───────────────


class TestPasswordManager:
    @pytest.fixture()
    def manager(self, tmp_path: Path) -> PasswordManager:
        storage = Storage(tmp_path / "browser.db")
        return PasswordManager(storage)

    def test_add_and_list_masked(self, manager):
        if not IS_WINDOWS:
            pytest.skip("DPAPI storage is Windows-only")
        result = manager.add("https://example.com/login", "alice", "hunter2")
        assert result["state"] == "ok"
        assert result["origin_url"] == "https://example.com"
        entries = manager.list_entries()
        assert len(entries) == 1
        assert entries[0]["username"] == "alice"
        # The masked listing NEVER carries the password.
        assert "password" not in entries[0]
        assert json.dumps(entries).find("hunter2") == -1

    def test_add_requires_fields(self, manager):
        assert manager.add("", "alice", "x")["state"] == "error"
        assert manager.add("https://x.com", "", "x")["state"] == "error"
        assert manager.add("https://x.com", "alice", "")["state"] == "error"

    def test_add_malformed_origin_is_clean_error(self, manager):
        """Typing/pasting a malformed origin must surface a visible
        error dict, never raise out of the dialog's Save slot."""
        for bad in ("http://[::1", "https://host:99999", "example.com:abc", "about:blank"):
            result = manager.add(bad, "alice", "pw")
            assert result["state"] == "error", bad
            assert "error" in result

    def test_update_changes_password(self, manager, tmp_path):
        if not IS_WINDOWS:
            pytest.skip("DPAPI storage is Windows-only")
        manager.add("https://example.com", "alice", "hunter2")
        result = manager.update("https://example.com", "alice", new_password="n3w-pass")
        assert result["state"] == "ok"
        logins = manager.find_for_url("https://example.com/page")
        assert len(logins) == 1
        assert logins[0]["password"] == "n3w-pass"

    def test_update_moves_origin_and_user(self, manager):
        if not IS_WINDOWS:
            pytest.skip("DPAPI storage is Windows-only")
        manager.add("https://old.com", "alice", "hunter2")
        result = manager.update(
            "https://old.com", "alice", new_origin_url="new.com", new_username="alicia"
        )
        assert result["state"] == "ok"
        entries = manager.list_entries()
        assert len(entries) == 1
        assert entries[0]["origin_url"] == "https://new.com"
        assert entries[0]["username"] == "alicia"
        kept = manager.find_for_url("https://new.com")
        assert kept and kept[0]["password"] == "hunter2"

    def test_failed_replacement_rolls_back_and_preserves_original(self, manager):
        """A committed delete followed by a failed insert loses passwords."""
        if not IS_WINDOWS:
            pytest.skip("DPAPI storage is Windows-only")
        manager.add("https://old.com", "alice", "hunter2")
        conn = sqlite3.connect(str(manager._storage.db_path))
        try:
            conn.execute(
                """
                CREATE TRIGGER reject_replacement
                BEFORE INSERT ON logins
                WHEN NEW.origin_url = 'https://new.com'
                BEGIN
                    SELECT RAISE(ABORT, 'forced replacement failure');
                END;
                """
            )
            conn.commit()
        finally:
            conn.close()

        result = manager.update(
            "https://old.com",
            "alice",
            new_origin_url="new.com",
            new_username="alicia",
            new_password="new-secret",
        )
        assert result["state"] == "error"
        assert "forced replacement failure" in str(result["error"])
        original = manager.find_for_url("https://old.com")
        assert len(original) == 1
        assert original[0]["username"] == "alice"
        assert original[0]["password"] == "hunter2"
        assert manager.find_for_url("https://new.com") == []

    def test_update_missing_login(self, manager):
        assert manager.update("https://nope.com", "ghost", new_password="x")["state"] == "error"

    def test_update_malformed_new_origin_falls_back_cleanly(self, manager):
        """Editing a login with a garbage new site treats it as
        "not provided" (old origin kept) instead of raising."""
        if not IS_WINDOWS:
            pytest.skip("DPAPI storage is Windows-only")
        manager.add("https://example.com", "alice", "hunter2")
        result = manager.update("https://example.com", "alice", new_origin_url="http://[::1")
        assert result["state"] == "ok"
        assert result["origin_url"] == "https://example.com"
        entries = manager.list_entries()
        assert len(entries) == 1
        assert entries[0]["origin_url"] == "https://example.com"

    def test_delete(self, manager):
        if not IS_WINDOWS:
            pytest.skip("DPAPI storage is Windows-only")
        manager.add("https://example.com", "alice", "hunter2")
        assert manager.delete("https://example.com", "alice")["state"] == "ok"
        assert manager.list_entries() == []
        assert manager.delete("https://example.com", "alice")["state"] == "error"

    def test_find_for_url_exact_host_only(self, manager):
        if not IS_WINDOWS:
            pytest.skip("DPAPI storage is Windows-only")
        manager.add("https://example.com", "alice", "hunter2")
        assert manager.find_for_url("https://example.com/signin")
        assert manager.find_for_url("https://sub.example.com/") == []
        assert manager.find_for_url("https://notexample.com/") == []

    def test_dpapi_failure_is_clean(self, manager, monkeypatch):
        """Off-Windows (or DPAPI failure) surfaces as a clean error."""
        exc = RuntimeError("DPAPI encryption is only available on Windows")

        def boom(*a, **k):
            raise exc

        monkeypatch.setattr(manager._storage, "add_login", boom, raising=True)
        result = manager.add("https://x.com", "alice", "pw")
        assert result["state"] == "error"
        assert "DPAPI" in result["error"]

    def test_delete_survives_sql_error(self, manager, monkeypatch):
        monkeypatch.setattr(
            sqlite3, "connect", lambda *a, **k: (_ for _ in ()).throw(sqlite3.Error("locked"))
        )
        assert manager.delete("https://x.com", "a")["state"] == "error"


# ── fill_js ─────────────────────────────────────────────────────────────


class TestFillJs:
    def test_sets_values_and_dispatches_events(self):
        js = fill_js("alice", 'pw"with\\quotes')
        assert "alice" in js
        # values are JSON-encoded so quotes/backslashes stay intact
        assert json.dumps('pw"with\\quotes') in js
        assert "input[type=password]" in js
        assert "new Event('input'" in js
        assert "new Event('change'" in js
        assert "no password field" in js

    def test_only_control_strings_returned(self):
        # The only return values are control strings, never credentials.
        js = fill_js("alice", "hunter2")
        assert "return 'no password field'" in js
        assert "return 'filled'" in js


# ── AutofillBridge (real stub QObject + working Signal) ──────────────────


class _FakeManager:
    """Mirrors the real manager's exact-host matching."""

    def __init__(self, logins):
        self._logins = logins

    def find_for_url(self, url):
        from urllib.parse import urlsplit

        host = (urlsplit(str(url)).hostname or "").lower()
        return [x for x in self._logins if urlsplit(x["origin_url"]).hostname == host]


class TestAutofillBridge:
    def _bridge(self, logins, current_url):
        return AutofillBridge(_FakeManager(logins), current_url)

    def test_matching_host_gets_usernames_not_passwords(self):
        br = self._bridge(
            [
                {"origin_url": "https://example.com", "username": "alice", "password": "pw1"},
            ],
            lambda: "https://example.com/login",
        )
        emitted = []
        br.loginsReady.connect(lambda tok, payload: emitted.append((tok, payload)))
        br.requestLogins("example.com", "tok-1")
        assert len(emitted) == 1
        entries = json.loads(emitted[0][1])
        assert entries[0]["username"] == "alice"
        assert "password" not in entries[0]

    def test_foreign_host_gets_nothing(self):
        """The page-supplied host must equal the ACTIVE tab's host."""
        br = self._bridge(
            [{"origin_url": "https://bank.com", "username": "alice", "password": "pw"}],
            lambda: "https://example.com/login",
        )
        emitted = []
        br.loginsReady.connect(lambda tok, payload: emitted.append(payload))
        br.requestLogins("bank.com", "tok-evil")  # asking for another site
        assert json.loads(emitted[0]) == []
        # case/whitespace tolerant, still exact-host
        br.requestLogins("  EXAMPLE.com ", "tok-ok")
        assert json.loads(emitted[1]) == []

    def test_empty_url_provider_gets_nothing(self):
        br = self._bridge([], lambda: "")
        emitted = []
        br.loginsReady.connect(lambda tok, payload: emitted.append(payload))
        br.requestLogins("example.com", "tok-1")
        assert json.loads(emitted[0]) == []

    def test_unparsable_page_url_gets_quiet_empty_answer(self):
        """A page whose URL cannot normalize (about:blank) must get an
        empty answer — the slot must never raise into Qt."""
        br = self._bridge(
            [{"origin_url": "https://example.com", "username": "alice", "password": "pw"}],
            lambda: "about:blank",
        )
        emitted = []
        br.loginsReady.connect(lambda tok, payload: emitted.append(payload))
        br.requestLogins("about", "tok-1")
        assert json.loads(emitted[0]) == []

    def test_fill_requires_valid_token_and_host(self):
        logins = [{"origin_url": "https://example.com", "username": "alice", "password": "pw"}]
        br = self._bridge(logins, lambda: "https://example.com/login")
        filled = []
        br.fillReady.connect(lambda tok, u, p: filled.append((tok, u, p)))

        br.fillLogin("unknown-token", 0)
        assert filled == []

        br.requestLogins("example.com", "tok-1")
        br.fillLogin("tok-1", 0)
        assert filled == [("tok-1", "alice", "pw")]

        # Active tab moved on: the token dies.
        br2 = self._bridge(logins, lambda: "https://other.com/")
        br2._pending = dict(br._pending)
        br2.fillLogin("tok-1", 0)
        assert len(filled) == 1

    def test_fill_bad_index(self):
        logins = [{"origin_url": "https://example.com", "username": "alice", "password": "pw"}]
        br = self._bridge(logins, lambda: "https://example.com/login")
        filled = []
        br.fillReady.connect(lambda tok, u, p: filled.append(1))
        br.requestLogins("example.com", "tok-1")
        br.fillLogin("tok-1", 99)
        br.fillLogin("tok-1", "not-an-int")
        assert filled == []

    def test_pending_tokens_bounded(self):
        br = self._bridge([], lambda: "https://example.com/")
        for i in range(100):
            br.requestLogins("example.com", f"tok-{i}")
        assert len(br._pending) == 64

    def test_new_token_random(self):
        assert new_token() != new_token()

    def test_autofill_requires_full_origin_not_only_host(self):
        logins = [{"origin_url": "https://example.com", "username": "alice", "password": "pw"}]
        for url in ("http://example.com/login", "https://example.com:8443/login"):
            br = self._bridge(logins, lambda url=url: url)
            emitted = []
            br.loginsReady.connect(lambda _token, payload, out=emitted: out.append(payload))
            br.requestLogins("example.com", "tok-cross-origin")
            assert json.loads(emitted[0]) == []

        br = self._bridge(logins, lambda: "https://example.com/login")
        emitted = []
        br.loginsReady.connect(lambda _token, payload: emitted.append(payload))
        br.requestLogins("example.com", "tok-same-origin")
        assert len(json.loads(emitted[0])) == 1

    def test_private_page_channels_stop_background_credential_theft(self, monkeypatch):
        """A background page cannot borrow the active bank page's identity."""
        import browser_core.autofill as autofill_module

        class _Url:
            def __init__(self, value):
                self._value = value

            def toString(self):  # noqa: N802 (Qt API mirror)
                return self._value

        class _Page:
            def __init__(self, url):
                self._url = url

            def url(self):
                return _Url(self._url)

        class _Channel(_QtObjectStub):
            def __init__(self, parent):
                super().__init__()
                self.parent = parent
                self.objects = {}

            def registerObject(self, name, obj):  # noqa: N802 (Qt API mirror)
                self.objects[name] = obj

        from types import SimpleNamespace

        manager = _FakeManager(
            [{"origin_url": "https://bank.com", "username": "alice", "password": "bank-pw"}]
        )
        monkeypatch.setitem(
            sys.modules, "PySide6.QtWebChannel", SimpleNamespace(QWebChannel=_Channel)
        )
        monkeypatch.setattr(autofill_module, "_channel", object())
        monkeypatch.setattr(autofill_module, "_manager", manager)
        monkeypatch.setattr(autofill_module, "_page_factories", {})

        bank_channel = autofill_module.channel_for_page(_Page("https://bank.com/login"))
        evil_channel = autofill_module.channel_for_page(_Page("https://evil.example/"))
        assert bank_channel is not None and evil_channel is not None
        assert bank_channel is not evil_channel
        bank = bank_channel.objects["autofill"]
        evil = evil_channel.objects["autofill"]
        assert bank is not evil
        # Real QObject signals are bound per instance; the module's lightweight
        # class-level stub needs explicit per-instance signals for this two-
        # page scenario (otherwise the STUB itself broadcasts every response).
        for page_bridge in (bank, evil):
            page_bridge.loginsReady = _FakeSignal()
            page_bridge.fillReady = _FakeSignal()

        evil_answers = []
        evil_fills = []
        bank_fills = []
        evil.loginsReady.connect(lambda _token, payload: evil_answers.append(payload))
        evil.fillReady.connect(lambda *args: evil_fills.append(args))
        bank.fillReady.connect(lambda *args: bank_fills.append(args))

        bank.requestLogins("bank.com", "stolen-token")
        evil.requestLogins("bank.com", "stolen-token")
        evil.fillLogin("stolen-token", 0)
        assert json.loads(evil_answers[0]) == []
        assert evil_fills == []

        # The legitimate bank page still works on its own private channel.
        bank.fillLogin("stolen-token", 0)
        assert bank_fills == [("stolen-token", "alice", "bank-pw")]
        assert evil_fills == []

    def test_page_factories_create_fresh_objects_per_channel(self, monkeypatch):
        import browser_core.autofill as autofill_module

        class _Channel(_QtObjectStub):
            def __init__(self, _parent):
                super().__init__()
                self.objects = {}

            def registerObject(self, name, obj):  # noqa: N802
                self.objects[name] = obj

        from types import SimpleNamespace

        monkeypatch.setitem(
            sys.modules, "PySide6.QtWebChannel", SimpleNamespace(QWebChannel=_Channel)
        )
        monkeypatch.setattr(autofill_module, "_channel", object())
        monkeypatch.setattr(autofill_module, "_manager", _FakeManager([]))
        monkeypatch.setattr(
            autofill_module,
            "_page_factories",
            {"other": lambda _page, _parent: _QtObjectStub()},
        )
        first = autofill_module.channel_for_page(_QtObjectStub())
        second = autofill_module.channel_for_page(_QtObjectStub())
        assert first is not None and second is not None
        assert first.objects["other"] is not second.objects["other"]


# ── userscript + vendored client ─────────────────────────────────────────


class TestAssets:
    def test_autofill_userscript_parses(self):
        from browser_core.scripts import parse_userscript

        path = _BROWSER_DIR / "assets" / "userscripts" / "autofill.user.js"
        script = parse_userscript(path.read_text(encoding="utf-8"), path, builtin=True)
        assert script.name == "LuckyD Autofill Prompt"
        assert script.run_at == "document-end"
        assert "requestLogins" in script.code
        assert "fillReady" in script.code
        # usernames only in the prompt; the password goes straight into fields
        assert "password: " not in script.code

    def test_qwebchannel_vendored_with_licence(self):
        path = _BROWSER_DIR / "assets" / "vendor" / "qwebchannel.js"
        text = path.read_text(encoding="utf-8")
        assert "SPDX-License-Identifier" in text
        assert "LGPL-3.0-only" in text
        assert "QWebChannel" in text

    def test_persistent_script_survives_reinstall(self, monkeypatch):
        # scripts.py binds QWebEngineScript at ITS import; another suite
        # may have loaded it first with a MagicMock stub. Rebind the
        # module global so dedupe-by-name works regardless of order.
        import browser_core.scripts as scripts_mod

        monkeypatch.setattr(scripts_mod, "QWebEngineScript", _ScriptStub, raising=False)
        from browser_core.scripts import ScriptEngine

        profile = MagicMock()

        class _Coll:
            def __init__(self):
                self.inserted = []
                self._names = set()

            def clear(self):
                self.inserted = []
                self._names = set()

            def insert(self, script):
                if script.name() not in self._names:
                    self.inserted.append(script)
                    self._names.add(script.name())

        coll = _Coll()
        profile.scripts.return_value = coll
        engine = ScriptEngine(profile, MagicMock())
        engine.add_persistent_script("qwebchannel", "/* loader */")
        names = [s.name() for s in coll.inserted]
        assert "luckyd:qwebchannel" in names
        # toggling a userscript re-runs install(); persistent stays
        if engine.scripts():
            engine.set_enabled(engine.scripts()[0], False)
        engine.install()
        names = [s.name() for s in coll.inserted]
        assert "luckyd:qwebchannel" in names


# ── dashboard tile ───────────────────────────────────────────────────────


class TestDashboardTile:
    def test_passwords_tile_present(self):
        from browser_core.dashboard import dashboard_html

        html = dashboard_html(None)
        assert "/passwords/page" in html


# ── control API routes ───────────────────────────────────────────────────

TOKEN = "test-token-passwords"


class _PasswordsBackend:
    def __init__(self):
        self.calls = []
        self.manage_opened = True

    def status(self):
        return {"ok": True}

    def passwords_state(self):
        return {
            "entries": [{"origin_url": "https://a.com", "username": "u", "created": 1.0}],
            "supported": True,
        }

    def passwords_add(self, origin_url, username, password):
        self.calls.append(("add", origin_url, username, len(password)))
        return {"state": "ok", "origin_url": origin_url, "username": username}

    def passwords_update(self, origin_url, username, new_origin_url, new_username, new_password):
        self.calls.append(("update", origin_url, username))
        return {"state": "ok"}

    def passwords_delete(self, origin_url, username):
        self.calls.append(("delete", origin_url, username))
        return {"state": "ok", "deleted": True}

    def passwords_manage(self):
        self.calls.append(("manage",))
        return self.manage_opened

    def passwords_fill(self, origin_url, username):
        self.calls.append(("fill", origin_url, username))
        return {"state": "ok", "filled": True}


@pytest.fixture()
def passwords_server():
    from browser_core.control_server import make_handler

    backend = _PasswordsBackend()
    handler = make_handler(backend, token=TOKEN)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield port, backend
    srv.shutdown()
    t.join(timeout=5)


def _req(port, method, path, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    payload = None
    headers = {"Authorization": f"Bearer {TOKEN}"}
    if body is not None:
        payload = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    conn.request(method, path, body=payload, headers=headers)
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    return resp.status, data


class TestPasswordRoutes:
    def test_get_passwords_masked(self, passwords_server):
        port, _ = passwords_server
        status, raw = _req(port, "GET", "/passwords")
        body = json.loads(raw)
        assert status == 200
        entry = body["passwords"]["entries"][0]
        assert entry["username"] == "u"
        # The masked invariant: no entry ever carries a password field.
        assert "password" not in entry
        assert set(entry) == {"origin_url", "username", "created"}

    def test_add_update_delete_fill_manage(self, passwords_server):
        port, backend = passwords_server
        status, _ = _req(
            port,
            "POST",
            "/passwords/add",
            {"origin_url": "https://a.com", "username": "u", "password": "p"},
        )
        assert status == 200
        assert backend.calls[0] == ("add", "https://a.com", "u", 1)
        status, _ = _req(
            port,
            "POST",
            "/passwords/update",
            {"origin_url": "https://a.com", "username": "u", "new_password": "q"},
        )
        assert status == 200
        status, _ = _req(
            port,
            "POST",
            "/passwords/delete",
            {"origin_url": "https://a.com", "username": "u"},
        )
        assert status == 200
        status, _ = _req(
            port,
            "POST",
            "/passwords/fill",
            {"origin_url": "https://a.com", "username": "u"},
        )
        assert status == 200
        status, _ = _req(port, "POST", "/passwords/manage", {})
        assert status == 200
        assert ("manage",) in backend.calls

    def test_validation_errors(self, passwords_server):
        port, backend = passwords_server
        assert _req(port, "POST", "/passwords/add", {"username": "u"})[0] == 400

        class _Failing(_PasswordsBackend):
            def passwords_add(self, origin_url, username, password):
                return {"state": "error", "error": "boom"}

        backend.__class__ = _Failing
        assert (
            _req(
                port,
                "POST",
                "/passwords/add",
                {"origin_url": "https://a.com", "username": "u", "password": "p"},
            )[0]
            == 400
        )

    def test_opener_page_served(self, passwords_server):
        port, _ = passwords_server
        status, raw = _req(port, "GET", "/passwords/page")
        assert status == 200
        assert b"/passwords/manage" in raw

    def test_backend_without_passwords_gets_400(self):
        from browser_core.control_server import make_handler

        class _Bare:
            def status(self):
                return {"ok": True}

        handler = make_handler(_Bare(), token=TOKEN)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            assert _req(port, "GET", "/passwords")[0] == 400
            assert _req(port, "POST", "/passwords/add", {})[0] == 400
            assert _req(port, "POST", "/passwords/manage", {})[0] == 400
        finally:
            srv.shutdown()
            t.join(timeout=5)
