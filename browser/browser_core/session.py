"""Session persistence: restore open tabs on the next launch.

"Continue where you left off" — every non-incognito window periodically
snapshots its tabs (URL, title, pinned state, active index) to a JSON file.
On startup the BrowserApp reopens them. Writes are atomic (tmp + replace) so
a crash mid-save can never corrupt the previous session.

Pure Python — no Qt imports — so the whole module is unit-testable headless.
Set LUCKYD_SESSION_PATH to redirect the storage file (used by the selftest
and by portable installs).
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import time
from pathlib import Path


def _data_dir() -> Path:
    if getattr(sys, "frozen", False):
        base = os.environ.get("LOCALAPPDATA", "").strip()
        if base:
            return Path(base) / "LuckyDBrowser"
        return Path.home() / "AppData" / "Local" / "LuckyDBrowser"
    return Path(__file__).resolve().parent.parent / "data"


DATA_DIR = _data_dir()

SESSION_VERSION = 1

# Safety rails: a runaway session can never restore an unusable wall of tabs.
MAX_WINDOWS = 5
MAX_TABS_PER_WINDOW = 50

# Schemes worth restoring. Internal pages (dashboard, terminal) are plain
# localhost http URLs, so they ride along naturally; about:/view-source: and
# friends are deliberately dropped.
_RESTORABLE_PREFIXES = ("http://", "https://", "file://")


def session_path() -> Path:
    """Where the session file lives (env override wins)."""
    override = os.environ.get("LUCKYD_SESSION_PATH", "").strip()
    if override:
        return Path(override)
    return DATA_DIR / "session.json"


def is_restorable(url: str) -> bool:
    """True when `url` is worth reopening next launch."""
    return url.startswith(_RESTORABLE_PREFIXES)


def effective_url(pending_url: str | None, live_url: str | None) -> str:
    """The URL a tab should be treated as having.

    A lazily restored tab has not loaded yet: its live URL is still
    ``about:blank`` while the URL it *will* load sits in its pending slot.
    Snapshots, duplicate/copy actions, and the closed-tab stack must all
    see the pending URL, or deferred tabs silently lose their page.
    """
    pending = (pending_url or "").strip()
    return pending if pending else (live_url or "")


def plan_restore(tabs: list, current: int = 0) -> tuple[list[dict], int]:
    """Plan a lazy session restore: which restored tabs load immediately.

    Returns ``(plan, current_index)``. Plan entries copy the restorable
    saved records (dicts with an http/https/file URL) in order, each with
    a ``load_now`` flag. Only the active tab loads eagerly — every other
    tab is created deferred and loads on first activation, so restoring
    a 30-tab session no longer spawns 30 Chromium renderers at startup.
    ``current`` is clamped into range (0 when there is nothing to show).
    """
    records = [
        rec
        for rec in (tabs or [])
        if isinstance(rec, dict) and is_restorable(str(rec.get("url") or ""))
    ]
    # Same runaway-session rail as window_record() enforces on the save
    # path: the session file can be hand-edited, recovered, or foreign
    # (load() clamps only the WINDOW count; load_previous() validates
    # nothing per window), so the planner itself must never hand the GUI
    # a wall of tabs. Keep the first MAX_TABS_PER_WINDOW records —
    # exactly what the app's own save path would have written.
    records = records[:MAX_TABS_PER_WINDOW]
    if not records:
        return [], 0
    try:
        current_index = int(current)
    except (TypeError, ValueError):
        current_index = 0
    current_index = max(0, min(current_index, len(records) - 1))
    plan = []
    for i, rec in enumerate(records):
        entry = dict(rec)
        entry["load_now"] = i == current_index
        plan.append(entry)
    return plan, current_index


def tab_record(url: str, title: str = "", pinned: bool = False, group: str = "") -> dict | None:
    """One tab's serializable state, or None when not restorable."""
    if not is_restorable(url):
        return None
    rec = {"url": url, "title": (title or "")[:200], "pinned": bool(pinned)}
    if group:
        rec["group"] = str(group)
    return rec


