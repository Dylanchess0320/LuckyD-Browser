"""Effort dial contracts (10/10 round).

The Config tool's ``effort`` setting existed but nothing consumed it —
``reasoning_effort`` was hardcoded to "high" in LLM payloads. These tests
pin the now-live wiring:

* ``core.effort`` — normalization (aliases, case), default, set/clear.
* ``LLMClient._build_payload`` — the dial reaches pro/reasoner payloads
  and never attaches to free/non-reasoning models.
* ``Config tool`` — validates values, rejects garbage, reports the live
  dial (not the stale stored default) on read.
"""

from __future__ import annotations

import pytest

from core.effort import (
    VALID_EFFORTS,
    clear_effort,
    get_effort,
    normalize_effort,
    set_effort,
)
from core.llm_client import LLMClient


@pytest.fixture(autouse=True)
def _clean_dial():
    clear_effort()
    yield
    clear_effort()


# ── core.effort ─────────────────────────────────────────────────────


def test_valid_efforts_are_low_normal_high() -> None:
    assert VALID_EFFORTS == ("low", "normal", "high")


def test_normalize_maps_aliases_and_case() -> None:
    assert normalize_effort("low") == "low"
    assert normalize_effort("LOW") == "low"
    assert normalize_effort(" minimal ") == "low"
    assert normalize_effort("normal") == "medium"
    assert normalize_effort("Medium") == "medium"
    assert normalize_effort("high") == "high"
    assert normalize_effort("max") == "high"


def test_normalize_rejects_garbage() -> None:
    for bad in ("turbo", "", "  ", None, 42, True, ["high"]):
        assert normalize_effort(bad) is None


def test_default_is_high_preserving_old_behaviour() -> None:
    assert get_effort() == "high"


def test_set_and_clear_round_trip() -> None:
    assert set_effort("low") == "low"
    assert get_effort() == "low"
    assert set_effort("max") == "high"
    assert get_effort() == "high"
    clear_effort()
    assert get_effort() == "high"


def test_set_rejects_invalid_without_changing_state() -> None:
    set_effort("low")
    assert set_effort("turbo") is None
    assert get_effort() == "low"


# ── LLM payload integration ─────────────────────────────────────────


def _client(model: str) -> LLMClient:
    return LLMClient(api_key="test-key", base_url="http://127.0.0.1:1", model=model)


def test_pro_payload_carries_the_dial() -> None:
    payload = _client("deepseek-v4-pro")._build_payload([{"role": "user", "content": "hi"}])
    assert payload["reasoning_effort"] == "high"  # default preserved
    set_effort("low")
    payload = _client("deepseek-v4-pro")._build_payload([{"role": "user", "content": "hi"}])
    assert payload["reasoning_effort"] == "low"
    set_effort("normal")
    payload = _client("glm-reasoner-x")._build_payload([{"role": "user", "content": "hi"}])
    assert payload["reasoning_effort"] == "medium"


def test_free_and_plain_models_never_get_the_key() -> None:
    set_effort("low")
    for model in ("deepseek-v4-pro-free", "deepseek-chat", "qwen3.8-max"):
        payload = _client(model)._build_payload([{"role": "user", "content": "hi"}])
        assert "reasoning_effort" not in payload, model
        assert "thinking" not in payload, model


# ── Config tool integration ─────────────────────────────────────────


@pytest.mark.asyncio
async def test_config_tool_sets_the_live_dial() -> None:
    from tools.config_tool import ConfigTool

    tool = ConfigTool()
    out = await tool.execute("effort", "low")
    assert not out.error
    assert get_effort() == "low"
    assert "low" in out.text


@pytest.mark.asyncio
async def test_config_tool_rejects_invalid_effort() -> None:
    from tools.config_tool import ConfigTool

    tool = ConfigTool()
    out = await tool.execute("effort", "turbo")
    assert out.error
    assert "Invalid effort" in out.text
    assert get_effort() == "high"  # unchanged


@pytest.mark.asyncio
async def test_config_tool_read_shows_live_dial() -> None:
    from tools.config_tool import ConfigTool

    set_effort("low")
    tool = ConfigTool()
    out = await tool.execute("effort")
    assert not out.error
    # The live value, not the stale "normal" default from _DEFAULTS.
    assert "`low`" in out.text
    assert "low, normal, high" in out.text
