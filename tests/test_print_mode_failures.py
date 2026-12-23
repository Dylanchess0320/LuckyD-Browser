"""One-shot runs must fail loudly: exit codes and the -p/--print flag."""

from __future__ import annotations

import pytest

import main as main_mod
from core import agent_loop


@pytest.mark.parametrize("flag", ["-p", "--print"])
def test_print_flag_is_not_part_of_the_prompt(flag: str) -> None:
    cfg = {"model": "m", "temperature": 0.0}
    assert main_mod._parse_agent_args([flag, "say", "hi"], cfg)[3] == "say hi"


@pytest.mark.asyncio
async def test_oversized_input_marks_run_failed() -> None:
    agent = agent_loop.CodingAgent.__new__(agent_loop.CodingAgent)
    reply = await agent.run("x" * (agent_loop.MAX_USER_MESSAGE_CHARS + 1))
    assert reply.startswith("[ERR]")
    assert agent.last_run_failed is True
