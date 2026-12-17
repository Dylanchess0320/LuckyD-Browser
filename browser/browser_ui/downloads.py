"""Downloads dock: accepts download requests and tracks their progress."""

from __future__ import annotations

import contextlib
import sys
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWebEngineCore import QWebEngineDownloadRequest
from PySide6.QtWidgets import (
    QDockWidget,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


def _fmt_size(num: int | float) -> str:
    size = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{int(size)} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


_FINISH_ICONS = {"completed": "✅", "cancelled": "🚫", "interrupted": "⚠"}


def _known_downloads_dir() -> str:
    """Windows' real Downloads folder via the known-folder API ("" otherwise).

    ``Path.home()/Downloads`` is a guess, not the system folder: OneDrive
    folder backup, corporate policy or a manual "Move…" (Properties →
    Location) relocate the real Downloads somewhere else, and Explorer,
    the taskbar jump list and every other app follow the known-folder
    pointer — a browser hardcoding the guess quietly drops files where
    the user never looks.
    """
    if sys.platform != "win32":
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        class _GUID(ctypes.Structure):
            _fields_ = [
                ("data1", wintypes.DWORD),
                ("data2", wintypes.WORD),
                ("data3", wintypes.WORD),
                ("data4", ctypes.c_ubyte * 8),
            ]

        # KNOWNFOLDERID FOLDERID_Downloads {374DE290-123F-4565-9164-39C4925E467B}
        guid = _GUID(
            0x374DE290,
            0x123F,
            0x4565,
            (ctypes.c_ubyte * 8)(0x91, 0x64, 0x39, 0xC4, 0x92, 0x5E, 0x46, 0x7B),
        )
        ptr = ctypes.c_wchar_p()
        if (
            ctypes.windll.shell32.SHGetKnownFolderPath(
                ctypes.byref(guid), 0, None, ctypes.byref(ptr)
            )
            != 0
        ):
            return ""
        try:
            return str(ptr.value or "")
        finally:
            ctypes.windll.ole32.CoTaskMemFree(ptr)
    except Exception:
        return ""


def default_downloads_dir() -> str:
    """Where an empty ``download_dir`` setting sends downloads.

    The OS-known Downloads folder on Windows (see
    ``_known_downloads_dir``); ``Path.home()/Downloads`` off-Windows or
    when the query fails. Identical to the old guess on default-located
    profiles, correct on redirected ones.
    """
    return _known_downloads_dir() or str(Path.home() / "Downloads")


def shared_download_owner(active: Any, windows: Any) -> Any:
    """The window whose dock should own a SHARED-profile download.

    The persistent profile's ``downloadRequested`` fires on the GUI
    thread with whatever window happens to be active — including a
    private one. An incognito window's dock is session-only by design
    (``storage=None``, see MainWindow._build_docks), so a download a
    NORMAL tab started would land there and (a) never be recorded in
    the persistent download history and (b) lose its pause/cancel/retry
    UI the moment the private window closes — while the file keeps
    writing to disk. Only a window whose dock persists may own it: the
    active one when it is a normal main window, else the newest normal
    one, else None. Incognito windows keep their own direct
    ``downloadRequested`` connection for their own profile, so private
    downloads never route through here — and routing one here would
    leak it into the persistent dock's history.
    """

    # Duck-typed so this stays Qt-free and unit-testable: only
    # MainWindow has downloads_handle (dialogs don't), and only a
    # non-incognito window owns a persisting dock.
    def _persists(win: Any) -> bool:
        return hasattr(win, "downloads_handle") and getattr(win, "incognito", True) is False

    if _persists(active):
        return active
    for win in reversed(list(windows or [])):
        if _persists(win):
            return win
    return None


class DownloadsDock(QDockWidget):
    def __init__(self, settings, parent=None, storage=None, retry_handler=None):
        super().__init__("Downloads", parent)
        self.setObjectName("downloads_dock")  # required for saveState()
        self._settings = settings
        #: Persisted download history (None in bare/legacy constructions).
        self._storage = storage
        #: Callable(url) re-issuing a download; wired to the current tab.
        self._retry_handler = retry_handler
        self.setAllowedAreas(
            Qt.DockWidgetArea.BottomDockWidgetArea
            | Qt.DockWidgetArea.LeftDockWidgetArea
            | Qt.DockWidgetArea.RightDockWidgetArea
        )

        body = QWidget(self)
        layout = QVBoxLayout(body)
        self.list = QListWidget(body)

        btn_row = QHBoxLayout()
        open_btn = QPushButton("Open Downloads Folder", body)
        open_btn.clicked.connect(self._open_folder)
        clear_btn = QPushButton("Clear Completed", body)
        clear_btn.clicked.connect(self._clear_completed)
        btn_row.addWidget(open_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(clear_btn)

        layout.addWidget(self.list)
        layout.addLayout(btn_row)
        self.setWidget(body)

        self.list.itemDoubleClicked.connect(self._open_item)
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._context_menu)
        self._paths: dict[int, Path] = {}
        self._downloads: dict[int, QWebEngineDownloadRequest] = {}
        self._cancel_btns: dict[int, QWidget] = {}
        self._marks: dict[int, tuple[int, float]] = {}  # did → (bytes, monotonic) for rate
        self._urls: dict[int, str] = {}  # did → source URL (for retry)
        #: did → expected file path for restored history rows (negative
        #: dids). Kept apart from _paths so _unique_name's collision
        #: domain stays live downloads + the disk, never stale names.
        self._hist_paths: dict[int, Path] = {}
        self._load_history()

    def _unique_name(self, wanted: str, target_dir: str = "") -> str:
        """A download file name that collides with nothing still on disk.

        Qt WebEngine writes the app-set ``downloadFileName`` as-is — no
        uniquification: two live downloads handed the same name race for
        one file on disk, corrupting the first (or failing the second
        open on Windows' exclusive lock). Suffix the stem " (N)"
        Chrome-style while any earlier download in ``_paths`` still owns
        the name — or the target file already exists on disk. The disk
        matters as much as the session: a name matching a finished file
        (cleared from the list, or left by a previous session) was
        passed through verbatim and Qt silently REPLACED the existing
        file — data loss with no warning.
        """
        taken = {p.name for p in self._paths.values()}
        directory = Path(target_dir) if target_dir else None

        def _occupied(name: str) -> bool:
            if name in taken:
                return True
            # exists() never raises (OSError/invalid-name → False).
            return directory is not None and (directory / name).exists()

        if not _occupied(wanted):
            return wanted
        stem, suffix = Path(wanted).stem, Path(wanted).suffix
        n = 1
        while _occupied(f"{stem} ({n}){suffix}"):
            n += 1
        return f"{stem} ({n}){suffix}"

    # ── entry point (called by profile.downloadRequested) ────────────

    def handle_download(self, download: QWebEngineDownloadRequest) -> None:
        target_dir = self._settings.get("download_dir") or default_downloads_dir()
        download.setDownloadDirectory(target_dir)
        download.setDownloadFileName(self._unique_name(download.suggestedFileName(), target_dir))

        did = download.id()
        self._downloads[did] = download
        self._marks[did] = (0, time.monotonic())
        try:
            self._urls[did] = download.url().toString()
        except Exception:
            self._urls[did] = ""

        item = QListWidgetItem(f"⬇ {download.downloadFileName()} — starting…")
        item.setData(Qt.ItemDataRole.UserRole, did)
        self.list.insertItem(0, item)

        # Per-item controls: pause/resume + cancel.
        controls = QWidget(self.list)
        row = QHBoxLayout(controls)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(2)
        pause_btn = QPushButton("⏸", controls)
        pause_btn.setFixedSize(22, 22)
        pause_btn.setToolTip("Pause / resume")
        pause_btn.setObjectName("dl_pause")  # styled in theme.py
        pause_btn.clicked.connect(lambda _=False, d=download, b=pause_btn: self._toggle_pause(d, b))
        row.addWidget(pause_btn)
        cancel_btn = QPushButton("✕", controls)
        cancel_btn.setFixedSize(22, 22)
        cancel_btn.setToolTip("Cancel download")
        cancel_btn.setObjectName("dl_cancel")  # styled in theme.py
        cancel_btn.clicked.connect(lambda _=False, d=download: d.cancel())
        row.addWidget(cancel_btn)
        self._cancel_btns[did] = controls
        self.list.setItemWidget(item, controls)

        self._paths[did] = Path(target_dir) / download.downloadFileName()

        download.receivedBytesChanged.connect(lambda d=download, i=item: self._on_progress(d, i))
        download.stateChanged.connect(lambda state, d=download, i=item: self._on_state(d, i, state))
        download.accept()
        self.show()
        self.raise_()

    def _toggle_pause(self, download, button) -> None:
        """Pause/resume a live download (Qt WebEngine supports both)."""
        if download.isPaused():
            download.resume()
            button.setText("⏸")
        else:
            download.pause()
            button.setText("▶")

    # ── progress / state ─────────────────────────────────────────────

    def _on_progress(self, download, item) -> None:
        received = download.receivedBytes()
        total = download.totalBytes()
        did = download.id()
        now = time.monotonic()
        prev = self._marks.get(did)
        self._marks[did] = (received, now)
        rate = (received - prev[0]) / max(now - prev[1], 0.05) if prev else 0.0
        speed = f" · {_fmt_size(rate)}/s" if rate > 1 else ""
        if total > 0:
            pct = int(received * 100 / total)
            eta = ""
            if rate > 1 and received < total:
                left = int((total - received) / rate)
                eta = f" · {left // 60}m{left % 60:02d}s" if left >= 60 else f" · {left}s"
            item.setText(
                f"⬇ {download.downloadFileName()} — {pct}% "
                f"({_fmt_size(received)} / {_fmt_size(total)}){speed}{eta}"
            )
        else:
            item.setText(f"⬇ {download.downloadFileName()} — {_fmt_size(received)}{speed}")

    def _on_state(self, download, item, state) -> None:
        states = QWebEngineDownloadRequest.DownloadState
        did = download.id()
        # Remove controls when done
        if state in (
            states.DownloadCompleted,
            states.DownloadCancelled,
            states.DownloadInterrupted,
        ):
            self._cancel_btns.pop(did, None)
            self._marks.pop(did, None)
            self.list.setItemWidget(item, None)

        finished: str | None = None
        if state == states.DownloadCompleted:
            item.setText(f"✅ {download.downloadFileName()} — done (double-click to open)")
            finished = "completed"
        elif state == states.DownloadCancelled:
            item.setText(f"🚫 {download.downloadFileName()} — cancelled")
            finished = "cancelled"
        elif state == states.DownloadInterrupted:
            item.setText(
                f"⚠ {download.downloadFileName()} — interrupted: {download.interruptReasonString()}"
            )
            finished = "interrupted"
            # Qt offers no restart API — offer a retry that re-issues the
            # download through the current tab instead of a dead end.
            if self._retry_handler is not None:
                retry_btn = QPushButton("↻ Retry", self.list)
                retry_btn.setToolTip("Download again from the source URL")
                retry_btn.clicked.connect(lambda _=False, d=did: self._retry_download(d))
                self.list.setItemWidget(item, retry_btn)
        if finished is not None and self._storage is not None:
            # History persistence must never break the UI.
            with contextlib.suppress(Exception):
                self._storage.record_download(
                    self._urls.get(did, ""), download.downloadFileName(), finished
                )

    def _retry_download(self, did: int) -> None:
        """Re-issue an interrupted download through the retry handler."""
        url = self._urls.get(did, "")
        if url and self._retry_handler is not None:
            with contextlib.suppress(Exception):
                self._retry_handler(url)

    def _load_history(self) -> None:
        """Show persisted downloads from previous sessions (negative dids)."""
        if self._storage is None:
            return
        try:
            rows = self._storage.download_history()
        except Exception:
            return
        target_dir = self._target_dir()
        for i, (url, filename, state, _ts) in enumerate(rows):
            icon = _FINISH_ICONS.get(state, "•")
            item = QListWidgetItem(f"{icon} {filename} — {state} (previous session)")
            did = -(i + 1)
            item.setData(Qt.ItemDataRole.UserRole, did)
            self._urls[did] = url or ""
            # Where the file should still live, so "Open File"/double-click
            # can open it directly instead of dumping the user in the
            # folder. _open_item's .exists() guard handles a file that was
            # moved, renamed or deleted (folder fallback, as before).
            if filename:
                self._hist_paths[did] = Path(target_dir) / Path(filename).name
            self.list.addItem(item)

    def _clear_completed(self) -> None:
        """Remove completed/cancelled/interrupted downloads from the list."""
        states = QWebEngineDownloadRequest.DownloadState
        finished = {states.DownloadCompleted, states.DownloadCancelled, states.DownloadInterrupted}
        for i in range(self.list.count() - 1, -1, -1):
            item = self.list.item(i)
            did = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(did, int) and did < 0:
                self._urls.pop(did, None)  # persisted history row
                self._hist_paths.pop(did, None)
                self.list.takeItem(i)
                continue
            dl = self._downloads.get(did)
            if dl is not None and dl.state() in finished:
                self._downloads.pop(did, None)
                self._paths.pop(did, None)
                self._marks.pop(did, None)
                self._urls.pop(did, None)
                self.list.takeItem(i)
        if self._storage is not None:
            with contextlib.suppress(Exception):
                self._storage.clear_download_history()

    def _context_menu(self, pos) -> None:
        """Right-click menu on download items."""
        item = self.list.itemAt(pos)
        if item is None:
            return
        menu = QMenu(self)
        menu.addAction("Open File", lambda: self._open_item(item))
        menu.addSeparator()
        menu.addAction("Remove from List", lambda: self._remove_item(item))
        menu.exec(self.list.mapToGlobal(pos))

    def _remove_item(self, item) -> None:
        did = item.data(Qt.ItemDataRole.UserRole)
        self._downloads.pop(did, None)
        self._paths.pop(did, None)
        self._cancel_btns.pop(did, None)
        self._marks.pop(did, None)
        self._urls.pop(did, None)
        self._hist_paths.pop(did, None)
        self.list.takeItem(self.list.row(item))

    # ── helpers ──────────────────────────────────────────────────────

    def _target_dir(self) -> str:
        return self._settings.get("download_dir") or default_downloads_dir()

    def _open_folder(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(self._target_dir()))

    def _open_item(self, item) -> None:
        did = item.data(Qt.ItemDataRole.UserRole)
        # Live rows know their exact path; restored history rows only the
        # expected one — .exists() keeps both honest (missing file → folder).
        path = self._paths.get(did) or self._hist_paths.get(did)
        if path is not None and path.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        else:
            self._open_folder()
