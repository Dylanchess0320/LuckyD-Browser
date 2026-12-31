"""Browser Control API — localhost HTTP control of the LIVE browser.

This is what gives the LuckyD harness (luckyd-code.exe), the terminal agent,
and any local script full power over the real browser window: read pages,
drive tabs, click/type with the same element indexing the AI agent uses,
grab screenshots, or ask the page-aware AI directly.

Security model: binds to 127.0.0.1 ONLY (same trust model as the CDP port
9222 the app already exposes). Set the ``browser_api_token`` setting to
additionally require ``Authorization: Bearer <token>`` on every request.

Architecture: a stdlib ``ThreadingHTTPServer`` in a daemon thread owns the
sockets; every Qt/WebEngine call is marshaled onto the GUI thread through
``GuiInvoker`` (queued signal + threading.Event). The HTTP routing layer
(``make_handler``) is Qt-free and unit-testable with any backend object that
implements the small backend protocol used below.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import os
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse


def _export_env_to_os() -> None:
    """Push .env keys into os.environ so spawned tile services inherit them.

    The AI bridge loads .env into its own dict; child processes launched by
    the TileRegistry (e.g. a tile service that needs GOOGLE_API_KEY for image
    generation) only see real environment variables.
    Never overrides anything already set.
    """
    try:
        from browser_core.ai_bridge import _load_env

        for key, value in _load_env().items():
            if key.endswith(("_KEY", "_MODEL", "_HOST", "_PROVIDER", "_BASE_URL")):
                os.environ.setdefault(key, value)
    except Exception:
        pass  # env export is best-effort — never block server startup


_export_env_to_os()

from browser_core.agent import (
    _CLICK_JS,
    _DBLCLICK_JS,
    _DRAG_JS,
    _HIGHLIGHT_JS,
    _HOVER_JS,
    _PRESS_JS,
    _READ_VALUE_JS,
    _SELECT_JS,
    _SNAPSHOT_JS,
    _TYPE_JS,
    ActionUndoStack,
    _with_find,
    approval_request_for,
    parse_key_combo,
)
from browser_core.chat_page import chat_html
from browser_core.dashboard import dashboard_html, netmon_html
from browser_core.detached_runs import get_run_manager
from browser_core.extract import build_messages, parse_json_loose
from browser_core.hub_cards import CardStore, card_from_watch_change, cards_state
from browser_core.hub_memory import HandoffStore, handoff_state
from browser_core.hub_providers import (
    current_provider,
    pin_provider,
    provider_state,
)
from browser_core.luckyd_services import (
    STATUS_TIMEOUT,
    claw_cancel,
    claw_state,
    claw_submit,
    claw_task,
    claw_tasks,
    hub_chat,
    hub_state,
    puck_state,
)
from browser_core.netmon import NetMonitor, to_har
from browser_core.runs_page import runs_html
from browser_core.setup_page import setup_html
from browser_core.terminal_page import STATIC_DIR, mesh_html, terminal_html
from browser_core.terminal_server import mesh_doctor

API_NAME = "Browser Control API"
API_VERSION = "1.4.0"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 9777


def action_index(action: dict) -> int:
    """Element index for an indexed action.

    Index 0 is valid (the first tagged element) — only a missing or blank
    index maps to -1 ("none given"). The old ``int(x or -1)`` idiom treated
    0 as missing, so clicks/types on the first element of every snapshot
    were silently dropped.
    """
    raw = action.get("index", -1)
    if raw is None or raw == "":
        return -1
    return int(raw)


# Snapshot sizing — matches agent.JsDriver defaults.
_MAX_ELS = 80
_MAX_TEXT = 6000

# Polled after every action: a change means the page reacted (navigation or
# readyState flip), the same settle heuristic JsDriver uses.
_SETTLE_JS = "(location.href + '|' + document.readyState)"

_ROUTES = (
    ("GET  /help", "this route list"),
    ("GET  /dashboard", "live new-tab dashboard (HTML hub of the platform)"),
    ("GET  /mesh", "Multi Agent Terminal — four parallel terminal sessions in one workspace"),
    ("GET  /mesh/doctor", "per-backend Multi Agent Terminal health check + tier labels (JSON)"),
    ("GET  /chat", "LuckyD Chat - local controls + optional Hub chat/Claw tasks"),
    (
        "GET  /chat/state",
        "Chat status: reachability + last-seen for Hub and Claw, plus provider state (JSON)",
    ),
    (
        "POST /chat/provider",
        '{"provider": "…|auto"} — pin the chat provider (persisted, survives restart)',
    ),
    (
        "GET  /chat/handoff",
        "shared handoff log: latest note + count (JSON)",
    ),
    (
        "POST /chat/handoff",
        '{"source": "…", "text": "…"} — append a handoff note every surface can read',
    ),
    (
        "GET  /chat/cards",
        "proactive Hub cards: current (undismissed) growth-watch cards (JSON)",
    ),
    (
        "POST /chat/cards",
        '{"type": "github_stars|discord_members", "from": N, "to": N, '
        '"new_stargazers": […]} — ingest one growth-watch change as a card',
    ),
    (
        "POST /chat/cards/dismiss",
        '{"id": "…"} — dismiss a card so it stops rendering',
    ),
    ("POST /chat/send", '{"messages": [{"role", "content"}...]} — send to the Hub chat route'),
    ("GET  /chat/tasks", "Claw task list (JSON, proxied)"),
    (
        "POST /chat/task",
        '{"project": "…", "prompt": "…", "profile": "look|build"} — submit a Claw task',
    ),
    ("GET  /chat/task?id=", "one Claw task incl. its result receipt when finished (JSON)"),
    ("POST /chat/task/cancel", '{"id": "…"} — cancel a queued/running Claw task'),
    ("GET  /onboarding/status", "first-run Ollama & provider onboarding status + FAQ"),
    ("GET  /setup", "guided first-run page: one-click Ollama pull + paste-a-key (10.9.x)"),
    ("POST /onboarding/ollama-pull", '{"model": "llama3.2:3b"} — pull local Ollama model'),
    (
        "POST /onboarding/ollama-setup",
        '{"model": "llama3.2:3b"} — alias for /onboarding/ollama-pull',
    ),
    ("GET  /keys", "providers with a saved API key (masked) + the shared .env path"),
    (
        "POST /keys",
        '{"provider": "openrouter", "key": "…"} — save a key to the shared per-user .env '
        "(same store as LuckyD Code's /key)",
    ),
    ("GET  /terminal", "live LuckyD Code terminal in a tab (xterm.js + PTY)"),
    ("GET  /status", "browser state + harness/AI reachability"),
    ("GET  /tabs", "open tabs (index, url, title, active)"),
    ("POST /navigate", '{"url": "https://…", "new_tab": false}'),
    ("POST /tab/new", '{"url": "https://…" (optional)}'),
    ("POST /tab/activate", '{"index": N}'),
    ("POST /tab/close", '{"index": N} (refuses to close the last tab)'),
    (
        "POST /tab/action",
        '{"action": "pin|mute|duplicate|move|close_duplicates|reopen_closed|undo",'
        ' "index": N, "to_index": M}',
    ),
    ("GET  /tabs/undo", "reversible tab-bar operations recorded in this window"),
    ("POST /tabs/undo", "revert the most recent reversible tab-bar operation"),
    ("POST /snapshot", "URL, title, numbered interactive elements, visible text"),
    (
        "POST /act",
        '{"action": "click|dblclick|hover|drag|type|press|select|upload|scroll|'
        'navigate|back|undo|wait|open_tab|switch_tab|close_tab",'
        ' "index": N, "to_index": M, "text": "…", "url": "https://…"}',
    ),
    ("GET  /undo/stack", "reversible browser actions recorded in the active tab"),
    ("POST /undo", "revert the most recent reversible browser action"),
    ("GET  /screenshot?url=", "base64 JPEG of a tab (CDP; needs websockets)"),
    ("POST /eval", '{"js": "…"} — run JavaScript in the active tab'),
    ("POST /ask", '{"question": "…", "provider": "…" (optional)} — AI + page context'),
    (
        "POST /extract",
        '{"instruction": "…", "schema": {…} (optional), "provider": "…" (optional)}'
        " — structured JSON data from the page (AI)",
    ),
    ("POST /theme", '{"name": "neon|cyber|solar|arctic|synthwave"} — live theme switch'),
    (
        "GET  /adblock",
        "ad-blocker status: enabled, blocked count, installed lists, per-site exceptions (JSON)",
    ),
    (
        "POST /adblock/site",
        '{"host": "example.com", "blocked": false} — per-site toggle (persisted)',
    ),
    (
        "POST /adblock/update",
        '{"ids": ["easylist", "easyprivacy"]} (optional — defaults to all) '
        "— download/refresh EasyList-scale lists, then reload the engine",
    ),
    (
        "POST /adblock/list/remove",
        '{"id": "easylist"} — uninstall one downloaded list (built-ins stay)',
    ),
    (
        "GET  /passwords",
        "saved logins (site, username, saved-at — passwords NEVER included) (JSON)",
    ),
    (
        "POST /passwords/add",
        '{"origin_url": "https://…", "username": "…", "password": "…"} — save a login',
    ),
    (
        "POST /passwords/update",
        '{"origin_url": "…", "username": "…", "new_origin_url": "…" (opt), '
        '"new_username": "…" (opt), "new_password": "…" (opt)} — edit one login',
    ),
    (
        "POST /passwords/delete",
        '{"origin_url": "…", "username": "…"} — delete one login',
    ),
    (
        "POST /passwords/manage",
        "open the LuckyD Passwords manager dialog (list/add/edit/delete/fill)",
    ),
    (
        "POST /passwords/fill",
        '{"origin_url": "…", "username": "…"} — fill the matching login into the ACTIVE tab',
    ),
    ("GET  /passwords/page", "dashboard opener: opens the manager dialog"),
    (
        "GET  /translate/status",
        "in-page translation status: endpoint, target language, site exceptions (JSON)",
    ),
    (
        "POST /translate/page",
        "translate the ACTIVE tab's visible texts in place (the built-in pipeline)",
    ),
    (
        "GET  /pip/state",
        "pop-out video window state: open?, kind, url (JSON)",
    ),
    (
        "POST /pip/pop",
        'pop out the ACTIVE tab\'s video {"url": "…" (optional — defaults to the page\'s first video)}',
    ),
    (
        "GET  /notes",
        'local notes (id, title, preview, updated) — {"query": "…"} via ?query= (JSON)',
    ),
    ("POST /notes/add", '{"title": "…", "body": "…"} — create a note (local, no cloud)'),
    ("POST /notes/update", '{"id": N, "title": "…", "body": "…"} — edit one note'),
    ("POST /notes/delete", '{"id": N} — delete one note'),
    ("POST /notes/manage", "open the LuckyD Notes panel (create/edit/delete/search)"),
    ("GET  /notes/page", "dashboard opener: opens the notes panel"),
    (
        "GET  /runs",
        "detached agent runs (status, exit, timestamps — JSON) — survive tab close",
    ),
    (
        "POST /runs/submit",
        '{"prompt": "…", "name": "…" (opt), "max_turns": N (opt)} — start a detached run',
    ),
    (
        "GET  /runs/log",
        "?id=N&since=CHARS — incremental output of one run (JSON)",
    ),
    ("POST /runs/cancel", '{"id": N} — kill a running job (whole process tree)'),
    ("GET  /runs/page", "the Agent Runs page (submit + live output, survives tab close)"),
    ("GET  /network", "network monitor page (live request log of the active tab)"),
    ("GET  /network/events?since=N", "incremental request rows (JSON)"),
    ("GET  /network/har", "download the capture as HAR 1.2"),
    ("POST /network/start", '{"url": "…" (optional — defaults to the active tab)}'),
    ("POST /network/stop", "stop capturing"),
    ("POST /network/clear", "clear captured rows"),
    (
        "GET  /terminal-token",
        "terminal WebSocket token for the in-browser terminal (same-origin, authenticated)",
    ),
)


# Legacy HttpOnly cookie name from 4.0. The browser no longer seeds it
# (cookies are port-unscoped); the server still accepts it for older tabs and
# API compatibility. Current auth: origin-scoped Authorization header injected
# by the profile interceptor (see browser_core.loopback_auth).
CTL_COOKIE = "luckyd_ctl"


def _unauthorized_html() -> str:
    """Friendly 401 page for browser tabs that arrive without the session cookie."""
    return """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Unauthorized — LuckyD</title>
