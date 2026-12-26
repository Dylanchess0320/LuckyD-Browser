"""History, Bookmarks, and Settings dialogs."""

from __future__ import annotations

import html
import time
from pathlib import Path

from browser_core.dashboard import ANIMATION_CHOICES
from browser_core.settings import SEARCH_ENGINES
from browser_ui.theme import THEMES
from PySide6.QtCore import Qt, QUrl
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)


class HistoryDialog(QDialog):
    def __init__(self, storage, open_url, parent=None):
        super().__init__(parent)
        self.setWindowTitle("History")
        self.resize(680, 500)
        self._storage = storage
        self._open_url = open_url

        layout = QVBoxLayout(self)
        self.search = QLineEdit(self)
        self.search.setPlaceholderText("Search history…")
        self.search.textChanged.connect(self._reload)
        self.list = QListWidget(self)
        self.list.itemDoubleClicked.connect(self._open)
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._context_menu)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=self)
        clear = QPushButton("Clear All History", self)
        clear.clicked.connect(self._clear)
        buttons.addButton(clear, QDialogButtonBox.ButtonRole.DestructiveRole)
        buttons.rejected.connect(self.reject)

        layout.addWidget(self.search)
        layout.addWidget(self.list)
        layout.addWidget(buttons)
        self._reload()

    def _reload(self) -> None:
        query = self.search.text().strip()
        rows = self._storage.search_history(query) if query else self._storage.recent(500)
        self.list.clear()
        for url, title, ts in rows:
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))
            item = QListWidgetItem(f"{when}   {title or url}\n{url}")
            item.setData(Qt.ItemDataRole.UserRole, url)
            self.list.addItem(item)

    def _open(self, item) -> None:
        self._open_url(QUrl(item.data(Qt.ItemDataRole.UserRole)))
        self.accept()

    def _clear(self) -> None:
        answer = QMessageBox.question(self, "Clear History", "Delete all browsing history?")
        if answer == QMessageBox.StandardButton.Yes:
            self._storage.clear_history()
            self._reload()

    def _context_menu(self, pos) -> None:
        """Right-click on a history item to delete it."""
        item = self.list.itemAt(pos)
        if item is None:
            return
        from PySide6.QtWidgets import QMenu

        menu = QMenu(self)
        url = item.data(Qt.ItemDataRole.UserRole)
        menu.addAction("Open in New Tab", lambda: self._open_url(QUrl(url)))
        menu.addSeparator()
        menu.addAction("Delete Entry", lambda: self._delete_item(item))
        menu.exec(self.list.mapToGlobal(pos))

    def _delete_item(self, item) -> None:
        """Delete a single history entry."""
        url = item.data(Qt.ItemDataRole.UserRole)
        if url:
            self._storage.delete_history_entry(url)
            self._reload()


