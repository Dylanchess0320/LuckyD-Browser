"""Cov112: harness_bridge / agent_loop / minimax_cli / openrouter_catalog.

Targets the lines still missed after the existing suites
(test_night4_harness, test_harness_rel, test_cov_agent_loop,
test_agent_loop_hardening, test_97_minimax, test_98_cli). Everything is
faked: httpx clients, Popen, psutil, the LLM client, subprocess runners and
urllib — no network, no real subprocesses, no bound ports, tmp_path only.
"""

from __future__ import annotations

import json
import subprocess
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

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

import core.agent_loop as al
import core.free_rotation as free_mod
import core.openrouter_catalog as orc
import core.providers as providers_mod
import tools.minimax_cli as mm
from core.agent_loop import CodingAgent
from core.hooks import reset_hooks
from tools.base import ToolBase, ToolOutput
from tools.registry import registry

# ── shared fakes ──────────────────────────────────────────────────────

_HB_PORT = 9123
_HB_BASE = f"http://127.0.0.1:{_HB_PORT}"


def _bridge() -> hb.HarnessBridge:
    return hb.HarnessBridge(host="127.0.0.1", port=_HB_PORT)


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
            raise RuntimeError(f"HTTP {self.status_code}")


class _Client:
    """Async context-manager stub for httpx.AsyncClient (night4 pattern)."""

    def __init__(self, get_map=None, post_map=None, fail=False):
        self.get_map = get_map or {}
        self.post_map = post_map or {}
        self.fail = fail
        self.get_calls: list[str] = []
        self.post_calls: list[tuple[str, object]] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def get(self, url, **kw):
        self.get_calls.append(url)
        if self.fail:
            raise ConnectionError("refused")
        return self.get_map.get(url, _Resp({"ok": True}))

    async def post(self, url, **kw):
        self.post_calls.append((url, kw.get("json")))
        if self.fail:
            raise ConnectionError("refused")
        return self.post_map.get(url, _Resp({"ok": True}))


def _patch_async_client(monkeypatch, client) -> None:
    monkeypatch.setattr(hb.httpx, "AsyncClient", lambda *a, **k: client)


@pytest.fixture
def tool_registry():
    """Register fake tools; unregister them and reset hooks afterwards."""
    reset_hooks()
    names: list[str] = []

    def _register(tool):
        registry.register(tool)
        names.append(tool.name)
        return tool

    yield _register
    for name in names:
        registry._tools.pop(name.lower(), None)
    reset_hooks()


# ═══════════════════════════════════════════════════════════════════════
# harness_bridge
# ═══════════════════════════════════════════════════════════════════════


class _FakePsutilProc:
    def __init__(self, cmdline, wait_effects=(), terminate_raises=False, kill_raises=False):
        self._cmdline = list(cmdline)
        self._wait_effects = list(wait_effects)
        self._terminate_raises = terminate_raises
        self._kill_raises = kill_raises
        self.terminated = False
        self.killed = False
        self.wait_calls = 0

    def cmdline(self):
        return list(self._cmdline)

    def terminate(self):
        self.terminated = True
        if self._terminate_raises:
            raise RuntimeError("terminate denied")

    def wait(self, timeout=None):
        self.wait_calls += 1
        if self._wait_effects:
            effect = self._wait_effects.pop(0)
            if isinstance(effect, BaseException):
                raise effect
            return effect
        return 0

    def kill(self):
        self.killed = True
        if self._kill_raises:
            raise RuntimeError("kill denied")


def _install_fake_psutil(monkeypatch, proc=None, process_exc=None):
    fake = types.ModuleType("psutil")
    if process_exc is not None:

        def _process(pid):
            raise process_exc

    else:

        def _process(pid):
            return proc

    fake.Process = _process  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psutil", fake)
    return fake


class _FakePopenProc:
    def __init__(self, poll_value=None, pid=424242):
        self._poll_value = poll_value
        self.pid = pid
        self.poll_calls = 0

    def poll(self):
        self.poll_calls += 1
        return self._poll_value


# ── _app_version / _terminate_verified_harness_pid / process tree ─────


def test_app_version_empty_when_browser_package_broken(monkeypatch):
    # A `browser` module without __version__ makes the import inside
    # _app_version raise -> the except branch returns "".
    monkeypatch.setitem(sys.modules, "browser", types.ModuleType("browser"))
    assert hb._app_version() == ""


def test_terminate_verified_psutil_import_failure(monkeypatch):
    # None in sys.modules makes `import psutil` raise ImportError.
    monkeypatch.setitem(sys.modules, "psutil", None)
    assert hb._terminate_verified_harness_pid(424242, _HB_PORT) is False


def test_terminate_verified_refuses_unmarked_process(monkeypatch):
    proc = _FakePsutilProc(["python", "some_other_server.py", "--port", str(_HB_PORT)])
    _install_fake_psutil(monkeypatch, proc)
    assert hb._terminate_verified_harness_pid(424242, _HB_PORT) is False
    assert proc.terminated is False


def test_terminate_verified_refuses_wrong_port_equals_form(monkeypatch):
    proc = _FakePsutilProc(["luckyd-harness.py", f"--port={_HB_PORT + 1}"])
    _install_fake_psutil(monkeypatch, proc)
    assert hb._terminate_verified_harness_pid(424242, _HB_PORT) is False
    assert proc.terminated is False


def test_terminate_verified_refuses_wrong_port_space_form(monkeypatch):
    proc = _FakePsutilProc(["luckyd-code", "--port", str(_HB_PORT + 1)])
    _install_fake_psutil(monkeypatch, proc)
    assert hb._terminate_verified_harness_pid(424242, _HB_PORT) is False
    assert proc.terminated is False


def test_terminate_verified_kills_after_wait_timeout(monkeypatch):
    proc = _FakePsutilProc(
        ["web_server.py", f"--port={_HB_PORT}"],
        wait_effects=[TimeoutError("still alive"), 0],
    )
    _install_fake_psutil(monkeypatch, proc)
    assert hb._terminate_verified_harness_pid(424242, _HB_PORT) is True
    assert proc.terminated is True
    assert proc.killed is True
    assert proc.wait_calls == 2


def test_terminate_verified_false_when_kill_path_fails(monkeypatch):
    proc = _FakePsutilProc(
        ["luckyd-harness.py"],
        wait_effects=[TimeoutError("still alive")],
        kill_raises=True,
    )
    _install_fake_psutil(monkeypatch, proc)
    assert hb._terminate_verified_harness_pid(424242, _HB_PORT) is False
    assert proc.killed is True


def test_terminate_verified_false_when_process_lookup_raises(monkeypatch):
    _install_fake_psutil(monkeypatch, process_exc=RuntimeError("no such process"))
    assert hb._terminate_verified_harness_pid(424242, _HB_PORT) is False


def test_terminate_verified_terminate_error_suppressed(monkeypatch):
    proc = _FakePsutilProc(["luckyd-code.exe"], terminate_raises=True)
    _install_fake_psutil(monkeypatch, proc)
    assert hb._terminate_verified_harness_pid(424242, _HB_PORT) is True
    assert proc.terminated is True


def test_terminate_process_tree_noop_off_windows_and_zero_pid(monkeypatch):
    calls = []
    monkeypatch.setattr(hb.sys, "platform", "linux")
    monkeypatch.setattr(hb.subprocess, "run", lambda *a, **k: calls.append((a, k)))
    hb._terminate_process_tree(424242)
    monkeypatch.setattr(hb.sys, "platform", "win32")
    hb._terminate_process_tree(0)
    assert calls == []


def test_terminate_process_tree_run_failure_suppressed(monkeypatch):
    def _boom(*a, **k):
        raise OSError("taskkill missing")

    monkeypatch.setattr(hb.sys, "platform", "win32")
    monkeypatch.setattr(hb.subprocess, "run", _boom)
    hb._terminate_process_tree(424242)  # must not raise


# ── _find_exe frozen layout / _hq_token frozen paths ──────────────────


def _frozen_layout(monkeypatch, base: Path, relpaths):
    for rel in relpaths:
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"fake")
    monkeypatch.setattr(hb.sys, "frozen", True, raising=False)
    monkeypatch.setattr(hb.sys, "executable", str(base / "browser-bin"))
    monkeypatch.delenv("LUCKYD_EXE", raising=False)


@pytest.mark.parametrize(
    ("relpaths", "expected_rel"),
    [
        (["_internal/luckyd-code.exe", "_internal/luckyd-harness.py"], "_internal/luckyd-code.exe"),
        (["_internal/luckyd-harness.py", "luckyd-code.exe"], "_internal/luckyd-harness.py"),
        (["luckyd-code.exe", "luckyd-harness.py"], "luckyd-code.exe"),
        (["luckyd-harness.py"], "luckyd-harness.py"),
    ],
)
def test_find_exe_frozen_candidate_priority(tmp_path, monkeypatch, relpaths, expected_rel):
    base = tmp_path / "install"
    _frozen_layout(monkeypatch, base, relpaths)
    assert hb._find_exe() == base / expected_rel


def test_find_exe_frozen_nothing_present_returns_none(tmp_path, monkeypatch):
    base = tmp_path / "install"
    base.mkdir(parents=True)
    _frozen_layout(monkeypatch, base, [])
    assert hb._find_exe() is None


def test_hq_token_frozen_paths_dedup_and_fallbacks(tmp_path, monkeypatch):
    install = tmp_path / "install"
    root_tok = install / ".luckyd-code" / "hq_token"
    root_tok.parent.mkdir(parents=True)
    root_tok.write_text("  root-tok\n")
    internal_tok = install / "_internal" / ".luckyd-code" / "hq_token"
    internal_tok.parent.mkdir(parents=True)

    monkeypatch.delenv("LUCKYD_HQ_TOKEN", raising=False)
    monkeypatch.setattr(hb, "_find_exe", lambda: None)
    # __file__ two levels under the install root, so the repo-root fallback
    # path and the frozen install-root path are the SAME file (seen-dedup).
    monkeypatch.setattr(
        hb, "__file__", str(install / "browser" / "browser_core" / "harness_bridge.py")
    )
    monkeypatch.setattr(hb.sys, "frozen", True, raising=False)
    monkeypatch.setattr(hb.sys, "executable", str(install / "browser-bin"))

    # Root token wins (and is stripped).
    assert hb._hq_token() == "root-tok"

    # Empty root token is skipped; the legacy _internal token is the fallback.
    root_tok.write_text("   \n")
    internal_tok.write_text("internal-tok")
    assert hb._hq_token() == "internal-tok"


# ── connect() response shapes ─────────────────────────────────────────


@pytest.mark.asyncio()
async def test_connect_non_json_response_is_stale(monkeypatch):
    c = _Client(
        get_map={
            f"{_HB_BASE}/health": _Resp("ok-plain", content_type="text/plain"),
        }
    )
    _patch_async_client(monkeypatch, c)
    b = _bridge()
    assert await b.connect() is True
    assert b.server_version == ""
    assert b.server_pid == 0
    assert b.stale is True


@pytest.mark.asyncio()
async def test_connect_non_dict_json_response(monkeypatch):
    c = _Client(get_map={f"{_HB_BASE}/health": _Resp(["not", "a", "dict"])})
    _patch_async_client(monkeypatch, c)
    b = _bridge()
    assert await b.connect() is True
    assert b.server_version == "" and b.server_pid == 0 and b.stale is True


@pytest.mark.asyncio()
async def test_connect_bad_json_body_disconnects(monkeypatch):
    class _BadJsonResp(_Resp):
        def json(self):
            raise ValueError("not json at all")

    c = _Client(get_map={f"{_HB_BASE}/health": _BadJsonResp(None)})
    _patch_async_client(monkeypatch, c)
    b = _bridge()
    assert await b.connect() is False
    assert b.connected is False
    assert b.server_version == "" and b.server_pid == 0


