"""Regression tests for LuckyD Browser and LuckyD Code hardening fixes."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

_REPO = Path(__file__).resolve().parent.parent
_BROWSER = _REPO / "browser"
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))


# ── LuckyD Code: bridge.py ───────────────────────────────────────────────


@pytest.mark.asyncio
async def test_bridge_run_agent_stream_uses_stream_callback(monkeypatch):
    import bridge

    monkeypatch.setattr(bridge, "get_config", lambda: {"api_key": "k", "base_url": None})
    monkeypatch.setattr(bridge, "resolve_model", lambda **kwargs: "m")

    class CallbackOnlyAgent:
        def __init__(self, model):
            self.model = model
            self.stream_callback = None

        async def run(self, prompt):
            assert self.stream_callback is not None
            self.stream_callback("hello ")
            self.stream_callback("world")
            return "hello world"

    monkeypatch.setattr(bridge, "CodingAgent", CallbackOnlyAgent)

    chunks = [json.loads(c) async for c in bridge.run_agent_stream("hi")]
    assert chunks == [
        {"type": "chunk", "content": "hello "},
        {"type": "chunk", "content": "world"},
    ]


# ── LuckyD Code: core/agent_loop.py ──────────────────────────────────────


def test_agent_reset_preserves_global_hooks():
    from core.agent_loop import CodingAgent
    from core.hooks import get_hooks, register_plugin, reset_hooks

    class _SentinelHook:
        def install(self, hooks):
            hooks.before_tool.append(self.before_tool)

        def before_tool(self, name, args, ctx):
            return None

    reset_hooks()
    try:
        sentinel = _SentinelHook()
        register_plugin(sentinel)
        assert len(get_hooks().before_tool) == 1

        ag = CodingAgent.__new__(CodingAgent)
        ag.messages = [{"role": "user", "content": "hi"}]
        ag.turn_count = 3
        ag._no_tool_call_turns = 1
        ag._consecutive_failed_tool_turns = 1
        ag._last_extraction_msg_count = 2
        ag._last_memory_refresh_turn = 1
        ag._memory_context = "ctx"
        ag._result_handler = None
        ag.reset()

        assert ag.messages == []
        assert len(get_hooks().before_tool) == 1
    finally:
        reset_hooks()


# ── LuckyD Code: sandbox.py ──────────────────────────────────────────────


def test_sandbox_restore_checkpoint_preserves_ignored_dirs(tmp_path):
    import sandbox

    work = tmp_path / "work"
    ck_root = tmp_path / "cks"
    work.mkdir()
    ck_root.mkdir()
    (work / "keep.txt").write_text("original", encoding="utf-8")
    (work / ".git").mkdir()
    (work / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (work / ".venv").mkdir()
    (work / ".venv" / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")

    ck1 = sandbox._create_checkpoint(str(work), str(ck_root))
    ck2 = sandbox._create_checkpoint(str(work), str(ck_root))
    assert ck1 is not None and ck2 is not None
    assert ck1 != ck2

    (work / "keep.txt").write_text("mutated", encoding="utf-8")
    (work / "extra.txt").write_text("junk", encoding="utf-8")

    sandbox._restore_checkpoint(str(work), ck1)

    assert (work / "keep.txt").read_text(encoding="utf-8") == "original"
    assert not (work / "extra.txt").exists()
    assert (work / ".git" / "HEAD").exists()
    assert (work / ".venv" / "pyvenv.cfg").exists()


# ── LuckyD Code: lsp_server.py ───────────────────────────────────────────


def test_lsp_uri_roundtrip_standard_three_slash():
    import lsp_server

    posix_uri = "file:///home/dylan/example%20dir/app.py"
    p = lsp_server._uri_to_path(posix_uri)
    # A POSIX path is not `is_absolute()` under WindowsPath; the string
    # form below is the cross-platform contract.
    assert p.is_absolute() or str(p).startswith(("/", "\\"))
    assert str(p).replace("\\", "/") == "/home/dylan/example dir/app.py"

    # Legacy malformed 4-slash URIs remain supported.
    assert str(lsp_server._uri_to_path("file:////home/dylan/a.py")).replace("\\", "/") == (
        "/home/dylan/a.py"
    )

    out_uri = lsp_server._path_to_uri(Path("/home/dylan/app.py"))
    assert out_uri.startswith("file:///")
    assert not out_uri.startswith("file:////")


# ── LuckyD Code: core/parallel_executor.py ───────────────────────────────


@pytest.mark.asyncio
async def test_parallel_executor_dispatches_tool_execute_and_propagates_cancel(monkeypatch):
    from core.parallel_executor import ParallelExecutor, ToolCall
    from tools.base import ToolOutput

    class FakeTool:
        async def execute(self, value: str) -> ToolOutput:
            return ToolOutput(text=f"ok:{value}")

    class CancelTool:
        async def execute(self) -> ToolOutput:
            raise asyncio.CancelledError()

    tools = {"fake_tool": FakeTool(), "cancel_tool": CancelTool()}
    monkeypatch.setattr("core.parallel_executor.registry.get", lambda name: tools.get(name))

    ex = ParallelExecutor()
    batch = await ex.execute_batch([ToolCall(id="1", name="fake_tool", arguments={"value": "x"})])
    assert batch.results[0].success is True
    assert batch.results[0].output == "ok:x"

    with pytest.raises(asyncio.CancelledError):
        await ex.execute_batch([ToolCall(id="2", name="cancel_tool", arguments={})])


# ── LuckyD Code: core/run_lock.py ────────────────────────────────────────


@pytest.mark.asyncio
async def test_run_lock_cancelled_waiter_does_not_leak(monkeypatch):
    from core import run_lock

    state = run_lock._LockState("cancel_test")

    entered = threading.Event()
    release_os = threading.Event()

    def slow_os_acquire(timeout, cancel=None):
        entered.set()
        release_os.wait(2.0)
        return None if (cancel is not None and cancel.is_set()) else 999

    monkeypatch.setattr(state, "_os_acquire", slow_os_acquire)

    async def waiter():
        cm = run_lock._ExclusiveRun("cancel_test", timeout=5.0)
        cm._state = state
        async with cm:
            pass

    task = asyncio.create_task(waiter())
    await asyncio.to_thread(entered.wait, 1.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    release_os.set()
    time.sleep(0.05)
    assert state._owner is None
    assert state._count == 0


# ── LuckyD Code: core/session_store.py ───────────────────────────────────


def test_session_store_punctuation_ids_do_not_collide(tmp_path):
    from core.session_store import SessionStore

    store = SessionStore(sessions_dir=tmp_path)
    p1 = store.save("!!!", [{"role": "user", "content": "one"}])
    p2 = store.save("???", [{"role": "user", "content": "two"}])
    assert p1 != p2
    assert p1.name != ".json"
    assert p2.name != ".json"


# ── LuckyD Code: web_server.py ───────────────────────────────────────────


def test_web_server_denies_luckyd_code_dir_and_finds_bound_approval_hook():
    import web_server
    from core.approval_hook import ApprovalHook
    from core.hooks import register_plugin, reset_hooks

    handler = web_server.HQHandler.__new__(web_server.HQHandler)
    secret = web_server.PROJECT_DIR / ".luckyd-code" / "hq_token"
    assert handler._path_denied(secret) != ""

    reset_hooks()
    prev = web_server._APPROVAL_HOOK
    web_server._APPROVAL_HOOK = None
    try:
        hook = ApprovalHook(session_id="t")
        register_plugin(hook)
        assert web_server._approval_hook() is hook
    finally:
        web_server._APPROVAL_HOOK = prev
        reset_hooks()


# ── LuckyD Browser: terminal_server.py ───────────────────────────────────


def test_terminal_origin_allowed(monkeypatch):
    monkeypatch.syspath_prepend(str(_BROWSER))
    from browser_core.terminal_server import _origin_allowed

    def _ws(origin):
        headers = {"Origin": origin} if origin is not None else {}
        return SimpleNamespace(request=SimpleNamespace(headers=headers))

    assert _origin_allowed(_ws(None)) is True
    assert _origin_allowed(_ws("http://127.0.0.1:9880")) is True
    assert _origin_allowed(_ws("http://localhost:8000")) is True
    assert _origin_allowed(_ws("https://[::1]:8443")) is True
    assert _origin_allowed(_ws("null")) is False
    assert _origin_allowed(_ws("https://evil.example")) is False
    assert _origin_allowed(_ws("javascript:alert(1)")) is False


# ── LuckyD Browser: updater.py ───────────────────────────────────────────


def test_release_downloader_rejects_insecure_redirect_and_cleans_part(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(_BROWSER))
    from browser_core.updater import ReleaseDownloader

    class _FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def geturl(self):
            return "http://evil.example/setup.exe"

        headers = {"Content-Length": "4"}

        def read(self, n):
            return b"data"

    monkeypatch.setattr("urllib.request.urlopen", lambda req, timeout=30: _FakeResp())
    dest = tmp_path / "LuckyDBrowserSetup.exe"
    dl = ReleaseDownloader("https://github.com/org/repo/releases/download/v1/a.exe", dest)
    errors: list[str] = []
    dl.failed.connect(errors.append)
    dl.run()
    assert errors and "insecure redirect" in errors[0].lower()
    assert not dest.exists()
    assert not dest.with_suffix(".exe.part").exists()
