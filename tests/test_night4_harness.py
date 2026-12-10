"""Night-4 browser-core audit: harness_bridge.py round 1.

No dedicated tests existed. Covers exe discovery, the HQ token lookup,
HarnessBridge HTTP plumbing (mocked httpx.AsyncClient), the response
normalizers (list_tools/read_file/background_status), the background-task
registry fallback, and HarnessSupervisor's probing / background-start
logic. No network, no exe spawned.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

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

_REPO_ROOT = Path(__file__).resolve().parent.parent
_BROWSER_DIR = _REPO_ROOT / "browser"
if str(_BROWSER_DIR) not in sys.path:
    sys.path.append(str(_BROWSER_DIR))
if str(_REPO_ROOT) not in sys.path:
    sys.path.append(str(_REPO_ROOT))

import browser_core.harness_bridge as hb
from browser_core.harness_bridge import HarnessBridge, HarnessSupervisor

# ── fake httpx.AsyncClient ───────────────────────────────────────────


class _Resp:
    def __init__(self, payload, status=200, content_type="application/json"):
        self._payload = payload
        self.status_code = status
        self.headers = {"content-type": content_type}

    def json(self):
        return self._payload

    @property
    def text(self):
        return str(self._payload)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise Exception(f"HTTP {self.status_code}")


class _Client:
    """Async context manager stubbing httpx.AsyncClient."""

    def __init__(self, get_map=None, post_map=None, fail=False):
        self.get_map = get_map or {}
        self.post_map = post_map or {}
        self.fail = fail
        self.get_calls = []
        self.post_calls = []
        self.headers_seen = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, url, **kw):
        self.get_calls.append(url)
        self.headers_seen.append(kw.get("headers", {}))
        if self.fail:
            raise ConnectionError("refused")
        return self.get_map.get(url, _Resp({"ok": True}))

    async def post(self, url, **kw):
        self.post_calls.append((url, kw.get("json")))
        self.headers_seen.append(kw.get("headers", {}))
        if self.fail:
            raise ConnectionError("refused")
        return self.post_map.get(url, _Resp({"ok": True}))


def _patch_client(monkeypatch, client):
    monkeypatch.setattr(hb.httpx, "AsyncClient", lambda *a, **k: client)


# ── exe discovery / token lookup ─────────────────────────────────────


def test_find_exe_honors_env_override(tmp_path, monkeypatch) -> None:
    exe = tmp_path / "luckyd-code.exe"
    exe.write_bytes(b"fake")
    monkeypatch.setenv("LUCKYD_EXE", str(exe))
    assert hb._find_exe() == exe


def test_find_exe_missing_override_and_nothing_present(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("LUCKYD_EXE", str(tmp_path / "nope.exe"))
    # LUCKYD_EXE missing; repo candidates don't exist in this env either —
    # if the repo checkout actually contains one, accept it but only as a file.
    found = hb._find_exe()
    assert found is None or found.exists()


def test_hq_token_env_override(monkeypatch) -> None:
    monkeypatch.setenv("LUCKYD_HQ_TOKEN", "tok-123")
    assert hb._hq_token() == "tok-123"


def test_hq_token_empty_when_nothing_configured(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("LUCKYD_HQ_TOKEN", raising=False)
    monkeypatch.setattr(hb, "_find_exe", lambda: None)
    # Point the repo-root fallback lookup at an empty tmp dir (the real
    # checkout may carry a per-install token file we must not read). Nest
    # two levels deep: the fallback is __file__.parent.parent.parent, so a
    # shallow tmp file under a repo-local basetemp would land on the repo's
    # own .luckyd-code/hq_token and leak the real token into the test.
    monkeypatch.setattr(hb, "__file__", str(tmp_path / "a" / "b" / "harness_bridge.py"))
    assert hb._hq_token() == ""


def _internal_layout(tmp_path, root_token=None, legacy_token=None):
    """Fake frozen layout: backend exe in _internal/, tokens beside it/root."""
    internal = tmp_path / "_internal"
    internal.mkdir(parents=True)
    exe = internal / "luckyd-code.exe"
    exe.write_bytes(b"fake")
    if root_token is not None:
        root_dir = tmp_path / ".luckyd-code"
        root_dir.mkdir(parents=True)
        (root_dir / "hq_token").write_text(root_token)
    if legacy_token is not None:
        legacy_dir = internal / ".luckyd-code"
        legacy_dir.mkdir(parents=True, exist_ok=True)
        (legacy_dir / "hq_token").write_text(legacy_token)
    return exe


def test_hq_token_prefers_install_root_for_internal_exe(monkeypatch, tmp_path) -> None:
    """config._project_dir() is the install root for _internal exes, so the
    current backend's token lives at <root>/.luckyd-code — a lingering legacy
    _internal token (pre-53b070d servers) must not shadow it (401 bug)."""
    monkeypatch.delenv("LUCKYD_HQ_TOKEN", raising=False)
    exe = _internal_layout(tmp_path, root_token="root-tok", legacy_token="legacy-tok")
    monkeypatch.setattr(hb, "_find_exe", lambda: exe)
    monkeypatch.setattr(hb, "__file__", str(tmp_path / "browser_core" / "harness_bridge.py"))
    assert hb._hq_token() == "root-tok"


def test_hq_token_falls_back_to_legacy_internal(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("LUCKYD_HQ_TOKEN", raising=False)
    exe = _internal_layout(tmp_path, legacy_token="legacy-tok")
    monkeypatch.setattr(hb, "_find_exe", lambda: exe)
    monkeypatch.setattr(hb, "__file__", str(tmp_path / "browser_core" / "harness_bridge.py"))
    assert hb._hq_token() == "legacy-tok"


def test_bridge_headers_include_bearer(monkeypatch) -> None:
    monkeypatch.setenv("LUCKYD_HQ_TOKEN", "sekret")
    assert hb.HarnessBridge._headers() == {"Authorization": "Bearer sekret"}


def test_bridge_headers_empty_without_token(monkeypatch) -> None:
    monkeypatch.delenv("LUCKYD_HQ_TOKEN", raising=False)
    monkeypatch.setattr(hb, "_hq_token", lambda: "")
    assert hb.HarnessBridge._headers() == {}


# ── HarnessBridge HTTP plumbing ──────────────────────────────────────


@pytest.mark.asyncio()
async def test_connect_success(monkeypatch) -> None:
    c = _Client(get_map={"http://127.0.0.1:8000/health": _Resp({})})
    _patch_client(monkeypatch, c)
    b = HarnessBridge()
    assert await b.connect() is True
    assert b.connected is True


@pytest.mark.asyncio()
async def test_connect_failure_sets_disconnected(monkeypatch) -> None:
    _patch_client(monkeypatch, _Client(fail=True))
    b = HarnessBridge()
    assert await b.connect() is False
    assert b.connected is False


# ── stale-harness handshake (10.7.8) ─────────────────────────────────


@pytest.mark.asyncio()
async def test_connect_legacy_versionless_harness_is_stale(monkeypatch) -> None:
    """10.7.7 /health reports no version — never silently adopted."""
    c = _Client(get_map={"http://127.0.0.1:8000/health": _Resp({"status": "healthy"})})
    _patch_client(monkeypatch, c)
    b = HarnessBridge()
    assert await b.connect() is True
    assert b.server_version == ""
    assert b.stale is True


@pytest.mark.asyncio()
async def test_connect_mismatched_version_is_stale(monkeypatch) -> None:
    c = _Client(
        get_map={
            "http://127.0.0.1:8000/health": _Resp(
                {"status": "healthy", "version": "10.7.7", "pid": 4321}
            )
        }
    )
    _patch_client(monkeypatch, c)
    monkeypatch.setattr(hb, "_app_version", lambda: "10.7.8")
    b = HarnessBridge()
    assert await b.connect() is True
    assert b.server_version == "10.7.7"
    assert b.server_pid == 4321
    assert b.stale is True


@pytest.mark.asyncio()
async def test_connect_matching_version_not_stale(monkeypatch) -> None:
    c = _Client(
        get_map={
            "http://127.0.0.1:8000/health": _Resp(
                {"status": "healthy", "version": "10.7.8", "pid": 4321}
            )
        }
    )
    _patch_client(monkeypatch, c)
    monkeypatch.setattr(hb, "_app_version", lambda: "10.7.8")
    b = HarnessBridge()
    assert await b.connect() is True
    assert b.stale is False


@pytest.mark.asyncio()
async def test_start_rejects_legacy_harness_when_replacement_fails() -> None:
    b = HarnessBridge()

    async def _connect(timeout=10.0):
        b.server_version = ""
        b.server_pid = 0
        b.stale = True
        return True

    async def _replace(wait_timeout=3.0):
        return False

    b.connect = _connect
    b._replace_stale_server = _replace
    with pytest.raises(RuntimeError, match="older LuckyD version") as exc:
        await b.start()
    assert "Close the old LuckyD Browser/harness process (or reboot) and retry." in str(exc.value)


@pytest.mark.asyncio()
async def test_start_rejects_version_mismatch_when_replacement_fails() -> None:
    b = HarnessBridge()

    async def _connect(timeout=10.0):
        b.server_version = "10.7.7"
        b.server_pid = 4321
        b.stale = True
        return True

    async def _replace(wait_timeout=3.0):
        return False

    b.connect = _connect
    b._replace_stale_server = _replace
    with pytest.raises(RuntimeError, match=r"v10\.7\.7.*PID 4321"):
        await b.start()


@pytest.mark.asyncio()
async def test_start_replaces_stale_server_then_spawns(tmp_path, monkeypatch) -> None:
    """Stale backend cleared -> start() proceeds to spawn this build's exe."""
    b = HarnessBridge()
    calls = {"connect": 0, "replace": 0, "spawned": False}

    async def _connect(timeout=10.0):
        calls["connect"] += 1
        if calls["connect"] == 1:
            b.server_version = "10.9.4"
            b.server_pid = 9868
            b.stale = True
            return True
        if calls["connect"] == 2:
            return False  # inside the spawn lock: port is free now
        b.server_version = hb._app_version()
        b.stale = False
        return True

    async def _replace(wait_timeout=3.0):
        calls["replace"] += 1
        return True

    class _FakeProc:
        def poll(self):
            return None

    def _fake_popen(*a, **k):
        calls["spawned"] = True
        return _FakeProc()

    exe = tmp_path / "luckyd-code.exe"
    exe.write_bytes(b"fake")
    monkeypatch.setattr(hb, "_find_exe", lambda: exe)
    monkeypatch.setattr(hb.subprocess, "Popen", _fake_popen)
    b.connect = _connect
    b._replace_stale_server = _replace
    assert await b.start(timeout=5.0) is True
    assert calls["replace"] == 1
    assert calls["spawned"] is True


