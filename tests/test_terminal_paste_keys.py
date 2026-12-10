"""Terminal copy/paste keys must not double-paste.

Regression (2026-12-09): Ctrl+Shift+V called pasteClipboard() (which
term.paste()s) but never preventDefault()ed the keydown, so Chromium
also fired its native paste event into xterm's textarea — every paste
landed twice. The paste branches now preventDefault + stopPropagation
and ignore key-repeat while held.
"""

from __future__ import annotations

from pathlib import Path

_SRC = (
    Path(__file__).resolve().parent.parent / "browser" / "browser_core" / "terminal_page.py"
).read_text(encoding="utf-8")

_PASTE_GUARD = "if (!ev.repeat) { ev.preventDefault(); ev.stopPropagation(); pasteClipboard(); }"


def test_ctrl_shift_v_paste_prevents_native_double_paste():
    assert _PASTE_GUARD in _SRC


def test_shift_insert_paste_prevents_native_double_paste():
    # Ctrl+Shift+V and Shift+Insert share the same guarded paste path.
    assert _SRC.count(_PASTE_GUARD) == 2


def test_copy_keys_prevent_default_too():
    assert "code === 'KeyC') { copySelection(); ev.preventDefault(); return false; }" in _SRC
