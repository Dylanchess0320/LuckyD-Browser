"""Night-5 tests: core/tool_result_handler.py (was ~0% covered).

Truncator strategies (head/tail/head-tail/semantic/diff + auto-selection),
the continuation manager lifecycle, backpressure decisions, and the unified
process() pipeline with the global singleton.
"""

from __future__ import annotations

import time

import pytest

from core.tool_result_handler import (
    BackpressureController,
    BackpressureStrategy,
    ContinuationManager,
    ContinuationState,
    ContinuationStrategy,
    ToolResultHandler,
    ToolResultTruncator,
    TruncationResult,
    TruncationStrategy,
    get_tool_result_handler,
    reset_tool_result_handler,
)
from core.types import ToolResult


@pytest.fixture()
def truncator():
    return ToolResultTruncator(max_output_chars=100)


# ── truncator ────────────────────────────────────────────────────────────


def test_truncate_passthrough_under_limit(truncator):
    r = truncator.truncate("short")
    assert r.was_truncated is False
    assert r.content == "short"
    assert r.strategy == TruncationStrategy.NONE
    assert r.original_size == r.truncated_size == 5


def test_truncate_head(truncator):
    big = "x" * 300
    r = truncator.truncate(big, strategy=TruncationStrategy.HEAD)
    assert r.was_truncated is True
    assert r.content.startswith("x" * 100)
    assert "truncated 200 chars" in r.content
    assert r.continuation_hint.startswith("Use offset=100")


def test_truncate_tail(truncator):
    big = "ab" * 200
    r = truncator.truncate(big, strategy=TruncationStrategy.TAIL)
    assert r.was_truncated is True
    assert r.content.endswith("ab" * 50)
    assert r.content.startswith("[truncated")


def test_truncate_head_tail_elides_middle():
    t = ToolResultTruncator(max_output_chars=300)
    big = "A" * 200 + "B" * 200
    r = t.truncate(big, strategy=TruncationStrategy.HEAD_TAIL)
    assert r.was_truncated is True
    assert r.content.startswith("A" * 150)
    assert r.content.rstrip().endswith("B" * 50)
    assert "elided" in r.content
    assert r.elided_ranges == [(150, 400 - 50)]
    assert r.continuation_hint == "Use offset=150 to read elided section"


def test_truncate_semantic_keeps_definitions(truncator):
    # one long function whose body exceeds the budget -> truncated mid-def
    code = "def big():\n" + "    x = 1  # body line\n" * 100
    r = truncator.truncate(code, strategy=TruncationStrategy.SEMANTIC)
    assert r.was_truncated is True
    assert "def big():" in r.content
    assert "semantic truncation" in r.content
    assert r.strategy == TruncationStrategy.SEMANTIC


def test_truncate_semantic_small_code_keeps_all(truncator):
    code = "def f():\n    return 1\n"
    r = truncator.truncate(code * 2, strategy=TruncationStrategy.SEMANTIC)
    # short enough that semantic chunking keeps everything whole
    assert "def f():" in r.content


def test_truncate_diff_keeps_hunks(truncator):
    diff = (
        "@@ -1,3 +1,3 @@\n"
        "-old line\n"
        "+new line\n"
        " context\n" + (" filler line with content\n" * 60) + "@@ -50,2 +50,2 @@\n"
        "-gone\n"
        "+added\n"
    )
    r = truncator.truncate(diff, strategy=TruncationStrategy.DIFF)
    assert r.was_truncated is True
    assert "@@" in r.content
    assert "+new line" in r.content
    assert r.strategy == TruncationStrategy.DIFF


def test_auto_strategy_selection(truncator):
    assert truncator._select_strategy("Grep", "x" * 500, 100) == TruncationStrategy.HEAD
    assert truncator._select_strategy("Bash", "x" * 500, 100) == TruncationStrategy.HEAD_TAIL
    code = "def f():\n    return 1\n" * 30
    assert truncator._select_strategy("Read", code, 100) == TruncationStrategy.SEMANTIC
    assert (
        truncator._select_strategy("Read", "plain prose " * 50, 100) == TruncationStrategy.HEAD_TAIL
    )
    assert truncator._select_strategy("GitDiff", "@@ x\n" * 100, 100) == TruncationStrategy.DIFF
    assert (
        truncator._select_strategy("SomethingElse", "x" * 500, 100) == TruncationStrategy.HEAD_TAIL
    )


