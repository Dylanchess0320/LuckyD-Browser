#!/usr/bin/env python3
"""
LuckyD Code — Harness HQ web server (live source).

Live-source replacement for the frozen ``luckyd-code.exe`` harness backend.
It exposes the same HTTP surface the browser expects (``/health``,
``/api/tools``, ``/api/brain/*``, ``/api/orchestrate``, background tasks, …)
but every LLM call runs through the FIXED ``core/llm_client.py`` — so an empty
or whitespace-only API key can no longer produce the
``Illegal header value b'Bearer '`` crash that the stale exe raised.

Run it exactly like the old exe:

    python web_server.py --web --port 8000 --host 127.0.0.1

The browser's ``harness_bridge._find_exe()`` prefers this launcher, so the HQ
tab / Harness mode automatically use the live backend instead of the stale exe.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hmac
import json
import os
import secrets
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from config import DATA_DIR, PROJECT_DIR, get_config, load_env
from core.approval_hook import ApprovalHook
from core.audit_hook import AuditHook
from core.hooks import get_hooks, register_plugin
from core.trust import SCOPES, get_audit_log, get_policy, scope_of
from core.types import HookContext
from memory.store import get_memory
from tools.registry import registry

# ── Shared brand tokens (one dark token set for every served page) ────────
# `/`, `/trust`, and `/schedules` all read the --ld-* tokens from
# browser.browser_core.brand — the same tokens the Qt chrome and the new-tab
# dashboard use — so the whole web dashboard reads as one product. The
# `:root` block is injected per request by _send_html via the
# `/* __BRAND_VARS__ */` marker inside each page's <style> (same pattern as
# browser_core.dashboard.dashboard_html).
_brand_css_vars: Callable[[], str] | None
try:
    from browser.browser_core.brand import css_vars as _brand_css_vars
except Exception:  # a moved tree must never take the pages down
    _brand_css_vars = None

# Neon Night tokens, inlined so the pages keep their theme when the import
# above fails. Mirrors browser_core.brand.PALETTES["neon"].
_BRAND_CSS_FALLBACK = (
    ":root{--ld-window:#0b0f1a;--ld-panel:#10151f;--ld-panel2:#141a28;"
    "--ld-card:#1a2132;--ld-border:#232c42;--ld-text:#e8ecf5;--ld-muted:#8b93a7;"
    "--ld-accent:#5b9dff;--ld-accent2:#b46bff;--ld-ok:#34d399;"
    "--ld-danger:#ff5b6e;"
    "--ld-grad:linear-gradient(135deg,#0b0f1a 0%,#141a28 60%,#10151f 100%)}"
)


def _brand_css() -> str:
    """The active theme's `:root{--ld-*}` block (falls back to Neon Night)."""
    if _brand_css_vars is not None:
        try:
            return _brand_css_vars()
        except Exception:
            pass
    return _BRAND_CSS_FALLBACK


# The ApprovalHook instance wired in main() — used by the Trust dashboard's
# pending-approval endpoints. Resolved lazily so import order never matters.
_APPROVAL_HOOK: ApprovalHook | None = None


def _approval_hook() -> ApprovalHook | None:
    if _APPROVAL_HOOK is not None:
        return _APPROVAL_HOOK
    for hook in get_hooks().before_tool:
        target = getattr(hook, "__self__", hook)
        if isinstance(target, ApprovalHook):
            return target
    return None


load_env()  # load .env before any agent/LLM construction

# ── Build identity ───────────────────────────────────────────────────────
# Exposed on /health so the browser can reject a stale harness that is still
# holding the port (the classic "(no reply)" / wrong-model symptom after an
# upgrade). The browser version is bundled into the harness build.
try:
    from browser import __version__ as _HARNESS_VERSION  # noqa: N812
except Exception:  # standalone web_server.py checkout / frozen one-file build
    _HARNESS_VERSION = "11.3.3"
_HARNESS_STARTED = time.time()
_HARNESS_PID = os.getpid()

# ── Auth token (default-on) ──────────────────────────────────────────────
# Anyone who can reach this port and knows the token can run the full agent
# (Bash/PowerShell/Write/Git). Previously this server had NO auth at all and
# sent Access-Control-Allow-Origin: * on every response, so any webpage open
# in any browser on the machine could drive it. A random per-install token is
# generated once and persisted under .luckyd-code/ (already gitignored).
_TOKEN_PATH = PROJECT_DIR / ".luckyd-code" / "hq_token"

# Name of the HttpOnly session cookie the browser sets on its own profile so
# the in-browser HQ tab authenticates without a JS-visible token (4.0).
HQ_COOKIE = "luckyd_hq"


def _load_or_create_token() -> str:
    try:
        if _TOKEN_PATH.exists():
            tok = _TOKEN_PATH.read_text(encoding="utf-8").strip()
            if tok:
                return tok
        _TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
        tok = secrets.token_urlsafe(32)
        fd = os.open(str(_TOKEN_PATH), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(tok)
        except Exception:
            raise
        with contextlib.suppress(OSError):
            os.chmod(_TOKEN_PATH, 0o600)
        return tok
    except OSError:
        # Can't persist (read-only fs, etc.) — fall back to a per-run token.
        # Sessions won't survive a restart, but the server is never unauthenticated.
        return secrets.token_urlsafe(32)


_TOKEN = _load_or_create_token()
_ALLOWED_ORIGINS = None  # set once the bound port is known, in main()

# Dedicated event loop in its own thread for all async agent/tool work.
_LOOP = asyncio.new_event_loop()
_LOOP_THREAD = threading.Thread(target=_LOOP.run_forever, name="hq-loop", daemon=True)
_LOOP_THREAD.start()

# One shared agent (lazy) + locks — CodingAgent is stateful (message history).
_AGENT = None
_AGENT_LOCK = threading.Lock()  # guards creation
_run_lock = asyncio.Lock()  # created below on the loop thread


def _get_agent():
    """Lazily build the shared CodingAgent (imports tools, loads memory)."""
    global _AGENT
    if _AGENT is None:
        with _AGENT_LOCK:
            if _AGENT is None:
                from agent import CodingAgent

                _AGENT = CodingAgent()
    return _AGENT


def _run_async(coro, timeout: float = 600.0):
    """Submit a coroutine to the background loop and block for its result."""
    fut = asyncio.run_coroutine_threadsafe(coro, _LOOP)
    return fut.result(timeout)


# ── Scheduled agents (LuckyD 6.0) ──────────────────────────────────────────
# Lazy singleton so the store is only created on first use.
_SCHED_STORE = None


def _sched_store():
    global _SCHED_STORE
    if _SCHED_STORE is None:
        from core.scheduler import ScheduleStore

        _SCHED_STORE = ScheduleStore()
    return _SCHED_STORE


def _sched_run_background(schedule_id: str) -> None:
    from core.schedule_runner import run_schedule

    with contextlib.suppress(Exception):
        run_schedule(_sched_store(), schedule_id, force=True, reason="manual")


# ── in-memory background task registry ───────────────────────────────────────
_TASKS: dict[str, dict] = {}
_TASKS_LOCK = threading.Lock()

#: On-disk copy of the task registry. On startup, any task still marked
#: running/queued is failed explicitly so the UI never polls a dead task
#: into the 30-minute timeout.
_TASKS_FILE = Path(DATA_DIR) / "hq_tasks.json"
_TASKS_PERSIST_CHARS = 200_000  # cap per persisted result/error string
#: Cap on HQ background tasks kept in memory and on disk. Each entry can
#: carry a ~200KB result, so an unbounded registry is a slow disk/memory
#: leak on a long-lived server. Oldest terminal tasks are evicted first;
#: running/queued tasks are never dropped.
_MAX_KEPT_HQ_TASKS = 200


def _prune_hq_tasks() -> None:
    """Evict oldest terminal HQ tasks beyond _MAX_KEPT_HQ_TASKS. Never raises."""
    try:
        with _TASKS_LOCK:
            terminal = [
                tid
                for tid, t in _TASKS.items()
                if isinstance(t, dict) and t.get("status") not in ("running", "queued")
            ]
            for tid in terminal[: max(0, len(terminal) - _MAX_KEPT_HQ_TASKS)]:
                del _TASKS[tid]
    except Exception:
        pass


def _save_tasks() -> None:
    """Persist the task registry to disk. Never raises."""
    tmp: Path | None = None
    try:
        _TASKS_FILE.parent.mkdir(parents=True, exist_ok=True)
        with _TASKS_LOCK:
            snapshot = {
                tid: {
                    k: (v[:_TASKS_PERSIST_CHARS] if isinstance(v, str) else v)
                    for k, v in task.items()
                }
                for tid, task in _TASKS.items()
            }
            fd, tmp_name = tempfile.mkstemp(
                prefix=f".{_TASKS_FILE.name}.",
                suffix=".tmp",
                dir=str(_TASKS_FILE.parent),
            )
            tmp = Path(tmp_name)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(snapshot, indent=1))
            tmp.replace(_TASKS_FILE)
    except Exception:
        if tmp is not None:
            with contextlib.suppress(OSError):
                tmp.unlink(missing_ok=True)