@pytest.mark.asyncio()
async def test_replace_stale_server_graceful_shutdown_frees_port() -> None:
    b = HarnessBridge()
    b.server_version = "10.9.4"
    b.server_pid = 9868
    down = {"v": False}

    async def _shutdown():
        down["v"] = True
        return True

    async def _connect(timeout=10.0):
        return not down["v"]

    b.shutdown_server = _shutdown
    b.connect = _connect
    assert await b._replace_stale_server(wait_timeout=0.5) is True


@pytest.mark.asyncio()
async def test_replace_stale_server_forced_terminate_fallback(monkeypatch) -> None:
    """Graceful shutdown ignored (e.g. token wiped by an upgrade) -> the
    verified-PID terminate path clears the port."""
    b = HarnessBridge()
    b.server_version = "10.9.4"
    b.server_pid = 9868
    down = {"v": False}

    async def _shutdown():
        return False

    async def _connect(timeout=10.0):
        return not down["v"]

    def _term(pid, port):
        assert (pid, port) == (9868, 8000)
        down["v"] = True
        return True

    monkeypatch.setattr(hb, "_terminate_verified_harness_pid", _term)
    b.shutdown_server = _shutdown
    b.connect = _connect
    assert await b._replace_stale_server(wait_timeout=0.3) is True


