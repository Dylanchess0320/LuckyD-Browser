"""Notes: quick local notes, persisted in the user data dir.

SQLite in ``DATA_DIR/notes.db`` (never the repo — the browser's data dir
is gitignored and survives installs). No cloud sync, no accounts; the
store is deliberately boring: create/edit/delete/search, newest first,
timestamps, and body previews for list rendering.

Pure stdlib — unit-testable without Qt. The dialog
(browser_ui/notes_dialog.py) and the Control API routes (/notes/*) both
sit on top of this module.
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from browser_core.settings import DATA_DIR

_SCHEMA = """
CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS notes_updated ON notes(updated DESC);
"""
#: Body preview length for list rendering.
PREVIEW_CHARS = 120


def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    return conn


class NotesStore:
    """Tiny notes store. Every method opens a short-lived connection —
    notes are human-frequency writes, and per-call connections keep the
    store safe to use from any thread without a lock."""

    def __init__(self, path: Path | None = None):
        self._path = Path(path) if path else DATA_DIR / "notes.db"
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with _connect(self._path) as conn:
            conn.executescript(_SCHEMA)

    # ── CRUD ──────────────────────────────────────────────────────────

    def add(self, title: str, body: str = "") -> dict:
        title = str(title or "").strip()
        body = str(body or "")
        now = time.time()
        with _connect(self._path) as conn:
            cur = conn.execute(
                "INSERT INTO notes (title, body, created, updated) VALUES (?,?,?,?)",
                (title, body, now, now),
            )
            note_id = int(cur.lastrowid or 0)
        return {"state": "ok", "id": note_id}

    def update(self, note_id: int, title: str, body: str) -> dict:
        try:
            note_id = int(note_id)
        except (TypeError, ValueError):
            return {"state": "error", "error": "invalid note id"}
        title = str(title or "").strip()
        body = str(body or "")
        with _connect(self._path) as conn:
            cur = conn.execute(
                "UPDATE notes SET title=?, body=?, updated=? WHERE id=?",
                (title, body, time.time(), note_id),
            )
        if cur.rowcount == 0:
            return {"state": "error", "error": "no such note"}
        return {"state": "ok", "id": note_id}

    def delete(self, note_id: int) -> dict:
        try:
            note_id = int(note_id)
        except (TypeError, ValueError):
            return {"state": "error", "error": "invalid note id"}
        with _connect(self._path) as conn:
            cur = conn.execute("DELETE FROM notes WHERE id=?", (note_id,))
        if cur.rowcount == 0:
            return {"state": "error", "error": "no such note"}
        return {"state": "ok", "id": note_id}

    def get(self, note_id: int) -> dict | None:
        try:
            note_id = int(note_id)
        except (TypeError, ValueError):
            return None
        with _connect(self._path) as conn:
            row = conn.execute(
                "SELECT id, title, body, created, updated FROM notes WHERE id=?",
                (note_id,),
            ).fetchone()
        return dict(row) if row is not None else None

    def list(self, query: str = "", limit: int = 500) -> list[dict]:
        """Notes newest-first; ``query`` filters title OR body (case-
        insensitive for ASCII).

        The query is USER DATA, not a pattern: ``%`` and ``_`` must match
        themselves (same contract as Storage.search_history). Unescaped,
        a search for ``snake_case`` turns ``_`` into a wildcard that
        matches ``snakeXcase``; stripping the metacharacters instead
        degraded ``50%`` to a bare ``50`` that matched ``150 miles``.
        """
        query = str(query or "").strip()
        with _connect(self._path) as conn:
            if query:
                esc = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                like = f"%{esc}%"
                rows = conn.execute(
                    "SELECT id, title, body, created, updated FROM notes "
                    "WHERE title LIKE ? ESCAPE '\\' OR body LIKE ? ESCAPE '\\' "
                    "ORDER BY updated DESC LIMIT ?",
                    (like, like, int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, title, body, created, updated FROM notes "
                    "ORDER BY updated DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
        notes = []
        for row in rows:
            note = dict(row)
            body = str(note.pop("body", "") or "")
            note["preview"] = " ".join(body.split())[:PREVIEW_CHARS]
            note["chars"] = len(body)
            notes.append(note)
        return notes

    def count(self) -> int:
        with _connect(self._path) as conn:
            row = conn.execute("SELECT COUNT(*) AS n FROM notes").fetchone()
        return int(row["n"] if row is not None else 0)
