"""Notes panel: quick local notes — list/search on the left, editor right.

Sits on browser_core.notes.NotesStore (SQLite in the user data dir — no
cloud, no repo). Auto-saves with a short debounce while typing and on
selection change/close, so "simple and fast" is literal: type, switch,
done. Opened through the Control API (POST /notes/manage → GuiInvoker →
BrowserApp.open_notes_dialog), same pattern as the Passwords dialog, so
no main_window.py change is needed.
"""

from __future__ import annotations

import time

from browser_core.notes import NotesStore
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

_SAVE_DEBOUNCE_MS = 400


class NotesDialog(QDialog):
    """LuckyD Notes — create/edit/delete/search, persisted locally."""

    def __init__(self, store: NotesStore, parent=None):
        super().__init__(parent)
        self.setWindowTitle("LuckyD Notes")
        self.resize(860, 540)
        self._store = store
        self._current_id: int | None = None
        self._loading = False

        root = QHBoxLayout(self)

        # ── left: search + list + actions ─────────────────────────────
        left = QVBoxLayout()
        self.search = QLineEdit(self)
        self.search.setPlaceholderText("Search notes…")
        self.search.textChanged.connect(self._reload_list)
        left.addWidget(self.search)

        self.list = QListWidget(self)
        self.list.setMinimumWidth(280)
        self.list.currentItemChanged.connect(self._on_note_selected)
        left.addWidget(self.list, 1)

        actions = QHBoxLayout()
        new_btn = QPushButton("New Note", self)
        new_btn.clicked.connect(self._new_note)
        self.delete_btn = QPushButton("Delete", self)
        self.delete_btn.clicked.connect(self._delete_current)
        self.count_label = QLabel("", self)
        actions.addWidget(new_btn)
        actions.addWidget(self.delete_btn)
        actions.addStretch(1)
        actions.addWidget(self.count_label)
        left.addLayout(actions)
        root.addLayout(left, 1)

        # ── right: title + body editor ───────────────────────────────
        right = QVBoxLayout()
        self.title = QLineEdit(self)
        self.title.setPlaceholderText("Note title")
        right.addWidget(self.title)
        self.body = QPlainTextEdit(self)
        self.body.setPlaceholderText("Write anything — saved automatically.")
        right.addWidget(self.body, 1)
        self.status = QLabel("Saved locally · no cloud", self)
        right.addWidget(self.status)
        root.addLayout(right, 2)

        # Debounced autosave: typing settles → save; also on selection
        # change and close so nothing is ever lost mid-thought.
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(_SAVE_DEBOUNCE_MS)
        self._save_timer.timeout.connect(self._save_current)
        self.title.textChanged.connect(self._on_edited)
        self.body.textChanged.connect(self._on_edited)

        self._reload_list()

    # ── list / selection ─────────────────────────────────────────────

    def _reload_list(self) -> None:
        """Refresh the list for the current search text, keeping the
        current note selected when it still matches."""
        notes = self._store.list(self.search.text())
        selected_id = self._current_id
        self._loading = True
        self.list.blockSignals(True)
        self.list.clear()
        row_for_selected = -1
        for row, note in enumerate(notes):
            title = note["title"] or "(untitled)"
            snippet = note.get("preview", "")
            label = f"{title}\n{snippet}" if snippet else title
            item = QListWidgetItem(label)
            item.setData(0x0100, int(note["id"]))
            self.list.addItem(item)
            if selected_id is not None and int(note["id"]) == selected_id:
                row_for_selected = row
        self.list.blockSignals(False)
        self._loading = False
        if row_for_selected >= 0:
            self.list.setCurrentRow(row_for_selected)
        self.count_label.setText(f"{len(notes)} note{'s' if len(notes) != 1 else ''}")

    def _on_note_selected(self, current, _previous) -> None:
        if self._loading:
            return
        # Flush any pending edits to the PREVIOUS note before switching.
        self._save_current()
        if current is None:
            self._current_id = None
            return
        note_id = current.data(0x0100)
        note = self._store.get(int(note_id)) if note_id is not None else None
        if note is None:
            return
        self._current_id = int(note["id"])
        self._loading = True
        self.title.setText(str(note.get("title", "") or ""))
        self.body.setPlainText(str(note.get("body", "") or ""))
        self._loading = False
        self.status.setText(self._saved_label())

    # ── editing / autosave ───────────────────────────────────────────

    def _on_edited(self) -> None:
        if self._loading:
            return
        if self._current_id is None and (
            self.title.text().strip() or self.body.toPlainText().strip()
        ):
            # First keystroke in a fresh editor creates the note.
            result = self._store.add(self.title.text(), self.body.toPlainText())
            self._current_id = int(result.get("id", 0))
            self._reload_list()
        self._save_timer.start()

    def _save_current(self) -> None:
        if self._save_timer.isActive():
            self._save_timer.stop()
        if self._current_id is None:
            return
        result = self._store.update(
            self._current_id, self.title.text(), self.body.toPlainText()
        )
        if result.get("state") == "ok":
            self.status.setText(self._saved_label())
            self._reload_list()

    @staticmethod
    def _saved_label() -> str:
        stamp = time.strftime("%H:%M:%S")
        return f"Saved locally at {stamp} · no cloud"

    # ── actions ──────────────────────────────────────────────────────

    def _new_note(self) -> None:
        self._save_current()
        self._current_id = None
        self._loading = True
        self.title.clear()
        self.body.clear()
        self._loading = False
        self.title.setFocus()

    def _delete_current(self) -> None:
        if self._current_id is None:
            return
        note_id = self._current_id
        self._store.delete(note_id)
        self._current_id = None
        self._loading = True
        self.title.clear()
        self.body.clear()
        self._loading = False
        self._reload_list()

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt API name)
        self._save_current()
        super().closeEvent(event)
