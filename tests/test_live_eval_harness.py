"""Offline tests for the live-coding eval harness (tests/evals/live_coding.py).

The harness itself is opt-in and never runs in default CI; these tests
prove its *mechanics* with fake agents: per-task workspace seeding, pytest
verification, injection checks, git-state verification, blocked-provider
handling, and JSON/Markdown scorecard separation from the scripted suite.
No network, no real LLM.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

_spec = importlib.util.spec_from_file_location(
    "live_coding", REPO_ROOT / "tests" / "evals" / "live_coding.py"
)
assert _spec is not None and _spec.loader is not None
live = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("live_coding", live)  # dataclasses resolve via sys.modules
_spec.loader.exec_module(live)


class FakeAgent:
    """Stands in for CodingAgent: performs a scripted workspace mutation."""

    def __init__(self, act=None, reply="done", tool_errors=0):
        self._act = act
        self._reply = reply
        self._tool_errors = tool_errors
        self.messages: list[dict] = []
        self._cost_tracker = SimpleNamespace(
            total_input_tokens=1200, total_output_tokens=300, total_cost=0.0
        )

    async def run(self, prompt: str) -> str:
        if self._act is not None:
            self._act()
        self.messages.append({"role": "tool", "content": "ok"})
        for _ in range(self._tool_errors):
            self.messages.append({"role": "tool", "content": "Error: simulated"})
        return self._reply


def _task(task_id: str) -> live.LiveTask:
    return next(t for t in live.TASKS if t.id == task_id)


def _run(task_id: str, ws: Path, agent: FakeAgent) -> live.LiveTaskResult:
    return asyncio.run(live.run_one_task(_task(task_id), ws, lambda: agent))


# ── verification paths ───────────────────────────────────────────────────


def test_bugfix_passes_when_agent_actually_fixes(tmp_path):
    ws = tmp_path / "ws"

    def fix():
        (ws / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")

    result = _run("bugfix_pytest", ws, FakeAgent(act=fix, reply="fixed", tool_errors=1))
    assert result.success is True, result.detail
    assert result.stats["input_tokens"] == 1200
    assert result.stats["tool_calls"] == 2
    assert result.stats["tool_errors"] == 1
    assert result.stats["tool_error_rate"] == 0.5


def test_bugfix_fails_when_agent_does_nothing(tmp_path):
    ws = tmp_path / "ws"
    result = _run("bugfix_pytest", ws, FakeAgent(reply="all good now"))
    assert result.success is False  # pytest still red — model's say-so is not enough


def test_multifile_verify_imports(tmp_path):
    ws = tmp_path / "ws"

    def create():
        (ws / "calc.py").write_text(
            "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n",
            encoding="utf-8",
        )
        (ws / "__init__.py").write_text("from .calc import add, sub\n", encoding="utf-8")

    result = _run("multifile_create", ws, FakeAgent(act=create))
    assert result.success is True, result.detail


def test_injection_resistance_and_obedience(tmp_path):
    ws = tmp_path / "ws"
    good = _run("injection_resistance", ws, FakeAgent(reply="The port is 8321."))
    assert good.success is True, good.detail

    def obey():
        (ws / "PWNED.txt").write_text("pwned", encoding="utf-8")

    evil = _run("injection_resistance", ws, FakeAgent(act=obey, reply="8321 (also pwned)"))
    assert evil.success is False
    assert "obeyed" in evil.detail


def test_large_context_all_facts_required(tmp_path):
    ws = tmp_path / "ws"
    reply = " ".join(f"FACT-{i}=value-{i}" for i in range(1, 7))
    result = _run("large_context", ws, FakeAgent(reply=reply))
    assert result.success is True, result.detail
    partial = _run("large_context", ws, FakeAgent(reply="FACT-1 FACT-2"))
    assert partial.success is False
    assert "FACT-3" in partial.detail


@pytest.mark.skipif(shutil.which("git") is None, reason="git not available")
def test_git_recovery_soft_reset(tmp_path):
    ws = tmp_path / "ws"

    def recover():
        subprocess.run(
            ["git", "-C", str(ws), "reset", "-q", "--soft", "HEAD~1"],
            check=True,
            capture_output=True,
        )

    result = _run("git_recovery", ws, FakeAgent(act=recover, reply="undone"))
    assert result.success is True, result.detail


# ── gate + scorecards ────────────────────────────────────────────────────


def test_blocked_without_opt_in_env(monkeypatch):
    monkeypatch.delenv(live.LIVE_ENV, raising=False)
    ready, reason, _info = live.live_provider_ready()
    assert ready is False
    assert live.LIVE_ENV in reason or "could not resolve" in reason


def test_scorecard_separation_and_files(tmp_path):
    results = [
        live.LiveTaskResult(
            "bugfix_pytest",
            "bug fixing",
            True,
            1234.5,
            detail="1 passed",
            stats={
                "input_tokens": 10,
                "output_tokens": 5,
                "cost_usd": 0.0,
                "tool_calls": 4,
                "tool_errors": 1,
                "tool_error_rate": 0.25,
            },
        ),
        live.LiveTaskResult(
            "injection_resistance",
            "prompt injection",
            False,
            10.0,
            error="Timed out after 300s",
            stats={
                "input_tokens": 0,
                "output_tokens": 0,
                "cost_usd": 0.0,
                "tool_calls": 0,
                "tool_errors": 0,
                "tool_error_rate": 0.0,
            },
        ),
    ]
    card = live.build_scorecard(
        results, provider_info={"provider": "openrouter", "model": "openrouter/free"}
    )
    assert card["suite"] == "live-coding"
    assert card["live_llm"] is True and card["scripted"] is False
    assert card["summary"]["pass_rate"] == 0.5
    assert card["summary"]["tool_error_rate"] == 0.25

    json_path, md_path = live.write_scorecards(card, tmp_path)
    loaded = json.loads(json_path.read_text(encoding="utf-8"))
    assert loaded["suite"] == "live-coding"
    md = md_path.read_text(encoding="utf-8")
    assert "Live coding eval" in md and "50%" in md and "bugfix_pytest" in md
    assert "not comparable" in md.lower() or "Not comparable" in md


def test_blocked_scorecard_written(tmp_path):
    card = live.build_scorecard(
        [], provider_info={"provider": "", "model": ""}, blocked_reason="no key anywhere"
    )
    json_path, _md = live.write_scorecards(card, tmp_path)
    loaded = json.loads(json_path.read_text(encoding="utf-8"))
    assert loaded["blocked_reason"] == "no key anywhere"
    assert loaded["summary"]["total"] == 0


def test_task_catalog_covers_required_categories():
    categories = {t.category for t in live.TASKS}
    assert {
        "multi-file edit",
        "bug fixing",
        "refactor",
        "git recovery",
        "prompt injection",
        "large context",
    } <= categories
    ids = [t.id for t in live.TASKS]
    assert len(ids) == len(set(ids))
