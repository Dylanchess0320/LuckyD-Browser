"""Regression: registered aliases must not bypass the approval gate.

The registry resolves tool aliases ("push" -> GitPush, "Shell" -> Bash,
"Eval" -> BrowserEvaluate, ...), but the approval hook classified the RAW
model-emitted name: no table entry -> NORMAL level, no scope prefix ->
default-allow "system" scope -> auto-approved. So a model (or a hostile
prompt injection) could run git push / commit / shell commands / browser
JS with NO approval simply by emitting the alias. Same bug class as the
case-insensitivity fix (B1 in test_fixes_round_b1_b2.py).

The gate now resolves the name to the canonical registered tool FIRST
(canonical_tool_name), so every alias gets the canonical tool's level,
scope, verdict, and audit receipt. All tests use the REAL registered
tools, not fakes.
"""

from __future__ import annotations

import contextlib
import importlib
import pkgutil

import pytest

import core.trust as trust_mod
import tools as tools_pkg
from core.approval_hook import ApprovalHook, canonical_tool_name
from core.hooks import HookContext
from core.types import ToolApprovalResult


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
    return ApprovalHook(session_id="alias-bypass")


#: REQUIRES_APPROVAL tools reachable through registered aliases that used
#: to land in the default-allow "system" scope as NORMAL strangers.
DANGEROUS_ALIAS_PAIRS = [
    ("GitPush", "push"),
    ("GitCommit", "commit"),
    ("GitAdd", "add"),
    ("GitPR", "pr"),
    ("Bash", "Shell"),
    ("Bash", "Cmd"),
    ("Bash", "Run"),
    ("PowerShell", "PS"),
    ("PowerShell", "Pwsh"),
    ("BrowserNavigate", "Navigate"),
    ("BrowserClick", "Click"),
    ("BrowserEvaluate", "Eval"),
    ("BrowserEvaluate", "JS"),
    ("DesktopMouse", "Mouse"),
    ("DesktopKeyboard", "Keyboard"),
    ("DesktopScreenshot", "ScreenShot"),
    ("TaskCreate", "NewTask"),
    ("TaskStop", "CancelTask"),
    ("LspRename", "Rename"),
]


class TestCanonicalToolNameResolvesAliases:
    def test_table_and_registry_resolution(self):
        assert canonical_tool_name("Bash") == "Bash"  # exact table key
        assert canonical_tool_name("bash") == "Bash"  # case still resolved
        assert canonical_tool_name("push") == "GitPush"  # registry alias
        assert canonical_tool_name("Shell") == "Bash"
        assert canonical_tool_name("Eval") == "BrowserEvaluate"

    def test_unresolvable_name_is_returned_as_is(self):
        assert canonical_tool_name("DefinitelyNotATool") == "DefinitelyNotATool"
        assert canonical_tool_name("") == ""


class TestAliasNeverBypassesApproval:
    @pytest.mark.parametrize(("canonical", "alias"), DANGEROUS_ALIAS_PAIRS)
    def test_alias_gets_canonical_verdict(self, hook, ctx, canonical, alias):
        want_decision, _ = hook.evaluate_policy(canonical, {}, ctx)
        assert want_decision == "needs_approval", canonical
        got_decision, got_reason = hook.evaluate_policy(alias, {}, ctx)
        assert got_decision == want_decision, (alias, got_decision, got_reason)
        # The verdict must name the real tool, not the stranger alias.
        assert canonical in got_reason, got_reason

    @pytest.mark.parametrize(("canonical", "alias"), DANGEROUS_ALIAS_PAIRS)
    def test_before_tool_gates_alias(self, trust_tmp, ctx, canonical, alias):
        captured = []

        def _deny(request):
            captured.append(request)
            return ToolApprovalResult(approved=False, reason="test denial")

        hook = ApprovalHook(approval_callback=_deny, session_id="alias-bypass")
        result = hook.before_tool(alias, {"_id": "c1"}, ctx)
        # None means "proceed without approval" — the old bypass. The call
        # must instead surface the denial.
        assert result is not None, alias
        assert result["content"].startswith("Tool execution denied"), alias
        assert captured and captured[0].tool_name == canonical, alias
        assert captured[0].risk_level == "high", alias

    def test_readonly_alias_stays_auto_allowed(self, hook, ctx):
        # Aliases of ALWAYS_ALLOW tools (GitStatus/GitLog) must not be
        # over-blocked by the canonicalization.
        for name in ("status", "log", "gits", "GitStatus"):
            decision, reason = hook.evaluate_policy(name, {}, ctx)
            assert decision == "approved", (name, decision, reason)

    def test_session_remember_covers_alias(self, hook, ctx):
        # Approving the canonical tool for the session covers the alias
        # (and vice versa): both canonicalize to the same memory key.
        # Non-consequential canonical/alias pair (Bash is consequential:
        # session memory no longer applies to it, Task 2 policy).
        hook._apply_remember("BrowserNavigate", {"url": "https://example.com/"}, "session", approved=True)
        decision, reason = hook.evaluate_policy("Navigate", {"url": "https://example.com/"}, ctx)
        assert decision == "approved"
        assert "session" in reason
