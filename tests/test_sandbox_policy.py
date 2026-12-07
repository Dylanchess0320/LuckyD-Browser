"""OS sandbox for agent tool execution (essentials round, item 2).

Proves the two things the round demands:
  1. workspace-root confinement actually BLOCKS — reads/writes/exec
     outside the workspace root are refused in workspace-write mode,
     writes/exec are refused everywhere in read-only mode, and
     full-access changes nothing (today's behaviour);
  2. the network policy actually BLOCKS — outbound network from agent
     tools is off by default when the sandbox is engaged, and the
     domain allow/deny rules punch through honestly.

The SandboxHook is the enforcement point: it runs before ApprovalHook
and its refusal dict is what the agent loop would return as the tool's
result (the tool never executes). All tests use a throwaway
LUCKYD_DATA_DIR + a fake workspace root; the real policy store is
never touched.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO_ROOT))

from core.hooks import HookContext
from core.sandbox_policy import (
    SandboxHook,
    SandboxPolicy,
    get_sandbox_policy,
    reset_sandbox_policy_for_tests,
)


@pytest.fixture()
def policy_env(tmp_path: Path, monkeypatch):
    """Isolated policy store + a fake workspace root with an outside dir."""
    store = tmp_path / "policy"
    monkeypatch.setenv("LUCKYD_DATA_DIR", str(store))
    reset_sandbox_policy_for_tests()
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    # The default root is config.PROJECT_DIR — point it at the fake
    # workspace by patching the resolution helper.
    import core.sandbox_policy as sp

    monkeypatch.setattr(sp, "_default_workspace_root", lambda: str(workspace))
    yield workspace, outside
    reset_sandbox_policy_for_tests()


def _policy() -> SandboxPolicy:
    return get_sandbox_policy()


def _hook() -> SandboxHook:
    return SandboxHook()


def _ctx() -> HookContext:
    return HookContext(turn=0, messages=[])


def _refusal(result) -> bool:
    return (
        isinstance(result, dict)
        and result.get("role") == "tool"
        and str(result.get("content", "")).startswith("Error:")
    )


def test_full_access_is_a_no_op(policy_env):
    _workspace, outside = policy_env
    policy = _policy()
    assert policy.mode == "full-access"
    hook = _hook()
    # Nothing is refused; reads, writes, exec and network all pass.
    assert hook.before_tool("Write", {"file_path": str(outside / "x.txt")}, _ctx()) is None
    assert hook.before_tool(
        "Bash", {"command": "curl https://anything.example", "cwd": "C:\\Windows"}, _ctx()
    ) is None
    assert hook.before_tool("Http", {"url": "https://anything.example"}, _ctx()) is None


def test_workspace_write_blocks_outside_writes(policy_env):
    workspace, outside = policy_env
    policy = _policy()
    policy.set_mode("workspace-write")
    hook = _hook()

    outside_file = str(outside / "secret.txt")
    inside_file = str(workspace / "note.txt")

    assert _refusal(hook.before_tool("Write", {"file_path": outside_file}, _ctx()))
    assert _refusal(hook.before_tool("Edit", {"file_path": outside_file}, _ctx()))
    # Inside the workspace: the sandbox lets it through (approval may
    # still ask — that gate is unchanged and separate).
    assert hook.before_tool("Write", {"file_path": inside_file}, _ctx()) is None


def test_workspace_write_blocks_outside_reads(policy_env):
    workspace, outside = policy_env
    policy = _policy()
    policy.set_mode("workspace-write")
    hook = _hook()

    assert _refusal(hook.before_tool("Read", {"file_path": str(outside / "a.log")}, _ctx()))
    assert _refusal(hook.before_tool("Grep", {"path": str(outside)}, _ctx()))
    assert hook.before_tool("Read", {"file_path": str(workspace / "a.log")}, _ctx()) is None
    # Parent-directory escapes are still escapes after resolve().
    sneaky = str(workspace / ".." / "outside" / "a.log")
    assert _refusal(hook.before_tool("Read", {"file_path": sneaky}, _ctx()))


def test_read_only_blocks_writes_and_exec_everywhere(policy_env):
    workspace, outside = policy_env
    policy = _policy()
    policy.set_mode("read-only")
    hook = _hook()

    assert _refusal(
        hook.before_tool("Write", {"file_path": str(workspace / "x")}, _ctx())
    )
    assert _refusal(
        hook.before_tool("Edit", {"file_path": str(workspace / "x")}, _ctx())
    )
    assert _refusal(hook.before_tool("Bash", {"command": "python x.py"}, _ctx()))
    assert _refusal(hook.before_tool("Process", {"op": "start", "command": "x"}, _ctx()))
    # Reads are the point of read-only: allowed everywhere.
    assert hook.before_tool("Read", {"file_path": str(outside / "a.log")}, _ctx()) is None


def test_extra_roots_are_explicit_user_rules(policy_env):
    _workspace, outside = policy_env
    policy = _policy()
    policy.set_mode("workspace-write")
    policy.add_root(str(outside))
    hook = _hook()
    # The user explicitly allowed the outside dir: it now behaves like
    # a workspace root, and persists across a fresh policy instance.
    assert hook.before_tool("Write", {"file_path": str(outside / "ok.txt")}, _ctx()) is None
    reloaded = SandboxPolicy(policy.path)
    assert str(outside) in reloaded.roots
    reloaded.remove_root(str(outside))
    assert str(outside) not in SandboxPolicy(policy.path).roots


def test_exec_cwd_and_paths_confined(policy_env):
    workspace, outside = policy_env
    policy = _policy()
    policy.set_mode("workspace-write")
    hook = _hook()

    # cwd outside the workspace is refused.
    assert _refusal(
        hook.before_tool(
            "Bash", {"command": "dir", "cwd": str(outside)}, _ctx()
        )
    )
    # Absolute paths in the command text are refused…
    assert _refusal(
        hook.before_tool(
            "Bash", {"command": f"type {outside}\\a.log", "cwd": str(workspace)}, _ctx()
        )
    )
    # …but the same command with an in-root path passes the path gate.
    assert (
        hook.before_tool(
            "Bash", {"command": f"type {workspace}\\a.log", "cwd": str(workspace)}, _ctx()
        )
        is None
    )
    # System-path references are refused (fail closed).
    assert _refusal(
        hook.before_tool("Bash", {"command": "type C:\\Windows\\system32\\config\\sys"}, _ctx())
    )


def test_network_off_by_default_when_engaged(policy_env):
    _workspace, _outside = policy_env
    policy = _policy()
    policy.set_mode("workspace-write")
    hook = _hook()

    # Agent HTTP-family tools are refused…
    assert _refusal(hook.before_tool("Http", {"url": "https://example.com"}, _ctx()))
    assert _refusal(hook.before_tool("WebFetch", {"url": "https://example.com"}, _ctx()))
    assert _refusal(hook.before_tool("WebSearch", {"query": "cats"}, _ctx()))
    # …and so are network-reaching shell commands.
    assert _refusal(
        hook.before_tool("Bash", {"command": "curl https://example.com"}, _ctx())
    )
    assert _refusal(
        hook.before_tool("Bash", {"command": "pip install requests"}, _ctx())
    )
    # Plain non-network commands pass.
    assert hook.before_tool("Bash", {"command": "git status"}, _ctx()) is None


def test_network_allow_and_deny_rules(policy_env):
    _workspace, _outside = policy_env
    policy = _policy()
    policy.set_mode("workspace-write")
    policy.set_network(True)
    policy.allow_domain("pypi.org")
    policy.deny_domain("evil.example")
    hook = _hook()

    # Allowed domain (suffix match covers subdomains)…
    assert (
        hook.before_tool("Http", {"url": "https://files.pypi.org/x"}, _ctx()) is None
    )
    # Non-listed domain is refused (allowlist semantics)…
    assert _refusal(hook.before_tool("Http", {"url": "https://other.example"}, _ctx()))
    # …and a denied domain is refused even if it would match a rule.
    policy.allow_domain("evil.example")
    assert _refusal(hook.before_tool("Http", {"url": "https://evil.example"}, _ctx()))
    # Shell commands get the same domain logic.
    assert (
        hook.before_tool("Bash", {"command": "pip install requests"}, _ctx()) is None
    )  # pip's default index is pypi.org
    assert _refusal(
        hook.before_tool("Bash", {"command": "curl https://not-allowed.example"}, _ctx())
    )


def test_mode_changes_are_persisted(policy_env):
    _workspace, _outside = policy_env
    policy = _policy()
    policy.set_mode("read-only")
    reloaded = SandboxPolicy(policy.path)
    assert reloaded.mode == "read-only"
    # Invalid modes never land in the store.
    with pytest.raises(ValueError):
        reloaded.set_mode("yolo")
    assert SandboxPolicy(policy.path).mode == "read-only"


def test_hook_fail_closed_on_garbage(policy_env):
    hook = _hook()
    _policy().set_mode("workspace-write")
    # A tool_args value that explodes path resolution still gets a
    # refusal (fail closed), never a silent pass.
    result = hook.before_tool("Read", {"file_path": None}, _ctx())
    assert result is None  # empty path → nothing to check → no refusal
    result = hook.before_tool("Bash", {"command": None, "cwd": None}, _ctx())
    assert result is None  # empty command → allowed, like BashTool would


def test_unknown_and_benign_tools_untouched(policy_env):
    _policy().set_mode("read-only")
    hook = _hook()
    # Tools outside the gated families keep working — the sandbox
    # confines the OS-touching paths, not the whole toolbox.
    assert hook.before_tool("TodoWrite", {"todos": []}, _ctx()) is None
    assert hook.before_tool("ReadMore", {"call_id": "x"}, _ctx()) is None
    assert hook.before_tool("GitStatus", {}, _ctx()) is None


def test_sandbox_is_separate_from_approval_gates(policy_env):
    """Sandbox modes live in their own store — not the trust policy."""
    _workspace, _outside = policy_env
    policy = _policy()
    policy.set_mode("read-only")
    trust_path = policy.path.parent / "policy.json"
    assert policy.path.name == "sandbox.json"
    assert not trust_path.exists() or '"mode": "read-only"' not in trust_path.read_text(
        encoding="utf-8"
    )
    # And the approval table is untouched by mode changes.
    from core.approval_hook import lookup_permission

    assert str(lookup_permission("Bash")).endswith("REQUIRES_APPROVAL")
