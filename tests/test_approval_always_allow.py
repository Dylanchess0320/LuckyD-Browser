"""Regression: console "a" (always allow) must stick for the session.

Bug: main._console_approval searched get_hooks().before_tool for an entry
with set_permission, but the registry holds bound methods — hasattr on a
bound method never matches, so "always allow" printed its confirmation
yet registered nothing and re-prompted on every call. The hook now also
honors reason="always allow" itself (session memory + permission table).
"""

from __future__ import annotations

import pytest

import core.trust as trust_mod
from core.approval_hook import ApprovalHook
from core.types import HookContext, ToolApprovalResult


@pytest.fixture()
def trust_tmp(monkeypatch, tmp_path):
    from core.approval_hook import _TOOL_PERMISSIONS

    saved_levels = dict(_TOOL_PERMISSIONS)  # set_permission mutates this global
    monkeypatch.setenv("LUCKYD_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(trust_mod, "_policy", None)
    monkeypatch.setattr(trust_mod, "_audit_log", None)
    yield tmp_path
    _TOOL_PERMISSIONS.clear()
    _TOOL_PERMISSIONS.update(saved_levels)
    monkeypatch.setattr(trust_mod, "_policy", None)
    monkeypatch.setattr(trust_mod, "_audit_log", None)


@pytest.fixture()
def ctx():
    return HookContext(turn=0, messages=[], config=None)


def test_always_allow_callback_remembered_for_session(trust_tmp, ctx):
    calls = []

    def cb(request):
        calls.append(request.tool_name)
        return ToolApprovalResult(approved=True, reason="always allow")

    hook = ApprovalHook(approval_callback=cb, session_id="always-allow-test")
    assert hook.before_tool("Write", {"path": "a.py"}, ctx) is None
    # Task 2 policy: Write is consequential — "always allow" no longer
    # sticks for it; every Write asks individually.
    assert hook.before_tool("Write", {"path": "b.py"}, ctx) is None
    assert calls == ["Write", "Write"]
    assert "write" not in hook._session_allow


def test_plain_yes_does_not_remember(trust_tmp, ctx):
    calls = []

    def cb(request):
        calls.append(request.tool_name)
        return ToolApprovalResult(approved=True)

    hook = ApprovalHook(approval_callback=cb, session_id="yes-only-test")
    assert hook.before_tool("Write", {"path": "a.py"}, ctx) is None
    assert hook.before_tool("Write", {"path": "b.py"}, ctx) is None
    assert calls == ["Write", "Write"]


def test_console_always_allow_unwraps_bound_method_hook(monkeypatch, ctx):
    """main._console_approval must find set_permission via __self__."""
    import main
    from core.hooks import Hooks

    class FakeHook:
        def __init__(self):
            self.calls = []

        def before_tool(self, tool_name, tool_args, ctx):  # bound-method entry
            return None

        def set_permission(self, tool_name, level):
            self.calls.append((tool_name, level))

    fake = FakeHook()
    hooks = Hooks()
    hooks.register_before_tool(fake.before_tool)  # bound method, like production
    monkeypatch.setattr(main, "get_hooks", lambda: hooks)
    monkeypatch.setattr("sys.stdin", _Stdin("a\n"))

    class Req:
        tool_name = "Bash"
        tool_args = {"command": "ls"}

    result = main._console_approval(Req())
    assert result.approved is True
    assert result.reason == "always allow"
    assert len(fake.calls) == 1
    assert fake.calls[0][0] == "Bash"


class _Stdin:
    def __init__(self, text):
        self._text = text

    def readline(self):
        return self._text
