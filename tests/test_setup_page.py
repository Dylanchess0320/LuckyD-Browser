"""Guided first-run setup (10.9.x stability round): the /setup page + tile.

The onboarding MACHINERY existed (/onboarding/status, /onboarding/ollama-pull,
/keys, /chat/provider pinning) with no surface stitching it together — a new
user had no guided path. These tests pin:

  * the /setup page renders with the provider list + recommended model
  * the Control API routes it (nav path, so cookie auth applies, + _ROUTES)
  * the dashboard shows the Get Started tile ONLY for unconfigured profiles
    (the flavor-only homepage rule for configured users, Dylan 2026-10-22)
  * no secrets in the served HTML
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from types import SimpleNamespace

_REPO_ROOT = Path(__file__).resolve().parent.parent
_BROWSER_DIR = _REPO_ROOT / "browser"
if str(_BROWSER_DIR) not in sys.path:
    sys.path.append(str(_BROWSER_DIR))
if str(_REPO_ROOT) not in sys.path:
    sys.path.append(str(_REPO_ROOT))


def _fake_settings(**values):
    return SimpleNamespace(get=lambda key, default=None: values.get(key, default))


def _setup_html() -> str:
    from browser_core.setup_page import setup_html

    return setup_html(_fake_settings())


# ── the page itself ────────────────────────────────────────────────────


def test_setup_page_shape() -> None:
    page = _setup_html()
    assert page.startswith("<!DOCTYPE html>")
    assert "Get started" in page
    # Provider dropdown is injected server-side as real JSON.
    m = re.search(r"PROVIDERS = (\[.*?\]);", page, re.S)
    assert m, "PROVIDERS json missing"
    ids = re.findall(r'"id": "([a-z0-9-]+)"', m.group(1))
    assert "deepseek" in ids and "openrouter" in ids and ids, ids[:5]
    # Recommended model is injected in both the button label and the JS.
    assert "llama3.2:3b" in page
    # No unresolved template markers survive into the served page.
    assert "__MODEL__" not in page and "__PROVIDERS__" not in page


def test_setup_page_wires_the_existing_api_only() -> None:
    """The page must reuse the existing routes, not invent new ones."""
    page = _setup_html()
    for route in ("/onboarding/status", "/onboarding/ollama-pull", "/keys", "/chat/provider"):
        assert route in page, route
    # One click ends with a pinned default provider, not just a saved file.
    assert "await api('/chat/provider', {provider})" in page


def test_setup_page_hides_keys_and_has_no_external_calls() -> None:
    page = _setup_html()
    # The key input never echoes into markup, and no external endpoint is
    # contacted by the page's own JS (the only outbound link is the manual
    # Ollama download anchor).
    assert 'type="password"' in page
    scripts = re.findall(r"<script>(.*?)</script>", page, re.S)
    assert scripts
    for js in scripts:
        assert not re.search(r"fetch\(\s*['\"]https?://", js)


# ── Control API wiring ──────────────────────────────────────────────────


def test_control_api_routes_setup_page() -> None:
    from browser_core import control_server

    routes = " ".join(route for route, _ in control_server._ROUTES)
    assert "GET  /setup" in routes
    # /setup must authenticate like the other nav pages (session cookie),
    # not like a bearer-token-only API endpoint.
    src = (_BROWSER_DIR / "browser_core" / "control_server.py").read_text(encoding="utf-8")
    nav = re.search(r"_NAV_PATHS = \((.*?)\)", src, re.S).group(1)
    assert '"/setup"' in nav


# ── dashboard tile: only for unconfigured profiles ──────────────────────


def test_dashboard_first_run_tile_is_gated() -> None:
    from browser_core.dashboard import dashboard_html

    page = dashboard_html(_fake_settings())
    assert "maybeFirstRunTile" in page
    start = page.index("function maybeFirstRunTile")
    end = page.index("addEventListener('submit'", start)
    js = page[start:end]
    # The tile renders only when onboarding reports NO working provider…
    assert "s.ready === false" in js
    # …links to the guided page (same-origin, cookie-authenticated)…
    assert "a.href = '/setup'" in js
    # …and a failed status fetch renders nothing (catch swallows).
    assert ".catch(() => {})" in js
    # The STATIC app list must not contain the tile — configured users
    # never see it, and unconfigured users get it from the fetch only.
    apps = re.search(r"const APPS = \[(.*?)\];", page, re.S).group(1)
    assert "Get Started" not in apps and "/setup" not in apps


def test_dashboard_tile_never_leaks_a_provider_choice() -> None:
    """The tile text is fixed; the gating data stays in the fetch payload."""
    from browser_core.dashboard import dashboard_html

    page = dashboard_html(_fake_settings())
    assert "textContent = 'Get Started'" in page
