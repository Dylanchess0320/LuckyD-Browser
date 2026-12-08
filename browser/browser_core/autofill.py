"""Autofill bridge: in-page prompts served from DPAPI-backed logins.

A QWebChannel object registered as ``autofill`` on every page (see
web_view.WebPage) plus a built-in userscript
(assets/userscripts/autofill.user.js) that detects login forms, asks the
bridge for saved logins, and offers a small dismissible in-page prompt.

Threat model / gating:
* The bridge serves logins only for the ASKING page's own host: the
  page-supplied host must equal the host of the ACTIVE tab's URL, so a
  malicious page can never harvest other sites' credentials (it can
  request its own — which is what autofill is).
* Every request carries a random per-load token; responses (including
  fill credentials) echo it and pages ignore mismatches. Qt broadcasts
  signals to every open page — the token keeps credentials unusable by
  any page but the requester.
* fillLogin re-validates the active tab's host at fill time, so a token
  minted on one page dies when the user has moved on.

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

from browser_core.password_manager import PasswordManager, host_of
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

    def _remember(self, token: str, host: str) -> None:
        self._pending[token] = host
        self._pending_order.append(token)
        while len(self._pending_order) > _PENDING_CAP:
            old = self._pending_order.popleft()
            self._pending.pop(old, None)

    @Slot(str, str)
    def requestLogins(self, host: str, token: str) -> None:  # noqa: N802
        """Saved usernames for this page — host-checked against the active tab."""
        page_url = ""
        try:
            page_url = str(self._current_url() or "")
        except Exception:
            page_url = ""
        page_host = host_of(page_url)
        asked = (host or "").strip().lower()
        if not page_host or asked != page_host:
            # Empty answer for anything that isn't the active page's own
            # host: cross-site credential harvesting stops here.
            self.loginsReady.emit(str(token), json.dumps([]))
            return
        entries = [
            {"id": idx, "username": str(login["username"]), "origin_url": str(login["origin_url"])}
            for idx, login in enumerate(self._manager.find_for_url(page_url))
        ]
        self._remember(str(token), page_host)
        self.loginsReady.emit(str(token), json.dumps(entries))

    @Slot(str, int)
    def fillLogin(self, token: str, login_id: int) -> None:  # noqa: N802
        """Emit credentials for one login — token + active-host validated."""
        expected_host = self._pending.get(str(token))
        if not expected_host:
            return
        try:
            page_url = str(self._current_url() or "")
        except Exception:
            return
        if host_of(page_url) != expected_host:
            return
        logins = self._manager.find_for_url(page_url)
        try:
            login = logins[int(login_id)]
        except (IndexError, TypeError, ValueError):
            return
        self.fillReady.emit(str(token), str(login["username"]), str(login["password"]))


# ── process-wide channel (created by BrowserApp, consumed by WebPage) ────

_channel: QWebChannel | None = None
_bridge: AutofillBridge | None = None


def install(
    manager: PasswordManager, current_url_provider: Callable[[], str], parent: QObject
) -> bool:
    """Create the QWebChannel + bridge once; True when the page-side
    transport is available (QtWebChannel importable)."""
    global _channel, _bridge
    if _channel is not None:
        return True
    try:
        from PySide6.QtWebChannel import QWebChannel
    except Exception:
        return False
    _bridge = AutofillBridge(manager, current_url_provider, parent=parent)
    _channel = QWebChannel(parent)
    _channel.registerObject("autofill", _bridge)
    return True


def channel() -> QWebChannel | None:
    """The shared channel to attach per-page (WebPage.setWebChannel)."""
    return _channel


def bridge() -> AutofillBridge | None:
    return _bridge
