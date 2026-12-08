"""One-click import of bookmarks, history and saved logins from Chromium browsers.

Reads the on-disk profiles of Chrome, Edge and Brave (all Chromium-based) and
copies their data into LuckyD Browser's own storage:

* Bookmarks — the profile's ``Bookmarks`` JSON file, folders flattened.
* History — the profile's ``History`` SQLite database, snapshotted through
  SQLite's backup API so recent rows still sitting in the ``-wal`` file are
  included. Chromium timestamps are microseconds since 1601-01-01.
* Saved logins — the profile's ``Login Data`` SQLite database. Values are
  AES-256-GCM (``v10`` prefix) with a key from the ``Local State`` file's
  ``os_crypt.encrypted_key`` (DPAPI-protected), or DPAPI-encrypted directly
  for older values. Imported passwords are re-encrypted at rest with DPAPI
  via :meth:`Storage.add_login`.

Password decryption is best-effort: if the key cannot be unlocked, or a
value cannot be decrypted, those logins are skipped and reported — the
import never crashes over passwords, and decrypted passwords are never
logged or printed.
"""

from __future__ import annotations

import base64
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

try:  # tests import as browser.browser_core.importer; the app as browser_core.*
    from browser.browser_core.storage import dpapi_decrypt
except ImportError:  # pragma: no cover - import-path fallback
    from browser_core.storage import dpapi_decrypt  # type: ignore[no-redef]

#: Seconds between the Chromium epoch (1601-01-01) and the Unix epoch.
CHROMIUM_EPOCH_OFFSET = 11644473600

#: (display name, profile root relative to %LOCALAPPDATA%).
BROWSERS: tuple[tuple[str, Path], ...] = (
    ("Chrome", Path("Google") / "Chrome" / "User Data"),
    ("Edge", Path("Microsoft") / "Edge" / "User Data"),
    ("Brave", Path("BraveSoftware") / "Brave-Browser" / "User Data"),
)

DEFAULT_PROFILE = "Default"


def detect_browsers(local_app_data: str | Path | None = None) -> list[dict]:
    """Return the installed Chromium browsers: ``[{name, profile_path}]``.

    Only browsers whose ``Default`` profile directory exists are listed.
    Missing profile directories are simply skipped — never an error.
    """
    base = Path(local_app_data or os.environ.get("LOCALAPPDATA", "") or "")
    if not base:
        return []
    found = []
    for name, relative in BROWSERS:
        profile = base / relative / DEFAULT_PROFILE
        try:
            if profile.is_dir():
                found.append({"name": name, "profile_path": profile})
        except OSError:
            continue
    return found


def chromium_time_to_unix(microseconds: int | float | None) -> float | None:
    """Convert a Chromium timestamp (microseconds since 1601) to Unix time."""
    if not microseconds:
        return None
    return float(microseconds) / 1_000_000 - CHROMIUM_EPOCH_OFFSET


def import_bookmarks(profile_path: str | Path, storage) -> int:
    """Import bookmarks from a Chromium profile's ``Bookmarks`` JSON file.

    Walks the roots tree, flattening folders (folder path joined with
    ``/``). Non-http(s) URLs are skipped. Returns the number imported.
    """
    path = Path(profile_path) / "Bookmarks"
    if not path.is_file():
        return 0
    data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    count = 0

    def walk(node, folder: str) -> None:
        nonlocal count
        if not isinstance(node, dict):
            return
        node_type = node.get("type")
        if node_type == "url":
            url = node.get("url") or ""
            if url.startswith(("http://", "https://")):
                storage.add_bookmark(url, node.get("name") or url, folder)
                count += 1
        elif node_type == "folder":
            name = node.get("name") or ""
            subfolder = f"{folder}/{name}" if folder and name else (name or folder)
            for child in node.get("children") or []:
                walk(child, subfolder)

    roots = data.get("roots") or {}
    for key in ("bookmark_bar", "other", "synced"):
        walk(roots.get(key), "")
    return count


def _snapshot_sqlite(src: Path, dest: Path) -> None:
    """Copy a live SQLite database, including rows committed to WAL.

    A plain file copy misses ``-wal`` content, so the newest history and
    login rows disappear. The source is opened read-only and snapshotted
    via SQLite's backup API, which applies the WAL without touching or
    checkpointing the browser's live database.
    """
    uri = f"{src.as_uri()}?mode=ro"
    source = sqlite3.connect(uri, uri=True)
    target = sqlite3.connect(str(dest))
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()


def import_history(profile_path: str | Path, storage) -> int:
    """Import history from a Chromium profile's ``History`` SQLite database.

    A read-only SQLite backup snapshot includes uncheckpointed WAL rows and
    never writes to the live file. Imported visits keep their original
    visit times. Non-http(s) URLs are skipped. Returns the number imported.
    """
    src = Path(profile_path) / "History"
    if not src.is_file():
        return 0
    try:
        with tempfile.TemporaryDirectory(prefix="luckyd-import-") as tmp:
            copy = Path(tmp) / "History"
            _snapshot_sqlite(src, copy)
            conn = sqlite3.connect(str(copy))
            try:
                rows = conn.execute(
                    "SELECT url, title, last_visit_time FROM urls ORDER BY last_visit_time"
                ).fetchall()
            finally:
                conn.close()
    except (OSError, sqlite3.Error):
        return 0
    count = 0
    for url, title, last_visit in rows:
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            continue
        storage.add_visit(url, title or "", visit_time=chromium_time_to_unix(last_visit))
        count += 1
    return count