@pytest.mark.asyncio()
async def test_replace_stale_server_unrecoverable_returns_false(monkeypatch) -> None:
    b = HarnessBridge()
    b.server_pid = 9868

    async def _shutdown():
        return False

    async def _connect(timeout=10.0):
        b.stale = True
        return True

    monkeypatch.setattr(hb, "_terminate_verified_harness_pid", lambda pid, port: False)
    b.shutdown_server = _shutdown
    b.connect = _connect
    assert await b._replace_stale_server(wait_timeout=0.3) is False


def _spawn_sleeping_harness(port: int):
    return subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import time; time.sleep(60)",
            "luckyd-harness.py",
            "--port",
            str(port),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def test_terminate_verified_kills_harness_shaped_process() -> None:
    proc = _spawn_sleeping_harness(8000)
    try:
        assert hb._terminate_verified_harness_pid(proc.pid, 8000) is True
        assert proc.wait(timeout=10) is not None
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_terminate_verified_refuses_wrong_port() -> None:
    proc = _spawn_sleeping_harness(9999)
    try:
        assert hb._terminate_verified_harness_pid(proc.pid, 8000) is False
        assert proc.poll() is None
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_terminate_verified_refuses_unverified_pids() -> None:
    assert hb._terminate_verified_harness_pid(0, 8000) is False
    assert hb._terminate_verified_harness_pid(os.getpid(), 8000) is False
    assert hb._terminate_verified_harness_pid(999_999_999, 8000) is False


