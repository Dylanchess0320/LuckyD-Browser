"""Packaging metadata and docs truth checks (no stale claims)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

if sys.version_info >= (3, 11):
    import tomllib
else:  # Python 3.10
    tomllib = None  # type: ignore[assignment]

_ROOT = Path(__file__).resolve().parent.parent


def _pyproject() -> dict:
    if tomllib is None:
        pytest.skip("tomllib requires Python 3.11+")
    return tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def test_console_scripts_and_root_modules_are_packaged():
    data = _pyproject()
    scripts = data["project"]["scripts"]
    assert scripts["lucky-code"] == "main:main"
    assert scripts["luckyd-code"] == "main:main"
    mods = data["tool"]["setuptools"]["py-modules"]
    for required in ("main", "agent", "config", "web_server", "ui"):
        assert required in mods
    for mod in mods:
        assert (_ROOT / f"{mod}.py").is_file(), mod


def test_docs_use_the_current_tool_count_and_no_stale_claims():
    readme = (_ROOT / "README.md").read_text(encoding="utf-8")
    browser_readme = (_ROOT / "browser" / "README.md").read_text(encoding="utf-8")
    assert "125 tools" in readme
    assert "122 tools" not in readme
    assert "98 tools" not in browser_readme
    assert "4,800+" not in readme


def test_no_grandfathered_mypy_modules_remain():
    data = _pyproject()
    overrides = data["tool"]["mypy"].get("overrides", [])
    assert not any(o.get("ignore_errors") for o in overrides)
