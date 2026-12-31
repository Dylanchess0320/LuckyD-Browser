"""Phase-5 encrypted sync bundle tests (browser_core/sync_bundle.py).

Zero-knowledge invariants: no plaintext URLs/titles in the bundle file,
wrong password and tampering both fail closed, transport refuses
non-HTTPS (non-loopback) URLs.
"""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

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

_REPO_ROOT = Path(__file__).resolve().parent.parent
_BROWSER_DIR = _REPO_ROOT / "browser"
for _p in (_BROWSER_DIR, _REPO_ROOT):
    if str(_p) not in sys.path:
        sys.path.append(str(_p))

import pytest

pytest.importorskip("cryptography")

from browser_core import sync_bundle
from browser_core.storage import Storage


@pytest.fixture()
def source(tmp_path):
    storage = Storage(tmp_path / "src.db")
    storage.add_bookmark("https://example.com/", "Example", "Reading")
    storage.add_bookmark("https://docs.example/guide", "Guide", "")
    storage.add_visit("https://example.com/", "Example", 1700000000.0)
    return storage


def test_roundtrip_bookmarks_and_settings(source, tmp_path):
    dest = tmp_path / "bundle.luckydsync"
    manifest = sync_bundle.export_bundle(
        source, "correct horse battery", dest, settings={"theme": "neon", "zoom": 1.25}
    )
    assert manifest["magic"] == sync_bundle._BUNDLE_MAGIC
    assert manifest["counts"] == {"bookmarks": 2, "history": 0}

    target = Storage(tmp_path / "dst.db")
    counts = sync_bundle.import_bundle(target, "correct horse battery", dest)
    assert counts == {"bookmarks": 2, "history": 0, "settings_keys": 2}
    urls = {url for url, _t, _f, _c in target.bookmarks()}
    assert urls == {"https://example.com/", "https://docs.example/guide"}

    payload = sync_bundle.decrypt_payload("correct horse battery", dest)
    assert payload["settings"] == {"theme": "neon", "zoom": 1.25}


def test_history_roundtrip_when_included(source, tmp_path):
    dest = tmp_path / "bundle.luckydsync"
    sync_bundle.export_bundle(source, "pw-12345", dest, include_history=True)
    target = Storage(tmp_path / "dst.db")
    counts = sync_bundle.import_bundle(target, "pw-12345", dest)
    assert counts["history"] == 1
    assert target.recent()[0][0] == "https://example.com/"


def test_no_plaintext_in_bundle_file(source, tmp_path):
    dest = tmp_path / "bundle.luckydsync"
    sync_bundle.export_bundle(source, "pw-12345", dest, include_history=True)
    raw = dest.read_bytes()
    assert b"example.com" not in raw
    assert b"Example" not in raw
    assert b"correct horse" not in raw and b"pw-12345" not in raw


def test_wrong_password_fails_closed(source, tmp_path):
    dest = tmp_path / "bundle.luckydsync"
    sync_bundle.export_bundle(source, "right-password", dest)
    target = Storage(tmp_path / "dst.db")
    with pytest.raises(sync_bundle.SyncBundleError, match="wrong password"):
        sync_bundle.import_bundle(target, "wrong-password", dest)
    assert target.bookmarks() == []


def test_tampered_ciphertext_fails_closed(source, tmp_path):
    dest = tmp_path / "bundle.luckydsync"
    sync_bundle.export_bundle(source, "right-password", dest)
    envelope = json.loads(dest.read_text(encoding="utf-8"))
    ct = bytearray(base64.b64decode(envelope["ciphertext_b64"]))
    ct[0] ^= 0xFF
    envelope["ciphertext_b64"] = base64.b64encode(bytes(ct)).decode("ascii")
    dest.write_text(json.dumps(envelope), encoding="utf-8")
    target = Storage(tmp_path / "dst.db")
    with pytest.raises(sync_bundle.SyncBundleError, match="tampered"):
        sync_bundle.import_bundle(target, "right-password", dest)
    assert target.bookmarks() == []


def test_empty_password_rejected(source, tmp_path):
    with pytest.raises(sync_bundle.SyncBundleError, match="password is required"):
        sync_bundle.export_bundle(source, "", tmp_path / "b.luckydsync")


def test_unsupported_version_rejected(source, tmp_path):
    dest = tmp_path / "bundle.luckydsync"
    sync_bundle.export_bundle(source, "right-password", dest)
    envelope = json.loads(dest.read_text(encoding="utf-8"))
    envelope["version"] = 99
    dest.write_text(json.dumps(envelope), encoding="utf-8")
    with pytest.raises(sync_bundle.SyncBundleError, match="unsupported"):
        sync_bundle.decrypt_payload("right-password", dest)


def test_transport_refuses_plain_http_remote(tmp_path):
    src = tmp_path / "b.luckydsync"
    src.write_text("{}", encoding="utf-8")
    with pytest.raises(sync_bundle.SyncBundleError, match="non-HTTPS"):
        sync_bundle.push_https("http://storage.example/bundle", src)
    with pytest.raises(sync_bundle.SyncBundleError, match="non-HTTPS"):
        sync_bundle.pull_https("ftp://storage.example/bundle", tmp_path / "out")


def test_https_push_pull_roundtrip_via_fake_transport(source, tmp_path, monkeypatch):
    dest = tmp_path / "bundle.luckydsync"
    sync_bundle.export_bundle(source, "pw-12345", dest)
    stored: dict[str, bytes] = {}

    class _Resp:
        status = 201

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return stored["body"]

    def fake_urlopen(req, timeout=None):
        if req.get_method() == "PUT":
            stored["body"] = req.data
            stored["auth"] = req.headers.get("Authorization")
            return _Resp()
        return _Resp()

    monkeypatch.setattr(sync_bundle.urllib.request, "urlopen", fake_urlopen)
    sync_bundle.push_https("https://dav.example/sync/bundle", dest, username="u", password="p")
    assert stored["auth"] == "Basic " + base64.b64encode(b"u:p").decode()
    out = tmp_path / "pulled.luckydsync"
    sync_bundle.pull_https("https://dav.example/sync/bundle", out, username="u", password="p")
    assert out.read_bytes() == dest.read_bytes()
