"""Zero-knowledge encrypted sync bundle (Phase 5).

Export/import of bookmarks (and optionally capped history + a settings
dict) as a single password-encrypted file the user can store anywhere
they own — a local folder, WebDAV, S3, or Google Drive via the generic
HTTPS PUT/GET helpers below. There is no LuckyD cloud and no account:
the bundle key is derived from the user's password with scrypt and the
payload is AES-256-GCM encrypted, so storage providers see only
ciphertext (the password itself is never stored or logged).

Honest limits:
- Password recovery is impossible by design (zero-knowledge): a lost
  password means a lost bundle. The UI must say so before export.
- Settings import expects simple JSON values; secrets must never be
  placed in the settings dict by callers.
- HTTP transport helpers require HTTPS (plain HTTP only to loopback,
  for local WebDAV/dev servers), mirroring the updater's policy.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from browser_core.storage import Storage

_BUNDLE_MAGIC = "LUCKYD-SYNC-1"
_SCRYPT_N = 2**14
_SCRYPT_R = 8
_SCRYPT_P = 1
_SALT_BYTES = 16
_NONCE_BYTES = 12
_MAX_HISTORY = 500


class SyncBundleError(ValueError):
    """Wrong password, corrupt/tampered bundle, or unsupported version."""


def _derive_key(password: str, salt: bytes) -> bytes:
    if not password:
        raise SyncBundleError("a password is required for sync bundles")
    return hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=32,
        maxmem=128 * 1024 * 1024,
    )


def build_payload(
    storage: Storage,
    *,
    include_history: bool = False,
    settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Plaintext payload dict (callers encrypt via export_bundle)."""
    bookmarks = [
        {"url": url, "title": title, "folder": folder}
        for url, title, folder, _created in storage.bookmarks()
    ]
    payload: dict[str, Any] = {"bookmarks": bookmarks}
    if include_history:
        payload["history"] = [
            {"url": url, "title": title, "visit_time": ts}
            for url, title, ts in storage.recent(limit=_MAX_HISTORY)
        ]
    if settings:
        # JSON-roundtrip to guarantee serializability and detach from the
        # caller's mutable dict.
        payload["settings"] = json.loads(json.dumps(settings))
    return payload


