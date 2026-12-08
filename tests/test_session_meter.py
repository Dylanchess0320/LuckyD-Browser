"""Live session meter (code-depth round, item 4).

Pins the meter MATH — token totals, the chars/4 context estimate against
the model window, REAL glm-5.3 pricing ($1.40/1M in, $4.40/1M out), the
honest "$0 (unlisted)" note for unpriced models — and the two surfaces
the meter now feeds: the CLI one-liner (meter_line) and the dashboard's
/api/cost endpoint (context fields ride the existing JSON).
"""

from __future__ import annotations

import http.client
import json
import threading
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from core.context_manager import estimate_messages_tokens
from core.session_meter import _k, meter_line, meter_state
from llm import CostTracker

_SENTINEL = "hq-meter-test-token"


def _agent(model: str = "glm-5.3", messages: list | None = None, tracker=None):
    return SimpleNamespace(
        model=model,
        messages=messages if messages is not None else [],
        cost_tracker=tracker if tracker is not None else CostTracker(),
    )


# ── the math ────────────────────────────────────────────────────────────


def test_meter_state_math():
    tracker = CostTracker()
    tracker.add_usage({"input_tokens": 10_000, "output_tokens": 2_000}, model="glm-5.3")
    messages = [
        {"role": "system", "content": "s" * 4000},
        {"role": "user", "content": "u" * 400},
        {
            "role": "assistant",
            "content": "a" * 800,
            "tool_calls": [{"function": {"name": "Read", "arguments": '{"file_path": "x"}'}}],
        },
    ]
    agent = _agent(messages=messages, tracker=tracker)
    state = meter_state(agent)
    assert state["input_tokens"] == 10_000
    assert state["output_tokens"] == 2_000
    assert state["model"] == "glm-5.3"
    # glm-5.3 is not in the window families -> conservative default 32K.
    assert state["context_window"] == 32_000
    assert state["context_tokens"] == estimate_messages_tokens(messages)
    assert state["context_percent"] == round(100.0 * state["context_tokens"] / 32_000, 1)
    # Real pricing: 10K in * $1.40/1M + 2K out * $4.40/1M.
    assert state["total_cost_usd"] == pytest.approx(10_000 / 1e6 * 1.40 + 2_000 / 1e6 * 4.40)


def test_real_glm53_pricing_reaches_the_line():
    tracker = CostTracker()
    tracker.add_usage({"input_tokens": 1_000_000, "output_tokens": 500_000}, model="glm-5.3")
    line = meter_line(_agent(tracker=tracker))
    assert "$3.6000" in line  # $1.40 + $2.20 — not $0/free


def test_meter_line_format():
    tracker = CostTracker()
    tracker.add_usage({"input_tokens": 12_300, "output_tokens": 4_500}, model="glm-5.3")
    agent = _agent(messages=[{"role": "user", "content": "x" * 4_000}], tracker=tracker)
    line = meter_line(agent)
    assert line.startswith("meter: ")
    assert "12K in / 4.5K out" in line
    assert "context ~" in line and "%" in line
    assert "$" in line


def test_unlisted_model_is_honest_not_fake_free():
    tracker = CostTracker()
    tracker.add_usage({"input_tokens": 5_000, "output_tokens": 1_000}, model="my-local-llama")
    line = meter_line(_agent(model="my-local-llama", tracker=tracker))
    assert "$0 (unlisted model)" in line


def test_cached_tokens_ride_the_line():
    tracker = CostTracker()
    tracker.add_usage(
        {
            "input_tokens": 8_000,
            "output_tokens": 1_000,
            "prompt_tokens_details": {"cached_tokens": 6_000},
        },
        model="glm-5.3",
    )
    state = meter_state(_agent(tracker=tracker))
    assert state["cached_tokens"] == 6_000
    assert "6.0K cached" in meter_line(_agent(tracker=tracker))


def test_empty_session_has_no_line():
    assert meter_line(_agent()) == ""


def test_agent_level_tracker_fallback():
    tracker = CostTracker()
    tracker.add_usage({"input_tokens": 1_000}, model="glm-5.3")
    agent = SimpleNamespace(model="glm-5.3", messages=[])  # no cost_tracker property
    agent._cost_tracker = tracker
    state = meter_state(agent)
    assert state["input_tokens"] == 1_000


def test_mock_router_never_breaks_the_meter():
    """A patched router (test harnesses) yields a MagicMock tracker —
    the meter must coerce to zeros, never raise."""
    from unittest.mock import MagicMock

    agent = SimpleNamespace(model="fake-model", messages=[], cost_tracker=MagicMock())
    state = meter_state(agent)  # must not raise
    assert state["input_tokens"] == 0
    assert state["total_cost_usd"] == 0.0
    assert meter_line(agent) == ""


def test_k_format():
    assert _k(950) == "950"
    assert _k(1_500) == "1.5K"
    assert _k(15_000) == "15K"
    assert _k(1_500_000) == "1.50M"


# ── the dashboard surface: /api/cost ────────────────────────────────────


@pytest.fixture()
def meter_server(monkeypatch):
    import web_server

    tracker = CostTracker()
    tracker.add_usage({"input_tokens": 3_000, "output_tokens": 700}, model="glm-5.3")
    fake_agent = SimpleNamespace(
        model="glm-5.3",
        messages=[{"role": "user", "content": "x" * 400}],
        _cost_tracker=tracker,
    )
    monkeypatch.setattr(web_server, "_TOKEN", _SENTINEL)
    monkeypatch.setattr(web_server, "_AGENT", fake_agent)
    server = ThreadingHTTPServer(("127.0.0.1", 0), web_server.HQHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_port
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def test_api_cost_serves_live_meter(meter_server):
    conn = http.client.HTTPConnection("127.0.0.1", meter_server, timeout=15)
    conn.request("GET", "/api/cost", headers={"Cookie": f"luckyd_hq={_SENTINEL}"})
    resp = conn.getresponse()
    data = json.loads(resp.read().decode("utf-8", "replace"))
    conn.close()
    assert resp.status == 200
    # Legacy fields intact...
    assert data["input_tokens"] == 3_000
    assert data["output_tokens"] == 700
    assert data["total_cost"] == pytest.approx(3_000 / 1e6 * 1.40 + 700 / 1e6 * 4.40)
    # ...and the live-meter fields ride along.
    assert data["model"] == "glm-5.3"
    assert data["context_window"] == 32_000
    assert data["context_tokens"] == estimate_messages_tokens(
        [{"role": "user", "content": "x" * 400}]
    )
    assert 0 < data["context_percent"] < 100