@pytest.mark.asyncio()
async def test_connect_string_pid_coerced(monkeypatch):
    monkeypatch.setattr(hb, "_app_version", lambda: "9.9.9")
    c = _Client(get_map={f"{_HB_BASE}/health": _Resp({"version": "9.9.9", "pid": "777"})})
    _patch_async_client(monkeypatch, c)
    b = _bridge()
    assert await b.connect() is True
    assert b.server_pid == 777
    assert b.stale is False


@pytest.mark.asyncio()
async def test_post_returns_text_for_non_json(monkeypatch):
    c = _Client(
        post_map={
            f"{_HB_BASE}/api/run": _Resp("plain-result", content_type="text/plain"),
        }
    )
    _patch_async_client(monkeypatch, c)
    b = _bridge()
    assert await b._post("/api/run", {"x": 1}) == "plain-result"
    assert c.post_calls == [(f"{_HB_BASE}/api/run", {"x": 1})]


@pytest.mark.asyncio()
async def test_bridge_passthrough_wrappers(monkeypatch):
    b = _bridge()
    b._get = AsyncMock(return_value="G")  # type: ignore[method-assign]
    b._post = AsyncMock(return_value="P")  # type: ignore[method-assign]
    assert await b.list_models() == "G"
    assert await b.list_files() == "G"
    assert await b.list_tasks() == "G"
    assert await b.get_settings() == "G"
    assert await b.get_cost() == "G"
    assert await b.background_result("t-9") == "G"
    assert await b.write_file("a.py", "body") == "P"
    assert await b.orchestrate("do it") == "P"
    assert await b.parallel("do it") == "P"
    get_urls = [call.args[0] for call in b._get.call_args_list]
    assert get_urls == [
        "/api/models",
        "/api/files",
        "/api/tasks",
        "/api/settings",
        "/api/cost",
        "/api/background/result/t-9",
    ]
    post_calls = [(c.args[0], c.args[1]) for c in b._post.call_args_list]
    assert post_calls[0] == ("/api/write-file", {"path": "a.py", "content": "body"})
    assert post_calls[1][0] == "/api/orchestrate"
    assert post_calls[2] == ("/api/parallel", {"task": "do it"})


# ── start() inside-lock stale / spawn failure / timeout paths ─────────


def _exe_file(tmp_path: Path, name="luckyd-code.exe") -> Path:
    exe = tmp_path / name
    exe.write_bytes(b"fake")
    return exe


@pytest.mark.asyncio()
async def test_start_inside_lock_stale_replace_fails(tmp_path, monkeypatch):
    b = _bridge()
    exe = _exe_file(tmp_path)
    monkeypatch.setattr(hb, "_find_exe", lambda: exe)
    state = {"connects": 0, "popen": 0}

    async def _connect(timeout=10.0):
        state["connects"] += 1
        if state["connects"] == 1:
            return False  # outside the lock: nothing serving yet
        b.server_version = "0.0-old"
        b.server_pid = 31337
        b.stale = True
        return True  # inside the lock: a stale server appeared meanwhile

    async def _replace(wait_timeout=3.0):
        return False

    def _popen(*a, **k):
        state["popen"] += 1
        return _FakePopenProc()

    monkeypatch.setattr(hb.subprocess, "Popen", _popen)
    b.connect = _connect  # type: ignore[method-assign]
    b._replace_stale_server = _replace  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match=r"v0\.0-old.*PID 31337"):
        await b.start()
    assert state["popen"] == 0


@pytest.mark.asyncio()
async def test_start_inside_lock_stale_replaced_then_spawns(tmp_path, monkeypatch):
    b = _bridge()
    exe = _exe_file(tmp_path)
    monkeypatch.setattr(hb, "_find_exe", lambda: exe)
    state = {"connects": 0, "replaced": 0, "popen": 0}

    async def _connect(timeout=10.0):
        state["connects"] += 1
        if state["connects"] == 1:
            return False
        if state["connects"] == 2:
            b.server_version = "0.0-old"
            b.server_pid = 31337
            b.stale = True
            return True
        return True  # wait loop after spawn: our backend is up

    async def _replace(wait_timeout=3.0):
        state["replaced"] += 1
        return True

    def _popen(*a, **k):
        state["popen"] += 1
        return _FakePopenProc(poll_value=None)

    monkeypatch.setattr(hb.subprocess, "Popen", _popen)
    b.connect = _connect  # type: ignore[method-assign]
    b._replace_stale_server = _replace  # type: ignore[method-assign]
    assert await b.start(timeout=5.0) is True
    assert state["replaced"] == 1
    assert state["popen"] == 1


@pytest.mark.asyncio()
async def test_start_inside_lock_another_worker_already_started(tmp_path, monkeypatch):
    """Second connect (inside the spawn lock) finds a healthy fresh server."""
    b = _bridge()
    exe = _exe_file(tmp_path)
    monkeypatch.setattr(hb, "_find_exe", lambda: exe)
    popen = MagicMock(side_effect=AssertionError("must not spawn a duplicate"))
    monkeypatch.setattr(hb.subprocess, "Popen", popen)
    state = {"connects": 0}

    async def _connect(timeout=10.0):
        state["connects"] += 1
        if state["connects"] == 1:
            return False  # outside the lock: not up yet
        b.server_version = hb._app_version()
        b.stale = False
        return True  # inside the lock: another worker beat us to it

    b.connect = _connect  # type: ignore[method-assign]
    assert await b.start() is True
    popen.assert_not_called()


@pytest.mark.asyncio()
async def test_start_spawned_proc_dies_immediately(tmp_path, monkeypatch):
    b = _bridge()
    exe = _exe_file(tmp_path)
    monkeypatch.setattr(hb, "_find_exe", lambda: exe)
    proc = _FakePopenProc(poll_value=1)  # exit code 1 on first poll
    monkeypatch.setattr(hb.subprocess, "Popen", lambda *a, **k: proc)
    b.connect = AsyncMock(return_value=False)  # type: ignore[method-assign]
    assert await b.start(wait=True, timeout=30.0) is False
    assert proc.poll_calls >= 1


@pytest.mark.asyncio()
async def test_start_spawn_never_answers_times_out(tmp_path, monkeypatch):
    b = _bridge()
    exe = _exe_file(tmp_path)
    monkeypatch.setattr(hb, "_find_exe", lambda: exe)
    proc = _FakePopenProc(poll_value=None)
    monkeypatch.setattr(hb.subprocess, "Popen", lambda *a, **k: proc)
    monkeypatch.setattr(hb.asyncio, "sleep", AsyncMock())
    b.connect = AsyncMock(return_value=False)  # type: ignore[method-assign]
    assert await b.start(wait=True, timeout=0.05) is False
    assert proc.poll_calls >= 1


@pytest.mark.asyncio()
async def test_start_popen_failure_propagates(tmp_path, monkeypatch):
    b = _bridge()
    exe = _exe_file(tmp_path)
    monkeypatch.setattr(hb, "_find_exe", lambda: exe)

    def _popen(*a, **k):
        raise OSError("spawn denied")

    monkeypatch.setattr(hb.subprocess, "Popen", _popen)
    b.connect = AsyncMock(return_value=False)  # type: ignore[method-assign]
    with pytest.raises(OSError, match="spawn denied"):
        await b.start()
    assert b._harness_proc is None


@pytest.mark.asyncio()
async def test_start_py_launcher_without_interpreter_propagates(tmp_path, monkeypatch):
    b = _bridge()
    exe = _exe_file(tmp_path, name="luckyd-harness.py")
    monkeypatch.setattr(hb, "_find_exe", lambda: exe)
    popen = MagicMock(side_effect=AssertionError("Popen must not be called"))
    monkeypatch.setattr(hb.subprocess, "Popen", popen)

    def _no_python():
        raise FileNotFoundError("set LUCKYD_PYTHON")

    monkeypatch.setattr(hb, "_python_executable", _no_python)
    b.connect = AsyncMock(return_value=False)  # type: ignore[method-assign]
    with pytest.raises(FileNotFoundError, match="LUCKYD_PYTHON"):
        await b.start(wait=False)
    popen.assert_not_called()


# ── _wait_until_down / _replace_stale_server edges ────────────────────


@pytest.mark.asyncio()
async def test_wait_until_down_immediate_and_timeout(monkeypatch):
    b = _bridge()
    b.connect = AsyncMock(return_value=False)  # type: ignore[method-assign]
    assert await b._wait_until_down(timeout=1.0) is True

    b.connect = AsyncMock(return_value=True)  # type: ignore[method-assign]
    monkeypatch.setattr(hb.asyncio, "sleep", AsyncMock())
    assert await b._wait_until_down(timeout=0.05) is False


@pytest.mark.asyncio()
async def test_replace_stale_server_shutdown_raises_but_port_free():
    b = _bridge()
    b.server_pid = 31337

    async def _shutdown():
        raise RuntimeError("shutdown endpoint exploded")

    async def _connect(timeout=10.0):
        return False

    b.shutdown_server = _shutdown  # type: ignore[method-assign]
    b.connect = _connect  # type: ignore[method-assign]
    assert await b._replace_stale_server(wait_timeout=0.2) is True


@pytest.mark.asyncio()
async def test_replace_stale_server_terminated_but_still_up(monkeypatch):
    b = _bridge()
    b.server_pid = 31337

    async def _shutdown():
        return False

    monkeypatch.setattr(hb, "_terminate_verified_harness_pid", lambda pid, port: True)
    b.shutdown_server = _shutdown  # type: ignore[method-assign]
    b._wait_until_down = AsyncMock(side_effect=[False, False])  # type: ignore[method-assign]
    assert await b._replace_stale_server(wait_timeout=0.2) is False
    assert b._wait_until_down.call_count == 2  # type: ignore[attr-defined]


# ── stop() / shutdown_server() failure paths ──────────────────────────


@pytest.mark.asyncio()
async def test_stop_kill_path_all_steps_fail_still_clears(monkeypatch):
    seen: list = []
    monkeypatch.setattr(hb, "_terminate_process_tree", lambda pid: seen.append(pid))

    class _Proc:
        pid = 5150

        def terminate(self):
            raise RuntimeError("terminate denied")

        def wait(self, timeout=None):
            raise subprocess.TimeoutExpired(cmd="fake", timeout=5.0)

        def kill(self):
            raise RuntimeError("kill denied")

    b = _bridge()
    b._harness_proc = _Proc()  # type: ignore[assignment]
    b._connected = True
    await b.stop()  # every step fails; stop() must still complete
    assert seen == [5150]
    assert b._harness_proc is None
    assert b.connected is False


@pytest.mark.asyncio()
async def test_shutdown_server_success_and_failure():
    b = _bridge()
    b._connected = True
    b._post = AsyncMock(return_value={})  # type: ignore[method-assign]
    assert await b.shutdown_server() is True
    assert b.connected is False

    b._connected = True
    b._post = AsyncMock(side_effect=RuntimeError("nope"))  # type: ignore[method-assign]
    assert await b.shutdown_server() is False
    assert b.connected is True  # unchanged on failure


# ── HarnessSupervisor error paths ─────────────────────────────────────


def _supervisor() -> hb.HarnessSupervisor:
    return hb.HarnessSupervisor(_bridge())


def test_supervisor_probe_bad_json_body(monkeypatch):
    class _BadResp:
        status_code = 200

        def json(self):
            raise ValueError("not json")

    monkeypatch.setattr(hb.httpx, "get", lambda url, timeout=None: _BadResp())
    s = _supervisor()
    st = s.probe()
    assert st["up"] is True
    assert st["version"] == "" and st["pid"] == 0
    assert st["stale"] is True
    assert st["tools"] is None


