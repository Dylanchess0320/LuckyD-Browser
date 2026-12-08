"""Regression tests for agent-loop hardening (core/agent_loop.py).

1. Circuit breaker: when every tool call fails turn after turn, the loop
   stops early with an actionable message instead of spinning (and billing)
   all the way to max_turns.
2. Hint dedupe: several failing tool calls in one turn produce a single
   HINT system message, not one identical hint per failure.
3. Error prefixing: tool failures (unknown tool, argument errors) surface
   as "Error: ..." so the loop's error detection — and the [ERR] console
   marker — treats timeouts/argument errors the same as other failures.
4. API-unreachable message names the provider/model and tells the user
   what to check.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

# Intentionally fake API key for tests (not a real secret).
TEST_API_KEY = "test-key-12345"


def _make_agent():
    with patch("llm.ProviderRouter"):
        from core.agent_loop import CodingAgent

        ag = CodingAgent(api_key=TEST_API_KEY, model="test-model", temperature=0.0)
        # Memory extraction spawns a real background LLM call; neutralize it.
        ag._extract_session_memories = AsyncMock()
        return ag


def _tool_call(name, call_id, arguments="{}"):
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


def _llm_result(text="", tool_calls=None):
    from llm import LLMResult

    return LLMResult(content=text, tool_calls=tool_calls)


class TestCircuitBreaker:
    @pytest.mark.asyncio
    async def test_stops_stuck_loop_early(self):
        ag = _make_agent()
        events = []
        ag.callbacks.on_event = lambda e: events.append(e)
        # The model keeps calling a tool that does not exist: every turn fails.
        ag.llm_client = AsyncMock()
        ag.llm_client.chat_stream = AsyncMock(
            return_value=_llm_result(tool_calls=[_tool_call("nope_tool_xyz", "c1")])
        )
        result = await ag.run("do the thing", max_turns=20)
        assert "consecutive turns" in result
        assert "every tool call failed" in result
        # Breaker fires at 4, far short of the 20-turn budget.
        assert ag.turn_count == ag._max_consecutive_failed_tool_turns == 4
        assert ag.llm_client.chat_stream.call_count == 4
        stuck = [e for e in events if e.type.name == "ERROR" and e.payload.get("stuck_loop")]
        assert stuck, "expected an ERROR event flagged stuck_loop=True"

    @pytest.mark.asyncio
    async def test_success_resets_breaker(self):
        ag = _make_agent()
        ag.llm_client = AsyncMock()
        calls = [
            _llm_result(tool_calls=[_tool_call("nope_tool_xyz", "c1")]),  # turn 1: fail
            _llm_result(tool_calls=[_tool_call("nope_tool_xyz", "c2")]),  # turn 2: fail
            _llm_result(text="done"),  # turn 3: final answer
        ]
        ag.llm_client.chat_stream = AsyncMock(side_effect=calls)
        result = await ag.run("do the thing", max_turns=20)
        assert result == "done"
        assert ag._consecutive_failed_tool_turns == 0

    @pytest.mark.asyncio
    async def test_partial_success_does_not_trip_breaker(self):
        """A turn with one failing and one succeeding tool call is not a
        fully-failed turn, so the breaker must not count it."""
        from tools.base import ToolBase, ToolOutput
        from tools.registry import registry

        class _OkTool(ToolBase):
            name = "test_ok_tool_xyz"
            description = "always succeeds"
            parameters = {}

            async def execute(self, **kwargs) -> ToolOutput:
                return ToolOutput(text="fine")

        registry.register(_OkTool())
        try:
            ag = _make_agent()
            ag.llm_client = AsyncMock()
            ag.llm_client.chat_stream = AsyncMock(
                side_effect=[
                    _llm_result(
                        tool_calls=[
                            _tool_call("nope_tool_xyz", "c1"),
                            _tool_call("test_ok_tool_xyz", "c2"),
                        ]
                    ),
                    _llm_result(text="done"),
                ]
            )
            result = await ag.run("do the thing", max_turns=20)
            assert result == "done"
            assert ag._consecutive_failed_tool_turns == 0
        finally:
            registry._tools.pop("test_ok_tool_xyz", None)

    @pytest.mark.asyncio
    async def test_mixed_turns_keep_breaker_cold(self):
        """S3 regression: one flaky call per turn must not trip the breaker.

        The comment says "every tool call failed again this turn" — a turn
        where most calls succeeded is progress. Interleaving all-fail turns
        with partially-successful turns must never reach the 4-turn streak;
        each partial turn resets it.
        """
        from tools.base import ToolBase, ToolOutput
        from tools.registry import registry

        class _OkTool(ToolBase):
            name = "test_ok_tool_xyz"
            description = "always succeeds"
            parameters = {}

            async def execute(self, **kwargs) -> ToolOutput:
                return ToolOutput(text="fine")

        registry.register(_OkTool())
        try:
            ag = _make_agent()
            ag.llm_client = AsyncMock()
            ag.llm_client.chat_stream = AsyncMock(
                side_effect=[
                    _llm_result(tool_calls=[_tool_call("nope_tool_xyz", "a1")]),  # all fail
                    _llm_result(
                        tool_calls=[
                            _tool_call("nope_tool_xyz", "b1"),
                            _tool_call("test_ok_tool_xyz", "b2"),
                        ]
                    ),  # mixed -> resets streak
                    _llm_result(tool_calls=[_tool_call("nope_tool_xyz", "c1")]),  # all fail
                    _llm_result(
                        tool_calls=[
                            _tool_call("nope_tool_xyz", "d1"),
                            _tool_call("test_ok_tool_xyz", "d2"),
                        ]
                    ),  # mixed -> resets streak
                    _llm_result(tool_calls=[_tool_call("nope_tool_xyz", "e1")]),  # all fail
                    _llm_result(text="done"),
                ]
            )
            result = await ag.run("do the thing", max_turns=20)
            # With the old any() semantics the breaker fired at turn 4 and
            # the run never reached "done".
            assert result == "done"
            assert ag.turn_count == 6
            assert ag._consecutive_failed_tool_turns == 0
        finally:
            registry._tools.pop("test_ok_tool_xyz", None)

    def test_reset_clears_breaker(self):
        ag = _make_agent()
        ag._consecutive_failed_tool_turns = 3
        ag._no_tool_call_turns = 2
        ag.reset()
        assert ag._consecutive_failed_tool_turns == 0
        assert ag._no_tool_call_turns == 0


class TestFailClosedApproval:
    """S4: a failing approval gate must BLOCK, not allow.

    before_tool hook exceptions used to print-and-continue, so a crashing
    approval hook silently became an implicit "yes" — the tool executed
    with no approval. The plan-approval gate had the same fail-open hole:
    an is_awaiting_approval() error silently skipped the gate.
    """

    class _BrokenApprovalHook:
        name = "approval"

        def __call__(self, tool_name, tool_args, ctx):
            raise RuntimeError("approval hook exploded")

    class _BrokenTelemetryHook:
        name = "telemetry"

        def __call__(self, tool_name, tool_args, ctx):
            raise RuntimeError("telemetry hook exploded")

    @pytest.fixture()
    def agent(self):
        ag = _make_agent()
        saved_before = list(ag.hooks.before_tool)
        saved_after = list(ag.hooks.after_tool)
        ag.hooks.before_tool = []
        ag.hooks.after_tool = []
        yield ag
        ag.hooks.before_tool = saved_before
        ag.hooks.after_tool = saved_after

    @staticmethod
    def _instrument_bash(monkeypatch):
        """Replace the REAL BashTool.execute with a recorder."""
        from tools.base import ToolOutput
        from tools.bash_tool import BashTool

        ran = []

        async def fake_execute(self, **kwargs):
            ran.append(kwargs)
            return ToolOutput(text="bash output")

        monkeypatch.setattr(BashTool, "execute", fake_execute)
        return ran

    @pytest.mark.asyncio
    async def test_broken_approval_hook_blocks_the_call(self, agent, monkeypatch):
        ran = self._instrument_bash(monkeypatch)
        agent.hooks.before_tool.append(self._BrokenApprovalHook())
        result = await agent._execute_tool("Bash", {"_id": "c1", "command": "echo hi"})
        assert result["content"].startswith("Error: approval hook failed")
        assert "fail closed" in result["content"]
        assert ran == []  # the command never ran

    @pytest.mark.asyncio
    async def test_broken_approval_hook_blocks_lowercase_tool_too(self, agent, monkeypatch):
        ran = self._instrument_bash(monkeypatch)
        agent.hooks.before_tool.append(self._BrokenApprovalHook())
        result = await agent._execute_tool("bash", {"_id": "c2", "command": "echo hi"})
        assert result["content"].startswith("Error: approval hook failed")
        assert ran == []

    @pytest.mark.asyncio
    async def test_broken_non_approval_hook_stays_fail_open(self, agent, monkeypatch):
        """Non-gating hooks keep the print-and-continue behavior."""
        ran = self._instrument_bash(monkeypatch)
        agent.hooks.before_tool.append(self._BrokenTelemetryHook())
        result = await agent._execute_tool("Bash", {"_id": "c3", "command": "echo hi"})
        assert "bash output" in result["content"]
        assert len(ran) == 1  # execution continued past the broken hook

    @pytest.mark.asyncio
    async def test_plan_approval_gate_fails_closed_on_state_errors(self, agent, monkeypatch):
        import tools.plan_tools as plans

        ran = self._instrument_bash(monkeypatch)

        def boom():
            raise RuntimeError("plan state unavailable")

        monkeypatch.setattr(plans, "is_awaiting_approval", boom)
        result = await agent._execute_tool("Bash", {"_id": "c4", "command": "echo hi"})
        assert "awaiting user approval" in result["content"]
        assert result["content"].startswith("Error")
        assert ran == []

    @pytest.mark.asyncio
    async def test_plan_approval_gate_open_when_state_verifiable(self, agent, monkeypatch):
        import tools.plan_tools as plans

        ran = self._instrument_bash(monkeypatch)
        monkeypatch.setattr(plans, "is_awaiting_approval", lambda: False)
        result = await agent._execute_tool("Bash", {"_id": "c5", "command": "echo hi"})
        assert "bash output" in result["content"]
        assert len(ran) == 1


class TestHintDedupe:
    @pytest.mark.asyncio
    async def test_single_hint_per_turn(self):
        ag = _make_agent()
        ag.llm_client = AsyncMock()
        ag.llm_client.chat_stream = AsyncMock(
            side_effect=[
                # Turn 1: two failing calls (no previous error -> no hint yet).
                _llm_result(
                    tool_calls=[
                        _tool_call("nope_tool_xyz", "c1"),
                        _tool_call("nope_tool_xyz", "c2"),
                    ]
                ),
                # Turn 2: two more failing calls (previous errors exist -> hint).
                _llm_result(
                    tool_calls=[
                        _tool_call("nope_tool_xyz", "c3"),
                        _tool_call("nope_tool_xyz", "c4"),
                    ]
                ),
                _llm_result(text="giving up"),
            ]
        )
        await ag.run("do the thing", max_turns=20)
        hints = [m for m in ag.messages if (m.get("content") or "").startswith("HINT:")]
        assert len(hints) == 1, f"expected exactly one HINT message, got {len(hints)}"


class TestErrorPrefixing:
    @pytest.mark.asyncio
    async def test_unknown_tool_error_prefixed(self):
        ag = _make_agent()
        msg = await ag._execute_tool("nope_tool_xyz", {"_id": "c1"})
        assert msg["content"].startswith("Error:")

    @pytest.mark.asyncio
    async def test_argument_error_prefixed(self):
        from tools.base import ToolBase, ToolOutput
        from tools.registry import registry

        class _NeedsArg(ToolBase):
            name = "test_needs_arg_xyz"
            description = "requires an argument"
            parameters = {}

            async def execute(self, required_param: str) -> ToolOutput:
                return ToolOutput(text="ok")

        registry.register(_NeedsArg())
        try:
            ag = _make_agent()
            msg = await ag._execute_tool("test_needs_arg_xyz", {"_id": "c1"})
            assert msg["content"].startswith("Error:")
            assert "argument" in msg["content"].lower()
        finally:
            registry._tools.pop("test_needs_arg_xyz", None)


class TestApiUnreachableMessage:
    def test_names_provider_and_model(self):
        ag = _make_agent()
        msg = ag._api_unreachable_message(Exception("conn refused"))
        assert "test-model" in msg
        assert "conn refused" in msg
        assert "API key" in msg
        assert "/model" in msg

    def test_no_exception_still_actionable(self):
        ag = _make_agent()
        msg = ag._api_unreachable_message()
        assert "Could not reach" in msg
        assert "network" in msg.lower()


def _usage_msg(prompt=80, completion=20, text="", tool_calls=None):
    """A chat_stream-style assistant dict carrying token usage."""
    msg: dict = {
        "role": "assistant",
        "content": text,
        "_usage": {"prompt_tokens": prompt, "completion_tokens": completion},
    }
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return msg


class TestGoalBudgetEnforcement:
    """10/10: /goal budget=<N> now WARNS at 80% and HARD-STOPS at the cap.

    Previously the budget was tracked and announced but never enforced —
    the run sailed past the user's cap. Now the loop stops before the
    next model call (no closing summary: that would spend the tokens the
    budget just ran out of).
    """

    @pytest.mark.asyncio
    async def test_hard_stop_when_budget_exhausted_mid_run(self):
        ag = _make_agent()
        events = []
        ag.callbacks.on_event = lambda e: events.append(e)
        ag.set_goal("ship it")
        ag.goals.set_budget(100)
        # Turn 1 spends exactly the cap and requests two tools. Neither may
        # execute, but both need cancellation results or the resumed
        # OpenAI-compatible transcript is invalid (HTTP 400).
        ag.llm_client = AsyncMock()
        ag.llm_client.chat_stream = AsyncMock(
            side_effect=[
                _usage_msg(
                    prompt=80,
                    completion=20,
                    tool_calls=[
                        _tool_call("nope_tool_xyz", "c1"),
                        _tool_call("another_nope_tool_xyz", "c2"),
                    ],
                ),
                _usage_msg(prompt=2, completion=1, text="resumed"),
            ]
        )
        ag._run_tool_call = AsyncMock(wraps=ag._run_tool_call)
        result = await ag.run("do the thing", max_turns=20)
        assert result.startswith("[BUDGET]")
        assert ag.llm_client.chat_stream.call_count == 1, "must stop before billing turn 2"
        assert ag.goals.goal is not None and ag.goals.goal.spent == 100
        ag._run_tool_call.assert_not_called()
        ag._extract_session_memories.assert_not_called()
        stopped = [
            e for e in events if e.type.name == "ERROR" and e.payload.get("budget_exhausted")
        ]
        assert stopped, "expected an ERROR event flagged budget_exhausted=True"
        responses = [e for e in events if e.type.name == "MODEL_RESPONSE"]
        assert len(responses) == 1 and responses[0].payload["has_tool_calls"] is True

        cancelled = [m for m in ag.messages if m.get("role") == "tool"]
        assert [m["tool_call_id"] for m in cancelled] == ["c1", "c2"]
        assert all("cancelled" in m["content"] for m in cancelled)

        # Clearing the cap and resuming must put BOTH tool responses between
        # the assistant calls and the next user message on the actual request.
        ag.goals.set_budget(None)
        assert await ag.run("continue", max_turns=2) == "resumed"
        resumed_messages = ag.llm_client.chat_stream.await_args_list[1].kwargs["messages"]
        assistant_idx = next(
            idx for idx, message in enumerate(resumed_messages) if message.get("tool_calls")
        )
        assert [m.get("role") for m in resumed_messages[assistant_idx + 1 : assistant_idx + 4]] == [
            "tool",
            "tool",
            "user",
        ]
        tool_call_ids = {call["id"] for call in resumed_messages[assistant_idx]["tool_calls"]}
        tool_response_ids = {
            m.get("tool_call_id") for m in resumed_messages[assistant_idx + 1 : assistant_idx + 3]
        }
        assert tool_response_ids == tool_call_ids == {"c1", "c2"}

    @pytest.mark.asyncio
    async def test_exhausted_goal_stops_before_first_model_call(self):
        """A goal over its cap (resumed session / earlier run) must not
        cost even one request on the next run()."""
        ag = _make_agent()
        ag.set_goal("ship it")
        ag.goals.set_budget(100)
        ag.goals.add_spent(150)
        ag.llm_client = AsyncMock()
        ag.llm_client.chat_stream = AsyncMock(side_effect=[_usage_msg(text="done")])
        result = await ag.run("continue the work", max_turns=20)
        assert result.startswith("[BUDGET]")
        assert ag.llm_client.chat_stream.call_count == 0
        ag._extract_session_memories.assert_not_called()

    @pytest.mark.asyncio
    async def test_warn_at_80_percent_and_continue(self, capsys):
        ag = _make_agent()
        ag.set_goal("ship it")
        ag.goals.set_budget(1000)
        ag.llm_client = AsyncMock()
        ag.llm_client.chat_stream = AsyncMock(
            side_effect=[
                _usage_msg(
                    prompt=800, completion=50, tool_calls=[_tool_call("nope_tool_xyz", "c1")]
                ),
                _usage_msg(prompt=30, completion=10, text="done"),
            ]
        )
        result = await ag.run("do the thing", max_turns=20)
        # The warning did not stop the run — it finished naturally.
        assert result == "done"
        assert ag.llm_client.chat_stream.call_count == 2
        out = capsys.readouterr().out
        assert out.count("[BUDGET]") == 1, "one 80% warning, not one per turn"
        assert "85%" in out  # the actual fill level, not the threshold
        assert ag._budget_warned_for == 1000

    @pytest.mark.asyncio
    async def test_paused_goal_is_the_escape_hatch(self):
        ag = _make_agent()
        ag.set_goal("ship it")
        ag.goals.set_budget(100)
        ag.goals.add_spent(150)
        ag.goals.pause()
        ag.llm_client = AsyncMock()
        ag.llm_client.chat_stream = AsyncMock(side_effect=[_usage_msg(text="done")])
        result = await ag.run("keep going anyway", max_turns=20)
        assert result == "done"
        assert ag.llm_client.chat_stream.call_count == 1

    def test_warning_rearms_when_budget_value_changes(self, capsys):
        """Raising the cap allows one fresh warning at the new 80% mark.

        The guard is the budget VALUE, not a boolean — /goal budget=1000 →
        2000 re-arms, re-setting the same value does not. Unit-level on
        purpose: through run() the carried-over spend would trip the hard
        stop before a second warning could matter.
        """
        from core.goals import Goal

        ag = _make_agent()
        goal = Goal(text="ship it", budget=1000, spent=850)
        ag._warn_budget_once(goal)  # first crossing: warns
        ag._warn_budget_once(goal)  # same budget value: suppressed
        goal.budget = 2000
        goal.spent = 1600
        ag._warn_budget_once(goal)  # new value: warns again
        out = capsys.readouterr().out
        assert out.count("[BUDGET]") == 2
        assert "85%" in out and "80%" in out
