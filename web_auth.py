"""HQ web-server auth token persistence (extracted from web_server.py).

Anyone who can reach the HQ port and knows the token can run the full
agent (Bash/PowerShell/Write/Git). A random per-install token is
generated once and persisted under .luckyd-code/ (already gitignored)
with 0600 permissions; if persistence is impossible a per-run token is
used instead — the server is never unauthenticated.
"""

from __future__ import annotations

import contextlib
import os
import secrets
from pathlib import Path

# Name of the HttpOnly session cookie the browser sets on its own profile so
# the in-browser HQ tab authenticates without a JS-visible token (4.0).
HQ_COOKIE = "luckyd_hq"


def token_path(project_dir: Path) -> Path:
    """Default persisted-token location under the project dir."""
    return Path(project_dir) / ".luckyd-code" / "hq_token"


def load_or_create_token(path: Path) -> str:
    """Load the persisted token at *path*, generating+persisting one if absent.

    Falls back to a per-run random token when the filesystem refuses
    (read-only fs, etc.) — sessions won't survive a restart, but the
    server is never unauthenticated.
    """
    try:
        if path.exists():
            tok = path.read_text(encoding="utf-8").strip()
            if tok:
                return tok
        path.parent.mkdir(parents=True, exist_ok=True)
        tok = secrets.token_urlsafe(32)
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(tok)
        except Exception:
            raise
        with contextlib.suppress(OSError):
            os.chmod(path, 0o600)
        return tok
    except OSError:
        return secrets.token_urlsafe(32)
