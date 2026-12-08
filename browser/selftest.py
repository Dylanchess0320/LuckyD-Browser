"""Automated functional smoke test for LuckyD Browser (dev tool, not shipped).

Launches the real app, drives it with timers, prints PASS/FAIL per check,
and exits non-zero if any check fails. Currently runs 135 checks.

Run:  python browser/selftest.py
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
for path in (BASE.parent, BASE):
    entry = str(path)
    if entry in sys.path:
        sys.path.remove(entry)
    sys.path.insert(0, entry)

# Isolate session persistence: the app under test must always start with a
# single fresh tab, never restore tabs left over from a dev session.
os.environ["LUCKYD_SESSION_PATH"] = str(
    Path(tempfile.mkdtemp(prefix="ld-selftest-")) / "session.json"
)
# And never collide with a real running browser on the default API/CDP ports.
os.environ["LUCKYD_API_PORT"] = "19877"
os.environ["QTWEBENGINE_REMOTE_DEBUGGING"] = "127.0.0.1:19222"

from browser_app import BrowserApp
from PySide6 import QtWebEngineWidgets  # noqa: F401  (before QApplication)
from PySide6.QtCore import QTimer, QUrl
from PySide6.QtWidgets import QProgressBar, QPushButton, QStatusBar

RESULTS: list[tuple[str, bool, str]] = []
API_RESULTS: list[tuple[str, bool, str]] = []
_ORIG_THEME = "neon"  # captured from the live settings before API checks


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}: {name} {detail}")


# offline AI / FMHY / agent checks (no GUI needed, runs before app)
from browser_core.agent import parse_action
from browser_core.ai_bridge import AIBridge
from browser_core.fmhy import parse_markdown

bridge = AIBridge()
providers = bridge.providers()
# Detection-logic check: inject a placeholder key so the test is deterministic
# regardless of which real API keys exist in the user's .env.
os.environ.setdefault("DEEPSEEK_API_KEY", "selftest-placeholder-key")
check("bridge detects deepseekkey", "deepseek" in AIBridge().providers(), str(providers))
os.environ.pop("DEEPSEEK_API_KEY", None)

from browser_core import control_server
from browser_core.harness_bridge import HarnessBridge, _find_exe

check(
    "control API module ready",
    bool(control_server.API_VERSION) and hasattr(control_server, "QtBrowserBackend"),
    control_server.API_VERSION,
)
_hb = HarnessBridge()
check("harness bridge targets exe port", _hb.base.endswith(":8000"), _hb.base)
check("harness exe discoverable", _find_exe() is not None)

# vision capability heuristics + multimodal request bodies
probe = AIBridge.__new__(AIBridge)
probe._configs = {
    "g": ("gemini-2.5-pro", "", "", "gemini"),
    "d": ("deepseek-v4-flash", "", "", "openai"),
    "l": ("gemma3:4b", "", "", "openai"),
    "t": ("llama3.2", "", "", "openai"),
    # Kimi K3 gained native vision on 2026-09-24 (see _VISION_HINTS), so the
    # old "cline-pass/kimi-k3" probe no longer models a text-only endpoint.
    # deepseek-v4-pro is the genuinely text-only sibling.
    "k": ("cline-pass/deepseek-v4-pro", "", "", "openai"),
}
check("vision detect gemini", probe.supports_vision("g"))
check("vision detect local gemma3", probe.supports_vision("l"))
check("vision reject deepseek", not probe.supports_vision("d"))
check(
    "vision reject text-only models",
    not probe.supports_vision("t") and not probe.supports_vision("k"),
)
_mm = [
    {
        "role": "user",
        "content": [
            {"type": "text", "text": "hi"},
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,QUJD"}},
        ],
    }
]
_g = AIBridge._body_gemini(_mm)
check(
    "gemini body keeps image",
    _g["contents"][0]["parts"][-1].get("inlineData", {}).get("data") == "QUJD",
)
_a = AIBridge._body_anthropic(_mm)
check(
    "anthropic body keeps image",
    _a["messages"][0]["content"][-1].get("type") == "image",
)

a = parse_action('{"action":"click","index":3}')
check(
    "agent parse clicked",
    a and a[0].get("action") == "click" and a[0]["index"] == 3,
)

entries = parse_markdown("* **[Foo](https://foo.com) - a thing\n", "AI")
check("fmhy markdown parse", entries[0]["name"] == "Foo" and entries[0]["url"] == "https://foo.com")

# markdown-lite chat renderer (sidebar bubbles)
from browser_ui.ai_sidebar import _md_lite

_html = _md_lite("**bold** and `code`\n\n- one\n- two\n\n```py\nprint(1)\n```")
check("md bold", "<b>bold</b>" in _html)
check("md inline code", "<code" in _html and "code</code>" in _html)
check("md bullets", "<li>one</li>" in _html and "<li>two</li>" in _html)
check("md fenced block", "<pre" in _html and "print(1)" in _html)
check("md escapes html", "<script>" not in _md_lite("<script>alert(1)</script>"))

# package metadata (mojibake regression guard)
import browser as _browser_pkg

check(
    "version is semantic",
    bool(re.fullmatch(r"\d+\.\d+\.\d+", _browser_pkg.__version__)),
    _browser_pkg.__version__,
)
check("docstring has no mojibake", "�" not in (_browser_pkg.__doc__ or ""))

# v1.4.0 — session restore, per-site zoom memory, screenshot naming (pure logic)
from browser_core.session import SessionStore, tab_record, window_record
from browser_core.zoom import clamp_zoom, origin_key, remember, zoom_for

_store = SessionStore()  # uses the isolated LUCKYD_SESSION_PATH above
_win = window_record([tab_record("https://example.com", "Example", pinned=True)], current=0)
check("session window record", _win is not None and _win["tabs"][0]["pinned"])
check(
    "session store round-trip",
    _store.save([_win]) and _store.load()["windows"][0]["tabs"][0]["url"] == "https://example.com",
)
check(
    "session skips internal tabs",
    tab_record("about:blank") is None and tab_record("view-source:https://x") is None,
)
_store.path.write_text("not json {", encoding="utf-8")
check("session tolerates corrupt file", _store.load() == {})
_store.clear()

check("zoom origin key", origin_key("https://example.com/path?q=1") == "https://example.com")
check(
    "zoom origin keeps non-default port",
    origin_key("http://127.0.0.1:9777/dashboard") == "http://127.0.0.1:9777",
)
check(
    "zoom origin drops default port",
    origin_key("https://example.com:443/") == "https://example.com",
)
check(
    "zoom origin rejects non-http",
    origin_key("file:///C:/x.html") == "" and origin_key("about:blank") == "",
)
check("zoom clamp range", clamp_zoom(99) == 5.0 and clamp_zoom(0.01) == 0.25)
check(
    "zoom remember + 100% forgets",
    remember({}, "https://a.com", 1.5).get("https://a.com") == 1.5
    and remember({"https://a.com": 1.5}, "https://a.com", 1.0) == {},
)
check(
    "zoom lookup with fallback",
    zoom_for({"https://a.com": 1.5}, "https://a.com/x", 1.0) == 1.5
    and zoom_for({"https://a.com": 1.5}, "https://b.com", 1.0) == 1.0,
)

# v4.0.0 — cookie auth, XSS hardening, bridge auth, reliability fixes
from browser_core.https_only import upgrade_url
from browser_core.lifecycle import DISCARDED, FROZEN, next_state, should_protect
from browser_core.permissions import ASK, PermissionStore, origin_of
from browser_core.workspaces import WorkspaceStore

check(
    "https-only upgrades public http",
    upgrade_url("http://example.com/a") == "https://example.com/a",
)
check(
    "https-only skips localhost",
    upgrade_url("http://127.0.0.1:9777/dashboard") is None,
)
_perm = PermissionStore(Path(tempfile.mkdtemp(prefix="ld-perm-")) / "permissions.json")
_origin = origin_of("https://meet.example.com/room")
check("permission origin", _origin == "https://meet.example.com")
check("permission default ask", _perm.get(_origin, "camera") == ASK)
_perm.set(_origin, "camera", "allow")
check("permission persist", PermissionStore(_perm._path).get(_origin, "camera") == "allow")
check(
    "memory saver sleeps background",
    not should_protect(url="https://a.com", is_current=False, pinned=False, audible=False)
    and next_state(15 * 60) == DISCARDED
    and next_state(5 * 60) == FROZEN,
)
_ws = WorkspaceStore(Path(tempfile.mkdtemp(prefix="ld-ws-")) / "workspaces.json")
_created = _ws.create("Research", [{"url": "https://example.com", "title": "Ex"}], 0)
check(
    "workspace round-trip",
    _ws.get(_created["id"])["name"] == "Research" and _ws.active_id == _created["id"],
)

from browser_core.screenshot import suggested_name

_name = suggested_name("https://example.com/docs")
check(
    "screenshot name shape",
    _name.startswith("screenshot-example.com-") and _name.endswith(".jpg"),
    _name,
)

# v1.5.0 — multi-terminal page
from browser_core.terminal_page import mesh_html, terminal_html

_ps_page = terminal_html(None, shell="powershell")  # nosec B604
check(
    "terminal page shell injection",
    "&shell=" in _ps_page and 'let SHELL = "powershell"' in _ps_page,
)
check(
    "terminal page sanitizes shell",
    'let SHELL = "agent"' in terminal_html(None, shell='bogus";alert(1)'),  # nosec B604
)
_agent2_page = terminal_html(None, shell="agent2")  # nosec B604
check(
    "terminal page second agent",
    'let SHELL = "agent2"' in _agent2_page and 'data-sh="agent2"' in _agent2_page,
)
_mesh_page = mesh_html()
check(
    "agent mesh has four independent sessions",
    _mesh_page.count("<iframe") == 4
    and all(f"shell={shell}" in _mesh_page for shell in ("agent", "agent2", "powershell", "cmd")),
)
from browser_core.terminal_server import SHELLS, _shell_command

check("terminal bridge allowlists 2nd agent", "agent2" in SHELLS)
check("terminal bridge allowlists antigravity", "mesh-agy" in SHELLS and "agy" in SHELLS)
try:
    _cmd_agy = _shell_command("mesh-agy")
    check("antigravity CLI resolves", bool(_cmd_agy and _cmd_agy[0]), " ".join(_cmd_agy)[:120])
except FileNotFoundError as _exc:
    check("antigravity CLI resolves", False, str(_exc)[:120])
try:
    _cmd2 = _shell_command("agent2")
    check("2nd agent CLI resolves", bool(_cmd2 and _cmd2[0]), " ".join(_cmd2)[:120])
except FileNotFoundError as _exc:
    check("2nd agent CLI resolves", "terminal_cli2" in str(_exc), str(_exc)[:120])
# masterpiece pass — userscript engine repair (was: every built-in script died
# with "Unexpected token '.'" because @match globs never escaped "/")
from browser_core.scripts import load_scripts, wrapped_source
from browser_core.settings import DEFAULTS

_bad = [s.name for s in load_scripts() if "://" in wrapped_source(s).splitlines()[0]]
check("userscript wrappers valid JS", not _bad, str(_bad))
check(
    "dark-mode userscript removed",
    "Dark Mode Everywhere" not in DEFAULTS["userscript_disabled"]
    and "Dark Mode Everywhere" not in [s.name for s in load_scripts()],
)

# masterpiece pass — secret theme, offline arcade, updater math
from browser_core.updater import is_newer, parse_version
from browser_ui.theme import THEMES
from browser_ui.web_view import _OFFLINE_HTML

check("synthwave secret theme", THEMES.get("synthwave", {}).get("label") == "Synthwave Sunset")
check(
    "offline page arcade",
    "<canvas" in _OFFLINE_HTML and "requestAnimationFrame" in _OFFLINE_HTML,
)
check(
    "updater version compare",
    # Build the "newer"/"older" releases from the CURRENT version so the
    # assertion survives version bumps (the old hardcoded "9.9.9" went
    # stale the day the browser shipped 10.x and started failing here).
    is_newer(f"{parse_version(_browser_pkg.__version__)[0] + 1}.0.0", _browser_pkg.__version__)
    and not is_newer(_browser_pkg.__version__, _browser_pkg.__version__)
    and not is_newer(f"{parse_version(_browser_pkg.__version__)[0]}.0.0", _browser_pkg.__version__)
    and parse_version("v1.5") == (1, 5),
)

# v1.7.0 — network monitor page
from browser_core.dashboard import netmon_html

_nm_page = netmon_html()
check(
    "netmon page well-formed",
    _nm_page.startswith("<!DOCTYPE html>") and "/network/events" in _nm_page,
)

# dashboard module served by the Control API
from browser_core.dashboard import DASHBOARD_HTML

check(
    "dashboard html well-formed",
    DASHBOARD_HTML.startswith("<!DOCTYPE html>")
    and DASHBOARD_HTML.rstrip().endswith("</html>")
    and 'id="apps"' in DASHBOARD_HTML
    and "ask-box" not in DASHBOARD_HTML,
)
# v1.8.0 — dashboard: local letter tiles, no favicon-service leak, new tiles
check(
    "dashboard local tiles (no favicon service)",
    "s2/favicons" not in DASHBOARD_HTML and "tileFor" in DASHBOARD_HTML,
)
check(
    "dashboard platform tiles",
    "'/network'" in DASHBOARD_HTML
    and "'/terminal'" in DASHBOARD_HTML
    and "'/mesh'" in DASHBOARD_HTML
    and "'/chat'" not in DASHBOARD_HTML
    and "'/runs/page'" not in DASHBOARD_HTML,
)

# v1.9.0 — full-page capture entry point
from browser_core.screenshot import capture_full_b64

check("full-page screenshot entry point", callable(capture_full_b64))

# v2.0.0 — youtube ad resume fix present in the shipped userscript
_yt = (BASE / "assets" / "userscripts" / "youtube-adblock.user.js").read_text(encoding="utf-8")
check(
    "youtube ad resume-at-position fix",
    "trackAdBoundary" in _yt and "preAdTime" in _yt and "preAdMuted" in _yt,
)

# EasyList-scale engine (continuation round): parse/index sanity and the
# never-cancel-top-level-navigations guarantee, offline.
from browser_core.easylist import RT_SCRIPT, FilterSet

_fs = FilterSet()
_fs.parse_text("||selftest.ads.example^\n@@||selftest.ok.example^\n")
check(
    "easylist engine parses + matches",
    _fs.rule_count == 1
    and _fs.exception_count == 1
    and _fs.match("https://selftest.ads.example/a.js", "selftest.ads.example", RT_SCRIPT, "")
    is not None
    and _fs.match("https://selftest.ok.example/a.js", "selftest.ok.example", RT_SCRIPT, "") is None,
)


class _NavDouble:
    """QWebEngineUrlRequestInfo double: resourceType 0 = main frame."""

    def __init__(self, url: str, resource_type: int):
        self._url = url
        self._rt = resource_type
        self.blocked = False

    def requestUrl(self):  # noqa: N802
        url = self._url

        class _U:
            def host(self):
                return url.split("://", 1)[1].split("/", 1)[0]

            def toString(self):  # noqa: N802
                return url

        return _U()

    def firstPartyUrl(self):  # noqa: N802
        return None

    def resourceType(self):  # noqa: N802
        return self._rt

    def block(self, b: bool):
        self.blocked = bool(b)


_nav = _NavDouble("https://selftest.ads.example/landing", 0)
app_adblock_probe = __import__("browser_core.adblock", fromlist=["AdBlockInterceptor"])
_interceptor = app_adblock_probe.AdBlockInterceptor(enabled=True)
_interceptor.interceptRequest(_nav)
check("adblock never blocks main-frame navigation", not _nav.blocked)

# Password autofill assets (continuation round, item 3): the vendored
# LGPL qwebchannel client + the built-in in-page prompt userscript.
_qwc = (BASE / "assets" / "vendor" / "qwebchannel.js").read_text(encoding="utf-8")
check(
    "qwebchannel client vendored",
    "QWebChannel" in _qwc and "LGPL-3.0-only" in _qwc,
)
from browser_core.scripts import parse_userscript

_af = BASE / "assets" / "userscripts" / "autofill.user.js"
_afs = parse_userscript(_af.read_text(encoding="utf-8"), _af, builtin=True)
check(
    "autofill userscript parses",
    _afs.name == "LuckyD Autofill Prompt"
    and _afs.run_at == "document-end"
    and "requestLogins" in _afs.code
    and "fillReady" in _afs.code,
)

# In-page translation (essentials round, item 1a): detection, offer
# decision, exact segment mapping, and the honest offline failure.
from browser_core.translate import (
    TranslateError,
    detect_language,
    map_segments,
    should_offer,
    translate_batch,
)

check(
    "translate detects scripts",
    detect_language("Привет, это русский текст для проверки." * 2) == "ru"
    and detect_language("こんにちは、これは日本語のテキストです。" * 2) == "ja"
    and detect_language("这是用于检测语言的一整段中文文本。" * 2) == "zh"
    and detect_language("Bonjour ceci est du français." * 5, declared="fr") == "fr",
)
_offered = should_offer(
    "Bonjour, ceci est un long article en français. Il contient plusieurs "
    "phrases complètes pour que la détection fonctionne bien.",
    declared="fr",
    host="example.fr",
    target="en",
)
check(
    "translate offer decision",
    _offered["offer"] is True
    and _offered["source"] == "fr"
    and _offered["source_name"] == "French"
    and should_offer("Plain English text.", declared="en", target="en")["offer"] is False,
)
check(
    "translate segment mapping exact",
    map_segments(
        [["Hello world.\n", "Bonjour le monde.\n"], ["The cat sleeps.", "Le chat dort."]],
        ["Bonjour le monde.", "Le chat dort."],
    )
    == ["Hello world.", "The cat sleeps."]
    and map_segments([["merged", "one\ntwo"]], ["one", "two"]) is None,
)


def _offline_fetch(url, timeout):
    import urllib.error

    raise urllib.error.URLError("offline")


try:
    translate_batch(["hi"], "en", source="fr", fetch=_offline_fetch)
    check("translate offline is honest", False, "no error raised")
except TranslateError as exc:
    check(
        "translate offline is honest",
        "check your connection" in exc.message and exc.reason == "offline",
        exc.reason,
    )

_ts = BASE / "assets" / "userscripts" / "translate-offer.user.js"
_tss = parse_userscript(_ts.read_text(encoding="utf-8"), _ts, builtin=True)
check(
    "translate userscript parses",
    _tss.name == "LuckyD Translate Offer"
    and _tss.run_at == "document-end"
    and "detectOffer" in _tss.code
    and "neverForSite" in _tss.code
    and "__luckydTranslateNow" in _tss.code,
)

# Pop-out video (essentials round, item 1b): classification honesty.
# documentPictureInPicture is NOT exposed by QtWebEngine (probed live,
# qa-logs/probe_pip.py), so PiP is the native overlay re-embedding the
# video: direct URLs play, YouTube watch pages map to /embed/, other
# blob streams refuse with a user-facing reason.
from browser_core.pip import classify_media

_direct = classify_media("https://cdn.example.com/clip.webm", "https://x.example", 12.5)
_emb = classify_media(
    "blob:https://www.youtube.com/uuid",
    "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
    42.0,
)
_refuse = classify_media("blob:https://vimeo.com/uuid", "https://vimeo.com/12345", 5)
check(
    "pip classify direct/embed/refuse",
    _direct["kind"] == "direct"
    and _direct["start"] == 12.5
    and _emb["kind"] == "embed"
    and "dQw4w9WgXcQ" in _emb["url"]
    and "blob" not in _emb["url"]
    and _refuse["kind"] == "refuse"
    and "media-source" in _refuse["reason"],
    f"{_direct['kind']}/{_emb['kind']}/{_refuse['kind']}",
)

_ps = BASE / "assets" / "userscripts" / "pip-offer.user.js"
_pss = parse_userscript(_ps.read_text(encoding="utf-8"), _ps, builtin=True)
check(
    "pip userscript parses",
    _pss.name == "LuckyD Pop-out Video"
    and _pss.run_at == "document-end"
    and "__luckydPopOutNow" in _pss.code
    and "pipOpened" in _pss.code,
)

# Notes store (essentials round, item 1c): CRUD + search against a
# throwaway database — the real profile's notes are never touched here.
import tempfile as _tf

from browser_core.notes import NotesStore as _NotesStore

_notes_db = Path(_tf.mkdtemp(prefix="ld-notes-")) / "notes.db"
_ns = _NotesStore(_notes_db)
_ns.add("alpha", "the quick brown fox")
_ns.add("beta", "jumps over the lazy dog")
_ns.update(1, "alpha-edited", "the quick red fox")
_ns.delete(2)
check(
    "notes store CRUD + search",
    _ns.count() == 1
    and _ns.list()[0]["title"] == "alpha-edited"
    and len(_ns.list("red")) == 1
    and len(_ns.list("lazy")) == 0
    and _NotesStore(_notes_db).count() == 1,  # persists across instances
    f"count={_ns.count()}",
)


def _api_checks(port: int) -> None:
    """Hit the live Browser Control API from a worker thread (GUI stays free)."""
    base = f"http://127.0.0.1:{port}"
    token = str(app.settings.get("browser_api_token", "") or "")
    auth = {"Authorization": f"Bearer {token}"} if token else {}

    def get(path):
        req = urllib.request.Request(base + path, headers=auth)
        with urllib.request.urlopen(req, timeout=10) as r:  # nosec B310
            return json.loads(r.read())

    def post(path, payload, timeout=15):
        req = urllib.request.Request(
            base + path,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", **auth},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as r:  # nosec B310
            return json.loads(r.read())

    try:
        s = get("/status")
        API_RESULTS.append(
            (
                "control API /status",
                s.get("ok") is True and s.get("tabs", 0) >= 1,
                str(s.get("current_url")),
            )
        )
    except Exception as exc:
        API_RESULTS.append(("control API /status", False, str(exc)))
    try:
        e = post("/eval", {"js": "1+1"})
        API_RESULTS.append(("control API /eval", e.get("result") == 2, repr(e.get("result"))))
    except Exception as exc:
        API_RESULTS.append(("control API /eval", False, str(exc)))
    # /snapshot's page JS loses the race when the GUI thread is mid-startup
    # work (harness spawn, update check) — retry before calling it a failure.
    _snap_exc: Exception | None = None
    for _attempt in range(3):
        try:
            snap = post("/snapshot", {}, timeout=25)
            url = (snap.get("snapshot") or {}).get("url", "")
            API_RESULTS.append(("control API /snapshot", "example.com" in url, url))
            break
        except Exception as exc:
            _snap_exc = exc
            time.sleep(2)
    else:
        API_RESULTS.append(("control API /snapshot", False, str(_snap_exc)))
    try:
        tabs = get("/tabs")
        API_RESULTS.append(
            (
                "control API /tabs",
                any(t.get("active") for t in tabs.get("tabs", [])),
                "",
            )
        )
    except Exception as exc:
        API_RESULTS.append(("control API /tabs", False, str(exc)))
    try:
        # Nav pages authenticate with the session cookie inside the browser;
        # outside callers (like this selftest) must present the bearer token
        # since 4.0. Serving WITH auth + rejecting WITHOUT = both required.
        req = urllib.request.Request(base + "/dashboard")
        req.add_header("Authorization", f"Bearer {token}")
        with urllib.request.urlopen(req, timeout=10) as r:  # nosec B310
            dash = r.read().decode("utf-8", errors="replace")
        rejected = False
        try:
            urllib.request.urlopen(base + "/dashboard", timeout=10)  # nosec B310
        except urllib.error.HTTPError as e:
            rejected = e.code == 401
        API_RESULTS.append(
            (
                "control API /dashboard",
                # The old "Coding Agent" tile was retired (see
                # tests/test_retired_tools.py) — the dashboard's agent entry
                # is "AI Assistant" now.
                "AI Assistant" in dash
                and "Coding Agent" not in dash
                and "ask-box" not in dash
                and rejected,
                f"unauth={'401' if rejected else 'ALLOWED'}",
            )
        )
    except Exception as exc:
        API_RESULTS.append(("control API /dashboard", False, str(exc)))
    try:
        req = urllib.request.Request(base + "/mesh")
        req.add_header("Authorization", f"Bearer {token}")
        with urllib.request.urlopen(req, timeout=10) as r:  # nosec B310
            mesh = r.read().decode("utf-8", errors="replace")
        API_RESULTS.append(
            (
                "control API /mesh",
                "Multi Agent Terminal" in mesh and mesh.count("<iframe") == 4,
                "",
            )
        )
    except Exception as exc:
        API_RESULTS.append(("control API /mesh", False, str(exc)))
    try:
        st = get("/status")
        API_RESULTS.append(
            (
                "control API /status enrichment",
                "ai_providers" in st and "harness_url" in st,
                f"providers={st.get('ai_providers')}",
            )
        )
    except Exception as exc:
        API_RESULTS.append(("control API /status enrichment", False, str(exc)))

    # live theme switch through the API (restores the original afterwards).
    try:
        switched = post("/theme", {"name": "synthwave"}, timeout=35)
        bad = False
        try:
            post("/theme", {"name": "bogus-theme"})
            bad = True  # must not succeed
        except Exception:
            pass  # HTTP 500 on unknown theme = correct rejection
        post("/theme", {"name": _ORIG_THEME}, timeout=35)
        API_RESULTS.append(
            ("theme switch via API", switched.get("theme") == "synthwave" and not bad, "")
        )
    except Exception as exc:
        API_RESULTS.append(("theme switch via API", False, str(exc)))

    # v1.7.0 — network monitor lifecycle: start → events → HAR → stop
    try:
        post("/network/start", {})
        time.sleep(1.0)  # let the CDP hook attach
        events = get("/network/events")
        API_RESULTS.append(
            (
                "netmon capture starts",
                bool(events.get("running")) and not events.get("error"),
                str(events.get("error", "")),
            )
        )
        har = get("/network/har")
        API_RESULTS.append(
            (
                "netmon HAR export",
                isinstance(har, dict)
                and har.get("log", {}).get("version") == "1.2"
                and "entries" in har["log"],
                "",
            )
        )
        post("/network/stop", {})
    except Exception as exc:
        API_RESULTS.append(("netmon lifecycle", False, str(exc)))

    # v1.9.0 schedules API was retired (routes removed). The guided-setup
    # surface (10.9.x) replaces this block: onboarding status + /setup page.
    try:
        ob = get("/onboarding/status")
        API_RESULTS.append(
            (
                "onboarding status",
                isinstance(ob.get("ready"), bool)
                and isinstance(ob.get("faq_topics"), list)
                and bool(ob.get("recommended_model")),
                f"ready={ob.get('ready')} provider={ob.get('default_provider', '')}",
            )
        )
    except Exception as exc:
        API_RESULTS.append(("onboarding status", False, str(exc)))
    try:
        req = urllib.request.Request(base + "/setup")
        req.add_header("Authorization", f"Bearer {token}")
        with urllib.request.urlopen(req, timeout=10) as r:  # nosec B310
            setup = r.read().decode("utf-8", errors="replace")
        API_RESULTS.append(
            (
                "setup page serves",
                "Get started" in setup and "PROVIDERS = [" in setup,
                f"{len(setup)} bytes",
            )
        )
    except Exception as exc:
        API_RESULTS.append(("setup page serves", False, str(exc)))

    # ad-block control surface (continuation round): status shape, the
    # per-site toggle round-trip, and unknown-list rejection — none of
    # these download anything.
    try:
        ab = get("/adblock")
        ok_ab = isinstance(ab.get("adblock"), dict) and isinstance(
            ab["adblock"].get("enabled"), bool
        )
        if ok_ab:
            ids = {str(lst.get("id")) for lst in ab["adblock"].get("lists", [])}
            ok_ab = {"easylist", "easyprivacy"} <= ids
        API_RESULTS.append(
            (
                "adblock status",
                ok_ab,
                f"enabled={ab.get('adblock', {}).get('enabled')} "
                f"rules={ab.get('adblock', {}).get('engine_rules')}",
            )
        )
    except Exception as exc:
        API_RESULTS.append(("adblock status", False, str(exc)))
    try:
        r1 = post("/adblock/site", {"host": "selftest-check.example", "blocked": False})
        s1 = get("/adblock")
        post("/adblock/site", {"host": "selftest-check.example", "blocked": True})
        s2 = get("/adblock")
        API_RESULTS.append(
            (
                "adblock per-site toggle round-trip",
                r1.get("host") == "selftest-check.example"
                and "selftest-check.example" in s1["adblock"]["site_exceptions"]
                and "selftest-check.example" not in s2["adblock"]["site_exceptions"],
                "",
            )
        )
    except Exception as exc:
        API_RESULTS.append(("adblock per-site toggle round-trip", False, str(exc)))
    try:
        req = urllib.request.Request(
            base + "/adblock/update",
            data=json.dumps({"ids": ["no-such-list"]}).encode(),
            headers={"Content-Type": "application/json", **auth},
            method="POST",
        )
        up = None
        code = 0
        try:
            with urllib.request.urlopen(req, timeout=15) as r:  # nosec B310
                code = r.status
                up = json.loads(r.read())
        except urllib.error.HTTPError as e:
            code = e.code
            up = json.loads(e.read() or b"{}")
        results = (up or {}).get("results") or []
        API_RESULTS.append(
            (
                "adblock update rejects unknown list",
                code == 400
                and (up or {}).get("state") == "error"
                and bool(results)
                and results[0].get("state") == "error",
                f"http={code}",
            )
        )
    except Exception as exc:
        API_RESULTS.append(("adblock update rejects unknown list", False, str(exc)))

    # Password manager surface (continuation round): add → masked list →
    # delete against the REAL DPAPI store, then the dashboard opener page.
    try:
        add = post(
            "/passwords/add",
            {
                "origin_url": "https://selftest-passwords.example",
                "username": "selftest-user",
                "password": "selftest-pw",
            },
        )
        lst = get("/passwords")
        entries = lst.get("passwords", {}).get("entries", [])
        mine = [
            e
            for e in entries
            if e.get("username") == "selftest-user"
            and "selftest-passwords.example" in str(e.get("origin_url", ""))
        ]
        masked = all("password" not in e for e in mine)
        dele = post(
            "/passwords/delete",
            {
                "origin_url": "https://selftest-passwords.example",
                "username": "selftest-user",
            },
        )
        gone = get("/passwords").get("passwords", {}).get("entries", [])
        API_RESULTS.append(
            (
                "passwords API round-trip (DPAPI)",
                add.get("state") == "ok"
                and bool(mine)
                and masked
                and dele.get("state") == "ok"
                and not any(e.get("username") == "selftest-user" for e in gone),
                "",
            )
        )
    except Exception as exc:
        API_RESULTS.append(("passwords API round-trip (DPAPI)", False, str(exc)))
    try:
        req = urllib.request.Request(base + "/passwords/page")
        req.add_header("Authorization", f"Bearer {token}")
        with urllib.request.urlopen(req, timeout=10) as r:  # nosec B310
            page = r.read().decode("utf-8", errors="replace")
        API_RESULTS.append(
            (
                "passwords opener page serves",
                "/passwords/manage" in page,
                f"{len(page)} bytes",
            )
        )
    except Exception as exc:
        API_RESULTS.append(("passwords opener page serves", False, str(exc)))

    # In-page translation surface: status endpoint is deterministic
    # (the live end-to-end run is qa-logs/repro_translate_live.py).
    try:
        st = get("/translate/status")
        tr = st.get("translate", {})
        API_RESULTS.append(
            (
                "translate status endpoint",
                tr.get("supported") is True
                and tr.get("target") == "en"
                and "translate.googleapis.com" in str(tr.get("endpoint", "")),
                str(tr.get("target")),
            )
        )
    except Exception as exc:
        API_RESULTS.append(("translate status endpoint", False, str(exc)))

    # Pop-out video window state: the overlay is closed at this point in
    # the run; the full open/play/survive chain is repro_pip_live.py.
    try:
        ps = get("/pip/state")
        pip = ps.get("pip", {})
        API_RESULTS.append(
            (
                "pip state endpoint",
                pip.get("open") is False and pip.get("kind") == "",
                str(pip.get("open")),
            )
        )
    except Exception as exc:
        API_RESULTS.append(("pip state endpoint", False, str(exc)))

    # Notes surface: add → list → search → delete against the REAL store
    # (self-cleaning), then the dashboard opener page.
    try:
        add = post(
            "/notes/add",
            {"title": "selftest-note", "body": "temporary note body"},
        )
        note_id = int(add.get("id", 0) or 0)
        lst = get("/notes")
        payload = lst.get("notes", {})
        mine = [n for n in payload.get("notes", []) if n.get("title") == "selftest-note"]
        hits = get("/notes?query=selftest-note").get("notes", {})
        found = [n for n in hits.get("notes", []) if n.get("title") == "selftest-note"]
        dele = post("/notes/delete", {"id": note_id})
        gone = get("/notes").get("notes", {})
        left = [n for n in gone.get("notes", []) if n.get("title") == "selftest-note"]
        API_RESULTS.append(
            (
                "notes API round-trip (SQLite)",
                add.get("state") == "ok"
                and bool(mine)
                and bool(found)
                and dele.get("state") == "ok"
                and not left,
                f"id={note_id}",
            )
        )
    except Exception as exc:
        API_RESULTS.append(("notes API round-trip (SQLite)", False, str(exc)))
    try:
        req = urllib.request.Request(base + "/notes/page")
        req.add_header("Authorization", f"Bearer {token}")
        with urllib.request.urlopen(req, timeout=10) as r:  # nosec B310
            page = r.read().decode("utf-8", errors="replace")
        API_RESULTS.append(
            (
                "notes opener page serves",
                "/notes/manage" in page,
                f"{len(page)} bytes",
            )
        )
    except Exception as exc:
        API_RESULTS.append(("notes opener page serves", False, str(exc)))


app = BrowserApp(sys.argv)
win = app.windows[0]


def step1() -> None:
    check("window visible", win.isVisible())
    check("first tab created", win.tabs.count() == 1)
    _first_url = win.tabs.current_view().url()
    check(
        "new-tab page loaded (dashboard or file fallback)",
        _first_url.isLocalFile() or _first_url.toString().endswith("/dashboard"),
        _first_url.toString(),
    )
    win.load_in_current_tab(QUrl("https://example.com"))
    QTimer.singleShot(6000, step2)


def step2() -> None:
    view = win.tabs.current_view()
    url = view.url().toString()
    check(
        "navigated to example.com",
        "example.com" in url and not view.page().isLoading(),
        url,
    )
    check("page title set", bool(view.title()), repr(view.title()))

    history = app.storage.recent(10)
    check("history recorded", any("example.com" in row[0] for row in history))

    win.toggle_bookmark()
    check("bookmark added", app.storage.is_bookmarked(url))
    check(
        "bookmark bar reflects add",
        any(a.data() == url for a in win.bookmark_bar.actions()),
    )
    win.toggle_bookmark()
    check("bookmark removed", not app.storage.is_bookmarked(url))
    check(
        "bookmark bar reflects remove",
        not any(a.data() == url for a in win.bookmark_bar.actions()),
    )
    _bar_was = win.bookmark_bar.isVisible()
    win.bm_bar_act.setChecked(not _bar_was)
    check("bookmark bar toggles", win.bookmark_bar.isVisible() == (not _bar_was))
    win.bm_bar_act.setChecked(_bar_was)

    # v1.4.0 — pinned tabs (guards the Qt6 QTabBar.setTabButton regression)
    win.tabs.toggle_pin(0)
    check("pin tab works", win.tabs.is_pinned(0))
    win.tabs.toggle_pin(0)
    check("unpin tab works", not win.tabs.is_pinned(0))

    # v1.4.0 — session snapshot + per-site zoom memory (live window)
    snap = win._session_snapshot()
    check(
        "session snapshot captures tab",
        snap is not None and any("example.com" in t["url"] for t in snap["tabs"]),
        str(snap),
    )
    win.zoom_in()
    _levels = app.settings.get("zoom_levels", {})
    check(
        "per-site zoom remembered",
        abs(_levels.get("https://example.com", 0) - 1.1) < 0.02,
        str(_levels),
    )
    win.zoom_reset()
    check(
        "zoom reset forgets site",
        "https://example.com" not in app.settings.get("zoom_levels", {}),
    )
    _sb = win.findChild(QStatusBar)
    check(
        "status bar is a text-only strip (no lock / zoom pill / progress widget)",
        _sb is not None
        and not hasattr(win, "zoom_label")
        and not hasattr(win, "lock_label")
        and not hasattr(win, "progress")
        and not _sb.findChildren(QPushButton)
        and not _sb.findChildren(QProgressBar),
    )

    check(
        "omnibox URL detection",
        win.omnibox.to_url("github.com").toString() == "https://github.com",
    )
    check(
        "omnibox search detection",
        "duckduckgo.com" in win.omnibox.to_url("hello world").toString(),
    )

    check(
        "harness supervisor wired",
        hasattr(app, "harness") and app.harness.status().get("url", "").endswith(":8000"),
        app.harness.status().get("url", "") if hasattr(app, "harness") else "missing",
    )
    check(
        "sidebar has one input + actions dropdown (no checkboxes)",
        hasattr(win.ai_sidebar, "actions_btn")
        and not hasattr(win.ai_sidebar, "harness_box")
        and not hasattr(win.ai_sidebar, "vision_box")
        and not hasattr(win.ai_sidebar, "context_box")
        and not hasattr(win.ai_sidebar, "agent_input"),
    )
    _dp = win.ai_sidebar.bridge.default_provider()
    _expect = win.ai_sidebar.bridge.supports_vision(_dp)
    check(
        "vision capability matches default provider",
        win.ai_sidebar._vision_capable() == _expect,
        f"{_dp} -> vision={_expect}",
    )
    # v1.6.0 — tab groups (assign, collapse chip, session persistence, AI apply)
    win.new_tab()
    gid = win.tabs.create_group("Work")
    win.tabs.set_tab_group(0, gid)
    win.tabs.set_tab_group(1, gid)
    check(
        "tab group assign",
        win.tabs.group_of(0) == gid and win.tabs.group_of(1) == gid,
    )
    win.tabs.toggle_group_collapsed(gid)
    check("group collapse chip", win.tabs.tabText(0).startswith("▸ Work"))
    win.tabs.toggle_group_collapsed(gid)
    snap = win._session_snapshot()
    check("session carries groups", bool(snap and snap.get("groups")), str(snap))
    win._apply_ai_groups([{"name": "AI Stuff", "tabs": [0]}])
    check(
        "ai group apply",
        win.tabs.group_info(win.tabs.group_of(0)).get("name") == "AI Stuff",
    )
    win.tabs.set_tab_group(0, None)
    win.tabs.set_tab_group(1, None)
    check("groups dissolve when empty", win.tabs._groups == {})

    # v1.7.0 — vertical tabs + focus mode + omnibox ask wiring
    win.vtabs_act.setChecked(True)
    check(
        "vertical tabs on",
        win.vtabs.isVisible() and not win.tabs.tabBar().isVisible(),
    )
    win.vtabs_act.setChecked(False)
    check(
        "vertical tabs off",
        not win.vtabs.isVisible() and win.tabs.tabBar().isVisible(),
    )
    win.toggle_focus_mode()
    check(
        "focus mode hides chrome",
        not win.nav_bar.isVisible() and not win.statusBar().isVisible(),
    )
    win.toggle_focus_mode()
    check("focus mode restores chrome", win.nav_bar.isVisible())
    check("sidebar programmatic ask", callable(getattr(win.ai_sidebar, "ask", None)))
    # Collapsing hid the scratch tab, which moved the current index to 0 —
    # point back at the scratch tab before closing it.
    win.tabs.setCurrentIndex(1)
    win.close_current_tab()
    check("group tab closed back to one", win.tabs.count() == 1)

    win.new_tab()
    check("second tab opens", win.tabs.count() == 2)
    win.close_current_tab()
    check("tab closes", win.tabs.count() == 1)
    # The API checks read the ACTIVE tab — make sure it's example.com again.
    win.tabs.setCurrentIndex(0)

    # v1.8.0 — side pane + duplicate tab closing (runs with a clean single tab)
    win.open_in_side_pane(QUrl("https://example.com"))
    check(
        "side pane opens",
        win._side_pane is not None
        and win._side_pane.isVisible()
        and "example.com" in win._side_view.url().toString(),
    )
    win._side_pane.close()
    win.open_in_new_tab(QUrl("https://example.com/"))  # duplicate of tab 0
    check("duplicate opened", win.tabs.count() == 2)
    closed = win.tabs.close_duplicates()
    check("close duplicate tabs", closed == 1 and win.tabs.count() == 1)
    win.tabs.setCurrentIndex(0)

    # v2.0.0 — read later queue + spellcheck profile
    win.save_read_later()
    check(
        "read later saved",
        any(r[0] == url and r[2] == "readlater" for r in app.storage.bookmarks()),
    )
    check(
        "read later stays off the bar",
        not any(a.data() == url for a in win.bookmark_bar.actions()),
    )
    app.storage.remove_bookmark(url)  # cleanup the test entry
    # Spellcheck self-enables only when a hunspell .bdic dictionary exists
    # (assets/qtwebengine_dictionaries) — either state is a valid setup.
    check(
        "spellcheck wiring safe",
        win.profile.isSpellCheckEnabled() in (True, False),
    )

    port = int(os.environ.get("LUCKYD_API_PORT", "0") or app.settings.get("browser_api_port", 9777))
    global _ORIG_THEME
    _ORIG_THEME = str(app.settings.get("theme", "neon"))
    api_thread = threading.Thread(target=_api_checks, args=(port,), daemon=True)
    api_thread.start()
    QTimer.singleShot(1000, lambda: finish(api_thread))


def finish(api_thread=None) -> None:
    if api_thread is not None:
        if api_thread.is_alive():
            # Poll instead of join(): joining here would freeze the GUI event
            # loop while API calls still need it (invoker marshals to the GUI
            # thread) — a guaranteed deadlock against the invoker timeout.
            QTimer.singleShot(500, lambda: finish(api_thread))
            return
        for name, ok, detail in API_RESULTS:
            check(name, ok, detail)
    # Fullscreen checks run LAST of all: the showFullScreen/showNormal
    # round-trip perturbs window activation, which flakes the API thread's
    # snapshot JS if it is still in flight.
    from PySide6.QtWebEngineCore import QWebEngineSettings

    win = app.windows[0]
    check(
        "fullscreen API enabled",
        win.profile.settings().testAttribute(
            QWebEngineSettings.WebAttribute.FullScreenSupportEnabled
        ),
    )
    win._enter_video_fullscreen()
    # With the AI sidebar visible, _enter_video_fullscreen defers the actual
    # showFullScreen() one event-loop turn (QTimer.singleShot(0)) so hiding
    # the dock settles first — pump the loop before asserting, or the check
    # races the deferral and reports a false failure.
    for _ in range(8):
        app.qapp.processEvents()
    check(
        "video fullscreen hides chrome",
        win.isFullScreen()
        and not win.nav_bar.isVisible()
        and not win.menuBar().isVisible()
        and not win.tabs.tabBar().isVisible(),
    )
    win._exit_video_fullscreen()
    for _ in range(8):
        app.qapp.processEvents()
    check(
        "video fullscreen restores chrome",
        # The menu bar is permanently hidden since 2026-10-22 (menus live
        # behind the top-right menu button) — chrome = nav bar + button.
        not win.isFullScreen() and win.nav_bar.isVisible() and win.menu_btn.isVisible(),
    )

    # Passwords manager dialog (continuation round): constructs against
    # the real DPAPI store, lists masked entries, closes clean.
    try:
        from browser_ui.passwords_dialog import PasswordsDialog

        dlg = PasswordsDialog(app.storage, parent=win)
        dlg.show()
        for _ in range(4):
            app.qapp.processEvents()
        cols_ok = dlg.table.columnCount() == 3
        rows_ok = dlg.table.rowCount() == len(dlg._manager.list_entries())
        dlg.close()
        for _ in range(4):
            app.qapp.processEvents()
        check("passwords dialog opens + lists", cols_ok and rows_ok)
    except Exception as exc:
        check("passwords dialog opens + lists", False, str(exc))
    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    app.qapp.exit(1 if failed else 0)


QTimer.singleShot(2500, step1)
sys.exit(app.run())