@pytest.mark.asyncio()
async def test_get_returns_json_for_json_content_type(monkeypatch) -> None:
    c = _Client(get_map={"http://127.0.0.1:8000/api/models": _Resp({"models": ["a"]})})
    _patch_client(monkeypatch, c)
    b = HarnessBridge()
    assert await b._get("/api/models") == {"models": ["a"]}


@pytest.mark.asyncio()
async def test_get_returns_text_for_non_json(monkeypatch) -> None:
    c = _Client(
        get_map={"http://127.0.0.1:8000/api/models": _Resp("plain", content_type="text/plain")}
    )
    _patch_client(monkeypatch, c)
    b = HarnessBridge()
    assert await b._get("/api/models") == "plain"


@pytest.mark.asyncio()
async def test_get_raises_for_status(monkeypatch) -> None:
    c = _Client(get_map={"http://127.0.0.1:8000/x": _Resp({}, status=500)})
    _patch_client(monkeypatch, c)
    b = HarnessBridge()
    with pytest.raises(Exception, match="HTTP 500"):
        await b._get("/x")


@pytest.mark.asyncio()
async def test_post_sends_json_body(monkeypatch) -> None:
    c = _Client()
    _patch_client(monkeypatch, c)
    b = HarnessBridge()
    await b._post("/api/orchestrate", {"task": "t"})
    url, body = c.post_calls[0]
    assert url.endswith("/api/orchestrate")
    assert body == {"task": "t"}
    assert c.headers_seen[0]["Content-Type"] == "application/json"


@pytest.mark.asyncio()
async def test_list_tools_dict_variants(monkeypatch) -> None:
    b = HarnessBridge()
    b._get = AsyncMock(return_value={"tools": ["a", "b"]})
    assert await b.list_tools() == ["a", "b"]
    b._get = AsyncMock(return_value={"data": ["c"]})
    assert await b.list_tools() == ["c"]
    b._get = AsyncMock(return_value=["d"])
    assert await b.list_tools() == ["d"]
    b._get = AsyncMock(return_value="weird")
    assert await b.list_tools() == []


@pytest.mark.asyncio()
async def test_read_file_prefers_content_field(monkeypatch) -> None:
    b = HarnessBridge()
    b._post = AsyncMock(return_value={"content": "hello"})
    assert await b.read_file("x.py") == "hello"
    b._post = AsyncMock(return_value="raw text")
    assert await b.read_file("x.py") == "raw text"


@pytest.mark.asyncio()
async def test_start_background_returns_task_id(monkeypatch) -> None:
    b = HarnessBridge()
    b._post = AsyncMock(return_value={"task_id": "t-1"})
    assert await b.start_background("do it") == "t-1"
    b._post = AsyncMock(return_value={"id": "t-2"})
    assert await b.start_background("do it") == "t-2"
    b._post = AsyncMock(return_value={"weird": 1})
    with pytest.raises(RuntimeError, match="unexpected background-start"):
        await b.start_background("do it")


