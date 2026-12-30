"""Password-manager core: CRUD + page matching on top of encrypted logins.

Dylan's import workstream (browser_core/importer.py + storage.py) owns
the ``logins`` table, ``Storage.add_login`` and ``Storage.list_logins``
(passwords encrypted at rest with the platform credential backend:
Windows DPAPI, or OS-keyring AES-GCM on Linux/macOS — see
``storage.password_encrypt``).
This module adds the pieces a manager UI needs:

* normalized origins (scheme://host[:port]) for reliable matching,
* update + delete (short-lived SQLite connection to the same WAL db —
  Storage has no delete API yet and stays frozen this round),
* page matching for autofill (host equality, Chrome-style, no
  cross-subdomain guessing),
* masked listing for anything that crosses a boundary (control API,
  dashboard): origins and usernames only, never passwords.

Security notes:
* ``list_entries`` never returns passwords; ``find_for_url`` does (the
  caller is the in-process autofill bridge / fill-JS path).
* When no credential backend is reachable (no OS keyring off Windows),
  every mutator surfaces a clean error dict instead of raising out of
  the UI — and nothing is ever stored in plaintext.
"""

from __future__ import annotations

import contextlib
import sqlite3
import time
from urllib.parse import urlsplit

from browser_core.storage import Storage, password_encrypt


