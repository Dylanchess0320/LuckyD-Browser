"""Phase-1 cross-platform credential tests (storage.py + password_manager.py).

Off Windows, saved passwords must work via the OS keyring (SecretService /
Keychain through the `keyring` package) with AES-GCM at rest — and must fail
cleanly, never in plaintext, when no keyring is reachable. A fake `keyring`
module is injected into sys.modules (storage imports it lazily), so these
run headless; the real-backend round-trip still deserves a manual check on
a desktop with SecretService/Keychain unlocked.

Windows keeps the DPAPI path (covered by test_passwords.py /
test_browser_import.py on win32), so the keyring-specific cases skip there.
"""

from __future__ import annotations

import json
import sqlite3
import sys
import types
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
_BROWSER_DIR = _REPO_ROOT / "browser"
for _p in (_BROWSER_DIR, _REPO_ROOT):
    if str(_p) not in sys.path:
        sys.path.append(str(_p))

pytest.importorskip("cryptography")

WIN32 = sys.platform == "win32"
needs_keyring_path = pytest.mark.skipif(WIN32, reason="Windows uses the DPAPI backend")

from browser.browser_core.password_manager import PasswordManager
from browser.browser_core.storage import (
    _LOGIN_BLOB_PREFIX,
    Storage,
    credential_backend_status,
    password_decrypt,
    password_encrypt,
)


class _FakeKeyring(types.ModuleType):
    """Minimal in-memory stand-in for the `keyring` package."""

    def __init__(self):
        super().__init__("keyring")
        self.store: dict[tuple[str, str], str] = {}
        self.set_calls = 0

    def get_password(self, service, username):
        return self.store.get((service, username))

    def set_password(self, service, username, password):
        self.set_calls += 1
        self.store[(service, username)] = password


@pytest.fixture()
def fake_keyring(monkeypatch):
    fake = _FakeKeyring()
    monkeypatch.setitem(sys.modules, "keyring", fake)
    return fake


@pytest.fixture()
def storage(tmp_path):
    return Storage(tmp_path / "browser.db")


@pytest.fixture()
def manager(storage):
    return PasswordManager(storage)


# ── round-trip through the keyring backend ───────────────────────────────


@needs_keyring_path
def test_storage_roundtrip_via_keyring(storage, fake_keyring, tmp_path):
    storage.add_login("https://example.com/", "alice", "s3cret-password")
    assert storage.list_logins()[0][:3] == (
        "https://example.com/",
        "alice",
        "s3cret-password",
    )
    # Encrypted at rest: no plaintext anywhere in the db file, blob marked.
    raw = (tmp_path / "browser.db").read_bytes()
    assert b"s3cret-password" not in raw
    conn = sqlite3.connect(str(tmp_path / "browser.db"))
    blob = conn.execute("SELECT password_encrypted FROM logins").fetchone()[0]
    conn.close()
    assert bytes(blob).startswith(_LOGIN_BLOB_PREFIX)
    # The data key was minted once and persisted in the (fake) keyring.
    assert fake_keyring.set_calls == 1
    assert password_decrypt(password_encrypt(b"abc")) == b"abc"


@needs_keyring_path
def test_password_manager_crud_and_masked_listing(manager, fake_keyring):
    assert manager.add("https://example.com/login", "alice", "hunter2")["state"] == "ok"
    entries = manager.list_entries()
    assert len(entries) == 1
    assert "password" not in entries[0]
    assert "hunter2" not in json.dumps(entries)  # masked listing invariant

    found = manager.find_for_url("https://example.com/signin?next=/")
    assert [f["password"] for f in found] == ["hunter2"]
    # Exact-host matching: no subdomain guessing.
    assert manager.find_for_url("https://sub.example.com/") == []

    upd = manager.update("https://example.com/login", "alice", new_password="new-passphrase")
    assert upd["state"] == "ok"
    assert manager.find_for_url("https://example.com/")[0]["password"] == "new-passphrase"
    assert "new-passphrase" not in json.dumps(manager.list_entries())

    assert manager.delete("https://example.com/login", "alice")["state"] == "ok"
    assert manager.list_entries() == []