def window_record(tabs: list[dict], current: int = 0, groups: dict | None = None) -> dict | None:
    """One window's serializable state, or None when it has no restorable tabs."""
    tabs = [t for t in tabs if t is not None][:MAX_TABS_PER_WINDOW]
    if not tabs:
        return None
    record = {"tabs": tabs, "current": max(0, min(int(current), len(tabs) - 1))}
    if groups:
        record["groups"] = groups
    return record


class SessionStore:
    """JSON-backed record of open windows/tabs with safe atomic writes."""

    def __init__(self, path: Path | None = None):
        self._path = Path(path) if path is not None else session_path()
        # Serialized payload of the last successful save by THIS store.
        # The autosave fires on every tab/URL change; when nothing actually
        # changed, re-writing the file (plus the .prev copy) is pure I/O
        # churn on the GUI thread's debounce timer.
        self._last_payload: str | None = None

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> dict:
        """Return the saved session ({"version", "saved_at", "windows"}), {} on any problem."""
        try:
            data = json.loads(self._path.read_text(encoding="utf-8-sig"))
        except Exception:
            with contextlib.suppress(Exception):
                if self._path.exists():
                    corrupt = self._path.with_name(f"session.corrupt.{int(time.time())}.json")
                    self._path.replace(corrupt)
            return {}
        if not isinstance(data, dict) or data.get("version") != SESSION_VERSION:
            return {}
        windows = data.get("windows")
        if not isinstance(windows, list):
            return {}
        # Clamp to the safety rails even if the file was hand-edited.
        data["windows"] = windows[:MAX_WINDOWS]
        return data

    def save(self, windows: list[dict]) -> bool:
        """Persist the window snapshots atomically. Returns success."""
        payload = {
            "version": SESSION_VERSION,
            "saved_at": time.time(),
            "windows": windows[:MAX_WINDOWS],
        }
        # Coalesce: the debounced autosave fires on every tab change, but
        # many snapshots are identical (title/icon churn). Skip the write
        # entirely when this store already saved the same windows payload
        # and the file is still there. saved_at is deliberately excluded
        # from the comparison — it is the only field that would differ.
        windows_key = json.dumps(payload["windows"], sort_keys=True, default=str)
        if windows_key == self._last_payload and self._path.exists():
            return True
        tmp = None
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            # Unique tmp name per process: two browser windows saving at once
            # must not clobber each other's staging file (last-writer-wins on
            # the final replace is fine; a torn tmp file is not).
            import secrets

            tmp = self._path.with_name(
                f"{self._path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
            )
            tmp.write_text(json.dumps(payload, indent=1), encoding="utf-8")
            # Preserve previous generation before overwriting — copy old file
            # to .prev so "Reopen Previous Session" works, then atomically
            # replace current with tmp. No window where neither exists.
            if self._path.exists():
                with contextlib.suppress(Exception):
                    # Copy, don't move, so we keep old content as backup.
                    self._prev_path().write_bytes(self._path.read_bytes())
            tmp.replace(self._path)
            self._last_payload = windows_key
        except Exception:
            return False
        finally:
            # Don't leak staging files after a failed save.
            if tmp is not None:
                with contextlib.suppress(Exception):
                    tmp.unlink()
        return True

    def _prev_path(self) -> Path:
        return self._path.with_name(self._path.stem + ".prev" + self._path.suffix)

    def load_previous(self) -> dict:
        """The previous session generation ({} when none)."""
        try:
            data = json.loads(self._prev_path().read_text(encoding="utf-8-sig"))
        except Exception:
            return {}
        if not isinstance(data, dict) or data.get("version") != SESSION_VERSION:
            return {}
        return data if isinstance(data.get("windows"), list) else {}

    def clear(self) -> None:
        """Forget the saved session (e.g. after a clean shutdown with no tabs)."""
        with contextlib.suppress(Exception):
            self._path.unlink(missing_ok=True)
        with contextlib.suppress(Exception):
            self._prev_path().unlink(missing_ok=True)
        self._last_payload = None