def _chromium_key(profile_path: Path) -> bytes | None:
    """Unlock the profile's AES key from its ``Local State`` file.

    Returns None when there is no usable key (no Local State file, no
    ``os_crypt.encrypted_key``, or DPAPI decryption failed).
    """
    local_state = profile_path.parent / "Local State"
    try:
        data = json.loads(local_state.read_text(encoding="utf-8", errors="replace"))
        encoded = data["os_crypt"]["encrypted_key"]
        raw = base64.b64decode(encoded)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if raw.startswith(b"DPAPI"):
        raw = raw[5:]
    try:
        return dpapi_decrypt(raw)
    except Exception:
        return None


def _decrypt_login_value(blob: bytes, key: bytes | None) -> str:
    """Decrypt one ``logins.password_value`` blob to plaintext.

    ``v10`` values are AES-256-GCM (nonce = bytes 3..15, ciphertext+tag
    after the prefix); older values are DPAPI-encrypted directly.
    """
    if blob.startswith(b"v10"):
        if key is None:
            raise ValueError("v10 password but no encryption key available")
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        return AESGCM(key).decrypt(blob[3:15], blob[15:], None).decode("utf-8")
    return dpapi_decrypt(blob).decode("utf-8")


def import_passwords(profile_path: str | Path, storage) -> dict:
    """Import saved logins from a Chromium profile's ``Login Data`` database.

    Returns ``{imported, skipped, reason}``. Decryption is best-effort:
    when it is unavailable (not Windows, key cannot be unlocked, a value
    cannot be decrypted) the affected logins are skipped and the reason is
    reported — never raised. Decrypted passwords are never logged.
    """
    profile = Path(profile_path)
    src = profile / "Login Data"
    if not src.is_file():
        return {"imported": 0, "skipped": 0, "reason": None}
    try:
        with tempfile.TemporaryDirectory(prefix="luckyd-import-") as tmp:
            copy = Path(tmp) / "Login Data"
            _snapshot_sqlite(src, copy)
            conn = sqlite3.connect(str(copy))
            try:
                rows = conn.execute(
                    "SELECT origin_url, username_value, password_value FROM logins"
                ).fetchall()
            finally:
                conn.close()
    except (OSError, sqlite3.Error):
        return {
            "imported": 0,
            "skipped": 0,
            "reason": "Could not read the browser's Login Data file",
        }
    if not rows:
        return {"imported": 0, "skipped": 0, "reason": None}
    if sys.platform != "win32":
        return {
            "imported": 0,
            "skipped": len(rows),
            "reason": "Password decryption needs Windows (DPAPI)",
        }
    key = _chromium_key(profile)
    imported = 0
    skipped = 0
    for origin_url, username, blob in rows:
        try:
            plaintext = _decrypt_login_value(bytes(blob), key)
            storage.add_login(origin_url or "", username or "", plaintext)
            imported += 1
        except Exception:
            skipped += 1
    reason = None
    if skipped:
        reason = (
            "Some saved passwords could not be decrypted (they may use a different browser key)"
            if imported
            else "Saved passwords could not be decrypted "
            "(the browser's encryption key could not be unlocked)"
        )
    return {"imported": imported, "skipped": skipped, "reason": reason}


def _resolve_profile(name_or_path: str | Path) -> tuple[str, Path]:
    """Resolve a browser name (``Chrome``/``Edge``/``Brave``) or a profile path."""
    text = str(name_or_path)
    for browser in detect_browsers():
        if browser["name"].lower() == text.lower():
            return browser["name"], browser["profile_path"]
    path = Path(text)
    if path.is_dir():
        # .../<Browser>/User Data/Default -> use the browser folder's name.
        name = path.parents[1].name if len(path.parents) > 1 else "Browser"
        return name, path
    raise FileNotFoundError(f"No such browser or profile: {text}")


def import_from_browser(name_or_path: str | Path, storage) -> dict:
    """Import bookmarks, history and saved logins from one Chromium browser.

    ``name_or_path`` is a browser name (``Chrome``, ``Edge``, ``Brave``) or
    a path to a ``Default`` profile directory. Returns::

        {browser, bookmarks, history, passwords,
         skipped_passwords, password_note}
    """
    name, profile = _resolve_profile(name_or_path)
    result = {
        "browser": name,
        "bookmarks": 0,
        "history": 0,
        "passwords": 0,
        "skipped_passwords": 0,
        "password_note": None,
    }
    notes: list[str] = []
    try:
        result["bookmarks"] = import_bookmarks(profile, storage)
    except Exception as exc:  # import must not crash on bad data
        notes.append(f"bookmarks could not be imported ({exc})")
    try:
        result["history"] = import_history(profile, storage)
    except Exception as exc:  # import must not crash on bad data
        notes.append(f"history could not be imported ({exc})")
    try:
        passwords = import_passwords(profile, storage)
        result["passwords"] = passwords["imported"]
        result["skipped_passwords"] = passwords["skipped"]
        if passwords["reason"]:
            notes.append(passwords["reason"])
    except Exception as exc:  # import must not crash on bad data
        notes.append(f"passwords could not be imported ({exc})")
    result["password_note"] = "; ".join(notes) if notes else None
    return result