def test_supervisor_probe_non_dict_json_body(monkeypatch):
    class _ListResp:
        status_code = 200

        def json(self):
            return ["a", "b"]

    monkeypatch.setattr(hb.httpx, "get", lambda url, timeout=None: _ListResp())
    s = _supervisor()
    st = s.probe()
    assert st["up"] is True and st["version"] == "" and st["stale"] is True


def test_supervisor_start_blocking_list_tools_failure(monkeypatch):
    s = _supervisor()
    s.bridge.start = AsyncMock(return_value=True)  # type: ignore[method-assign]
    s.bridge.list_tools = AsyncMock(side_effect=RuntimeError("tools down"))  # type: ignore[method-assign]
    ok, err = s.start_blocking(timeout=2.0)
    assert ok is True and err == ""
    assert s.last["up"] is True
    assert s.last["tools"] is None
    assert s.last["starting"] is False


def test_supervisor_start_blocking_empty_tools_list(monkeypatch):
    s = _supervisor()
    s.bridge.start = AsyncMock(return_value=True)  # type: ignore[method-assign]
    s.bridge.list_tools = AsyncMock(return_value=[])  # type: ignore[method-assign]
    ok, _err = s.start_blocking(timeout=2.0)
    assert ok is True
    assert s.last["tools"] is None  # empty list -> None cache, not 0


def test_supervisor_start_blocking_runtime_error_branch(monkeypatch):
    s = _supervisor()
    s.bridge.start = AsyncMock(side_effect=RuntimeError("stale backend holding port"))
    ok, err = s.start_blocking(timeout=2.0)
    assert ok is False
    assert err == "stale backend holding port"
    assert s.last["up"] is False
    assert s.last["stale"] is True
    assert s.last["error"] == err
    assert s.last["starting"] is False


def test_supervisor_stop_blocking_swallows_bridge_errors(monkeypatch):
    s = _supervisor()
    s.last["up"] = True
    s.last["starting"] = True
    s.last["tools"] = 12
    s.bridge.stop = AsyncMock(side_effect=RuntimeError("stop exploded"))  # type: ignore[method-assign]
    s.stop_blocking()  # must not raise
    assert s.last["up"] is False
    assert s.last["starting"] is False
    assert s.last["tools"] is None


def test_supervisor_stop_blocking_normal(monkeypatch):
    s = _supervisor()
    s.last["up"] = True
    s.last["tools"] = 3
    s.bridge.stop = AsyncMock(return_value=None)  # type: ignore[method-assign]
    s.stop_blocking()
    s.bridge.stop.assert_awaited_once()  # type: ignore[attr-defined]
    assert s.last["up"] is False and s.last["tools"] is None


# ═══════════════════════════════════════════════════════════════════════
# minimax_cli
# ═══════════════════════════════════════════════════════════════════════


def _patch_home(monkeypatch, home: Path):
    monkeypatch.setattr(mm.Path, "home", classmethod(lambda cls: home))


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"fake")
    return path


def test_find_mcode_exe_on_path(monkeypatch):
    monkeypatch.setattr(
        mm.shutil, "which", lambda name: "/fake/bin/mcode" if name == "mcode" else None
    )
    assert mm.find_mcode_exe() == "/fake/bin/mcode"


def test_find_mcode_exe_home_layouts(tmp_path, monkeypatch):
    monkeypatch.setattr(mm.shutil, "which", lambda name: None)
    monkeypatch.delenv("USERPROFILE", raising=False)
    _patch_home(monkeypatch, tmp_path)
    direct = _touch(tmp_path / ".minimax-code" / mm._MCODE_EXE)
    assert mm.find_mcode_exe() == str(direct)


def test_find_mcode_exe_home_bin_layout(tmp_path, monkeypatch):
    monkeypatch.setattr(mm.shutil, "which", lambda name: None)
    monkeypatch.delenv("USERPROFILE", raising=False)
    _patch_home(monkeypatch, tmp_path)
    binned = _touch(tmp_path / ".minimax-code" / "bin" / mm._MCODE_EXE)
    assert mm.find_mcode_exe() == str(binned)


def test_find_mcode_exe_userprofile_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(mm.shutil, "which", lambda name: None)
    home = tmp_path / "empty-home"
    home.mkdir()
    _patch_home(monkeypatch, home)
    profile = tmp_path / "profile"
    cand = _touch(profile / ".minimax-code" / mm._MCODE_EXE)
    monkeypatch.setenv("USERPROFILE", str(profile))
    assert mm.find_mcode_exe() == str(cand)


def test_find_mcode_exe_oserror_is_file_returns_none(tmp_path, monkeypatch):
    monkeypatch.setattr(mm.shutil, "which", lambda name: None)
    _patch_home(monkeypatch, tmp_path)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    def _denied(self):
        raise OSError("stat denied")

    monkeypatch.setattr(mm.Path, "is_file", _denied)
    assert mm.find_mcode_exe() is None


def test_find_mcode_exe_missing_everywhere(tmp_path, monkeypatch):
    monkeypatch.setattr(mm.shutil, "which", lambda name: None)
    _patch_home(monkeypatch, tmp_path)
    monkeypatch.delenv("USERPROFILE", raising=False)
    assert mm.find_mcode_exe() is None


def test_find_mmx_exe_on_path(monkeypatch):
    monkeypatch.setattr(mm.shutil, "which", lambda name: "/fake/bin/mmx" if name == "mmx" else None)
    assert mm.find_mmx_exe() == "/fake/bin/mmx"


def test_find_mmx_exe_npm_global_layouts(tmp_path, monkeypatch):
    monkeypatch.setattr(mm.shutil, "which", lambda name: None)
    _patch_home(monkeypatch, tmp_path)
    roaming = _touch(tmp_path / "AppData" / "Roaming" / "npm" / mm._MMX_EXE)
    assert mm.find_mmx_exe() == str(roaming)


def test_find_mmx_exe_exe_suffix_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(mm.shutil, "which", lambda name: None)
    _patch_home(monkeypatch, tmp_path)
    cand = _touch(tmp_path / "AppData" / "Roaming" / "npm" / "mmx.exe")
    assert mm.find_mmx_exe() == str(cand)


def test_find_mmx_exe_npm_global_bin(tmp_path, monkeypatch):
    monkeypatch.setattr(mm.shutil, "which", lambda name: None)
    _patch_home(monkeypatch, tmp_path)
    cand = _touch(tmp_path / ".npm-global" / "bin" / "mmx")
    assert mm.find_mmx_exe() == str(cand)


def test_find_mmx_exe_oserror_and_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(mm.shutil, "which", lambda name: None)
    _patch_home(monkeypatch, tmp_path)
    assert mm.find_mmx_exe() is None

    def _denied(self):
        raise OSError("stat denied")

    monkeypatch.setattr(mm.Path, "is_file", _denied)
    assert mm.find_mmx_exe() is None


def test_run_capture_error_shapes():
    def _not_found(cmd, **kw):
        raise FileNotFoundError("missing binary")

    def _times_out(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd=cmd[0], timeout=kw.get("timeout", 1))

    def _generic(cmd, **kw):
        raise RuntimeError("kaput")

    assert mm._run_capture(["fakeexe"], 3.0, runner=_not_found) == {
        "ok": False,
        "output": "",
        "error": "command not found: fakeexe",
    }
    timed = mm._run_capture(["fakeexe"], 3.0, runner=_times_out)
    assert timed["ok"] is False and timed["error"] == "command timed out after 3.0s"
    generic = mm._run_capture(["fakeexe"], 3.0, runner=_generic)
    assert generic["ok"] is False and generic["error"] == "RuntimeError: kaput"


def test_run_capture_none_fields_and_stderr_merge():
    def _runner(cmd, **kw):
        return SimpleNamespace(stdout=None, stderr=" only-stderr ", returncode=None)

    result = mm._run_capture(["fakeexe"], 3.0, runner=_runner)
    assert result == {"ok": True, "output": "only-stderr", "error": ""}


def test_run_mcode_and_mmx_require_input(monkeypatch):
    monkeypatch.setattr(mm, "find_mcode_exe", lambda: "/fake/mcode")
    monkeypatch.setattr(mm, "find_mmx_exe", lambda: "/fake/mmx")

    def _must_not_run(cmd, **kw):  # pragma: no cover - tripwire
        raise AssertionError("runner called with empty input")

    assert mm.run_mcode("   ", runner=_must_not_run)["error"] == "mcode needs a prompt"
    assert mm.run_mmx("", runner=_must_not_run)["error"] == "mmx needs a message"


def test_run_mcode_and_mmx_model_flag(monkeypatch):
    monkeypatch.setattr(mm, "find_mcode_exe", lambda: "/fake/mcode")
    monkeypatch.setattr(mm, "find_mmx_exe", lambda: "/fake/mmx")
    seen: list[list[str]] = []

    def _runner(cmd, **kw):
        seen.append(list(cmd))
        return SimpleNamespace(stdout="out", stderr="", returncode=0)

    assert mm.run_mcode("  do it  ", model="  prov/model  ", runner=_runner)["ok"] is True
    assert seen[-1] == ["/fake/mcode", "exec", "do it", "--model", "prov/model"]
    assert mm.run_mmx("  hello ", model=" mmx-model ", runner=_runner)["ok"] is True
    assert seen[-1] == ["/fake/mmx", "text", "chat", "--message", "hello", "--model", "mmx-model"]
    # No model -> no flag appended.
    assert mm.run_mcode("x", runner=_runner)["ok"] is True
    assert "--model" not in seen[-1]


@pytest.mark.asyncio()
async def test_mcode_tool_execute_ok_and_error(monkeypatch):
    monkeypatch.setattr(
        mm, "run_mcode", lambda prompt, model="": {"ok": True, "output": "", "error": ""}
    )
    out = await mm.McodeTool().execute(prompt="hi", model=None)
    assert out.text == "(mcode produced no output)"
    assert out.error is False
    assert out.metadata == {"tool": "mcode"}

    monkeypatch.setattr(
        mm,
        "run_mcode",
        lambda prompt, model="": {"ok": False, "output": "partial", "error": "bad exit"},
    )
    failed = await mm.McodeTool().execute(prompt="hi")
    assert failed.error is True
    assert failed.text.startswith("mcode failed: bad exit")
    assert "partial" in failed.text


@pytest.mark.asyncio()
async def test_mmx_tool_execute_ok_and_error(monkeypatch):
    monkeypatch.setattr(
        mm, "run_mmx", lambda text, model="": {"ok": True, "output": "mmx-out", "error": ""}
    )
    out = await mm.MmxTool().execute(text="say hi", model="m1")
    assert out.text == "mmx-out"
    assert out.metadata == {"tool": "mmx"}

    monkeypatch.setattr(
        mm, "run_mmx", lambda text, model="": {"ok": False, "output": "", "error": "nope"}
    )
    failed = await mm.MmxTool().execute(text="say hi")
    assert failed.error is True
    assert failed.text.startswith("mmx failed: nope")


def test_minimax_cli_registry_failure_tolerated(monkeypatch):
    import importlib

    fake = types.ModuleType("tools.registry")

    def _boom(tool):
        raise RuntimeError("registry down")

    fake.register_tool = _boom  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "tools.registry", fake)
    importlib.reload(mm)  # the import-time registration guard must swallow this
    monkeypatch.undo()
    importlib.reload(mm)  # restore real registrations for later tests
    assert isinstance(registry.get("mcode"), mm.McodeTool)
    assert isinstance(registry.get("mmx"), mm.MmxTool)


# ═══════════════════════════════════════════════════════════════════════
# openrouter_catalog
# ═══════════════════════════════════════════════════════════════════════


