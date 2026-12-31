"""Worktree subagent — a child agent in an isolated git worktree.

The in-process SubAgent tool shares this process's context, hooks and
working directory, so parallel subagents collide: two children writing
the same file fight over the one working tree. This tool gives each
subagent its own checkout:

* ``git worktree add`` a fresh worktree (own branch) under
  ``~/.luckyd/worktrees/<name>`` — outside the repo, nothing pollutes
  the parent's status;
* the child runs as a SEPARATE PROCESS — ``python <worktree>/main.py
  "<task>"`` — so its context, session store, audit log and approvals
  are fully its own (LUCKYD_DATA_DIR points at a per-worktree data dir;
  credentials come from the PARENT checkout's .env via LUCKYD_ENV_FILE,
  so secrets are never copied into the worktree);
* the result is quarantined to disk (delegate.quarantine_result) and the
  parent gets the branch name, changed files, and a compact summary;
* cleanup is honest about work: a clean worktree is removed on success,
  a DIRTY one (or any failure, or ``keep=true``) is kept with its branch
  named in the result — uncommitted child work is never destroyed.

Tier routing: ``tier="explore"`` runs the cheap model when the user
configured one (LUCKYD_EXPLORE_MODEL / the .env's EXPLORE_MODEL);
``tier="implement"`` (default) uses the normal model. No hidden model
magic — an unconfigured explore tier falls back to the default model and
says so.
"""

from __future__ import annotations

import contextlib
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from .base import ToolBase, ToolOutput
from .delegate import quarantine_result
from .registry import register_tool

# git worktree add/remove mutate shared .git/worktrees state; parallel
# subagents racing them hit "failed to read .git/worktrees/.../commondir".
_WORKTREE_GIT_LOCK = threading.Lock()

_WORKTREE_ROOT = Path.home() / ".luckyd" / "worktrees"
_DATA_ROOT = Path.home() / ".luckyd" / "worktree-data"
_SANITARY_RE = re.compile(r"[^A-Za-z0-9_-]+")
_DEFAULT_TIMEOUT_SEC = 900
_RESULT_TAIL_CHARS = 1200


def _slug(text: str) -> str:
    slug = _SANITARY_RE.sub("-", (text or "")[:32]).strip("-").lower()
    return slug or "task"


def _branch_name(raw: str, fallback: str) -> str:
    """Sanitize a user branch name (slashes allowed: 'agent/x' is valid)."""
    cleaned = re.sub(r"[^A-Za-z0-9/_.-]+", "-", (raw or "")).strip("-/.")
    parts = [p.strip("-") for p in cleaned.split("/")]
    cleaned = "/".join(p for p in parts if p)
    return cleaned or fallback


def _run_git(args: list[str], cwd: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=60)


