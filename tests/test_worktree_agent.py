"""Worktree subagents (essentials round, item 3a).

Proves the isolation contract without any model call: against a
throwaway git repo, the tool creates a REAL git worktree, the child
"agent" (an injected runner standing in for the CLI subprocess) can
only touch that worktree, changed files are reported honestly, and
cleanup never destroys work — a clean success removes the worktree,
a dirty one keeps it with its branch named in the result.

The full real-child chain (spawn <worktree>/main.py --json with the
parent's .env via LUCKYD_ENV_FILE, per-worktree LUCKYD_DATA_DIR) is
exercised live by qa-logs/repro_worktree_live.py.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO_ROOT))

from tools.worktree_agent_tool import (
    WorktreeAgentTool,
    _slug,
)


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    """A real throwaway git repo with one committed file (+ a fake .env
    the fixture commits so the parent status stays clean)."""
    import subprocess

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "hello.txt").write_text("hello\n", encoding="utf-8")
    (repo / ".env").write_text("API_KEY=test-not-real\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=str(repo), check=True)
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(
        ["git", "commit", "-q", "-m", "init"],
        cwd=str(repo),
        check=True,
        env={
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@e.com",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@e.com",
        },
    )
    return repo


@pytest.fixture()
def tool(monkeypatch, repo: Path):
    """The tool with PROJECT_DIR pointed at the throwaway repo, and
    worktree/data roots redirected into the test's tmp area."""
    import tools.worktree_agent_tool as wt

    monkeypatch.setattr(wt, "_WORKTREE_ROOT", repo.parent / "worktrees")
    monkeypatch.setattr(wt, "_DATA_ROOT", repo.parent / "wt-data")

    import config

    monkeypatch.setattr(config, "PROJECT_DIR", repo)
    # The child credentials pointer follows the test repo's .env.
    monkeypatch.setattr(config, "ENV_FILE", repo / ".env")
    return WorktreeAgentTool()


def _run(tool, task: str, **kwargs):
    return asyncio.run(tool.execute(task, **kwargs))


def _runner_writing(file_rel: str, content: str):
    """Fake child: writes into ITS cwd (the worktree) like a real agent."""

    def runner(cmd, cwd, env, timeout):
        target = Path(cwd) / file_rel
        target.write_text(content, encoding="utf-8")
        return 0, f"did the thing in {cwd}"

    return runner


def _runner_clean(text: str = "done"):
    def runner(cmd, cwd, env, timeout):
        return 0, text

    return runner


def test_child_runs_isolated_in_worktree(tool, repo: Path):
    result = _run(tool, "add a file", runner=_runner_writing("child.txt", "x"))
    assert not result.error
    # The child's file landed in the WORKTREE, never the parent repo…
    worktrees = [p for p in (repo.parent / "worktrees").glob("*") if p.is_dir()]
    assert len(worktrees) == 1 and (worktrees[0] / "child.txt").exists()
    assert not (repo / "child.txt").exists()
    # …the parent repo's status is untouched.
    import subprocess

    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=str(repo), capture_output=True, text=True
    ).stdout.strip()
    assert status == ""
    # Dirty worktree is KEPT (work is never destroyed) + named.
    assert "worktree kept" in result.text
    assert result.metadata["kept"] is True
    assert result.metadata["changed_files"]


def test_clean_success_removes_worktree(tool, repo: Path):
    result = _run(tool, "look around", runner=_runner_clean("all clear"))
    assert not result.error
    assert result.metadata["removed"] is True
    assert result.metadata["changed_files"] == []
    worktrees = [p for p in (repo.parent / "worktrees").glob("*") if p.is_dir()]
    assert worktrees == []  # only the log remains
    assert "all clear" in result.text


