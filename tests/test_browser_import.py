"""Tests for one-click import from Chrome/Edge/Brave (browser_core.importer).

All fixtures are SYNTHETIC Chromium profiles built in tmp_path — Dylan's
real browser profiles are never read. Password decryption tests use values
encrypted with the same scheme Chromium uses (AES-256-GCM ``v10`` with a
DPAPI-protected key, or DPAPI directly); DPAPI only exists on Windows, so
those tests are skipped elsewhere.
"""

from __future__ import annotations

import base64
import json
import sqlite3
import sys
import time
from pathlib import Path

import pytest

from browser.browser_core import importer
from browser.browser_core.importer import (
    chromium_time_to_unix,
    detect_browsers,
    import_bookmarks,
    import_from_browser,
    import_history,
    import_passwords,
)
from browser.browser_core.storage import Storage

WIN32 = sys.platform == "win32"

#: Chromium timestamp for 2026-01-02 03:04:05 UTC (microseconds since 1601).
CHROMIUM_TS = int((1767236645 + importer.CHROMIUM_EPOCH_OFFSET) * 1_000_000)

BOOKMARKS_JSON = {
    "roots": {
        "bookmark_bar": {
            "type": "folder",
            "name": "Bookmarks bar",
            "children": [
                {
                    "type": "url",
                    "name": "Example",
                    "url": "https://example.com/",
                },
                {
                    "type": "folder",
                    "name": "News",
                    "children": [
                        {
                            "type": "url",
                            "name": "News Site",
                            "url": "https://news.example.com/",
                        },
                        {
                            "type": "url",
                            "name": "Internal Page",
                            "url": "chrome://settings/",
                        },
                    ],
                },
            ],
        },
        "other": {
            "type": "folder",
            "name": "Other bookmarks",
            "children": [
                {
                    "type": "url",
                    "name": "Other Site",
                    "url": "https://other.example.com/",
                },
            ],
        },
        "synced": {"type": "folder", "name": "Mobile bookmarks", "children": []},
    }
}


def make_profile(tmp_path: Path, browser: str = "Chrome") -> Path:
    """Build a synthetic Chromium ``Default`` profile dir; return its path."""
    vendor = {"Chrome": "Google/Chrome", "Edge": "Microsoft/Edge"}.get(
        browser, "BraveSoftware/Brave-Browser"
    )
    profile = tmp_path / "Local" / vendor / "User Data" / "Default"
    profile.mkdir(parents=True)
    return profile


def write_bookmarks(profile: Path) -> None:
    (profile / "Bookmarks").write_text(json.dumps(BOOKMARKS_JSON), encoding="utf-8")


def write_history(profile: Path) -> None:
    conn = sqlite3.connect(str(profile / "History"))
    conn.execute("CREATE TABLE urls (url TEXT, title TEXT, last_visit_time INTEGER)")
    conn.executemany(
        "INSERT INTO urls VALUES (?, ?, ?)",
        [
            ("https://example.com/", "Example", CHROMIUM_TS),
            ("https://news.example.com/", "News Site", CHROMIUM_TS - 86_400_000_000),
            ("chrome://settings/", "Settings", CHROMIUM_TS),
        ],
    )
    conn.commit()
    conn.close()


def write_login_data(profile: Path, rows) -> None:
    conn = sqlite3.connect(str(profile / "Login Data"))
    conn.execute("CREATE TABLE logins (origin_url TEXT, username_value TEXT, password_value BLOB)")
    conn.executemany("INSERT INTO logins VALUES (?, ?, ?)", rows)
    conn.commit()
    conn.close()


def write_local_state(profile: Path, key: bytes) -> None:
    from browser.browser_core.storage import dpapi_encrypt

    encrypted = b"DPAPI" + dpapi_encrypt(key)
    state = {"os_crypt": {"encrypted_key": base64.b64encode(encrypted).decode()}}
    (profile.parent / "Local State").write_text(json.dumps(state), encoding="utf-8")


