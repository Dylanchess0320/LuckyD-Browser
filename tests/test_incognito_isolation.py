"""Incognito must not leak into any process-wide persisted state.

History, download history and site-permission decisions are all stored in
objects shared with normal windows. Qt-level construction needs a display,
so the wiring is asserted at source level (suite convention) while the
permission/download stores are exercised directly elsewhere.
"""

from __future__ import annotations

import re
from pathlib import Path

_BROWSER_DIR = Path(__file__).resolve().parent.parent / "browser"


def _src(rel: str) -> str:
    return (_BROWSER_DIR / rel).read_text(encoding="utf-8")


def _function_segment(src: str, name: str) -> str:
    match = re.search(rf"^(\s*)def {re.escape(name)}\(", src, re.M)
    assert match, f"function {name} not found"
    indent = len(match.group(1))
    end = len(src)
    for nxt in re.finditer(r"^(\s*)(?:def |class )", src[match.end() :], re.M):
        if len(nxt.group(1)) <= indent:
            end = match.end() + nxt.start()
            break
    return src[match.start() : end]


def test_incognito_download_dock_gets_no_persistent_storage() -> None:
    segment = _function_segment(_src("browser_ui/main_window.py"), "_build_docks")
    assert "storage=None if self.incognito else self._app.storage" in segment


def test_incognito_navigation_never_records_history() -> None:
    segment = _function_segment(_src("browser_ui/main_window.py"), "on_load_finished")
    guarded = re.search(
        r"if not self\.incognito:\s*\n\s*self\.storage\.add_visit\(",
        segment,
    )
    assert guarded, "add_visit must be behind `if not self.incognito`"


def test_incognito_permission_choice_never_mutates_shared_store() -> None:
    segment = _function_segment(_src("browser_ui/main_window.py"), "handle_feature_permission")
    assert "persist = not self.incognito" in segment
    assert "and persist" in segment
    # Even persist=False mutates the shared in-memory store; it must be
    # skipped entirely, not merely left unsaved.
    assert "store.set(host, key, ALLOW if ok else DENY, persist=persist)" not in segment


def test_clear_cookies_reseeds_loopback_session_cookies() -> None:
    segment = _function_segment(_src("browser_ui/dialogs.py"), "_clear_cookies")
    assert "install_local_auth_cookies" in segment
    assert "deleteAllCookies" in segment
