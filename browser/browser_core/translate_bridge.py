"""Translate bridge: the page-side half of in-page translation.

A QWebChannel object registered as ``ltranslate`` on the SAME private
per-page channel as autofill (installed by BrowserApp — see
browser_app._install_autofill). The built-in userscript
(assets/userscripts/translate-offer.user.js) talks to it:

* ``detectOffer(token, langAttr, sample, host)`` — should the page offer
  translation? Pure decision via translate.should_offer (settings live on
  the GUI thread; slots run there).
* ``translateRequest(token, source, target, jsonTexts)`` — translate the
  page's visible texts off the GUI thread, then answer on its private
  channel via ``pageTranslated(token, jsonList)``. Each page has its own
  bridge, so responses cannot leak into another tab.
* ``neverForSite(token, host)`` — persist "never offer on this site";
  the page-supplied host is cross-checked against its own page's host
  (a page can only dismiss itself, including while it is backgrounded).

Failure is honest: network/endpoint errors broadcast
``translateFailed(token, message)`` and the bar shows the message verbatim.
"""

from __future__ import annotations

import contextlib
import json
import threading
from collections import deque
from collections.abc import Callable
from typing import TYPE_CHECKING

from browser_core.translate import (
    TranslateError,
    should_offer,
    translate_texts,
)
from PySide6.QtCore import QObject, Signal, Slot

if TYPE_CHECKING:
    from PySide6.QtWebChannel import QWebChannel

#: Bounded so hostile pages minting endless tokens can't grow memory.
_PENDING_CAP = 64
#: Cap on concurrent endpoint workers (politeness + thread hygiene).
_WORKER_SEMAPHORE = threading.Semaphore(3)


class TranslateBridge(QObject):
    """Qt-exposed bridge object (registered as ``ltranslate``)."""

    #: (token, JSON {offer, source, source_name, target, reason}).
    offerDecide = Signal(str, str)  # noqa: N815 (Qt signal name)
    #: (token, JSON list of translated strings, aligned with the request).
    pageTranslated = Signal(str, str)  # noqa: N815
    #: (token, honest user-facing error message).
    translateFailed = Signal(str, str)  # noqa: N815

    def __init__(
        self,
        settings,
        current_url_provider: Callable[[], str],
        parent: QObject | None = None,
    ):
        super().__init__(parent)
        self._settings = settings
        self._current_url = current_url_provider
        self._pending: set[str] = set()
        self._pending_order: deque[str] = deque()

    def _remember(self, token: str) -> None:
        self._pending.add(str(token))
        self._pending_order.append(str(token))
        while len(self._pending_order) > _PENDING_CAP:
            self._pending_order.popleft()
            if not self._pending_order:
                break
        # Keep the set in sync with the bounded queue.
        self._pending = set(self._pending_order)

    def _active_host(self) -> str:
        try:
            from browser_core.password_manager import host_of

            return host_of(str(self._current_url() or ""))
        except Exception:
            return ""

    def _target_lang(self) -> str:
        try:
            return str(self._settings.get("translate_target_lang", "en") or "en")
        except Exception:
            return "en"

    def _site_exceptions(self) -> list[str]:
        try:
            return list(self._settings.get("translate_site_exceptions", []) or [])
        except Exception:
            return []

    @Slot(str, str, str, str)
    def detectOffer(self, token: str, lang_attr: str, sample: str, host: str) -> None:  # noqa: N802
        """Decide on this page's private channel whether to offer translation."""
        host = str(host or "").strip().lower()
        if host != self._active_host():
            # A page may only ask about its own host (the autofill rule):
            # otherwise a hostile page could mute offers on other sites.
            host = ""
        decision = should_offer(
            sample=sample,
            declared=lang_attr,
            host=host,
            target=self._target_lang(),
            site_exceptions=self._site_exceptions(),
        )
        self.offerDecide.emit(str(token), json.dumps(decision))

    @Slot(str, str, str, str)
    def neverForSite(self, token: str, host: str) -> None:  # noqa: N802
        """Persist "never offer on this site" (page-host checked)."""
        host = str(host or "").strip().lower()
        if not host or host != self._active_host():
            return
        current = self._site_exceptions()
        if host not in current:
            current.append(host)
            with contextlib.suppress(Exception):
                self._settings.set("translate_site_exceptions", current)

    @Slot(str, str, str, str)
    def translateRequest(  # noqa: N802
        self, token: str, source: str, target: str, json_texts: str
    ) -> None:
        """Translate texts off the GUI thread; answer on this page's channel."""
        token = str(token)
        try:
            texts = [str(t) for t in json.loads(str(json_texts or "[]"))][:1500]
        except Exception:
            self.translateFailed.emit(token, "Bad translation request.")
            return
        if not texts:
            self.translateFailed.emit(token, "Nothing to translate on this page.")
            return
        self._remember(token)
        # The target page chose; validate against the configured target so
        # a hostile page can't exfiltrate arbitrary-language content.
        configured = self._target_lang()
        target = str(target or "").strip().lower()
        if target != configured:
            target = configured

        def _work() -> None:
            try:
                with _WORKER_SEMAPHORE:
                    results = translate_texts(texts, target, source=str(source or "auto"))
                # Cross-thread emit: delivery is queued onto the GUI thread.
                self.pageTranslated.emit(token, json.dumps(results, ensure_ascii=False))
            except TranslateError as exc:
                self.translateFailed.emit(token, str(exc.message))
            except Exception as exc:  # never let a worker die silently
                self.translateFailed.emit(token, f"Translation failed: {exc}")

        threading.Thread(target=_work, name="ld-translate", daemon=True).start()


# ── per-page bridges (created by BrowserApp, on each autofill channel) ──

_bridge: TranslateBridge | None = None


def install(settings, current_url_provider: Callable[[], str], channel: QWebChannel) -> bool:
    """Register the startup template and a factory for every real page."""
    global _bridge
    if _bridge is not None:
        return True
    try:
        from browser_core.autofill import register_page_factory

        def for_page(page: QObject, parent: QObject) -> TranslateBridge:
            def page_url() -> str:
                try:
                    get_url = getattr(page, "url", None)
                    return str(get_url().toString() or "") if callable(get_url) else ""
                except Exception:
                    return ""

            return TranslateBridge(settings, page_url, parent=parent)

        register_page_factory("ltranslate", for_page)
        # Publish the singleton only AFTER registration succeeds, so a
        # failed install leaves no half-installed state for bridge()/retry.
        candidate = TranslateBridge(settings, current_url_provider)
        channel.registerObject("ltranslate", candidate)
        _bridge = candidate
        return True
    except Exception:
        return False


def bridge() -> TranslateBridge | None:
    return _bridge