<style>body{background:#0f1622;color:#dbe4f0;font-family:Segoe UI,system-ui,sans-serif;
display:flex;align-items:center;justify-content:center;height:100vh;margin:0}
.card{max-width:460px;padding:32px;border:1px solid #2a3450;border-radius:12px;
background:#16202f;text-align:center}h1{color:#7c5cff;margin:0 0 12px}p{color:#9fb0c9}</style>
</head><body><div class="card"><h1>🔒 Unauthorized</h1>
<p>This LuckyD page needs the browser's session cookie. Open it from inside
LuckyD (dashboard, terminal, mesh…) instead of pasting the URL
elsewhere.</p></div></body></html>"""


def _passwords_opener_html() -> str:
    """Dashboard tile target: opens the manager dialog, then closes itself.

    Same-origin fetch carries the session cookie automatically (the
    bearer token never appears in served HTML — 4.0 rule).
    """
    return """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Passwords — LuckyD</title>
<style>body{background:#0f1622;color:#dbe4f0;font-family:Segoe UI,system-ui,sans-serif;
display:flex;align-items:center;justify-content:center;height:100vh;margin:0}
.card{max-width:420px;padding:28px;border:1px solid #2a3450;border-radius:12px;
background:#16202f;text-align:center}h1{color:#7c5cff;margin:0 0 10px}p{color:#9fb0c9}</style>
</head><body><div class="card"><h1>🔑 LuckyD Passwords</h1>
<p id="msg">Opening the password manager…</p></div>
<script>
fetch('/passwords/manage', {method:'POST', headers:{'Content-Type':'application/json'},
  body:'{}'}).then(r => {
  document.getElementById('msg').textContent = r.ok ? 'Opened. You can close this tab.'
    : 'Could not open the manager (' + r.status + ').';
}).catch(() => {
  document.getElementById('msg').textContent = 'Could not reach the manager.';
});
</script></body></html>"""


def _notes_opener_html() -> str:
    """Dashboard tile target: opens the notes panel, then closes itself."""
    return """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Notes — LuckyD</title>
<style>body{background:#0f1622;color:#dbe4f0;font-family:Segoe UI,system-ui,sans-serif;
display:flex;align-items:center;justify-content:center;height:100vh;margin:0}
.card{max-width:420px;padding:28px;border:1px solid #2a3450;border-radius:12px;
background:#16202f;text-align:center}h1{color:#7c5cff;margin:0 0 10px}p{color:#9fb0c9}</style>
</head><body><div class="card"><h1>📝 LuckyD Notes</h1>
<p id="msg">Opening your notes…</p></div>
<script>
fetch('/notes/manage', {method:'POST', headers:{'Content-Type':'application/json'},
  body:'{}'}).then(r => {
  document.getElementById('msg').textContent = r.ok ? 'Opened. You can close this tab.'
    : 'Could not open the notes panel (' + r.status + ').';
}).catch(() => {
  document.getElementById('msg').textContent = 'Could not reach the notes panel.';
});
</script></body></html>"""


# ── HTTP routing layer (Qt-free — unit-testable with a fake backend) ──────


def make_handler(
    backend: Any, token: str = "", harness: Any = None, settings: Any = None
) -> type[BaseHTTPRequestHandler]:
    """Build a BaseHTTPRequestHandler subclass bound to ``backend``.

    The backend must provide: status(), tabs(), navigate(), new_tab(),
    activate_tab(), close_tab(), snapshot(), act(), eval_js(), screenshot(),
    ask(). Each returns a JSON-serializable value or raises.

    ``harness`` is an optional HarnessSupervisor: it enriches /status with
    harness + AI details. ``settings`` (optional) lets the HTML surfaces
    render with the active theme so the dashboard matches the rest of the
    product.
    """

    class ControlHandler(BaseHTTPRequestHandler):
        server_version = "LuckyDBrowserControl/1.2"
        protocol_version = "HTTP/1.1"

        # ── helpers ───────────────────────────────────────────────────
        def _cookie_token(self) -> str:
            """Extract our session cookie value without logging it."""
            try:
                for part in self.headers.get("Cookie", "").split(";"):
                    name, _, value = part.partition("=")
                    if name.strip() == CTL_COOKIE:
                        return value.strip().strip('"')
            except Exception:
                pass
            return ""

        def _authorized(self) -> bool:
            # token is now always non-empty by the time it reaches here (see
            # BrowserControlServer.__init__ / browser_app.py) — this endpoint
            # can navigate tabs, run arbitrary JS via /eval, and read whatever
            # page is open, including logged-in sessions. An empty token used
            # to mean "trust localhost", but binding to 127.0.0.1 doesn't
            # protect this: any page loaded in the browser itself can reach
            # 127.0.0.1:9777 with a normal cross-origin fetch().
            if not token:
                return True  # only true if a caller explicitly disabled it
            if hmac.compare_digest(self.headers.get("Authorization", ""), f"Bearer {token}"):
                return True
            # In-browser tabs carry the HttpOnly session cookie the browser
            # set on its own profile (browser_app.install_local_auth_cookies).
            # Same-origin fetch() sends it automatically; JS can never read it.
            presented = self._cookie_token()
            return bool(presented) and hmac.compare_digest(presented, token)

        def _host_ok(self) -> bool:
            """DNS rebinding defense: Host must be loopback if present."""
            host = self.headers.get("Host", "")
            if not host:
                return True
            # Allow 127.0.0.1[:port], localhost[:port], ::1 (bracketed or not).
            h = host.strip().lower()
            if h.startswith("["):
                h = h.split("]", 1)[0] + "]"  # e.g. [::1]:9777
            elif h.count(":") == 1:
                h = h.split(":", 1)[0]  # host:port; bare ::1 has 2+ colons, keep whole
            return h in ("127.0.0.1", "localhost", "::1", "[::1]")

        def _origin_ok(self) -> bool:
            """Reject cross-origin browser fetches outright (defense in depth).

            A page loaded from any website can still fire the request even
            though 9777 is loopback-only — the browser itself is the client.
            Requests without an Origin header (scripts, curl, the harness)
            pass through to the token check above.
            """
            origin = self.headers.get("Origin")
            if not origin:
                return True
            host = self.headers.get("Host", "")
            return origin in (f"http://{host}", f"https://{host}")

        def _send(self, code: int, obj) -> None:
            body = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
            try:
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (ConnectionError, OSError):
                pass  # client (tab) went away mid-response — expected

        def _send_html(self, html_text: str, code: int = 200) -> None:
            body = html_text.encode("utf-8")
            try:
                self.send_response(code)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                # Defense in depth for served pages: no plugin objects, and
                # the page may not be framed by a foreign origin. Inline
                # scripts/styles stay allowed (the pages rely on them).
                self.send_header("Content-Security-Policy", "object-src 'none'; base-uri 'self'")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (ConnectionError, OSError):
                pass

        def _redirect(self, location: str) -> None:
            try:
                self.send_response(302)
                self.send_header("Location", location)
                self.send_header("Content-Length", "0")
                self.end_headers()
            except (ConnectionError, OSError):
                pass

        def _send_file(self, fs_path, mime: str) -> None:
            """Stream a vendored static asset (xterm.js & friends)."""
            try:
                body = fs_path.read_bytes()
            except OSError:
                return self._send(404, {"ok": False, "error": "asset not found"})
            try:
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(body)
            except (ConnectionError, OSError):
                pass

        def _send_download(self, text: str, filename: str, mime: str) -> None:
            """Send a file download (Content-Disposition attachment)."""
            body = text.encode("utf-8")
            try:
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (ConnectionError, OSError):
                pass

        def _terminal_asset(self, path: str) -> None:
            """Serve a vendored xterm asset, guarding against path traversal."""
            name = path.rsplit("/", 1)[-1]
            fs_path = (STATIC_DIR / name).resolve()
            if STATIC_DIR.resolve() not in fs_path.parents:
                return self._send(403, {"ok": False, "error": "forbidden"})
            mime = {
                ".js": "application/javascript; charset=utf-8",
                ".css": "text/css; charset=utf-8",
            }.get(fs_path.suffix.lower(), "application/octet-stream")
            return self._send_file(fs_path, mime)

        def _ok(self, **fields) -> None:
            self._send(200, {"ok": True, **fields})

        def _fail(self, code: int, exc: Exception) -> None:
            # The 500 body reaches the caller but leaves NO trace on disk —
            # a transient GUI-thread stall (invoker timeout, one-shot slot
            # exception) becomes invisible the moment the response is gone.
            # Append a timestamped line + traceback to the data-dir log so
            # QA runs and bug reports can diagnose after the fact.
            try:
                import traceback as _traceback

                from browser_core.settings import DATA_DIR

                DATA_DIR.mkdir(parents=True, exist_ok=True)
                with (DATA_DIR / "control-errors.log").open("a", encoding="utf-8") as fh:
                    fh.write(
                        f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {self.command} "
                        f"{urlparse(self.path).path} -> {code}: {exc!r}\n"
                    )
                    _traceback.print_exception(type(exc), exc, exc.__traceback__, file=fh)
            except Exception:
                pass  # diagnostics must never break the error response
            self._send(code, {"ok": False, "error": str(exc) or repr(exc)})

        _MAX_BODY = 1 << 20  # 1 MB — prevents OOM via Content-Length: 2GB

        def _body(self) -> dict:
            try:
                size = int(self.headers.get("Content-Length", 0) or 0)
            except ValueError:
                size = 0
            if size <= 0:
                return {}
            if size > self._MAX_BODY:
                # The body is left unread on purpose (draining a hostile
                # Content-Length would be worse) — the connection cannot
                # be reused, so close it after the route responds.
                self.close_connection = True
                return {}
            try:
                raw = self.rfile.read(size) or b"{}"
                if len(raw) > self._MAX_BODY:
                    return {}
                data = json.loads(raw)
                return data if isinstance(data, dict) else {}
            except Exception:
                return {}

        def handle_one_request(self):
            # A client vanishing mid-request (tab closed, cancelled fetch,
            # oversized body slammed shut by the _MAX_BODY guard) is routine
            # for a localhost control server — not traceback material.
            try:
                super().handle_one_request()
            except (ConnectionError, OSError):
                self.close_connection = True

        def log_message(self, *args):  # keep the app quiet
            pass

        # ── dispatch ──────────────────────────────────────────────────
        def _status(self) -> dict:
            """backend.status() + harness supervisor + AI provider details."""
            info = backend.status()
            if harness is not None:
                with contextlib.suppress(Exception):
                    st = harness.status()
                    info["harness"] = bool(st.get("up"))
                    info["harness_starting"] = bool(st.get("starting"))
                    info["harness_tools"] = st.get("tools")
                    info["harness_url"] = st.get("url")
                    if st.get("error"):
                        info["harness_error"] = str(st["error"])
            ai_info = getattr(backend, "ai_info", None)
            if callable(ai_info):
                with contextlib.suppress(Exception):
                    info.update(ai_info())
            return info

        # Routes reachable by direct browser navigation (new-tab URL, iframe
        # src, <script>/<link> tags) can never carry an Authorization header
        # — only same-origin fetch() calls from a page's own JS can. Since
        # 4.0 these pages authenticate with the HttpOnly session cookie the
        # browser sets on its own profile (see CTL_COOKIE above), so nav
        # paths require auth exactly like API paths. No bearer token is ever
        # injected into served HTML anymore.
        _NAV_PATHS = (
            "/",
            "/help",
            "/dashboard",
            "/mesh",
            "/chat",
            "/setup",
            "/terminal",
            "/network",
            "/passwords/page",
            "/notes/page",
            "/runs/page",
        )

        def do_GET(self):
            if not self._host_ok():
                return self._send(403, {"ok": False, "error": "forbidden host"})
            if not self._origin_ok():
                return self._send(403, {"ok": False, "error": "forbidden origin"})
            parsed = urlparse(self.path)
            path, query = parsed.path, parse_qs(parsed.query)
            is_nav = path in self._NAV_PATHS or path.startswith("/static/terminal/")
            if not self._authorized():
                # Browser tabs get a friendly page; API clients get JSON.
                if is_nav:
                    return self._send_html(_unauthorized_html(), 401)
                return self._send(401, {"ok": False, "error": "unauthorized"})
            try:
                if path in ("/", "/help"):
                    return self._ok(
                        name=API_NAME,
                        version=API_VERSION,
                        routes=[{"route": r, "about": a} for r, a in _ROUTES],
                    )
                if path == "/dashboard":
                    return self._send_html(dashboard_html(settings))
                if path == "/mesh":
                    return self._send_html(mesh_html())
                if path == "/chat":
                    return self._send_html(chat_html(settings))
                if path == "/setup":
                    return self._send_html(setup_html(settings))
                if path == "/chat/state":
                    # Status for the optional services. Probes use the short
                    # status timeout so the endpoint stays under ~1s even
                    # when a service black-holes; unconfigured services
                    # return immediately without a network call. The shape
                    # of the existing hub / claw / projects fields is
                    # unchanged for older clients.
                    hub = hub_state(settings, timeout=STATUS_TIMEOUT)
                    claw = claw_state(settings, timeout=STATUS_TIMEOUT)
                    puck = puck_state(settings, timeout=STATUS_TIMEOUT)
                    components = {
                        "browser": {"state": "ok", "last_seen": time.time()},
                        "hub": {
                            "state": hub.get("state"),
                            "last_seen": hub.get("last_seen"),
                        },
                        "claw": {
                            "state": claw.get("state"),
                            "last_seen": claw.get("last_seen"),
                        },
                        "puck": {
                            "state": puck.get("state"),
                            "last_seen": puck.get("last_seen"),
                        },
                    }
                    projects = list(claw.get("projects") or [])
                    if not projects and claw.get("state") == "ok":
                        # Older Claw builds don't publish the allowlist
                        # on /healthz — fall back to projects seen in the
                        # task history so the picker still works.
                        listed = claw_tasks(settings, timeout=STATUS_TIMEOUT)
                        if listed.get("state") == "ok":
                            projects = sorted(
                                {
                                    str(t.get("project"))
                                    for t in listed.get("tasks", [])
                                    if isinstance(t, dict) and t.get("project")
                                }
                            )
                    return self._ok(
                        hub=hub,
                        claw=claw,
                        puck=puck,
                        projects=projects,
                        components=components,
                        providers=provider_state(settings, backend),
                        handoff=handoff_state(),
                        cards=cards_state(),
                    )
                if path == "/chat/cards":
                    store = CardStore()
                    return self._ok(
                        cards=store.current(),
                        count=store.count(),
                    )
                if path == "/chat/handoff":
                    store = HandoffStore()
                    return self._ok(
                        latest=store.latest(),
                        count=store.count(),
                        entries=store.list(10),
                    )
                if path == "/chat/tasks":
                    return self._send(200, claw_tasks(settings))
                if path == "/chat/task":
                    job_id = (query.get("id") or [""])[0]
                    if not job_id:
                        return self._send(400, {"ok": False, "error": "id required"})
                    return self._send(200, claw_task(settings, job_id))
                if path == "/mesh/doctor":
                    rows = mesh_doctor()
                    return self._ok(
                        backends=rows,
                        ready_count=sum(1 for r in rows if r.get("ready")),
                        total_count=len(rows),
                    )
                if path == "/onboarding/status":
                    if hasattr(backend, "onboarding_status"):
                        status = backend.onboarding_status()
                    else:
                        from browser_core.ai_bridge import AIBridge

                        status = AIBridge().onboarding_status()
                    return self._ok(**status)
                if path == "/keys":
                    from core import credentials

                    return self._ok(
                        keys=credentials.configured(),
                        env_path=str(credentials.user_env_path()),
                    )
                if path == "/undo/stack":
                    stack = backend.undo_stack() if hasattr(backend, "undo_stack") else []
                    return self._ok(stack=stack)
                if path == "/tabs/undo":
                    stack = backend.tab_undo_stack() if hasattr(backend, "tab_undo_stack") else []
                    return self._ok(stack=stack)
                if path == "/terminal-token":
                    # Per-session terminal WS credential handed to the
                    # in-browser terminal page. _authorized() already ran, so
                    # only the intercepted same-origin page / bearer clients
                    # get here; external sites and other localhost origins do
                    # not. The token is never embedded in served HTML.
                    term_token = ""
                    if settings is not None:
                        with contextlib.suppress(Exception):
                            term_token = str(settings.get("terminal_token", "") or "")
                    return self._ok(token=term_token)
                if path == "/terminal":
                    shell = (query.get("shell") or ["agent"])[0]
                    # B604 false positive: `shell` is an allowlisted terminal profile name.
                    return self._send_html(terminal_html(settings, shell=shell))  # nosec B604
                if path.startswith("/static/terminal/"):
                    return self._terminal_asset(path)
                if path == "/status":
                    # Platform heartbeat: also revive any enabled+autostart
                    # tile services (rate-limited inside the registry).
                    from browser_core import tile_registry

                    tile_registry.ensure_autostart()
                    return self._ok(**self._status())
                if path == "/tabs":
                    return self._ok(tabs=backend.tabs())
                if path == "/screenshot":
                    url = (query.get("url") or [""])[0]
                    return self._ok(image_b64=backend.screenshot(url), mime="image/jpeg")
                if path == "/adblock":
                    if not hasattr(backend, "adblock_state"):
                        return self._send(
                            400, {"ok": False, "error": "adblock not supported by backend"}
                        )
                    return self._ok(adblock=backend.adblock_state())
                if path == "/passwords":
                    if not hasattr(backend, "passwords_state"):
                        return self._send(
                            400, {"ok": False, "error": "passwords not supported by backend"}
                        )
                    # Masked listing: the backend never includes passwords.
                    return self._ok(passwords=backend.passwords_state())
                if path == "/passwords/page":
                    # Dashboard opener: tiny page that POSTs /passwords/manage
                    # (same-origin, cookie-authed) and closes itself.
                    return self._send_html(_passwords_opener_html())
                if path == "/translate/status":
                    if not hasattr(backend, "translate_status"):
                        return self._send(
                            400, {"ok": False, "error": "translate not supported by backend"}
                        )
                    return self._ok(translate=backend.translate_status())
                if path == "/pip/state":
                    if not hasattr(backend, "pip_state"):
                        return self._send(
                            400, {"ok": False, "error": "pip not supported by backend"}
                        )
                    return self._ok(pip=backend.pip_state())
                if path == "/notes":
                    if not hasattr(backend, "notes_state"):
                        return self._send(
                            400, {"ok": False, "error": "notes not supported by backend"}
                        )
                    notes_query = (query.get("query") or [""])[0]
                    return self._ok(notes=backend.notes_state(notes_query))
                if path == "/notes/page":
                    # Dashboard opener: tiny page that POSTs /notes/manage
                    # (same-origin, cookie-authed) and closes itself.
                    return self._send_html(_notes_opener_html())
                if path == "/runs/page":
                    return self._send_html(runs_html())
                if path == "/runs":
                    if not hasattr(backend, "runs_state"):
                        return self._send(
                            400, {"ok": False, "error": "runs not supported by backend"}
                        )
                    return self._ok(runs=backend.runs_state())
                if path == "/runs/log":
                    if not hasattr(backend, "runs_log"):
                        return self._send(
                            400, {"ok": False, "error": "runs not supported by backend"}
                        )
                    run_id = (query.get("id") or [""])[0]
                    since = (query.get("since") or ["0"])[0]
                    try:
                        since_int = int(since)
                    except ValueError:
                        since_int = 0
                    result = backend.runs_log(run_id, since_int)
                    if result.get("state") != "ok":
                        return self._send(400, {"ok": False, **result})
                    return self._ok(**result)
                if path == "/network":
                    return self._send_html(netmon_html())
                if path == "/network/events":
                    try:
                        events_since = int((query.get("since") or ["0"])[0] or 0)
                    except ValueError:
                        events_since = 0
                    return self._ok(**backend.netmon_events(events_since))
                if path == "/network/har":
                    har = json.dumps(backend.netmon_har(), indent=1)
                    return self._send_download(har, "luckyd-capture.har", "application/json")
                return self._send(404, {"ok": False, "error": f"unknown route {path}"})
            except Exception as exc:
                return self._fail(500, exc)

        def do_POST(self):
            if not self._host_ok():
                return self._send(403, {"ok": False, "error": "forbidden host"})
            if not self._origin_ok():
                return self._send(403, {"ok": False, "error": "forbidden origin"})
            if not self._authorized():
                return self._send(401, {"ok": False, "error": "unauthorized"})
            path = urlparse(self.path).path
            body = self._body()
            try:
                if path == "/chat/send":
                    messages = body.get("messages")
                    if not isinstance(messages, list) or not messages:
                        return self._send(400, {"state": "error", "error": "messages required"})
                    return self._send(
                        200, hub_chat(settings, messages, provider=current_provider(settings))
                    )
                if path == "/chat/provider":
                    # One-tap provider switch: validate against the list
                    # /chat/state just reported, persist the pin, and hand
                    # the fresh provider state back so the page re-renders.
                    providers = provider_state(settings, backend)
                    result = pin_provider(
                        settings, body.get("provider"), providers.get("available")
                    )
                    if result.get("state") != "ok":
                        return self._send(400, result)
                    return self._send(
                        200, {"state": "ok", "providers": provider_state(settings, backend)}
                    )
                if path == "/chat/handoff":
                    result = HandoffStore().append(
                        str(body.get("source", "chat")), str(body.get("text", ""))
                    )
                    if result.get("state") != "ok":
                        return self._send(400, result)
                    return self._send(200, result)
                if path == "/chat/cards":
                    # Ingest one growth-watch change as a proactive card.
                    # The body is the check.py change shape:
                    # {"type": "github_stars"|"discord_members",
                    #  "from": N, "to": N, "new_stargazers": [...]}.
                    # Unknown kinds / malformed payloads are rejected and
                    # store nothing. No change = no POST = no card.
                    built = card_from_watch_change(body)
                    if built.get("state") != "ok":
                        return self._send(400, built)
                    result = CardStore().add(built["kind"], built["title"], built["detail"])
                    if result.get("state") != "ok":
                        return self._send(400, result)
                    return self._send(200, result)
                if path == "/chat/cards/dismiss":
                    result = CardStore().dismiss(str(body.get("id", "")))
                    if result.get("state") != "ok":
                        return self._send(400, result)
                    return self._send(200, result)
                if path == "/chat/task":
                    project = str(body.get("project", "")).strip()
                    prompt = str(body.get("prompt", "")).strip()
                    if not project or not prompt:
                        return self._send(
                            400, {"state": "error", "error": "project and prompt required"}
                        )
                    result = claw_submit(
                        settings, project, prompt, str(body.get("profile", "build"))
                    )
                    if result.get("state") != "ok":
                        return self._send(400, result)
                    return self._send(200, result)
                if path == "/chat/task/cancel":
                    job_id = str(body.get("id", "")).strip()
                    if not job_id:
                        return self._send(400, {"state": "error", "error": "id required"})
                    return self._send(200, claw_cancel(settings, job_id))
                if path == "/navigate":
                    url = str(body.get("url", "")).strip()
                    if not url:
                        return self._send(400, {"ok": False, "error": "url required"})
                    return self._ok(url=backend.navigate(url, bool(body.get("new_tab"))))
                if path == "/tab/new":
                    url_arg = str(body.get("url", "")).strip() or None
                    return self._ok(index=backend.new_tab(url_arg))
                if path == "/tab/activate":
                    # Missing index = the CURRENT tab, the same convention
                    # as /tab/close and /tab/action. The old default (0)
                    # silently focused the FIRST tab, so an index-less
                    # request aimed every later snapshot/act/eval call at
                    # the wrong page.
                    return self._ok(index=backend.activate_tab(int(body.get("index", -1))))
                if path == "/tab/close":
                    return self._ok(closed=backend.close_tab(int(body.get("index", -1))))
                if path == "/tab/action":
                    op = str(body.get("action", "")).strip()
                    if not op:
                        return self._send(400, {"ok": False, "error": "action required"})
                    if not hasattr(backend, "tab_action"):
                        return self._send(
                            400, {"ok": False, "error": "tab_action not supported by backend"}
                        )
                    res = backend.tab_action(body)
                    if not res.get("ok", True):
                        return self._send(400, res)
                    return self._ok(**res)
                if path == "/tabs/undo":
                    res = (
                        backend.undo_tab_action()
                        if hasattr(backend, "undo_tab_action")
                        else {"undone": False, "detail": "nothing to undo"}
                    )
                    return self._ok(**res)
                if path == "/snapshot":
                    return self._ok(snapshot=backend.snapshot())
                if path == "/act":
                    if not body.get("action"):
                        return self._send(400, {"ok": False, "error": "action required"})
                    return self._ok(result=backend.act(body))
                if path == "/undo":
                    res = (
                        backend.undo_last()
                        if hasattr(backend, "undo_last")
                        else {"undone": False, "detail": "nothing to undo"}
                    )
                    return self._ok(**res)
                if path in ("/onboarding/ollama-pull", "/onboarding/ollama-setup"):
                    from browser_core.ai_bridge import AIBridge

                    model = str(body.get("model", "llama3.2:3b") or "llama3.2:3b").strip()
                    res = AIBridge.start_ollama_pull(model)
                    if not res.get("started") and "invalid" in str(res.get("error", "")):
                        return self._send(400, {"ok": False, **res})
                    return self._ok(**res)
                if path == "/keys":
                    # Same store as LuckyD Code's /key: the shared per-user .env.
                    from core import credentials

                    key_provider = str(body.get("provider", "")).strip()
                    key_value = str(body.get("key", "")).strip()
                    if not key_provider or not key_value:
                        return self._send(400, {"ok": False, "error": "provider and key required"})
                    verify_key = body.get("verify", True)
                    res = credentials.set_api_key(key_provider, key_value, verify=bool(verify_key))
                    if not res.get("ok"):
                        return self._send(400, res)
                    return self._ok(**res)
                if path == "/eval":
                    js = str(body.get("js", ""))
                    if not js:
                        return self._send(400, {"ok": False, "error": "js required"})
                    return self._ok(result=backend.eval_js(js))
                if path == "/ask":
                    question = str(body.get("question", "")).strip()
                    if not question:
                        return self._send(400, {"ok": False, "error": "question required"})
                    provider = str(body.get("provider", "")).strip() or None
                    # Optional page mode: true/false forces page context;
                    # omitted = auto (page text only for page questions).
                    use_page = body.get("use_page")
                    if not isinstance(use_page, bool):
                        use_page = None
                    try:
                        answer = backend.ask(question, provider, use_page)
                    except TypeError:
                        # Older/custom backends with the 2-arg ask().
                        answer = backend.ask(question, provider)
                    return self._ok(answer=answer)
                if path == "/extract":
                    instruction = str(body.get("instruction", "")).strip()
                    if not instruction:
                        return self._send(400, {"ok": False, "error": "instruction required"})
                    schema = body.get("schema") if isinstance(body.get("schema"), dict) else None
                    provider = str(body.get("provider", "")).strip() or None
                    return self._ok(data=backend.extract(instruction, schema, provider))
                if path == "/theme":
                    name = str(body.get("name", "")).strip()
                    if not name:
                        return self._send(400, {"ok": False, "error": "name required"})
                    return self._ok(theme=backend.set_theme(name))
                if path == "/adblock/site":
                    if not hasattr(backend, "adblock_set_site"):
                        return self._send(
                            400, {"ok": False, "error": "adblock not supported by backend"}
                        )
                    host = str(body.get("host", "")).strip()
                    if not host:
                        return self._send(400, {"ok": False, "error": "host required"})
                    if "blocked" not in body:
                        return self._send(400, {"ok": False, "error": "blocked required"})
                    result = backend.adblock_set_site(host, bool(body.get("blocked")))
                    if result.get("state") != "ok":
                        return self._send(400, {"ok": False, **result})
                    return self._ok(**result)
                if path == "/adblock/update":
                    if not hasattr(backend, "adblock_update"):
                        return self._send(
                            400, {"ok": False, "error": "adblock not supported by backend"}
                        )
                    raw_ids = body.get("ids")
                    ids = None
                    if isinstance(raw_ids, list) and raw_ids:
                        ids = [str(x) for x in raw_ids]
                    # Download runs on this HTTP worker thread; the
                    # list fetch is HTTPS-only + timeboxed so a hung CDN
                    # can only fail one request, never the browser.
                    result = backend.adblock_update(ids)
                    code = 200
                    if result.get("state") == "error":
                        results = result.get("results") or []
                        # Asking for garbage ids is a client error; a
                        # failed download of a known id is server-side.
                        client_error = bool(results) and all(
                            r.get("state") == "error"
                            and "unknown list id" in str(r.get("error", ""))
                            for r in results
                        )
                        code = 400 if client_error else 500
                    return self._send(code, result)
                if path == "/adblock/list/remove":
                    if not hasattr(backend, "adblock_remove_list"):
                        return self._send(
                            400, {"ok": False, "error": "adblock not supported by backend"}
                        )
                    list_id = str(body.get("id", "")).strip()
                    if not list_id:
                        return self._send(400, {"ok": False, "error": "id required"})
                    result = backend.adblock_remove_list(list_id)
                    if result.get("state") != "ok":
                        return self._send(400, {"ok": False, **result})
                    return self._ok(**result)
                if path == "/passwords/add":
                    if not hasattr(backend, "passwords_add"):
                        return self._send(
                            400, {"ok": False, "error": "passwords not supported by backend"}
                        )
                    origin_url = str(body.get("origin_url", "")).strip()
                    username = str(body.get("username", "")).strip()
                    password = str(body.get("password", ""))
                    if not origin_url or not username or not password.strip():
                        return self._send(
                            400,
                            {"ok": False, "error": "origin_url, username and password required"},
                        )
                    result = backend.passwords_add(origin_url, username, password)
                    if result.get("state") != "ok":
                        return self._send(400, {"ok": False, **result})
                    return self._ok(**result)
                if path == "/passwords/update":
                    if not hasattr(backend, "passwords_update"):
                        return self._send(
                            400, {"ok": False, "error": "passwords not supported by backend"}
                        )
                    origin_url = str(body.get("origin_url", "")).strip()
                    username = str(body.get("username", "")).strip()
                    if not origin_url or not username:
                        return self._send(
                            400, {"ok": False, "error": "origin_url and username required"}
                        )
                    result = backend.passwords_update(
                        origin_url,
                        username,
                        str(body.get("new_origin_url", "")),
                        str(body.get("new_username", "")),
                        str(body.get("new_password", "")),
                    )
                    if result.get("state") != "ok":
                        return self._send(400, {"ok": False, **result})
                    return self._ok(**result)
                if path == "/passwords/delete":
                    if not hasattr(backend, "passwords_delete"):
                        return self._send(
                            400, {"ok": False, "error": "passwords not supported by backend"}
                        )
                    origin_url = str(body.get("origin_url", "")).strip()
                    username = str(body.get("username", "")).strip()
                    if not origin_url or not username:
                        return self._send(
                            400, {"ok": False, "error": "origin_url and username required"}
                        )
                    result = backend.passwords_delete(origin_url, username)
                    if result.get("state") != "ok":
                        return self._send(400, {"ok": False, **result})
                    return self._ok(**result)
                if path == "/passwords/manage":
                    if not hasattr(backend, "passwords_manage"):
                        return self._send(
                            400, {"ok": False, "error": "passwords not supported by backend"}
                        )
                    return self._ok(opened=bool(backend.passwords_manage()))
                if path == "/passwords/fill":
                    if not hasattr(backend, "passwords_fill"):
                        return self._send(
                            400, {"ok": False, "error": "passwords not supported by backend"}
                        )
                    origin_url = str(body.get("origin_url", "")).strip()
                    username = str(body.get("username", "")).strip()
                    if not origin_url or not username:
                        return self._send(
                            400, {"ok": False, "error": "origin_url and username required"}
                        )
                    result = backend.passwords_fill(origin_url, username)
                    if result.get("state") != "ok":
                        return self._send(400, {"ok": False, **result})
                    return self._ok(**result)
                if path == "/translate/page":
                    if not hasattr(backend, "translate_page"):
                        return self._send(
                            400, {"ok": False, "error": "translate not supported by backend"}
                        )
                    result = backend.translate_page()
                    if result.get("state") != "ok":
                        return self._send(400, {"ok": False, **result})
                    return self._ok(**result)
                if path == "/pip/pop":
                    if not hasattr(backend, "pip_pop"):
                        return self._send(
                            400, {"ok": False, "error": "pip not supported by backend"}
                        )
                    result = backend.pip_pop(str(body.get("url", "") or ""))
                    if result.get("state") != "ok":
                        return self._send(400, {"ok": False, **result})
                    return self._ok(**result)
                if path == "/notes/add":
                    if not hasattr(backend, "notes_add"):
                        return self._send(
                            400, {"ok": False, "error": "notes not supported by backend"}
                        )
                    result = backend.notes_add(
                        str(body.get("title", "") or ""),
                        str(body.get("body", "") or ""),
                    )
                    if result.get("state") != "ok":
                        return self._send(400, {"ok": False, **result})
                    return self._ok(**result)
                if path == "/notes/update":
                    if not hasattr(backend, "notes_update"):
                        return self._send(
                            400, {"ok": False, "error": "notes not supported by backend"}
                        )
                    result = backend.notes_update(
                        body.get("id"),
                        str(body.get("title", "") or ""),
                        str(body.get("body", "") or ""),
                    )
                    if result.get("state") != "ok":
                        return self._send(400, {"ok": False, **result})
                    return self._ok(**result)
                if path == "/notes/delete":
                    if not hasattr(backend, "notes_delete"):
                        return self._send(
                            400, {"ok": False, "error": "notes not supported by backend"}
                        )
                    result = backend.notes_delete(body.get("id"))
                    if result.get("state") != "ok":
                        return self._send(400, {"ok": False, **result})
                    return self._ok(**result)
                if path == "/notes/manage":
                    if not hasattr(backend, "notes_manage"):
                        return self._send(
                            400, {"ok": False, "error": "notes not supported by backend"}
                        )
                    return self._ok(opened=bool(backend.notes_manage()))
                if path == "/runs/submit":
                    if not hasattr(backend, "runs_submit"):
                        return self._send(
                            400, {"ok": False, "error": "runs not supported by backend"}
                        )
                    prompt = str(body.get("prompt", "") or "")
                    name = str(body.get("name", "") or "")
                    try:
                        max_turns = int(body.get("max_turns", 8) or 8)
                    except (TypeError, ValueError):
                        max_turns = 8
                    result = backend.runs_submit(prompt, name, max_turns)
                    if result.get("state") != "ok":
                        return self._send(400, {"ok": False, **result})
                    return self._ok(**result)
                if path == "/runs/cancel":
                    if not hasattr(backend, "runs_cancel"):
                        return self._send(
                            400, {"ok": False, "error": "runs not supported by backend"}
                        )
                    result = backend.runs_cancel(str(body.get("id", "") or ""))
                    if result.get("state") != "ok":
                        return self._send(400, {"ok": False, **result})
                    return self._ok(**result)
                if path == "/network/start":
                    return self._ok(**backend.netmon_start(str(body.get("url", "") or "")))
                if path == "/network/stop":
                    return self._ok(**backend.netmon_stop())
                if path == "/network/clear":
                    return self._ok(**backend.netmon_clear())
                return self._send(404, {"ok": False, "error": f"unknown route {path}"})
            except Exception as exc:
                return self._fail(500, exc)

    return ControlHandler


class _QuietHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer that doesn't print tracebacks for dead clients.

    Closing/navigating a dashboard tab mid-poll aborts the socket — that's
    normal browsing, not a server bug.
    """

    def handle_error(self, request, client_address) -> None:
        import sys

        exc_type = sys.exc_info()[0]
        if exc_type is not None and issubclass(exc_type, (ConnectionError, OSError)):
            return
        super().handle_error(request, client_address)


class BrowserControlServer:
    """Threaded localhost HTTP server wrapping a backend.

    Construct it (binds the port), then ``start()`` / ``stop()`` from any
    thread. Serving runs in a daemon thread, so the Qt event loop is never
    blocked by HTTP clients.
    """

    def __init__(
        self,
        backend,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        token: str = "",
        harness=None,
        settings=None,
    ):
        # Fail-closed by default: even if a caller forgets to pass a token,
        # the control server must never expose arbitrary tab/JS control
        # unauthenticated on loopback. Direct make_handler(..., token="")
        # stays available for unit tests that explicitly opt out.
        self._token = token or secrets.token_urlsafe(32)
        self._httpd = _QuietHTTPServer(
            (host, port), make_handler(backend, self._token, harness, settings)
        )
        self._httpd.daemon_threads = True
        # Resolve the real bound address (matters when port=0 → OS-assigned).
        raw_host, self.port = self._httpd.server_address[:2]
        self.host = (
            raw_host.decode("utf-8", errors="replace")
            if isinstance(raw_host, bytes)
            else str(raw_host)
        )
        self.base_url = f"http://{self.host}:{self.port}"
        self.token = self._token  # exposed so the app can seed the session cookie
        self._thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.running:
            return
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            name="browser-control-api",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        if self._thread is None:
            return
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread = None


# ── Qt backend (drives the real BrowserApp on the GUI thread) ─────────────

try:  # PySide6 is a hard requirement of the app; guarded for headless tests
    from PySide6.QtCore import QObject, Signal

    _HAVE_QT = True
except ImportError:  # pragma: no cover
    _HAVE_QT = False

_ASK_SYSTEM = (
    "You answer questions about a web page the user has open. Ground every "
    "answer in the provided page excerpt; say plainly when the answer is not "
    "on the page. Be concise."
)

# Ask Lucky (dashboard) is a general assistant first (10.7.6). It used to
# snapshot whatever tab was active — on the homepage that is the new-tab
# page itself — and force every answer through the page-QA prompt, so
# general questions got a homepage reading instead of an answer. Page
# context is now attached only for page-referential questions (or when
# the caller explicitly asks for it).
_ASK_GENERAL_SYSTEM = (
    "You are Lucky, a helpful AI assistant inside the LuckyD browser. "
    "Answer the user's question directly and concisely. Use Markdown "
    "when it helps (short bullets, fenced code blocks for code). If you "
    "do not know something, say so plainly instead of guessing."
)

_PAGE_REF_PHRASES = (
    "this page",
    "this site",
    "this website",
    "this article",
    "this tab",
    "the page",
    "the article",
    "summarize",
    "summarise",
    "summary of",
    "what does it say",
    "what is this about",
    "on screen",
    "current page",
    "open page",
    "read this",
    "translate this",
)


def _ask_needs_page(question: str) -> bool:
    """True when a question is about the open page and needs its text."""
    q = f" {(question or '').lower()} "
    return any(phrase in q for phrase in _PAGE_REF_PHRASES)


def _on_gui_thread() -> bool:
    """True when the caller already runs on Qt's GUI thread.

    Headless-safe: any import failure (or no QApplication yet) is False.
    Lives outside the _HAVE_QT gate so callers can probe cheaply.
    """
    try:
        from PySide6.QtCore import QThread
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
        if app is None:
            return False
        return QThread.currentThread() == app.thread()
    except Exception:
        return False


if _HAVE_QT:

    class GuiInvoker(QObject):
        """Runs callables on the GUI thread; HTTP workers block for the result.

        GUI-thread callers run inline: nested QEventLoops inside the
        closures still pump, so this is correct where blocking on our own
        signal would deadlock (a 20s UI freeze per call).
        """

        invoke = Signal(object)

        def __init__(self):
            super().__init__()
            self.invoke.connect(self._execute)

        def _execute(self, payload) -> None:
            fn, box, done = payload
            try:
                box["result"] = fn()
            except Exception as exc:  # surfaced to the calling worker thread
                box["error"] = exc
            finally:
                done.set()

        def run(self, fn, timeout: float = 20.0):
            if _on_gui_thread():
                return fn()
            box: dict = {}
            done = threading.Event()
            self.invoke.emit((fn, box, done))
            if not done.wait(timeout):
                raise TimeoutError("GUI thread did not respond in time")
            if "error" in box:
                raise box["error"]
            return box.get("result")


class QtBrowserBackend:
    """Backend implementation driving the real ``BrowserApp`` windows.

    Every method is safe to call from HTTP worker threads: Qt work is
    marshaled through :class:`GuiInvoker`, and page JS additionally spins a
    short-lived ``QEventLoop`` on the GUI thread so the runJavaScript
    callback can fire (blocking the GUI thread with threading.Event there
    would deadlock).
    """

    def __init__(self, app, approve_action=None):
        if not _HAVE_QT:
            raise RuntimeError("PySide6 is required for QtBrowserBackend")
        self._app = app
        self._invoker = GuiInvoker()
        self._ai = None  # lazy AIBridge for /ask and /extract
        self._netmon: NetMonitor | None = None  # lazy network capture
        self._undo_stack = ActionUndoStack()
        # Consequential-action approver (Task 2): shared classifier with
        # the built-in agent. None = no approver wired -> consequential
        # /act actions are denied (fail closed). Wired by BrowserApp to
        # the active window's sidebar approval dialog.
        self._approve_action = approve_action
        self._last_snapshot: dict = {}

    # ── GUI-thread helpers ────────────────────────────────────────────
    def _window(self):
        target = self._app.qapp.activeWindow()
        wins = self._app.windows
        if target not in wins:
            target = wins[-1] if wins else None
        if target is None:
            raise RuntimeError("no browser window open")
        return target

    def _view(self):
        view = self._window().tabs.current_view()
        if view is None:
            raise RuntimeError("no active tab")
        return view

    def run_js(self, js: str, timeout: float = 10.0):
        """Evaluate JS in the active tab's page and return the value."""

        def _do():
            from PySide6.QtCore import QEventLoop, QTimer

            view = self._view()
            box: dict = {}
            loop = QEventLoop()

            def _on_res(res: Any) -> None:
                box["r"] = res
                loop.quit()

            view.page().runJavaScript(js, _on_res)
            QTimer.singleShot(int(timeout * 1000), loop.quit)
            loop.exec()
            if "r" not in box:
                raise TimeoutError("page JavaScript timed out")
            return box["r"]

        return self._invoker.run(_do, timeout + 5.0)

    def _wait_settled(self, prev, timeout: float = 4.0) -> None:
        """Return once URL|readyState changes (JsDriver's settle heuristic)."""
        deadline = time.monotonic() + timeout
        time.sleep(0.15)
        while time.monotonic() < deadline:
            try:
                state = self.run_js(_SETTLE_JS, timeout=3.0)
            except Exception:
                state = None
            if state is not None and state != prev:
                time.sleep(0.4)  # let the fresh page render a beat
                return
            time.sleep(0.25)

    # ── routes ────────────────────────────────────────────────────────
    def status(self) -> dict:
        def _do():
            win = self._window()
            view = win.tabs.current_view()
            return {
                "tabs": win.tabs.count(),
                "current_url": win.tabs.view_url(view) if view else "",
            }

        info = self._invoker.run(_do)
        info.update(
            name=API_NAME,
            version=API_VERSION,
            cdp=os.environ.get("QTWEBENGINE_REMOTE_DEBUGGING", "") or "disabled",
        )
        with contextlib.suppress(Exception):
            info["ads_blocked"] = int(self._app.adblock.blocked_count)
        with contextlib.suppress(Exception):
            # Engine codec capability (offscreen probe at startup) — lets
            # dashboards/agents explain H.264-only video failures instead
            # of misreporting them as site bugs.
            from browser_core.codecs import CODEC_EXPLAINER, codecs_missing

            support = getattr(self._app, "codec_support", None)
            if isinstance(support, dict) and support.get("probed"):
                info["codecs"] = dict(support)
                if codecs_missing(support):
                    info["codecs"]["note"] = CODEC_EXPLAINER
        try:  # harness reachability — network stays off the GUI thread
            import httpx

            r = httpx.get("http://127.0.0.1:8000/health", timeout=1.5)
            info["harness"] = r.status_code == 200
        except Exception:
            info["harness"] = False
        return info

    def ai_info(self) -> dict:
        """Configured AI providers + default — powers the dashboard's AI pill."""
        if self._ai is None:
            from browser_core.ai_bridge import AIBridge

            self._ai = AIBridge()
        try:
            usable = getattr(self._ai, "usable_providers", None)
            providers = usable() if callable(usable) else self._ai.providers()
            return {
                "ai_providers": providers,
                "ai_default": self._ai.default_provider(),
                "ai_local_status": self._ai.local_status(),
            }
        except Exception:
            return {"ai_providers": [], "ai_default": None, "ai_local_status": {}}

    def onboarding_status(self) -> dict:
        """First-run onboarding status for /onboarding/status."""
        if self._ai is None:
            from browser_core.ai_bridge import AIBridge

            self._ai = AIBridge()
        return self._ai.onboarding_status()

    def undo_stack(self) -> list[dict]:
        """Return reversible action history for /undo/stack."""
        return self._undo_stack.list_entries()

    # ── ad-block control (/adblock/*) ─────────────────────────────────

    def adblock_state(self) -> dict:
        """Status for GET /adblock — pure reads, safe off the GUI thread."""
        from browser_core.filter_lists import list_state

        app = self._app
        return {
            "enabled": bool(app.adblock.is_enabled()),
            "ads_blocked": int(app.adblock.blocked_count),
            "site_exceptions": app.adblock.site_exceptions(),
            "lists": list_state(),
            "engine_rules": int(app.adblock._filters.rule_count),
        }

    def adblock_set_site(self, host: str, blocked: bool) -> dict:
        """Per-site toggle for POST /adblock/site (settings + live apply)."""
        return self._app.set_adblock_site_exception(host, blocked)

    def adblock_update(self, ids: list[str] | None = None) -> dict:
        """Download/refresh EasyList-scale lists, then hot-reload the engine."""
        from browser_core.filter_lists import update_lists

        result = update_lists(ids)
        # Hot-reload whatever is now installed (GUI-thread-safe: the
        # interceptor's reload() is pure data structures, no Qt calls).
        with contextlib.suppress(Exception):
            self._app.adblock.reload()
        return result

    def adblock_remove_list(self, list_id: str) -> dict:
        """Uninstall a downloaded list and hot-reload the engine."""
        from browser_core.filter_lists import remove_list

        result = remove_list(list_id)
        with contextlib.suppress(Exception):
            self._app.adblock.reload()
        return result

    # ── password manager (/passwords/*) ──────────────────────────────

    def _password_manager(self):
        """The app's PasswordManager (DPAPI-backed logins)."""
        return getattr(self._app, "passwords", None)

    def passwords_state(self) -> dict:
        """Masked listing for GET /passwords — never contains passwords."""
        manager = self._password_manager()
        if manager is None:
            return {"entries": [], "supported": False}
        return {"entries": manager.list_entries(), "supported": True}

    def passwords_add(self, origin_url: str, username: str, password: str) -> dict:
        manager = self._password_manager()
        if manager is None:
            return {"state": "error", "error": "password manager unavailable"}
        return manager.add(origin_url, username, password)

    def passwords_update(
        self,
        origin_url: str,
        username: str,
        new_origin_url: str,
        new_username: str,
        new_password: str,
    ) -> dict:
        manager = self._password_manager()
        if manager is None:
            return {"state": "error", "error": "password manager unavailable"}
        return manager.update(origin_url, username, new_origin_url, new_username, new_password)

    def passwords_delete(self, origin_url: str, username: str) -> dict:
        manager = self._password_manager()
        if manager is None:
            return {"state": "error", "error": "password manager unavailable"}
        return manager.delete(origin_url, username)

    def passwords_manage(self) -> bool:
        """Open the manager dialog on the GUI thread."""

        def _do():
            return bool(self._app.open_passwords_dialog())

        return bool(self._invoker.run(_do))

    # ── notes (/notes/*) ─────────────────────────────────────────────

    def _notes_store(self):
        return getattr(self._app, "notes", None)

    def notes_state(self, query: str = "") -> dict:
        store = self._notes_store()
        if store is None:
            return {"notes": [], "count": 0, "supported": False}
        return {
            "notes": store.list(query),
            "count": store.count(),
            "supported": True,
        }

    def notes_add(self, title: str, body: str) -> dict:
        store = self._notes_store()
        if store is None:
            return {"state": "error", "error": "notes unavailable"}
        return store.add(title, body)

    def notes_update(self, note_id, title: str, body: str) -> dict:
        store = self._notes_store()
        if store is None:
            return {"state": "error", "error": "notes unavailable"}
        return store.update(note_id, title, body)

    def notes_delete(self, note_id) -> dict:
        store = self._notes_store()
        if store is None:
            return {"state": "error", "error": "notes unavailable"}
        return store.delete(note_id)

    def notes_manage(self) -> bool:
        """Open the notes panel on the GUI thread."""

        def _do():
            return bool(self._app.open_notes_dialog())

        return bool(self._invoker.run(_do))

    # ── detached agent runs (/runs/*) ───────────────────────────────

    def _runs_manager(self):
        return getattr(self._app, "detached", None) or get_run_manager()

    def runs_state(self) -> list[dict]:
        """GET /runs — live list (polls process states first)."""
        manager = self._runs_manager()
        if manager is None:
            return []
        return manager.list()

    def runs_submit(self, prompt: str, name: str = "", max_turns: int = 8) -> dict:
        """POST /runs/submit — spawn a detached one-shot agent run."""
        manager = self._runs_manager()
        if manager is None:
            return {"state": "error", "error": "runs unavailable"}
        return manager.submit(prompt, name=name, max_turns=max_turns)

    def runs_log(self, run_id: str, since: int = 0) -> dict:
        """GET /runs/log — incremental output of one run."""
        manager = self._runs_manager()
        if manager is None:
            return {"state": "error", "error": "runs unavailable"}
        return manager.log_tail(run_id, since_chars=since)

    def runs_cancel(self, run_id: str) -> dict:
        """POST /runs/cancel — kill the run's whole process tree."""
        manager = self._runs_manager()
        if manager is None:
            return {"state": "error", "error": "runs unavailable"}
        return manager.cancel(run_id)

    def passwords_fill(self, origin_url: str, username: str) -> dict:
        """Fill one saved login into the active tab (GUI thread)."""
        manager = self._password_manager()
        if manager is None:
            return {"state": "error", "error": "password manager unavailable"}
        logins = manager.find_for_url(origin_url)
        login = next((x for x in logins if x["username"] == username), None)
        if login is None:
            return {"state": "error", "error": "no saved login for that site and user"}

        from browser_core.password_manager import fill_js

        def _do():
            view = self._view()
            view.page().runJavaScript(
                fill_js(str(login["username"]), str(login["password"])), lambda _r: None
            )
            return True

        self._invoker.run(_do)
        return {"state": "ok", "filled": True}

    # ── in-page translation (/translate/*) ──────────────────────────

    def translate_status(self) -> dict:
        """Endpoint/target/exceptions for GET /translate/status."""
        status: dict = {"supported": True}
        with contextlib.suppress(Exception):
            from browser_core import translate as _t

            status["endpoint"] = _t.ENDPOINT
        with contextlib.suppress(Exception):
            settings = getattr(self._app, "settings", None)
            if settings is not None:
                status["target"] = str(settings.get("translate_target_lang", "en") or "en")
                status["site_exceptions"] = list(
                    settings.get("translate_site_exceptions", []) or []
                )
        return status

    def translate_page(self) -> dict:
        """Run the built-in translate pipeline in the ACTIVE tab (POST).

        Fire-and-forget by design: the in-page bar shows progress, then the
        translated page (or the honest failure message) — the result here
        only reports whether the pipeline was STARTED.
        """
        js = (
            "(typeof window.__luckydTranslateNow === 'function'"
            " ? String(window.__luckydTranslateNow()) : '')"
        )

        def _do():
            view = self._view()
            if not str(view.url().toString()).startswith(("http://", "https://")):
                return ""
            return str(self.run_js(js, timeout=6.0) or "")

        try:
            started = self._invoker.run(_do)
        except Exception as exc:
            return {"state": "error", "error": str(exc)}
        if not started:
            return {
                "state": "error",
                "error": "translate pipeline unavailable on this page "
                "(needs an http(s) page with the LuckyD bridge)",
            }
        return {"state": "ok", "started": started}

    # ── pop-out video (/pip/*) ──────────────────────────────────────

    def pip_state(self) -> dict:
        """Overlay state for GET /pip/state (GUI thread read + probe)."""

        def _do():
            state = self._app.pip_state()
            window = getattr(self._app, "pip_window", None)
            if state.get("open") and window is not None:
                with contextlib.suppress(Exception):
                    state["playing"] = bool(
                        window.eval_js(
                            "(function(){var v=document.getElementById('v');"
                            "return v ? !v.paused : false})()"
                        )
                    )
            return state

        with contextlib.suppress(Exception):
            return self._invoker.run(_do)
        return {"open": False, "kind": "", "url": ""}

    def pip_pop(self, url: str = "") -> dict:
        """POST /pip/pop: direct URL, or the active tab's first video."""
        if url:
            from browser_core.pip import classify_media

            decision = classify_media(url, "")
            decision["title"] = "Pop-out video"

            def _do_open():
                return bool(self._app.open_pip_decision(decision))

            opened = self._invoker.run(_do_open)
            if not opened:
                return {"state": "error", "error": str(decision.get("reason") or "couldn't open")}
            return {"state": "ok", "kind": decision.get("kind"), "url": decision.get("url")}

        js = (
            "(typeof window.__luckydPopOutNow === 'function'"
            " ? String(window.__luckydPopOutNow()) : '')"
        )

        def _do():
            view = self._view()
            if not str(view.url().toString()).startswith(("http://", "https://")):
                return ""
            return str(self.run_js(js, timeout=6.0) or "")

        try:
            started = self._invoker.run(_do)
        except Exception as exc:
            return {"state": "error", "error": str(exc)}
        if not started:
            return {
                "state": "error",
                "error": "no pop-out candidate on this page (needs an http(s) "
                "page with a visible video and the LuckyD bridge)",
            }
        return {"state": "ok", "started": started}

    def undo_last(self) -> dict:
        """Pop and revert the most recent reversible action."""
        entry = self._undo_stack.pop()
        if entry is None:
            return {"undone": False, "detail": "nothing to undo"}
        js = ActionUndoStack.undo_js_for(entry)
        if not js:
            return {"undone": False, "detail": "cannot undo last action"}
        prev = None
        with contextlib.suppress(Exception):
            prev = self.run_js(_SETTLE_JS)
        res = self.run_js(js)
        self._wait_settled(prev, timeout=4.0)
        return {"undone": True, "detail": str(res or "undid action"), "entry": entry}

    def tabs(self) -> list[dict]:
        def _do():
            win = self._window()
            out = []
            for i in range(win.tabs.count()):
                view = win.tabs.widget(i)
                out.append(
                    {
                        "index": i,
                        "url": win.tabs.view_url(view) if view else "",
                        "title": win.tabs.tabText(i),
                        "active": i == win.tabs.currentIndex(),
                    }
                )
            return out

        return self._invoker.run(_do)

    @staticmethod
    def _normalize_url(url: str) -> str:
        if not url.startswith(("http://", "https://", "file://", "about:")):
            url = "https://" + url
        return url

    def navigate(self, url: str, new_tab: bool = False) -> str:
        url = self._normalize_url(url)

        def _do():
            from PySide6.QtCore import QUrl

            win = self._window()
            if new_tab:
                view = win.open_in_new_tab(QUrl(url))
            else:
                win.load_in_current_tab(QUrl(url))
                view = win.tabs.current_view()
            return view.url().toString() if view else url

        return self._invoker.run(_do)

    def new_tab(self, url: str | None = None) -> int:
        def _do():
            from PySide6.QtCore import QUrl

            win = self._window()
            win.new_tab(QUrl(self._normalize_url(url)) if url else None)
            return win.tabs.currentIndex()

        return self._invoker.run(_do)

    def activate_tab(self, index: int) -> int:
        def _do():
            win = self._window()
            # A missing/negative index means "the current tab" — the same
            # resolution close_tab() applies (route default is -1).
            target = win.tabs.currentIndex() if index < 0 else index
            if not 0 <= target < win.tabs.count():
                raise IndexError(f"tab index {target} out of range (0..{win.tabs.count() - 1})")
            win.tabs.setCurrentIndex(target)
            return target

        return self._invoker.run(_do)

    def close_tab(self, index: int) -> int:
        def _do():
            win = self._window()
            count = win.tabs.count()
            target = win.tabs.currentIndex() if index < 0 else index
            if not 0 <= target < count:
                raise IndexError(f"tab index {target} out of range (0..{count - 1})")
            if count <= 1:
                raise RuntimeError("refusing to close the last tab in the window")
            win.tabs.close_tab(target)
            return target

        return self._invoker.run(_do)

    def tab_undo_stack(self) -> list[dict]:
        """Return reversible tab-bar operations from the active window."""

        def _do():
            tabs = self._window().tabs
            return tabs.tab_undo_stack() if hasattr(tabs, "tab_undo_stack") else []

        return self._invoker.run(_do)

    def undo_tab_action(self) -> dict:
        """Undo the most recent reversible tab-bar operation in the active window."""

        def _do():
            tabs = self._window().tabs
            if hasattr(tabs, "undo_last_tab_action"):
                return tabs.undo_last_tab_action()
            return {"undone": False, "detail": "nothing to undo"}

        return self._invoker.run(_do)

    def tab_action(self, body: dict) -> dict:
        """Perform a reversible tab-bar operation on the active window."""
        op = str(body.get("action", "")).strip().lower()
        raw_index = int(body.get("index", -1))
        to_index = int(body.get("to_index", 0))

        def _do():
            win = self._window()
            tabs = win.tabs
            count = tabs.count()
            target = tabs.currentIndex() if raw_index < 0 else raw_index
            if op == "close_duplicates":
                closed = tabs.close_duplicates()
                return {"action": op, "closed": closed}
            if op == "reopen_closed":
                reopened = tabs.reopen_last_closed()
                return {"action": op, "reopened": reopened, "index": tabs.currentIndex()}
            if op == "undo":
                res = tabs.undo_last_tab_action()
                return {"action": op, **res}
            if not 0 <= target < count:
                raise IndexError(f"tab index {target} out of range (0..{count - 1})")
            if op == "pin":
                tabs.toggle_pin(target)
                return {"action": op, "index": target, "pinned": tabs.is_pinned(target)}
            if op == "mute":
                tabs.toggle_mute(target)
                muted = tabs.is_muted(target) if hasattr(tabs, "is_muted") else False
                return {"action": op, "index": target, "muted": muted}
            if op == "duplicate":
                if hasattr(tabs, "duplicate_tab"):
                    new_idx = tabs.duplicate_tab(target)
                else:
                    from PySide6.QtCore import QUrl

                    win.open_in_new_tab(QUrl(tabs.view_url(tabs.widget(target))))
                    new_idx = tabs.currentIndex()
                return {"action": op, "index": new_idx}
            if op == "move":
                if hasattr(tabs, "move_tab"):
                    dest = tabs.move_tab(target, to_index)
                else:
                    dest = max(0, min(to_index, count - 1))
                    tabs.tabBar().moveTab(target, dest)
                return {"action": op, "from_index": target, "to_index": dest}
            return {"ok": False, "error": f"unknown tab action: {op!r}"}

        return self._invoker.run(_do)

    def snapshot(self) -> dict:
        js = _SNAPSHOT_JS.replace("__MAXELS__", str(_MAX_ELS)).replace(
            "__MAXTEXT__", str(_MAX_TEXT)
        )
        raw = self.run_js(js, timeout=10.0)
        if not raw:
            raise RuntimeError("snapshot failed — no readable page in the active tab")
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, TypeError) as exc:
            raise RuntimeError(f"snapshot parse failed: {exc}") from exc
        if isinstance(data, dict):
            self._last_snapshot = data  # labels for the /act approval gate
        return data

    # Results that mean "the action didn't happen" — never recorded.
    _FAILED_PREFIXES = ("element not found", "refused", "unknown action", "no target")

    def _approval_gate(self, action: dict) -> dict | None:
        """Approval request for a consequential /act action, else None.

        Uses the last snapshot's element labels (the pinned snapshot the
        caller acted on); falls back to the live URL for site identity.
        """
        snap = dict(self._last_snapshot)
        if not snap.get("url"):
            with contextlib.suppress(Exception):
                snap["url"] = str(self.run_js("location.href") or "")
        req = approval_request_for(action, snap)
        if req is None:
            return None
        approved = False
        if self._approve_action is not None:
            try:
                approved = bool(self._approve_action(req))
            except Exception:
                approved = False
        return None if approved else req

    def act(self, action: dict) -> str:
        """Execute one agent-style action (consequential ones gated)."""
        denied = self._approval_gate(action)
        if denied is not None:
            return f"approval denied: {denied['detail']}"
        return self._perform_act(action)

    def _perform_act(self, action: dict) -> str:
        """One agent-style action (click/type/press/select/scroll/navigate/undo/…)."""
        kind = str(action.get("action", ""))
        index = action_index(action)
        text = str(action.get("text", "") or "")
        url = str(action.get("url", "") or "")

        if kind == "undo":
            return str(self.undo_last().get("detail", "nothing to undo"))

        if kind == "wait":
            try:
                secs = float(text or 1)
            except ValueError:
                secs = 1.0
            secs = max(0.2, min(secs, 5.0))
            time.sleep(secs)
            return f"waited {secs:.1f}s"

        prev = None
        with contextlib.suppress(Exception):
            prev = self.run_js(_SETTLE_JS)  # settle detection is best-effort

        prev_url = str(prev).split("|", 1)[0] if prev else ""

        if kind == "click":
            if index < 0:
                return "click needs an element index"
            self.run_js(_with_find(_HIGHLIGHT_JS, i=index))
            time.sleep(0.15)
            result = self.run_js(_with_find(_CLICK_JS, i=index))
            self._wait_settled(prev)
            cur = None
            with contextlib.suppress(Exception):
                cur = self.run_js(_SETTLE_JS)
            cur_url = str(cur).split("|", 1)[0] if cur else ""
            if prev_url and cur_url and cur_url != prev_url:
                self._undo_stack.push(
                    {
                        "kind": "click_nav",
                        "prev_url": prev_url,
                        "new_url": cur_url,
                        "summary": f"click [{index}] → {cur_url[:40]}",
                    }
                )
            return str(result)
        elif kind == "dblclick":
            if index < 0:
                return "dblclick needs an element index"
            self.run_js(_with_find(_HIGHLIGHT_JS, i=index))
            time.sleep(0.15)
            result = self.run_js(_with_find(_DBLCLICK_JS, i=index))
            self._wait_settled(prev)
            return str(result)
        elif kind == "hover":
            if index < 0:
                return "hover needs an element index"
            result = self.run_js(_with_find(_HOVER_JS, i=index))
            time.sleep(0.2)
            return str(result)
        elif kind == "drag":
            if index < 0:
                return "drag needs an element index"
            target = int(action.get("to_index", action.get("target_index", -1)))
            if target < 0:
                return "drag needs to_index"
            self.run_js(_with_find(_HIGHLIGHT_JS, i=index))
            time.sleep(0.15)
            result = self.run_js(_with_find(_DRAG_JS, i=index, j=target))
            self._wait_settled(prev)
            return str(result)
        elif kind == "upload":
            # The JS backend cannot attach local files (page JS restriction);
            # the CDP driver implements DOM.setFileInputFiles. The approval
            # gate has already run by the time we get here.
            return (
                "upload unsupported on the JS control backend (needs CDP "
                "DOM.setFileInputFiles); no file was uploaded"
            )
        elif kind == "type":
            if index < 0:
                return "type needs an element index"
            old_val = None
            with contextlib.suppress(Exception):
                old_val = self.run_js(_with_find(_READ_VALUE_JS, i=index))
            self.run_js(_with_find(_HIGHLIGHT_JS, i=index))
            time.sleep(0.15)
            result = self.run_js(_with_find(_TYPE_JS, i=index, text=json.dumps(text)))
            if not str(result).startswith("element not found"):
                self._undo_stack.push(
                    {
                        "kind": "type",
                        "index": index,
                        "prev_value": str(old_val or ""),
                        "new_value": text,
                        "summary": f"type [{index}] = {text[:30]!r}",
                    }
                )
        elif kind == "press":
            combo = parse_key_combo(text or "Enter")
            if combo is None:
                return f"unsupported key: {text!r}"
            # _PRESS_JS uses a __PLAIN__ token (its JS braces are literal), so
            # substitute by replace — str.format would choke on the JS.
            result = self.run_js(_PRESS_JS.replace("__PLAIN__", json.dumps(combo)))
        elif kind == "select":
            if index < 0:
                return "select needs an element index"
            old_val = None
            with contextlib.suppress(Exception):
                old_val = self.run_js(_with_find(_READ_VALUE_JS, i=index))
            self.run_js(_with_find(_HIGHLIGHT_JS, i=index))
            time.sleep(0.15)
            result = self.run_js(_with_find(_SELECT_JS, i=index, text=json.dumps(text)))
            # _SELECT_JS answers "selected <opt>" on success; its failure
            # strings are "not a select" / "no matching option" (agent.py).
            # The old prefix pair ("element not found" / "no option
            # matching") matched nothing the JS can return, so every
            # failed select pushed a phantom reversible entry and the next
            # undo burned itself reverting an action that never happened.
            # Same success-prefix contract as JsDriver.act's select branch.
            if str(result).startswith("selected "):
                self._undo_stack.push(
                    {
                        "kind": "select",
                        "index": index,
                        "prev_value": str(old_val or ""),
                        "new_value": text,
                        "summary": f"select [{index}] = {text[:30]!r}",
                    }
                )
        elif kind == "scroll":
            dy = -700 if text.lower() == "up" else 700
            self.run_js(f"window.scrollBy(0, {dy})")
            self._undo_stack.push(
                {
                    "kind": "scroll",
                    "dy": dy,
                    "summary": f"scroll {'up' if dy < 0 else 'down'} ({abs(dy)}px)",
                }
            )
            time.sleep(0.2)
            return "scrolled"
        elif kind == "navigate":
            if not url.startswith(("http://", "https://")):
                return "refused: invalid url"
            self.run_js(f"window.location.href = {json.dumps(url)}")
            self._undo_stack.push(
                {
                    "kind": "navigate",
                    "prev_url": prev_url,
                    "new_url": url,
                    "summary": f"navigate → {url[:40]}",
                }
            )
            self._wait_settled(prev, timeout=8.0)
            return f"navigated to {url}"
        elif kind == "back":
            self.run_js("history.back()")
            self._wait_settled(prev, timeout=4.0)
            return "went back"
        elif kind == "open_tab":
            if not url.startswith(("http://", "https://")):
                return "refused: invalid url"
            opened = self.new_tab(url)
            self._wait_settled(prev, timeout=8.0)
            return f"opened tab {opened}: {url}"
        elif kind == "switch_tab":
            if index < 0:
                return "switch_tab needs a tab index"
            try:
                activated = self.activate_tab(index)
            except Exception as exc:
                return f"switch_tab refused: {exc}"
            return f"switched to tab {activated}"
        elif kind == "close_tab":
            if index < 0:
                return "close_tab needs a tab index"
            try:
                closed = self.close_tab(index)
            except Exception as exc:
                return f"close_tab refused: {exc}"
            return f"closed tab {closed}"
        else:
            return f"unknown action: {kind!r}"

        self._wait_settled(prev)
        return str(result)

    def eval_js(self, js: str):
        return self.run_js(js, timeout=15.0)

    def screenshot(self, url: str = "") -> str:
        from browser_core.screenshot import capture_b64

        return asyncio.run(capture_b64(url))

    def ask(self, question: str, provider: str | None = None, use_page: bool | None = None) -> str:
        """Answer a question — general QA by default, page QA on request.

        ``use_page=None`` (the dashboard default) attaches the active
        tab's text only when the question refers to the page ("summarize
        this page", "what does this article say", …). General questions
        never snapshot the tab: on the homepage the snapshot is just the
        new-tab page, which made Ask Lucky read the homepage back at the
        user. ``use_page=True/False`` forces the mode explicitly.
        """
        want_page = _ask_needs_page(question) if use_page is None else bool(use_page)
        snap: dict = {}
        if want_page:
            with contextlib.suppress(Exception):
                snap = self.snapshot()  # page context is best-effort
        from browser_core.ai_bridge import AIBridge

        # Rebuild the bridge when nothing usable is cached: keys added or a
        # local server started after boot must work without a restart.
        if self._ai is None:
            self._ai = AIBridge()
        elif not self._ai.providers() or (provider is None and self._ai.default_provider() is None):
            with contextlib.suppress(Exception):
                self._ai = AIBridge()
        if snap:
            messages = [{"role": "system", "content": _ASK_SYSTEM}]
            messages.append(
                {
                    "role": "user",
                    "content": (
                        f"Page: {snap.get('title', '')} <{snap.get('url', '')}>\n\n"
                        f"{snap.get('text', '')[:6000]}"
                    ),
                }
            )
        else:
            messages = [{"role": "system", "content": _ASK_GENERAL_SYSTEM}]
        messages.append({"role": "user", "content": question})
        text, _used = asyncio.run(self._ai.chat(messages, provider=provider))
        if not (text or "").strip():
            raise RuntimeError(
                "The AI model returned an empty answer. Try again, or pick "
                "another free model in Settings → Models."
            )
        return text

    def _wait_ready(self, timeout: float = 4.0) -> None:
        """Block until the active page reports readyState complete (bounded)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if self.run_js("document.readyState", timeout=2.0) == "complete":
                    return
            except Exception:
                pass
            time.sleep(0.2)

    # ── structured extraction (Stagehand-style) ────────────────────────

    def extract(self, instruction: str, schema: dict | None = None, provider: str | None = None):
        """Pull structured JSON out of the active page with the AI provider."""
        snap = self.snapshot()
        if self._ai is None:
            from browser_core.ai_bridge import AIBridge

            self._ai = AIBridge()
        meta = f"{snap.get('title', '')} <{snap.get('url', '')}>"
        messages = build_messages(instruction, schema, snap.get("text", ""), meta)
        text, _used = asyncio.run(self._ai.chat(messages, provider=provider))
        data = parse_json_loose(text)
        if data is None:
            raise RuntimeError(f"model did not return parseable JSON: {text[:200]}")
        return data

    # ── theming ───────────────────────────────────────────────────────

    def set_theme(self, name: str) -> str:
        """Live-switch the app theme on every window (Settings equivalent)."""
        from browser_ui.theme import THEMES

        if name not in THEMES:
            raise ValueError(f"unknown theme {name!r}")
        self._app.settings.set("theme", name)

        def _do():
            for win in list(self._app.windows):
                with contextlib.suppress(Exception):
                    win._apply_theme()

        self._invoker.run(_do)
        return name

    # ── network monitor ──────────────────────────────────────────────

    def netmon_start(self, url_substr: str = "") -> dict:
        """Start capturing the active tab's network traffic (CDP Network domain)."""
        if not url_substr:

            def _do():
                return self._view().url().toString()

            with contextlib.suppress(Exception):
                url_substr = self._invoker.run(_do)
        if self._netmon is None:
            self._netmon = NetMonitor()
        self._netmon.start(url_substr)
        return {"started": True, "target": url_substr}

    def netmon_events(self, since: int = 0) -> dict:
        if self._netmon is None:
            return {"running": False, "target": "", "error": "", "seq": 0, "rows": []}
        return self._netmon.rows(since)

    def netmon_stop(self) -> dict:
        if self._netmon is not None:
            self._netmon.stop()
        return {"stopped": True}

    def netmon_clear(self) -> dict:
        if self._netmon is not None:
            self._netmon.clear()
        return {"cleared": True}

    def netmon_har(self) -> dict:
        if self._netmon is None:
            return to_har([])
        return to_har(self._netmon.rows(0)["rows"], self._netmon.target)