def export_bundle(
    storage: Storage,
    password: str,
    dest: Path,
    *,
    include_history: bool = False,
    settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Write an encrypted bundle to *dest*; returns the (public) manifest.

    The manifest contains no plaintext and no password-derived material
    beyond the KDF parameters needed to re-derive the key.
    """
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    payload = build_payload(storage, include_history=include_history, settings=settings)
    salt = secrets.token_bytes(_SALT_BYTES)
    nonce = secrets.token_bytes(_NONCE_BYTES)
    key = _derive_key(password, salt)
    plaintext = json.dumps(payload).encode("utf-8")
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, _BUNDLE_MAGIC.encode("utf-8"))
    envelope = {
        "magic": _BUNDLE_MAGIC,
        "version": 1,
        "created_at": time.time(),
        "kdf": {
            "name": "scrypt",
            "n": _SCRYPT_N,
            "r": _SCRYPT_R,
            "p": _SCRYPT_P,
            "salt_b64": base64.b64encode(salt).decode("ascii"),
        },
        "nonce_b64": base64.b64encode(nonce).decode("ascii"),
        "ciphertext_b64": base64.b64encode(ciphertext).decode("ascii"),
        "counts": {
            "bookmarks": len(payload.get("bookmarks", [])),
            "history": len(payload.get("history", [])),
        },
    }
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(envelope, indent=2), encoding="utf-8")
    return envelope


def _decrypt_envelope(envelope: dict[str, Any], password: str) -> dict[str, Any]:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if envelope.get("magic") != _BUNDLE_MAGIC or envelope.get("version") != 1:
        raise SyncBundleError("unsupported sync bundle format/version")
    kdf = envelope.get("kdf") or {}
    if kdf.get("name") != "scrypt":
        raise SyncBundleError("unsupported sync bundle KDF")
    try:
        salt = base64.b64decode(kdf["salt_b64"], validate=True)
        nonce = base64.b64decode(envelope["nonce_b64"], validate=True)
        ciphertext = base64.b64decode(envelope["ciphertext_b64"], validate=True)
    except Exception as exc:
        raise SyncBundleError("corrupt sync bundle encoding") from exc
    key = _derive_key(password, salt)
    try:
        plaintext = AESGCM(key).decrypt(nonce, ciphertext, _BUNDLE_MAGIC.encode("utf-8"))
    except InvalidTag as exc:
        raise SyncBundleError(
            "wrong password or tampered sync bundle (AES-GCM verification failed)"
        ) from exc
    try:
        payload = json.loads(plaintext.decode("utf-8"))
    except Exception as exc:
        raise SyncBundleError("corrupt sync bundle payload") from exc
    if not isinstance(payload, dict):
        raise SyncBundleError("corrupt sync bundle payload")
    return payload


def import_bundle(storage: Storage, password: str, src: Path) -> dict[str, int]:
    """Decrypt *src* and merge into storage. Returns import counts.

    Bookmarks merge via Storage.add_bookmark (existing URLs update in
    place, preserving their created order — same semantics as HTML
    import). History rows are re-inserted newest-last so `recent()`
    ordering survives. Settings are returned under "settings_keys"
    count only — applying them to the live settings store is the
    caller's job (this module never touches settings.json itself).
    """
    try:
        envelope = json.loads(Path(src).read_text(encoding="utf-8"))
    except Exception as exc:
        raise SyncBundleError(f"cannot read sync bundle: {exc}") from exc
    payload = _decrypt_envelope(envelope, password)

    bookmarks = 0
    for item in payload.get("bookmarks", []) or []:
        if not isinstance(item, dict) or not item.get("url"):
            continue
        storage.add_bookmark(
            str(item["url"]),
            str(item.get("title") or ""),
            str(item.get("folder") or ""),
        )
        bookmarks += 1

    history = 0
    for item in reversed(payload.get("history", []) or []):
        if not isinstance(item, dict) or not item.get("url"):
            continue
        try:
            ts = float(item.get("visit_time") or 0) or None
        except (TypeError, ValueError):
            ts = None
        storage.add_visit(str(item["url"]), str(item.get("title") or ""), ts)
        history += 1

    settings = payload.get("settings") or {}
    return {
        "bookmarks": bookmarks,
        "history": history,
        "settings_keys": len(settings) if isinstance(settings, dict) else 0,
    }


def decrypt_payload(password: str, src: Path) -> dict[str, Any]:
    """Decrypt without importing (settings review before applying)."""
    try:
        envelope = json.loads(Path(src).read_text(encoding="utf-8"))
    except Exception as exc:
        raise SyncBundleError(f"cannot read sync bundle: {exc}") from exc
    return _decrypt_envelope(envelope, password)


# ── user-owned storage transport (local folder / generic HTTPS) ─────────


def _check_transport_url(url: str) -> urllib.parse.ParseResult:
    parsed = urllib.parse.urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme == "https":
        return parsed
    if scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost", "::1"):
        return parsed
    raise SyncBundleError(f"refusing non-HTTPS sync URL: {url!r} (plain HTTP is loopback-only)")


def _auth_header(username: str, password: str) -> dict[str, str]:
    if not username:
        return {}
    raw = f"{username}:{password}".encode()
    return {"Authorization": "Basic " + base64.b64encode(raw).decode("ascii")}


def push_https(url: str, src: Path, *, username: str = "", password: str = "") -> None:
    """PUT the bundle file to a user-owned HTTPS endpoint (WebDAV/S3/etc)."""
    _check_transport_url(url)
    data = Path(src).read_bytes()
    req = urllib.request.Request(url, data=data, method="PUT")
    req.add_header("Content-Type", "application/json")
    for key, value in _auth_header(username, password).items():
        req.add_header(key, value)
    with urllib.request.urlopen(req, timeout=60) as resp:  # nosec B310 -- operator-supplied https URL, scheme-checked above
        if resp.status not in (200, 201, 204):
            raise SyncBundleError(f"sync push failed: HTTP {resp.status}")


def pull_https(url: str, dest: Path, *, username: str = "", password: str = "") -> Path:
    """GET a bundle from a user-owned HTTPS endpoint into *dest*."""
    _check_transport_url(url)
    req = urllib.request.Request(url, method="GET")
    for key, value in _auth_header(username, password).items():
        req.add_header(key, value)
    with urllib.request.urlopen(req, timeout=60) as resp:  # nosec B310 -- scheme-checked above
        body = resp.read()
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(body)
    return dest
