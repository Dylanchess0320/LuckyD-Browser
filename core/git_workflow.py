"""Git-native agent workflow: auto-commit-per-change + session diff view.

Two pieces on top of the existing git tools:

* :class:`AutoCommitTracker` — opt-in (``LUCKYD_AUTOCOMMIT=1`` or
  ``/autocommit on``). The first activation commits any pre-existing
  dirty work as ONE baseline commit ("dirty work committed first"), then
  every successful agent Write/Edit becomes its own commit touching
  only that file. Commit notes ride the tool result so the model knows
  its change is recorded. Failures are never fatal — no git, no repo,
  or a locked index just means no commit.
* ``/diff`` — REPL view of the session's commits plus the working tree
  status/diff.

The tracker is a process singleton so slash commands, the agent loop and
the file tools all see the same session log.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

_GIT_TIMEOUT = 20.0


def _run_git(args: list[str], cwd: str | Path) -> tuple[int, str, str]:
    """git with a hard timeout; never raises (255/exception-shaped tuple)."""
    try:
        proc = subprocess.run(  # nosec B603 (fixed argv, no shell)
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except Exception as exc:  # binary missing, timeout, ...
        return 255, "", str(exc)


def _repo_root(cwd: str | Path) -> str | None:
    code, out, _ = _run_git(["rev-parse", "--show-toplevel"], cwd)
    return out.strip() if code == 0 and out.strip() else None


def _is_enabled_env() -> bool:
    return os.environ.get("LUCKYD_AUTOCOMMIT", "").strip().lower() in ("1", "true", "yes", "on")


class AutoCommitTracker:
    """Per-change auto-commits for agent file writes."""

    def __init__(self) -> None:
        self.enabled = _is_enabled_env()
        self._baseline_done = False
        self.session_commits: list[dict[str, str]] = []
        self.last_error = ""

    # ── state ────────────────────────────────────────────────────────

    def set_enabled(self, enabled: bool, cwd: str | Path = ".") -> str:
        """Toggle; enabling mid-session commits existing dirty work first."""
        enabled = bool(enabled)
        if enabled and not self.enabled:
            self._baseline_done = False  # a fresh activation needs a fresh baseline
        self.enabled = enabled
        if enabled:
            note = self.ensure_baseline(cwd)
            if note:
                return f"Auto-commit ON. {note}"
            return "Auto-commit ON."
        return "Auto-commit OFF."

    def status(self) -> str:
        if not self.enabled:
            return "Auto-commit: off (/autocommit on to enable)"
        return (
            f"Auto-commit: on — {len(self.session_commits)} commit(s) this session"
            + (f"; last error: {self.last_error}" if self.last_error else "")
        )

    # ── commits ─────────────────────────────────────────────────────

    def _commit(self, message: str, cwd: str, files: list[str] | None) -> str | None:
        """Stage ``files`` (or everything for the baseline) and commit.

        Returns the short hash, or None on failure (last_error set).
        """
        if files:
            code, _, err = _run_git(["add", "--", *files], cwd)
            if code != 0:
                self.last_error = f"git add failed: {err.strip()[:200]}"
                return None
        else:
            code, _, err = _run_git(["add", "-A"], cwd)
            if code != 0:
                self.last_error = f"git add -A failed: {err.strip()[:200]}"
                return None
        code, out, err = _run_git(
            ["commit", "-m", message, "--no-verify"], cwd
        )
        if code != 0:
            detail = (err or out).strip()[:200]
            # "nothing to commit" is not an error worth surfacing.
            if "nothing to commit" in detail or "no changes added" in detail:
                return None
            self.last_error = f"git commit failed: {detail}"
            return None
        code, out, _ = _run_git(["rev-parse", "--short", "HEAD"], cwd)
        return out.strip() if code == 0 else ""

    def ensure_baseline(self, cwd: str | Path = ".") -> str:
        """Commit pre-existing dirty work once, before any agent commit."""
        if self._baseline_done:
            return ""
        root = _repo_root(cwd)
        if root is None:
            return ""
        code, out, _ = _run_git(["status", "--porcelain"], root)
        if code != 0 or not out.strip():
            self._baseline_done = True
            return ""
        short = self._commit(
            "chore(agent): baseline — pre-existing work before auto-commit session",
            root,
            None,
        )
        self._baseline_done = True
        if short:
            self.session_commits.append({"hash": short, "message": "baseline (pre-existing work)"})
            return f"Baseline commit {short} captured your pre-existing work."
        return ""

    def record_change(
        self, file_path: str | Path, action: str, context: str = ""
    ) -> str:
        """One commit for one agent change. Returns a tool-result note.

        ``action`` is "write" or "edit" (or any short verb). ``context``
        (the current task text) becomes the commit body when present.
        """
        if not self.enabled:
            return ""
        cwd = str(Path(file_path).expanduser().resolve().parent)
        root = _repo_root(cwd)
        if root is None:
            self.last_error = "not inside a git repository"
            return ""
        self.ensure_baseline(root)

        path = Path(file_path).expanduser().resolve()
        try:
            rel = str(path.relative_to(root)).replace("\\", "/")
        except ValueError:
            rel = str(path).replace("\\", "/")
        message = f"agent({action}): {rel}"
        if context:
            ctx = re.sub(r"\s+", " ", context).strip()[:120]
            if ctx:
                message += f"\n\nTask: {ctx}"
        short = self._commit(message, root, [rel])
        if short:
            self.session_commits.append({"hash": short, "message": f"{action} {rel}"})
            self.last_error = ""
            return f" (auto-commit {short})"
        return ""

    # ── views ────────────────────────────────────────────────────────

    def diff_view(self, cwd: str | Path = ".") -> str:
        """/diff: session commits + working-tree status + stat summary."""
        root = _repo_root(cwd)
        if root is None:
            return "/diff: not inside a git repository."
        lines: list[str] = []
        if self.session_commits:
            lines.append("Session commits:")
            for entry in self.session_commits[-10:]:
                lines.append(f"  {entry.get('hash', '?')}  {entry['message']}")
        else:
            lines.append("No auto-commits this session (/autocommit on to enable).")
        code, out, _ = _run_git(["status", "--porcelain"], root)
        if code == 0 and out.strip():
            lines.append("")
            lines.append("Working tree (uncommitted):")
            lines.extend(f"  {row}" for row in out.strip().splitlines()[:30])
        else:
            lines.append("")
            lines.append("Working tree clean.")
        code, out, _ = _run_git(["diff", "--stat"], root)
        if code == 0 and out.strip():
            lines.append("")
            lines.append("Diff stat:")
            lines.extend(f"  {row}" for row in out.strip().splitlines()[:15])
        if self.last_error:
            lines.append(f"(last auto-commit error: {self.last_error})")
        return "\n".join(lines)


_tracker: AutoCommitTracker | None = None


def get_autocommit() -> AutoCommitTracker:
    """Process singleton shared by /autocommit, /diff and the file tools."""
    global _tracker
    if _tracker is None:
        _tracker = AutoCommitTracker()
    return _tracker


def reset_for_tests() -> None:
    """Fresh tracker + fresh baseline gate (test isolation)."""
    global _tracker
    _tracker = AutoCommitTracker()
    _tracker._baseline_done = False
