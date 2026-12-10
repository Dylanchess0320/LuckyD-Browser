"""PiP bridge: the page's "pop this video out" request path.

A QWebChannel object registered as ``lpip`` on each page's private channel. The
built-in userscript (assets/userscripts/pip-offer.user.js) adds a
Chromium-style pill on hovered videos; clicking it sends the video's
currentSrc/currentTime/page URL here, the bridge RE-CLASSIFIES
server-side (browser_core.pip.classify_media — the userscript is not
trusted to decide), and either opens the native overlay window or shows
the honest refusal toast.

``pipOpened(token)`` answers on the requesting page's private channel so
it can pause its own video (the overlay is a second stream — without the
pause, the user hears the same video twice). Tokens also guard navigation.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import TYPE_CHECKING

from browser_core.pip import classify_media
from PySide6.QtCore import QObject, Signal, Slot

if TYPE_CHECKING:
    from PySide6.QtWebChannel import QWebChannel


class PipBridge(QObject):
    """Qt-exposed bridge object (registered as ``lpip``)."""

    #: (token) — the pop-out actually opened; the page pauses its video.
    pipOpened = Signal(str)  # noqa: N815 (Qt signal name)

    def __init__(
        self,
        open_media: Callable[[dict], bool],
        notify: Callable[[str], None],
        parent: QObject | None = None,
    ):
        super().__init__(parent)
        self._open_media = open_media
        self._notify = notify

    @Slot(str, str, str, str)
    def popOut(self, token: str, src: str, page_url: str, json_info: str) -> None:  # noqa: N802
        """Classify + pop the requesting page's video out (or refuse)."""
        try:
            info = json.loads(str(json_info or "{}"))
        except Exception:
            info = {}
        if not isinstance(info, dict):
            info = {}
        decision = classify_media(
            src=str(src or ""),
            page_url=str(page_url or info.get("page_url", "") or ""),
            current_time=info.get("current_time", 0.0),
        )
        decision["title"] = str(info.get("title", "") or "Pop-out video")[:80]
        if decision.get("kind") == "refuse":
            self._notify(str(decision.get("reason") or "This video can't be popped out."))
            return
        if not self._open_media(decision):
            self._notify("The pop-out window couldn't open this video.")
            return
        self.pipOpened.emit(str(token))


# ── per-page bridges (created by BrowserApp, on each private channel) ───

_bridge: PipBridge | None = None


def install(
    channel: QWebChannel, open_media: Callable[[dict], bool], notify: Callable[[str], None]
) -> bool:
    global _bridge
    if _bridge is not None:
        return True
    try:
        from browser_core.autofill import register_page_factory

        register_page_factory(
            "lpip", lambda _page, parent: PipBridge(open_media, notify, parent=parent)
        )
        # Publish the singleton only AFTER registration succeeds, so a
        # failed install leaves no half-installed state for bridge()/retry.
        candidate = PipBridge(open_media, notify)
        channel.registerObject("lpip", candidate)
        _bridge = candidate
        return True
    except Exception:
        return False


def bridge() -> PipBridge | None:
    return _bridge
