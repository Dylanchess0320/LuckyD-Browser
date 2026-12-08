"""Autofill bridge: in-page prompts served from DPAPI-backed logins.

A QWebChannel object registered as ``autofill`` on every page (see
web_view.WebPage) plus a built-in userscript
(assets/userscripts/autofill.user.js) that detects login forms, asks the
bridge for saved logins, and offers a small dismissible in-page prompt.

Threat model / gating:
* Every WebPage gets its OWN channel and bridge, permanently bound to that
  page's current URL. A background tab cannot impersonate whichever tab
  happens to be active, and credential signals never cross pages.
* The bridge serves logins only for the asking page's full origin (scheme,
  host, and effective port). An HTTPS login is never sent to an HTTP page
  on the same host, and one local port cannot read another port's logins.
* Every request carries a random per-load token; responses echo it and the
  page ignores mismatches. This is defence in depth, NOT a substitute for
  the per-page channel isolation above.
* fillLogin re-validates the page's origin at fill time, so a token dies
  when that page navigates somewhere else.

The vendored qwebchannel.js (assets/vendor/qwebchannel.js) is Qt's LGPL
client library — same licence-clean status as the bundled Qt FFmpeg
DLLs; it is loaded as a script before the bridge userscript.
"""

from __future__ import annotations

import json
import secrets
from collections import deque
from collections.abc import Callable
from typing import TYPE_CHECKING

from browser_core.password_manager import PasswordManager, host_of, normalize_origin
from PySide6.QtCore import QObject, Signal, Slot

if TYPE_CHECKING:
    from PySide6.QtWebChannel import QWebChannel

#: Bounded so hostile pages minting endless tokens can't grow memory.
_PENDING_CAP = 64


def new_token() -> str:
    return secrets.token_urlsafe(16)


class AutofillBridge(QObject):
    """Qt-exposed bridge object (registered as ``autofill``)."""

    #: (token, JSON list of {id, username, origin_url}) — never passwords.
    loginsReady = Signal(str, str)  # noqa: N815 (Qt signal name)
    #: (token, username, password) — credentials only the token holder uses.
    fillReady = Signal(str, str, str)  # noqa: N815 (Qt signal name)

    def __init__(
        self,
        manager: PasswordManager,
        current_url_provider: Callable[[], str],
        parent: QObject | None = None,
    ):
        super().__init__(parent)
        self._manager = manager
        self._current_url = current_url_provider
        self._pending: dict[str, str] = {}
        self._pending_order: deque[str] = deque()

    def _remember(self, token: str, origin: str) -> None:
        self._pending[token] = origin
        self._pending_order.append(token)
        while len(self._pending_order) > _PENDING_CAP:
            old = self._pending_order.popleft()
            self._pending.pop(old, None)

    def _page_logins(self, page_url: str) -> list[dict[str, object]]:
        """Only credentials stored for this exact scheme/host/port origin."""
        origin = normalize_origin(page_url)
        if not origin:
            return []
        return [
            login
            for login in self._manager.find_for_url(page_url)
            if normalize_origin(str(login.get("origin_url") or "")) == origin
        ]

    @Slot(str, str)
    def requestLogins(self, host: str, token: str) -> None:  # noqa: N802
        """Saved usernames for this bridge's page, never the active tab."""
        try:
            page_url = str(self._current_url() or "")
        except Exception:
            page_url = ""
        page_host = host_of(page_url)
        asked = (host or "").strip().lower()
        if not page_host or asked != page_host:
            self.loginsReady.emit(str(token), json.dumps([]))
            return
        logins = self._page_logins(page_url)
        entries = [
            {"id": idx, "username": str(login["username"]), "origin_url": str(login["origin_url"])}
            for idx, login in enumerate(logins)
        ]
        origin = normalize_origin(page_url)
        if origin:
            self._remember(str(token), origin)
        self.loginsReady.emit(str(token), json.dumps(entries))

    @Slot(str, int)
    def fillLogin(self, token: str, login_id: int) -> None:  # noqa: N802
        """Emit credentials only to this page's channel and exact origin."""
        expected_origin = self._pending.get(str(token))
        if not expected_origin:
            return
        try:
            page_url = str(self._current_url() or "")
        except Exception:
            return
        if normalize_origin(page_url) != expected_origin:
            return
        logins = self._page_logins(page_url)
        try:
            login = logins[int(login_id)]
        except (IndexError, TypeError, ValueError):
            return
        self.fillReady.emit(str(token), str(login["username"]), str(login["password"]))


# ── per-page channels (created by BrowserApp, consumed by WebPage) ──────

# The template channel is used only while installing the other bridge types.
# It is NEVER attached to a WebPage: actual pages get isolated instances.
_channel: QWebChannel | None = None
_bridge: AutofillBridge | None = None
_manager: PasswordManager | None = None
_page_factories: dict[str, Callable[[QObject, QObject], QObject | None]] = {}


def install(
    manager: PasswordManager, current_url_provider: Callable[[], str], parent: QObject
) -> bool:
    """Initialize page-channel support; True when QtWebChannel is available."""
    global _channel, _bridge, _manager
    if _channel is not None:
        return True
    try:
        from PySide6.QtWebChannel import QWebChannel
    except Exception:
        return False
    _manager = manager
    _bridge = AutofillBridge(manager, current_url_provider, parent=parent)
    _channel = QWebChannel(parent)
    _channel.registerObject("autofill", _bridge)
    return True


def register_page_factory(name: str, factory: Callable[[QObject, QObject], QObject | None]) -> None:
    """Register a factory for another object on each page's private channel.

    Factories receive ``(page, channel)``. Fresh objects matter for signals
    as well as URL identity: sharing a signal-emitting object across channels
    would broadcast its responses to every attached page.
    """
    _page_factories[str(name)] = factory


def channel_for_page(page: QObject) -> QWebChannel | None:
    """Create a channel whose autofill bridge is bound only to ``page``."""
    if _channel is None or _manager is None:
        return None
    try:
        from PySide6.QtWebChannel import QWebChannel

        def page_url() -> str:
            try:
                get_url = getattr(page, "url", None)
                return str(get_url().toString() or "") if callable(get_url) else ""
            except Exception:
                return ""

        chan = QWebChannel(page)
        page_bridge = AutofillBridge(_manager, page_url, parent=chan)
        chan.registerObject("autofill", page_bridge)
        for name, factory in list(_page_factories.items()):
            try:
                obj = factory(page, chan)
                if obj is not None:
                    chan.registerObject(name, obj)
            except Exception:
                # One optional bridge must not disable password protection or
                # the other page bridges.
                continue
        return chan
    except Exception:
        return None


def channel() -> QWebChannel | None:
    """Template channel for startup registration only; not for WebPages."""
    return _channel


def bridge() -> AutofillBridge | None:
    return _bridge
