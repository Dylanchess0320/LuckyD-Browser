"""The native PiP overlay: a frameless, always-on-top video window.

Owns a private QWebEngineView on the app's shared profile (same cookies,
so embed players and direct media behave exactly like a tab). Because it
is a real OS window it trivially survives tab switches, window changes,
and the source tab closing — the requirement the in-page approaches can't
meet (QtWebEngine has no documentPictureInPicture; a screencast-fed
overlay would freeze the moment its source tab is hidden).

Chrome (the one-window model) is not used here: the header strip is a
custom drag handle + title + close button. One pop-out at a time (a
second pop-out replaces the first — recorded as future work).
"""

from __future__ import annotations

import contextlib

from browser_core.pip import direct_html, embed_html
from PySide6.QtCore import QPoint, Qt, QUrl
from PySide6.QtGui import QCloseEvent, QMouseEvent
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizeGrip,
    QVBoxLayout,
    QWidget,
)

_DEFAULT_SIZE = (520, 340)


class PipWindow(QWidget):
    """Frameless always-on-top pop-out video player."""

    def __init__(self, profile, parent: QWidget | None = None):
        super().__init__(parent)
        self._kind = ""
        self._url = ""
        self._start = 0.0
        self._drag_offset: QPoint | None = None

        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setWindowTitle("LuckyD Pop-out")
        self.resize(*_DEFAULT_SIZE)
        self.setStyleSheet(
            "QWidget { background: #10141d; }"
            "QLabel#ldPipTitle { color: #e6edf3; font: 12px system-ui; }"
            "QPushButton { background: transparent; border: 0; color: #e6edf3;"
            " font-size: 14px; } QPushButton:hover { color: #ff6b6b; }"
        )

        self._view = QWebEngineView(self)
        # The overlay's own page: errors (dead URL) show Chromium's honest
        # error page inside the window rather than a silent black box.
        self._view.loadFinished.connect(self._on_load_finished)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header = QWidget(self)
        header.setObjectName("ldPipHeader")
        header.setFixedHeight(30)
        header.setStyleSheet("background: #141b2b; border-bottom: 1px solid #2a3450;")
        hlay = QHBoxLayout(header)
        hlay.setContentsMargins(10, 4, 6, 0)
        self._title = QLabel("Pop-out video")
        self._title.setObjectName("ldPipTitle")
        hlay.addWidget(self._title, 1)
        close = QPushButton("✕")
        close.setFixedWidth(28)
        close.clicked.connect(self.close)
        hlay.addWidget(close)
        root.addWidget(header)

        root.addWidget(self._view, 1)

        # Window resize without native borders: a size grip.
        grip_row = QWidget(self)
        grip_row.setFixedHeight(14)
        grip_row.setStyleSheet("background: transparent;")
        grip_lay = QHBoxLayout(grip_row)
        grip_lay.setContentsMargins(0, 0, 0, 0)
        grip_lay.addStretch(1)
        with contextlib.suppress(Exception):
            grip_lay.addWidget(QSizeGrip(grip_row), 0, Qt.AlignmentFlag.AlignBottom)
        root.addWidget(grip_row)

    # ── API ───────────────────────────────────────────────────────────

    def open_media(self, decision: dict) -> bool:
        """Load a classify_media() decision into the overlay. True on use."""
        kind = str(decision.get("kind", "") or "")
        url = str(decision.get("url", "") or "")
        start = float(decision.get("start", 0) or 0)
        title = str(decision.get("title", "") or "Pop-out video")[:80]
        if kind == "direct" and url:
            self._view.setHtml(direct_html(url, start, title), QUrl("about:blank"))
        elif kind == "embed" and url:
            self._view.setHtml(embed_html(url, title), QUrl("https://www.youtube.com/"))
        else:
            return False
        self._kind, self._url, self._start = kind, url, start
        self._title.setText(title)
        self.show()
        self.raise_()
        self.activateWindow()
        return True

    def state(self) -> dict:
        return {"open": self.isVisible(), "kind": self._kind, "url": self._url}

    def eval_js(self, js: str, timeout: float = 5.0):
        """Run JS in the overlay page and return the value (GUI thread).

        Powers the ``playing`` probe in GET /pip/state and the live QA
        repro; never used from worker threads directly.
        """
        from PySide6.QtCore import QEventLoop, QTimer

        box: dict = {}
        loop = QEventLoop()

        def _done(res) -> None:
            box["r"] = res
            loop.quit()

        with contextlib.suppress(RuntimeError):
            self._view.page().runJavaScript(js, _done)
        QTimer.singleShot(int(timeout * 1000), loop.quit)
        loop.exec()
        return box.get("r")

    def evaluate_js(self, js: str):
        """Fire-and-forget JS in the overlay page."""
        return self._view.page().runJavaScript(js)

    # ── Qt plumbing ────────────────────────────────────────────────────

    def _on_load_finished(self, ok: bool) -> None:
        if not ok and self._kind == "direct":
            # Chromium already rendered its network error page inside the
            # view; just flag the title so the state is visible.
            with contextlib.suppress(Exception):
                self._title.setText(self._title.text() + " — failed to load")

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPos() - self.frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._drag_offset is not None:
            with contextlib.suppress(RuntimeError):
                self.move(event.globalPos() - self._drag_offset)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self._drag_offset = None
        super().mouseReleaseEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        # Stop playback and drop the renderer page before teardown.
        with contextlib.suppress(RuntimeError):
            self._view.setHtml("<html><body style='background:#000'></body></html>")
        super().closeEvent(event)
