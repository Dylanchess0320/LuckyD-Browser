"""Coverage for the Qt bridge modules + first_run_setup (cov112).

Why these measured 0%: no pytest module imports them. test_translate.py
says the translate bridge is "exercised live by qa-logs/repro_translate_live.py"
(outside pytest/coverage), and both bridge modules import PySide6.QtCore at
top level, so they cannot be imported at all where PySide6 is absent (CI).
first_run_setup has no Qt dependency and simply had no tests.

Strategy (mirrors tests/test_passwords.py / test_cov_control_server.py):
install stub PySide6 modules into sys.modules BEFORE importing the modules
under test, with REAL classes -- QObject must be a subclassable type and
Signal must produce per-instance bound signals, or the bridge classes
degrade into mocks and every assertion passes vacuously. The signal stub
is a descriptor: on instance access it binds a recording signal into the
instance __dict__ (emit() both records the args tuple and calls connected
slots). Slot is an identity decorator. This file therefore runs identically
with or without a real PySide6 install and_needs no display.

first_run_setup needs no Qt stub at all (stdlib only) but is covered here.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest


class _BoundSignal:
    """Per-instance signal: records emissions and calls connected slots."""

    def __init__(self) -> None:
        self._slots: list = []
        self.emitted: list[tuple] = []

    def connect(self, slot) -> None:
        self._slots.append(slot)

    def emit(self, *args) -> None:
        self.emitted.append(args)
        for slot in list(self._slots):
            slot(*args)


class _SignalDescriptor:
    """Signal(...) stand-in: binds a distinct _BoundSignal per instance."""

    def __init__(self, *types) -> None:
        self._types = types
        self._name: str | None = None

    def __set_name__(self, owner, name) -> None:
        self._name = name

    def __get__(self, obj, objtype=None):
        if obj is None:
            return self
        bound = obj.__dict__.get(self._name)
        if bound is None:
            bound = _BoundSignal()
            obj.__dict__[self._name] = bound
        return bound


if os.environ.get("LUCKYD_TEST_REAL_QT") == "1":
    # Real mode: tests pass _QtObjectStub() as a QObject parent — only a
    # genuine QObject is accepted by the real bridge __init__ chain.
    from PySide6.QtCore import QObject as _QtObjectStub
else:

    class _QtObjectStub:  # type: ignore[no-redef]
        """Instantiable, subclassable QObject stand-in (records the parent)."""

        def __init__(self, *args, **kwargs) -> None:
            self._stub_parent = args[0] if args else kwargs.get("parent")


def _slot_factory(*types, **kwargs):
    return lambda fn: fn


def _stub_module(name: str) -> types.ModuleType:
    """Real module with a MagicMock fallback for unmodelled attributes.

    Other suites stub PySide6 with bare MagicMock modules, so any attribute
    (Qt, QUrl, ...) resolves. A bare ModuleType would raise ImportError for
    lazily-imported names in modules collected after this file (agent.py's
    ``from PySide6.QtCore import Qt`` via test_passwords). PEP 562 module
    __getattr__ reproduces the tolerant behaviour while QObject/Signal/Slot
    below stay real classes in the module __dict__.
    """
    module = types.ModuleType(name)

    def _getattr(attr: str, _module=module, _name=name):
        if attr.startswith("__"):
            raise AttributeError(attr)
        value = MagicMock(name=f"{_name}.{attr}")
        _module.__dict__[attr] = value
        return value

    module.__getattr__ = _getattr  # type: ignore[attr-defined]
    return module


# Custom stub install only in stub mode (no real PySide6 preloaded by
# conftest). Under LUCKYD_TEST_REAL_QT=1 the real QObject/Signal/Slot are
# used; wholesale-replacing sys.modules["PySide6*"] here would poison
# every real-Qt suite collected afterwards.
if os.environ.get("LUCKYD_TEST_REAL_QT") != "1":
    _qtcore_stub = _stub_module("PySide6.QtCore")
    _qtcore_stub.QObject = _QtObjectStub
    _qtcore_stub.Signal = _SignalDescriptor
    _qtcore_stub.Slot = _slot_factory
    _pyside_stub = _stub_module("PySide6")
    _pyside_stub.__path__ = []  # mark as a package for submodule imports
    _pyside_stub.QtCore = _qtcore_stub
    sys.modules["PySide6"] = _pyside_stub
    sys.modules["PySide6.QtCore"] = _qtcore_stub
    for _sub in ("QtGui", "QtWidgets", "QtWebEngineCore", "QtWebEngineWidgets"):
        _sub_stub = _stub_module(f"PySide6.{_sub}")
        setattr(_pyside_stub, _sub, _sub_stub)
        sys.modules[f"PySide6.{_sub}"] = _sub_stub
    # Force a fresh import of the modules under test against the stubs above,
    # even if an earlier test module in the session imported them with real Qt.
    for _name in (
        "browser_core.translate_bridge",
        "browser_core.pip_bridge",
        "browser_core.autofill",
    ):
        sys.modules.pop(_name, None)

_REPO_ROOT = Path(__file__).resolve().parent.parent
_BROWSER_DIR = _REPO_ROOT / "browser"
for _p in (_BROWSER_DIR, _REPO_ROOT):
    if str(_p) not in sys.path:
        sys.path.append(str(_p))

import browser_core.autofill as autofill_mod
import browser_core.first_run_setup as frs
import browser_core.pip_bridge as pb
import browser_core.translate_bridge as tb
from browser_core.pip_bridge import PipBridge
from browser_core.translate import TranslateError
from browser_core.translate_bridge import TranslateBridge

if os.environ.get("LUCKYD_TEST_REAL_QT") == "1":
    # Real SignalInstance has no recording `.emitted` list; these suites
    # assert on emissions. Swap each bridge class's signal descriptors for
    # this file's recording descriptor (connect/emit semantics identical,
    # plus .emitted) — production emit() calls are unaffected.
    for _cls, _sig, _types in (
        (TranslateBridge, "offerDecide", (str, str)),
        (TranslateBridge, "pageTranslated", (str, str)),
        (TranslateBridge, "translateFailed", (str, str)),
        (PipBridge, "pipOpened", (str,)),
        (autofill_mod.AutofillBridge, "loginsReady", (str, str)),
        (autofill_mod.AutofillBridge, "fillReady", (str, str, str)),
    ):
        _desc = _SignalDescriptor(*_types)
        _desc._name = _sig
        setattr(_cls, _sig, _desc)


def _assert_parent(obj, parent) -> None:
    # Stub mode records the parent on _stub_parent; real QObject keeps it
    # queryable via parent(). Same strength, different accessor.
    if os.environ.get("LUCKYD_TEST_REAL_QT") == "1":
        assert obj.parent() is parent
    else:
        assert obj._stub_parent is parent


FRENCH = (
    "Bonjour, ceci est un article rédigé en français. Il contient plusieurs "
    "phrases pour que la détection de langue fonctionne correctement, avec "
    "des accents et des mots longs comme établissement."
)


# ── shared fakes / fixtures ───────────────────────────────────────────


class _FakeSettings:
    """Dict-backed settings with the get/set surface the bridges use."""

    def __init__(self, values=None, *, get_error=None, set_error=None) -> None:
        self.values = dict(values or {})
        self.set_calls: list[tuple] = []
        self._get_error = get_error
        self._set_error = set_error

    def get(self, key, default=None):
        if self._get_error is not None:
            raise self._get_error
        return self.values.get(key, default)

    def set(self, key, value) -> None:
        self.set_calls.append((key, value))
        if self._set_error is not None:
            raise self._set_error
        self.values[key] = value


@pytest.fixture(autouse=True)
def _reset_singletons(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(tb, "_bridge", None)
    monkeypatch.setattr(pb, "_bridge", None)
    monkeypatch.setattr(autofill_mod, "_page_factories", {})
    yield


class _FakeChannel:
    def __init__(self, error: Exception | None = None) -> None:
        self.objects: dict = {}
        self._error = error

    def registerObject(self, name, obj) -> None:  # noqa: N802 (Qt API mirror)
        if self._error is not None:
            raise self._error
        self.objects[name] = obj


class _FakeQUrl:
    def __init__(self, text) -> None:
        self._text = text

    def toString(self):  # noqa: N802 (Qt API mirror)
        return self._text


class _BadQUrl:
    def toString(self):  # noqa: N802 (Qt API mirror)
        raise RuntimeError("toString boom")


class _FakePage:
    def __init__(
        self, url_text="https://example.fr/page", *, url_error=None, bad_url=False
    ) -> None:
        self._url_text = url_text
        self._url_error = url_error
        self._bad_url = bad_url

    def url(self):
        if self._url_error is not None:
            raise self._url_error
        return _BadQUrl() if self._bad_url else _FakeQUrl(self._url_text)


def _wait_until(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


# ── translate_bridge: construction / helpers ──────────────────────────


def _make_bridge(settings=None, url="https://example.fr/page") -> TranslateBridge:
    return TranslateBridge(settings if settings is not None else _FakeSettings(), lambda: url)


def test_init_stores_settings_provider_and_parent() -> None:
    settings = _FakeSettings()
    parent = _QtObjectStub()
    bridge = TranslateBridge(settings, lambda: "https://a.fr/", parent=parent)
    assert bridge._settings is settings
    assert bridge._current_url() == "https://a.fr/"
    _assert_parent(bridge, parent)
    assert bridge._pending == set()
    assert list(bridge._pending_order) == []


def test_signal_is_bound_per_instance() -> None:
    first, second = _make_bridge(), _make_bridge()
    seen: list[tuple] = []
    first.pageTranslated.connect(lambda *a: seen.append(a))
    first.pageTranslated.emit("tok", "[]")
    assert seen == [("tok", "[]")]
    assert second.pageTranslated.emitted == []


def test_remember_caps_pending_at_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tb, "_PENDING_CAP", 3)
    bridge = _make_bridge()
    for token in ("a", "b", "c", "d", "e"):
        bridge._remember(token)
    assert list(bridge._pending_order) == ["c", "d", "e"]
    assert bridge._pending == {"c", "d", "e"}
    # Duplicate token: order gains an entry, the set follows the queue.
    bridge._remember("c")
    assert list(bridge._pending_order) == ["d", "e", "c"]
    assert bridge._pending == {"c", "d", "e"}


def test_remember_cap_zero_clears(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tb, "_PENDING_CAP", 0)
    bridge = _make_bridge()
    bridge._remember("x")
    assert list(bridge._pending_order) == []
    assert bridge._pending == set()


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://Example.COM:8080/path?q=1", "example.com"),
        ("https://example.fr/", "example.fr"),
        ("", ""),
        (None, ""),
    ],
)
def test_active_host(url, expected) -> None:
    assert _make_bridge(url=url)._active_host() == expected


def test_active_host_raising_provider_is_empty() -> None:
    def boom() -> str:
        raise RuntimeError("provider boom")

    bridge = TranslateBridge(_FakeSettings(), boom)
    assert bridge._active_host() == ""


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({}, "en"),
        ({"translate_target_lang": None}, "en"),
        ({"translate_target_lang": ""}, "en"),
        ({"translate_target_lang": "fr"}, "fr"),
        ({"translate_target_lang": 0}, "en"),
    ],
)
def test_target_lang(values, expected) -> None:
    assert _make_bridge(_FakeSettings(values))._target_lang() == expected


def test_target_lang_raising_settings_defaults_en() -> None:
    bridge = _make_bridge(_FakeSettings(get_error=RuntimeError("nope")))
    assert bridge._target_lang() == "en"


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({}, []),
        ({"translate_site_exceptions": None}, []),
        ({"translate_site_exceptions": ("a.fr", "b.fr")}, ["a.fr", "b.fr"]),
        ({"translate_site_exceptions": ["a.fr"]}, ["a.fr"]),
    ],
)
def test_site_exceptions(values, expected) -> None:
    assert _make_bridge(_FakeSettings(values))._site_exceptions() == expected


def test_site_exceptions_raising_settings_is_empty() -> None:
    bridge = _make_bridge(_FakeSettings(get_error=RuntimeError("nope")))
    assert bridge._site_exceptions() == []


# ── translate_bridge: detectOffer ─────────────────────────────────────


def test_detect_offer_happy_path_emits_decision_json() -> None:
    bridge = _make_bridge()
    seen: list[tuple] = []
    bridge.offerDecide.connect(lambda *a: seen.append(a))
    bridge.detectOffer("tok-1", "fr", FRENCH, "example.fr")
    assert len(bridge.offerDecide.emitted) == 1
    token, payload = bridge.offerDecide.emitted[0]
    assert token == "tok-1"
    decision = json.loads(payload)
    assert decision["offer"] is True
    assert decision["source"] == "fr"
    assert decision["target"] == "en"
    assert seen == bridge.offerDecide.emitted


def test_detect_offer_site_exception_applies_on_matching_host() -> None:
    settings = _FakeSettings({"translate_site_exceptions": ["example.fr"]})
    bridge = _make_bridge(settings)
    bridge.detectOffer("tok", "fr", FRENCH, "example.fr")
    decision = json.loads(bridge.offerDecide.emitted[0][1])
    assert decision["offer"] is False
    assert decision["reason"] == "site-exception"


def test_detect_offer_spoofed_host_is_blanked_so_exception_cannot_mute() -> None:
    # A page claiming a foreign host must not trigger that host's exception
    # (nor offer for it): the bridge blanks the claimed host on mismatch.
    settings = _FakeSettings({"translate_site_exceptions": ["example.fr"]})
    bridge = _make_bridge(settings, url="https://example.fr/page")
    bridge.detectOffer("tok", "fr", FRENCH, "other.fr")
    decision = json.loads(bridge.offerDecide.emitted[0][1])
    assert decision["offer"] is True


def test_detect_offer_normalizes_claimed_host_and_token() -> None:
    settings = _FakeSettings({"translate_site_exceptions": ["example.fr"]})
    bridge = _make_bridge(settings, url="https://EXAMPLE.fr/")
    bridge.detectOffer(42, "fr", FRENCH, "  Example.FR ")
    token, payload = bridge.offerDecide.emitted[0]
    assert token == "42"
    assert json.loads(payload)["reason"] == "site-exception"


def test_detect_offer_short_sample_is_honest_no_offer() -> None:
    bridge = _make_bridge()
    bridge.detectOffer("tok", "fr", "salut", "example.fr")
    decision = json.loads(bridge.offerDecide.emitted[0][1])
    assert decision["offer"] is False
    assert decision["reason"] == "not-enough-text"


def test_detect_offer_uses_configured_target() -> None:
    settings = _FakeSettings({"translate_target_lang": "de"})
    bridge = _make_bridge(settings)
    bridge.detectOffer("tok", "fr", FRENCH, "example.fr")
    decision = json.loads(bridge.offerDecide.emitted[0][1])
    assert decision["target"] == "de"


# ── translate_bridge: neverForSite ────────────────────────────────────


def test_never_for_site_persists_normalized_host() -> None:
    settings = _FakeSettings()
    bridge = _make_bridge(settings, url="https://Example.FR/x")
    bridge.neverForSite("tok", "  Example.FR ")
    assert settings.set_calls == [("translate_site_exceptions", ["example.fr"])]
    assert settings.values["translate_site_exceptions"] == ["example.fr"]


def test_never_for_site_appends_to_existing_exceptions() -> None:
    settings = _FakeSettings({"translate_site_exceptions": ["a.fr"]})
    _make_bridge(settings).neverForSite("tok", "example.fr")
    assert settings.values["translate_site_exceptions"] == ["a.fr", "example.fr"]


def test_never_for_site_already_present_is_noop() -> None:
    settings = _FakeSettings({"translate_site_exceptions": ["example.fr"]})
    _make_bridge(settings).neverForSite("tok", "example.fr")
    assert settings.set_calls == []


@pytest.mark.parametrize("claimed", ["other.fr", "", None, "   "])
def test_never_for_site_mismatch_or_empty_is_noop(claimed) -> None:
    settings = _FakeSettings()
    _make_bridge(settings).neverForSite("tok", claimed)
    assert settings.set_calls == []


def test_never_for_site_set_failure_is_suppressed() -> None:
    settings = _FakeSettings(set_error=RuntimeError("disk full"))
    _make_bridge(settings).neverForSite("tok", "example.fr")  # must not raise
    assert settings.set_calls == [("translate_site_exceptions", ["example.fr"])]


def test_never_for_site_when_settings_get_raises_still_persists() -> None:
    settings = _FakeSettings(get_error=RuntimeError("nope"))
    _make_bridge(settings).neverForSite("tok", "example.fr")
    assert settings.set_calls == [("translate_site_exceptions", ["example.fr"])]


# ── translate_bridge: translateRequest ────────────────────────────────


class _SyncThread:
    """Runs the worker inline so emissions are synchronous/deterministic."""

    def __init__(self, target=None, name=None, daemon=None, **kwargs) -> None:
        self._target = target

    def start(self) -> None:
        self._target()


@pytest.fixture
def sync_worker(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(threading, "Thread", _SyncThread)


def _install_fake_translate(monkeypatch, *, results=None, error=None, captured=None):
    def fake(texts, target, source="auto"):
        if captured is not None:
            captured.append((list(texts), target, source))
        if error is not None:
            raise error
        return list(results) if results is not None else [f"T:{t}" for t in texts]

    monkeypatch.setattr(tb, "translate_texts", fake)
    return fake


@pytest.mark.parametrize("payload", ["not-json", "{", "123", "null", "[1,2"])
def test_translate_request_bad_json(payload, monkeypatch) -> None:
    _install_fake_translate(monkeypatch)
    bridge = _make_bridge()
    bridge.translateRequest("tok", "fr", "en", payload)
    assert bridge.translateFailed.emitted == [("tok", "Bad translation request.")]
    assert bridge.pageTranslated.emitted == []
    assert bridge._pending == set()


@pytest.mark.parametrize("payload", ["[]", "", None, "{}"])
def test_translate_request_nothing_to_translate(payload, monkeypatch, sync_worker) -> None:
    _install_fake_translate(monkeypatch)
    bridge = _make_bridge()
    bridge.translateRequest("tok", "fr", "en", payload)
    assert bridge.translateFailed.emitted == [("tok", "Nothing to translate on this page.")]
    assert bridge._pending == set()


def test_translate_request_success_emits_unicode_json(monkeypatch, sync_worker) -> None:
    captured: list = []
    _install_fake_translate(monkeypatch, results=["café fermé", "le chat"], captured=captured)
    bridge = _make_bridge()
    bridge.translateRequest("tok", "fr", "en", json.dumps(["bonjour fermé", "le chat"]))
    assert captured == [(["bonjour fermé", "le chat"], "en", "fr")]
    token, payload = bridge.pageTranslated.emitted[0]
    assert token == "tok"
    # ensure_ascii=False: the accent travels literally, not as a \u escape.
    assert "café" in payload
    assert json.loads(payload) == ["café fermé", "le chat"]
    assert bridge._pending == {"tok"}


def test_translate_request_target_forced_to_configured(monkeypatch, sync_worker) -> None:
    captured: list = []
    _install_fake_translate(monkeypatch, captured=captured)
    settings = _FakeSettings({"translate_target_lang": "de"})
    bridge = _make_bridge(settings)
    bridge.translateRequest("tok", "fr", "es", '["hola"]')
    bridge.translateRequest("tok2", "fr", " DE ", '["hola"]')
    assert [call[1] for call in captured] == ["de", "de"]


@pytest.mark.parametrize(("source", "expected"), [("fr", "fr"), ("", "auto"), (None, "auto")])
def test_translate_request_source_defaults_to_auto(
    source, expected, monkeypatch, sync_worker
) -> None:
    captured: list = []
    _install_fake_translate(monkeypatch, captured=captured)
    _make_bridge().translateRequest("tok", source, "en", '["bonjour"]')
    assert captured[0][2] == expected


def test_translate_request_coerces_scalars_to_strings(monkeypatch, sync_worker) -> None:
    captured: list = []
    _install_fake_translate(monkeypatch, captured=captured)
    _make_bridge().translateRequest("tok", "fr", "en", "[1, 2.5, null, true]")
    assert captured[0][0] == ["1", "2.5", "None", "True"]


def test_translate_request_caps_texts_at_1500(monkeypatch, sync_worker) -> None:
    captured: list = []
    _install_fake_translate(monkeypatch, captured=captured)
    payload = json.dumps([f"t{i}" for i in range(1600)])
    _make_bridge().translateRequest("tok", "fr", "en", payload)
    assert len(captured[0][0]) == 1500
    assert captured[0][0][0] == "t0"
    assert captured[0][0][-1] == "t1499"


def test_translate_request_remembers_token_before_worker(monkeypatch, sync_worker) -> None:
    bridge = _make_bridge()
    seen_pending: list = []

    def fake(texts, target, source="auto"):
        seen_pending.append(set(bridge._pending))
        return ["ok"]

    monkeypatch.setattr(tb, "translate_texts", fake)
    bridge.translateRequest("tok-x", "fr", "en", '["bonjour"]')
    assert seen_pending == [{"tok-x"}]


def test_translate_request_translate_error_broadcasts_message(monkeypatch, sync_worker) -> None:
    error = TranslateError("The free translation service is rate-limiting us.", "rate-limit")
    _install_fake_translate(monkeypatch, error=error)
    bridge = _make_bridge()
    bridge.translateRequest(7, "fr", "en", '["bonjour"]')
    assert bridge.translateFailed.emitted == [
        ("7", "The free translation service is rate-limiting us.")
    ]
    assert bridge.pageTranslated.emitted == []
    assert bridge._pending == {"7"}


def test_translate_request_generic_error_is_honest(monkeypatch, sync_worker) -> None:
    _install_fake_translate(monkeypatch, error=RuntimeError("boom"))
    bridge = _make_bridge()
    bridge.translateRequest("tok", "fr", "en", '["bonjour"]')
    assert bridge.translateFailed.emitted == [("tok", "Translation failed: boom")]


def test_translate_request_runs_on_real_thread(monkeypatch) -> None:
    """Without the sync fixture the worker really runs on its own thread."""
    _install_fake_translate(monkeypatch, results=["salut"])
    bridge = _make_bridge()
    bridge.translateRequest("tok", "fr", "en", '["hello"]')
    assert _wait_until(lambda: bool(bridge.pageTranslated.emitted))
    token, payload = bridge.pageTranslated.emitted[0]
    assert token == "tok"
    assert json.loads(payload) == ["salut"]


# ── translate_bridge: install / bridge() ──────────────────────────────


def test_bridge_is_none_before_install() -> None:
    assert tb.bridge() is None


def test_install_registers_object_and_factory() -> None:
    settings = _FakeSettings()
    channel = _FakeChannel()
    assert tb.install(settings, lambda: "https://home.example/", channel) is True
    bridge = tb.bridge()
    assert isinstance(bridge, TranslateBridge)
    assert bridge._settings is settings
    assert channel.objects == {"ltranslate": bridge}
    assert callable(autofill_mod._page_factories["ltranslate"])


def test_install_second_call_short_circuits() -> None:
    first_channel, second_channel = _FakeChannel(), _FakeChannel(error=RuntimeError("boom"))
    assert tb.install(_FakeSettings(), lambda: "", first_channel) is True
    installed = tb.bridge()
    assert tb.install(_FakeSettings(), lambda: "", second_channel) is True
    assert tb.bridge() is installed
    assert second_channel.objects == {}


def test_install_factory_binds_page_url_and_parent() -> None:
    tb.install(_FakeSettings(), lambda: "", _FakeChannel())
    factory = autofill_mod._page_factories["ltranslate"]
    parent = _QtObjectStub()
    page_bridge = factory(_FakePage("https://site.example/page"), parent)
    assert isinstance(page_bridge, TranslateBridge)
    assert page_bridge._current_url() == "https://site.example/page"
    assert page_bridge._active_host() == "site.example"
    _assert_parent(page_bridge, parent)


@pytest.mark.parametrize(
    ("page", "expected_url"),
    [
        (SimpleNamespace(), ""),
        (SimpleNamespace(url="https://string.example/"), ""),
        (_FakePage(url_error=RuntimeError("no url")), ""),
        (_FakePage(url_text=None), ""),
        (_FakePage(bad_url=True), ""),
    ],
)
def test_install_factory_page_url_fallbacks(page, expected_url) -> None:
    tb.install(_FakeSettings(), lambda: "", _FakeChannel())
    factory = autofill_mod._page_factories["ltranslate"]
    page_bridge = factory(page, _QtObjectStub())
    assert page_bridge._current_url() == expected_url
    assert page_bridge._active_host() == ""


def test_install_register_object_failure_returns_false() -> None:
    channel = _FakeChannel(error=RuntimeError("no channel"))
    assert tb.install(_FakeSettings(), lambda: "", channel) is False
    # No half-installed singleton: a retry must be able to register again.
    assert tb.bridge() is None


def test_install_factory_registration_failure_returns_false(monkeypatch) -> None:
    def boom(name, factory) -> None:
        raise RuntimeError("registry boom")

    monkeypatch.setattr(autofill_mod, "register_page_factory", boom)
    assert tb.install(_FakeSettings(), lambda: "", _FakeChannel()) is False
    assert tb.bridge() is None


# ── pip_bridge ─────────────────────────────────────────────────────────


def _make_pip_bridge(open_result=True):
    opened: list[dict] = []
    notes: list[str] = []

    def open_media(decision):
        opened.append(decision)
        return open_result

    return PipBridge(open_media, notes.append), opened, notes


def test_pip_init_stores_callbacks_and_parent() -> None:
    parent = _QtObjectStub()
    bridge, _, _ = _make_pip_bridge()
    _assert_parent(bridge, None)
    with_parent = PipBridge(lambda d: True, lambda m: None, parent=parent)
    _assert_parent(with_parent, parent)


def test_pop_out_direct_success_opens_and_emits() -> None:
    bridge, opened, notes = _make_pip_bridge()
    info = json.dumps({"title": "My video", "current_time": 12.5})
    bridge.popOut("tok", "https://cdn.example/v.mp4", "https://site.example/watch", info)
    assert notes == []
    assert bridge.pipOpened.emitted == [("tok",)]
    (decision,) = opened
    assert decision["kind"] == "direct"
    assert decision["url"] == "https://cdn.example/v.mp4"
    assert decision["start"] == 12.5
    assert decision["title"] == "My video"


def test_pop_out_title_defaults_and_truncates() -> None:
    for info, expected in (
        ({}, "Pop-out video"),
        ({"title": None}, "Pop-out video"),
        ({"title": ""}, "Pop-out video"),
        ({"title": 0}, "Pop-out video"),
        ({"title": 123}, "123"),
        ({"title": "x" * 200}, "x" * 80),
    ):
        bridge, opened, _ = _make_pip_bridge()
        bridge.popOut("tok", "https://cdn.example/v.mp4", "", json.dumps(info))
        assert opened[0]["title"] == expected, info


@pytest.mark.parametrize(
    ("src", "page_url", "expected_note"),
    [
        (
            "blob:https://vimeo.example/abc",
            "https://vimeo.example/watch",
            "This video uses a media-source stream that can't be "
            "popped out — only direct video links and YouTube pages can.",
        ),
        ("", "https://site.example/", "This video has no playable source to pop out."),
        (None, "", "This video has no playable source to pop out."),
        (
            "ftp://cdn.example/v.mp4",
            "",
            "This video's source can't be re-embedded in a pop-out window.",
        ),
    ],
)
def test_pop_out_refusals_notify_without_opening(src, page_url, expected_note) -> None:
    bridge, opened, notes = _make_pip_bridge()
    bridge.popOut("tok", src, page_url, "{}")
    assert opened == []
    assert notes == [expected_note]
    assert bridge.pipOpened.emitted == []


def test_pop_out_open_failure_notifies_honestly() -> None:
    bridge, opened, notes = _make_pip_bridge(open_result=False)
    bridge.popOut("tok", "https://cdn.example/v.mp4", "", "{}")
    assert len(opened) == 1
    assert notes == ["The pop-out window couldn't open this video."]
    assert bridge.pipOpened.emitted == []


@pytest.mark.parametrize("result", [1, "opened", object()])
def test_pop_out_truthy_open_result_emits(result) -> None:
    bridge, _, notes = _make_pip_bridge(open_result=result)
    bridge.popOut(9, "https://cdn.example/v.mp4", "", "{}")
    assert bridge.pipOpened.emitted == [("9",)]
    assert notes == []


@pytest.mark.parametrize("payload", ["not-json", "{", ""])
def test_pop_out_bad_json_info_falls_back_to_defaults(payload) -> None:
    bridge, opened, notes = _make_pip_bridge()
    bridge.popOut("tok", "https://cdn.example/v.mp4", "https://site.example/", payload)
    assert notes == []
    assert opened[0]["title"] == "Pop-out video"
    assert opened[0]["start"] == 0.0
    assert bridge.pipOpened.emitted == [("tok",)]


def test_pop_out_none_json_info_falls_back_to_defaults() -> None:
    bridge, opened, _ = _make_pip_bridge()
    bridge.popOut("tok", "https://cdn.example/v.mp4", "", None)
    assert opened[0]["kind"] == "direct"


@pytest.mark.parametrize(
    ("current_time", "expected_start"),
    [("abc", 0.0), ("-5", 0.0), (None, 0.0), ("12.5", 12.5), (7, 7.0), (0, 0.0)],
)
def test_pop_out_current_time_coercion(current_time, expected_start) -> None:
    bridge, opened, _ = _make_pip_bridge()
    info = json.dumps({"current_time": current_time})
    bridge.popOut("tok", "https://cdn.example/v.mp4", "", info)
    assert opened[0]["start"] == expected_start


def test_pop_out_youtube_blob_uses_info_page_url_fallback() -> None:
    bridge, opened, notes = _make_pip_bridge()
    info = json.dumps(
        {"page_url": "https://www.youtube.com/watch?v=abc123XYZ&x=1", "current_time": 30.9}
    )
    bridge.popOut("tok", "blob:https://www.youtube.com/xyz", "", info)
    assert notes == []
    (decision,) = opened
    assert decision["kind"] == "embed"
    assert "/embed/abc123XYZ" in decision["url"]
    assert "start=30" in decision["url"]
    assert decision["start"] == 30
    assert bridge.pipOpened.emitted == [("tok",)]


def test_pop_out_page_url_param_wins_over_info() -> None:
    # Param is a YouTube watch page, info claims a foreign page -> embed.
    bridge, opened, _ = _make_pip_bridge()
    info = json.dumps({"page_url": "https://vimeo.example/watch?v=nope"})
    bridge.popOut("tok", "blob:x", "https://m.youtube.com/watch?v=def456", info)
    assert opened[0]["kind"] == "embed"
    # Param is foreign, info claims YouTube -> the param wins -> refuse.
    bridge2, opened2, notes2 = _make_pip_bridge()
    bridge2.popOut("tok", "blob:x", "https://vimeo.example/watch", info.replace("vimeo", "youtube"))
    assert opened2 == []
    assert notes2 != []


@pytest.mark.parametrize("payload", ["[1,2]", "123", '"just a string"'])
def test_pop_out_non_dict_json_info_degrades_to_defaults(payload) -> None:
    # popOut guards json.loads AND the decoded shape: a JSON list/scalar
    # is treated as {} instead of raising AttributeError out of the slot.
    bridge, opened, notes = _make_pip_bridge()
    bridge.popOut("tok", "https://cdn.example/v.mp4", "", payload)
    assert len(opened) == 1
    assert opened[0]["url"] == "https://cdn.example/v.mp4"
    assert notes == []
    assert bridge.pipOpened.emitted == [("tok",)]


def test_pop_out_strips_src_whitespace() -> None:
    bridge, opened, _ = _make_pip_bridge()
    bridge.popOut("tok", "  https://cdn.example/v.mp4  ", "", "{}")
    assert opened[0]["url"] == "https://cdn.example/v.mp4"


# ── pip_bridge: install / bridge() ────────────────────────────────────


def test_pip_bridge_is_none_before_install() -> None:
    assert pb.bridge() is None


def test_pip_install_registers_object_and_factory() -> None:
    opened: list = []
    notes: list = []
    channel = _FakeChannel()
    assert pb.install(channel, lambda d: opened.append(d) or True, notes.append) is True
    bridge = pb.bridge()
    assert isinstance(bridge, PipBridge)
    assert channel.objects == {"lpip": bridge}
    factory = autofill_mod._page_factories["lpip"]
    parent = _QtObjectStub()
    per_page = factory(SimpleNamespace(), parent)
    assert isinstance(per_page, PipBridge)
    _assert_parent(per_page, parent)
    per_page.popOut("tok", "https://cdn.example/v.mp4", "", "{}")
    assert len(opened) == 1
    assert per_page.pipOpened.emitted == [("tok",)]


def test_pip_install_second_call_short_circuits() -> None:
    assert pb.install(_FakeChannel(), lambda d: True, lambda m: None) is True
    installed = pb.bridge()
    second = _FakeChannel(error=RuntimeError("boom"))
    assert pb.install(second, lambda d: False, lambda m: None) is True
    assert pb.bridge() is installed
    assert second.objects == {}


def test_pip_install_register_object_failure_returns_false() -> None:
    channel = _FakeChannel(error=RuntimeError("no channel"))
    assert pb.install(channel, lambda d: True, lambda m: None) is False
    # No half-installed singleton: a retry must be able to register again.
    assert pb.bridge() is None


def test_pip_install_factory_registration_failure_returns_false(monkeypatch) -> None:
    def boom(name, factory) -> None:
        raise RuntimeError("registry boom")

    monkeypatch.setattr(autofill_mod, "register_page_factory", boom)
    assert pb.install(_FakeChannel(), lambda d: True, lambda m: None) is False
    assert pb.bridge() is None


# ── first_run_setup ────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _clean_frs_env(monkeypatch: pytest.MonkeyPatch):
    for name in (frs.SETUP_ENV_SKIP, frs.SETUP_ENV_GROUPS, frs.SETUP_ENV_FORCE):
        monkeypatch.delenv(name, raising=False)
    yield


def test_frs_constants() -> None:
    assert frs.MARKER_NAME == ".first-run-setup"
    assert frs.DEFAULT_GROUPS == "core,free,ollama"
    assert frs.SETUP_ENV_SKIP == "LUCKYD_SKIP_FIRST_RUN_SETUP"
    assert frs.SETUP_ENV_GROUPS == "LUCKYD_FIRST_RUN_GROUPS"
    assert frs.SETUP_ENV_FORCE == "LUCKYD_FORCE_FIRST_RUN_SETUP"


def test_app_dir_unfrozen_is_source_browser_dir(monkeypatch) -> None:
    monkeypatch.delattr(sys, "frozen", raising=False)
    expected = Path(frs.__file__).resolve().parent.parent
    assert frs.app_dir() == expected


def test_app_dir_frozen_is_exe_dir(tmp_path, monkeypatch) -> None:
    exe = tmp_path / "subdir" / "LuckyDBrowser.exe"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    assert frs.app_dir() == exe.resolve().parent


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (None, True),
        ("1", True),
        ("0", False),
        ("0\n", False),
        (" 0 ", False),
        ("00", True),
        ("", True),
        ("garbage", True),
        ("1\n", True),
    ],
)
def test_marker_enabled_content(tmp_path, monkeypatch, content, expected) -> None:
    monkeypatch.setattr(frs, "app_dir", lambda: tmp_path)
    if content is not None:
        (tmp_path / frs.MARKER_NAME).write_text(content, encoding="utf-8")
    assert frs.marker_enabled() is expected


def test_marker_enabled_directory_marker_is_on(tmp_path, monkeypatch) -> None:
    (tmp_path / frs.MARKER_NAME).mkdir()
    monkeypatch.setattr(frs, "app_dir", lambda: tmp_path)
    assert frs.marker_enabled() is True


def test_marker_enabled_app_dir_failure_is_on(monkeypatch) -> None:
    def boom() -> Path:
        raise RuntimeError("no app dir")

    monkeypatch.setattr(frs, "app_dir", boom)
    assert frs.marker_enabled() is True


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1", True),
        ("true", True),
        ("TRUE", True),
        ("yes", True),
        (" on ", True),
        ("0", False),
        ("false", False),
        ("", False),
        ("2", False),
        ("onward", False),
    ],
)
def test_env_on_values(monkeypatch, value, expected) -> None:
    monkeypatch.setenv("LUCKYD_TEST_ENV_FLAG", value)
    assert frs._env_on("LUCKYD_TEST_ENV_FLAG") is expected


def test_env_on_missing_is_off(monkeypatch) -> None:
    monkeypatch.delenv("LUCKYD_TEST_ENV_FLAG", raising=False)
    assert frs._env_on("LUCKYD_TEST_ENV_FLAG") is False


def _frs_enabled_setup(tmp_path, monkeypatch, *, marker_content=None):
    if marker_content is not None:
        (tmp_path / frs.MARKER_NAME).write_text(marker_content, encoding="utf-8")
    monkeypatch.setattr(frs, "app_dir", lambda: tmp_path)


def test_enabled_happy_path(tmp_path, monkeypatch) -> None:
    _frs_enabled_setup(tmp_path, monkeypatch)
    assert frs.enabled(_FakeSettings()) is True
    assert (
        frs.enabled(_FakeSettings({"first_run_setup": True, "first_run_setup_done": False})) is True
    )


def test_enabled_skip_env_wins(tmp_path, monkeypatch) -> None:
    _frs_enabled_setup(tmp_path, monkeypatch)
    monkeypatch.setenv(frs.SETUP_ENV_SKIP, "1")
    assert frs.enabled(_FakeSettings()) is False


@pytest.mark.parametrize(
    "values",
    [
        {"first_run_setup": False},
        {"first_run_setup": 0},
        {"first_run_setup": ""},
        {"first_run_setup": None},
        {"first_run_setup_done": True},
        {"first_run_setup_done": 1},
    ],
)
def test_enabled_settings_gates(tmp_path, monkeypatch, values) -> None:
    _frs_enabled_setup(tmp_path, monkeypatch)
    assert frs.enabled(_FakeSettings(values)) is False


def test_enabled_raising_settings_is_off() -> None:
    assert frs.enabled(_FakeSettings(get_error=RuntimeError("nope"))) is False


def test_enabled_none_settings_is_off() -> None:
    assert frs.enabled(None) is False


def test_enabled_marker_opt_out(tmp_path, monkeypatch) -> None:
    _frs_enabled_setup(tmp_path, monkeypatch, marker_content="0")
    assert frs.enabled(_FakeSettings()) is False


def _bootstrap_tree(tmp_path, monkeypatch):
    """Fake install layout: app dir + module location, nothing created yet."""
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    module_file = tmp_path / "src" / "browser_core" / "first_run_setup.py"
    monkeypatch.setattr(frs, "app_dir", lambda: app_dir)
    monkeypatch.setattr(frs, "__file__", str(module_file))
    return app_dir, module_file


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# fake bootstrap", encoding="utf-8")
    return path


def test_bootstrap_path_candidate_in_app_dir(tmp_path, monkeypatch) -> None:
    app_dir, _ = _bootstrap_tree(tmp_path, monkeypatch)
    candidate = _touch(app_dir / "LuckyD-Bootstrap.ps1")
    assert frs.bootstrap_path() == candidate


def test_bootstrap_path_candidate_under_app_browser_installer(tmp_path, monkeypatch) -> None:
    app_dir, _ = _bootstrap_tree(tmp_path, monkeypatch)
    candidate = _touch(app_dir / "browser" / "installer" / "LuckyD-Bootstrap.ps1")
    assert frs.bootstrap_path() == candidate


def test_bootstrap_path_candidate_beside_source_tree(tmp_path, monkeypatch) -> None:
    _, module_file = _bootstrap_tree(tmp_path, monkeypatch)
    candidate = _touch(module_file.parent.parent / "installer" / "LuckyD-Bootstrap.ps1")
    assert frs.bootstrap_path() == candidate.resolve()


def test_bootstrap_path_candidate_four(tmp_path, monkeypatch) -> None:
    _, module_file = _bootstrap_tree(tmp_path, monkeypatch)
    candidate = _touch(
        module_file.resolve().parent.parent.parent
        / "browser"
        / "installer"
        / "LuckyD-Bootstrap.ps1"
    )
    assert frs.bootstrap_path() == candidate.resolve()


def test_bootstrap_path_none_when_missing(tmp_path, monkeypatch) -> None:
    _bootstrap_tree(tmp_path, monkeypatch)
    assert frs.bootstrap_path() is None


def test_bootstrap_path_first_candidate_wins(tmp_path, monkeypatch) -> None:
    app_dir, _ = _bootstrap_tree(tmp_path, monkeypatch)
    first = _touch(app_dir / "LuckyD-Bootstrap.ps1")
    _touch(app_dir / "browser" / "installer" / "LuckyD-Bootstrap.ps1")
    assert frs.bootstrap_path() == first


def test_bootstrap_path_skips_directories(tmp_path, monkeypatch) -> None:
    app_dir, _ = _bootstrap_tree(tmp_path, monkeypatch)
    (app_dir / "LuckyD-Bootstrap.ps1").mkdir()
    assert frs.bootstrap_path() is None


def test_bootstrap_path_oserror_falls_through(tmp_path, monkeypatch) -> None:
    app_dir, _ = _bootstrap_tree(tmp_path, monkeypatch)
    first = app_dir / "LuckyD-Bootstrap.ps1"
    second = _touch(app_dir / "browser" / "installer" / "LuckyD-Bootstrap.ps1")
    real_is_file = Path.is_file

    def flaky(self) -> bool:
        if str(self) == str(first):
            raise OSError("stat boom")
        return real_is_file(self)

    monkeypatch.setattr(Path, "is_file", flaky)
    assert frs.bootstrap_path() == second


def _powershell_tree(tmp_path) -> Path:
    exe = tmp_path / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"fake")
    return exe


def test_powershell_path_found(tmp_path, monkeypatch) -> None:
    exe = _powershell_tree(tmp_path)
    monkeypatch.setenv("SYSTEMROOT", str(tmp_path))
    assert frs.powershell_path() == exe


def test_powershell_path_missing(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("SYSTEMROOT", str(tmp_path))
    assert frs.powershell_path() is None


def test_powershell_path_directory_is_missing(tmp_path, monkeypatch) -> None:
    exe = tmp_path / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    exe.mkdir(parents=True)
    monkeypatch.setenv("SYSTEMROOT", str(tmp_path))
    assert frs.powershell_path() is None


def test_powershell_path_oserror_is_none(tmp_path, monkeypatch) -> None:
    exe = _powershell_tree(tmp_path)
    monkeypatch.setenv("SYSTEMROOT", str(tmp_path))
    real_is_file = Path.is_file

    def flaky(self) -> bool:
        if self.name == "powershell.exe":
            raise OSError("stat boom")
        return real_is_file(self)

    monkeypatch.setattr(Path, "is_file", flaky)
    assert frs.powershell_path() is None
    assert exe.name == "powershell.exe"


def test_powershell_path_unset_systemroot_never_crashes(monkeypatch) -> None:
    monkeypatch.delenv("SYSTEMROOT", raising=False)
    result = frs.powershell_path()
    # On Windows the default C:\Windows path may really exist; on POSIX the
    # literal relative path cannot. Either way: None or the exe path.
    assert result is None or result.name == "powershell.exe"


# ── first_run_setup: launch ────────────────────────────────────────────


class _FakePopen:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[tuple] = []
        self._error = error

    def __call__(self, command, cwd=None, creationflags=None):
        self.calls.append((list(command), cwd, creationflags))
        if self._error is not None:
            raise self._error
        return object()


def _launch_setup(
    tmp_path,
    monkeypatch,
    *,
    enabled_result=True,
    frozen=True,
    with_script=True,
    with_powershell=True,
    popen_error=None,
):
    script = tmp_path / "pkg" / "LuckyD-Bootstrap.ps1"
    if with_script:
        _touch(script)
    powershell = tmp_path / "pwsh" / "powershell.exe"
    monkeypatch.setattr(frs, "enabled", lambda settings: enabled_result)
    monkeypatch.setattr(frs, "bootstrap_path", lambda: script if with_script else None)
    monkeypatch.setattr(frs, "powershell_path", lambda: powershell if with_powershell else None)
    if frozen:
        monkeypatch.setattr(sys, "frozen", True, raising=False)
    else:
        monkeypatch.delattr(sys, "frozen", raising=False)
    popen = _FakePopen(error=popen_error)
    monkeypatch.setattr(frs.subprocess, "Popen", popen)
    return popen, script, powershell


def test_launch_disabled_gate(tmp_path, monkeypatch) -> None:
    popen, _, _ = _launch_setup(tmp_path, monkeypatch, enabled_result=False)
    assert frs.launch_first_run_setup(_FakeSettings()) is False
    assert popen.calls == []


def test_launch_unfrozen_without_force_is_skipped(tmp_path, monkeypatch) -> None:
    popen, _, _ = _launch_setup(tmp_path, monkeypatch, frozen=False)
    assert frs.launch_first_run_setup(_FakeSettings()) is False
    assert popen.calls == []


def test_launch_unfrozen_with_force_env_proceeds(tmp_path, monkeypatch) -> None:
    popen, _, _ = _launch_setup(tmp_path, monkeypatch, frozen=False)
    monkeypatch.setenv(frs.SETUP_ENV_FORCE, "yes")
    assert frs.launch_first_run_setup(_FakeSettings()) is True
    assert len(popen.calls) == 1


def test_launch_missing_bootstrap_is_noop(tmp_path, monkeypatch) -> None:
    popen, _, _ = _launch_setup(tmp_path, monkeypatch, with_script=False)
    assert frs.launch_first_run_setup(_FakeSettings()) is False
    assert popen.calls == []


def test_launch_missing_powershell_is_noop(tmp_path, monkeypatch) -> None:
    popen, _, _ = _launch_setup(tmp_path, monkeypatch, with_powershell=False)
    assert frs.launch_first_run_setup(_FakeSettings()) is False
    assert popen.calls == []


def test_launch_success_command_and_settings(tmp_path, monkeypatch) -> None:
    popen, script, powershell = _launch_setup(tmp_path, monkeypatch)
    monkeypatch.setenv(frs.SETUP_ENV_GROUPS, "  core,ollama  ")
    settings = _FakeSettings({"first_run_setup_groups": "from-settings"})
    assert frs.launch_first_run_setup(settings) is True
    ((command, cwd, creationflags),) = popen.calls
    assert command == [
        str(powershell),
        "-NoProfile",
        "-ExecutionPolicy",
        "RemoteSigned",
        "-File",
        str(script),
        "-Groups",
        "core,ollama",
    ]
    assert cwd == str(script.parent)
    assert creationflags == getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    assert settings.set_calls == [
        ("first_run_setup_done", True),
        ("first_run_setup_groups", "core,ollama"),
    ]


@pytest.mark.parametrize(
    ("env_groups", "settings_value", "expected"),
    [
        ("env-groups", "settings-groups", "env-groups"),
        ("", "settings-groups", "settings-groups"),
        ("   ", "settings-groups", "settings-groups"),
        ("", "", frs.DEFAULT_GROUPS),
        (None, None, frs.DEFAULT_GROUPS),
        ("  spaced  ", "settings-groups", "spaced"),
    ],
)
def test_launch_groups_precedence(
    tmp_path, monkeypatch, env_groups, settings_value, expected
) -> None:
    popen, _, _ = _launch_setup(tmp_path, monkeypatch)
    if env_groups is None:
        monkeypatch.delenv(frs.SETUP_ENV_GROUPS, raising=False)
    else:
        monkeypatch.setenv(frs.SETUP_ENV_GROUPS, env_groups)
    values = {} if settings_value is None else {"first_run_setup_groups": settings_value}
    assert frs.launch_first_run_setup(_FakeSettings(values)) is True
    ((command, _, _),) = popen.calls
    assert command[-1] == expected


def test_launch_popen_failure_returns_false_and_marks_nothing(tmp_path, monkeypatch) -> None:
    popen, _, _ = _launch_setup(tmp_path, monkeypatch, popen_error=OSError("cannot spawn"))
    settings = _FakeSettings()
    assert frs.launch_first_run_setup(settings) is False
    assert len(popen.calls) == 1
    assert settings.set_calls == []
    assert "first_run_setup_done" not in settings.values


def test_launch_settings_set_failure_still_reports_launched(tmp_path, monkeypatch) -> None:
    popen, _, _ = _launch_setup(tmp_path, monkeypatch)
    settings = _FakeSettings(set_error=RuntimeError("readonly"))
    assert frs.launch_first_run_setup(settings) is True
    assert len(popen.calls) == 1
    # First set raised, so the groups set was never attempted (same try).
    assert settings.set_calls == [("first_run_setup_done", True)]


def test_launch_groups_settings_failure_falls_back_to_default(tmp_path, monkeypatch) -> None:
    # launch_first_run_setup promises "Never raises": a failing
    # settings.get for the groups key falls back to DEFAULT_GROUPS.
    popen, _, _ = _launch_setup(tmp_path, monkeypatch)
    settings = _FakeSettings(get_error=RuntimeError("groups boom"))
    assert frs.launch_first_run_setup(settings) is True
    assert len(popen.calls) == 1
    assert popen.calls[0][0][-1] == frs.DEFAULT_GROUPS


def test_launch_integration_real_enabled_gate(tmp_path, monkeypatch) -> None:
    # Real enabled()/marker logic, fake process spawn.
    monkeypatch.setattr(frs, "app_dir", lambda: tmp_path)
    script = _touch(tmp_path / "LuckyD-Bootstrap.ps1")
    powershell = tmp_path / "powershell.exe"
    monkeypatch.setattr(frs, "bootstrap_path", lambda: script)
    monkeypatch.setattr(frs, "powershell_path", lambda: powershell)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    popen = _FakePopen()
    monkeypatch.setattr(frs.subprocess, "Popen", popen)

    settings = _FakeSettings()
    assert frs.launch_first_run_setup(settings) is True
    assert settings.values["first_run_setup_done"] is True
    assert len(popen.calls) == 1

    # Already done -> real enabled() refuses, nothing spawns.
    popen.calls.clear()
    assert frs.launch_first_run_setup(settings) is False
    assert popen.calls == []

    # Skip env wins over everything.
    popen.calls.clear()
    monkeypatch.setenv(frs.SETUP_ENV_SKIP, "true")
    assert frs.launch_first_run_setup(_FakeSettings()) is False
    assert popen.calls == []
