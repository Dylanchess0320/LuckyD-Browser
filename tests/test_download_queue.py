"""P1: download retry + persisted queue.

Interrupted downloads used to dead-end with no recovery; finished
downloads vanished on restart. Interrupts now offer a Retry button that
re-issues the URL through the current tab, and every finished download
is persisted to the browser database and restored as history.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
_BROWSER_DIR = _REPO_ROOT / "browser"
if str(_BROWSER_DIR) not in sys.path:
    sys.path.append(str(_BROWSER_DIR))
if str(_REPO_ROOT) not in sys.path:
    sys.path.append(str(_REPO_ROOT))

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


class _DockStub:
    """Real QDockWidget stand-in; unknown attrs become mocks."""

    def __init__(self, *args, **kwargs):
        pass

    def __getattr__(self, name):
        return MagicMock(name=f"dock.{name}")


if os.environ.get("LUCKYD_TEST_REAL_QT") != "1":
    sys.modules["PySide6.QtWidgets"].QDockWidget = _DockStub

import browser_ui.downloads as _downloads_mod
from browser_core.storage import Storage
from browser_ui.downloads import DownloadsDock, shared_download_owner

# Order-independence: pin every Qt stub identity this file asserts on to
# the objects the PRODUCTION module bound at ITS import. Other
# Qt-mock test files (test_cov_control_server.py, test_cov112_control.py)
# replace the sys.modules PySide6 entries wholesale at collection time;
# re-reading sys.modules at RUN time then handed these tests mock objects
# the dock never used, so e.g. `pytest tests/test_download_queue.py
# tests/test_cov_control_server.py` failed 3 tests purely on import
# order (state enums compared across two different mocks). Every other
# Qt-mock file already captures its stubs at import time; the dock's own
# module is the one source guaranteed to match what the dock calls.
_STATES_ENUM = _downloads_mod.QWebEngineDownloadRequest.DownloadState
_ITEM_CLS = _downloads_mod.QListWidgetItem
_BTN_CLS = _downloads_mod.QPushButton
_QURL_CLS = _downloads_mod.QUrl
_QDS = _downloads_mod.QDesktopServices


@pytest.fixture(scope="module", autouse=True)
def _qt_application():
    # Real mode: DownloadsDock is a genuine QDockWidget — constructing a
    # QWidget with no QApplication hard-aborts the process. The stub
    # suites never needed one.
    if os.environ.get("LUCKYD_TEST_REAL_QT") == "1":
        from PySide6.QtWidgets import QApplication

        return QApplication.instance() or QApplication([])
    return None


def _states():
    return _STATES_ENUM


def _download(did=7, url="https://example.com/file.zip", name="file.zip"):
    dl = MagicMock()
    dl.id.return_value = did
    dl.suggestedFileName.return_value = name
    # Qt contract: downloadFileName() returns the last value handed to
    # setDownloadFileName() — echo it so uniquified names flow into
    # _paths exactly like the real engine.
    dl.downloadFileName.side_effect = lambda: (
        dl.setDownloadFileName.call_args.args[0] if dl.setDownloadFileName.call_args else name
    )
    dl.url.return_value.toString.return_value = url
    dl.interruptReasonString.return_value = "network failed"
    return dl


def _dock(tmp_path, **kwargs):
    settings = MagicMock()
    settings.get.return_value = str(tmp_path)
    kwargs.setdefault("storage", Storage(tmp_path / "browser.db"))
    dock = DownloadsDock(settings, **kwargs)
    if os.environ.get("LUCKYD_TEST_REAL_QT") == "1":
        # Real QListWidget.setItemWidget rejects the MagicMock items these
        # tests pass to _on_state (TypeError), but production also parents
        # real widgets to self.list — so swap in a recording SUBCLASS of
        # the real QListWidget (accepts anything, records calls) instead
        # of a MagicMock. Stash restored-row texts first: construction
        # added history rows to the original list.
        from PySide6.QtWidgets import QListWidget

        class _RecordingList(QListWidget):
            def __init__(self):
                super().__init__()
                self.set_calls = []
                self._count_override = None

            def setItemWidget(self, item, widget=None):  # noqa: N802 - Qt name
                self.set_calls.append((item, widget))

            def count(self):  # noqa: N802 - Qt name
                if self._count_override is not None:
                    return self._count_override
                return super().count()

        try:
            dock._test_history_texts = [
                dock.list.item(i).text() for i in range(dock.list.count())
            ]
        except Exception:
            dock._test_history_texts = []
        dock.list = _RecordingList()
    return dock


class TestPersistedQueue:
    def test_finished_download_recorded(self, tmp_path):
        dock = _dock(tmp_path)
        dock.handle_download(_download())
        dock._on_state(dock._downloads[7], MagicMock(), _states().DownloadCompleted)
        rows = dock._storage.download_history()
        assert len(rows) == 1
        assert rows[0][:3] == ("https://example.com/file.zip", "file.zip", "completed")

    def test_history_restored_on_construction(self, tmp_path):
        store = Storage(tmp_path / "browser.db")
        store.record_download("https://example.com/old.zip", "old.zip", "completed")
        if os.environ.get("LUCKYD_TEST_REAL_QT") == "1":
            dock = _dock(tmp_path, storage=store)
            texts = dock._test_history_texts
        else:
            item_cls = _ITEM_CLS
            item_cls.reset_mock()
            _dock(tmp_path, storage=store)
            texts = [c.args[0] for c in item_cls.call_args_list if c.args]
        assert any("old.zip" in t and "previous session" in t for t in texts)

    def test_clear_completed_wipes_history(self, tmp_path):
        store = Storage(tmp_path / "browser.db")
        store.record_download("https://example.com/old.zip", "old.zip", "completed")
        dock = _dock(tmp_path, storage=store)
        if os.environ.get("LUCKYD_TEST_REAL_QT") == "1":
            dock.list._count_override = 0  # no live rows; history rows removed below
        else:
            dock.list.count.return_value = 0
        dock._clear_completed()
        assert store.download_history() == []

    def test_session_only_dock_leaves_persistent_history_untouched(self, tmp_path):
        """Incognito constructs the dock with storage=None."""
        store = Storage(tmp_path / "browser.db")
        store.record_download("https://example.com/normal.zip", "normal.zip", "completed")
        dock = _dock(tmp_path, storage=None)
        dock.handle_download(_download())
        dock._on_state(dock._downloads[7], MagicMock(), _states().DownloadCompleted)
        dock._clear_completed()
        rows = store.download_history()
        assert [row[:2] for row in rows] == [("https://example.com/normal.zip", "normal.zip")]


class TestConcurrentSameName:
    """Two live downloads with one suggested name must not share a file.

    Qt WebEngine writes the app-set downloadFileName as-is (no
    uniquification): the dock used to hand every download its suggested
    name verbatim, so a second same-named download raced the first for
    the same file on disk — interleaved writes corrupted the first
    download (or the second open failed outright on Windows' exclusive
    file lock).
    """

    def test_second_same_named_download_gets_suffixed_name(self, tmp_path):
        dock = _dock(tmp_path)
        dock.handle_download(_download(did=7, name="file.zip"))
        dock.handle_download(_download(did=8, name="file.zip"))
        assert dock._downloads[7].setDownloadFileName.call_args.args[0] == "file.zip"
        assert dock._downloads[8].setDownloadFileName.call_args.args[0] == "file (1).zip"
        assert dock._paths[8] != dock._paths[7]  # two files on disk, not one

    def test_third_same_name_and_chain_end(self, tmp_path):
        dock = _dock(tmp_path)
        for did, name in ((7, "file.zip"), (8, "file.zip"), (9, "file.zip")):
            dock.handle_download(_download(did=did, name=name))
        assert dock._downloads[9].setDownloadFileName.call_args.args[0] == "file (2).zip"

    def test_extensionless_and_unique_names_pass_through(self, tmp_path):
        dock = _dock(tmp_path)
        dock.handle_download(_download(did=7, name="archive.tar.gz"))
        dock.handle_download(_download(did=8, name="archive.tar.gz"))
        dock.handle_download(_download(did=9, name="notes"))
        # Only the stem is suffixed — the extension survives.
        assert dock._downloads[8].setDownloadFileName.call_args.args[0] == "archive.tar (1).gz"
        # A genuinely different name is never rewritten.
        assert dock._downloads[9].setDownloadFileName.call_args.args[0] == "notes"


class TestDiskCollision:
    """A suggested name matching a file already ON DISK must be suffixed.

    Qt WebEngine writes the app-set downloadFileName as-is, so passing a
    name through because no live session row owns it silently REPLACES
    the existing file — data loss with no warning. The collision domain
    is the disk, not just this session's _paths.
    """

    def test_existing_file_on_disk_gets_suffixed_name(self, tmp_path):
        (tmp_path / "file.zip").write_bytes(b"yesterday's data")
        dock = _dock(tmp_path)
        dock.handle_download(_download(did=7, name="file.zip"))
        assert dock._downloads[7].setDownloadFileName.call_args.args[0] == "file (1).zip"
        assert dock._paths[7] == tmp_path / "file (1).zip"

    def test_cleared_completed_row_still_owns_its_name(self, tmp_path):
        """Clear Completed frees the name from _paths — not from disk.

        The next same-named download must not overwrite the finished
        file the user just cleared from view.
        """
        dock = _dock(tmp_path)
        dock.handle_download(_download(did=7, name="file.zip"))
        states = _states()
        dock._downloads[7].state.return_value = states.DownloadCompleted
        (tmp_path / "file.zip").write_bytes(b"precious")
        row = MagicMock()
        row.data.return_value = 7
        if os.environ.get("LUCKYD_TEST_REAL_QT") != "1":
            dock.list.count.return_value = 1
            dock.list.item.return_value = row
        # Real mode: the recording list already holds the real row (did 7)
        # that handle_download inserted above.
        dock._clear_completed()
        assert 7 not in dock._paths  # the row is gone…
        dock.handle_download(_download(did=8, name="file.zip"))
        # …but the file still owns the name on disk.
        assert dock._downloads[8].setDownloadFileName.call_args.args[0] == "file (1).zip"

    def test_disk_and_session_domains_are_merged(self, tmp_path):
        """Both "file.zip" (session) and "file (1).zip" (disk) taken."""
        (tmp_path / "file (1).zip").write_bytes(b"existing")
        dock = _dock(tmp_path)
        dock.handle_download(_download(did=7, name="file.zip"))
        dock.handle_download(_download(did=8, name="file.zip"))
        assert dock._downloads[8].setDownloadFileName.call_args.args[0] == "file (2).zip"


class TestHistoryOrdering:
    def test_tied_timestamps_newest_first(self, tmp_path, monkeypatch):
        """Same-tick finishes stay newest-first (id tie-breaker).

        record_download stamps time.time() internally; back-to-back
        finishes can share a timestamp on Windows' coarse clock (the
        same tie Storage.recent() already breaks with ``id DESC``).
        Without the tie-breaker, download_history() returned the OLDER
        row first and the dock's restored "newest first" list rendered
        an older download above a newer one.
        """
        import browser_core.storage as storage_module

        store = Storage(tmp_path / "browser.db")
        # Freeze the clock only inside storage's namespace.
        monkeypatch.setattr(
            storage_module, "time", type("T", (), {"time": staticmethod(lambda: 1000.0)})
        )
        store.record_download("https://a/first.zip", "first.zip", "completed")
        store.record_download("https://b/second.zip", "second.zip", "completed")
        rows = store.download_history()
        assert [row[1] for row in rows] == ["second.zip", "first.zip"]


class TestRetry:
    def test_interrupt_offers_retry_and_reruns_url(self, tmp_path):
        seen = []
        dock = _dock(tmp_path, retry_handler=seen.append)
        dock.handle_download(_download())
        states = _states()
        dock._on_state(dock._downloads[7], MagicMock(), states.DownloadInterrupted)
        if os.environ.get("LUCKYD_TEST_REAL_QT") == "1":
            # Real controls container was handed to the recording list;
            # the Retry QPushButton lives inside it.
            widgets = [w for _i, w in dock.list.set_calls if w is not None]
            texts = []
            for w in widgets:
                texts.append(getattr(w, "text", lambda: "")())
                texts.extend(c.text() for c in w.findChildren(_BTN_CLS))
            assert any("Retry" in t for t in texts)
        else:
            btn_cls = _BTN_CLS
            assert any("Retry" in str(c.args) for c in btn_cls.call_args_list)
        dock._retry_download(7)
        assert seen == ["https://example.com/file.zip"]

    def test_no_retry_without_handler(self, tmp_path):
        dock = _dock(tmp_path, retry_handler=None)
        dock.handle_download(_download())
        if os.environ.get("LUCKYD_TEST_REAL_QT") == "1":
            dock.list.set_calls.clear()
            dock._on_state(dock._downloads[7], MagicMock(), _states().DownloadInterrupted)
            for _item, widget in dock.list.set_calls:
                assert widget is None  # only the controls-removal call
            return
        dock.list.setItemWidget.reset_mock()
        dock._on_state(dock._downloads[7], MagicMock(), _states().DownloadInterrupted)
        for call in dock.list.setItemWidget.call_args_list:
            assert call.args[1] is None  # only the controls-removal call

    def test_retry_without_url_is_noop(self, tmp_path):
        seen = []
        dock = _dock(tmp_path, retry_handler=seen.append)
        dock._retry_download(999)
        assert seen == []


class TestHistoryOpen:
    """A restored previous-session row must open its FILE, not the folder.

    The row records the exact file name and the download dir is a known
    setting, but _open_item only consulted _paths (live downloads), so a
    double-click or the "Open File" context action on every restored row
    dumped the user into the downloads folder to hunt for the file by
    hand — while the data to open it directly was already on the row.
    """

    @staticmethod
    def _recording_open_url(monkeypatch):
        """Recording fakes for the module's QDesktopServices/QUrl globals.

        Works identically under stub and real Qt (the real classes have no
        reset_mock/call_args to assert on)."""
        calls = []

        class _FakeQUrl:
            @staticmethod
            def fromLocalFile(path):  # noqa: N802 - Qt API name
                calls.append(path)
                return path

        class _FakeDesk:
            @staticmethod
            def openUrl(_url):  # noqa: N802 - Qt API name
                return True

        monkeypatch.setattr(_downloads_mod, "QUrl", _FakeQUrl)
        monkeypatch.setattr(_downloads_mod, "QDesktopServices", _FakeDesk)
        return calls

    def test_open_item_opens_the_restored_file(self, tmp_path, monkeypatch):
        store = Storage(tmp_path / "browser.db")
        store.record_download("https://example.com/old.zip", "old.zip", "completed")
        (tmp_path / "old.zip").write_bytes(b"data")
        dock = _dock(tmp_path, storage=store)
        calls = self._recording_open_url(monkeypatch)
        item = MagicMock()
        item.data.return_value = -1  # the newest history row's did
        dock._open_item(item)
        assert calls == [str(tmp_path / "old.zip")]

    def test_missing_restored_file_falls_back_to_folder(self, tmp_path, monkeypatch):
        store = Storage(tmp_path / "browser.db")
        store.record_download("https://example.com/old.zip", "old.zip", "completed")
        dock = _dock(tmp_path, storage=store)  # the file is not on disk
        calls = self._recording_open_url(monkeypatch)
        item = MagicMock()
        item.data.return_value = -1
        dock._open_item(item)
        assert calls == [dock._target_dir()]


class TestSharedDownloadOwner:
    """BrowserApp._dispatch_download routes the SHARED profile's downloads
    through shared_download_owner: a persistent-profile download must never
    land in an incognito window's session-only dock (it would skip the
    persistent download history and lose its UI with the private window),
    and must never leak into a non-window (dialog) either."""

    @staticmethod
    def _win(incognito: bool = False):
        win = SimpleNamespace(incognito=incognito)
        win.downloads_handle = MagicMock()
        return win

    def test_active_normal_window_wins(self):
        active = self._win()
        other = self._win()
        assert shared_download_owner(active, [other, active]) is active

    def test_active_incognito_window_is_skipped(self):
        """The private window focused at download time must not own it."""
        private = self._win(incognito=True)
        normal = self._win()
        assert shared_download_owner(private, [normal, private]) is normal

    def test_dialog_active_falls_back_to_newest_normal_window(self):
        dialog = SimpleNamespace(title="Settings")  # no downloads_handle
        oldest, newest = self._win(), self._win()
        assert shared_download_owner(dialog, [oldest, newest]) is newest

    def test_dialog_active_skips_newest_incognito(self):
        """The windows[-1] fallback used to hand persistent downloads to a
        newer private window whenever any dialog held focus."""
        dialog = SimpleNamespace()
        normal = self._win()
        private = self._win(incognito=True)
        assert shared_download_owner(dialog, [normal, private]) is normal

    def test_no_persistent_window_means_no_owner(self):
        """Only private windows open: the shared profile has no live page, so
        nothing can accept the request — never the private dock."""
        private = self._win(incognito=True)
        assert shared_download_owner(private, [private]) is None
        assert shared_download_owner(None, []) is None

    def test_none_active_uses_newest_normal_window(self):
        normal = self._win()
        assert shared_download_owner(None, [normal]) is normal


class TestSystemDownloadsFolder:
    """Empty ``download_dir`` must mean the SYSTEM Downloads folder.

    settings.py documents the empty value as "system Downloads folder"
    and the Settings dialog's placeholder promises the same, but the
    dock hardcoded ``Path.home()/Downloads``. On a default-located
    profile the two agree; on every redirected one (OneDrive folder
    backup, a manual Properties → Location move, corporate policy) the
    Windows known folder points somewhere else entirely — downloads
    landed in a folder Windows does not present as Downloads, and "Open
    Downloads Folder" opened the wrong one.
    """

    def test_known_folder_wins_over_home_guess(self, monkeypatch):
        moved = "D:/Moved/Downloads"
        monkeypatch.setattr(_downloads_mod, "_known_downloads_dir", lambda: moved)
        assert _downloads_mod.default_downloads_dir() == moved

    def test_known_folder_failure_keeps_home_fallback(self, monkeypatch):
        monkeypatch.setattr(_downloads_mod, "_known_downloads_dir", lambda: "")
        assert _downloads_mod.default_downloads_dir() == str(Path.home() / "Downloads")

    def test_handle_download_targets_system_folder(self, monkeypatch, tmp_path):
        moved = str(tmp_path / "MovedDownloads")
        monkeypatch.setattr(_downloads_mod, "_known_downloads_dir", lambda: moved)
        dock = _dock(tmp_path)
        dock._settings.get.return_value = ""  # empty setting = the default
        dock.handle_download(_download())
        dock._downloads[7].setDownloadDirectory.assert_called_once_with(moved)
        assert dock._paths[7] == Path(moved) / "file.zip"
        assert dock._target_dir() == moved  # "Open Downloads Folder" agrees

    def test_explicit_download_dir_beats_system_folder(self, monkeypatch, tmp_path):
        monkeypatch.setattr(_downloads_mod, "_known_downloads_dir", lambda: "D:/Nope")
        dock = _dock(tmp_path)  # settings.get -> str(tmp_path)
        assert dock._target_dir() == str(tmp_path)
