"""Terminal-width-aware approval prompt rendering.

Extracted from ``main.py`` (pure stdlib: ``shutil`` + ``textwrap``) so the
REPL entry point stays lean and the rendering is unit-testable without
importing the whole CLI. ``main._render_approval_box`` is re-exported for
back-compat with existing callers/tests.
"""

from __future__ import annotations

import shutil
import textwrap


def render_approval_box(tool_name: str, preview: str, width: int | None = None) -> str:
    """Render the approval prompt as a terminal-width-aware box.

    The old fixed 57-char box wrapped mid-padding on narrow terminals
    (e.g. the in-browser PTY), garbling the border. The box now sizes to
    the live terminal width (two-space indent included, capped at 64),
    and both the header line and every body line are wrapped to fit, so
    no emitted line ever exceeds the terminal width.
    """
    if width is None:
        try:
            cols = shutil.get_terminal_size((80, 24)).columns
        except Exception:
            cols = 80
    else:
        cols = int(width)
    box = max(28, min(max(cols - 2, 28), 64))
    inner = box - 4  # "| " prefix and " |" suffix

    def _row(text: str) -> str:
        return "  | " + text.ljust(inner) + " |"

    clean_preview = " ".join(str(preview or tool_name).split())[:200]
    header = textwrap.fill(
        f"[APPROVAL] {tool_name}: {clean_preview}",
        width=box,
        subsequent_indent="  ",
        break_long_words=True,
        break_on_hyphens=False,
    )
    lines = [""]
    lines.extend("  " + line for line in header.splitlines())
    lines.append("  " + "=" * box)
    body = [
        "This tool requires your permission to execute.",
        "",
        "Type:  y or yes   to Approve this call",
        "       n or no    to Deny this call",
        "       a          to Always Allow (auto-approve)",
    ]
    for text in body:
        if not text:
            lines.append(_row(""))
        else:
            lines.extend(_row(part) for part in textwrap.wrap(text, width=inner) or [""])
    lines.append("  " + "=" * box)
    return "\n".join(lines)
