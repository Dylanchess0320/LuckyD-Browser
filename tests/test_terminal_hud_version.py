"""The in-browser terminal HUD advertises the shipped LuckyD Code version."""

from __future__ import annotations

import importlib


def test_terminal_hud_shows_current_version(monkeypatch) -> None:
    monkeypatch.delenv("LUCKYD_AGENT_VERSION", raising=False)
    from browser.browser_core import terminal_page

    page_module = importlib.reload(terminal_page)
    try:
        assert page_module._APP_VERSION == "10.9.8"
        page = page_module.terminal_html(None, shell="agent")
        assert "Agent 1 (v10.9.8)" in page
        assert "Agent 2 (v10.9.8)" in page
    finally:
        # Restore the module for every test that imports it afterwards.
        importlib.reload(page_module)
