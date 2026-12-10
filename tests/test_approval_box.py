"""Approval prompt box: terminal-width-aware rendering (main._render_approval_box).

Regression coverage for the fixed-width ASCII box garbling on narrow
terminals (e.g. the in-browser PTY in screenshots): no emitted line may
exceed the terminal width, long previews wrap instead of overflowing,
and the approve/deny/always-allow instructions always survive wrapping.
"""

from __future__ import annotations

import main


def _lines(tool="Write", preview="x.py", width=80):
    return main._render_approval_box(tool, preview, width=width).splitlines()


def test_no_line_exceeds_terminal_width_at_common_widths():
    for width in (40, 60, 80, 120):
        for line in _lines(width=width):
            assert len(line) <= width, (width, line)


def test_box_borders_are_aligned():
    lines = [ln for ln in _lines(width=80) if ln.strip().startswith(("|", "="))]
    widths = {len(ln) for ln in lines}
    assert len(widths) == 1, widths


def test_long_preview_wraps_and_is_preserved():
    preview = "git push origin " + "a-very-long-branch-name-" * 4
    box = main._render_approval_box("Bash", preview, width=50)
    for line in box.splitlines():
        assert len(line) <= 50
    # Wrapping may split a long token across lines, but no characters
    # are lost: the whitespace-free box still contains every token.
    flat = "".join(box.split())
    assert "[APPROVAL]Bash:" in flat
    for token in preview.split():
        assert token in flat


def test_instructions_survive_narrow_terminal():
    flat = " ".join(main._render_approval_box("Write", "f", width=40).split())
    assert "y or yes" in flat
    assert "n or no" in flat
    assert "Always Allow" in flat
    assert "requires your permission" in flat


def test_empty_preview_falls_back_to_tool_name():
    box = main._render_approval_box("Bash", "", width=80)
    assert "[APPROVAL] Bash: Bash" in box


def test_newlines_in_preview_are_collapsed():
    box = main._render_approval_box("Bash", "line1\nline2\r\nline3", width=80)
    assert "line1 line2 line3" in " ".join(box.split())