@pytest.mark.asyncio()
async def test_background_status_non_dict_becomes_empty(monkeypatch) -> None:
    b = HarnessBridge()
    b._get = AsyncMock(return_value=["not", "a", "dict"])
    assert await b.background_status("t-1") == {}
    b._get = AsyncMock(return_value={"status": "done"})
    assert await b.background_status("t-1") == {"status": "done"}


@pytest.mark.asyncio()
async def test_list_background_dict_and_list(monkeypatch) -> None:
    b = HarnessBridge()
    b._get = AsyncMock(return_value={"tasks": [{"id": "a"}]})
    assert await b.list_background() == [{"id": "a"}]
    b._get = AsyncMock(return_value=[{"id": "b"}])
    assert await b.list_background() == [{"id": "b"}]
    b._get = AsyncMock(return_value=None)
    assert await b.list_background() == []


@pytest.mark.asyncio()
async def test_find_background_task_found_and_missing(monkeypatch) -> None:
    b = HarnessBridge()
    b.list_background = AsyncMock(return_value=[{"id": "a", "status": "running"}, "junk"])
    assert (await b.find_background_task("a"))["status"] == "running"
    assert await b.find_background_task("zzz") is None
    b.list_background = AsyncMock(side_effect=RuntimeError("down"))
    assert await b.find_background_task("a") is None


@pytest.mark.asyncio()
async def test_search_memory_get_then_post_fallback(monkeypatch) -> None:
    b = HarnessBridge()
    b._get = AsyncMock(return_value={"hits": 1})
    assert await b.search_memory("q") == {"hits": 1}
    b._get = AsyncMock(side_effect=RuntimeError("get 404s"))
    b._post = AsyncMock(return_value={"hits": 2})
    assert await b.search_memory("q") == {"hits": 2}
    args = b._post.call_args[0]
    assert args[0] == "/api/brain/search" and args[1] == {"query": "q"}


@pytest.mark.asyncio()
async def test_get_memory_stats_falls_back_to_brain(monkeypatch) -> None:
    b = HarnessBridge()
    b._get = AsyncMock(side_effect=[RuntimeError("nope"), {"stats": 1}])
    assert await b.get_memory_stats() == {"stats": 1}
    assert b._get.call_args_list[1][0][0] == "/api/brain"


@pytest.mark.asyncio()
async def test_get_endpoints_sorts(monkeypatch) -> None:
    b = HarnessBridge()
    b._get = AsyncMock(
        return_value={
            "paths": {
                "/api/tools": {"get": {}},
                "/api/run": {"post": {}, "get": {}},
            }
        }
    )
    assert await b.get_endpoints() == [
        "GET /api/run",
        "GET /api/tools",
        "POST /api/run",
    ]


# ── start/stop lifecycle ─────────────────────────────────────────────


@pytest.mark.asyncio()
async def test_start_when_already_up_short_circuits(monkeypatch) -> None:
    b = HarnessBridge()
    b.connect = AsyncMock(return_value=True)
    assert await b.start() is True


@pytest.mark.asyncio()
async def test_start_without_exe_raises(monkeypatch) -> None:
    b = HarnessBridge()
    b.connect = AsyncMock(return_value=False)
    monkeypatch.setattr(hb, "_find_exe", lambda: None)
    with pytest.raises(FileNotFoundError, match="harness backend not found"):
        await b.start()


@pytest.mark.asyncio()
async def test_start_spawns_exe_and_waits(monkeypatch) -> None:
    b = HarnessBridge()
    exe = MagicMock()
    exe.suffix = ".exe"
    monkeypatch.setattr(hb, "_find_exe", lambda: exe)

    states = iter([False, False, True])

    async def _connect(timeout=10.0):
        return next(states)

    b.connect = _connect
    proc = MagicMock()
    proc.poll.return_value = None
    spawned = {}
    monkeypatch.setattr(
        hb.subprocess, "Popen", lambda *a, **k: spawned.setdefault("p", proc) or proc
    )
    monkeypatch.setattr(hb.sys, "platform", "linux", raising=False)
    monkeypatch.setattr(hb.asyncio, "sleep", AsyncMock())
    assert await b.start(wait=True, timeout=30.0) is True
    assert b._harness_proc is proc


