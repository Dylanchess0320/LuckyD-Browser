"""SQLite-backed browsing history and bookmarks storage.

Saved passwords are encrypted at rest with the platform credential
backend: Windows DPAPI (unchanged wire format, so existing profiles keep
working) or — off Windows — AES-256-GCM under a random data key held in
the OS keyring (SecretService on Linux, Keychain on macOS) via the
``keyring`` package. If no OS keyring is reachable the failures are clean
``RuntimeError``\\ s surfaced to the UI; passwords are NEVER stored in
plaintext or under an invented fallback key.
"""

from __future__ import annotations

import base64
import contextlib
import os
import secrets
import sqlite3
import sys
import time
from html.parser import HTMLParser
from pathlib import Path

if getattr(sys, "frozen", False):
    # Packaged build: per-user data dir (writable even under Program Files,
    # survives reinstalls — same model as Chrome/VS Code).
    DATA_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "LuckyDBrowser"
else:
    DATA_DIR = Path(__file__).resolve().parent.parent / "data"
DB_PATH = DATA_DIR / "browser.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    visit_time REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_history_time ON history(visit_time DESC);
CREATE INDEX IF NOT EXISTS idx_history_url ON history(url);

CREATE TABLE IF NOT EXISTS bookmarks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL DEFAULT '',
    folder TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS downloads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT NOT NULL DEFAULT '',
    filename TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT '',
    finished_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_downloads_time ON downloads(finished_at DESC);

