"""Password-manager dialog: list, add/edit/delete, reveal, fill current page.

Built on Dylan's import workstream (browser_core/storage.py logins +
DPAPI at rest) via browser_core.password_manager.PasswordManager —
neither of those files is modified. The dialog is opened through the
Control API (POST /passwords/manage, marshaled to the GUI thread), so
no main_window.py change was needed this round.
"""

from __future__ import annotations

import time

from browser_core.password_manager import PasswordManager
from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

_MASK = "••••••••"


class _LoginEditor(QDialog):
    """Add/edit form for one login."""

    def __init__(self, manager: PasswordManager, origin="", username="", parent=None):
        super().__init__(parent)
        self.setWindowTitle("Add Login" if not origin else "Edit Login")
        self.setMinimumWidth(420)
        self._manager = manager

        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.origin_edit = QLineEdit(self)
        self.origin_edit.setPlaceholderText("https://example.com")
        self.origin_edit.setText(origin)
        self.user_edit = QLineEdit(self)
        self.user_edit.setPlaceholderText("you@example.com")
        self.user_edit.setText(username)
        self.pw_edit = QLineEdit(self)
        self.pw_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.pw_edit.setPlaceholderText("New password (leave empty to keep)" if origin else "")
        form.addRow("Site", self.origin_edit)
        form.addRow("Username", self.user_edit)
        form.addRow("Password", self.pw_edit)
        layout.addLayout(form)

        self.show_pw = QPushButton("Show", self)
        self.show_pw.setCheckable(True)
        self.show_pw.toggled.connect(self._toggle_echo)
        hint = QLabel("Passwords are stored encrypted (Windows DPAPI).", self)
        row = QHBoxLayout()
        row.addWidget(self.show_pw)
        row.addStretch(1)
        layout.addLayout(row)
        layout.addWidget(hint)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _toggle_echo(self, on: bool) -> None:
        self.pw_edit.setEchoMode(
            QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password
        )
        self.show_pw.setText("Hide" if on else "Show")

    def values(self) -> dict[str, str]:
        return {
            "origin_url": self.origin_edit.text().strip(),
            "username": self.user_edit.text().strip(),
            "password": self.pw_edit.text(),
        }


