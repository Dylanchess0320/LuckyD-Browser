"""Frozen PROJECT_DIR must resolve to the install root, not _internal/.

Regression (2026-12-09, 11.0 upgrade): backend exes moved into
_internal/, and config._project_dir() returned the exe's own folder —
so DATA_DIR silently shifted from <root>/data (the user's live
sessions/memory) to the bundled _internal/data snapshot and
/resume could no longer find the pre-upgrade session.
"""

from __future__ import annotations

import sys
from pathlib import Path

import config


def _frozen_exe(monkeypatch, exe_path: Path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe_path))


def test_frozen_root_exe_project_is_its_dir(monkeypatch, tmp_path):
    exe = tmp_path / "LuckyDBrowser.exe"
    _frozen_exe(monkeypatch, exe)
    assert config._project_dir() == tmp_path.resolve()


def test_frozen_internal_exe_project_is_install_root(monkeypatch, tmp_path):
    exe = tmp_path / "_internal" / "luckyd-cli.exe"
    _frozen_exe(monkeypatch, exe)
    assert config._project_dir() == tmp_path.resolve()


def test_source_project_is_repo_root(monkeypatch):
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert config._project_dir() == Path(config.__file__).parent.resolve()