CREATE TABLE IF NOT EXISTS logins (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    origin_url TEXT NOT NULL,
    username TEXT NOT NULL DEFAULT '',
    password_encrypted BLOB NOT NULL,
    created REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_logins_origin ON logins(origin_url);
"""


class _BookmarkHTMLParser(HTMLParser):
    """Parses the Netscape bookmark format used by Chrome/Edge/Firefox exports."""

    def __init__(self):
        super().__init__()
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            self._href = dict(attrs).get("href")
            self._text = []

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag.lower() == "a" and self._href:
            self.links.append((self._href, "".join(self._text).strip()))
            self._href = None


class Storage:
    def __init__(self, db_path: Path = DB_PATH):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = Path(db_path)
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        # WAL + NORMAL sync: history is written on every page load from the
        # GUI thread. The default rollback journal + FULL sync fsyncs per
        # commit, which stalls navigation on slow/AV-scanned disks. WAL
        # keeps durability for committed rows without the per-write fsync.
        with contextlib.suppress(Exception):
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    # ── history ──────────────────────────────────────────────────────

    def add_visit(self, url: str, title: str, visit_time: float | None = None) -> None:
        self._conn.execute(
            "INSERT INTO history (url, title, visit_time) VALUES (?, ?, ?)",
            (url, title or "", time.time() if visit_time is None else visit_time),
        )
        self._conn.commit()

    def recent(self, limit: int = 500) -> list[tuple[str, str, float]]:
        # id breaks visit_time ties: without the WAL-era fsync, back-to-back
        # visits can share a timestamp on Windows' coarse clock.
        cur = self._conn.execute(
            "SELECT url, title, visit_time FROM history ORDER BY visit_time DESC, id DESC LIMIT ?",
            (limit,),
        )
        return cur.fetchall()

    def search_history(self, query: str, limit: int = 500) -> list[tuple[str, str, float]]:
        """Find visits whose URL or title contains ``query`` (literal text).

        The query is USER DATA, not a pattern: ``%`` and ``_`` must match
        themselves. Unescaped, a search for ``50%`` or ``best_games``
        turns into SQL wildcards and silently returns unrelated rows
        (``50<anything>``, ``best?games``), so the metacharacters are
        escaped with an explicit ESCAPE clause.
        """
        esc = str(query or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like = f"%{esc}%"
        cur = self._conn.execute(
            "SELECT url, title, visit_time FROM history "
            "WHERE (url LIKE ? ESCAPE '\\' OR title LIKE ? ESCAPE '\\') "
            "ORDER BY visit_time DESC, id DESC LIMIT ?",
            (like, like, limit),
        )
        return cur.fetchall()

    def clear_history(self) -> None:
        self._conn.execute("DELETE FROM history")
        self._conn.commit()

    def delete_history_entry(self, url: str) -> None:
        """Delete a single history entry by URL."""
        self._conn.execute("DELETE FROM history WHERE url = ?", (url,))
        self._conn.commit()

    # ── bookmarks ────────────────────────────────────────────────────

    def add_bookmark(self, url: str, title: str, folder: str = "") -> None:
        """Add or update one bookmark, keeping the original creation time.

        Re-adding an existing URL (re-star, re-import from Chrome/HTML)
        updates title/folder only: bookmarks() sorts by ``created`` DESC and
        the bookmark bar renders the first 25, so an INSERT OR REPLACE that
        stamped ``created = now`` silently rewrote the saved date and
        scrambled the user's ordering on every re-import.
        """
        self._conn.execute(
            "INSERT INTO bookmarks (url, title, folder, created) VALUES (?, ?, ?, ?)"
            " ON CONFLICT(url) DO UPDATE SET"
            " title=excluded.title, folder=excluded.folder",
            (url, title or "", folder, time.time()),
        )
        self._conn.commit()

    def remove_bookmark(self, url: str) -> None:
        self._conn.execute("DELETE FROM bookmarks WHERE url = ?", (url,))
        self._conn.commit()

    def is_bookmarked(self, url: str) -> bool:
        cur = self._conn.execute("SELECT 1 FROM bookmarks WHERE url = ?", (url,))
        return cur.fetchone() is not None

    def bookmarks(self) -> list[tuple[str, str, str, float]]:
        # id breaks created ties: a bulk import (Chrome JSON, HTML) adds
        # many bookmarks back-to-back and Windows' coarse clock stamps
        # them with one shared created value — without the tie-breaker
        # SQLite's sort order for the tie is unspecified, so the bar
        # order (same contract as recent()/download_history()) silently
        # depends on the engine version.
        cur = self._conn.execute(
            "SELECT url, title, folder, created FROM bookmarks ORDER BY created DESC, id DESC"
        )
        return cur.fetchall()

    def import_from_html(self, path: str | Path) -> int:
        """Import a Chrome/Edge/Firefox bookmarks export. Returns count imported."""
        parser = _BookmarkHTMLParser()
        parser.feed(Path(path).read_text(encoding="utf-8", errors="ignore"))
        count = 0
        for href, title in parser.links:
            if href.startswith(("http://", "https://")):
                self.add_bookmark(href, title or href)
                count += 1
        return count

    # ── downloads ────────────────────────────────────────────────────

    def record_download(self, url: str, filename: str, state: str) -> None:
        """Persist one finished download (completed/cancelled/interrupted)."""
        self._conn.execute(
            "INSERT INTO downloads (url, filename, state, finished_at) VALUES (?, ?, ?, ?)",
            (url or "", filename or "", state or "", time.time()),
        )
        self._conn.commit()

    def download_history(self, limit: int = 100) -> list[tuple[str, str, str, float]]:
        # id breaks finished_at ties: record_download stamps time.time(),
        # and back-to-back finishes can share a timestamp on Windows'
        # coarse clock (same tie as recent() above) — without the
        # tie-breaker the restored "newest first" list renders an older
        # download above a newer one.
        cur = self._conn.execute(
            "SELECT url, filename, state, finished_at FROM downloads "
            "ORDER BY finished_at DESC, id DESC LIMIT ?",
            (limit,),
        )
        return cur.fetchall()

    def clear_download_history(self) -> None:
        self._conn.execute("DELETE FROM downloads")
        self._conn.commit()

    # ── logins ─────────────────────────────────────────────────────────
    # Saved logins imported from Chromium browsers (see importer.py).
    # Passwords are stored encrypted at rest with the platform credential
    # backend (Windows DPAPI / OS-keyring AES-GCM — see password_encrypt)
    # and decrypted only on read.

    def add_login(self, origin_url: str, username: str, password_plaintext: str) -> None:
        encrypted = password_encrypt(password_plaintext.encode("utf-8"))
        self._conn.execute(
            "INSERT INTO logins (origin_url, username, password_encrypted, created)"
            " VALUES (?, ?, ?, ?)",
            (origin_url or "", username or "", encrypted, time.time()),
        )
        self._conn.commit()

    def list_logins(self) -> list[tuple[str, str, str, float]]:
        """All saved logins as (origin_url, username, password, created).

        Rows whose password cannot be decrypted (e.g. DPAPI key changed,
        or a Windows DPAPI blob read on Linux) are skipped rather than
        raising.
        """
        cur = self._conn.execute(
            "SELECT origin_url, username, password_encrypted, created FROM logins "
            "ORDER BY origin_url, username"
        )
        rows = []
        for origin_url, username, blob, created in cur.fetchall():
            try:
                password = password_decrypt(bytes(blob)).decode("utf-8")
            except Exception:
                continue
            rows.append((origin_url, username, password, created))
        return rows


def dpapi_encrypt(data: bytes) -> bytes:
    """Encrypt bytes with Windows DPAPI (current-user scope).

    Raises RuntimeError off Windows and OSError when DPAPI itself fails.
    """
    if sys.platform != "win32":
        raise RuntimeError("DPAPI encryption is only available on Windows")
    import ctypes
    from ctypes import wintypes

    class _DataBlob(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_byte)),
        ]

    crypt32 = ctypes.windll.crypt32
    in_blob = _DataBlob(len(data), (ctypes.c_byte * len(data)).from_buffer_copy(data))
    out_blob = _DataBlob()
    if not crypt32.CryptProtectData(
        ctypes.byref(in_blob), None, None, None, None, 0, ctypes.byref(out_blob)
    ):
        raise OSError("CryptProtectData failed")
    try:
        return bytes(ctypes.string_at(out_blob.pbData, out_blob.cbData))
    finally:
        ctypes.windll.kernel32.LocalFree(out_blob.pbData)


def dpapi_decrypt(data: bytes) -> bytes:
    """Decrypt bytes previously encrypted with :func:`dpapi_encrypt`.

    Raises RuntimeError off Windows and OSError when DPAPI itself fails.
    """
    if sys.platform != "win32":
        raise RuntimeError("DPAPI decryption is only available on Windows")
    import ctypes
    from ctypes import wintypes

    class _DataBlob(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_byte)),
        ]

    crypt32 = ctypes.windll.crypt32
    in_blob = _DataBlob(len(data), (ctypes.c_byte * len(data)).from_buffer_copy(data))
    out_blob = _DataBlob()
    if not crypt32.CryptUnprotectData(
        ctypes.byref(in_blob), None, None, None, None, 0, ctypes.byref(out_blob)
    ):
        raise OSError("CryptUnprotectData failed")
    try:
        return bytes(ctypes.string_at(out_blob.pbData, out_blob.cbData))
    finally:
        ctypes.windll.kernel32.LocalFree(out_blob.pbData)


# ── Cross-platform credential encryption ──────────────────────────────────
# Windows keeps the raw DPAPI blob format above (existing profiles decrypt
# unchanged). Everywhere else, passwords are AES-256-GCM-encrypted under a
# random 32-byte data key stored in the OS keyring (SecretService/Keychain
# via `keyring`); blobs carry the _LOGIN_BLOB_PREFIX marker so decryption
# dispatches correctly even for a profile copied between Linux machines.

_LOGIN_BLOB_PREFIX = b"LK1:"
_KEYRING_SERVICE = "LuckyDBrowser"
_KEYRING_USERNAME = "login-encryption-key-v1"


class _CorruptKeyringEntryError(RuntimeError):
    """The stored keyring entry exists but is unusable — never overwrite it."""


def _keyring_data_key() -> bytes:
    """The AES data key from the OS keyring, created on first use.

    Raises RuntimeError (never returns a weak/invented key) when the
    `keyring` package is missing, no backend is reachable (e.g. headless
    Linux without SecretService), or the stored entry is corrupt — a
    corrupt entry is left untouched rather than overwritten, which would
    orphan every login encrypted under it. Backend exceptions of any type
    (including a bare RuntimeError from deep in keyring/dbus) are wrapped
    with context instead of leaking through unwrapped.
    """
    try:
        import keyring
    except ImportError as exc:
        raise RuntimeError(
            "OS keyring unavailable: the `keyring` package is not installed "
            "(install it with: pip install keyring)"
        ) from exc
    try:
        stored = keyring.get_password(_KEYRING_SERVICE, _KEYRING_USERNAME)
        if stored:
            try:
                raw = base64.b64decode(stored, validate=True)
            except Exception as exc:
                raise _CorruptKeyringEntryError(
                    "stored login-encryption key in the OS keyring is corrupt; "
                    "refusing to overwrite it (existing logins would be orphaned)"
                ) from exc
            if len(raw) != 32:
                raise _CorruptKeyringEntryError(
                    "stored login-encryption key in the OS keyring has the wrong "
                    "length; refusing to overwrite it (existing logins would be orphaned)"
                )
            return raw
        # First use: mint a key, store it, then re-read — if a concurrent
        # process won the race, its key (already used for its rows) wins.
        keyring.set_password(
            _KEYRING_SERVICE,
            _KEYRING_USERNAME,
            base64.b64encode(secrets.token_bytes(32)).decode("ascii"),
        )
        reread = keyring.get_password(_KEYRING_SERVICE, _KEYRING_USERNAME)
        if reread:
            raw = base64.b64decode(reread)
            if len(raw) == 32:
                return raw
    except _CorruptKeyringEntryError:
        raise
    except Exception as exc:
        raise RuntimeError(
            f"OS keyring unavailable ({exc}); unlock your SecretService/Keychain "
            "or log in to a desktop session to save passwords"
        ) from exc
    raise RuntimeError("OS keyring accepted no login-encryption key; cannot save passwords")


def credential_backend_status() -> dict:
    """Which backend protects saved passwords here (never raises)."""
    if sys.platform == "win32":
        return {
            "platform": sys.platform,
            "backend": "windows-dpapi",
            "detail": "Windows DPAPI, current-user scope",
        }
    try:
        import keyring

        backend_name = "unknown"
        get_keyring = getattr(keyring, "get_keyring", None)
        if callable(get_keyring):
            with contextlib.suppress(Exception):
                backend_name = type(get_keyring()).__name__
        return {
            "platform": sys.platform,
            "backend": "os-keyring",
            "detail": f"`keyring` package present (active backend: {backend_name})",
        }
    except Exception as exc:
        return {
            "platform": sys.platform,
            "backend": "unavailable",
            "detail": f"no OS keyring reachable: {exc}",
        }


def password_encrypt(data: bytes) -> bytes:
    """Encrypt a saved password with the platform credential backend."""
    if sys.platform == "win32":
        return dpapi_encrypt(data)
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError as exc:
        raise RuntimeError(
            "password encryption unavailable: the `cryptography` package is not installed"
        ) from exc
    nonce = secrets.token_bytes(12)
    ciphertext = AESGCM(_keyring_data_key()).encrypt(nonce, data, None)
    return _LOGIN_BLOB_PREFIX + nonce + ciphertext


def password_decrypt(data: bytes) -> bytes:
    """Decrypt a saved password (dispatches DPAPI vs keyring by blob)."""
    blob = bytes(data)
    if blob.startswith(_LOGIN_BLOB_PREFIX):
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        except ImportError as exc:
            raise RuntimeError(
                "password decryption unavailable: the `cryptography` package is not installed"
            ) from exc
        body = blob[len(_LOGIN_BLOB_PREFIX) :]
        if len(body) < 12:
            raise RuntimeError("corrupt encrypted login blob")
        try:
            return AESGCM(_keyring_data_key()).decrypt(body[:12], body[12:], None)
        except RuntimeError:
            raise
        except Exception as exc:
            raise RuntimeError(
                "saved login could not be decrypted (keyring key mismatch or corrupt data)"
            ) from exc
    if sys.platform == "win32":
        return dpapi_decrypt(blob)
    raise RuntimeError(
        "this login was encrypted with Windows DPAPI and cannot be decrypted "
        f"on {sys.platform}; re-save it on this machine"
    )
