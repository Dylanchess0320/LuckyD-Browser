"""LuckyD Harness Bridge — connects the browser to the luckyd-code.exe backend.

The exe (`luckyd-code.exe --web --port 8000`) exposes a FastAPI server with
98 tools, a memory graph, LSP, sessions, orchestration and background tasks.
This client lets the browser's AI sidebar route agent tasks through that
backend while the browser keeps using its own LLM providers (Kimi, Claude,
local Ollama, …) for chat and tab-driving.

Discovery: host/port honor LUCKYDHOST / LUCKYDPORT (the same env vars the
CLI's tools/harness_tool.py uses). The exe path honors LUCKYD_EXE, then
falls back to the repo root and to the folder of a frozen browser exe.

Robustness notes:
  * Every HTTP call builds a FRESH httpx.AsyncClient. A long-lived client
    binds to whichever asyncio event loop created it, and this bridge is
    used from several loops (the sidebar's harness worker, the app's boot
    thread…) — reusing one across loops crashes
    the second task with "Event loop is closed".
  * Process spawn is guarded by a threading lock so two workers can never
    start duplicate exes.
  * A stale (version-mismatched) harness holding the port is replaced
    automatically — graceful ``/api/shutdown``, then a verified-PID
    terminate — instead of failing startup (the orphaned-previous-version
    case, e.g. an installer that killed the browser but not its python
    harness child).
  * The HQ token is read from the install root first: a backend exe in
    ``_internal/`` uses the install root as its project dir (its
    ``.luckyd-code/hq_token`` lives there), not ``_internal/`` itself.
  * HarnessSupervisor wraps a shared bridge for the whole app: health
    probes, cached status for the UI, and background (non-blocking) start.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx

_HOST = os.environ.get("LUCKYDHOST", "127.0.0.1")
_PORT = int(os.environ.get("LUCKYDPORT", "8000") or 8000)


def _app_version() -> str:
    """Current browser/agent version, used to reject stale harness servers."""
    try:
        from browser import __version__

        return str(__version__)
    except Exception:
        return ""


def _is_stale(server_version: str) -> bool:
    """True when a reachable harness must be rejected instead of adopted.

    A ``/health`` answer with no ``version`` field is a harness left behind by
    an older release (pre-10.7.8 never reported one) — reject it exactly like
    a version mismatch instead of silently talking to it.
    """
    if not server_version:
        return True
    expected = _app_version()
    return bool(expected and server_version != expected)


def _stale_message(base: str, server_version: str, server_pid: int) -> str:
    """Actionable rejection text for a stale/legacy harness holding the port."""
    if server_version:
        who = f"a stale LuckyD HQ backend (v{server_version}, PID {server_pid or '?'})"
    else:
        who = "a LuckyD HQ backend left behind by an older LuckyD version"
    return (
        f"{who} is already using {base}. "
        "Close the old LuckyD Browser/harness process (or reboot) and retry."
    )


def _terminate_verified_harness_pid(pid: int, port: int) -> bool:
    """Force-stop a stale harness by PID — only for a *verified* harness proc.

    The PID comes from the unauthenticated ``/health`` reply, so never trust
    it blindly: the process must exist and its command line must look like a
    LuckyD harness (luckyd-code / luckyd-harness / web_server) pinned to this
    port (or with no explicit ``--port`` at all). Anything else is refused
    and the caller falls back to the manual "close the old process" message.
    """
    if not pid or pid == os.getpid():
        return False
    try:
        import psutil
    except Exception:
        return False
    try:
        proc = psutil.Process(pid)
        cmdline = [str(a) for a in proc.cmdline()]
    except Exception:
        return False
    lowered = [a.lower() for a in cmdline]
    if not any(
        mark in " ".join(lowered) for mark in ("luckyd-code", "luckyd-harness", "web_server")
    ):
        return False
    for i, arg in enumerate(lowered):
        if arg == "--port" and i + 1 < len(lowered) and lowered[i + 1] != str(port):
            return False
        if arg.startswith("--port=") and arg.split("=", 1)[1] != str(port):
            return False
    with contextlib.suppress(Exception):
        proc.terminate()
    try:
        proc.wait(timeout=2.0)
        return True
    except Exception:
        pass
    with contextlib.suppress(Exception):
        proc.kill()
        proc.wait(timeout=2.0)
        return True
    return False


def _terminate_process_tree(pid: int) -> None:
    """Terminate a process tree (Windows): ``taskkill /T`` walks children.

    A frozen ``luckyd-code.exe`` is a PyInstaller bootloader parent with
    the actual server as its child; ``Popen.terminate()`` hits only the
    parent and orphans the serving child (still holding :8000) — observed
    live with the 11.2.0 build. No-op off Windows and failure-tolerant.
    """
    if sys.platform != "win32" or not pid:
        return
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with contextlib.suppress(Exception):
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
            timeout=10,
            check=False,
        )


# One exe per machine — guards Popen across threads/workers.
_SPAWN_LOCK = threading.Lock()


def _find_exe() -> Path | None:
    """Locate the harness backend: env override, frozen exe, then live-source launcher.

    The frozen ``luckyd-code.exe`` is preferred: it is fully self-contained (no
    Python needed on the machine) and, as of this build, embeds the FIXED
    ``core/llm_client.py`` — the ``Illegal header value b'Bearer '`` crash is
    gone. The live-source launcher (``luckyd-harness.py`` → ``web_server.py``)
    remains as a developer fallback for running against a live checkout.
    """
    candidates = []
    override = os.environ.get("LUCKYD_EXE", "").strip()
    if override:
        candidates.append(Path(override))
    # Repo root: browser/browser_core/harness_bridge.py → ../../..
    repo_root = Path(__file__).resolve().parent.parent.parent
    frozen = getattr(sys, "frozen", False)
    if frozen:
        # PyInstaller extracts to _internal/ beside the exe; prefer the exe
        # shipped with THIS browser build over any leftover file beside it.
        # _internal MUST come first: upgrades from pre-_internal layouts
        # leave a stale root luckyd-code.exe behind, and root-first made
        # the 11.0 browser silently spawn the old backend (2026-12-09).
        base_dir = Path(sys.executable).resolve().parent
        candidates.append(base_dir / "_internal" / "luckyd-code.exe")
        candidates.append(base_dir / "_internal" / "luckyd-harness.py")
        candidates.append(base_dir / "luckyd-code.exe")
        candidates.append(base_dir / "luckyd-harness.py")
    else:
        # Live checkout: run current source, never a stale repo-root exe left
        # behind by an older build.
        candidates.append(repo_root / "luckyd-harness.py")
        candidates.append(repo_root / "luckyd-code.exe")
    for path in candidates:
        if path.exists():
            return path
    return None


def _python_executable() -> str:
    """Interpreter for .py launchers. A frozen exe is NOT Python.

    In a source checkout this is sys.executable. In a frozen browser it
    is LUCKYD_PYTHON, else whatever `python`/`python3`/`py` resolves on
    PATH. Raises FileNotFoundError instead of spawning the browser exe
    with a .py argument (which can only fail confusingly).
    """
    if not getattr(sys, "frozen", False):
        return sys.executable
    override = os.environ.get("LUCKYD_PYTHON", "").strip()
    if override:
        return override
    found = shutil.which("python") or shutil.which("python3") or shutil.which("py")
    if found:
        return found
    raise FileNotFoundError(
        "frozen browser cannot run a .py harness launcher — no Python "
        "interpreter found. Set LUCKYD_PYTHON to one, or install "
        "luckyd-code.exe next to the browser."
    )


def _hq_token() -> str:
    """Return the local HQ bearer token without ever exposing it to the UI.

    ``web_server.py`` creates this file alongside the harness executable.  The
    browser process is separate from that executable, so it must read the same
    per-install token before calling protected ``/api/*`` endpoints.  Health
    is intentionally public, which previously masked this missing-auth bug:
    startup looked successful but every real agent request received HTTP 401.
    """
    override = os.environ.get("LUCKYD_HQ_TOKEN", "").strip()
    if override:
        return override

    paths: list[Path] = []
    executable = _find_exe()
    if executable is not None:
        # Current server (config._project_dir): a backend exe shipped in
        # _internal/ uses the INSTALL ROOT as its project dir, so it writes
        # <root>/.luckyd-code/hq_token — check that first. Root-first also
        # matters on upgrade machines where a stale _internal token from a
        # pre-53b070d server (whose PROJECT_DIR was _internal) still lingers
        # and would 401 against the current backend.
        if executable.parent.name.casefold() == "_internal":
            paths.append(executable.parent.parent / ".luckyd-code" / "hq_token")
        paths.append(executable.parent / ".luckyd-code" / "hq_token")

    # Source checkout fallback.  In a frozen browser this also resolves to
    # ``_internal/.luckyd-code/hq_token`` (the legacy _internal location).
    paths.append(Path(__file__).resolve().parent.parent.parent / ".luckyd-code" / "hq_token")
    if getattr(sys, "frozen", False):
        install_root = Path(sys.executable).resolve().parent
        paths.append(install_root / ".luckyd-code" / "hq_token")
        paths.append(install_root / "_internal" / ".luckyd-code" / "hq_token")

    seen: set[Path] = set()
    for path in paths:
        if path in seen:
            continue
        seen.add(path)
        try:
            token = path.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if token:
            return token
    return ""


class HarnessBridge:
    """Async client for the luckyd-code.exe harness server."""

    def __init__(self, host: str | None = None, port: int | None = None):
        self.host = host or _HOST
        self.port = int(port or _PORT)
        self.base = f"http://{self.host}:{self.port}"
        self._harness_proc: subprocess.Popen | None = None
        self._connected = False
        self.server_version = ""
        self.server_pid = 0
        self.stale = False

    @property
    def connected(self) -> bool:
        return self._connected

    # ── lifecycle ─────────────────────────────────────────────────────
    async def connect(self, timeout: float = 10.0) -> bool:
        """Check reachability and whether the responding harness matches this build."""
        try:
            async with httpx.AsyncClient() as client:
                r = await client.get(f"{self.base}/health", timeout=min(3.0, timeout))
                r.raise_for_status()
                info = r.json() if "application/json" in r.headers.get("content-type", "") else {}
            self._connected = True
            self.server_version = str(info.get("version") or "") if isinstance(info, dict) else ""
            self.server_pid = int(info.get("pid") or 0) if isinstance(info, dict) else 0
            self.stale = _is_stale(self.server_version)
        except Exception:
            self._connected = False
            self.server_version = ""
            self.server_pid = 0
            self.stale = False
        return self._connected

    async def _wait_until_down(self, timeout: float = 3.0) -> bool:
        """Poll /health until the server stops answering (or time out)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not await self.connect(timeout=1.0):
                return True
            await asyncio.sleep(0.25)
        return not await self.connect(timeout=1.0)

    async def _replace_stale_server(self, wait_timeout: float = 3.0) -> bool:
        """Clear the stale harness holding our port so start() can respawn.

        Graceful first — the authenticated ``/api/shutdown`` the server
        already supports — then a verified-PID terminate for orphans whose
        token file an upgrade wiped (the 11.1.0-installer case: the old
        python harness survived because the installer only taskkills the
        browser and luckyd-code.exe, and /api/shutdown just 401s).
        Returns True when the port is free for our own backend to take.
        """
        pid = self.server_pid
        with contextlib.suppress(Exception):
            await self.shutdown_server()
        if await self._wait_until_down(wait_timeout):
            return True
        if _terminate_verified_harness_pid(pid, self.port):
            return await self._wait_until_down(wait_timeout)
        return False

    async def start(self, wait: bool = True, timeout: float = 20.0) -> bool:
        """Launch the harness exe if it isn't already serving. True when up."""
        if await self.connect(timeout=3.0):
            if not self.stale:
                return True
            stale_version, stale_pid = self.server_version, self.server_pid
            if not await self._replace_stale_server():
                raise RuntimeError(_stale_message(self.base, stale_version, stale_pid))
        exe = _find_exe()
        if exe is None:
            raise FileNotFoundError(
                "harness backend not found — set LUCKYD_EXE or start it "
                "manually: python web_server.py --web --port 8000"
            )
        with _SPAWN_LOCK:
            # Re-check inside the lock: another worker may have started it.
            if await self.connect(timeout=1.5):
                if not self.stale:
                    return True
                stale_version, stale_pid = self.server_version, self.server_pid
                if not await self._replace_stale_server():
                    raise RuntimeError(_stale_message(self.base, stale_version, stale_pid))
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
            # A .py launcher must be run through the Python interpreter; a
            # frozen .exe runs directly. Under a frozen browser,
            # sys.executable is the browser itself — never use it here.
            cmd = [_python_executable(), str(exe)] if exe.suffix.lower() == ".py" else [str(exe)]
            self._harness_proc = subprocess.Popen(
                [*cmd, "--web", "--port", str(self.port), "--host", self.host],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
            )
        if not wait:
            return False
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._harness_proc.poll() is not None:
                break  # died on startup (bad args, missing key, …)
            if await self.connect(timeout=2.0):
                return True
            await asyncio.sleep(0.5)
        return await self.connect(timeout=2.0)

    async def stop(self) -> None:
        """Terminate the exe only if THIS bridge started it."""
        if self._harness_proc is not None:
            proc = self._harness_proc
            self._harness_proc = None
            # Frozen backend = PyInstaller parent + serving child; killing
            # only the direct process leaves the server orphaned on :8000.
            _terminate_process_tree(proc.pid)
            with contextlib.suppress(Exception):
                proc.terminate()
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(Exception):
                    proc.kill()
            except Exception:
                pass  # wait itself failed; _connected is cleared below regardless
        self._connected = False

    async def shutdown_server(self) -> bool:
        """Ask a harness we did not spawn to stop gracefully (new versions only)."""
        try:
            await self._post("/api/shutdown", timeout=3.0)
            self._connected = False
            return True
        except Exception:
            return False

    async def close(self) -> None:
        await self.stop()

    # ── low-level helpers ─────────────────────────────────────────────
    async def _get(self, path: str, timeout: float = 10.0):
        async with httpx.AsyncClient() as client:
            r = await client.get(f"{self.base}{path}", headers=self._headers(), timeout=timeout)
            r.raise_for_status()
            if "application/json" in r.headers.get("content-type", ""):
                return r.json()
            return r.text

    async def _post(self, path: str, body: dict | None = None, timeout: float = 30.0):
        async with httpx.AsyncClient() as client:
            r = await client.post(
                f"{self.base}{path}",
                json=body or {},
                headers={"Content-Type": "application/json", **self._headers()},
                timeout=timeout,
            )
            r.raise_for_status()
            if "application/json" in r.headers.get("content-type", ""):
                return r.json()
            return r.text

    @staticmethod
    def _headers() -> dict[str, str]:
        """Authentication headers for protected harness routes."""
        token = _hq_token()
        return {"Authorization": f"Bearer {token}"} if token else {}

    # ── capabilities ──────────────────────────────────────────────────
    async def list_tools(self) -> list:
        data = await self._get("/api/tools")
        if isinstance(data, dict):
            items = data.get("tools", data.get("data", []))
            return list(items) if isinstance(items, list) else []
        return data if isinstance(data, list) else []

    async def list_models(self):
        return await self._get("/api/models")

    async def list_files(self):
        return await self._get("/api/files")

    async def read_file(self, path: str) -> str:
        data = await self._post("/api/read-file", {"path": path})
        if isinstance(data, dict):
            return data.get("content", json.dumps(data))
        return str(data)

    async def write_file(self, path: str, content: str):
        return await self._post("/api/write-file", {"path": path, "content": content})

    async def search_memory(self, query: str):
        try:
            return await self._get(f"/api/brain/search?q={query}")
        except Exception:
            return await self._post("/api/brain/search", {"query": query})

    async def get_memory_stats(self):
        try:
            return await self._get("/api/brain/stats")
        except Exception:
            return await self._get("/api/brain")

    async def list_tasks(self):
        return await self._get("/api/tasks")

    async def get_settings(self):
        return await self._get("/api/settings")

    async def get_cost(self):
        return await self._get("/api/cost")

    # ── agent execution ───────────────────────────────────────────────
    async def orchestrate(self, task: str, mode: str = "smart"):
        """Blocking researcher→coder→reviewer pipeline."""
        return await self._post("/api/orchestrate", {"task": task, "mode": mode}, timeout=300.0)

    async def parallel(self, task: str):
        return await self._post("/api/parallel", {"task": task}, timeout=300.0)

    async def start_background(self, task: str) -> str:
        """Kick off a background task; returns its task_id."""
        data = await self._post("/api/background/start", {"task": task}, timeout=30.0)
        if isinstance(data, dict):
            task_id = data.get("task_id") or data.get("id")
            if task_id:
                return str(task_id)
        raise RuntimeError(f"unexpected background-start response: {data!r}")

    async def background_status(self, task_id: str) -> dict:
        data = await self._get(f"/api/background/status/{task_id}", timeout=10.0)
        return data if isinstance(data, dict) else {}

    async def background_result(self, task_id: str):
        return await self._get(f"/api/background/result/{task_id}", timeout=30.0)

    async def pending_approvals(self) -> list:
        """Approvals parked in the harness ApprovalHook (elsewhere: HQ /trust).

        Lets the sidebar surface them where the user actually is; without
        this the task simply sat in "running" until the 300s approval
        timeout denied it.
        """
        data = await self._get("/api/approvals/pending", timeout=10.0)
        if isinstance(data, dict):
            pending = data.get("pending")
            return pending if isinstance(pending, list) else []
        return []

    async def resolve_approval(self, call_id: str, approved: bool, remember: str = "once") -> bool:
        """Answer a pending approval. `remember` is always "once" from the
        sidebar: consequential actions get no always-allow."""
        data = await self._post(
            "/api/approvals/resolve",
            {"call_id": call_id, "approved": bool(approved), "remember": remember},
            timeout=10.0,
        )
        return bool(isinstance(data, dict) and data.get("ok"))

    async def list_background(self) -> list:
        """All background tasks the harness knows about (the registry)."""
        data = await self._get("/api/background", timeout=10.0)
        if isinstance(data, dict):
            return data.get("tasks", [])
        return data if isinstance(data, list) else []

    async def find_background_task(self, task_id: str) -> dict | None:
        """Look up a task in the registry — a fallback for when the direct
        /status route 404s (e.g. a harness restart wiped its in-memory dict)."""
        try:
            for task in await self.list_background():
                if isinstance(task, dict) and task.get("id") == task_id:
                    return task
        except Exception:
            pass
        return None

    # ── introspection ─────────────────────────────────────────────────
    async def get_endpoints(self) -> list[str]:
        spec = await self._get("/openapi.json")
        eps = []
        for path, methods in spec.get("paths", {}).items():
            for method in methods:
                eps.append(f"{method.upper()} {path}")
        return sorted(eps)


class HarnessSupervisor:
    """App-wide owner of the harness backend: one shared bridge, cached
    status for the UI, and thread-safe background start.

    The browser uses a single supervisor (created by BrowserApp) so the
    sidebar and the dashboard all see the same state.
    Every method is safe to call from any thread; none touch Qt.
    """

    def __init__(self, bridge: HarnessBridge | None = None):
        self.bridge = bridge or HarnessBridge()
        self.last: dict = {
            "up": False,
            "starting": False,
            "error": None,
            "tools": None,
            "version": "",
            "pid": 0,
            "stale": False,
        }
        self._start_lock = threading.Lock()

    @property
    def url(self) -> str:
        return self.bridge.base

    # ── probing (sync, fast, any thread) ──────────────────────────────
    def probe(self, timeout: float = 1.2) -> dict:
        """Quick /health probe; refreshes the cached status and returns it."""
        up = False
        info: dict = {}
        try:
            r = httpx.get(f"{self.url}/health", timeout=timeout)
            up = r.status_code == 200
            if up:
                try:
                    parsed = r.json()
                except Exception:
                    parsed = None
                info = parsed if isinstance(parsed, dict) else {}
        except Exception:
            up = False
        self.last["up"] = up
        self.bridge.server_version = str(info.get("version") or "")
        self.bridge.server_pid = int(info.get("pid") or 0)
        self.bridge.stale = up and _is_stale(self.bridge.server_version)
        self.last["version"] = self.bridge.server_version
        self.last["pid"] = self.bridge.server_pid
        self.last["stale"] = self.bridge.stale
        if not up:
            self.last["tools"] = None
        return self.status()

    def status(self) -> dict:
        """Last known state (no network) plus the harness base URL."""
        return dict(self.last, url=self.url)

    # ── starting ──────────────────────────────────────────────────────
    def start_blocking(self, timeout: float = 25.0) -> tuple[bool, str]:
        """Start the exe and wait for /health. Returns (ok, error_message).

        Runs its own asyncio loop — call from a worker thread, never the
        GUI thread.
        """
        with self._start_lock:
            self.last["starting"] = True
            self.last["error"] = None
            try:
                ok = asyncio.run(self.bridge.start(timeout=timeout))
                self.last["version"] = self.bridge.server_version
                self.last["pid"] = self.bridge.server_pid
                self.last["stale"] = self.bridge.stale
                if ok:
                    self.last["up"] = True
                    try:
                        tools = asyncio.run(self.bridge.list_tools())
                        self.last["tools"] = len(tools) if tools else None
                    except Exception:
                        self.last["tools"] = None
                else:
                    self.last["up"] = False
                    self.last["error"] = (
                        "the harness process started but did not answer "
                        f"/health on {self.url} within {int(timeout)}s"
                    )
                return ok, (self.last["error"] or "")
            except RuntimeError as exc:
                self.last["up"] = False
                self.last["stale"] = True
                self.last["error"] = str(exc)
                return False, str(exc)
            except FileNotFoundError as exc:
                self.last["up"] = False
                self.last["error"] = str(exc)
                return False, str(exc)
            except Exception as exc:  # never let the boot thread die silently
                self.last["up"] = False
                self.last["error"] = f"{type(exc).__name__}: {exc}"
                return False, self.last["error"]
            finally:
                self.last["starting"] = False

    def stop_blocking(self) -> None:
        """Terminate the harness if this app spawned it (called on app quit)."""
        with self._start_lock:
            with contextlib.suppress(Exception):
                asyncio.run(self.bridge.stop())
            self.last["up"] = False
            self.last["starting"] = False
            self.last["tools"] = None

    def ensure_started(self, timeout: float = 25.0, force: bool = False) -> None:
        """Kick off a background start (idempotent — returns immediately).

        ``force=True`` skips the health probe and clears the last error.
        """
        if self.last.get("starting"):
            return
        if force:
            self.last["error"] = None
        elif self.probe()["up"] and not self.last.get("stale"):
            return
        # Set synchronously so concurrent callers don't spawn duplicate
        # boot threads before the worker gets scheduled.
        self.last["starting"] = True

        def _work() -> None:
            self.start_blocking(timeout=timeout)

        threading.Thread(target=_work, name="harness-boot", daemon=True).start()