def test_remove_worktree_never_forces_a_dirty_worktree(tool, repo: Path):
    """The removal primitive itself must refuse dirty worktrees.

    changed_files() reports [] on ANY git-status failure, so when that
    check misreports "clean" the only thing standing between a dirty
    worktree and data loss is the remove call: --force'ing through it
    destroys uncommitted child work.
    """
    worktree = tool.create_worktree(str(repo), "probe-dirty", "probe/dirty")
    (worktree / "precious.txt").write_text("child work", encoding="utf-8")
    removed = tool.remove_worktree(str(repo), worktree, "probe/dirty")
    assert removed is False
    assert (worktree / "precious.txt").exists()
    import subprocess

    branches = subprocess.run(
        ["git", "branch", "--list", "probe/dirty"],
        cwd=str(repo),
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert branches  # the branch survives too — nothing is destroyed


def test_dirty_worktree_survives_a_lying_status_check(tool, repo: Path, monkeypatch):
    """End-to-end data-loss guard: child exits 0, changed_files()
    misreports clean (git-status failure returns []), so git itself must
    refuse the removal — the child's work is kept and named, not
    force-deleted."""
    monkeypatch.setattr(tool, "changed_files", lambda worktree: [])
    result = _run(tool, "do real work", runner=_runner_writing("precious.txt", "results"))
    assert not result.error
    assert result.metadata["removed"] is False
    assert result.metadata["kept"] is True
    kept = [p for p in (repo.parent / "worktrees").glob("*") if p.is_dir()]
    assert len(kept) == 1 and (kept[0] / "precious.txt").exists()
    assert "worktree kept" in result.text


def test_keep_flag_and_custom_branch(tool, repo: Path):
    result = _run(tool, "inspect", branch="my/branch-1", keep=True, runner=_runner_clean("ok"))
    assert not result.error
    assert result.metadata["kept"] is True
    assert result.metadata["branch"] == "my/branch-1"
    import subprocess

    branches = subprocess.run(
        ["git", "branch", "--list", "my/branch-1"],
        cwd=str(repo),
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert branches  # the branch survives for later merge/review


def test_failed_child_keeps_worktree_for_debugging(tool, repo: Path):
    def failing(cmd, cwd, env, timeout):
        return 3, "boom"

    result = _run(tool, "break things", runner=failing)
    assert not result.error  # the tool reports; the CHILD failed
    assert "exit=3" in result.text
    assert result.metadata["kept"] is True


def test_child_env_isolated_no_secret_copies(tool, repo: Path, monkeypatch):
    (repo / ".env").write_text("API_KEY=secret\n", encoding="utf-8")
    captured = {}

    def runner(cmd, cwd, env, timeout):
        captured.update(env)
        captured["_cmd"] = cmd
        return 0, "ok"

    _run(tool, "env check", runner=runner)
    # Credentials flow via LUCKYD_ENV_FILE pointing at the PARENT's .env
    # — the worktree never receives a copy of the secrets.
    assert captured.get("LUCKYD_ENV_FILE") == str(repo / ".env")
    assert Path(captured["LUCKYD_DATA_DIR"]).is_relative_to(repo.parent / "wt-data")
    assert captured["LUCKYD_AGENT_NAME"].startswith("Worktree ")
    # The child command is the WORKTREE's own CLI (cwd-bound isolation)
    # and runs unattended: bypassPermissions avoids the approval deadlock
    # (the sandbox/blocklist/audit gates still apply inside the child).
    assert captured["_cmd"][1].endswith("main.py")
    assert "--json" in captured["_cmd"]
    assert "bypassPermissions" in captured["_cmd"]


def test_explore_tier_uses_configured_cheap_model(tool, repo: Path, monkeypatch):
    monkeypatch.setenv("LUCKYD_EXPLORE_MODEL", "cheap-model-1")
    captured = {}

    def runner(cmd, cwd, env, timeout):
        captured["_cmd"] = cmd
        return 0, "ok"

    result = _run(tool, "quick look", tier="explore", runner=runner)
    assert not result.error
    assert "--model" in captured["_cmd"] and "cheap-model-1" in captured["_cmd"]
    assert "cheap-model-1" in result.text
    # Unconfigured explore falls back honestly.
    monkeypatch.delenv("LUCKYD_EXPLORE_MODEL", raising=False)
    result2 = _run(tool, "quick look 2", tier="explore", runner=runner)
    assert "no cheap model configured" in result2.text


def test_slug_and_validation(tool, repo: Path):
    assert _slug("Fix the DB!! now") == "fix-the-db-now"
    empty = _run(tool, "  ")
    assert empty.error and "task is required" in empty.text
    out = _run(tool, "x", max_turns=99, runner=_runner_clean())
    assert out.metadata["exit_code"] == 0


def test_parallel_subagents_do_not_collide(tool, repo: Path):
    """Two concurrent children in two worktrees: separate checkouts,
    separate branches, both results intact."""
    lock_note = []

    def make_runner(tag: str):
        def runner(cmd, cwd, env, timeout):
            (Path(cwd) / f"{tag}.txt").write_text(tag, encoding="utf-8")
            lock_note.append(tag)
            return 0, f"{tag} done in {cwd}"

        return runner

    async def run_both():
        first = asyncio.to_thread(_run, tool, f"task {1}", runner=make_runner("first"))
        second = asyncio.to_thread(_run, tool, f"task {2}", runner=make_runner("second"))
        return await asyncio.gather(first, second)

    one, two = asyncio.run(run_both())
    assert not one.error and not two.error
    assert len(lock_note) == 2
    assert one.metadata["branch"] != two.metadata["branch"]
    assert one.metadata["worktree"] != two.metadata["worktree"]