def _orc_cache_file(tmp_path: Path) -> Path:
    return tmp_path / "cache" / "openrouter_models.json"


def _seed_orc_cache(path: Path, models, fetched_at) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"models": models, "fetched_at": fetched_at}), encoding="utf-8")


class _FakeUrlResponse:
    def __init__(self, payload: bytes, status=200, include_status=True):
        self._payload = payload
        if include_status:
            self.status = status

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_orc_cache_path_localappdata(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local app"))
    assert orc.cache_path() == tmp_path / "local app" / "LuckyDBrowser" / "openrouter_models.json"


def test_orc_cache_path_fallback(monkeypatch):
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    path = orc.cache_path()
    assert path.name == "openrouter_models.json"
    assert path.parent.name == "data"


def test_orc_cache_path_blank_localappdata_falls_back(monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", "   ")
    assert orc.cache_path().parent.name == "data"


def test_orc_read_cache_missing_and_invalid(tmp_path, monkeypatch):
    cache = _orc_cache_file(tmp_path)
    monkeypatch.setattr(orc, "cache_path", lambda: cache)
    assert orc._read_cache() == {}  # missing file

    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text("{not json", encoding="utf-8")
    assert orc._read_cache() == {}

    cache.write_text(json.dumps(["a-list-not-dict"]), encoding="utf-8")
    assert orc._read_cache() == {}


def test_orc_read_cache_filters_models_and_bad_timestamp(tmp_path, monkeypatch):
    cache = _orc_cache_file(tmp_path)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(
        json.dumps({"models": ["a", 123, "", None, "b"], "fetched_at": "not-a-number"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(orc, "cache_path", lambda: cache)
    assert orc._read_cache() == {"models": ["a", "b"], "fetched_at": 0.0}

    cache.write_text(json.dumps({"models": None, "fetched_at": 1717}), encoding="utf-8")
    assert orc._read_cache() == {"models": [], "fetched_at": 1717.0}


def test_orc_write_cache_round_trip(tmp_path, monkeypatch):
    cache = _orc_cache_file(tmp_path)
    monkeypatch.setattr(orc, "cache_path", lambda: cache)
    orc._write_cache(["m1", "m2"])
    data = json.loads(cache.read_text(encoding="utf-8"))
    assert data["models"] == ["m1", "m2"]
    assert isinstance(data["fetched_at"], float) and data["fetched_at"] > 0
    assert not cache.with_name(cache.name + ".tmp").exists()


def test_orc_write_cache_failure_is_silent(tmp_path, monkeypatch):
    blocker = tmp_path / "blocker"
    blocker.write_text("i am a file, not a directory", encoding="utf-8")
    cache = blocker / "openrouter_models.json"
    monkeypatch.setattr(orc, "cache_path", lambda: cache)
    orc._write_cache(["m1"])  # mkdir under a file must be swallowed


def _patch_urlopen(monkeypatch, response_factory):
    captured: dict = {}

    def _fake_urlopen(request, timeout=None):
        captured["request"] = request
        captured["timeout"] = timeout
        return response_factory()

    monkeypatch.setattr(orc.urllib.request, "urlopen", _fake_urlopen)
    return captured


def _request_headers_lower(request) -> dict[str, str]:
    return {k.lower(): v for k, v in request.headers.items()}


def test_orc_fetch_parses_and_dedupes(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-key-123")
    payload = {
        "data": [
            {"id": "  alpha/model "},
            {"id": "alpha/model"},  # duplicate after strip
            {"id": "x/text-embedding-3-large"},  # embedding -> skipped
            {"id": ""},
            {"nope": 1},
            "junk-row",
            {"id": "beta:free"},
        ]
    }
    captured = _patch_urlopen(
        monkeypatch, lambda: _FakeUrlResponse(json.dumps(payload).encode("utf-8"))
    )
    assert orc._fetch(2.5) == ["alpha/model", "beta:free"]
    headers = _request_headers_lower(captured["request"])
    assert headers["authorization"] == "Bearer or-key-123"
    assert headers["accept"] == "application/json"
    assert "luckyd" in headers["user-agent"].lower()
    assert captured["timeout"] == 2.5


def test_orc_fetch_no_key_no_auth_header(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    captured = _patch_urlopen(
        monkeypatch, lambda: _FakeUrlResponse(json.dumps({"data": []}).encode("utf-8"))
    )
    assert orc._fetch(1.0) == []
    assert "authorization" not in _request_headers_lower(captured["request"])


def test_orc_fetch_status_and_shape_guards(monkeypatch):
    _patch_urlopen(
        monkeypatch,
        lambda: _FakeUrlResponse(json.dumps({"data": [{"id": "a"}]}).encode(), status=503),
    )
    assert orc._fetch(1.0) == []

    _patch_urlopen(monkeypatch, lambda: _FakeUrlResponse(b"[1, 2, 3]"))
    assert orc._fetch(1.0) == []  # non-dict payload

    _patch_urlopen(monkeypatch, lambda: _FakeUrlResponse(b'{"other": 1}'))
    assert orc._fetch(1.0) == []  # missing data key

    # Response without a .status attribute defaults to 200.
    _patch_urlopen(
        monkeypatch,
        lambda: _FakeUrlResponse(
            json.dumps({"data": [{"id": "ok/model"}]}).encode(), include_status=False
        ),
    )
    assert orc._fetch(1.0) == ["ok/model"]


def test_orc_fetch_network_error_propagates(monkeypatch):
    import urllib.error

    def _factory():
        raise urllib.error.URLError("down")

    _patch_urlopen(monkeypatch, _factory)
    with pytest.raises(urllib.error.URLError):
        orc._fetch(1.0)


def test_orc_models_offline_paths(tmp_path, monkeypatch):
    cache = _orc_cache_file(tmp_path)
    monkeypatch.setattr(orc, "cache_path", lambda: cache)

    def _must_not_fetch(timeout):
        raise AssertionError("offline models() must not fetch")

    monkeypatch.setattr(orc, "_fetch", _must_not_fetch)
    assert orc.models() == []  # no cache at all

    fresh = orc.time.time() - 60
    _seed_orc_cache(cache, ["cached/model"], fetched_at=fresh)
    assert orc.models() == ["cached/model"]  # fresh cache, live=False

    stale = orc.time.time() - orc.CACHE_TTL_SECONDS - 60
    _seed_orc_cache(cache, ["stale/model"], fetched_at=stale)
    assert orc.models() == ["stale/model"]  # stale but live=False never fetches


def test_orc_models_live_fresh_cache_skips_fetch(tmp_path, monkeypatch):
    cache = _orc_cache_file(tmp_path)
    monkeypatch.setattr(orc, "cache_path", lambda: cache)
    _seed_orc_cache(cache, ["fresh/model"], fetched_at=orc.time.time() - 60)

    def _must_not_fetch(timeout):
        raise AssertionError("fresh cache must not fetch")

    monkeypatch.setattr(orc, "_fetch", _must_not_fetch)
    assert orc.models(live=True) == ["fresh/model"]


def test_orc_models_live_stale_fetch_success_writes_cache(tmp_path, monkeypatch):
    cache = _orc_cache_file(tmp_path)
    monkeypatch.setattr(orc, "cache_path", lambda: cache)
    _seed_orc_cache(cache, ["stale/model"], fetched_at=1.0)
    monkeypatch.setattr(orc, "_fetch", lambda timeout: ["live/one", "live/two"])
    assert orc.models(live=True) == ["live/one", "live/two"]
    on_disk = json.loads(cache.read_text(encoding="utf-8"))
    assert on_disk["models"] == ["live/one", "live/two"]


def test_orc_models_live_fetch_empty_or_raising_falls_back(tmp_path, monkeypatch):
    cache = _orc_cache_file(tmp_path)
    monkeypatch.setattr(orc, "cache_path", lambda: cache)
    _seed_orc_cache(cache, ["stale/model"], fetched_at=1.0)

    monkeypatch.setattr(orc, "_fetch", lambda timeout: [])
    assert orc.models(live=True) == ["stale/model"]

    def _boom(timeout):
        raise RuntimeError("network down")

    monkeypatch.setattr(orc, "_fetch", _boom)
    assert orc.models(live=True) == ["stale/model"]


def test_orc_models_force_fetches_even_offline(tmp_path, monkeypatch):
    cache = _orc_cache_file(tmp_path)
    monkeypatch.setattr(orc, "cache_path", lambda: cache)
    _seed_orc_cache(cache, ["cached/model"], fetched_at=orc.time.time())
    monkeypatch.setattr(orc, "_fetch", lambda timeout: ["forced/model"])
    assert orc.models(force=True) == ["forced/model"]


def test_orc_models_bad_cached_timestamp(monkeypatch):
    monkeypatch.setattr(
        orc, "_read_cache", lambda: {"models": ["cached/model"], "fetched_at": "garbage"}
    )
    # live=False: bad timestamp is tolerated (0.0) and cache returned as-is.
    assert orc.models() == ["cached/model"]
    # live=True: bad timestamp counts as stale -> fetches.
    monkeypatch.setattr(orc, "_fetch", lambda timeout: ["fresh/model"])
    assert orc.models(live=True) == ["fresh/model"]


def test_orc_free_and_paid_ids():
    ids = ["openrouter/free", "zeta:free", "Alpha/model", "beta:free", "paid/model", ""]
    assert orc.free_ids(ids) == ["openrouter/free", "beta:free", "zeta:free"]
    assert orc.paid_ids(ids) == ["Alpha/model", "paid/model"]
    assert orc.free_ids([]) == []
    assert orc.paid_ids([]) == []
    # _ordered: dedupe, drop empties, pin openrouter/free first.
    assert orc._ordered(["b", "A", "b", "", "openrouter/free"]) == [
        "openrouter/free",
        "A",
        "b",
    ]
    assert orc._ordered(["b", "A"]) == ["A", "b"]


def test_orc_free_paid_ids_default_to_catalog(monkeypatch):
    monkeypatch.setattr(orc, "models", lambda: ["openrouter/free", "x/model", "y:free"])
    assert orc.free_ids() == ["openrouter/free", "y:free"]
    assert orc.paid_ids() == ["x/model"]


# ═══════════════════════════════════════════════════════════════════════
# agent_loop
# ═══════════════════════════════════════════════════════════════════════

TEST_API_KEY = "test-key-12345"


class _FakeLLMClient:
    def __init__(self, script=()):
        self._script = list(script)
        self.calls: list[dict] = []
        self.model = "fake-model"

    async def chat_stream(self, *args, **kwargs):
        self.calls.append({"args": args, "kwargs": kwargs})
        if not self._script:
            return {"content": "default final answer"}
        item = self._script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def _make_agent(**kwargs) -> CodingAgent:
    with patch("llm.ProviderRouter"):
        ag = CodingAgent(api_key=TEST_API_KEY, model="test-model", temperature=0.0, **kwargs)

    async def _noop_extract(user_message):
        return None

    async def _noop_refresh(query):
        return False

    ag._extract_session_memories = _noop_extract  # type: ignore[method-assign]
    ag._refresh_memory_context = _noop_refresh  # type: ignore[method-assign]
    ag.llm_client = _FakeLLMClient([{"content": "done"}])
    if ag._result_handler is not None:
        ag._result_handler.backpressure._last_result_time = 0.0
    return ag


def _seeded() -> list[dict]:
    return [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": "hello"},
    ]


class _OkTool112(ToolBase):
    name = "cov112_ok_tool"
    description = "cov112 tool that succeeds"
    parameters = {}

    async def execute(self, **kwargs) -> ToolOutput:
        return ToolOutput(text="ok-result")


# ── _is_retryable / _with_retry ───────────────────────────────────────


def test_is_retryable_classification():
    import httpx

    req = httpx.Request("POST", "http://example.invalid/v1/chat")

    def _status_err(code):
        resp = httpx.Response(code, request=req)
        return httpx.HTTPStatusError(f"HTTP {code}", request=req, response=resp)

    assert al._is_retryable(_status_err(429)) is True
    assert al._is_retryable(_status_err(503)) is True
    assert al._is_retryable(_status_err(500)) is True
    assert al._is_retryable(_status_err(400)) is False
    assert al._is_retryable(_status_err(401)) is False
    assert al._is_retryable(httpx.TimeoutException("slow", request=req)) is True
    assert al._is_retryable(httpx.ConnectError("refused", request=req)) is True
    assert al._is_retryable(ValueError("nope")) is False


@pytest.mark.asyncio()
async def test_with_retry_succeeds_after_retryable_failures(monkeypatch):
    import httpx

    clock = [100.0]
    sleeps: list[float] = []
    monkeypatch.setattr(al, "_monotonic", lambda: clock[0])

    async def _fake_sleep(delay):
        sleeps.append(delay)
        clock[0] += delay

    monkeypatch.setattr(al.asyncio, "sleep", _fake_sleep)
    attempts = {"n": 0}

    async def _flaky():
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise httpx.TimeoutException("slow")
        return "ok-value"

    assert await al._with_retry(_flaky, max_retries=2)() == "ok-value"
    assert sleeps == [1.0, 2.0]


@pytest.mark.asyncio()
async def test_with_retry_non_retryable_raises_immediately(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(al, "_monotonic", lambda: 0.0)

    async def _fake_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(al.asyncio, "sleep", _fake_sleep)

    async def _bad():
        raise ValueError("fatal")

    with pytest.raises(ValueError, match="fatal"):
        await al._with_retry(_bad, max_retries=3)()
    assert sleeps == []


@pytest.mark.asyncio()
async def test_with_retry_exhausts_attempts(monkeypatch):
    import httpx

    sleeps: list[float] = []
    monkeypatch.setattr(al, "_monotonic", lambda: 0.0)

    async def _fake_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(al.asyncio, "sleep", _fake_sleep)

    async def _always_down():
        raise httpx.ConnectError("down")

    with pytest.raises(httpx.ConnectError):
        await al._with_retry(_always_down, max_retries=1)()
    assert sleeps == [1.0]


@pytest.mark.asyncio()
async def test_with_retry_budget_exhausted(monkeypatch):
    import httpx

    clock = [0.0]
    monkeypatch.setattr(al, "_monotonic", lambda: clock[0])

    async def _fake_sleep(delay):  # pragma: no cover - must not be reached
        raise AssertionError("must not sleep past the budget")

    monkeypatch.setattr(al.asyncio, "sleep", _fake_sleep)

    async def _slow_fail():
        clock[0] = 999.0  # blow the 120s budget before raising
        raise httpx.TimeoutException("slow")

    with pytest.raises(httpx.TimeoutException):
        await al._with_retry(_slow_fail, max_retries=5)()


@pytest.mark.asyncio()
async def test_with_retry_immediate_success(monkeypatch):
    assert isinstance(al._monotonic(), float)  # the real clock indirection
    monkeypatch.setattr(al, "_monotonic", lambda: 0.0)

    async def _fine():
        return 42

    assert await al._with_retry(_fine)() == 42


# ── __init__ / switch_provider set_active_pair failure ────────────────


def test_init_invalid_permission_mode_rejected():
    with pytest.raises(ValueError, match="permission_mode"):
        CodingAgent(api_key=TEST_API_KEY, model="m", permission_mode="bogus-mode")


def test_init_and_switch_survive_set_active_pair_failure(monkeypatch):
    def _boom(provider, model):
        raise RuntimeError("pair store down")

    monkeypatch.setattr(free_mod, "set_active_pair", _boom)
    ag = _make_agent()  # __init__ swallows the failure

    from llm import LLMConfig

    cfg = LLMConfig(
        api_key="k2",
        base_url="https://example.invalid/v1",
        model="model-two",
        provider="openai",
    )
    ag.switch_provider(cfg, record=False)  # switch path also swallows it
    assert ag.model == "model-two"


# ── _is_cline_provider / _api_error_code ──────────────────────────────


def test_is_cline_provider_and_error_paths():
    ag = _make_agent()

    class _RaisingConfig:
        @property
        def provider(self):
            raise RuntimeError("config exploded")

    ag._provider_config = _RaisingConfig()
    assert ag._is_cline_provider() is False

    assert CodingAgent._api_error_code("[API Error: 429 rate limited]") == 429
    assert CodingAgent._api_error_code("[API Error: 503]") == 503
    assert CodingAgent._api_error_code("[API Error: still down]") is None
    assert CodingAgent._api_error_code("[API Error: 42]") is None
    assert CodingAgent._api_error_code(None) is None  # type: ignore[arg-type]


# ── _same_provider_candidates ─────────────────────────────────────────


def test_same_provider_candidates_contributor_append(monkeypatch):
    import core.contributor as contrib

    ag = _make_agent()
    ag._provider_config.provider = "openai"
    ag.model = "mine-free"
    monkeypatch.setattr(contrib, "contributor_models_enabled_only", lambda pool: list(pool))
    monkeypatch.setattr(contrib, "contributor_enabled", lambda: True)
    result = ag._same_provider_candidates()
    assert result[-1] == "muse-spark-1.2-contributor-free"
    assert "mine-free" not in result


def test_same_provider_candidates_contributor_failure_falls_back(monkeypatch):
    import core.contributor as contrib

    def _boom(pool):
        raise RuntimeError("contributor store down")

    ag = _make_agent()
    ag._provider_config.provider = "cline-usage"
    ag.model = "minimax/minimax-m2.5"  # current pool member: filtered out
    monkeypatch.setattr(contrib, "contributor_models_enabled_only", _boom)
    result = ag._same_provider_candidates()
    assert result == ["deepseek/deepseek-v4.1-flash", "z-ai/glm-5.3-flash"]


def test_same_provider_candidates_default_model_retry(monkeypatch):
    ag = _make_agent()
    ag._provider_config.provider = "deepseek"
    ag.model = "retired-model"
    old = providers_mod.PROVIDER_DEFAULTS.get("deepseek") or {}
    monkeypatch.setitem(
        providers_mod.PROVIDER_DEFAULTS,
        "deepseek",
        {**old, "default_model": "deepseek-cov112-new"},
    )
    assert ag._same_provider_candidates() == ["deepseek-cov112-new"]
    ag.model = "deepseek-cov112-new"
    assert ag._same_provider_candidates() == []


def test_same_provider_candidates_provider_lookup_failure():
    ag = _make_agent()
    ag.model = "plain-model"

    class _RaisingConfig:
        @property
        def provider(self):
            raise RuntimeError("config exploded")

    ag._provider_config = _RaisingConfig()
    assert ag._same_provider_candidates() == []


# ── _cline_gateway_usable / _ollama_reachable (static) ────────────────


def test_cline_gateway_usable_token_and_env_paths(monkeypatch):
    monkeypatch.delenv("CLINEPASS_API_KEY", raising=False)
    monkeypatch.setattr(providers_mod, "cline_session_token", lambda: "session-tok")
    assert CodingAgent._cline_gateway_usable() is True

    def _boom():
        raise RuntimeError("session store down")

    monkeypatch.setattr(providers_mod, "cline_session_token", _boom)
    assert CodingAgent._cline_gateway_usable() is False
    monkeypatch.setenv("CLINEPASS_API_KEY", "  env-key  ")
    assert CodingAgent._cline_gateway_usable() is True


def test_ollama_reachable_paths(monkeypatch):
    seen: list[str] = []

    def _get_200(url, timeout=None):
        seen.append(url)
        return SimpleNamespace(status_code=200)

    monkeypatch.setattr(al.httpx, "get", _get_200)
    monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:11434/v1")
    assert CodingAgent._ollama_reachable() is True
    assert seen[-1] == "http://127.0.0.1:11434/api/tags"  # /v1 suffix stripped

    monkeypatch.setattr(al.httpx, "get", lambda url, timeout=None: SimpleNamespace(status_code=500))
    assert CodingAgent._ollama_reachable() is False

    def _boom(url, timeout=None):
        raise ConnectionError("refused")

    monkeypatch.setattr(al.httpx, "get", _boom)
    assert CodingAgent._ollama_reachable() is False


# ── _try_provider_escape ──────────────────────────────────────────────


@pytest.mark.asyncio()
async def test_try_provider_escape_success(monkeypatch):
    ag = _make_agent()
    ag.model = "orig-model"
    ag.llm_client = _FakeLLMClient([])
    calls: list = []

    def _fake_switch(config, record=True):
        calls.append((config, record))
        ag._provider_config = config
        ag.model = config.model

    async def _fake_try(model, messages, tools, quiet=False):
        return {"content": "good"} if model == "winner" else None

    ag.switch_provider = _fake_switch  # type: ignore[method-assign]
    ag._try_candidate_model = _fake_try  # type: ignore[method-assign]
    monkeypatch.setattr(
        providers_mod,
        "build_llm_config",
        lambda target: SimpleNamespace(provider=target, model=f"{target}-default"),
    )
    good = await ag._try_provider_escape("ollama", lambda: ["loser", "winner"], [], [])
    assert good == {"content": "good"}
    assert calls[0][1] is False
    assert calls[0][0].provider == "ollama"


@pytest.mark.asyncio()
async def test_try_provider_escape_failure_restores_original(monkeypatch):
    ag = _make_agent()
    ag.model = "orig-model"
    ag.llm_client = _FakeLLMClient([])
    original_config = ag._provider_config
    calls: list = []

    def _fake_switch(config, record=True):
        calls.append(config)
        ag._provider_config = config
        ag.model = config.model

    async def _fake_try(model, messages, tools, quiet=False):
        return None

    ag.switch_provider = _fake_switch  # type: ignore[method-assign]
    ag._try_candidate_model = _fake_try  # type: ignore[method-assign]
    monkeypatch.setattr(
        providers_mod,
        "build_llm_config",
        lambda target: SimpleNamespace(provider=target, model=f"{target}-default"),
    )
    assert await ag._try_provider_escape("ollama", lambda: ["a", "b"], [], []) is None
    assert calls[-1] is original_config  # restored via switch_provider
    assert ag.model == "orig-model"  # string restored even though config differs
    assert ag.llm_client.model == "orig-model"


@pytest.mark.asyncio()
async def test_try_provider_escape_build_failure_restores(monkeypatch):
    ag = _make_agent()
    ag.model = "orig-model"
    ag.llm_client = _FakeLLMClient([])
    original_config = ag._provider_config
    calls: list = []

    def _fake_switch(config, record=True):
        calls.append(config)
        ag._provider_config = config
        ag.model = config.model

    def _boom(target):
        raise RuntimeError("cannot build config")

    ag.switch_provider = _fake_switch  # type: ignore[method-assign]
    monkeypatch.setattr(providers_mod, "build_llm_config", _boom)
    assert await ag._try_provider_escape("ollama", lambda: ["a"], [], []) is None
    assert calls == [original_config]
    assert ag.model == "orig-model"
    assert ag.llm_client.model == "orig-model"


# ── _free_candidate_usable / _rotate_free_models ──────────────────────


def test_free_candidate_usable_all_providers(monkeypatch):
    import core.cline_credit as credit_mod

    ag = _make_agent()
    exhausted = {"v": False}
    gateway = {"v": True}
    monkeypatch.setattr(credit_mod, "is_cline_credit_exhausted", lambda: exhausted["v"])
    ag._cline_gateway_usable = lambda: gateway["v"]  # type: ignore[method-assign]
    ag._ollama_reachable = lambda: True  # type: ignore[method-assign]
    assert ag._free_candidate_usable("cline-usage") is True
    exhausted["v"] = True
    assert ag._free_candidate_usable("cline-usage") is False
    exhausted["v"] = False
    gateway["v"] = False
    assert ag._free_candidate_usable("cline-usage") is False

    assert ag._free_candidate_usable("ollama") is True
    ag._ollama_reachable = lambda: False  # type: ignore[method-assign]
    assert ag._free_candidate_usable("ollama") is False

    monkeypatch.setenv("OPENAI_API_KEY", "sk-cov112")
    assert ag._free_candidate_usable("openai") is True
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert ag._free_candidate_usable("openai") is False
    assert ag._free_candidate_usable("no-such-provider-cov112") is False


def test_free_candidate_usable_defaults_lookup_failure(monkeypatch):
    class _BadDefaults(dict):
        def get(self, key, default=None):
            raise RuntimeError("defaults exploded")

    ag = _make_agent()
    monkeypatch.setattr(providers_mod, "PROVIDER_DEFAULTS", _BadDefaults())
    assert ag._free_candidate_usable("openai") is False


@pytest.mark.asyncio()
async def test_rotate_free_models_walks_candidates(monkeypatch):
    ag = _make_agent()
    ag._provider_config.provider = "deepseek"
    instances: list = []

    class _FakeRotator:
        def __init__(self):
            self.failed_provider = None
            instances.append(self)

        def mark_provider_failed(self, provider):
            self.failed_provider = provider

        def candidates(self):
            return [("ollama", "m1"), ("openai", "m2"), ("groq", "m3")]

    monkeypatch.setattr(free_mod, "FreeModelRotator", _FakeRotator)
    usable = {"ollama": False, "openai": True, "groq": True}
    ag._free_candidate_usable = lambda provider: usable[provider]  # type: ignore[method-assign]
    escape_calls: list[str] = []

    async def _fake_escape(target, candidates_fn, messages, tools):
        model = candidates_fn()[0]
        escape_calls.append(model)
        return {"content": "rotated-good"} if model == "m3" else None

    ag._try_provider_escape = _fake_escape  # type: ignore[method-assign]
    good = await ag._rotate_free_models([], [])
    assert good == {"content": "rotated-good"}
    assert instances[-1].failed_provider == "deepseek"
    assert escape_calls == ["m2", "m3"]  # ollama skipped as unusable

    # All unusable -> escape never attempted, None returned.
    usable.update({"openai": False, "groq": False})
    escape_calls.clear()
    assert await ag._rotate_free_models([], []) is None
    assert escape_calls == []


# ── _auto_rotate_model gates and escape legs ──────────────────────────


@pytest.mark.asyncio()
async def test_auto_rotate_pinned_and_code_gates(monkeypatch):
    ag = _make_agent()
    monkeypatch.setenv("CODING_AGENT_PIN_PROVIDER", "1")
    assert await ag._auto_rotate_model({"content": "[API Error: 503]"}, [], []) is None
    monkeypatch.delenv("CODING_AGENT_PIN_PROVIDER", raising=False)

    assert await ag._auto_rotate_model({"content": "[API Error: 401]"}, [], []) is None
    assert await ag._auto_rotate_model({"content": "[API Error: 418]"}, [], []) is None

    async def _fake_rotate(messages, tools):
        return {"content": "free-rotated"}

    ag._rotate_free_models = _fake_rotate  # type: ignore[method-assign]
    rotated = await ag._auto_rotate_model({"content": "[API Error: 403]"}, [], [])
    assert rotated == {"content": "free-rotated"}


@pytest.mark.asyncio()
async def test_auto_rotate_escape_legs(monkeypatch):
    ag = _make_agent()
    ag.model = "my-model"
    ag._provider_config.provider = "openai"
    ag._same_provider_candidates = lambda: []  # type: ignore[method-assign]
    winner = {"target": None}
    gateway = {"v": True}
    ollama = {"v": False}
    ag._cline_gateway_usable = lambda: gateway["v"]  # type: ignore[method-assign]
    ag._ollama_reachable = lambda: ollama["v"]  # type: ignore[method-assign]

    async def _fake_escape(target, candidates_fn, messages, tools):
        return {"content": f"via-{target}"} if winner["target"] == target else None

    ag._try_provider_escape = _fake_escape  # type: ignore[method-assign]
    failed = {"content": "[API Error: 503] down"}

    winner["target"] = "cline-usage"
    assert (await ag._auto_rotate_model(failed, [], []))["content"] == "via-cline-usage"

    winner["target"] = "clinepass"
    assert (await ag._auto_rotate_model(failed, [], []))["content"] == "via-clinepass"

    gateway["v"] = False
    ollama["v"] = True
    winner["target"] = "ollama"
    assert (await ag._auto_rotate_model(failed, [], []))["content"] == "via-ollama"

    winner["target"] = None
    assert await ag._auto_rotate_model(failed, [], []) is None


# ── _try_candidate_model direct ───────────────────────────────────────


@pytest.mark.asyncio()
async def test_try_candidate_model_outcomes():
    ag = _make_agent()
    events: list = []
    ag.callbacks.on_event = events.append

    ag.llm_client = _FakeLLMClient([{"content": "candidate-good"}])
    msg = await ag._try_candidate_model("cand-model", [], [], quiet=True)
    assert msg == {"content": "candidate-good"}
    assert ag.model == "cand-model"
    assert ag.llm_client.model == "cand-model"
    assert events == []  # quiet: no MODEL_ROTATED event

    ag.llm_client = _FakeLLMClient([RuntimeError("boom")])
    assert await ag._try_candidate_model("cand-2", [], [], quiet=True) is None

    ag.llm_client = _FakeLLMClient([{"content": "[API Error: 500]"}])
    assert await ag._try_candidate_model("cand-3", [], [], quiet=True) is None

    ag.llm_client = _FakeLLMClient([{"content": "loud-good"}])
    assert (await ag._try_candidate_model("cand-4", [], []))["content"] == "loud-good"
    assert events, "non-quiet success must emit MODEL_ROTATED"


# ── goals / steer / queue / warn / inject ─────────────────────────────


def test_goal_status_steer_queue_and_warn_edges():
    ag = _make_agent()
    assert "No active goal" in ag.goal_status()
    ag.set_goal("ship the cov112 thing")
    assert "ship the cov112 thing" in ag.goal_status()

    # _warn_budget_once: no budget -> no warning state; bad goal swallowed.
    ag._warn_budget_once(ag.goals.goal)
    assert ag._budget_warned_for is None
    ag._warn_budget_once(None)  # type: ignore[arg-type]

    # steer: empty rejected, real text queued then drained exactly once.
    assert ag.steer("   ").startswith("Nothing to steer")
    assert ag.steer("focus on tests").startswith("Steer noted")
    assert ag._drain_steer_into_messages() is True
    assert ag.messages[-1] == {"role": "user", "content": "[steer] focus on tests"}
    assert ag._drain_steer_into_messages() is False

    # queue: empty rejected, real text taken once.
    assert ag.queue("").startswith("Nothing queued")
    assert ag.queue("afterwards").startswith("Queued")
    assert ag._take_queue() == ["afterwards"]
    assert ag._take_queue() == []
    assert ag._take_steer() == []


def test_maybe_inject_goal_once_and_reset_on_clear():
    ag = _make_agent()
    ag._maybe_inject_goal()  # no goal: signature reset, no message
    assert ag._goal_prompt_signature is None

    ag.set_goal("announce me")
    ag._maybe_inject_goal()
    ag._maybe_inject_goal()  # same signature: no duplicate
    goal_msgs = [m for m in ag.messages if "[goal]" in str(m.get("content", ""))]
    assert len(goal_msgs) == 1
    assert "announce me" in goal_msgs[0]["content"]

    ag.goals.clear()
    ag._maybe_inject_goal()
    assert ag._goal_prompt_signature is None


# ── _record_tool_use / _merge_loaded_tools / _select_tool_names ───────


def test_record_tool_use_dedup_cap_and_empty():
    ag = _make_agent()
    ag._record_tool_use(SimpleNamespace(name=""))
    assert ag._recent_tools == []
    for i in range(15):
        ag._record_tool_use(SimpleNamespace(name=f"Cov112Tool{i}"))
    assert len(ag._recent_tools) == 12
    assert ag._recent_tools[-1] == "cov112tool14"
    # Re-recording moves the name to the end without duplicating.
    ag._record_tool_use(SimpleNamespace(name="cov112tool14"))
    assert ag._recent_tools.count("cov112tool14") == 1
    assert ag._recent_tools[-1] == "cov112tool14"


def test_merge_loaded_tools_shapes_and_failure(monkeypatch):
    import tools.load_tools as lt

    ag = _make_agent()
    ag._merge_loaded_tools({"names": 123})  # not str/list -> ignored
    assert ag._loaded_tools == set()

    monkeypatch.setattr(lt, "resolve_requested", lambda names: {"loaded": {"cov112_loaded"}})
    ag._merge_loaded_tools({"names": "cov112_loaded"})  # bare string -> [string]
    assert ag._loaded_tools == {"cov112_loaded"}

    def _boom(names):
        raise RuntimeError("resolver down")

    monkeypatch.setattr(lt, "resolve_requested", _boom)
    ag._merge_loaded_tools({"names": ["whatever"]})  # swallowed
    assert ag._loaded_tools == {"cov112_loaded"}


def test_select_tool_names_no_prune_and_keyword_family(monkeypatch):
    ag = _make_agent()
    monkeypatch.setenv("CODING_AGENT_NO_PRUNE", "1")
    assert ag._select_tool_names(["read"]) is None
    monkeypatch.delenv("CODING_AGENT_NO_PRUNE", raising=False)

    ag._current_task_text = "please git commit this"
    selected = ag._select_tool_names(
        ["read", "git_push", "git_status", "bash", "sqlite_query", "unknown_xyz"]
    )
    # git family kept by keyword; sqlite_query pruned; unknown kept (safe).
    assert selected == ["bash", "git_push", "git_status", "read", "unknown_xyz"]


def test_select_tool_names_goal_lookup_failure_tolerated(monkeypatch):
    ag = _make_agent()
    monkeypatch.delenv("CODING_AGENT_NO_PRUNE", raising=False)
    ag._current_task_text = "hello"

    class _BadGoals:
        @property
        def goal(self):
            raise RuntimeError("goals exploded")

    ag.goals = _BadGoals()  # type: ignore[assignment]
    selected = ag._select_tool_names(["read", "unknown_xyz"])
    assert selected == ["read", "unknown_xyz"]


# ── _build_system / _in_plan_mode ─────────────────────────────────────


def test_build_system_no_prune_uses_full_menu(monkeypatch):
    ag = _make_agent()
    monkeypatch.setattr(al.registry, "prompt_description", lambda: "FULLTOOLMENU")
    monkeypatch.setattr(al.registry, "compact_description", lambda: "COMPACTMENU")
    monkeypatch.setenv("CODING_AGENT_NO_PRUNE", "1")
    assert "FULLTOOLMENU" in ag._build_system()
    monkeypatch.delenv("CODING_AGENT_NO_PRUNE", raising=False)
    assert "COMPACTMENU" in ag._build_system()


def test_in_plan_mode_exception_and_states(monkeypatch):
    import tools.plan_tools as plan_mod

    monkeypatch.setattr(plan_mod, "is_plan_mode", lambda: True)
    assert CodingAgent._in_plan_mode() is True

    def _boom():
        raise RuntimeError("plan state down")

    monkeypatch.setattr(plan_mod, "is_plan_mode", _boom)
    assert CodingAgent._in_plan_mode() is False


# ── _permission_mode_decision direct matrix ───────────────────────────


def test_permission_mode_decision_matrix(monkeypatch):
    import core.approval_hook as ah

    ag = _make_agent()
    level = {"v": "normal"}
    monkeypatch.setattr(
        ah, "resolve_permission_level", lambda name, tool: SimpleNamespace(value=level["v"])
    )
    tool = SimpleNamespace(name="cov112_whatever")

    level["v"] = "blocked"
    assert ag._permission_mode_decision(tool, "cov112_whatever")[0] == "block"

    level["v"] = "normal"
    ag.permission_mode = "bypassPermissions"
    assert ag._permission_mode_decision(tool, "cov112_whatever")[0] == "allow"

    # acceptEdits: NORMAL allowed, edit-named allowed, others blocked.
    ag.permission_mode = "acceptEdits"
    assert ag._permission_mode_decision(tool, "cov112_whatever")[0] == "allow"
    level["v"] = "requires_approval"
    assert ag._permission_mode_decision(tool, "write_file")[0] == "allow"
    assert ag._permission_mode_decision(tool, "bash_cmd")[0] == "block"

    # off: ALWAYS_ALLOW + read-only prefixes allowed, the rest blocked.
    ag.permission_mode = "off"
    level["v"] = "always_allow"
    assert ag._permission_mode_decision(tool, "anything")[0] == "allow"
    level["v"] = "normal"
    assert ag._permission_mode_decision(tool, "read_file")[0] == "allow"
    assert ag._permission_mode_decision(tool, "bash_cmd")[0] == "block"

    # auto: NORMAL allowed, approval-requiring deferred.
    ag.permission_mode = "auto"
    assert ag._permission_mode_decision(tool, "cov112_whatever")[0] == "allow"
    level["v"] = "requires_approval"
    assert ag._permission_mode_decision(tool, "cov112_whatever")[0] == "defer"

    # default: everything defers.
    ag.permission_mode = "default"
    assert ag._permission_mode_decision(tool, "cov112_whatever")[0] == "defer"


def test_permission_mode_decision_plan_mode(monkeypatch):
    import core.approval_hook as ah

    ag = _make_agent()
    ag._in_plan_mode = lambda: True  # type: ignore[method-assign]
    level = {"v": "normal"}
    monkeypatch.setattr(
        ah, "resolve_permission_level", lambda name, tool: SimpleNamespace(value=level["v"])
    )
    plan_tool = SimpleNamespace(name="EnterPlanMode")
    assert ag._permission_mode_decision(plan_tool, "enterplanmode")[0] == "allow"

    read_tool = SimpleNamespace(name="read_thing")
    assert ag._permission_mode_decision(read_tool, "read_thing")[0] == "allow"

    bash_tool = SimpleNamespace(name="bash_thing")
    decision, reason = ag._permission_mode_decision(bash_tool, "bash_thing")
    assert decision == "block"
    assert "plan mode is read-only" in reason

    level["v"] = "always_allow"
    assert ag._permission_mode_decision(bash_tool, "bash_thing")[0] == "allow"


# ── _execute_tool gates ───────────────────────────────────────────────


@pytest.mark.asyncio()
async def test_execute_tool_blocked_by_permission_mode(tool_registry, monkeypatch):
    executed: list = []

    class _WriteLike(ToolBase):
        name = "cov112_offtool"
        description = "state-modifying fake"
        parameters = {}

        async def execute(self, **kwargs) -> ToolOutput:
            executed.append(kwargs)
            return ToolOutput(text="ran")

    tool_registry(_WriteLike())
    import tools.plan_tools as plan_mod

    monkeypatch.setattr(plan_mod, "is_awaiting_approval", lambda: False)
    ag = _make_agent()
    ag._in_plan_mode = lambda: False  # type: ignore[method-assign]
    ag.permission_mode = "off"
    msg = await ag._execute_tool("cov112_offtool", {"_id": "c1"})
    assert msg["content"].startswith("Error: Tool 'cov112_offtool' blocked by permission mode")
    assert executed == []


@pytest.mark.asyncio()
async def test_execute_tool_plan_gate_resolver_failure_fails_closed(tool_registry, monkeypatch):
    executed: list = []

    class _Gated(ToolBase):
        name = "cov112_gatedtool"
        description = "gated fake"
        parameters = {}

        async def execute(self, **kwargs) -> ToolOutput:
            executed.append(kwargs)
            return ToolOutput(text="ran")

    tool_registry(_Gated())
    import core.approval_hook as ah
    import tools.plan_tools as plan_mod

    monkeypatch.setattr(plan_mod, "is_awaiting_approval", lambda: True)

    def _boom(name, tool):
        raise RuntimeError("level table down")

    monkeypatch.setattr(ah, "resolve_permission_level", _boom)
    ag = _make_agent()
    msg = await ag._execute_tool("cov112_gatedtool", {"_id": "c2"})
    assert "awaiting user approval" in msg["content"]
    assert executed == []


@pytest.mark.asyncio()
async def test_execute_tool_load_tools_merges_before_running(monkeypatch):
    class _FakeLoadTools(ToolBase):
        name = "load_tools"
        description = "fake loader"
        parameters = {}

        async def execute(self, **kwargs) -> ToolOutput:
            return ToolOutput(text="Loaded 0 tool(s)")

    fake = _FakeLoadTools()
    previous = registry._tools.get("load_tools")
    registry.register(fake)
    try:
        import tools.plan_tools as plan_mod

        monkeypatch.setattr(plan_mod, "is_awaiting_approval", lambda: False)
        ag = _make_agent()
        ag._in_plan_mode = lambda: False  # type: ignore[method-assign]
        merged: list = []
        ag._merge_loaded_tools = lambda args: merged.append(args)  # type: ignore[method-assign]
        msg = await ag._execute_tool("load_tools", {"_id": "c9", "names": ["read"]})
        assert merged == [{"_id": "c9", "names": ["read"]}]
        assert msg["content"] == "Loaded 0 tool(s)"
    finally:
        if previous is None:
            registry._tools.pop("load_tools", None)
        else:
            registry._tools["load_tools"] = previous


@pytest.mark.asyncio()
async def test_execute_tool_write_verify_branches(tmp_path, monkeypatch):
    class _FakeWrite(ToolBase):
        name = "Write"
        description = "fake write"
        parameters = {}

        async def execute(self, **kwargs) -> ToolOutput:
            return ToolOutput(text="written")

    fake_write = _FakeWrite()
    original_get = registry.get

    def _fake_get(name):
        if name == "Write":
            return fake_write
        return original_get(name)

    monkeypatch.setattr(registry, "get", _fake_get)
    import tools.plan_tools as plan_mod

    monkeypatch.setattr(plan_mod, "is_awaiting_approval", lambda: False)

    ag = _make_agent()
    ag._in_plan_mode = lambda: False  # type: ignore[method-assign]
    verify_calls: list = []

    async def _fake_verify(tool_args):
        verify_calls.append(tool_args)
        return "\n\n[verify] all good"

    ag._run_verify_loop = _fake_verify  # type: ignore[method-assign]

    good = tmp_path / "good.py"
    good.write_text("x = 1\n", encoding="utf-8")
    msg = await ag._execute_tool("Write", {"_id": "w1", "file_path": str(good), "content": "x = 1"})
    assert msg["content"].endswith("[verify] all good")
    assert len(verify_calls) == 1

    broken = tmp_path / "broken.py"
    broken.write_text("def broken(:\n", encoding="utf-8")
    verify_calls.clear()
    msg = await ag._execute_tool(
        "Write", {"_id": "w2", "file_path": str(broken), "content": "def broken(:"}
    )
    assert "syntax error after your edit" in msg["content"]
    assert verify_calls == []  # syntax error short-circuits the verify loop


# ── _run_verify_loop / _fresh_context_review / _verify_python_edit ────


@pytest.mark.asyncio()
async def test_run_verify_loop_gates_and_report(monkeypatch):
    import core.verify_loop as vl

    ag = _make_agent()
    ag._verify_disabled = True  # type: ignore[attr-defined]
    assert await ag._run_verify_loop({"file_path": "x.py"}) == ""
    del ag._verify_disabled  # type: ignore[attr-defined]

    monkeypatch.setattr(vl, "is_enabled", lambda: False)
    assert await ag._run_verify_loop({"file_path": "x.py"}) == ""

    monkeypatch.setattr(vl, "is_enabled", lambda: True)
    monkeypatch.setattr(vl, "is_code_file", lambda p: p.endswith(".py"))
    assert await ag._run_verify_loop({"file_path": "README.md"}) == ""
    assert await ag._run_verify_loop({}) == ""

    async def _fake_run(path, reviewer=None):
        return {"path": path, "reviewer": reviewer}

    monkeypatch.setattr(vl, "run_verify_loop", _fake_run)
    monkeypatch.setattr(vl, "render_report", lambda report: f"rendered:{report['path']}")
    out = await ag._run_verify_loop({"file_path": "mod.py"})
    assert out == "rendered:mod.py"

    def _boom():
        raise RuntimeError("verify exploded")

    monkeypatch.setattr(vl, "is_enabled", _boom)
    failed = await ag._run_verify_loop({"file_path": "mod.py"})
    assert failed.startswith("\n\n[verify] internal error: verify exploded")
    assert len(failed) <= 200


@pytest.mark.asyncio()
async def test_fresh_context_review_builds_isolated_reviewer(monkeypatch):
    ag = _make_agent()
    instances: list = []

    class _FakeReviewer:
        run_result = "VERDICT: OK"

        def __init__(self, **kwargs):
            self.kwargs = kwargs
            instances.append(self)

        async def run(self, prompt, max_turns=None):
            self.prompt = prompt
            self.max_turns = max_turns
            return type(self).run_result

    monkeypatch.setattr(al, "CodingAgent", _FakeReviewer)
    result = await ag._fresh_context_review("the-diff-body")
    assert result == "VERDICT: OK"
    reviewer = instances[-1]
    assert reviewer._verify_disabled is True  # type: ignore[attr-defined]
    assert "the-diff-body" in reviewer.prompt
    assert "VERDICT: OK" in reviewer.prompt
    assert reviewer.kwargs["temperature"] == 0.0
    assert isinstance(reviewer.kwargs["max_tokens"], int)
    assert reviewer.kwargs["max_tokens"] <= 2048
    assert reviewer.max_turns == 8

    _FakeReviewer.run_result = None
    assert await ag._fresh_context_review("d2") == ""


def test_verify_python_edit_variants(tmp_path):
    assert CodingAgent._verify_python_edit({"file_path": "notes.txt"}) is None
    assert CodingAgent._verify_python_edit({"file_path": 123}) is None
    assert CodingAgent._verify_python_edit({}) is None
    missing = tmp_path / "missing.py"
    assert CodingAgent._verify_python_edit({"file_path": str(missing)}) is None

    good = tmp_path / "good.py"
    good.write_text("x = 1\n", encoding="utf-8")
    assert CodingAgent._verify_python_edit({"file_path": str(good)}) is None

    bad = tmp_path / "bad.py"
    bad.write_text("def broken(:\n", encoding="utf-8")
    result = CodingAgent._verify_python_edit({"file_path": str(bad)})
    assert result is not None
    assert "syntax error after your edit" in result
    assert str(bad) in result


# ── _verify_final_answer ──────────────────────────────────────────────


@pytest.mark.asyncio()
async def test_verify_final_answer_paths(monkeypatch):
    import core.reflection as reflection_mod

    ag = _make_agent()
    ag.verify_completions = True

    assert await ag._verify_final_answer("req", "") == ""
    assert await ag._verify_final_answer("req", "[API Error: 500]") == "[API Error: 500]"

    async def _boom(request, content, llm_caller=None, max_iterations=1):
        raise RuntimeError("reflection down")

    monkeypatch.setattr(reflection_mod, "reflect_on_output", _boom)
    assert await ag._verify_final_answer("req", "original") == "original"

    async def _improved(request, content, llm_caller=None, max_iterations=1):
        # Exercise the _caller closure (llm_client.chat_nonstreaming).
        reply = await llm_caller("reflect-prompt")
        assert reply == "better"
        return SimpleNamespace(improved=True, overall_score=0.91, improved_output="better")

    ag.llm_client = SimpleNamespace(chat_nonstreaming=AsyncMock(return_value={"content": "better"}))
    monkeypatch.setattr(reflection_mod, "reflect_on_output", _improved)
    assert await ag._verify_final_answer("req", "original") == "better"

    async def _not_improved(request, content, llm_caller=None, max_iterations=1):
        return SimpleNamespace(improved=False, overall_score=0.5, improved_output="unused")

    monkeypatch.setattr(reflection_mod, "reflect_on_output", _not_improved)
    assert await ag._verify_final_answer("req", "original") == "original"

    ag.verify_completions = False
    assert await ag._verify_final_answer("req", "plain") == "plain"


# ── _parse_tool_call / _parallel_safe / _batch_tool_calls ─────────────


def test_parse_tool_call_malformed_shapes():
    name, args = CodingAgent._parse_tool_call(
        {"id": "c1", "function": {"name": "Read", "arguments": "[1, 2]"}}, 0
    )
    assert name == "Read"
    assert args["_id"] == "c1"
    assert "must be a JSON object" in args["_malformed_arguments"]

    name, args = CodingAgent._parse_tool_call({"function": {"name": "Read", "arguments": ""}}, 7)
    assert args == {"_id": "call_7"}

    name, args = CodingAgent._parse_tool_call(
        {"id": "c9", "function": {"name": "Write", "arguments": '{"path": "a.py"}'}}, 0
    )
    assert args == {"path": "a.py", "_id": "c9"}


def test_parallel_safe_env_import_and_levels(tool_registry, monkeypatch):
    import core.parallel_executor as pe

    monkeypatch.setenv("CODING_AGENT_NO_PARALLEL", "1")
    assert CodingAgent._parallel_safe("Read") is False
    monkeypatch.delenv("CODING_AGENT_NO_PARALLEL", raising=False)

    monkeypatch.setitem(sys.modules, "core.parallel_executor", None)
    assert CodingAgent._parallel_safe("Read") is False
    monkeypatch.setitem(sys.modules, "core.parallel_executor", pe)

    monkeypatch.setattr(pe, "READ_ONLY_TOOLS", {"cov112_r", "cov112_r_enum", "cov112_r_normal"})

    class _ReadTool(ToolBase):
        name = "cov112_r"
        description = "read-ish"
        parameters = {}
        permission_level = "ALWAYS_ALLOW"

        async def execute(self, **kwargs) -> ToolOutput:
            return ToolOutput(text="ok")

    class _EnumTool(ToolBase):
        name = "cov112_r_enum"
        description = "enum level"
        parameters = {}

        async def execute(self, **kwargs) -> ToolOutput:
            return ToolOutput(text="ok")

    class _NormalTool(ToolBase):
        name = "cov112_r_normal"
        description = "normal level"
        parameters = {}

        async def execute(self, **kwargs) -> ToolOutput:
            return ToolOutput(text="ok")

    tool_registry(_ReadTool())
    enum_tool = _EnumTool()
    enum_tool.permission_level = SimpleNamespace(value="always_allow")  # type: ignore[assignment]
    tool_registry(enum_tool)
    tool_registry(_NormalTool())

    assert CodingAgent._parallel_safe("cov112_r") is True
    assert CodingAgent._parallel_safe("cov112_r_enum") is True
    assert CodingAgent._parallel_safe("cov112_r_normal") is False
    monkeypatch.setattr(pe, "READ_ONLY_TOOLS", {"cov112_missing"})
    assert CodingAgent._parallel_safe("cov112_missing") is False


def test_batch_tool_calls_grouping():
    ag = _make_agent()
    ag._parallel_safe = lambda name: name.startswith("par")  # type: ignore[method-assign]

    def _tc(name, cid):
        return {"id": cid, "function": {"name": name, "arguments": "{}"}}

    batches = ag._batch_tool_calls(
        [_tc("par_a", "1"), _tc("par_b", "2"), _tc("seq_a", "3"), _tc("par_c", "4")]
    )
    assert [[name for name, _ in batch] for batch in batches] == [
        ["par_a", "par_b"],
        ["seq_a"],
        ["par_c"],
    ]


# ── _structural_summary ───────────────────────────────────────────────


def test_structural_summary_with_bad_args_files_and_errors():
    messages = [
        {"role": "user", "content": "hi"},
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "function": {
                        "name": "Read",
                        "arguments": json.dumps({"file_path": "/tmp/cov112/a.py"}),
                    }
                },
                {"function": {"name": "Read", "arguments": "{bad json"}},
            ],
        },
        {"role": "tool", "content": "Error: first failure"},
        {"role": "tool", "content": "Error: second failure"},
        {"role": "tool", "content": "fine"},
        {"role": "user", "content": "again"},
    ]
    summary = CodingAgent._structural_summary(messages)
    assert "2 user turns, 2 tool calls (Readx2)" in summary
    assert "Files touched: /tmp/cov112/a.py" in summary
    assert "Recent errors (untrusted tool output" in summary
    assert "- [DATA] Error: first failure [/DATA]" in summary


# ── run() oversized / empty final / queued / parallel batch ───────────


@pytest.mark.asyncio()
async def test_run_rejects_oversized_input(monkeypatch):
    monkeypatch.setattr(al, "MAX_USER_MESSAGE_CHARS", 10)
    ag = _make_agent()
    result = await ag.run("x" * 30, max_turns=1)
    assert result.startswith("[ERR] Input too large (30 chars > 10 char limit)")


@pytest.mark.asyncio()
async def test_run_empty_final_answer_explained():
    ag = _make_agent()
    ag.messages = _seeded()
    ag.llm_client = _FakeLLMClient([{"content": "   "}])
    result = await ag.run("hi", max_turns=2)
    assert "returned an empty reply" in result
    assert ag.messages[-1]["content"] == result


@pytest.mark.asyncio()
async def test_run_queued_followup_appended_and_noted():
    ag = _make_agent()
    ag.messages = _seeded()
    ag.queue("then do the followup")
    ag.llm_client = _FakeLLMClient([{"content": "done"}])
    result = await ag.run("hi", max_turns=2)
    assert result == "done\n[queued] then do the followup"
    assert {"role": "user", "content": "then do the followup"} in ag.messages
    assert ag._take_queue() == []


@pytest.mark.asyncio()
async def test_run_parallel_safe_batch_executes_together(tool_registry, monkeypatch):
    executed: list[str] = []

    def _make_tool(tool_name):
        class _ParTool(ToolBase):
            name = tool_name
            description = "parallel fake"
            parameters = {}

            async def execute(self, **kwargs) -> ToolOutput:
                executed.append(tool_name)
                return ToolOutput(text=f"{tool_name}-result")

        return _ParTool()

    tool_registry(_make_tool("cov112_par_a"))
    tool_registry(_make_tool("cov112_par_b"))
    import tools.plan_tools as plan_mod

    monkeypatch.setattr(plan_mod, "is_awaiting_approval", lambda: False)

    ag = _make_agent()
    ag.messages = _seeded()
    ag._in_plan_mode = lambda: False  # type: ignore[method-assign]
    ag._parallel_safe = lambda name: True  # type: ignore[method-assign]

    def _tc(tool_name, cid):
        return {
            "id": cid,
            "type": "function",
            "function": {"name": tool_name, "arguments": "{}"},
        }

    ag.llm_client = _FakeLLMClient(
        [
            {"content": "", "tool_calls": [_tc("cov112_par_a", "p1"), _tc("cov112_par_b", "p2")]},
            {"content": "all done"},
        ]
    )
    result = await ag.run("go", max_turns=3)
    assert result == "all done"
    assert sorted(executed) == ["cov112_par_a", "cov112_par_b"]
    tool_msgs = [m for m in ag.messages if m.get("role") == "tool"]
    assert {m["content"] for m in tool_msgs} == {
        "cov112_par_a-result",
        "cov112_par_b-result",
    }


# ── save_session / restore_session goal handling ──────────────────────


class _GoalSessionStore:
    def __init__(self, file: Path, load_raises=False):
        self._file = file
        self._load_raises = load_raises
        self.saved: list[dict] = []

    def save(self, conversation_id, messages, model, provider, meta):
        self.saved.append(
            {
                "conversation_id": conversation_id,
                "messages": messages,
                "model": model,
                "provider": provider,
                "meta": meta,
            }
        )
        return self._file

    def load(self, conversation_id):
        if self._load_raises:
            raise RuntimeError("record unreadable")
        return {"messages": [], "conversation_id": conversation_id}

    def _path(self, conversation_id):
        return self._file


def test_save_session_with_goal_extends_record(tmp_path, monkeypatch):
    ag = _make_agent()
    ag.messages = [{"role": "user", "content": "hi"}]
    ag.set_goal("persist this goal")
    store_file = tmp_path / "session.json"
    store = _GoalSessionStore(store_file)
    monkeypatch.setattr(al, "get_session_store", lambda: store)

    path = ag.save_session()
    assert path == str(store_file)
    assert store.saved[0]["meta"]["goal"]["text"] == "persist this goal"
    record = json.loads(store_file.read_text(encoding="utf-8"))
    assert record["goal"]["text"] == "persist this goal"


def test_save_session_goal_record_failure_still_returns_path(tmp_path, monkeypatch):
    ag = _make_agent()
    ag.messages = [{"role": "user", "content": "hi"}]
    ag.set_goal("goal with broken record")
    store_file = tmp_path / "session.json"
    store = _GoalSessionStore(store_file, load_raises=True)
    monkeypatch.setattr(al, "get_session_store", lambda: store)
    assert ag.save_session() == str(store_file)  # extend-record failure swallowed


def test_restore_session_goal_round_trip_and_failure(monkeypatch):
    source = _make_agent()
    source.set_goal("restored goal text")
    goal_data = source.goals.to_dict()
    assert goal_data is not None

    target = _make_agent()
    target.restore_session(
        {
            "messages": [{"role": "user", "content": "old"}],
            "conversation_id": "conv_cov112",
            "meta": {"turn_count": 3},
            "model": "old-model",
            "goal": goal_data,
        }
    )
    assert target.goals.goal is not None
    assert target.goals.goal.text == "restored goal text"
    assert target.turn_count == 3

    def _boom(session):
        raise RuntimeError("goal restore exploded")

    monkeypatch.setattr(al, "goal_from_session", _boom)
    target.restore_session({"messages": [{"role": "user", "content": "x"}]})
    assert target.messages == [{"role": "user", "content": "x"}]  # failure swallowed


# ── harness_bridge.stop() robustness (post-audit fix) ────────────────────


@pytest.mark.asyncio()
async def test_stop_wait_generic_exception_still_clears_connected(monkeypatch) -> None:
    """proc.wait() raising a non-TimeoutExpired must not wedge stop():
    _connected is cleared and no exception escapes."""
    monkeypatch.setattr(hb, "_terminate_process_tree", lambda pid: None)

    class _Proc:
        pid = 4242

        def terminate(self):
            pass

        def wait(self, timeout=None):
            raise RuntimeError("wait exploded")

        def kill(self):
            raise AssertionError("kill must not be called for non-timeout waits")

    b = hb.HarnessBridge()
    b._harness_proc = _Proc()
    b._connected = True
    await b.stop()
    assert b._harness_proc is None
    assert b.connected is False
