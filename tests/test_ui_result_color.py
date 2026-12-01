"""Final answers render blue in the LuckyD Code terminal UI."""

from __future__ import annotations

import io
import sys

import ui as ui_mod


def _ansi_ui() -> ui_mod.TerminalUI:
    terminal = ui_mod.TerminalUI()
    terminal.rich = False
    terminal._console = None
    return terminal


def test_result_color_is_blue() -> None:
    assert ui_mod.BRAND["result"] == "#5B9DFF"
    # Prompts stay white; only completed results switch to blue.
    assert ui_mod.BRAND["answer"] == "#FFFFFF"


def test_streamed_result_uses_blue(monkeypatch) -> None:
    terminal = _ansi_ui()
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)

    terminal.start_streaming()
    terminal.stream_token("final result")
    terminal.end_streaming()

    rendered = out.getvalue()
    assert ui_mod.ANSI["bright_blue"] + "final result" in rendered
    assert ui_mod.ANSI["reset"] in rendered


def test_non_streamed_result_uses_blue(monkeypatch) -> None:
    terminal = _ansi_ui()
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)

    terminal.finish_response("**done**")

    rendered = out.getvalue()
    assert ui_mod.ANSI["bright_blue"] in rendered
    assert "done" in rendered
