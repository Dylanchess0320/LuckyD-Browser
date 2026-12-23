"""Fixes-round regression tests for B1 and B2 (trust / approval table).

B1 — approval bypass via tool-name case:
    ``evaluate_policy("Bash")`` asked for approval while ``evaluate_policy(
    "bash")`` silently approved, because the scope/permission tables were
    case-sensitive while the registry lowercases. All lookups must now be
    case-insensitive so every casing gets the same verdict.

B2 — permission-level mismatch (tool objects vs approval-hook table):
    The agent loop's permission-mode gate ran BEFORE the approval hook and
    trusted the tool object's level, which said NORMAL for tools the table
    marks REQUIRES_APPROVAL — so in the default "auto" mode Bash, browser
    control, git push, Secrets, SQLite, ... executed with no approval at
    all. The gate now consults the approval table (single source of truth)
    and the tool objects agree with the table.

All tests use the REAL registered tools, not fakes.
"""

from __future__ import annotations

import contextlib
import importlib
import pkgutil
from unittest.mock import patch

import pytest

import core.trust as trust_mod

# Real tool modules register themselves on import.
import tools as tools_pkg
import tools.bash_tool
import tools.browser_tools
import tools.data_tools
import tools.desktop_tools
import tools.file_tools
import tools.git_tools
import tools.task_tools
from core.approval_hook import (
    TOOL_PERMISSIONS,
    ApprovalHook,
    canonical_tool_name,
    lookup_permission,
    resolve_permission_level,
)
from core.hooks import HookContext
from core.trust import risk_of, scope_of
from core.types import ToolPermissionLevel
from tools.registry import registry

TEST_API_KEY = "test-key-not-a-secret"

#: Case variants that used to diverge before B1 (name the model may emit).
DANGEROUS_CASE_VARIANTS = [
    ("Bash", ["Bash", "bash", "BASH", "bAsh"]),
    ("PowerShell", ["PowerShell", "powershell"]),
    ("BrowserNavigate", ["BrowserNavigate", "browsernavigate", "BROWSERNAVIGATE"]),
    ("BrowserClick", ["BrowserClick", "browserclick"]),
    ("BrowserType", ["BrowserType", "browsertype"]),
    ("BrowserEvaluate", ["BrowserEvaluate", "browserevaluate"]),
    ("Write", ["Write", "write", "WRITE"]),
    ("Edit", ["Edit", "edit", "EDIT"]),
    ("GitAdd", ["GitAdd", "gitadd"]),
    ("GitCommit", ["GitCommit", "gitcommit"]),
    ("GitPush", ["GitPush", "gitpush"]),
    ("DesktopMouse", ["DesktopMouse", "desktopmouse"]),
    ("DesktopKeyboard", ["DesktopKeyboard", "desktopkeyboard"]),
    ("TaskCreate", ["TaskCreate", "taskcreate"]),
    ("Secrets", ["Secrets", "secrets"]),
    ("SQLite", ["SQLite", "sqlite"]),
    ("CSV", ["CSV", "csv"]),
]

#: Read-only real tools that must stay auto-allowed in every casing.
SAFE_CASE_VARIANTS = [
    ("Read", ["Read", "read"]),
    ("Grep", ["Grep", "grep"]),
    ("GitStatus", ["GitStatus", "gitstatus"]),
]