@pytest.mark.asyncio()
async def test_start_wait_false_returns_immediately(monkeypatch) -> None:
    b = HarnessBridge()
    b.connect = AsyncMock(return_value=False)
    exe = MagicMock()
    exe.suffix = ".exe"
    monkeypatch.setattr(hb, "_find_exe", lambda: exe)
    monkeypatch.setattr(hb.subprocess, "Popen", MagicMock(return_value=MagicMock()))
    monkeypatch.setattr(hb.sys, "platform", "linux", raising=False)
    assert await b.start(wait=False) is False


@pytest.mark.asyncio()
async def test_start_py_launcher_uses_interpreter(monkeypatch) -> None:
    b = HarnessBridge()
    b.connect = AsyncMock(return_value=False)
    exe = MagicMock()
    exe.suffix = ".py"
    monkeypatch.setattr(hb, "_find_exe", lambda: exe)
    popen = MagicMock(return_value=MagicMock())
    monkeypatch.setattr(hb.subprocess, "Popen", popen)
    monkeypatch.setattr(hb.sys, "platform", "linux", raising=False)
    await b.start(wait=False)
    cmd = popen.call_args[0][0]
    assert cmd[0] == hb.sys.executable


@pytest.mark.asyncio()
async def test_stop_terminates_only_own_proc(monkeypatch) -> None:
    b = HarnessBridge()
    proc = MagicMock()
    b._harness_proc = proc
    b._connected = True
    await b.stop()
    proc.terminate.assert_called_once()
    assert b._harness_proc is None and b.connected is False


@pytest.mark.asyncio()
async def test_stop_kills_on_timeout(monkeypatch) -> None:
    import subprocess as sp

    b = HarnessBridge()
    proc = MagicMock()
    proc.wait.side_effect = sp.TimeoutExpired("cmd", 5.0)
    b._harness_proc = proc
    await b.stop()
    proc.kill.assert_called_once()
    assert b._harness_proc is None