class BookmarksDialog(QDialog):
    def __init__(self, storage, open_url, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Bookmarks")
        self.resize(680, 500)
        self._storage = storage
        self._open_url = open_url

        layout = QVBoxLayout(self)
        self.search = QLineEdit(self)
        self.search.setPlaceholderText("Search bookmarks…")
        self.search.textChanged.connect(self._reload)
        self.list = QListWidget(self)
        self.list.itemDoubleClicked.connect(self._open)

        row = QHBoxLayout()
        import_btn = QPushButton("Import from Chrome/Edge HTML…", self)
        import_btn.clicked.connect(self._import)
        export_btn = QPushButton("Export to HTML…", self)
        export_btn.clicked.connect(self._export)
        delete_btn = QPushButton("Delete Selected", self)
        delete_btn.clicked.connect(self._delete_selected)
        row.addWidget(import_btn)
        row.addWidget(export_btn)
        row.addWidget(delete_btn)
        row.addStretch(1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=self)
        buttons.rejected.connect(self.reject)

        layout.addWidget(self.search)
        layout.addLayout(row)
        layout.addWidget(self.list)
        layout.addWidget(buttons)
        self._reload()

    def _reload(self) -> None:
        query = self.search.text().strip().lower()
        self.list.clear()
        for url, title, folder, _created in self._storage.bookmarks():
            if query and query not in f"{title or ''} {url} {folder or ''}".lower():
                continue
            prefix = f"[{folder}] " if folder else ""
            item = QListWidgetItem(f"⭐ {prefix}{title or url}\n{url}")
            item.setData(Qt.ItemDataRole.UserRole, url)
            self.list.addItem(item)

    def _open(self, item) -> None:
        self._open_url(QUrl(item.data(Qt.ItemDataRole.UserRole)))
        self.accept()

    def _delete_selected(self) -> None:
        for item in self.list.selectedItems():
            self._storage.remove_bookmark(item.data(Qt.ItemDataRole.UserRole))
        self._reload()

    def _export(self) -> None:
        """Export bookmarks to Netscape bookmark format HTML."""
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Bookmarks",
            "bookmarks.html",
            "Bookmark HTML files (*.html *.htm);;All files (*.*)",
        )
        if not path:
            return
        bookmarks = self._storage.bookmarks()
        lines = [
            "<!DOCTYPE NETSCAPE-Bookmark-file-1>",
            "<META HTTP-EQUIV='Content-Type' CONTENT='text/html; charset=UTF-8'>",
            "<TITLE>Bookmarks</TITLE>",
            "<H1>Bookmarks</H1>",
            "<DL><p>",
        ]
        for url, title, folder, _created in bookmarks:
            label = html.escape(title or url)
            folder_attr = f' FOLDER="{html.escape(folder)}"' if folder else ""
            lines.append(f'    <DT><A HREF="{html.escape(url)}"{folder_attr}>{label}</A>')
        lines.append("</DL><p>")
        try:
            Path(path).write_text("\n".join(lines), encoding="utf-8")
            QMessageBox.information(
                self, "Export Bookmarks", f"Exported {len(bookmarks)} bookmarks."
            )
        except Exception as exc:
            QMessageBox.warning(
                self,
                "Export Error",
                f"Couldn't export bookmarks: {exc} — check that the folder is "
                "writable and try again",
            )

    def _import(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Import Bookmarks",
            "",
            "Bookmark HTML files (*.html *.htm);;All files (*.*)",
        )
        if not path:
            return
        count = self._storage.import_from_html(path)
        QMessageBox.information(self, "Import Bookmarks", f"Imported {count} bookmarks.")
        self._reload()


def _scrollable(page: QWidget) -> QScrollArea:
    """Wrap a settings tab page in a scroll area so the dialog can shrink
    freely — every row stays reachable by scrolling instead of clipping."""
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setWidget(page)
    return area


