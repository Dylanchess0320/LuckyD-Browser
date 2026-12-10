"""Frozen builds must prefer _internal backend exes over stale root ones.

Regression (2026-12-09): upgrading to 11.0 left pre-_internal-layout
luckyd-cli.exe/luckyd-code.exe at the install root; root-first
resolution made the new browser silently spawn the OLD backends while
the shipped 11.0 builds sat unused in _internal/.
"""

from __future__ import annotations

from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent


def test_terminal_prefers_internal_cli_in_frozen_branch():
    src = (_ROOT / "browser" / "browser_core" / "terminal_server.py").read_text(encoding="utf-8")
    frozen = src[src.index('if getattr(sys, "frozen", False):') :]
    assert frozen.index('_internal" / "luckyd-cli.exe"') < frozen.index(
        'base_dir / "luckyd-cli.exe"'
    )


def test_harness_prefers_internal_backend_in_frozen_branch():
    src = (_ROOT / "browser" / "browser_core" / "harness_bridge.py").read_text(encoding="utf-8")
    assert src.index('_internal" / "luckyd-code.exe"') < src.index('base_dir / "luckyd-code.exe"')


def test_installer_deletes_stale_root_backends_on_upgrade():
    iss = (_ROOT / "browser" / "installer" / "LuckyDBrowser.iss").read_text(encoding="utf-8")
    assert 'Type: files; Name: "{app}\\luckyd-cli.exe"' in iss
    assert 'Type: files; Name: "{app}\\luckyd-code.exe"' in iss
