"""The in-browser terminal HUD advertises the shipped LuckyD Code version."""

from __future__ import annotations

import importlib


def test_terminal_hud_shows_current_version(monkeypatch) -> None:
    monkeypatch.delenv("LUCKYD_AGENT_VERSION", raising=False)
    import browser
    from browser.browser_core import terminal_page

    page_module = importlib.reload(terminal_page)
    try:
        assert browser.__version__ == page_module._APP_VERSION
        page = page_module.terminal_html(None, shell="agent")
        assert f"Agent 1 (v{browser.__version__})" in page
        assert f"Agent 2 (v{browser.__version__})" in page
    finally:
        # Restore the module for every test that imports it afterwards.
        importlib.reload(page_module)