@pytest.fixture()
def trust_tmp(monkeypatch, tmp_path):
    """Isolate TrustPolicy + audit log to a throwaway data dir."""
    monkeypatch.setenv("LUCKYD_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(trust_mod, "_policy", None)
    monkeypatch.setattr(trust_mod, "_audit_log", None)
    yield tmp_path
    monkeypatch.setattr(trust_mod, "_policy", None)
    monkeypatch.setattr(trust_mod, "_audit_log", None)


@pytest.fixture()
def hook(trust_tmp):
    return ApprovalHook(session_id="fixes-round")


@pytest.fixture()
def ctx():
    return HookContext(turn=0, messages=[], config=None)


def _import_all_tool_modules() -> None:
    """Import every tools.* module (mirrors the app's import surface)."""
    for mod in pkgutil.iter_modules(tools_pkg.__path__):
        # optional deps (GUI adapters) may be absent
        with contextlib.suppress(Exception):
            importlib.import_module(f"tools.{mod.name}")


_import_all_tool_modules()


def _make_agent(**kwargs):
    from core.agent_loop import CodingAgent

    with patch("llm.ProviderRouter"):
        ag = CodingAgent(api_key=TEST_API_KEY, model="test-model", **kwargs)
    return ag


# ── B1: case-insensitive verdicts ───────────────────────────────────────


class TestCaseInsensitiveScopes:
    @pytest.mark.parametrize(
        ("canonical", "expected_scope"),
        [
            ("Bash", "shell"),
            ("PowerShell", "shell"),
            ("BrowserNavigate", "browser"),
            ("Write", "files"),
            ("Edit", "files"),
            ("GitPush", "git"),
            ("DesktopMouse", "desktop"),
            ("TaskCreate", "agents"),
            ("Read", "read"),
            ("WebSearch", "network"),
            ("MemoryRecall", "memory"),
            ("MCPList", "mcp"),
            ("TodoWrite", "system"),
        ],
    )
    def test_scope_of_is_case_insensitive(self, canonical, expected_scope):
        for variant in (canonical, canonical.lower(), canonical.upper()):
            assert scope_of(variant) == expected_scope, variant

    def test_webmcp_overrides_win_over_prefixes_in_any_case(self):
        # WebMCP* drives live tabs -> browser scope, not the "Web"->network prefix.
        for variant in ("WebMCPCall", "webmcpcall", "WEBMCPShim"):
            assert scope_of(variant) == "browser", variant


class TestCaseInsensitivePermissions:
    @pytest.mark.parametrize(("canonical", "variants"), DANGEROUS_CASE_VARIANTS)
    def test_dangerous_tools_need_approval_in_every_case(self, hook, ctx, canonical, variants):
        for name in variants:
            level = hook.get_permission(name)
            assert level == ToolPermissionLevel.REQUIRES_APPROVAL, (name, level)
            decision, reason = hook.evaluate_policy(name, {}, ctx)
            assert decision == "needs_approval", (name, decision, reason)

    @pytest.mark.parametrize(("canonical", "variants"), SAFE_CASE_VARIANTS)
    def test_readonly_tools_stay_auto_allowed_in_every_case(self, hook, ctx, canonical, variants):
        for name in variants:
            assert hook.get_permission(name) == ToolPermissionLevel.ALWAYS_ALLOW, name
            decision, _ = hook.evaluate_policy(name, {}, ctx)
            assert decision == "approved", name

    def test_lookup_permission_unlisted_is_none(self):
        assert lookup_permission("DefinitelyNotATool") is None
        assert lookup_permission("") is None

    def test_canonical_tool_name(self):
        assert canonical_tool_name("bash") == "Bash"
        assert canonical_tool_name("Bash") == "Bash"
        assert canonical_tool_name("definitelynotatool") == "definitelynotatool"

    def test_risk_of_is_case_insensitive(self):
        assert risk_of("Bash") == risk_of("bash") == "high"
        assert risk_of("Read") == risk_of("read") == "low"

    def test_session_remember_covers_other_casings(self, hook, ctx):
        # Non-consequential tool (consequential calls no longer remember).
        hook._apply_remember("Glob", {"pattern": "*"}, "session", approved=True)
        decision, reason = hook.evaluate_policy("glob", {"pattern": "*"}, ctx)
        assert decision == "approved"
        assert "session" in reason

    def test_tool_policies_config_found_via_canonical_name(self, hook, ctx):
        # A user config keyed "SubAgent" must still govern a "subagent"
        # call. SubAgent is NORMAL in the table (agents scope asks by
        # default), so the decision reaches the tool_policies branch.
        ctx.config = {"tool_policies": {"SubAgent": {"auto_approve": True}}}
        decision, _ = hook.evaluate_policy("subagent", {"task": "x"}, ctx)
        assert decision == "approved"

    def test_default_scope_allow_never_preapproves_table_ra_tools(self, hook, ctx):
        # Secrets/SQLite/CSV are REQUIRES_APPROVAL in the table but live in
        # the "system" scope whose DEFAULT policy is allow — the table
        # must win over a default, or they execute with no approval.
        for name in (
            "Secrets",
            "secrets",
            "SQLite",
            "sqlite",
            "CSV",
            "csv",
            "Graphify",
            "LspRename",
        ):
            decision, reason = hook.evaluate_policy(name, {}, ctx)
            assert decision == "needs_approval", (name, decision, reason)

    def test_explicit_scope_allow_still_preapproves_ra_tools(self, hook, ctx):
        hook.policy.set_scope_policy("system", "allow")
        decision, _ = hook.evaluate_policy("Secrets", {}, ctx)
        assert decision == "approved"  # explicit user rule beats the table


# ── B2: the gate consults the approval table (REAL tools) ───────────────


class TestPermissionModeGateUsesTable:
    @pytest.fixture()
    def agent(self):
        ag = _make_agent()  # permission_mode defaults to "auto"
        assert ag.permission_mode == "auto"
        return ag

    @pytest.mark.parametrize(
        "name",
        [
            "Bash",
            "PowerShell",
            "BrowserNavigate",
            "BrowserClick",
            "BrowserType",
            "BrowserEvaluate",
            "BrowserUse",
            "Write",
            "Edit",  # was inverted: object said REQUIRES_APPROVAL, table NORMAL
            "GitAdd",
            "GitCommit",
            "GitPush",
            "GitPR",
            "DesktopMouse",
            "DesktopKeyboard",
            "DesktopScreenshot",
            "TaskCreate",
            "TaskStop",
            "ScheduleCreate",
            "Secrets",
            "SQLite",
            "CSV",
            "WebMCPCall",
            "SkillInstall",
            "Graphify",
            "LspRename",
        ],
    )
    def test_table_level_tools_defer_to_the_approval_hook(self, agent, name):
        """REQUIRES_APPROVAL tools must reach the approval hook in auto mode.

        Before B2 the gate read the tool object's level (NORMAL for most of
        these) and pre-approved them — the approval hook never ran.
        """
        tool = registry.get(name)
        assert tool is not None, f"{name} not registered"
        decision, _ = agent._permission_mode_decision(tool, name)
        assert decision == "defer", f"{name}: {decision}"

    @pytest.mark.parametrize(
        "name",
        ["Read", "Grep", "Glob", "GitStatus", "GitDiff", "GitLog", "TaskList", "WebSearch"],
    )
    def test_always_allow_tools_are_pre_approved(self, agent, name):
        tool = registry.get(name)
        assert tool is not None, f"{name} not registered"
        decision, _ = agent._permission_mode_decision(tool, name)
        assert decision == "allow", f"{name}: {decision}"

    def test_gate_is_case_insensitive(self, agent):
        tool = registry.get("bash")
        assert tool is not None
        for name in ("Bash", "bash", "BASH"):
            decision, _ = agent._permission_mode_decision(tool, name)
            assert decision == "defer", name

    def test_resolver_falls_back_to_object_level_for_unlisted_tools(self):
        class Unlisted:
            permission_level = "REQUIRES_APPROVAL"

        assert (
            resolve_permission_level("SomeUnlistedTool", Unlisted())
            == ToolPermissionLevel.REQUIRES_APPROVAL
        )
        assert resolve_permission_level("SomeUnlistedTool") == ToolPermissionLevel.NORMAL

    def test_resolver_accepts_enum_and_string_levels(self):
        assert (
            resolve_permission_level("Bash") == ToolPermissionLevel.REQUIRES_APPROVAL
        )  # table, not the object's string attr
        assert (
            resolve_permission_level("x", type("T", (), {"permission_level": "normal"})())
            == ToolPermissionLevel.NORMAL
        )
        assert (
            resolve_permission_level("x", type("T", (), {"permission_level": None})())
            == ToolPermissionLevel.NORMAL
        )


class TestExecuteToolDefersToApproval:
    """End-to-end through _execute_tool with the REAL registry."""

    class _DenyingApprovalHook:
        name = "approval"

        def __call__(self, tool_name, tool_args, ctx):
            return {
                "role": "tool",
                "tool_call_id": tool_args.get("_id", "unknown"),
                "content": "Error: denied by test approval hook",
            }

    @pytest.fixture()
    def agent(self):
        ag = _make_agent()
        saved_before = list(ag.hooks.before_tool)
        saved_after = list(ag.hooks.after_tool)
        ag.hooks.before_tool = [self._DenyingApprovalHook()]
        ag.hooks.after_tool = []
        yield ag
        ag.hooks.before_tool = saved_before
        ag.hooks.after_tool = saved_after

    async def test_bash_is_denied_in_default_auto_mode(self, agent):
        result = await agent._execute_tool("Bash", {"_id": "c1", "command": "echo hi"})
        assert "denied by test approval hook" in result["content"]
        assert result["content"].startswith("Error")

    async def test_lowercase_bash_is_denied_too(self, agent):
        result = await agent._execute_tool("bash", {"_id": "c2", "command": "echo hi"})
        assert "denied by test approval hook" in result["content"]

    async def test_read_still_executes_in_auto_mode(self, agent, tmp_path):
        path = tmp_path / "sample.txt"
        path.write_text("hello world", encoding="utf-8")
        result = await agent._execute_tool("Read", {"_id": "c3", "file_path": str(path)})
        assert "hello world" in result["content"]
        assert not result["content"].startswith("Error")


# ── B2: the two sources must never drift apart again ─────────────────────


class TestObjectLevelsMatchApprovalTable:
    def test_every_registered_tool_agrees_with_the_table(self):
        _import_all_tool_modules()
        mismatches = []
        for name in registry.list_tools():
            tool = registry.get(name)
            table_level = TOOL_PERMISSIONS.get(tool.name)
            if table_level is None:
                continue  # dynamic/unlisted tools are governed by their object level
            raw = getattr(tool, "permission_level", "NORMAL")
            obj_level = raw.value if hasattr(raw, "value") else str(raw)
            if obj_level.lower() != table_level.value.lower():
                mismatches.append((tool.name, obj_level, table_level.value))
        assert not mismatches, f"tool objects drifted from the approval table: {mismatches}"

    def test_edit_requires_approval_on_both_sides(self):
        edit = registry.get("Edit")
        assert edit is not None
        assert edit.permission_level == "REQUIRES_APPROVAL"
        assert TOOL_PERMISSIONS["Edit"] == ToolPermissionLevel.REQUIRES_APPROVAL
