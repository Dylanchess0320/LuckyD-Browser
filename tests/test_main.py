import io
import json
from unittest.mock import AsyncMock, patch

import pytest

from agent import CodingAgent
from main import run_one_shot_json


@pytest.mark.asyncio
async def test_run_one_shot_json_exception_handling():
    agent = AsyncMock(spec=CodingAgent)
    agent.run.side_effect = Exception("Test Exception")

    # Capture stdout
    stdout_capture = io.StringIO()

    with patch("sys.stdout", stdout_capture), patch("main.run_exclusive"):
        await run_one_shot_json(agent, "test message")

    output = stdout_capture.getvalue()
    lines = [line for line in output.split("\n") if line]

    # Assert there is at least one line (the error line)
    assert len(lines) >= 1

    # Assert the last line is the error JSON
    error_json = json.loads(lines[-1])
    assert error_json["type"] == "error"
    assert "Test Exception" in error_json["text"]


# --- Print mode (-p) exit code / lost-answer regressions -------------------
# end_streaming() used to os._exit(0) in print mode: failed runs reported
# success and unstreamed answers never reached finish_response().

import sys
from contextlib import asynccontextmanager

import main as main_mod
import ui as ui_mod
from main import run_one_shot


class _FakeAgent:
    stream_callback = None
    think_callback = None

    def __init__(self, mode):
        self.mode = mode

    async def run(self, message):
        if self.mode == "error":
            raise RuntimeError("boom-error")
        if self.mode == "streamed":
            self.stream_callback("STREAMED-ANSWER")
            return "STREAMED-ANSWER"
        return "UNSTREAMED-ANSWER"


def _wire_print_mode(monkeypatch):
    @asynccontextmanager
    async def fake_lock():
        yield

    async def fake_connect(agent, verbose=True):
        return None

    terminal = ui_mod.TerminalUI()
    terminal.rich = False
    terminal._console = None
    terminal.play_done_sound = lambda: None
    monkeypatch.setattr(main_mod, "_ensure_all_heavy", lambda: None)
    monkeypatch.setattr(main_mod, "_connect_mcp", fake_connect)
    monkeypatch.setattr(main_mod, "run_exclusive", fake_lock)
    monkeypatch.setattr(main_mod, "ui", terminal)
    # Print-mode argv: end_streaming must not exit the process anymore.
    monkeypatch.setattr(sys, "argv", ["main.py", "-p", "hi"])


@pytest.mark.asyncio
async def test_print_mode_error_exits_nonzero(monkeypatch, capsys):
    _wire_print_mode(monkeypatch)
    code = await run_one_shot(_FakeAgent("error"), "hi")
    assert code == 1
    assert "boom-error" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_print_mode_unstreamed_answer_is_printed(monkeypatch, capsys):
    _wire_print_mode(monkeypatch)
    code = await run_one_shot(_FakeAgent("unstreamed"), "hi")
    assert code == 0
    assert capsys.readouterr().out.count("UNSTREAMED-ANSWER") == 1


@pytest.mark.asyncio
async def test_print_mode_streamed_answer_printed_once(monkeypatch, capsys):
    _wire_print_mode(monkeypatch)
    code = await run_one_shot(_FakeAgent("streamed"), "hi")
    assert code == 0
    assert capsys.readouterr().out.count("STREAMED-ANSWER") == 1


@pytest.mark.asyncio
async def test_one_shot_json_exit_codes(monkeypatch, capsys):
    _wire_print_mode(monkeypatch)
    assert await run_one_shot_json(_FakeAgent("error"), "hi") == 1
    capsys.readouterr()
    assert await run_one_shot_json(_FakeAgent("unstreamed"), "hi") == 0
    assert "UNSTREAMED-ANSWER" in capsys.readouterr().out
