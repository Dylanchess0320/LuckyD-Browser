"""Phase-4 extraction tests: web_auth token persistence (from web_server.py)."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import web_auth


def test_token_persists_across_calls(tmp_path):
    path = tmp_path / "hq_token"
    first = web_auth.load_or_create_token(path)
    second = web_auth.load_or_create_token(path)
    assert first and first == second
    assert path.read_text(encoding="utf-8").strip() == first


def test_token_file_mode_is_0600(tmp_path):
    path = tmp_path / "hq_token"
    web_auth.load_or_create_token(path)
    if os.name != "nt":  # Windows has no POSIX mode bits
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_existing_token_returned_verbatim(tmp_path):
    path = tmp_path / "hq_token"
    path.write_text("  preset-token-123\n", encoding="utf-8")
    assert web_auth.load_or_create_token(path) == "preset-token-123"


def test_unpersistable_path_falls_back_to_ephemeral_token(tmp_path):
    # Parent path is a regular file -> mkdir/open fails with OSError;
    # the fallback is a fresh per-run token, never an exception and
    # never an empty/unauthenticated state.
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    path = blocker / "hq_token"
    token = web_auth.load_or_create_token(path)
    assert token and len(token) >= 32


def test_token_path_location():
    assert web_auth.token_path(Path("/proj")) == Path("/proj/.luckyd-code/hq_token")
    assert web_auth.HQ_COOKIE == "luckyd_hq"


def test_web_server_wrapper_delegates():
    import web_server

    assert web_auth.token_path(web_server.PROJECT_DIR) == web_server._TOKEN_PATH
    assert web_server._TOKEN  # a live token was loaded at import, never empty
    assert web_server._load_or_create_token() == web_server._TOKEN