def _load_tasks() -> None:
    """Load the persisted registry; fail stale running/queued tasks.

    A task marked running/queued at load time belonged to a previous
    process that died without finishing it — mark it failed with a clear
    reason instead of leaving the UI polling forever.
    """
    try:
        raw = _TASKS_FILE.read_text(encoding="utf-8")
    except OSError:
        return
    try:
        snapshot = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return
    if not isinstance(snapshot, dict):
        return
    with _TASKS_LOCK:
        for tid, task in snapshot.items():
            if not isinstance(task, dict):
                continue
            if task.get("status") in ("running", "queued"):
                task["status"] = "failed"
                task["error"] = (
                    "Server restarted while this task was running; "
                    "marked failed on startup instead of timing out."
                )
            _TASKS[str(tid)] = task
    _save_tasks()


#: Max HTTP request body accepted by HQHandler._body(). Larger bodies are
#: rejected with 413 before reading (same bug class as the 10.6.3 terminal
#: paste fix: oversized input must never silently corrupt).
_MAX_BODY_BYTES = 10 * 1024 * 1024


class _BodyTooLargeError(Exception):
    """Raised by HQHandler._body() when Content-Length exceeds _MAX_BODY_BYTES."""


async def _agent_run(task: str) -> str:
    """Serialise agent runs — the shared agent cannot run two turns at once."""
    from core.run_lock import run_exclusive

    agent = _get_agent()
    # Shared run lock: never run the interactive agent concurrently with
    # a scheduled run (threads or other processes) — shared state
    # (workspace files, trust/schedule stores) must not mutate twice.
    async with _run_lock, run_exclusive():
        return await agent.run(task)


def _bg_worker(task_id: str, task: str) -> None:
    """Run an agent task in the background, recording status for polling."""
    with _TASKS_LOCK:
        _TASKS[task_id]["status"] = "running"
    _save_tasks()
    try:
        result = _run_async(_agent_run(task), timeout=1800.0)
        with _TASKS_LOCK:
            _TASKS[task_id]["status"] = "done"
            _TASKS[task_id]["result"] = result
        _prune_hq_tasks()
        _save_tasks()
    except Exception as exc:  # never let the worker thread die silently
        with _TASKS_LOCK:
            _TASKS[task_id]["status"] = "error"
            _TASKS[task_id]["error"] = f"{type(exc).__name__}: {exc}"
        _prune_hq_tasks()
        _save_tasks()


