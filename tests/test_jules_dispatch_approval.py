"""Regression: jules_dispatch must ask for approval, never auto-run.

jules_dispatch (tools/jules_delegate.py) spends the user's Jules quota on
a cloud coding session that opens a GitHub PR by itself (AUTO_CREATE_PR
default). Its tool object declares REQUIRES_APPROVAL, but the approval
table never listed it, so the hook classified the canonical name as an
unlisted stranger: NORMAL level, lowercase name -> no scope prefix ->
default-allow "system" scope -> ``evaluate_policy`` returned "approved"
("Scope 'system' allowed by trust policy.") with NO prompt, while the
agent-loop mode gate (resolve_permission_level) correctly deferred it as
REQUIRES_APPROVAL. Same bug class as the alias bypass
(test_approval_alias_bypass.py), but on the canonical name itself.

The fix lists the tool in the approval table (REQUIRES_APPROVAL, keyed by
its exact registered name so the drift test in test_fixes_round_b1_b2.py
enforces it) and the trust scope overrides ("agents" — default ask —
instead of the default-allow "system" fallback).
"""

from __future__ import annotations

import contextlib
import importlib
import pkgutil

import pytest

import core.trust as trust_mod
import tools as tools_pkg
from core.approval_hook import TOOL_PERMISSIONS, ApprovalHook, ToolPermissionLevel
from core.hooks import HookContext
from core.types import ToolApprovalResult
from tools.registry import registry


def _import_all_tool_modules() -> None:
    """Import every tools.* module (mirrors the app's import surface)."""
    for mod in pkgutil.iter_modules(tools_pkg.__path__):
        # optional deps (GUI adapters) may be absent
        with contextlib.suppress(Exception):
            importlib.import_module(f"tools.{mod.name}")


_import_all_tool_modules()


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
    return ApprovalHook(origin="cli", session_id="jules-approval")


#: A representative dispatch payload: well-scoped task on the default repo.
_DISPATCH_ARGS = {"task": "fix the login bug", "repo": "Dylanchess0320/LuckyD-Browser"}


class TestJulesDispatchRequiresApproval:
    def test_evaluate_policy_asks_under_default_trust(self, hook, ctx):
        # The old bug: "approved" via the default-allow "system" scope.
        decision, reason = hook.evaluate_policy("jules_dispatch", dict(_DISPATCH_ARGS), ctx)
        assert decision == "needs_approval", (decision, reason)
        assert "jules_dispatch" in reason

    def test_alias_gets_the_same_verdict(self, hook, ctx):
        # The registry alias "JulesDispatch" canonicalizes to the same
        # gated tool — an alias must never dodge the prompt either.
        decision, reason = hook.evaluate_policy("JulesDispatch", dict(_DISPATCH_ARGS), ctx)
        assert decision == "needs_approval", (decision, reason)

    def test_before_tool_surfaces_user_denial(self, trust_tmp, ctx):
        captured = []

        def _deny(request):
            captured.append(request)
            return ToolApprovalResult(approved=False, reason="not today")

        hook = ApprovalHook(origin="cli", approval_callback=_deny, session_id="jules-approval")
        result = hook.before_tool("jules_dispatch", {"_id": "c1", **_DISPATCH_ARGS}, ctx)
        # None would mean "proceed without approval" — the old bypass.
        assert result is not None
        assert result["content"].startswith("Tool execution denied"), result["content"]
        assert captured and captured[0].tool_name == "jules_dispatch"
        assert captured[0].risk_level == "high"

    def test_explicit_agents_scope_allow_still_pre_approves(self, hook, ctx):
        # A user's EXPLICIT scope rule must keep winning in both
        # directions (the documented "remember: always" contract).
        hook.policy.set_scope_policy("agents", "allow")
        decision, _ = hook.evaluate_policy("jules_dispatch", dict(_DISPATCH_ARGS), ctx)
        assert decision == "approved"


class TestJulesDispatchTrustMetadata:
    """The Trust dashboard must classify the tool honestly."""

    def test_scope_is_agents_not_default_allow_system(self):
        assert trust_mod.scope_of("jules_dispatch") == "agents"
        # Case variants of the registered name resolve like every other
        # override (registry aliases are resolved by canonical_tool_name
        # on the verdict path, not by the raw scope lookup).
        assert trust_mod.scope_of("JULES_DISPATCH") == "agents"

    def test_risk_is_high(self):
        assert trust_mod.risk_of("jules_dispatch") == "high"
        assert trust_mod.risk_of("JULES_DISPATCH") == "high"


class TestTableAndObjectAgree:
    """The B2 drift contract, pinned to this tool's exact registered name."""

    def test_table_key_matches_the_registered_name_and_object_level(self):
        tool = registry.get("jules_dispatch")
        assert tool is not None, "jules_delegate must register jules_dispatch"
        # Exact-case key: TOOL_PERMISSIONS.get(tool.name) must find it, or
        # the drift test skips the tool and the gate stays table-blind.
        assert TOOL_PERMISSIONS["jules_dispatch"] is ToolPermissionLevel.REQUIRES_APPROVAL
        declared = str(getattr(tool, "permission_level", "NORMAL"))
        assert declared.upper() == "REQUIRES_APPROVAL"