class SettingsDialog(QDialog):
    def __init__(self, settings, profile, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        # Freely resizable, including well below the old 480px floor —
        # tab pages scroll (see _scrollable), so nothing becomes unreadable.
        self.setMinimumSize(360, 300)
        self._settings = settings
        self._profile = profile

        layout = QVBoxLayout(self)
        tabs = QTabWidget(self)

        # ── General ───────────────────────────────────────────────
        general = QWidget(tabs)
        gform = QFormLayout(general)

        self.homepage = QLineEdit(settings.get("homepage", "newtab"))
        self.homepage.setPlaceholderText("newtab  or  https://example.com")
        gform.addRow("Homepage", self.homepage)

        self.startup_box = QComboBox(self)
        self.startup_box.addItem("Continue where you left off", "restore")
        self.startup_box.addItem("Open the New Tab page", "newtab")
        self.startup_box.setToolTip(
            '"Continue where you left off" reopens the tabs (and windows) you had\n'
            "open when you last closed the browser. Incognito is never restored."
        )
        mode = str(settings.get("startup_mode", "restore"))
        self.startup_box.setCurrentIndex(1 if mode == "newtab" else 0)
        gform.addRow("On startup", self.startup_box)

        self.engine = QComboBox(self)
        self.engine.addItems(list(SEARCH_ENGINES.keys()))
        self.engine.setCurrentText(settings.get("search_engine", "DuckDuckGo"))
        gform.addRow("Search engine", self.engine)

        dir_row = QHBoxLayout()
        self.dl_dir = QLineEdit(settings.get("download_dir", ""))
        self.dl_dir.setPlaceholderText("Default: system Downloads folder")
        browse = QPushButton("Browse…", self)
        browse.clicked.connect(self._browse_dir)
        dir_row.addWidget(self.dl_dir)
        dir_row.addWidget(browse)
        gform.addRow("Download folder", dir_row)

        self.bm_bar = QCheckBox("Show the bookmarks bar (Ctrl+Shift+B toggles it)", self)
        self.bm_bar.setChecked(bool(settings.get("bookmark_bar_visible", True)))
        gform.addRow(self.bm_bar)

        self.dash = QCheckBox("Live dashboard on new tabs (needs the Browser Control API)", self)
        self.dash.setChecked(bool(settings.get("dashboard_newtab", True)))
        gform.addRow(self.dash)

        self.assistant_startup = QCheckBox(
            "Remember my setup (reopen the AI assistant on startup)", self
        )
        self.assistant_startup.setToolTip(
            "Persist your workspace: the assistant panel reopens on launch, and\n"
            "your chosen AI provider/model and harness mode are already applied.\n"
            "Turn off for a clean browser with the assistant hidden until you need it."
        )
        self.assistant_startup.setChecked(bool(settings.get("assistant_visible_startup", True)))
        gform.addRow(self.assistant_startup)

        self.autostart = QCheckBox(
            "Start the coding-agent backend (luckyd-code.exe) on launch", self
        )
        self.autostart.setChecked(bool(settings.get("harness_autostart", True)))
        gform.addRow(self.autostart)

        self.memory_saver = QCheckBox("Memory saver (sleep idle background tabs)", self)
        self.memory_saver.setToolTip(
            "Freeze background tabs after 5 minutes, then discard them after 15.\n"
            "Pinned, audible, and local platform tabs stay awake."
        )
        self.memory_saver.setChecked(bool(settings.get("memory_saver", True)))
        gform.addRow(self.memory_saver)

        self.video_decode = QComboBox(self)
        self.video_decode.addItem("Balanced (recommended — restart to apply)", "balanced")
        self.video_decode.addItem("Software decoding (safest colors, slower)", "software")
        self.video_decode.addItem(
            "Hardware decoding (fastest; may tint on old drivers)", "hardware"
        )
        self.video_decode.setToolTip(
            "Balanced = GPU-accelerated video + compositing with a color pin:\n"
            "smooth YouTube and correct colors on most GPUs.\n"
            "Software = CPU decoding; reliable colors even on drivers whose\n"
            "hardware video path is broken (older AMD showed black-and-white\n"
            "or tinted video), but slower and heavier on the CPU.\n"
            "Hardware = no restrictions; fastest on new drivers, riskiest on old."
        )
        try:
            from browser_core.settings import effective_video_decode_mode

            _vd_mode = effective_video_decode_mode(settings)
        except Exception:
            _vd_mode = "balanced"
        _vd_index = self.video_decode.findData(_vd_mode)
        self.video_decode.setCurrentIndex(_vd_index if _vd_index >= 0 else 0)
        gform.addRow("Video decoding", self.video_decode)

        self.cdp_debug = QCheckBox("CDP remote debugging (agent vision; restart to apply)", self)
        self.cdp_debug.setToolTip(
            "ON = localhost:9222 DevTools endpoint for the agent driver and\n"
            "GPU-safe screenshots (loopback only, same as the control server).\n"
            "OFF = no debug port; agent vision and deep control degrade."
        )
        self.cdp_debug.setChecked(bool(settings.get("cdp_debugging", False)))
        gform.addRow(self.cdp_debug)

        tabs.addTab(_scrollable(general), "General")

        # ── Privacy ───────────────────────────────────────────────
        privacy = QWidget(tabs)
        pform = QFormLayout(privacy)

        self.adblock = QCheckBox("Block ads and trackers", self)
        self.adblock.setChecked(bool(settings.get("adblock_enabled", True)))
        pform.addRow(self.adblock)

        self.https_only = QCheckBox("HTTPS-Only Mode (upgrade public http:// sites)", self)
        self.https_only.setToolTip(
            "Main-frame http:// navigations on the public internet become https://.\n"
            "Localhost and private LAN addresses are never rewritten."
        )
        self.https_only.setChecked(bool(settings.get("https_only", True)))
        pform.addRow(self.https_only)

        clear_row = QHBoxLayout()
        cache_btn = QPushButton("Clear Cache", self)
        cache_btn.clicked.connect(self._clear_cache)
        cookies_btn = QPushButton("Clear Cookies", self)
        cookies_btn.clicked.connect(self._clear_cookies)
        perm_btn = QPushButton("Site permissions…", self)
        perm_btn.clicked.connect(self._open_permissions)
        clear_row.addWidget(cache_btn)
        clear_row.addWidget(cookies_btn)
        clear_row.addWidget(perm_btn)
        clear_row.addStretch(1)
        pform.addRow(clear_row)

        tabs.addTab(_scrollable(privacy), "Privacy")

        # ── Appearance ────────────────────────────────────────────
        appearance = QWidget(tabs)
        aform = QFormLayout(appearance)

        self.display_name = QLineEdit(settings.get("browser_display_name", ""))
        self.display_name.setPlaceholderText("LuckyD Browser")
        self.display_name.setToolTip(
            "Call the browser whatever you want — the name shows in the\n"
            "window title, on the homepage and in About. Display only:\n"
            "the app itself keeps its real name. Blank = LuckyD Browser."
        )
        aform.addRow("Browser name", self.display_name)

        self.home_anim = QComboBox(self)
        for _anim_key, _anim_label in ANIMATION_CHOICES:
            self.home_anim.addItem(_anim_label, _anim_key)
        _anim_keys = [k for k, _ in ANIMATION_CHOICES]
        _current_anim = settings.get("homepage_animation", "aurora")
        self.home_anim.setCurrentIndex(
            _anim_keys.index(_current_anim) if _current_anim in _anim_keys else 0
        )
        self.home_anim.setToolTip(
            "Ambient homepage animation that reacts to the mouse.\n"
            "Off removes it completely. Honors reduced-motion settings\n"
            "and pauses while the window is hidden."
        )
        aform.addRow("Homepage animation", self.home_anim)

        self.theme_box = QComboBox(self)
        self.theme_box.addItems([THEMES[k]["label"] for k in THEMES])
        current_theme = settings.get("theme", "neon")
        if current_theme in THEMES:
            self.theme_box.setCurrentText(THEMES[current_theme]["label"])
        aform.addRow("Theme", self.theme_box)

        self.zoom_box = QComboBox(self)
        self._zoom_values = [0.5, 0.67, 0.75, 0.8, 0.9, 1.0, 1.1, 1.25, 1.5, 1.75, 2.0]
        for value in self._zoom_values:
            self.zoom_box.addItem(f"{round(value * 100)}%", value)
        try:
            current_zoom = float(settings.get("zoom_factor", 1.0) or 1.0)
        except (TypeError, ValueError):
            current_zoom = 1.0
        nearest = min(
            range(len(self._zoom_values)), key=lambda i: abs(self._zoom_values[i] - current_zoom)
        )
        self.zoom_box.setCurrentIndex(nearest)
        aform.addRow("Default zoom", self.zoom_box)

        self.zoom_memory = QCheckBox("Remember zoom level per website", self)
        self.zoom_memory.setToolTip(
            "Zoom a page with Ctrl +/-/0 or Ctrl+Scroll and LuckyD reopens that\n"
            "site at your level next time. Resetting to 100% forgets the site."
        )
        self.zoom_memory.setChecked(bool(settings.get("zoom_remember", True)))
        aform.addRow(self.zoom_memory)

        tabs.addTab(_scrollable(appearance), "Appearance")

        # ── Connections (LuckyD Chat: Hub + Claw on Dylan's PC) ────
        # This tab is always added. It used to be gated on the retired-tools
        # switch (2026-10-22), which was a live bug: the page widget is built
        # either way, and a page that is never handed to the tab stack is
        # never hidden — it floated visible over the tab bar and the current
        # page, burying the other tabs. accept() saves the fields either
        # way, so stored Hub/Claw tokens and addresses are preserved.
        connections = QWidget(tabs)
        cform = QFormLayout(connections)

        info = QLabel(
            "Optional. LuckyD Chat stays local until BOTH an address and a token "
            "are set here. Hub chat and Claw tasks only appear when connected."
        )
        info.setWordWrap(True)
        info.setObjectName("muted")
        cform.addRow(info)

        self.hub_url = QLineEdit(settings.get("hub_url", ""))
        self.hub_url.setPlaceholderText("http://host:port")
        cform.addRow("Hub address", self.hub_url)
        self.hub_token = QLineEdit(settings.get("hub_token", ""))
        self.hub_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.hub_token.setPlaceholderText("Hub token")
        cform.addRow("Hub token", self.hub_token)

        self.claw_url = QLineEdit(settings.get("claw_url", ""))
        self.claw_url.setPlaceholderText("http://host:port")
        cform.addRow("Claw address", self.claw_url)
        self.claw_token = QLineEdit(settings.get("claw_token", ""))
        self.claw_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.claw_token.setPlaceholderText("Claw token")
        cform.addRow("Claw token", self.claw_token)

        tabs.addTab(_scrollable(connections), "Connections")

        # ── Updates ───────────────────────────────────────────────
        updates = QWidget(tabs)
        uform = QFormLayout(updates)

        # In-app updater (GitHub releases API + Atom fallback). Frozen
        # Windows builds can download and run the installer; other builds
        # open the release page for a manual download.
        self.update_note = QLabel(
            "LuckyD checks GitHub for new releases and can install them on "
            "Windows. Source and Linux builds open the release page."
        )
        self.update_note.setWordWrap(True)
        uform.addRow(self.update_note)
        self.update_auto = QCheckBox("Check for updates automatically on startup", updates)
        self.update_auto.setChecked(bool(settings.get("update_auto_check", True)))
        uform.addRow(self.update_auto)
        self.update_now = QPushButton("Check for Updates")
        self.update_now.clicked.connect(self._check_updates)
        uform.addRow(self.update_now)

        tabs.addTab(_scrollable(updates), "Updates")

        layout.addWidget(tabs)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _open_permissions(self) -> None:
        opener = getattr(self.parent(), "open_site_permissions", None)
        if callable(opener):
            opener()

    def _open_releases_page(self) -> None:
        """Open the GitHub releases page."""
        opener = getattr(self.parent(), "_open_releases_page", None)
        if callable(opener):
            opener()

    def _check_updates(self) -> None:
        """Close Settings without committing unsaved edits and run the live update check."""
        checker = getattr(self.parent(), "check_for_updates", None)
        if callable(checker):
            self.reject()
            checker(silent=False)
        else:
            self._open_releases_page()

    def _browse_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Choose Download Folder")
        if path:
            self.dl_dir.setText(path)

    def _clear_cache(self) -> None:
        self._profile.clearHttpCache()
        toast = getattr(self.parent(), "toast", None)
        if callable(toast):
            toast("HTTP cache cleared.", "ok")

    def _clear_cookies(self) -> None:
        self._profile.cookieStore().deleteAllCookies()
        # Loopback dashboard/terminal tabs authenticate with HttpOnly session
        # cookies seeded at window creation. Clearing everything also wiped
        # those, leaving the built-in pages logged out until a restart.
        app = getattr(self.parent(), "_app", None)
        install = getattr(app, "install_local_auth_cookies", None)
        refreshed = False
        if callable(install):
            install(self._profile)
            refreshed = True
        toast = getattr(self.parent(), "toast", None)
        if callable(toast):
            toast(
                "Cookies cleared; local LuckyD sessions refreshed."
                if refreshed
                else "All cookies deleted.",
                "ok",
            )

    def accept(self) -> None:
        self._settings.set("homepage", self.homepage.text().strip() or "newtab")
        self._settings.set("startup_mode", self.startup_box.currentData() or "restore")
        self._settings.set("search_engine", self.engine.currentText())
        self._settings.set("adblock_enabled", self.adblock.isChecked())
        self._settings.set("https_only", self.https_only.isChecked())
        self._settings.set("memory_saver", self.memory_saver.isChecked())
        _vd_mode = str(self.video_decode.currentData() or "balanced")
        self._settings.set("video_decode_mode", _vd_mode)
        # Legacy mirror for older builds (True = hardware path allowed).
        self._settings.set("hw_video_decode", _vd_mode != "software")
        self._settings.set("cdp_debugging", self.cdp_debug.isChecked())
        self._settings.set("harness_autostart", self.autostart.isChecked())
        self._settings.set("dashboard_newtab", self.dash.isChecked())
        self._settings.set("assistant_visible_startup", self.assistant_startup.isChecked())
        self._settings.set("bookmark_bar_visible", self.bm_bar.isChecked())
        self._settings.set("download_dir", self.dl_dir.text().strip())
        self._settings.set("zoom_factor", float(self.zoom_box.currentData() or 1.0))
        self._settings.set("zoom_remember", self.zoom_memory.isChecked())
        self._settings.set("browser_display_name", self.display_name.text().strip())
        self._settings.set("homepage_animation", self.home_anim.currentData() or "off")
        self._settings.set("hub_url", self.hub_url.text().strip())
        self._settings.set("hub_token", self.hub_token.text().strip())
        self._settings.set("claw_url", self.claw_url.text().strip())
        self._settings.set("claw_token", self.claw_token.text().strip())
        self._settings.set("update_auto_check", self.update_auto.isChecked())
        # Theme: find the key for the selected label
        selected_label = self.theme_box.currentText()
        for k, v in THEMES.items():
            if v["label"] == selected_label:
                self._settings.set("theme", k)
                break
        super().accept()


class ScriptsDialog(QDialog):
    """Userscript manager: enable/disable, rescan, open the scripts folder."""

    def __init__(self, engine, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Extensions (userscripts)")
        self.resize(560, 420)
        self._engine = engine

        layout = QVBoxLayout(self)
        hint = QLabel(
            "Drop .user.js files into the user scripts folder, then Rescan. "
            "Built-ins ship with the browser.",
            self,
        )
        hint.setWordWrap(True)
        hint.setObjectName("muted")  # theme.py: QLabel#muted
        layout.addWidget(hint)
        self.list = QListWidget(self)
        self.list.itemChanged.connect(self._toggled)
        layout.addWidget(self.list)

        row = QHBoxLayout()
        open_btn = QPushButton("Open user scripts folder", self)
        open_btn.clicked.connect(self._open_folder)
        rescan_btn = QPushButton("Rescan", self)
        rescan_btn.clicked.connect(self._reload)
        close_btn = QPushButton("Close", self)
        close_btn.clicked.connect(self.accept)
        row.addWidget(open_btn)
        row.addWidget(rescan_btn)
        row.addStretch(1)
        row.addWidget(close_btn)
        layout.addLayout(row)
        self._reload()

    def _reload(self) -> None:
        self._engine.rescan()
        self.list.blockSignals(True)
        self.list.clear()
        for script in self._engine.scripts():
            tag = "built-in" if script.builtin else "user"
            item = QListWidgetItem(f"{script.name}  ({tag})")
            item.setToolTip(
                f"{script.path}\nmatches: {', '.join(script.matches)}\nrun at: {script.run_at}"
            )
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Checked
                if self._engine.is_enabled(script)
                else Qt.CheckState.Unchecked
            )
            item.setData(Qt.ItemDataRole.UserRole, script)
            self.list.addItem(item)
        self.list.blockSignals(False)

    def _toggled(self, item) -> None:
        script = item.data(Qt.ItemDataRole.UserRole)
        if script is not None:
            self._engine.set_enabled(script, item.checkState() == Qt.CheckState.Checked)

    def _open_folder(self) -> None:
        from PySide6.QtGui import QDesktopServices

        self._engine.rescan()  # ensures the folder exists
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._engine.user_dir())))


