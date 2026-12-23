"""Regression: WorktreeAgent must ask for approval, never auto-run.

WorktreeAgent (tools/worktree_agent_tool.py) spawns a child agent process
running with ``--permission-mode bypassPermissions`` — nobody watches the
child, so the parent-side approval prompt is the ONLY human gate before
an unsupervised agent starts writing files and running shell commands.
But the tool was listed in neither trust table: its object declared
NORMAL and ``scope_of`` fell through every prefix to the default-allow
"system" scope, so ``evaluate_policy`` returned "approved" ("Scope
'system' allowed by trust policy.") with NO prompt — the same bug class
as jules_dispatch (test_jules_dispatch_approval.py).

The fix lists the tool in the approval table (REQUIRES_APPROVAL) and the
trust scope overrides ("agents" — default ask), and aligns the tool
object's declared level with the table.
"""

from __future__ import annotations

import pytest

import core.trust as trust_mod
import tools.worktree_agent_tool  # noqa: F401  (registers WorktreeAgent)
from core.approval_hook import TOOL_PERMISSIONS, ApprovalHook, ToolPermissionLevel
from core.hooks import HookContext
from core.types import ToolApprovalResult
from tools.registry import registry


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
def ctx():
    return HookContext(turn=0, messages=[], config=None)


@pytest.fixture()
def hook(trust_tmp):
    return ApprovalHook(origin="cli", session_id="worktree-agent-approval")


_ARGS = {"task": "add a file"}


class TestWorktreeAgentRequiresApproval:
    def test_evaluate_policy_asks_under_default_trust(self, hook, ctx):
        # The old bug: "approved" via the default-allow "system" scope.
        decision, reason = hook.evaluate_policy("WorktreeAgent", dict(_ARGS), ctx)
        assert decision == "needs_approval", (decision, reason)
        assert "WorktreeAgent" in reason

    def test_alias_gets_the_same_verdict(self, hook, ctx):
        # Registry alias "WorktreeSubAgent" canonicalizes to the gated
        # tool — an alias must never dodge the prompt either.
        decision, reason = hook.evaluate_policy("WorktreeSubAgent", dict(_ARGS), ctx)
        assert decision == "needs_approval", (decision, reason)

    def test_before_tool_surfaces_user_denial(self, trust_tmp, ctx):
        captured = []

        def _deny(request):
            captured.append(request)
            return ToolApprovalResult(approved=False, reason="not today")

        hook = ApprovalHook(
            origin="cli", approval_callback=_deny, session_id="worktree-agent-approval"
        )
        result = hook.before_tool("WorktreeAgent", {"_id": "c1", **_ARGS}, ctx)
        # None would mean "proceed without approval" — the old bypass.
        assert result is not None
        assert result["content"].startswith("Tool execution denied"), result["content"]
        assert captured and captured[0].tool_name == "WorktreeAgent"
        assert captured[0].risk_level == "high"

    def test_explicit_agents_scope_allow_still_pre_approves(self, hook, ctx):
        # A user's EXPLICIT scope rule must keep winning ("remember: always").
        hook.policy.set_scope_policy("agents", "allow")
        decision, _ = hook.evaluate_policy("WorktreeAgent", dict(_ARGS), ctx)
        assert decision == "approved"


class TestWorktreeAgentTrustMetadata:
    def test_scope_is_agents_not_default_allow_system(self):
        assert trust_mod.scope_of("WorktreeAgent") == "agents"
        assert trust_mod.scope_of("worktreeagent") == "agents"

    def test_risk_is_high(self):
        assert trust_mod.risk_of("WorktreeAgent") == "high"
        assert trust_mod.risk_of("worktreeagent") == "high"


class TestTableAndObjectAgree:
    def test_table_key_matches_the_registered_name_and_object_level(self):
        tool = registry.get("WorktreeAgent")
        assert tool is not None, "worktree_agent_tool must register WorktreeAgent"
        assert TOOL_PERMISSIONS["WorktreeAgent"] is ToolPermissionLevel.REQUIRES_APPROVAL
        declared = str(getattr(tool, "permission_level", "NORMAL"))
        assert declared.upper() == "REQUIRES_APPROVAL"
