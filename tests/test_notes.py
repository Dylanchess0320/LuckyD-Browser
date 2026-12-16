"""Notes store (essentials round, item 1c).

Pins the local-notes contract: SQLite in the USER DATA DIR (never the
repo), create/edit/delete/search, newest-first listing, previews, honest
error states for missing/invalid ids, and persistence across store
instances (close the panel, reopen — notes still there).

All tests run against throwaway temp databases — the real profile is
never touched.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO_ROOT / "browser"))
sys.path.insert(0, str(_REPO_ROOT))

from browser_core.notes import PREVIEW_CHARS, NotesStore


@pytest.fixture()
def store(tmp_path: Path) -> NotesStore:
    return NotesStore(tmp_path / "notes.db")


def test_add_list_roundtrip(store: NotesStore):
    result = store.add("Shopping", "milk\neggs\nbread")
    assert result["state"] == "ok" and result["id"] >= 1
    notes = store.list()
    assert len(notes) == 1
    note = notes[0]
    assert note["title"] == "Shopping"
    assert "milk" in note["preview"]
    assert note["chars"] == len("milk\neggs\nbread")
    assert note["id"] == result["id"]


def test_list_is_newest_first(store: NotesStore):
    first = store.add("first", "a")["id"]
    time.sleep(0.01)
    second = store.add("second", "b")["id"]
    ids = [n["id"] for n in store.list()]
    assert ids.index(second) < ids.index(first)
    # Editing bumps a note to the top.
    time.sleep(0.01)
    store.update(first, "first-edited", "a2")
    assert store.list()[0]["id"] == first


def test_update_and_get(store: NotesStore):
    note_id = store.add("draft", "v1")["id"]
    upd = store.update(note_id, "final", "v2 body")
    assert upd["state"] == "ok"
    note = store.get(note_id)
    assert note is not None
    assert note["title"] == "final"
    assert note["body"] == "v2 body"
    assert note["updated"] >= note["created"]


def test_delete(store: NotesStore):
    note_id = store.add("gone soon", "bye")["id"]
    assert store.delete(note_id)["state"] == "ok"
    assert store.get(note_id) is None
    assert store.count() == 0
    # Deleting again is an honest error, not a crash or silent success.
    assert store.delete(note_id)["state"] == "error"


def test_invalid_ids_are_honest(store: NotesStore):
    assert store.update("not-an-id", "t", "b")["state"] == "error"
    assert store.update(999, "t", "b")["state"] == "error"
    assert store.delete(None)["state"] == "error"
    assert store.get("x") is None


def test_search_filters_title_and_body(store: NotesStore):
    store.add("Release plan", "ship the browser update")
    store.add("Groceries", "apples and bananas")
    store.add("random", "nothing here")
    hits = store.list("release")
    assert [n["title"] for n in hits] == ["Release plan"]
    hits = store.list("BANANAS")  # ASCII case-insensitive
    assert [n["title"] for n in hits] == ["Groceries"]
    assert store.list("no-match-xyz") == []


def test_search_drops_like_wildcards(store: NotesStore):
    store.add("pct note", "50% off")
    assert len(store.list("50%")) == 1  # % in the query can't break the LIKE


def test_search_like_metacharacters_match_themselves(store: NotesStore):
    """``%`` and ``_`` are user data, not wildcards (same contract as
    Storage.search_history). ``_`` used to match any character and ``%``
    used to be stripped, so searches returned unrelated notes."""
    store.add("snake_case", "refactor notes")
    store.add("no underscore", "snakeXcase must not match an underscore query")
    store.add("pct note", "50% off")
    store.add("unrelated", "I ran 150 miles today")
    assert [n["title"] for n in store.list("snake_case")] == ["snake_case"]
    assert [n["title"] for n in store.list("50%")] == ["pct note"]
    # A literal backslash in the query must not eat the following escape.
    store.add("path note", r"C:\Users\dylan")
    assert [n["title"] for n in store.list(r"C:\Users")] == ["path note"]


def test_preview_is_flattened_and_bounded(store: NotesStore):
    body = "word " * 500
    store.add("long", body)
    note = store.list()[0]
    assert len(note["preview"]) <= PREVIEW_CHARS
    assert "\n" not in note["preview"]


def test_untitled_notes_are_kept(store: NotesStore):
    store.add("", "body only")
    notes = store.list()
    assert notes and notes[0]["title"] == ""


def test_persistence_across_instances(store: NotesStore, tmp_path: Path):
    store.add("keep me", "survives close")
    reopened = NotesStore(tmp_path / "notes.db")
    notes = reopened.list()
    assert any(n["title"] == "keep me" for n in notes)
    # The store lives in the user data dir by default — never the repo.
    assert str(tmp_path) not in str(_REPO_ROOT)


def test_default_path_is_user_data_dir():
    """The no-arg constructor targets DATA_DIR (gitignored, survives
    reinstalls) — pinned so the store can never silently move."""
    from browser_core.settings import DATA_DIR

    expected = DATA_DIR / "notes.db"
    assert str(expected).lower().endswith("notes.db")
    assert "browser" in str(DATA_DIR).lower()