def v10_blob(key: bytes, plaintext: str) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = b"123456789012"
    return b"v10" + nonce + AESGCM(key).encrypt(nonce, plaintext.encode(), None)


# ── detection ────────────────────────────────────────────────────────────


def test_detect_browsers_finds_present_profiles(tmp_path: Path) -> None:
    make_profile(tmp_path, "Chrome")
    make_profile(tmp_path, "Brave")
    found = detect_browsers(tmp_path / "Local")
    assert [b["name"] for b in found] == ["Chrome", "Brave"]
    assert found[0]["profile_path"].name == "Default"


def test_detect_browsers_handles_missing_dirs_gracefully(tmp_path: Path) -> None:
    assert detect_browsers(tmp_path / "NoSuchDir") == []
    assert isinstance(detect_browsers(None), list)


def test_chromium_time_to_unix() -> None:
    assert chromium_time_to_unix(CHROMIUM_TS) == pytest.approx(1767236645.0)
    assert chromium_time_to_unix(0) is None
    assert chromium_time_to_unix(None) is None


# ── bookmarks ────────────────────────────────────────────────────────────


def test_import_bookmarks_flattens_folders(tmp_path: Path) -> None:
    profile = make_profile(tmp_path)
    write_bookmarks(profile)
    storage = Storage(tmp_path / "browser.db")
    assert import_bookmarks(profile, storage) == 3
    by_url = {url: (title, folder) for url, title, folder, _ in storage.bookmarks()}
    assert by_url["https://example.com/"] == ("Example", "Bookmarks bar")
    assert by_url["https://news.example.com/"] == ("News Site", "Bookmarks bar/News")
    assert by_url["https://other.example.com/"] == ("Other Site", "Other bookmarks")
    # chrome:// URLs are skipped.
    assert "chrome://settings/" not in by_url


def test_import_bookmarks_missing_file_returns_zero(tmp_path: Path) -> None:
    profile = make_profile(tmp_path)
    assert import_bookmarks(profile, Storage(tmp_path / "browser.db")) == 0


# ── history ──────────────────────────────────────────────────────────────


def test_add_visit_keeps_explicit_visit_time(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "browser.db")
    storage.add_visit("https://example.com/", "Example", visit_time=1234567890.0)
    assert storage.recent()[0][2] == 1234567890.0
    storage.add_visit("https://example.com/now", "Now")
    assert storage.recent()[0][2] == pytest.approx(time.time(), abs=5)


def test_import_history_keeps_real_dates(tmp_path: Path) -> None:
    profile = make_profile(tmp_path)
    write_history(profile)
    storage = Storage(tmp_path / "browser.db")
    assert import_history(profile, storage) == 2
    by_url = {url: (title, visit) for url, title, visit in storage.recent()}
    assert by_url["https://example.com/"][1] == pytest.approx(1767236645.0)
    assert by_url["https://news.example.com/"][1] == pytest.approx(1767236645.0 - 86400)
    assert "chrome://settings/" not in by_url


def test_import_history_includes_uncheckpointed_wal_rows(tmp_path: Path) -> None:
    """A plain main-file copy silently misses rows still in the write-ahead log."""
    profile = make_profile(tmp_path)
    conn = sqlite3.connect(str(profile / "History"))
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute("CREATE TABLE urls (url TEXT, title TEXT, last_visit_time INTEGER)")
        conn.execute(
            "INSERT INTO urls VALUES (?, ?, ?)",
            ("https://wal.example/", "Only In WAL", CHROMIUM_TS),
        )
        conn.commit()
        assert (profile / "History-wal").is_file()
        # The source stays open, exactly like a running browser.
        storage = Storage(tmp_path / "browser.db")
        assert import_history(profile, storage) == 1
        assert storage.recent()[0][:2] == ("https://wal.example/", "Only In WAL")
    finally:
        conn.close()