class WorktreeAgentTool(ToolBase):
    name = "WorktreeAgent"
    description = (
        "Run a child agent in an isolated git worktree (own branch, own "
        "context, own checkout). Returns the branch, changed files, and a "
        "summary. Parallel subagents never collide."
    )
    aliases = ["WorktreeSubAgent"]
    timeout_sec = 1200.0
    # REQUIRES_APPROVAL (matches the approval table): the child agent runs
    # unattended with bypassPermissions, so spawning it must prompt.
    permission_level = "REQUIRES_APPROVAL"
    parameters = {
        "task": {"type": "string", "description": "The task for the child agent"},
        "branch": {
            "type": "string",
            "description": "Branch name for the worktree (default: auto from task)",
        },
        "tier": {
            "type": "string",
            "enum": ["explore", "implement"],
            "description": "explore = cheap model when configured; implement = normal model",
        },
        "max_turns": {
            "type": "integer",
            "description": "Max child turns (default 8, capped at 20)",
        },
        "keep": {
            "type": "boolean",
            "description": "Keep the worktree even when clean (default: false)",
        },
    }

    # ── pieces (injectable for tests) ─────────────────────────────────

    def create_worktree(self, repo: str, name: str, branch: str) -> Path:
        """``git worktree add`` a fresh checkout under ~/.luckyd/worktrees."""
        target = _WORKTREE_ROOT / name
        if target.exists():
            raise RuntimeError(f"worktree dir already exists: {target}")
        with _WORKTREE_GIT_LOCK:
            result = _run_git(["worktree", "add", str(target), "-b", branch], cwd=repo)
        if result.returncode != 0:
            raise RuntimeError(
                f"git worktree add failed: {(result.stderr or result.stdout).strip()[:300]}"
            )
        return target

    def remove_worktree(self, repo: str, path: Path, branch: str) -> bool:
        """Remove a CLEAN worktree (+ its branch). False when it must stay.

        No ``--force``: git itself refuses to delete a worktree holding
        modified/untracked files, so even when changed_files() misreports
        clean (any git-status failure returns []), uncommitted child work
        survives with its branch named. Clean worktrees — including ones
        holding only ignored artifacts (__pycache__ from the real child) —
        still remove fine without it.
        """
        with _WORKTREE_GIT_LOCK:
            result = _run_git(["worktree", "remove", str(path)], cwd=repo)
        if result.returncode != 0:
            return False  # dirty or busy — keep it, never destroy work
        _run_git(["branch", "-D", branch], cwd=repo)
        return True

    def changed_files(self, worktree: Path) -> list[str]:
        """Files the child created/modified (vs the worktree's HEAD)."""
        result = _run_git(["status", "--porcelain"], cwd=str(worktree))
        if result.returncode != 0:
            return []
        files = []
        for line in (result.stdout or "").splitlines():
            line = line.strip()
            if line:
                files.append(line)
        return files

    def child_command(self, worktree: Path, task: str, max_turns: int) -> list[str]:
        """The child agent invocation: the WORKTREE's own CLI, cwd-bound.

        Unattended children run with bypassPermissions: nobody is watching
        the child to click an approval, and the queued approval path
        deadlocks the run (probed live: a child Write sat 300s in the
        approval queue and timed out). The child is still bounded by the
        OS sandbox hook (workspace confinement + network policy), the
        blocklist, and the audit log — bypassPermissions skips the
        approval PROMPT, not the sandbox gates.
        """
        return [
            sys.executable,
            str(worktree / "main.py"),
            "--json",
            "--permission-mode",
            "bypassPermissions",
            "--max-turns",
            str(max_turns),
            task,
        ]

    def child_env(self, repo: str, name: str, worktree: Path) -> dict:
        """Per-subagent environment: no secret copies, no shared state.

        Credentials come from the parent checkout's .env (LUCKYD_ENV_FILE
        override — config.py honors it), and the child's sessions/audit/
        trust state live under a per-worktree data dir so concurrent
        subagents never cross-talk.
        """
        from config import ENV_FILE, PROJECT_DIR

        env = dict(os.environ)
        parent_env = Path(ENV_FILE)
        if not parent_env.exists():
            parent_env = Path(PROJECT_DIR) / ".env"
        if parent_env.exists():
            env["LUCKYD_ENV_FILE"] = str(parent_env)
        data_dir = _DATA_ROOT / name
        data_dir.mkdir(parents=True, exist_ok=True)
        env["LUCKYD_DATA_DIR"] = str(data_dir)
        env.setdefault("LUCKYD_AGENT_SLOT", "")
        env["LUCKYD_AGENT_NAME"] = f"Worktree {name}"
        return env

    def explore_model(self) -> str:
        """Cheap-model id for the explore tier, "" when unconfigured."""
        raw = os.environ.get("LUCKYD_EXPLORE_MODEL", "").strip()
        if raw:
            return raw
        try:
            from config import ENV_FILE

            for line in Path(ENV_FILE).read_text(encoding="utf-8", errors="replace").splitlines():
                if line.strip().startswith("EXPLORE_MODEL"):
                    value = line.split("=", 1)[1].strip().strip("'\"")
                    if value:
                        return value
        except Exception:
            pass
        return ""

    # ── the tool ──────────────────────────────────────────────────────

    async def execute(
        self,
        task: str,
        branch: str = "",
        tier: str = "implement",
        max_turns: int = 8,
        keep: bool = False,
        runner=None,
    ) -> ToolOutput:
        """Create the worktree, run the child, report + honest cleanup.

        ``runner`` (tests) replaces the subprocess spawn: callable
        (cmd, cwd, env, timeout) -> (exit_code, output).
        """
        import asyncio

        from config import PROJECT_DIR

        repo = str(PROJECT_DIR)
        task = str(task or "").strip()
        if not task:
            return ToolOutput(text="Error: task is required", error=True)
        probe = _run_git(["rev-parse", "--is-inside-work-tree"], cwd=repo)
        if probe.returncode != 0:
            return ToolOutput(text="Error: WorktreeAgent needs a git repo (none found)", error=True)

        name = f"{time.strftime('%Y%m%d-%H%M%S')}-{_slug(task)}"
        branch = _branch_name(branch or "", f"agent/{name}")
        max_turns = max(1, min(int(max_turns or 8), 20))

        try:
            worktree = self.create_worktree(repo, name, branch)
        except Exception as exc:
            return ToolOutput(text=f"Error: {exc}", error=True)

        log_path = _WORKTREE_ROOT / f"{name}.log"
        cmd = self.child_command(worktree, task, max_turns)
        env = self.child_env(repo, name, worktree)
        model_note = ""
        if (tier or "implement").lower() == "explore":
            cheap = self.explore_model()
            if cheap:
                cmd += ["--model", cheap]
                model_note = f" (explore tier → {cheap})"
            else:
                model_note = " (explore tier: no cheap model configured — used the default)"

        def _spawn() -> tuple[int, str]:
            if runner is not None:
                return runner(cmd, str(worktree), env, _DEFAULT_TIMEOUT_SEC)
            proc = subprocess.run(
                cmd,
                cwd=str(worktree),
                env=env,
                capture_output=True,
                text=True,
                timeout=_DEFAULT_TIMEOUT_SEC,
            )
            return proc.returncode, (proc.stdout or "") + (proc.stderr or "")

        exit_code, output = 1, ""
        try:
            exit_code, output = await asyncio.to_thread(_spawn)
        except subprocess.TimeoutExpired:
            output = f"TIMEOUT: child exceeded {_DEFAULT_TIMEOUT_SEC}s"
        except Exception as exc:
            output = f"child spawn failed: {exc}"
        with contextlib.suppress(Exception):
            log_path.write_text(output, encoding="utf-8", errors="replace")

        files = self.changed_files(worktree)
        dirty = bool(files)
        removed = False
        if exit_code == 0 and not dirty and not keep:
            removed = self.remove_worktree(repo, worktree, branch)

        tail = output[-_RESULT_TAIL_CHARS:].strip()
        summary_lines = [
            f"WorktreeAgent '{branch}'{model_note}",
            f"exit={exit_code} changed_files={len(files)}"
            + (f" worktree_removed={removed}" if removed else ""),
        ]
        if files:
            summary_lines.append("changed:\n  " + "\n  ".join(files[:20]))
        if not removed:
            summary_lines.append(
                f"worktree kept at {worktree} (dirty={dirty}, keep={keep})"
                + ("" if dirty else " — merge/review then delete it")
            )
        summary_lines.append("result:\n" + (tail or "(no output)"))
        return ToolOutput(
            text=quarantine_result("\n".join(summary_lines), task[:60]),
            title=f"WorktreeAgent: {branch}",
            metadata={
                "branch": branch,
                "worktree": str(worktree) if not removed else "",
                "kept": not removed,
                "removed": removed,
                "exit_code": exit_code,
                "changed_files": files,
                "log": str(log_path),
                "tier": (tier or "implement").lower(),
            },
        )


register_tool(WorktreeAgentTool())