@needs_keyring_path
def test_credential_backend_status_reports_keyring(fake_keyring):
    status = credential_backend_status()
    assert status["backend"] == "os-keyring"
    assert status["platform"] == sys.platform


# ── failure modes: clean errors, never plaintext, never overwrite ────────


@needs_keyring_path
def test_no_keyring_package_is_clean_error(storage, monkeypatch, manager):
    # sys.modules['keyring'] = None makes `import keyring` raise ImportError.
    monkeypatch.setitem(sys.modules, "keyring", None)
    with pytest.raises(RuntimeError, match="keyring"):
        password_encrypt(b"x")
    with pytest.raises(RuntimeError, match="keyring"):
        storage.add_login("https://example.com/", "alice", "pw")
    # The UI-facing manager converts it to an error dict, never raises.
    result = manager.add("https://example.com/", "alice", "pw")
    assert result["state"] == "error"
    assert "keyring" in result["error"]
    status = credential_backend_status()
    assert status["backend"] == "unavailable"


@needs_keyring_path
def test_keyring_unreachable_is_clean_error(monkeypatch):
    fake = _FakeKeyring()

    def boom(service, username):
        raise RuntimeError("dbus connection refused")

    fake.get_password = boom  # type: ignore[method-assign]
    monkeypatch.setitem(sys.modules, "keyring", fake)
    with pytest.raises(RuntimeError, match="keyring unavailable"):
        password_encrypt(b"x")


@needs_keyring_path
def test_corrupt_keyring_entry_never_overwritten(storage, fake_keyring):
    fake_keyring.store[("LuckyDBrowser", "login-encryption-key-v1")] = "not!!base64!!"
    with pytest.raises(RuntimeError, match="corrupt"):
        password_encrypt(b"x")
    # The corrupt entry is left exactly as found.
    assert fake_keyring.store[("LuckyDBrowser", "login-encryption-key-v1")] == "not!!base64!!"
    assert fake_keyring.set_calls == 0


@needs_keyring_path
def test_tampered_ciphertext_rejected(fake_keyring):
    blob = bytearray(password_encrypt(b"topsecret"))
    blob[-1] ^= 0xFF
    with pytest.raises(RuntimeError):
        password_decrypt(bytes(blob))


@needs_keyring_path
def test_key_mismatch_rejected(storage, fake_keyring, monkeypatch):
    storage.add_login("https://example.com/", "alice", "pw-one")
    # A different keyring (fresh profile/machine) cannot read the blob.
    monkeypatch.setitem(sys.modules, "keyring", _FakeKeyring())
    assert storage.list_logins() == []  # skipped cleanly, not raised


@needs_keyring_path
def test_windows_dpapi_blob_skipped_off_windows(storage, tmp_path):
    # A profile copied from Windows: DPAPI blob, unreadable here.
    conn = sqlite3.connect(str(tmp_path / "browser.db"))
    conn.execute(
        "INSERT INTO logins (origin_url, username, password_encrypted, created)"
        " VALUES (?, ?, ?, ?)",
        ("https://example.com/", "alice", b"DPAPI\x01\x02not-real", 1.0),
    )
    conn.commit()
    conn.close()
    assert storage.list_logins() == []
    with pytest.raises(RuntimeError, match="DPAPI"):
        password_decrypt(b"DPAPI\x01\x02not-real")


@needs_keyring_path
def test_undecryptable_rows_skipped_not_raised(storage):
    storage._conn.execute(
        "INSERT INTO logins (origin_url, username, password_encrypted, created)"
        " VALUES (?, ?, ?, ?)",
        ("https://x.example/", "bob", b"LK1:garbage", 2.0),
    )
    storage._conn.commit()
    assert storage.list_logins() == []