def test_looks_like_code(truncator):
    assert truncator._looks_like_code("def f():\n    return 1\n" * 10) is True
    assert truncator._looks_like_code("just some prose about things\n" * 10) is False


def test_truncation_result_dataclass_defaults():
    r = TruncationResult(
        content="c",
        was_truncated=False,
        original_size=1,
        truncated_size=1,
        strategy=TruncationStrategy.NONE,
    )
    assert r.elided_ranges == [] and r.continuation_hint == ""


# ── continuation manager ─────────────────────────────────────────────────


@pytest.fixture()
def cm():
    return ContinuationManager(max_continuations=10, chunk_size=10)


def test_register_and_total_parts(cm):
    state = cm.register_continuation("c1", "Read", ContinuationStrategy.CHUNKED, total_size=25)
    assert state.total_parts == 3  # ceil(25/10)
    assert state.limit == 10
    assert cm.get_continuation("c1") is state
    assert cm.get_continuation("missing") is None


def test_advance_walks_parts_then_cleans_up(cm):
    cm.register_continuation("c1", "Read", ContinuationStrategy.CHUNKED, total_size=25)
    s1 = cm.advance("c1")
    assert s1 is not None and s1.current_part == 1 and s1.offset == 10
    s2 = cm.advance("c1")
    assert s2 is not None and s2.current_part == 2
    assert cm.advance("c1") is None  # past the end -> cleaned up
    assert cm.get_continuation("c1") is None
    assert cm.advance("missing") is None


def test_get_next_chunk_uses_callback(cm):
    def cb(tool_name, offset, limit):
        assert tool_name == "Read"
        return ToolResult(text=f"chunk@{offset}:{limit}")

    cm.register_continuation("c1", "Read", ContinuationStrategy.CHUNKED, total_size=25, callback=cb)
    content, has_more = cm.get_next_chunk("c1")
    assert content == "chunk@0:10"
    assert has_more is True
    assert cm.get_next_chunk("nope") is None


def test_cleanup_expired(cm):
    state = cm.register_continuation("c1", "Read", ContinuationStrategy.CHUNKED, total_size=25)
    state.last_accessed = time.time() - 1000
    cm.cleanup_expired(max_age_sec=60)
    assert cm.get_continuation("c1") is None


def test_continuation_state_defaults():
    s = ContinuationState(tool_name="t", call_id="c", strategy=ContinuationStrategy.NONE)
    assert s.current_part == 0 and s.metadata == {}


# ── backpressure ─────────────────────────────────────────────────────────


@pytest.fixture()
def bp():
    return BackpressureController(
        max_session_chars=1000,
        max_result_chars=400,
        rate_limit_per_sec=1000.0,
        token_budget=8192,
    )


def test_backpressure_allows_small(bp):
    allowed, reason = bp.check(100)
    assert allowed is True and reason == ""


def test_backpressure_session_cap(bp):
    bp.record(900)
    allowed, reason = bp.check(200, strategy=BackpressureStrategy.SIZE_CAP)
    assert allowed is False
    assert "cap" in reason


def test_backpressure_token_budget(bp):
    # >10% of token budget on one result -> rejected
    allowed, reason = bp.check(4000, strategy=BackpressureStrategy.TOKEN_BUDGET)
    assert allowed is False
    assert "token budget" in reason


def test_backpressure_rate_limit():
    bp = BackpressureController(rate_limit_per_sec=1.0)
    bp.record(10)
    allowed, _ = bp.check(10, strategy=BackpressureStrategy.RATE_LIMIT)
    assert allowed is False


def test_backpressure_adaptive_large_recents(bp):
    bp.record(350)  # > 0.8 * 400
    bp._last_result_time = 0.0  # bypass the rate limiter for this check
    allowed, reason = bp.check(250, strategy=BackpressureStrategy.ADAPTIVE)  # > 0.5 * 400
    assert allowed is False
    assert "Adaptive" in reason