@pytest.mark.asyncio()
def test_terminate_process_tree_uses_taskkill_tree_on_windows(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(hb.sys, "platform", "win32")
    monkeypatch.setattr(hb.subprocess, "run", lambda *a, **k: calls.append((a, k)))
    hb._terminate_process_tree(4242)
    assert calls and calls[0][0][0] == ["taskkill", "/PID", "4242", "/T", "/F"]


@pytest.mark.asyncio()
async def test_stop_terminates_process_tree(monkeypatch) -> None:
    seen = []
    monkeypatch.setattr(hb, "_terminate_process_tree", lambda pid: seen.append(pid))

    class _Proc:
        pid = 4242

        def terminate(self):
            seen.append("term")

        def wait(self, timeout=None):
            return 0

        def kill(self):
            seen.append("kill")

    b = HarnessBridge()
    b._harness_proc = _Proc()
    await b.stop()
    assert seen == [4242, "term"]
    assert b._harness_proc is None and b.connected is False


async def test_stop_without_proc_is_safe(monkeypatch) -> None:
    b = HarnessBridge()
    b._connected = True
    await b.stop()
    assert b.connected is False
    await b.close()  # close delegates to stop


# ── HarnessSupervisor ────────────────────────────────────────────────


def _sup(monkeypatch, status_code=200, fail=False):
    class _R:
        def __init__(self, code):
            self.status_code = code

        def json(self):
            return {"status": "healthy", "version": hb._app_version(), "pid": 4321}

    def _get(url, timeout=None):
        if fail:
            raise ConnectionError("down")
        return _R(status_code)

    monkeypatch.setattr(hb.httpx, "get", _get)
    return HarnessSupervisor()


def test_supervisor_probe_up(monkeypatch) -> None:
    s = _sup(monkeypatch, 200)
    st = s.probe()
    assert st["up"] is True
    assert st["url"] == "http://127.0.0.1:8000"
    assert st["tools"] is None


def test_supervisor_probe_flags_legacy_harness(monkeypatch) -> None:
    """A reachable but versionless harness is up AND stale (10.7.8 handshake)."""

    class _R:
        status_code = 200

        def json(self):
            return {"status": "healthy"}

    monkeypatch.setattr(hb.httpx, "get", lambda url, timeout=None: _R())
    s = HarnessSupervisor()
    st = s.probe()
    assert st["up"] is True
    assert st["stale"] is True
    assert st["version"] == ""


def test_supervisor_probe_matching_version_not_stale(monkeypatch) -> None:
    class _R:
        status_code = 200

        def json(self):
            return {"status": "healthy", "version": hb._app_version(), "pid": 4321}

    monkeypatch.setattr(hb.httpx, "get", lambda url, timeout=None: _R())
    s = HarnessSupervisor()
    st = s.probe()
    assert st["up"] is True
    assert st["stale"] is False
    assert st["pid"] == 4321


def test_supervisor_probe_down_clears_tools(monkeypatch) -> None:
    s = _sup(monkeypatch, 500)
    s.last["tools"] = 98
    st = s.probe()
    assert st["up"] is False
    assert st["tools"] is None


def test_supervisor_probe_exception_is_down(monkeypatch) -> None:
    s = _sup(monkeypatch, fail=True)
    assert s.probe()["up"] is False


def test_supervisor_status_is_copy(monkeypatch) -> None:
    s = _sup(monkeypatch)
    st = s.status()
    st["up"] = True
    assert s.last["up"] is False  # mutation of the copy doesn't leak


def test_ensure_started_skips_when_starting(monkeypatch) -> None:
    s = _sup(monkeypatch)
    s.last["starting"] = True
    s.ensure_started()
    assert s.last["starting"] is True  # untouched, no thread spawned


def test_ensure_started_skips_when_up(monkeypatch) -> None:
    s = _sup(monkeypatch, 200)
    s.ensure_started()
    assert s.last["starting"] is False


def test_ensure_started_when_up_but_stale_spawns_replacement(monkeypatch) -> None:
    """Up-but-stale must not skip: start_blocking replaces the old backend."""

    class _R:
        status_code = 200

        def json(self):
            return {"status": "healthy"}  # versionless => stale

    monkeypatch.setattr(hb.httpx, "get", lambda url, timeout=None: _R())
    s = HarnessSupervisor()
    started = []
    s.start_blocking = lambda timeout=25.0: started.append(timeout) or (True, "")
    s.ensure_started(timeout=2.0)
    for _ in range(100):
        if started:
            break
        import time as _t

        _t.sleep(0.02)
    assert started == [2.0]


def test_ensure_started_force_clears_error_and_spawns(monkeypatch) -> None:
    s = _sup(monkeypatch, fail=True)
    s.last["error"] = "old"
    started = []
    s.start_blocking = lambda timeout=25.0: started.append(timeout) or (True, "")
    s.ensure_started(force=True, timeout=3.0)
    assert s.last["error"] is None
    for _ in range(100):
        if started:
            break
        import time as _t

        _t.sleep(0.02)
    assert started == [3.0]


def test_start_blocking_success(monkeypatch) -> None:
    s = _sup(monkeypatch)
    s.bridge.start = AsyncMock(return_value=True)
    s.bridge.list_tools = AsyncMock(return_value=["a", "b", "c"])
    ok, err = s.start_blocking(timeout=2.0)
    assert ok is True and err == ""
    assert s.last["up"] is True
    assert s.last["tools"] == 3
    assert s.last["starting"] is False


def test_start_blocking_never_up(monkeypatch) -> None:
    s = _sup(monkeypatch)
    s.bridge.start = AsyncMock(return_value=False)
    ok, err = s.start_blocking(timeout=2.0)
    assert ok is False
    assert "did not answer" in err and "2s" in err
    assert s.last["starting"] is False


def test_start_blocking_missing_exe(monkeypatch) -> None:
    s = _sup(monkeypatch)
    s.bridge.start = AsyncMock(side_effect=FileNotFoundError("no exe"))
    ok, err = s.start_blocking()
    assert ok is False and err == "no exe"
    assert s.last["up"] is False


def test_start_blocking_generic_error(monkeypatch) -> None:
    s = _sup(monkeypatch)
    s.bridge.start = AsyncMock(side_effect=ValueError("weird"))
    ok, err = s.start_blocking()
    assert ok is False
    assert err == "ValueError: weird"
    assert s.last["starting"] is False


def test_bridge_custom_host_port() -> None:
    b = HarnessBridge(host="10.0.0.5", port=9000)
    assert b.base == "http://10.0.0.5:9000"
    assert HarnessSupervisor(b).url == b.base