# ── HTTP handler ─────────────────────────────────────────────────────────────
class HQHandler(BaseHTTPRequestHandler):
    server_version = "LuckyDHQ/2.1"

    def _send_json(self, obj, code: int = 200) -> None:
        try:
            body = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            # No Access-Control-Allow-Origin here on purpose: this server runs
            # the full agent (Bash/Write/Git). Wildcard CORS let any webpage
            # open in any browser on the machine call it. Same-origin fetches
            # from the HQ page itself don't need CORS headers at all.
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionError, OSError):
            pass

    def _send_html(self, html: str, code: int = 200) -> None:
        try:
            # Inject the active theme's --ld-* tokens into the page's <style>
            # (CSS-only; markup and JS behaviour are untouched). Same marker
            # pattern as browser_core.dashboard.dashboard_html.
            body = html.replace("/* __BRAND_VARS__ */", _brand_css()).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            # The HQ page runs the full agent; keep plugins/foreign framing out.
            self.send_header("Content-Security-Policy", "object-src 'none'; base-uri 'self'")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionError, OSError):
            pass

    def _require_trust_approval(
        self, tool_name: str, tool_args: dict, *, context_label: str = "dashboard action"
    ) -> bool:
        """Gate a mutating HQ HTTP action through the trust approval hook.

        Returns True when the trust policy explicitly authorizes the action.
        Otherwise sends HTTP 403 (the denial is recorded in the audit log)
        and returns False. Non-blocking on purpose: HTTP routes have no
        interactive approver, so a "needs approval" verdict denies here.
        """
        hook = _approval_hook()
        if hook is None:
            self._send_json({"error": "approval hook not wired"}, code=503)
            return False
        decision, reason = hook.evaluate_policy(
            tool_name, tool_args, HookContext(turn=0, messages=[], config={}), origin="cli"
        )
        if decision == "approved":
            return True
        if decision == "needs_approval":
            hook._audit_decision(
                tool_name,
                tool_args,
                "denied",
                f"{context_label} blocked: {reason}",
            )
        self._send_json(
            {
                "error": f"{context_label} requires approval: {reason}",
                "needs_approval": decision == "needs_approval",
            },
            code=403,
        )
        return False

    def _require_schedule_approval(self, tool_name: str, tool_args: dict) -> bool:
        """Gate a mutating schedule action through the trust approval hook."""
        return self._require_trust_approval(
            tool_name, tool_args, context_label="schedule action"
        )

    def _cookie_token(self) -> str:
        """Extract our session cookie value without logging it."""
        try:
            for part in self.headers.get("Cookie", "").split(";"):
                name, _, value = part.partition("=")
                if name.strip() == HQ_COOKIE:
                    return value.strip().strip('"')
        except Exception:
            return ""
        return ""

    def _authorized(self) -> bool:
        """Require the per-install credential on every call.

        Accepts the ``Authorization: Bearer`` header (external clients, the
        harness supervisor) or the HttpOnly ``luckyd_hq`` session cookie the
        browser sets on its own profile for the in-browser HQ tab (4.0).
        Compared in constant time.
        """
        if hmac.compare_digest(self.headers.get("Authorization", ""), f"Bearer {_TOKEN}"):
            return True
        presented = self._cookie_token()
        return bool(presented) and hmac.compare_digest(presented, _TOKEN)

    _DENY_NAMES = {
        ".env",
        ".git",
        ".luckyd-code",
        "hq_token",
        "browser_api_token.txt",
        "id_rsa",
        "id_ed25519",
        ".netrc",
        ".pypirc",
    }
    _DENY_SUFFIXES = (".pem", ".key", ".pfx", ".p12")

    def _path_denied(self, target: Path) -> str:
        """Return a denial reason, or "" if the path is allowed.

        Uses Path.is_relative_to on resolved paths instead of a plain
        string-prefix check — str(target).startswith(str(PROJECT_DIR)) also
        matches sibling directories. Blocks sensitive files/dirs (.env,
        .env.*, .git, .luckyd-code, private keys, tokens) anywhere under the
        project root.
        """
        try:
            root = PROJECT_DIR.resolve()
            resolved = target.resolve()
            if not resolved.is_relative_to(root):
                return "path outside project"
        except (OSError, ValueError):
            return "invalid path"
        for part in resolved.parts:
            low = part.lower()
            if low in self._DENY_NAMES:
                return f"access to '{part}' is not allowed"
            if low.startswith(".env.") and low != ".env.example":
                return f"access to '{part}' is not allowed"
        if resolved.name.lower().endswith(self._DENY_SUFFIXES):
            return f"access to '{resolved.name}' is not allowed"
        return ""

    def _origin_ok(self) -> bool:
        """Reject requests carrying a cross-origin Origin header outright.

        A same-origin page fetching '/api/...' from this same server won't
        send a mismatched Origin. A page loaded from any other site making a
        cross-origin fetch() will — and normal browsers cannot forge this
        header, so this blocks the "any open tab can reach 127.0.0.1:8000"
        class of attack even before the token check runs.
        """
        origin = self.headers.get("Origin")
        if not origin:
            return True  # no Origin header: not a cross-origin browser fetch
        host = self.headers.get("Host", "")
        return origin in (f"http://{host}", f"https://{host}")

    def _body(self) -> dict:
        try:
            size = int(self.headers.get("Content-Length", 0) or 0)
        except ValueError:
            size = 0
        if size <= 0:
            return {}
        if size > _MAX_BODY_BYTES:
            raise _BodyTooLargeError(
                f"request body too large ({size:,} bytes > {_MAX_BODY_BYTES:,} byte limit)"
            )
        try:
            data = json.loads(self.rfile.read(size) or b"{}")
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def log_message(self, *args):  # keep the server quiet
        pass

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        q = parse_qs(parsed.query)
        if not self._origin_ok():
            return self._send_json({"error": "forbidden origin"}, code=403)
        try:
            if path == "/health":
                return self._send_json(
                    {
                        "status": "healthy",
                        "service": "luckyd-harness",
                        "version": _HARNESS_VERSION,
                        "pid": _HARNESS_PID,
                        "started": _HARNESS_STARTED,
                    }
                )
            if not self._authorized():
                return self._send_json({"error": "unauthorized"}, code=401)
            if path in ("/", "/index.html"):
                # Served only after auth (4.0): the page's own fetch() calls
                # authenticate via the HttpOnly session cookie, so no token
                # is injected into the HTML anymore.
                return self._send_html(_HQ_HTML)
            if path == "/api/tools":
                return self._send_json(
                    {"tools": registry.list_with_descriptions(), "count": registry.count}
                )
            if path == "/api/models":
                cfg = get_config()
                return self._send_json(
                    {"models": [cfg.get("model", "")], "provider": cfg.get("provider", "")}
                )
            if path == "/api/providers":
                # Health snapshot: per-provider status (ready/needs_key/
                # exhausted), rotation order, next-in-rotation, Cline 402 TTL,
                # the free rotation's current best pick, and the
                # last-known-working pair. Single source of truth for "what
                # would work right now" (additive over the old shape).
                from core.providers import health_snapshot

                return self._send_json(health_snapshot())
            if path == "/api/files":
                files = sorted(
                    str(p.relative_to(PROJECT_DIR))
                    for p in PROJECT_DIR.rglob("*")
                    if p.is_file()
                    and ".git" not in p.parts
                    and "__pycache__" not in p.parts
                    and p.suffix not in (".pyc", ".exe", ".dll")
                )[:2000]
                return self._send_json({"files": files})
            if path in ("/api/brain", "/api/brain/stats"):
                mem = get_memory()
                return self._send_json(
                    {
                        "stats": mem.summarize(),
                        "count": len(mem.graph.memories),
                        "edges": sum(len(v) for v in mem.graph.edges.values()),
                    }
                )
            if path == "/api/brain/search":
                query = (q.get("q") or [""])[0]
                mem = get_memory()
                results = [
                    {"content": n.content, "tags": n.tags, "score": round(s, 4)}
                    for n, s in mem.search_text(query, limit=10)
                ]
                return self._send_json({"results": results, "query": query})
            if path == "/api/cost":
                cost = getattr(_AGENT, "_cost_tracker", None) if _AGENT else None
                # Live session meter (code-depth round): context estimate
                # joins the token/cost totals the dashboard already polls.
                meter: dict = {}
                if _AGENT is not None:
                    try:
                        from core.session_meter import meter_state

                        meter = meter_state(_AGENT)
                    except Exception:
                        meter = {}
                return self._send_json(
                    {
                        "input_tokens": getattr(cost, "total_input_tokens", 0),
                        "output_tokens": getattr(cost, "total_output_tokens", 0),
                        "total_cost": getattr(cost, "total_cost", 0.0),
                        "model": meter.get("model", ""),
                        "context_tokens": meter.get("context_tokens", 0),
                        "context_window": meter.get("context_window", 0),
                        "context_percent": meter.get("context_percent", 0.0),
                        "cached_tokens": meter.get("cached_tokens", 0),
                    }
                )
            if path == "/api/settings":
                cfg = get_config()
                provider, model = cfg.get("provider"), cfg.get("model")
                # 10.5: the live answering pair (rotation-pinned) wins over
                # the static config — the HQ status surfaces read this.
                try:
                    from core.free_rotation import get_active_pair

                    _live = get_active_pair()
                    if _live and _live[0] and _live[1]:
                        provider, model = _live
                except Exception:
                    pass
                return self._send_json(
                    {
                        "provider": provider,
                        "model": model,
                        "base_url": cfg.get("base_url"),
                        "max_turns": cfg.get("max_turns"),
                    }
                )
            if path in ("/api/tasks", "/api/background"):
                with _TASKS_LOCK:
                    return self._send_json({"tasks": list(_TASKS.values())})
            if path == "/trust":
                return self._send_html(_TRUST_HTML)
            if path == "/api/audit":
                log = get_audit_log()
                try:
                    limit = max(1, min(1000, int((q.get("limit") or ["100"])[0])))
                except (TypeError, ValueError):
                    return self._send_json({"error": "invalid limit"}, code=400)
                return self._send_json(
                    {
                        "events": log.recent(
                            limit=limit,
                            tool=(q.get("tool") or [""])[0] or None,
                            scope=(q.get("scope") or [""])[0] or None,
                            decision=(q.get("decision") or [""])[0] or None,
                        ),
                        "stats": log.stats(),
                    }
                )
            if path == "/api/trust/scopes":
                policy = get_policy()
                tools_by_scope: dict[str, list[str]] = {sid: [] for sid in SCOPES}
                for name in registry.list_tools():
                    tools_by_scope.setdefault(scope_of(name), []).append(name)
                return self._send_json(
                    {
                        "mode": policy.mode,
                        "scopes": [
                            {
                                "id": sid,
                                "title": meta["title"],
                                "desc": meta["desc"],
                                "policy": policy.scope_policy(sid),
                                "tools": sorted(tools_by_scope.get(sid, [])),
                            }
                            for sid, meta in SCOPES.items()
                        ],
                        "sites": policy.sites(),
                    }
                )
            if path == "/api/trust/policy":
                return self._send_json(get_policy().to_dict())
            if path == "/api/approvals/pending":
                hook = _approval_hook()
                return self._send_json({"pending": hook.pending_requests() if hook else []})
            if path == "/schedules":
                return self._send_html(_SCHEDULES_HTML)
            if path == "/api/schedules":
                return self._send_json({"schedules": [s.to_dict() for s in _sched_store().list()]})
            if path == "/api/schedules/runs":
                sid = (q.get("schedule_id") or [""])[0] or None
                try:
                    limit = max(1, min(500, int((q.get("limit") or ["20"])[0])))
                except (TypeError, ValueError):
                    return self._send_json({"error": "invalid limit"}, code=400)
                return self._send_json({"runs": _sched_store().history(sid, limit)})
            if path == "/api/schedules/digest":
                return self._send_json({"runs": _sched_store().digest()})
            if path == "/api/schedules/daemon":
                from core.schedule_daemon import get_service

                svc = get_service()
                return self._send_json(
                    {
                        "running": True,
                        "last_tick": svc.last_tick,
                        "last_error": svc.last_error,
                        "poll_sec": svc.poll_sec,
                    }
                )
            if path.startswith("/api/background/status/"):
                tid = path.rsplit("/", 1)[-1]
                with _TASKS_LOCK:
                    return self._send_json(_TASKS.get(tid, {"error": "not found"}))
            if path.startswith("/api/background/result/"):
                tid = path.rsplit("/", 1)[-1]
                with _TASKS_LOCK:
                    return self._send_json(_TASKS.get(tid, {"error": "not found"}))
            return self._send_json({"error": f"not found: {path}"}, code=404)
        except Exception as exc:
            return self._send_json({"error": f"{type(exc).__name__}: {exc}"}, code=500)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        if not self._origin_ok():
            return self._send_json({"error": "forbidden origin"}, code=403)
        if not self._authorized():
            return self._send_json({"error": "unauthorized"}, code=401)
        try:
            body = self._body()
        except _BodyTooLargeError as e:
            # The unread body would desync a keep-alive connection, so close it.
            self.close_connection = True
            return self._send_json({"error": str(e)}, code=413)
        try:
            if path == "/api/shutdown":
                # Graceful, authenticated self-stop used by a newer browser to
                # replace a harness left behind by the previous version. The
                # response is flushed before serve_forever() is asked to stop.
                self._send_json({"ok": True, "stopping": _HARNESS_PID})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            if path in ("/api/chat", "/chat", "/api/orchestrate"):
                task = body.get("task") or body.get("message") or body.get("prompt") or ""
                if not task:
                    return self._send_json({"error": "task/message required"}, code=400)
                result = _run_async(_agent_run(task), timeout=600.0)
                return self._send_json({"result": result, "response": result})
            if path == "/api/parallel":
                task = body.get("task", "")
                result = _run_async(_agent_run(task), timeout=600.0)
                return self._send_json({"result": result})
            if path == "/api/background/start":
                task = body.get("task", "")
                if not task:
                    return self._send_json({"error": "task required"}, code=400)
                task_id = uuid.uuid4().hex[:12]
                with _TASKS_LOCK:
                    _TASKS[task_id] = {
                        "id": task_id,
                        "task": task,
                        "status": "queued",
                        "created": time.time(),
                    }
                _prune_hq_tasks()
                _save_tasks()
                threading.Thread(target=_bg_worker, args=(task_id, task), daemon=True).start()
                return self._send_json({"task_id": task_id, "id": task_id})
            if path == "/api/brain/search":
                query = body.get("query", "")
                mem = get_memory()
                results = [
                    {"content": n.content, "tags": n.tags, "score": round(s, 4)}
                    for n, s in mem.search_text(query, limit=10)
                ]
                return self._send_json({"results": results, "query": query})
            if path == "/api/read-file":
                rel = body.get("path", "")
                target = (PROJECT_DIR / rel).resolve()
                denied = self._path_denied(target)
                if denied:
                    with contextlib.suppress(Exception):
                        get_audit_log().record(
                            "ReadFile",
                            {"path": str(rel)},
                            decision="denied",
                            ok=False,
                            summary=denied,
                        )
                    return self._send_json({"error": denied}, code=403)
                if not target.is_file():
                    return self._send_json({"error": "file not found"}, code=404)
                with contextlib.suppress(Exception):
                    get_audit_log().record(
                        "ReadFile",
                        {"path": str(rel)},
                        decision="executed",
                        summary=f"HQ read {rel}",
                    )
                return self._send_json(
                    {"content": target.read_text(encoding="utf-8", errors="replace")}
                )
            if path == "/api/write-file":
                rel = body.get("path", "")
                target = (PROJECT_DIR / rel).resolve()
                denied = self._path_denied(target)
                if denied:
                    with contextlib.suppress(Exception):
                        get_audit_log().record(
                            "WriteFile",
                            {"path": str(rel)},
                            decision="denied",
                            ok=False,
                            summary=denied,
                        )
                    return self._send_json({"error": denied}, code=403)
                if not self._require_trust_approval(
                    "WriteFile", {"path": str(rel)}, context_label="file write"
                ):
                    return
                content = str(body.get("content", ""))
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
                with contextlib.suppress(Exception):
                    get_audit_log().record(
                        "WriteFile",
                        {"path": str(rel), "bytes": len(content.encode("utf-8"))},
                        decision="executed",
                        summary=f"HQ wrote {rel}",
                    )
                return self._send_json({"ok": True, "path": rel})
            if path == "/api/clear":
                if _AGENT is not None:

                    async def _do_clear() -> None:
                        async with _run_lock:
                            if hasattr(_AGENT, "reset"):
                                _AGENT.reset()
                            else:
                                _AGENT.messages.clear()

                    _run_async(_do_clear(), timeout=15.0)
                return self._send_json({"ok": True})
            if path == "/api/trust/policy":
                policy = get_policy()
                action = body.get("action", "")
                try:
                    if action == "set_mode":
                        policy.set_mode(body.get("mode", ""))
                    elif action == "set_scope":
                        policy.set_scope_policy(body.get("scope", ""), body.get("policy", ""))
                    elif action == "set_site":
                        policy.set_site_policy(body.get("host", ""), body.get("policy", "allow"))
                    elif action == "clear_site":
                        policy.clear_site_policy(body.get("host", ""))
                    else:
                        return self._send_json({"error": f"unknown action: {action}"}, code=400)
                except ValueError as exc:
                    return self._send_json({"error": str(exc)}, code=400)
                return self._send_json({"ok": True, "policy": policy.to_dict()})
            if path == "/api/approvals/resolve":
                hook = _approval_hook()
                if hook is None:
                    return self._send_json({"error": "approval hook not wired"}, code=503)
                ok = hook.resolve_approval(
                    body.get("call_id", ""),
                    bool(body.get("approved", False)),
                    body.get("reason"),
                    body.get("remember", "once"),
                )
                if not ok:
                    return self._send_json({"error": "unknown or expired call_id"}, code=404)
                return self._send_json({"ok": True})
            if path == "/api/schedules":
                from tools.schedule_tools import ScheduleCreateTool

                # Explicit None checks (not `or` defaults): 0 is a legitimate
                # value for the numeric fields (e.g. max_retries=0).
                def _opt_int(key: str, default: int) -> int:
                    val = body.get(key)
                    return int(val) if val is not None else default

                try:
                    create_args = {
                        "name": body.get("name", ""),
                        "prompt": body.get("prompt", ""),
                        "cron": body.get("cron", ""),
                        "every_minutes": _opt_int("every_minutes", 0),
                        "daily_at": body.get("daily_at", ""),
                        "allow_scopes": json.dumps(body.get("allow_scopes") or []),
                        "max_turns": _opt_int("max_turns", 25),
                        "max_runtime_minutes": _opt_int("max_runtime_minutes", 10),
                        "max_retries": _opt_int("max_retries", 1),
                    }
                except (TypeError, ValueError):
                    return self._send_json({"error": "invalid numeric field"}, code=400)
                if not self._require_schedule_approval("ScheduleCreate", create_args):
                    return
                out = _run_async(
                    ScheduleCreateTool().execute(**create_args),
                    timeout=30.0,
                )
                if out.error:
                    return self._send_json({"error": out.text}, code=400)
                return self._send_json({"ok": True, "schedule": out.metadata.get("schedule")})
            if path == "/api/schedules/digest/seen":
                _sched_store().mark_digest_seen()
                return self._send_json({"ok": True})
            if path.startswith("/api/schedules/"):
                parts = path.split("/")
                if len(parts) == 5:
                    sid, action = parts[3], parts[4]
                    from tools.schedule_tools import (
                        ScheduleDeleteTool,
                        ScheduleDisableTool,
                        ScheduleEnableTool,
                        ScheduleUpdateTool,
                    )

                    if action == "delete":
                        if not self._require_schedule_approval("ScheduleDelete", {"id": sid}):
                            return
                        out = _run_async(ScheduleDeleteTool().execute(sid), timeout=30.0)
                    elif action == "enable":
                        if not self._require_schedule_approval("ScheduleEnable", {"id": sid}):
                            return
                        out = _run_async(ScheduleEnableTool().execute(sid), timeout=30.0)
                    elif action == "disable":
                        if not self._require_schedule_approval("ScheduleDisable", {"id": sid}):
                            return
                        out = _run_async(ScheduleDisableTool().execute(sid), timeout=30.0)
                    elif action == "run":
                        if not self._require_schedule_approval("ScheduleRunNow", {"id": sid}):
                            return
                        threading.Thread(
                            target=_sched_run_background, args=(sid,), daemon=True
                        ).start()
                        return self._send_json({"ok": True, "started": True})
                    elif action == "update":
                        fields = {
                            k: body[k]
                            for k in (
                                "name",
                                "prompt",
                                "cron",
                                "every_minutes",
                                "daily_at",
                                "allow_scopes",
                                "max_turns",
                                "max_runtime_minutes",
                                "max_retries",
                            )
                            # Explicit None/"" checks: 0 is a legitimate value
                            # (e.g. max_retries=0) and must not be dropped.
                            if body.get(k) is not None and body.get(k) != ""
                        }
                        if "allow_scopes" in fields and isinstance(fields["allow_scopes"], list):
                            fields["allow_scopes"] = json.dumps(fields["allow_scopes"])
                        if not self._require_schedule_approval(
                            "ScheduleUpdate", {"id": sid, **fields}
                        ):
                            return
                        out = _run_async(ScheduleUpdateTool().execute(sid, **fields), timeout=30.0)
                    else:
                        return self._send_json({"error": f"unknown action: {action}"}, code=404)
                    if out.error:
                        return self._send_json({"error": out.text}, code=400)
                    return self._send_json({"ok": True, "result": out.text})
            return self._send_json({"error": f"not found: {path}"}, code=404)
        except Exception as exc:
            return self._send_json({"error": f"{type(exc).__name__}: {exc}"}, code=500)