def test_backpressure_record_and_reset(bp):
    bp.record(100)
    bp.record(200)
    assert bp.get_pressure() > 0.0
    bp.reset()
    assert bp.get_pressure() == 0.0


# ── unified pipeline ─────────────────────────────────────────────────────


def test_process_small_result_passthrough():
    h = ToolResultHandler(max_output_chars=100, enable_backpressure=False)
    out = h.process(ToolResult(text="hello"), tool_name="Echo", call_id="x")
    assert out.text == "hello"


def test_process_truncates_and_registers_continuation():
    h = ToolResultHandler(max_output_chars=100, enable_backpressure=False)
    out = h.process(ToolResult(text="A" * 500), tool_name="Bash", call_id="call-1")
    assert "elided" in out.text  # HEAD_TAIL auto for Bash
    prompt = h.get_continuation_prompt("call-1")
    assert prompt is not None and "call-1" not in prompt and "Bash" in prompt
    assert h.get_continuation_prompt("missing") is None


def test_process_truncation_disabled():
    h = ToolResultHandler(max_output_chars=10, enable_truncation=False, enable_backpressure=False)
    out = h.process(ToolResult(text="A" * 500), tool_name="Bash", call_id="x")
    assert out.text == "A" * 500


def test_advance_continuation_returns_tool_result():
    h = ToolResultHandler(max_output_chars=50, enable_backpressure=False)
    h.process(ToolResult(text="B" * 300), tool_name="Read", call_id="c9")
    assert h.continuation.get_continuation("c9") is not None
    # process() registers a callback over the original text, so advancing
    # actually pages through the parts (S2: this used to always return
    # None because no callback was registered).
    first = h.advance_continuation("c9")
    assert isinstance(first, ToolResult)
    assert first.text == "B" * 50
    assert first.metadata["has_more"] is True
    served = 1
    while h.advance_continuation("c9") is not None:
        served += 1
    assert served == 6  # ceil(300/50) parts, then cleanup
    assert h.advance_continuation("missing") is None
    assert h.continuation.get_continuation("c9") is None  # cleaned up


def test_get_stats_shape():
    h = ToolResultHandler()
    stats = h.get_stats()
    assert stats["continuation"]["active"] == 0
    assert stats["truncation"]["max_output_chars"] == 4000
    assert stats["backpressure"]["session_chars"] == 0


def test_cleanup_delegates():
    h = ToolResultHandler()
    h.cleanup()  # must not raise


# ── S1: backpressure never turns success into error ─────────────────────


class TestBackpressurePipelineContract:
    def test_oversized_result_explained_not_errored(self):
        """5,000 chars under a 4,000 cap: trimmed and explained, but the
        result stays successful (the old pipeline flagged it error=True
        and cut it to half the cap with no surviving explanation)."""
        h = ToolResultHandler(max_output_chars=4000)
        out = h.process(ToolResult(text="x" * 5000, error=False), tool_name="Read", call_id="c1")
        assert out.error is False
        assert "elided" in out.text  # the cut is explained in the text
        assert len(out.text) < 5000
        assert h.continuation.get_continuation("c1") is not None

    def test_rate_limited_small_result_untouched(self):
        """Parallel batches arrive <100ms apart: a small, in-cap result
        passes through clean — no error, no halving, no noise."""
        h = ToolResultHandler(max_output_chars=4000)
        out1 = h.process(ToolResult(text="a" * 100), tool_name="Read", call_id="c1")
        out2 = h.process(ToolResult(text="b" * 100), tool_name="Read", call_id="c2")
        assert out1.error is False and out2.error is False
        assert out2.text == "b" * 100

    def test_token_budget_advisory_for_in_cap_results(self):
        """The token-budget check fired for any result over ~3,276 chars
        (budget//10*4). Under the per-result cap it is now advisory."""
        h = ToolResultHandler(max_output_chars=12000)
        out = h.process(ToolResult(text="x" * 5000), tool_name="Read", call_id="c1")
        assert out.error is False
        assert out.text == "x" * 5000  # fits the cap -> untouched

    def test_session_cap_trims_with_explanation(self):
        h = ToolResultHandler(
            max_output_chars=1000, max_session_chars=1500, enable_truncation=False
        )
        h.process(ToolResult(text="y" * 1000), tool_name="Read", call_id="c1")
        out = h.process(ToolResult(text="z" * 800), tool_name="Read", call_id="c2")
        assert out.error is False
        assert out.text.startswith("[BACKPRESSURE:")
        assert "session budget" in out.text
        assert len(out.text) < 800  # trimmed to the remaining budget

    def test_backpressure_never_invents_errors_but_keeps_real_ones(self):
        h = ToolResultHandler(max_output_chars=4000)
        out = h.process(ToolResult(text="x" * 5000, error=True), tool_name="Read", call_id="c1")
        assert out.error is True  # a real tool error stays an error

    def test_explanation_survives_to_final_text(self):
        """The old pipeline set a [BACKPRESSURE] prefix and then overwrote
        it with the plain trimmed content — the model saw an error flag
        with no explanation. Every note now survives process()."""
        h = ToolResultHandler(max_output_chars=100, enable_backpressure=False)
        out = h.process(ToolResult(text="A" * 500), tool_name="Bash", call_id="k1")
        assert "elided" in out.text
        assert "ReadMore" in out.text and "k1" in out.text


