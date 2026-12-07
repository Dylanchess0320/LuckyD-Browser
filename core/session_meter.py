"""Live session meter — tokens / context % / cost, updating as the session runs.

The CostTracker (llm/__init__) already accumulates usage and ``/cost``
reports it ON DEMAND; this module turns the same numbers into a status
line the CLI prints after every turn, and into fields the dashboard's
/api/cost endpoint can serve — no new UI surface, both already exist.

Context % is an ESTIMATE (chars/4 heuristics from context_manager, the
same estimator the compaction thresholds trust); cost is exact where the
model is priced, and honestly "$0 (unlisted)" for local/unknown models
instead of a fake free.
"""

from __future__ import annotations

from typing import Any

from .context_manager import context_window_for, estimate_messages_tokens


def _int(value: Any) -> int:
    if not isinstance(value, (int, float)):
        return 0  # mock/garbage trackers read as zero, never raise
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _float(value: Any) -> float:
    if not isinstance(value, (int, float)):
        return 0.0
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _tracker(agent: Any):
    """The agent's session tracker (router property first — the same
    numbers /cost and goodbye show — agent-level fallback second)."""
    tracker = getattr(agent, "cost_tracker", None)
    if tracker is None:
        tracker = getattr(agent, "_cost_tracker", None)
    return tracker


def meter_state(agent: Any) -> dict:
    """Live meter snapshot: tokens used, context estimate, cost so far."""
    model = str(getattr(agent, "model", "") or "")
    messages = list(getattr(agent, "messages", None) or [])
    tracker = _tracker(agent)
    window = context_window_for(model)
    ctx_tokens = estimate_messages_tokens(messages)
    input_tokens = _int(getattr(tracker, "total_input_tokens", 0))
    output_tokens = _int(getattr(tracker, "total_output_tokens", 0))
    cached_tokens = _int(getattr(tracker, "total_cached_tokens", 0))
    total_cost = _float(getattr(tracker, "total_cost", 0.0))
    return {
        "model": model,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cached_tokens": cached_tokens,
        "total_cost_usd": round(total_cost, 6),
        "context_tokens": ctx_tokens,
        "context_window": window,
        "context_percent": round(100.0 * ctx_tokens / window, 1) if window else 0.0,
    }


def _k(value: float) -> str:
    if value >= 1_000_000:
        return f"{value / 1_000_000:.2f}M"
    if value >= 10_000:
        return f"{value / 1000:.0f}K"
    if value >= 1000:
        return f"{value / 1000:.1f}K"
    return f"{value:.0f}"


def meter_line(agent: Any) -> str:
    """One-line live status for the CLI. '' when nothing has happened yet.

    e.g. ``meter: 12.3K in / 4.5K out · context ~38% (61K/128K) · $0.0432``
    """
    state = meter_state(agent)
    if not (state["input_tokens"] or state["output_tokens"] or state["context_tokens"]):
        return ""
    parts = [f"{_k(state['input_tokens'])} in / {_k(state['output_tokens'])} out"]
    if state["cached_tokens"]:
        parts.append(f"{_k(state['cached_tokens'])} cached")
    parts.append(
        f"context ~{state['context_percent']:.0f}% "
        f"({_k(state['context_tokens'])}/{_k(state['context_window'])})"
    )
    if state["total_cost_usd"] > 0:
        parts.append(f"${state['total_cost_usd']:.4f}")
    elif state["input_tokens"] or state["output_tokens"]:
        # Tokens flowed but nothing billed: local/unlisted model — say so
        # instead of showing a fake "$0.0000 spent".
        parts.append("$0 (unlisted model)")
    return "meter: " + " · ".join(parts)