class PasswordsDialog(QDialog):
    """LuckyD Passwords — the in-app manager for saved logins."""

    def __init__(self, storage, fill_page=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("LuckyD Passwords")
        self.resize(760, 480)
        self._manager = PasswordManager(storage)
        # fill_page(origin, username, password) -> str|None; wired by the
        # opener so "Fill current page" runs JS in the ACTIVE tab.
        self._fill_page = fill_page

        layout = QVBoxLayout(self)

        self.search = QLineEdit(self)
        self.search.setPlaceholderText("Search saved sites…")
        self.search.textChanged.connect(self._reload)
        layout.addWidget(self.search)

        self.table = QTableWidget(0, 3, self)
        self.table.setHorizontalHeaderLabels(["Site", "Username", "Saved"])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.itemSelectionChanged.connect(self._update_details)
        layout.addWidget(self.table)

        # Selected-login details line: the password appears ONLY here and
        # only while Reveal is on — secrets never sit in the table items.
        self.details = QLabel("Select a login to see its details.", self)
        self.details.setWordWrap(True)
        layout.addWidget(self.details)

        row = QHBoxLayout()
        self.add_btn = QPushButton("Add", self)
        self.add_btn.clicked.connect(self._add)
        self.edit_btn = QPushButton("Edit", self)
        self.edit_btn.clicked.connect(self._edit)
        self.del_btn = QPushButton("Delete", self)
        self.del_btn.clicked.connect(self._delete)
        self.reveal_btn = QPushButton("Reveal", self)
        self.reveal_btn.setCheckable(True)
        self.reveal_btn.toggled.connect(self._set_reveal)
        self.copy_user_btn = QPushButton("Copy username", self)
        self.copy_user_btn.clicked.connect(self._copy_user)
        self.copy_pw_btn = QPushButton("Copy password", self)
        self.copy_pw_btn.clicked.connect(self._copy_pw)
        self.fill_btn = QPushButton("Fill current page", self)
        self.fill_btn.clicked.connect(self._fill_current)
        for btn in (
            self.add_btn,
            self.edit_btn,
            self.del_btn,
            self.reveal_btn,
            self.copy_user_btn,
            self.copy_pw_btn,
            self.fill_btn,
        ):
            row.addWidget(btn)
        row.addStretch(1)
        layout.addLayout(row)

        note = QLabel(
            "Passwords are encrypted at rest (Windows DPAPI) and shown only "
            "when you press Reveal.",
            self,
        )
        layout.addWidget(note)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=self)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._reveal = False
        self._reload()

    # ── table ────────────────────────────────────────────────────────

    def _reload(self) -> None:
        query = self.search.text().strip().lower()
        entries = self._manager.list_entries()
        if query:
            entries = [
                e
                for e in entries
                if query in str(e["origin_url"]).lower() or query in str(e["username"]).lower()
            ]
        self.table.setRowCount(0)
        self.table.setRowCount(len(entries))
        for row, entry in enumerate(entries):
            origin_item = QTableWidgetItem(str(entry["origin_url"]))
            origin_item.setData(Qt.ItemDataRole.UserRole, entry["username"])
            self.table.setItem(row, 0, origin_item)
            self.table.setItem(row, 1, QTableWidgetItem(str(entry["username"])))
            when = time.strftime("%Y-%m-%d", time.localtime(float(entry["created"] or 0)))
            self.table.setItem(row, 2, QTableWidgetItem(when))
        # Extra hidden column keeps the password off the table widget —
        # reveal/copy re-read via the manager instead of caching secrets
        # in Qt item data.

    def _selected(self) -> tuple[str, str] | None:
        sel = self.table.selectedItems()
        if not sel:
            return None
        row = sel[0].row()
        origin_item = self.table.item(row, 0)
        user_item = self.table.item(row, 1)
        if origin_item is None or user_item is None:
            return None
        return origin_item.text(), user_item.text()

    def _selected_login(self) -> dict | None:
        picked = self._selected()
        if picked is None:
            return None
        origin, user = picked
        for login in self._manager.find_for_url(origin):
            if login["username"] == user:
                return login
        return None

    # ── actions ──────────────────────────────────────────────────────

    def _add(self) -> None:
        dlg = _LoginEditor(self._manager, parent=self)
        while dlg.exec():
            vals = dlg.values()
            result = self._manager.add(vals["origin_url"], vals["username"], vals["password"])
            if result.get("state") == "ok":
                self._reload()
                return
            QMessageBox.warning(self, "Save login", str(result.get("error", "could not save")))
            dlg.show()
            break

    def _edit(self) -> None:
        picked = self._selected()
        if picked is None:
            return
        origin, user = picked
        dlg = _LoginEditor(self._manager, origin=origin, username=user, parent=self)
        while dlg.exec():
            vals = dlg.values()
            result = self._manager.update(
                origin,
                user,
                vals["origin_url"],
                vals["username"],
                vals["password"],
            )
            if result.get("state") == "ok":
                self._reload()
                return
            QMessageBox.warning(self, "Save login", str(result.get("error", "could not save")))
            dlg.show()
            break

    def _delete(self) -> None:
        picked = self._selected()
        if picked is None:
            return
        origin, user = picked
        answer = QMessageBox.question(
            self,
            "Delete login",
            f"Delete the saved login for {user} on {origin}?",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        result = self._manager.delete(origin, user)
        if result.get("state") != "ok":
            QMessageBox.warning(self, "Delete login", str(result.get("error", "failed")))
        self._reload()

    def _set_reveal(self, on: bool) -> None:
        self._reveal = on
        self.reveal_btn.setText("Hide" if on else "Reveal")
        self._update_details()

    def _update_details(self) -> None:
        """Details line for the selected row (password only when revealed)."""
        picked = self._selected()
        if picked is None:
            self.details.setText("Select a login to see its details.")
            return
        origin, user = picked
        if not self._reveal:
            self.details.setText(f"{user} @ {origin} — password hidden (press Reveal)")
            return
        login = self._selected_login()
        if login is None:
            self.details.setText(f"{user} @ {origin}")
            return
        self.details.setText(f"{user} @ {origin} — password: {login['password']}")

    def _copy_user(self) -> None:
        picked = self._selected()
        if picked is None:
            return
        QGuiApplication.clipboard().setText(picked[1])

    def _copy_pw(self) -> None:
        login = self._selected_login()
        if login is None:
            return
        QGuiApplication.clipboard().setText(str(login["password"]))

    def _fill_current(self) -> None:
        login = self._selected_login()
        if login is None:
            QMessageBox.information(self, "Fill current page", "Select a login first.")
            return
        if self._fill_page is None:
            QMessageBox.information(
                self, "Fill current page", "No web page is attached to this dialog."
            )
            return
        result = self._fill_page(
            str(login["origin_url"]), str(login["username"]), str(login["password"])
        )
        if result is not None:
            QMessageBox.warning(self, "Fill current page", str(result))