# ── Trust dashboard (LuckyD 6.0 — "agentic with receipts") ──────────────────
_TRUST_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>LuckyD Trust Center</title>
<style>
  /* __BRAND_VARS__ */
  /* --warn is the one semantic token brand doesn't carry (risk levels). */
  :root{--warn:#d29922}
  *{box-sizing:border-box}
  body{margin:0;background:var(--ld-window);color:var(--ld-text);
  font:14px/1.5 system-ui,Segoe UI,Roboto,sans-serif;padding:0 0 60px}
  header{padding:14px 22px;background:var(--ld-panel);border-bottom:1px solid var(--ld-border);
  display:flex;align-items:center;gap:14px;position:sticky;top:0;z-index:5;flex-wrap:wrap}
  header b{color:var(--ld-accent);font-size:17px}
  .pill{font-size:11px;padding:2px 10px;border-radius:99px;
  background:var(--ld-panel2);color:var(--ld-ok);border:1px solid var(--ld-ok)}
  main{max-width:1100px;margin:0 auto;padding:20px}
  section{background:var(--ld-panel);border:1px solid var(--ld-border);border-radius:12px;
  padding:18px;margin-bottom:18px}
  h2{margin:0 0 4px;font-size:16px}
  .sub{color:var(--ld-muted);font-size:12.5px;margin:0 0 14px}
  .tablewrap{overflow-x:auto}
  table{width:100%;border-collapse:collapse;font-size:13px;min-width:520px}
  th{text-align:left;color:var(--ld-muted);font-weight:600;padding:8px;border-bottom:1px solid var(--ld-border)}
  td{padding:8px;border-bottom:1px solid var(--ld-border);vertical-align:top}
  select,input{background:var(--ld-window);border:1px solid var(--ld-border);color:var(--ld-text);
  border-radius:8px;padding:7px 10px;font:inherit}
  button{background:var(--ld-accent);color:#fff;border:0;border-radius:8px;padding:8px 16px;
  font:inherit;cursor:pointer;margin-right:8px}
  button:hover{filter:brightness(1.08)}
  button.deny{background:var(--ld-danger)}
  button.ghost{background:transparent;border:1px solid var(--ld-border);color:var(--ld-text)}
  button:disabled{opacity:.5}
  .risk{font-size:11px;padding:2px 8px;border-radius:99px;border:1px solid}
  .risk.high{color:var(--ld-danger);border-color:var(--ld-danger)}
  .risk.medium{color:var(--warn);border-color:var(--warn)}
  .risk.low{color:var(--ld-ok);border-color:var(--ld-ok)}
  .dec{font-size:11px;padding:2px 8px;border-radius:99px;background:var(--ld-window);border:1px solid var(--ld-border)}
  .dec.denied,.dec.blocked{color:var(--ld-danger);border-color:var(--ld-danger)}
  .dec.approved,.dec.executed,.dec.auto{color:var(--ld-ok)}
  .mono{font-family:ui-monospace,Consolas,monospace;font-size:12px;color:var(--ld-muted);
  word-break:break-all;max-width:420px}
  .appr{border:1px solid var(--warn);border-radius:10px;padding:14px;margin-bottom:12px;background:var(--ld-panel2)}
  .appr h3{margin:0 0 6px;font-size:14px}
  .row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
  .empty{color:var(--ld-muted);font-style:italic}
  .empty-card{background:var(--ld-panel2);border:1px dashed var(--ld-border);border-radius:12px;
  padding:26px 18px;text-align:center;color:var(--ld-muted);font-size:13.5px;line-height:1.6}
  .empty-card .big{font-size:26px;display:block;margin-bottom:6px}
  #toast{position:fixed;bottom:20px;left:50%;transform:translateX(-50%);background:var(--ld-panel);
  border:1px solid var(--ld-border);padding:10px 18px;border-radius:10px;display:none}
  @media (max-width:560px){
  main{padding:14px}section{padding:14px}header{padding:12px 14px}}