# ── S2: continuation is reachable and pages correctly ────────────────────


class TestContinuationWiring:
    def test_process_registers_working_callback(self):
        h = ToolResultHandler(max_output_chars=40, enable_backpressure=False)
        out = h.process(ToolResult(text="0123456789" * 20), tool_name="Bash", call_id="w1")
        assert "call_id='w1'" in out.text
        chunk = h.advance_continuation("w1")
        assert chunk is not None
        assert chunk.text == "0123456789" * 4  # chunk_size == max chars

    def test_continuation_parts_reconstruct_original(self):
        original = "".join(chr(97 + (i % 26)) for i in range(200))
        h = ToolResultHandler(max_output_chars=40, enable_backpressure=False)
        h.process(ToolResult(text=original), tool_name="Read", call_id="w2")
        parts = []
        while True:
            chunk = h.advance_continuation("w2")
            if chunk is None:
                break
            parts.append(chunk.text)
            if not chunk.metadata["has_more"]:
                break
        assert "".join(parts) == original
        assert h.continuation.get_continuation("w2") is None  # cleaned up

    async def test_read_more_tool_pages_through_result(self):
        from tools.continuation_tools import ReadMoreTool

        reset_tool_result_handler()
        h = get_tool_result_handler(max_output_chars=40, enable_backpressure=False)
        out = h.process(ToolResult(text="0123456789" * 20), tool_name="Bash", call_id="rm1")
        assert "ReadMore" in out.text and "rm1" in out.text

        tool = ReadMoreTool()
        collected = []
        while True:
            res = await tool.execute(call_id="rm1")
            assert res.error is False
            collected.append(res.text.removesuffix("\n[final part]"))
            if not res.metadata["has_more"]:
                break
        assert "".join(collected) == "0123456789" * 20
        # exhausted -> further calls report no remaining parts
        done = await tool.execute(call_id="rm1")
        assert done.error is True
        reset_tool_result_handler()

    async def test_read_more_tool_requires_call_id(self):
        from tools.continuation_tools import ReadMoreTool

        res = await ReadMoreTool().execute(call_id="")
        assert res.error is True

    def test_max_continuations_enforced(self):
        h = ToolResultHandler(max_output_chars=10, enable_backpressure=False)
        for i in range(12):
            h.process(ToolResult(text="x" * 100), tool_name="Read", call_id=f"m{i}")
        assert len(h.continuation._states) <= h.continuation.max_continuations


# ── singleton ────────────────────────────────────────────────────────────


def test_global_singleton_and_reset():
    reset_tool_result_handler()
    a = get_tool_result_handler()
    b = get_tool_result_handler(max_output_chars=1)  # kwargs ignored on 2nd call
    assert a is b
    assert a.truncator.max_output_chars == 4000
    reset_tool_result_handler()
    c = get_tool_result_handler(max_output_chars=123)
    assert c is not a
    assert c.truncator.max_output_chars == 123
    reset_tool_result_handler()