def test_import_history_missing_file_returns_zero(tmp_path: Path) -> None:
    profile = make_profile(tmp_path)
    assert import_history(profile, Storage(tmp_path / "browser.db")) == 0


# ── passwords ────────────────────────────────────────────────────────────


@pytest.mark.skipif(not WIN32, reason="DPAPI is Windows-only")
def test_login_round_trip_dpapi(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "browser.db")
    assert storage.list_logins() == []
    storage.add_login("https://example.com/", "dylan", "s3cret-password")
    assert storage.list_logins()[0][:3] == (
        "https://example.com/",
        "dylan",
        "s3cret-password",
    )
    # Passwords are encrypted at rest, not stored in cleartext.
    raw = (tmp_path / "browser.db").read_bytes()
    assert b"s3cret-password" not in raw


@pytest.mark.skipif(not WIN32, reason="DPAPI is Windows-only")
def test_import_passwords_v10_and_dpapi(tmp_path: Path) -> None:
    profile = make_profile(tmp_path)
    key = b"k" * 32
    write_local_state(profile, key)
    from browser.browser_core.storage import dpapi_encrypt

    write_login_data(
        profile,
        [
            ("https://example.com/", "dylan", v10_blob(key, "v10-password")),
            ("https://other.example.com/", "dylan", dpapi_encrypt(b"dpapi-password")),
        ],
    )
    storage = Storage(tmp_path / "browser.db")
    result = import_passwords(profile, storage)
    assert result == {"imported": 2, "skipped": 0, "reason": None}
    by_origin = {url: pw for url, _user, pw, _ in storage.list_logins()}
    assert by_origin["https://example.com/"] == "v10-password"
    assert by_origin["https://other.example.com/"] == "dpapi-password"


@pytest.mark.skipif(not WIN32, reason="DPAPI is Windows-only")
def test_import_passwords_undecryptable_are_skipped(tmp_path: Path) -> None:
    profile = make_profile(tmp_path)
    write_local_state(profile, b"k" * 32)
    write_login_data(profile, [("https://example.com/", "dylan", b"v10garbage")])
    storage = Storage(tmp_path / "browser.db")
    result = import_passwords(profile, storage)
    assert result["imported"] == 0
    assert result["skipped"] == 1
    assert result["reason"]
    assert storage.list_logins() == []


@pytest.mark.skipif(WIN32, reason="Windows can decrypt; this is the fallback path")
def test_import_passwords_skipped_off_windows(tmp_path: Path) -> None:
    profile = make_profile(tmp_path)
    write_login_data(profile, [("https://example.com/", "dylan", b"v10garbage")])
    storage = Storage(tmp_path / "browser.db")
    result = import_passwords(profile, storage)
    assert result["imported"] == 0
    assert result["skipped"] == 1
    assert result["reason"]


def test_import_passwords_missing_file(tmp_path: Path) -> None:
    profile = make_profile(tmp_path)
    result = import_passwords(profile, Storage(tmp_path / "browser.db"))
    assert result == {"imported": 0, "skipped": 0, "reason": None}


# ── end to end ───────────────────────────────────────────────────────────


def test_import_from_browser_end_to_end(tmp_path: Path) -> None:
    profile = make_profile(tmp_path)
    write_bookmarks(profile)
    write_history(profile)
    # One login row with an undecryptable blob: skipped cleanly on every
    # platform (on Windows it fails to decrypt; elsewhere DPAPI is absent).
    write_login_data(profile, [("https://example.com/", "dylan", b"not-a-real-blob")])
    storage = Storage(tmp_path / "browser.db")
    result = import_from_browser(profile, storage)
    assert result["browser"] == "Chrome"
    assert result["bookmarks"] == 3
    assert result["history"] == 2
    assert result["passwords"] == 0
    assert result["skipped_passwords"] == 1
    assert result["password_note"]


def test_import_from_browser_unknown_name_raises(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "browser.db")
    with pytest.raises(FileNotFoundError):
        import_from_browser("NoSuchBrowser", storage)