def normalize_origin(origin_url: str) -> str:
    """Reduce any URL/origin input to ``scheme://host[:port]``.

    Accepts bare hosts (``example.com``), paths and query strings; the
    manager stores the clean origin so autofill matching is exact.

    Never raises: malformed input (unbalanced IPv6 brackets, a
    non-numeric or out-of-range port — including a bare ``about:blank``
    that parses as host "about" + port "blank") normalizes to ``""``
    like every other unparsable string. This feeds UI mutators (the
    Add/Edit login dialogs) and the autofill QWebChannel slots, where a
    ValueError would escape the Qt slot and Save would silently do
    nothing.
    """
    raw = str(origin_url or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = "https://" + raw
    try:
        parts = urlsplit(raw)
        host = (parts.hostname or "").lower()
        if not host:
            return ""
        scheme = parts.scheme.lower() or "https"
        port = parts.port
    except ValueError:
        return ""
    # IPv6 literal — brackets are part of the origin (same convention as
    # permissions.origin_of). urlsplit strips them from .hostname, and
    # without re-adding them the stored origin ("http://::1:9777") can
    # never be parsed back: host_of returned "" for the very page the
    # login was saved on (autofill went dark), and full literals like
    # "http://2001:db8::1:8080" degraded to host "2001", making distinct
    # IPv6 sites collide in find_for_url's matching.
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        return f"{scheme}://{host}:{port}"
    return f"{scheme}://{host}"


def host_of(origin_or_url: str) -> str:
    """Host of any origin/URL ('' when unparsable)."""
    return urlsplit(normalize_origin(origin_or_url)).hostname or ""


class PasswordManager:
    """CRUD + matching over the frozen ``logins`` table."""

    def __init__(self, storage: Storage):
        self._storage = storage

    # ── reads ────────────────────────────────────────────────────────

    def _rows(self) -> list[tuple[str, str, str, float]]:
        """(origin_url, username, password, created) — decrypting read."""
        return list(self._storage.list_logins())

    def list_entries(self) -> list[dict[str, object]]:
        """Masked listing: origin, username, created. NO passwords."""
        return [
            {"origin_url": origin, "username": user, "created": created}
            for origin, user, _pw, created in self._rows()
        ]

    def find_for_url(self, url: str) -> list[dict[str, object]]:
        """Saved logins whose host equals the page's host.

        Chrome-style exact-host match: a login saved for example.com
        never autofills on sub.example.com (and vice versa).
        """
        host = host_of(url)
        if not host:
            return []
        out = []
        for origin, user, pw, created in self._rows():
            if host_of(origin) == host:
                out.append(
                    {
                        "origin_url": origin,
                        "username": user,
                        "password": pw,
                        "created": created,
                    }
                )
        return out

    # ── writes ──────────────────────────────────────────────────────

    def add(self, origin_url: str, username: str, password: str) -> dict[str, object]:
        origin = normalize_origin(origin_url)
        user = str(username or "").strip()
        if not origin or not user:
            return {"state": "error", "error": "origin and username are required"}
        if not str(password or ""):
            return {"state": "error", "error": "password is required"}
        try:
            self._storage.add_login(origin, user, str(password))
        except RuntimeError as exc:  # no credential backend reachable
            return {"state": "error", "error": str(exc)}
        except Exception as exc:
            return {"state": "error", "error": f"could not save login: {exc}"}
        return {"state": "ok", "origin_url": origin, "username": user}

    def update(
        self,
        origin_url: str,
        username: str,
        new_origin_url: str = "",
        new_username: str = "",
        new_password: str = "",
    ) -> dict[str, object]:
        """Edit one login (matched by exact origin + username).

        The replacement uses Storage's platform credential primitive and
        one SQLite transaction, so a failed insert can never delete the
        original.
        """
        origin = normalize_origin(origin_url)
        user = str(username or "").strip()
        row = self._find(origin, user)
        if row is None:
            return {"state": "error", "error": "login not found"}
        final_origin = normalize_origin(new_origin_url) or origin
        final_user = str(new_username or "").strip() or user
        if new_password:
            return self._replace(origin, user, final_origin, final_user, str(new_password))
        # No new password: keep the old one by re-adding its decrypted
        # value (in-process only, never leaves encrypted storage).
        _, _, old_pw, _ = row
        return self._replace(origin, user, final_origin, final_user, old_pw)

    def _replace(
        self, origin: str, user: str, new_origin: str, new_user: str, password: str
    ) -> dict[str, object]:
        """Delete + reinsert atomically, reusing Storage's credential path."""
        conn: sqlite3.Connection | None = None
        try:
            # Encrypt BEFORE opening the transaction: backend failures leave
            # the old row untouched and do not hold a SQLite write lock.
            encrypted = password_encrypt(password.encode("utf-8"))
            conn = sqlite3.connect(str(self._storage.db_path), timeout=5)
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute(
                "DELETE FROM logins WHERE origin_url = ? AND username = ?",
                (origin, user),
            )
            if cur.rowcount <= 0:
                conn.rollback()
                return {"state": "error", "error": "login not found"}
            conn.execute(
                "INSERT INTO logins (origin_url, username, password_encrypted, created)"
                " VALUES (?, ?, ?, ?)",
                (new_origin, new_user, encrypted, time.time()),
            )
            conn.commit()
        except Exception as exc:
            if conn is not None:
                with contextlib.suppress(Exception):
                    conn.rollback()
            return {"state": "error", "error": f"could not update login: {exc}"}
        finally:
            if conn is not None:
                with contextlib.suppress(Exception):
                    conn.close()
        return {"state": "ok", "origin_url": new_origin, "username": new_user}

    def delete(self, origin_url: str, username: str) -> dict[str, object]:
        origin = normalize_origin(origin_url)
        user = str(username or "").strip()
        if not origin or not user:
            return {"state": "error", "error": "origin and username are required"}
        if not self._delete_row(origin, user):
            return {"state": "error", "error": "login not found"}
        return {"state": "ok", "deleted": True}

    # ── SQL on the frozen schema ────────────────────────────────────

    def _find(self, origin: str, user: str) -> tuple[str, str, str, float] | None:
        for row in self._rows():
            if row[0] == origin and row[1] == user:
                return row
        return None

    def _delete_row(self, origin: str, user: str) -> bool:
        """DELETE by origin+username on the shared WAL database.

        A fresh short-lived connection: Storage stays frozen (Dylan's
        workstream) but the schema is small and pinned by tests; the
        busy_timeout keeps concurrent UI writes safe.
        """
        try:
            conn = sqlite3.connect(str(self._storage.db_path), timeout=5)
            try:
                cur = conn.execute(
                    "DELETE FROM logins WHERE origin_url = ? AND username = ?",
                    (origin, user),
                )
                deleted = cur.rowcount > 0
                conn.commit()
            finally:
                conn.close()
        except sqlite3.Error:
            return False
        return deleted


def fill_js(username: str, password: str) -> str:
    """Best-effort form-fill JavaScript for the active page.

    Sets the first password field plus the most plausible username
    field (visible text/email/tel input immediately before it, or the
    first such input on the page), dispatching input+change events so
    framework-driven forms register the values.
    """
    import json

    u = json.dumps(str(username or ""))
    p = json.dumps(str(password or ""))

    return (
        "(function(){"
        "var set=function(el,v){"
        "el.value=v;"
        "el.dispatchEvent(new Event('input',{bubbles:true}));"
        "el.dispatchEvent(new Event('change',{bubbles:true}));"
        "};"
        "var pws=[].slice.call(document.querySelectorAll('input[type=password]'))"
        ".filter(function(e){return e.offsetParent!==null;});"
        "if(!pws.length)return 'no password field';"
        "var pw=pws[0];set(pw," + p + ");"
        "var form=pw.form||document;"
        "var cands=[].slice.call(form.querySelectorAll("
        "'input[type=text],input[type=email],input[type=tel],input:not([type])'))"
        ".filter(function(e){return e.offsetParent!==null&&!e.disabled;});"
        "if(cands.length){"
        "var before=cands.filter(function(e){"
        "return e.compareDocumentPosition(pw)&Node.DOCUMENT_POSITION_FOLLOWING;});"
        "set((before.length?before:cands)[0]," + u + ");"
        "}"
        "return 'filled';"
        "})()"
    )