class PermissionsDialog(QDialog):
    """List remembered camera / mic / location / notification decisions."""

    def __init__(self, store, origin: str = "", parent=None):
        super().__init__(parent)
        self.setWindowTitle("Site permissions")
        self.resize(560, 420)
        self._store = store
        self._focus = origin or ""

        layout = QVBoxLayout(self)
        hint = QLabel(
            "LuckyD remembers Allow/Block for camera, microphone, location, "
            "and notifications. Reset a site to be asked again next time.",
            self,
        )
        hint.setWordWrap(True)
        hint.setObjectName("muted")  # theme.py: QLabel#muted
        layout.addWidget(hint)
        if self._focus:
            layout.addWidget(QLabel(f"Current site: {self._focus}", self))
        self.list = QListWidget(self)
        layout.addWidget(self.list)

        row = QHBoxLayout()
        reset = QPushButton("Reset selected", self)
        reset.clicked.connect(self._reset_selected)
        reset_all = QPushButton("Reset all", self)
        reset_all.clicked.connect(self._reset_all)
        close_btn = QPushButton("Close", self)
        close_btn.clicked.connect(self.accept)
        row.addWidget(reset)
        row.addWidget(reset_all)
        row.addStretch(1)
        row.addWidget(close_btn)
        layout.addLayout(row)
        self._reload()

    def _reload(self) -> None:
        from browser_core.permissions import feature_label

        self.list.clear()
        rows = self._store.sites()
        if self._focus:
            focused = [(o, d) for o, d in rows if o == self._focus]
            others = [(o, d) for o, d in rows if o != self._focus]
            rows = focused + others
        if not rows:
            item = QListWidgetItem("No remembered site permissions yet.")
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.list.addItem(item)
            return
        for origin, decisions in rows:
            bits = [(k, v) for k, v in sorted(decisions.items()) if v in ("allow", "deny")]
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, origin)
            card = QWidget(self.list)
            lay = QVBoxLayout(card)
            lay.setContentsMargins(10, 8, 10, 8)
            lay.setSpacing(4)
            head = QLabel(origin, card)
            font = head.font()
            font.setBold(True)
            head.setFont(font)
            lay.addWidget(head)
            grid = QGridLayout()
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setColumnStretch(0, 1)
            for row_idx, (key, decision) in enumerate(bits):
                name = QLabel(feature_label(key), card)
                name.setObjectName("muted")
                switch = QCheckBox(card)
                switch.setObjectName("perm_switch")  # styled in theme.py
                switch.setChecked(decision == "allow")
                switch.setToolTip(
                    "Allowed — flip to block" if decision == "allow" else "Blocked — flip to allow"
                )
                switch.toggled.connect(lambda on, o=origin, k=key: self._toggled(o, k, on))
                grid.addWidget(name, row_idx, 0)
                grid.addWidget(switch, row_idx, 1)
            lay.addLayout(grid)
            item.setSizeHint(card.sizeHint())
            self.list.addItem(item)
            self.list.setItemWidget(item, card)

    def _toggled(self, origin: str, key: str, on: bool) -> None:
        """Flip one remembered decision via its toggle switch."""
        self._store.set(origin, key, "allow" if on else "deny")

    def _reset_selected(self) -> None:
        for item in self.list.selectedItems():
            origin = item.data(Qt.ItemDataRole.UserRole)
            if origin:
                self._store.clear_origin(origin)
        self._reload()

    def _reset_all(self) -> None:
        if (
            QMessageBox.question(self, "Reset permissions", "Forget every saved site permission?")
            == QMessageBox.StandardButton.Yes
        ):
            self._store.clear_all()
            self._reload()
