"""Toast teardown hardening (stability round).

The 3.2s auto-dismiss ``QTimer.singleShot`` and the fade ``finished``
signal can fire after the main window/toast C++ objects are deleted
(app quit while a toast is showing). PySide6 then raises RuntimeError
inside a slot — an unhandled exception at the worst possible moment.
The guards must swallow it and drop the dead toast from the stack.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

_REPO_ROOT = Path(__file__).resolve().parent.parent
_BROWSER_DIR = _REPO_ROOT / "browser"
if str(_BROWSER_DIR) not in sys.path:
    sys.path.append(str(_BROWSER_DIR))
if str(_REPO_ROOT) not in sys.path:
    sys.path.append(str(_REPO_ROOT))

for _mod in (
    "PySide6",
    "PySide6.QtCore",
    "PySide6.QtGui",
    "PySide6.QtWidgets",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
):
    if _mod not in sys.modules:
        sys.modules[_mod] = MagicMock()

# toasts.py SUBCLASSES QWidget at import time — a MagicMock base cannot be
# subclassed cleanly, so give it a real no-op class like test_crash_ui's
# page stubs (never clobber a real QWidget another module already loaded).
_QTW = sys.modules["PySide6.QtWidgets"]
if not isinstance(getattr(_QTW, "QWidget", None), type):

    class _QWidgetStub:
        def __init__(self, *args, **kwargs):
            pass

    _QTW.QWidget = _QWidgetStub

from browser_ui.toasts import ToastManager


class _DeadToast:
    """Stand-in for a toast whose C++ object is already deleted."""

    class _Gone:
        def __getattribute__(self, name):
            raise RuntimeError("Internal C++ object already deleted")

    _opacity = _Gone()

    def __getattribute__(self, name):
        raise RuntimeError("Internal C++ object already deleted")


def _toasts(items):
    t = ToastManager.__new__(ToastManager)
    # Real ints: _layout() does window arithmetic that mocks can't satisfy.
    t._win = SimpleNamespace(width=lambda: 1280, height=lambda: 800)
    t._items = list(items)
    return t


def test_animate_out_swallows_dead_toast_and_unlists_it() -> None:
    dead = _DeadToast()
    t = _toasts([dead])
    t._animate_out(dead)  # must not raise
    assert dead not in t._items


def test_drop_swallows_dead_toast() -> None:
    dead = _DeadToast()
    t = _toasts([dead])
    t._drop(dead)  # must not raise
    assert dead not in t._items


def test_layout_unlists_dead_toasts_and_keeps_going() -> None:
    dead = _DeadToast()
    live = MagicMock()
    live.height.return_value = 40
    t = _toasts([dead, live])
    t._layout()  # must not raise
    assert dead not in t._items
    assert live in t._items
    live.move.assert_called_once()


def test_guards_present_in_source() -> None:
    """The animate-out timer path stays guarded even after refactors."""
    src = (_BROWSER_DIR / "browser_ui" / "toasts.py").read_text(encoding="utf-8")
    assert "except RuntimeError:" in src
    assert src.count("contextlib.suppress(RuntimeError)") >= 2