</style></head><body>
<header><b>&#9670; LuckyD Trust Center</b><span class="pill">agentic with receipts</span>
<span style="flex:1"></span>
<label class="sub" style="margin:0">Mode&nbsp;
<select id="mode" onchange="setMode(this.value)">
<option value="ask">Ask me</option><option value="auto">Auto-approve</option>
<option value="step-through">Step-through</option></select></label></header>
<main>
<section><h2>&#9203; Pending approvals</h2>
<p class="sub">The agent is waiting on these. Approve once, for this session, always for the scope, or always for the site.</p>
<div id="pending"><p class="empty">Loading&hellip;</p></div></section>
<section><h2>&#128274; What the agent can touch</h2>
<p class="sub">Permission scopes. "Ask" pauses for your approval, "Allow" runs freely, "Deny" blocks outright.</p>
<div class="tablewrap"><table><thead><tr><th>Scope</th><th>Tools</th><th>Policy</th></tr></thead>
<tbody id="scopes"><tr><td colspan="3" class="empty">Loading&hellip;</td></tr></tbody></table></div></section>
<section><h2>&#127760; Site rules</h2>
<p class="sub">Browser-control rules per website. "Allow" = the agent can drive this site without asking.</p>
<div id="sites"></div>
<div class="row" style="margin-top:10px"><input id="sitehost" placeholder="example.com" style="width:220px">
<button onclick="addSite()">Add allow rule</button></div></section>
<section><h2>&#129534; Audit log</h2>
<p class="sub" id="stats"></p>
<div class="row" style="margin-bottom:10px"><label class="sub" style="margin:0">Scope&nbsp;
<select id="fScope" onchange="loadAudit()"><option value="">all</option></select></label>
<label class="sub" style="margin:0">Decision&nbsp;
<select id="fDec" onchange="loadAudit()"><option value="">all</option>
<option>approved</option><option>denied</option><option>blocked</option>
<option>executed</option><option>auto</option></select></label>
<button class="ghost" onclick="loadAudit()">Refresh</button></div>
<div class="tablewrap"><table><thead><tr><th>Time</th><th>Tool</th><th>Scope</th><th>Risk</th><th>Decision</th><th>Detail</th></tr></thead>
<tbody id="audit"><tr><td colspan="6" class="empty">Loading&hellip;</td></tr></tbody></table></div></section>
</main><div id="toast"></div>
<script>
const $=id=>document.getElementById(id);
function toast(m){const t=$('toast');t.textContent=m;t.style.display='block';
setTimeout(()=>t.style.display='none',2500);}
async function api(path,body){const r=await fetch(path,{method:body?'POST':'GET',
headers:{'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined});
return r.json();}
function esc(s){return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
async function loadPending(){const d=await api('/api/approvals/pending');
const box=$('pending');
if(!d.pending.length){box.innerHTML='<div class="empty-card"><span class="big">🛋️</span>Nothing waiting.<br>The agent will pause here when it needs you.</div>';return;}
box.innerHTML=d.pending.map(p=>`<div class="appr"><h3>${esc(p.tool)} <span class="risk ${esc(p.risk)}">${esc(p.risk)}</span>
<span class="dec">${esc(p.scope)}</span></h3><div class="mono">${esc(p.summary)}</div>
<div class="row" style="margin-top:10px"><select id="rm-${esc(p.call_id)}">
<option value="once">Just once</option><option value="session">This session</option>
<option value="always">Always (${esc(p.scope)})</option>
<option value="site">Always on this site</option></select>
<button data-call="${esc(p.call_id)}" data-ok="1" onclick="resolve(this.dataset.call,true)">Approve</button>
<button class="deny" data-call="${esc(p.call_id)}" data-ok="0" onclick="resolve(this.dataset.call,false)">Deny</button></div></div>`).join('');}
async function resolve(id,ok){const r=await api('/api/approvals/resolve',
{call_id:id,approved:ok,remember:$('rm-'+id).value});
if(r.ok){toast(ok?'Approved':'Denied');loadPending();loadAudit();}else toast('Error: '+(r.error||'?'));}
async function loadScopes(){const d=await api('/api/trust/scopes');
$('mode').value=d.mode;
$('scopes').innerHTML=d.scopes.map(s=>`<tr><td><b>${esc(s.title)}</b><br>
<span class="sub">${esc(s.desc)}</span></td>
<td><span class="mono">${s.tools.length} tools</span><br>
<span class="sub">${esc(s.tools.slice(0,6).join(', '))}${s.tools.length>6?'&hellip;':''}</span></td>
<td><select data-scope="${esc(s.id)}" onchange="setScope(this.dataset.scope,this.value)">
${['ask','allow','deny'].map(p=>`<option ${p===s.policy?'selected':''}>${p}</option>`).join('')}
</select></td></tr>`).join('');
const fs=$('fScope');const cur=fs.value;
fs.innerHTML='<option value="">all</option>'+d.scopes.map(s=>`<option value="${esc(s.id)}">${esc(s.title)}</option>`).join('');
fs.value=cur;
$('sites').innerHTML=Object.entries(d.sites).map(([h,p])=>
`<span class="dec">${esc(h)}: ${esc(p)}</span> <button class="ghost" data-host="${esc(h)}" onclick="delSite(this.dataset.host)">remove</button> `).join('')
||'<div class="empty-card"><span class="big">🌐</span>No site rules yet.<br>Add an allow rule above to let the agent drive a site freely.</div>';}
async function setMode(m){const r=await api('/api/trust/policy',{action:'set_mode',mode:m});
toast(r.ok?'Mode updated':'Error: '+(r.error||'?'));}
async function setScope(s,p){const r=await api('/api/trust/policy',{action:'set_scope',scope:s,policy:p});
toast(r.ok?'Policy updated':'Error: '+(r.error||'?'));loadAudit();}
async function addSite(){const h=$('sitehost').value.trim();if(!h)return;
const r=await api('/api/trust/policy',{action:'set_site',host:h,policy:'allow'});
if(r.ok){$('sitehost').value='';loadScopes();}else toast('Error: '+(r.error||'?'));}
async function delSite(h){await api('/api/trust/policy',{action:'clear_site',host:h});loadScopes();}
async function loadAudit(){const s=$('fScope').value,d=$('fDec').value;
const q=new URLSearchParams({limit:100});if(s)q.set('scope',s);if(d)q.set('decision',d);
const r=await api('/api/audit?'+q);
$('stats').textContent=`${r.stats.total} events recorded · ${r.stats.denied} denied/blocked`;
$('audit').innerHTML=r.events.map(e=>`<tr><td class="mono">${esc(e.ts.slice(11,19))}</td>
<td><b>${esc(e.tool)}</b></td><td>${esc(e.scope)}</td>
<td><span class="risk ${e.risk}">${esc(e.risk)}</span></td>
<td><span class="dec ${esc(e.decision)}">${esc(e.decision)}</span></td>
<td class="mono">${esc(e.summary||JSON.stringify(e.args).slice(0,120))}</td></tr>`).join('')
||'<tr><td colspan="6"><div class="empty-card"><span class="big">🧾</span>No events yet.<br>Audit entries appear here as the agent works.</div></td></tr>';}
loadPending();loadScopes();loadAudit();setInterval(loadPending,2000);
</script></body></html>"""


# ── Schedules dashboard (LuckyD 6.0 — "works while you rest") ───────────────
_SCHEDULES_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>LuckyD — Scheduled Agents</title>
<style>
  /* __BRAND_VARS__ */
  *{box-sizing:border-box}
  body{margin:0;background:var(--ld-window);color:var(--ld-text);
  font:14px/1.5 system-ui,Segoe UI,Roboto,sans-serif;padding:24px 16px 60px}
  .wrap{max-width:960px;margin:0 auto}
  h1{font-size:22px;margin:0 0 6px}
  h1 .tick{color:var(--ld-accent)}
  h2{font-size:16px;margin:26px 0 10px}
  .card{background:var(--ld-panel);border:1px solid var(--ld-border);border-radius:12px;
  padding:16px;margin:10px 0}
  .muted{color:var(--ld-muted);font-size:13px}
  .tablewrap{overflow-x:auto}
  table{width:100%;border-collapse:collapse;font-size:13.5px;min-width:620px}
  th{text-align:left;color:var(--ld-muted);font-weight:600;padding:8px;border-bottom:1px solid var(--ld-border)}
  td{padding:10px 8px;border-bottom:1px solid var(--ld-border);vertical-align:top}
  button{background:var(--ld-panel2);color:var(--ld-text);border:1px solid var(--ld-border);
  border-radius:8px;padding:7px 14px;font:inherit;cursor:pointer;margin:2px}
  button:hover{border-color:var(--ld-accent)}
  button.primary{background:var(--ld-accent);border-color:var(--ld-accent);color:#fff}
  button.primary:hover{filter:brightness(1.08)}
  button.danger{background:transparent;border:1px solid var(--ld-danger);color:var(--ld-danger)}
  button:disabled{opacity:.5;cursor:default}
  input,select,textarea{background:var(--ld-window);border:1px solid var(--ld-border);
  color:var(--ld-text);border-radius:8px;padding:7px 10px;margin:3px 0;width:100%;font:inherit}
  textarea{height:70px;resize:vertical}
  input:focus,select:focus,textarea:focus{outline:none;border-color:var(--ld-accent)}
  label{display:block;font-size:12.5px;color:var(--ld-muted);margin-bottom:4px}
  .row{display:flex;gap:10px;flex-wrap:wrap}
  .row>div{flex:1;min-width:140px}
  .badge{display:inline-block;padding:2px 10px;border-radius:99px;font-size:12px;
  border:1px solid var(--ld-border);background:var(--ld-panel2);color:var(--ld-muted)}
  .badge.ok{color:var(--ld-ok);border-color:var(--ld-ok)}
  .badge.bad{color:var(--ld-danger);border-color:var(--ld-danger)}
  .badge.run{color:var(--ld-accent);border-color:var(--ld-accent)}
  #digest{display:none;border-left:4px solid var(--ld-accent2);background:var(--ld-panel2)}
  #digest .ok{color:var(--ld-ok);font-weight:700}
  #digest .warn{color:var(--ld-danger);font-weight:700}
  code{font-family:ui-monospace,Consolas,monospace;color:var(--ld-accent2);font-size:12.5px}
  .empty-card{background:var(--ld-panel2);border:1px dashed var(--ld-border);border-radius:12px;
  padding:26px 18px;text-align:center;color:var(--ld-muted);font-size:13.5px;line-height:1.6}
  .empty-card .big{font-size:26px;display:block;margin-bottom:6px}
  @media (max-width:560px){
  body{padding:16px 10px 48px}.card{padding:14px}.row>div{min-width:0;flex:1 1 100%}}
</style>
</head><body>
<div class="wrap">
<h1><span class="tick">⏰</span> Scheduled Agents</h1>
<p class="muted">Background agents that work while you rest. Unattended runs can never use shell, desktop, or system tools — every run is audit-logged.</p>
<div id="digest" class="card"></div>
<h2>New schedule</h2>
<div class="card">
<div class="row"><div><label>Name<input id="f_name" placeholder="morning flight check"></label></div>
<div><label>Kind<select id="f_kind"><option value="daily">daily at…</option><option value="cron">cron</option><option value="every">every N min</option></select></label></div>
<div><label>When<input id="f_when" placeholder="07:30"></label></div></div>
<label>Task prompt<textarea id="f_prompt" placeholder="What should the agent do each run?"></textarea></label>
<div class="row"><div><label>Scopes (comma-sep)<input id="f_scopes" value="read,network,memory"></label></div>
<div><label>Max turns<input id="f_turns" type="number" value="25"></label></div>
<div><label>Max minutes<input id="f_mins" type="number" value="10"></label></div>
<div><label>Retries<input id="f_retries" type="number" value="1"></label></div></div>
<button class="primary" onclick="createSched()">Create schedule</button>
<span id="createMsg" class="muted"></span>
<p class="muted">daily at → HH:MM (24h) · cron → 5 fields like <code>0 7 * * *</code> · every N min → number ≥ 5</p>
</div>
<h2>Schedules</h2>
<div id="scheds"></div>
<h2>Recent runs</h2>
<div id="runs" class="card muted">loading…</div>
</div>
<script>
async function api(p,o={}){const r=await fetch(p,{headers:{'Content-Type':'application/json'},...o});return r.json();}
function esc(s){return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
async function loadDigest(){const d=await api('/api/schedules/digest');const el=document.getElementById('digest');
if(d.runs&&d.runs.length){el.style.display='block';const bad=d.runs.filter(r=>r.status!=='ok').length;
el.innerHTML='<b>☀️ Morning digest:</b> '+d.runs.length+' run(s) since you last checked'+(bad?' — <b class="warn">'+bad+' need attention</b>.':' — <b class="ok">all good</b>.')+
d.runs.map(r=>'<div>'+(r.status==='ok'?'✅':'⚠️')+' <b>'+esc(r.schedule_name)+'</b> — '+esc(r.status)+': '+esc((r.summary||r.error||'').slice(0,160))+'</div>').join('')+
'<button class="primary" onclick="seenDigest()">Mark as read</button>';}else{el.style.display='none';}}
async function seenDigest(){await api('/api/schedules/digest/seen',{method:'POST'});loadDigest();}
async function loadScheds(){const d=await api('/api/schedules');const el=document.getElementById('scheds');
if(!d.schedules.length){el.innerHTML='<div class="empty-card"><span class="big">😴</span>No schedules yet.<br>Create one above — your agents will work while you rest.</div>';return;}
el.innerHTML='<div class="tablewrap"><table><tr><th>Name</th><th>When</th><th>Next run</th><th>Scopes</th><th>Last</th><th></th></tr>'+
d.schedules.map(s=>{const when=s.kind==='cron'?('cron '+esc(s.cron)):s.kind==='every'?('every '+s.every_minutes+'m'):('daily '+esc(s.daily_at));
return '<tr><td><b>'+esc(s.name)+'</b><br><span class="muted">'+esc(s.id)+'</span></td><td>'+when+'</td><td>'+esc(s.next_run_at||'—')+'</td><td class="muted">'+esc(s.allow_scopes.join(','))+'</td><td><span class="badge '+(s.last_status==='ok'?'ok':s.last_status?'bad':'idle')+'">'+esc(s.last_status||'never')+'</span> '+(s.enabled?'':'⏸️')+'</td><td>'+
(s.enabled?'<button data-sid="'+esc(s.id)+'" data-act="disable" onclick="act(this.dataset.sid,this.dataset.act)">Pause</button>':'<button data-sid="'+esc(s.id)+'" data-act="enable" onclick="act(this.dataset.sid,this.dataset.act)">Enable</button>')+
'<button data-sid="'+esc(s.id)+'" data-act="run" onclick="act(this.dataset.sid,this.dataset.act)">Run now</button>'+
'<button class="danger" data-sid="'+esc(s.id)+'" data-act="delete" onclick="act(this.dataset.sid,this.dataset.act)">Delete</button></td></tr>';}).join('')+'</table></div>';}
async function act(id,a){if(a==='delete'&&!confirm('Delete this schedule and its history?'))return;await api('/api/schedules/'+id+'/'+a,{method:'POST'});loadScheds();}
async function createSched(){const kind=document.getElementById('f_kind').value,when=document.getElementById('f_when').value.trim();
const body={name:document.getElementById('f_name').value,prompt:document.getElementById('f_prompt').value,kind,
allow_scopes:document.getElementById('f_scopes').value.split(',').map(s=>s.trim()).filter(Boolean),
max_turns:+document.getElementById('f_turns').value,max_runtime_minutes:+document.getElementById('f_mins').value,
max_retries:+document.getElementById('f_retries').value};
if(kind==='cron')body.cron=when;else if(kind==='every')body.every_minutes=+when;else body.daily_at=when;
const r=await api('/api/schedules',{method:'POST',body:JSON.stringify(body)});
document.getElementById('createMsg').textContent=r.error?('Error: '+r.error):'Created!';
if(!r.error)loadScheds();}
async function loadRuns(){const d=await api('/api/schedules/runs?limit=15');const el=document.getElementById('runs');
el.innerHTML=d.runs.length?d.runs.map(r=>'<div><span class="badge '+(r.status==='ok'?'ok':r.status==='running'?'run':'bad')+'">'+esc(r.status)+'</span> <b>'+esc(r.schedule_name)+'</b> <span class="muted">'+esc(r.started_at||'')+' · '+Math.round(r.duration_sec||0)+'s · attempt '+r.attempt+'</span><br>'+esc((r.summary||r.error||'').slice(0,220))+'</div>').join(''):'<div class="empty-card"><span class="big">🌙</span>No runs yet.<br>Finished runs show up here with their summaries.</div>';}
loadDigest();loadScheds();loadRuns();setInterval(()=>{loadScheds();loadRuns();},15000);
</script></body></html>"""


# ── minimal HQ landing page ──────────────────────────────────────────────────
_HQ_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>LuckyD HQ</title>
<style>
  /* __BRAND_VARS__ */
  *{box-sizing:border-box}
  body{margin:0;background:var(--ld-window);color:var(--ld-text);
  font:600 14px/1.5 system-ui,Segoe UI,Roboto,sans-serif;display:flex;flex-direction:column;height:100vh}
  header{padding:12px 18px;background:var(--ld-panel);border-bottom:1px solid var(--ld-border);
  display:flex;align-items:center;gap:10px}
  header b{color:var(--ld-accent)}
  .pill{font-size:11px;padding:2px 8px;border-radius:99px;
  background:var(--ld-panel2);color:var(--ld-ok);border:1px solid var(--ld-ok)}
  #chat{flex:1;overflow-y:auto;padding:18px;display:flex;flex-direction:column;gap:12px}
  .msg{max-width:80%;padding:10px 14px;border-radius:12px;white-space:pre-wrap;word-wrap:break-word}
  .user{align-self:flex-end;background:var(--ld-accent);color:#fff;border-bottom-right-radius:4px}
  .agent{align-self:flex-start;background:var(--ld-panel);border:1px solid var(--ld-border);border-bottom-left-radius:4px}
  .agent.thinking{color:var(--ld-muted);font-style:italic}
  #bar{display:flex;gap:10px;padding:14px;background:var(--ld-panel);border-top:1px solid var(--ld-border)}
  #in{flex:1;background:var(--ld-window);border:1px solid var(--ld-border);color:var(--ld-text);
  border-radius:8px;padding:11px 13px;font:inherit;resize:none}
  #in:focus{outline:none;border-color:var(--ld-accent)}
  button{background:var(--ld-accent);color:#fff;border:0;border-radius:8px;padding:0 20px;
  font:inherit;cursor:pointer}button:disabled{opacity:.5;cursor:default}
  .dim{color:var(--ld-muted);font-size:12px}
  @media (max-width:560px){.msg{max-width:94%}#chat{padding:12px}#bar{padding:10px}}
</style></head><body>
<header><b>&#9670; LuckyD HQ</b><span class="pill">live source</span></header>
<div id="chat"><div class="msg agent">Online &mdash; ready to help. Ask me to
build, fix, or explore.</div></div>
<form id="bar"><textarea id="in" rows="1" placeholder="Message&hellip;"></textarea>
<button id="send" type="submit">Send</button></form>
<script>
const chat=document.getElementById('chat'),inp=document.getElementById('in'),
btn=document.getElementById('send');
function add(cls,text){const d=document.createElement('div');d.className='msg '+cls;
d.textContent=text;chat.appendChild(d);chat.scrollTop=chat.scrollHeight;return d;}
// Auth: HttpOnly luckyd_hq session cookie, sent automatically (4.0).
document.getElementById('bar').addEventListener('submit',async e=>{e.preventDefault();
const t=inp.value.trim();if(!t)return;inp.value='';add('user',t);btn.disabled=true;
const thinking=add('agent','\\u2026');thinking.classList.add('thinking');
try{const r=await fetch('/api/chat',{method:'POST',
headers:{'Content-Type':'application/json'},body:JSON.stringify({task:t})});
const d=await r.json();thinking.classList.remove('thinking');thinking.textContent=d.result||d.response||d.error||'(no reply)';}
catch(err){thinking.classList.remove('thinking');thinking.textContent='Error: '+err.message;}finally{btn.disabled=false;inp.focus();}});
</script></body></html>"""


def main() -> None:
    ap = argparse.ArgumentParser(description="LuckyD Code Harness HQ web server")
    ap.add_argument("--web", action="store_true", help="accepted for exe CLI parity")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--host", default="127.0.0.1")
    args, _ = ap.parse_known_args()

    # Wire the same tiered approval system the CLI uses (core/approval_hook.py)
    # so this entry point isn't the one path that bypasses it. Previously
    # nothing ever called register_plugin() here, so ApprovalHook never even
    # loaded for this server — Bash/Write/Git ran with zero gating. The legacy
    # blanket auto_approve_all bypass is inert since 6.1: approvals follow the
    # trust policy (ask by default); the token+Origin checks above gate access
    # to this server, and pending approvals are resolved via /trust.
    # origin="browser": every task this server runs was originated from
    # the browser UI, so consequential calls always ask individually
    # (Task 2). The CLI constructs its hook with the default "cli".
    hook = ApprovalHook(session_id="web-hq", origin="browser")
    # OS sandbox gate: same refusal-before-approval ordering as the CLI.
    from core.sandbox_policy import SandboxHook

    register_plugin(SandboxHook())
    register_plugin(hook)
    register_plugin(AuditHook(session_id="web-hq"))
    global _APPROVAL_HOOK
    _APPROVAL_HOOK = hook

    # Eagerly import agent so all ~98 tools register before the first request.
    try:
        import agent  # noqa: F401
    except Exception as exc:
        print(f"  [warn] tool registration failed: {exc}")

    # Beast: warm the provider-health imports so the first /api/providers
    # request doesn't pay ~0.5s of lazy-import stat storms. list_providers()
    # keeps its in-function lazy imports (fast `import core.providers` for
    # the CLI); the long-lived server just pays them once here. The Ollama
    # probe also warms httpx's HTTP backend (httpcore/h11 import lazily on
    # the first real request, not on `import httpx`).
    try:
        from core import cline_credit, free_rotation, last_working  # noqa: F401
        from core.providers import list_providers  # noqa: F401

        free_rotation._ollama_reachable()  # result ignored; warms httpx stack
    except Exception as exc:
        print(f"  [warn] provider warmup failed: {exc}")

    # Start the scheduled-agents daemon (LuckyD 6.0 — "works while you rest").
    try:
        from core.schedule_daemon import get_service

        get_service()
        print("  scheduler daemon: running (see /schedules)")
    except Exception as exc:
        print(f"  [warn] scheduler failed to start: {exc}")

    # Recover the durable task registry: tasks left running/queued by a
    # previous process are marked failed so the UI stops polling them.
    _load_tasks()

    server = ThreadingHTTPServer((args.host, args.port), HQHandler)
    server.daemon_threads = True
    print(f"LuckyD Code HQ (live source) on http://{args.host}:{args.port}")
    print(f"  tools registered: {registry.count}")
    print(f"  auth token: {_TOKEN_PATH}")
    print("  (send Authorization: Bearer <token> or use the in-browser HQ session cookie)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        _LOOP.call_soon_threadsafe(_LOOP.stop)


if __name__ == "__main__":
    main()
