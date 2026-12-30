"""Phase-1 Ed25519 release-signature tests for browser_core/updater.py.

A compromised release host must not be able to serve a tampered installer:
when a release carries a detached Ed25519 signature the downloader verifies
it against the pinned public key BEFORE installing, and fails closed on any
mismatch (bad signature, undecodable signature, or a signed release with no
pinned key). Unsigned releases keep the legacy HTTPS+SHA-256 path but are
labelled TRUST_UNSIGNED, never silently "trusted".
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

for _mod in (
    "PySide6",
    "PySide6.QtCore",
    "PySide6.QtGui",
    "PySide6.QtWidgets",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
):
    if _mod not in sys.modules:
        sys.modules[_mod] = MagicMock()


class _QtThreadStub:
    def __init__(self, *args, **kwargs):
        self._interrupted = False

    def start(self):
        pass

    def wait(self, *args):
        pass

    def isRunning(self):  # noqa: N802
        return False

    def requestInterruption(self):  # noqa: N802
        self._interrupted = True

    def isInterruptionRequested(self):  # noqa: N802
        return self._interrupted


if os.environ.get("LUCKYD_TEST_REAL_QT") != "1":
    sys.modules["PySide6.QtCore"].QThread = _QtThreadStub

_REPO_ROOT = Path(__file__).resolve().parent.parent
_BROWSER_DIR = _REPO_ROOT / "browser"
for _p in (_BROWSER_DIR, _REPO_ROOT):
    if str(_p) not in sys.path:
        sys.path.append(str(_p))

pytest.importorskip("cryptography")

from browser_core import updater
from browser_core.updater import (
    TRUST_SIGNED_VERIFIED,
    TRUST_UNSIGNED,
    GitHubReleasesSource,
    ReleaseDownloader,
    _decode_signature_material,
    pinned_signing_key,
    release_trust_status,
    verify_detached_signature,
)
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


@pytest.fixture()
def signals():
    ReleaseDownloader.progress = MagicMock()
    ReleaseDownloader.finished_ok = MagicMock()
    ReleaseDownloader.failed = MagicMock()
    ReleaseDownloader.cancelled = MagicMock()
    yield
    # Remove the mocks so the real Qt Signal descriptors show through again
    # (delattr, not mappingproxy.pop — and a teardown failure here would
    # also break monkeypatch undo for the fake urlopen in _serve).
    for name in ("progress", "finished_ok", "failed", "cancelled"):
        with contextlib.suppress(AttributeError):
            delattr(ReleaseDownloader, name)


@pytest.fixture()
def keypair():
    private = Ed25519PrivateKey.generate()
    public_raw = private.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    return private, base64.b64encode(public_raw).decode()


@pytest.fixture(autouse=True)
def _no_pinned_key(monkeypatch):
    monkeypatch.delenv("LUCKYD_RELEASE_PUBKEY", raising=False)


# ── pure verification ────────────────────────────────────────────────────


def test_verify_roundtrip_all_encodings(keypair):
    private, pub_b64 = keypair
    data = b"installer-bytes-v1"
    sig = private.sign(data)
    assert verify_detached_signature(data, sig, pub_b64)
    assert verify_detached_signature(data, sig.hex(), pub_b64)
    assert verify_detached_signature(data, base64.b64encode(sig).decode(), pub_b64)
    # PEM public key form too.
    pem = private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    assert verify_detached_signature(data, sig, pem.decode())


def test_verify_minisign_block(keypair):
    private, pub_b64 = keypair
    data = b"installer-bytes-minisign"
    sig = private.sign(data)
    blob = base64.b64encode(b"Ed" + b"\x01" * 8 + sig).decode()
    minisig = (
        "untrusted comment: signature from desire2learn trustiness\n"
        f"{blob}\n"
        "trusted comment: timestamp:0\tfile:installer.exe\n"
    )
    assert _decode_signature_material(minisig) == sig
    assert verify_detached_signature(data, minisig, pub_b64)


def test_decode_raw_signature_preserves_whitespace_edge_bytes():
    # Regression: bytes.strip() corrupted raw 64-byte signatures whose
    # first/last byte happens to be whitespace-valued (0x09/0x0A/0x20...).
    raw = b"\n" + b"x" * 62 + b" "
    assert len(raw) == 64
    assert _decode_signature_material(raw) == raw


def test_verify_tamper_and_wrong_key_fail(keypair):
    private, pub_b64 = keypair
    data = b"good installer"
    sig = private.sign(data)
    assert not verify_detached_signature(b"tampered installer", sig, pub_b64)
    other = (
        Ed25519PrivateKey.generate()
        .public_key()
        .public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    )
    assert not verify_detached_signature(data, sig, base64.b64encode(other).decode())


def test_verify_garbage_never_raises(keypair):
    _private, pub_b64 = keypair
    for junk in (b"", b"not a signature", "zzzz", b"\x00" * 10, None):
        assert verify_detached_signature(b"data", junk, pub_b64) is False  # type: ignore[arg-type]
    assert verify_detached_signature(b"data", b"x" * 64, "not-a-key") is False


def test_no_pinned_key_means_unverifiable(keypair):
    private, _pub = keypair
    data = b"installer"
    assert pinned_signing_key() == ""
    assert verify_detached_signature(data, private.sign(data)) is False


def test_pinned_key_from_env(keypair, monkeypatch):
    private, pub_b64 = keypair
    monkeypatch.setenv("LUCKYD_RELEASE_PUBKEY", pub_b64)
    data = b"installer"
    assert verify_detached_signature(data, private.sign(data)) is True


def test_trust_status_labels():
    assert release_trust_status(False) == TRUST_UNSIGNED
    assert "unsigned" in release_trust_status(False)
    assert "signed" in release_trust_status(True)
    assert release_trust_status(True, verified=True) == TRUST_SIGNED_VERIFIED


# ── downloader integration ───────────────────────────────────────────────


class _FakeResponse:
    def __init__(self, payload: bytes, url: str = ""):
        self._payload = payload
        self.headers = {"Content-Length": str(len(payload))}
        self._url = url

    def read(self, n=-1):
        if n and n > 0:
            chunk, self._payload = self._payload[:n], self._payload[n:]
            return chunk
        data, self._payload = self._payload, b""
        return data

    def geturl(self):
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _serve(monkeypatch, payloads: dict[str, bytes]):
    def fake_urlopen(req, timeout=None):
        url = getattr(req, "full_url", "") or ""
        for key, payload in payloads.items():
            if key in url:
                return _FakeResponse(payload, url=url)
        raise AssertionError(f"unexpected urlopen: {url}")

    monkeypatch.setattr(updater.urllib.request, "urlopen", fake_urlopen)


def _run_dl(monkeypatch, tmp_path, payload: bytes, sig_payloads=None, **kw):
    payloads = {"setup.exe": payload}
    if sig_payloads:
        payloads.update(sig_payloads)
    _serve(monkeypatch, payloads)
    dest = tmp_path / "setup.exe"
    dl = ReleaseDownloader("https://example.test/setup.exe", dest, **kw)
    dl.run()
    return dl, dest


def test_downloader_unsigned_legacy_path_labelled(signals, monkeypatch, tmp_path):
    payload = b"fake installer bytes"
    dl, dest = _run_dl(
        monkeypatch,
        tmp_path,
        payload,
        expected_sha256=hashlib.sha256(payload).hexdigest(),
    )
    ReleaseDownloader.finished_ok.emit.assert_called_once()
    ReleaseDownloader.failed.emit.assert_not_called()
    assert dest.read_bytes() == payload
    assert dl.trust_status == TRUST_UNSIGNED


def test_downloader_valid_signature_installs(signals, monkeypatch, tmp_path, keypair):
    private, pub_b64 = keypair
    payload = b"signed installer bytes"
    sig_b64 = base64.b64encode(private.sign(payload)).decode()
    dl, dest = _run_dl(
        monkeypatch,
        tmp_path,
        payload,
        expected_sha256=hashlib.sha256(payload).hexdigest(),
        expected_signature=sig_b64,
        signing_public_key=pub_b64,
    )
    ReleaseDownloader.finished_ok.emit.assert_called_once()
    ReleaseDownloader.failed.emit.assert_not_called()
    assert dest.read_bytes() == payload
    assert dl.trust_status == TRUST_SIGNED_VERIFIED


def test_downloader_tampered_installer_refused(signals, monkeypatch, tmp_path, keypair):
    private, pub_b64 = keypair
    payload = b"tampered installer bytes"
    # Signature is over DIFFERENT bytes: the classic compromised-host case
    # (SHA-256 in the manifest would match the tampered file; Ed25519 won't).
    sig_b64 = base64.b64encode(private.sign(b"the honest installer")).decode()
    _dl, dest = _run_dl(
        monkeypatch,
        tmp_path,
        payload,
        expected_sha256=hashlib.sha256(payload).hexdigest(),
        expected_signature=sig_b64,
        signing_public_key=pub_b64,
    )
    ReleaseDownloader.finished_ok.emit.assert_not_called()
    ReleaseDownloader.failed.emit.assert_called_once()
    assert "signature verification FAILED" in ReleaseDownloader.failed.emit.call_args[0][0]
    assert not dest.exists()
    assert not list(tmp_path.glob("*.part"))


def test_downloader_signed_without_pinned_key_fails_closed(signals, monkeypatch, tmp_path, keypair):
    private, _pub = keypair
    payload = b"signed installer bytes"
    sig_b64 = base64.b64encode(private.sign(payload)).decode()
    _dl, dest = _run_dl(
        monkeypatch,
        tmp_path,
        payload,
        expected_sha256=hashlib.sha256(payload).hexdigest(),
        expected_signature=sig_b64,
        # no signing_public_key, env cleared by fixture, constant empty
    )
    ReleaseDownloader.finished_ok.emit.assert_not_called()
    ReleaseDownloader.failed.emit.assert_called_once()
    assert "no pinned release public key" in ReleaseDownloader.failed.emit.call_args[0][0]
    assert not dest.exists()


def test_downloader_undecodable_signature_fails_closed(signals, monkeypatch, tmp_path, keypair):
    _private, pub_b64 = keypair
    payload = b"installer bytes"
    _dl, dest = _run_dl(
        monkeypatch,
        tmp_path,
        payload,
        expected_sha256=hashlib.sha256(payload).hexdigest(),
        expected_signature="not-a-real-signature",
        signing_public_key=pub_b64,
    )
    ReleaseDownloader.finished_ok.emit.assert_not_called()
    ReleaseDownloader.failed.emit.assert_called_once()
    assert not dest.exists()


def test_downloader_signature_url_verified(signals, monkeypatch, tmp_path, keypair):
    private, pub_b64 = keypair
    payload = b"signed installer via url"
    sig = private.sign(payload)
    dl, dest = _run_dl(
        monkeypatch,
        tmp_path,
        payload,
        sig_payloads={"installer.exe.sig": sig},
        expected_sha256=hashlib.sha256(payload).hexdigest(),
        signature_url="https://example.test/installer.exe.sig",
        signing_public_key=pub_b64,
    )
    ReleaseDownloader.finished_ok.emit.assert_called_once()
    assert dest.read_bytes() == payload
    assert dl.trust_status == TRUST_SIGNED_VERIFIED


def test_downloader_http_signature_url_refused(signals, monkeypatch, tmp_path, keypair):
    _private, pub_b64 = keypair
    payload = b"installer bytes"
    _dl, dest = _run_dl(
        monkeypatch,
        tmp_path,
        payload,
        sig_payloads={"installer.exe.sig": b"x" * 64},
        expected_sha256=hashlib.sha256(payload).hexdigest(),
        signature_url="http://example.test/installer.exe.sig",
        signing_public_key=pub_b64,
    )
    ReleaseDownloader.finished_ok.emit.assert_not_called()
    ReleaseDownloader.failed.emit.assert_called_once()
    assert not dest.exists()


# ── GitHub source: .sig asset detection ──────────────────────────────────


def test_fetch_latest_detects_sig_asset(monkeypatch):
    body = json.dumps(
        {
            "tag_name": "v99.0.0",
            "html_url": "https://example.test/release",
            "name": "v99.0.0",
            "body": "notes",
            "assets": [
                {
                    "name": "LuckyDBrowserSetup-v99.0.0.exe",
                    "browser_download_url": "https://example.test/LuckyDBrowserSetup-v99.0.0.exe",
                    "size": 123,
                    "digest": "sha256:" + "a" * 64,
                },
                {
                    "name": "LuckyDBrowserSetup-v99.0.0.exe.sig",
                    "browser_download_url": "https://example.test/LuckyDBrowserSetup-v99.0.0.exe.sig",
                    "size": 64,
                },
            ],
        }
    ).encode()

    class _Resp(_FakeResponse):
        def read(self, n=-1):
            return body

    monkeypatch.setattr(updater.urllib.request, "urlopen", lambda req, timeout=None: _Resp(b""))
    info = GitHubReleasesSource().fetch_latest()
    assert info.signature_url == "https://example.test/LuckyDBrowserSetup-v99.0.0.exe.sig"
    assert "signed" in info.trust_status


def test_fetch_latest_without_sig_asset_is_unsigned(monkeypatch):
    body = json.dumps(
        {
            "tag_name": "v99.0.0",
            "html_url": "https://example.test/release",
            "name": "v99.0.0",
            "body": "notes",
            "assets": [
                {
                    "name": "LuckyDBrowserSetup-v99.0.0.exe",
                    "browser_download_url": "https://example.test/LuckyDBrowserSetup-v99.0.0.exe",
                    "size": 123,
                    "digest": "sha256:" + "a" * 64,
                }
            ],
        }
    ).encode()

    class _Resp(_FakeResponse):
        def read(self, n=-1):
            return body

    monkeypatch.setattr(updater.urllib.request, "urlopen", lambda req, timeout=None: _Resp(b""))
    info = GitHubReleasesSource().fetch_latest()
    assert info.signature_url == ""
    assert info.trust_status == TRUST_UNSIGNED
