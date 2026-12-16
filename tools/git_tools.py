"""
Git integration tools: status, diff, log, commit, add, push, branch, PR.
"""

from __future__ import annotations

import asyncio
import contextlib

from .base import ToolBase, ToolOutput
from .registry import register_tool


async def _run_git(args: list[str], cwd: str = ".") -> tuple[int, str, str]:
    try:
        proc = await asyncio.create_subprocess_exec(
            "git",
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=cwd,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=60.0)
        return (
            proc.returncode or 0,
            stdout.decode("utf-8", errors="replace"),
            stderr.decode("utf-8", errors="replace"),
        )
    except FileNotFoundError:
        return -1, "", "git not found. Install git or add it to PATH."
    except asyncio.TimeoutError:
        # Kill the child so a hung git (stuck credential prompt, dead
        # network mount) never outlives the tool call — same leak fix
        # BashTool/PowerShellTool already received. wait_for cancelled
        # communicate() but left the process running. Also name the
        # cause: str(TimeoutError) is "" so callers used to show the
        # vague "git error" fallback with no hint the command hung.
        with contextlib.suppress(Exception):
            proc.kill()
            await proc.wait()
        return -1, "", f"TIMEOUT: git {' '.join(args)} exceeded 60s limit"
    except Exception as e:
        return -1, "", str(e)


class GitStatus(ToolBase):
    name = "GitStatus"
    description = "Show git working tree status."
    aliases = ["gits", "status"]
    permission_level = "ALWAYS_ALLOW"  # matches the approval-hook table
    parameters = {}

    async def execute(self) -> ToolOutput:
        code, out, err = await _run_git(["status", "--short"])
        if code != 0:
            return ToolOutput(text=err or "git error", error=True)
        if not out.strip():
            return ToolOutput(text="Working tree clean.", title="git status")
        return ToolOutput(text=out.strip(), title="git status", metadata={"dirty": True})


class GitDiff(ToolBase):
    name = "GitDiff"
    description = "Show git diff of changes."
    aliases = ["gitd", "diff"]
    permission_level = "ALWAYS_ALLOW"  # matches the approval-hook table
    parameters = {
        "staged": {"type": "boolean", "description": "Show staged changes only"},
    }

    async def execute(self, staged: bool = False) -> ToolOutput:
        args = ["diff"]
        if staged:
            args.append("--staged")
        code, out, err = await _run_git(args)
        if code != 0:
            return ToolOutput(text=err or "git error", error=True)
        if not out.strip():
            return ToolOutput(text="No changes.", title="git diff")
        return ToolOutput(
            text=out[:8000], title="git diff", metadata={"lines": len(out.splitlines())}
        )


class GitLog(ToolBase):
    name = "GitLog"
    description = "Show recent commit history."
    aliases = ["gitl", "log"]
    permission_level = "ALWAYS_ALLOW"  # matches the approval-hook table
    parameters = {
        "count": {"type": "integer", "description": "Number of commits to show"},
    }

    async def execute(self, count: int = 10) -> ToolOutput:
        code, out, err = await _run_git(["log", f"-{count}", "--oneline", "--decorate", "--graph"])
        if code != 0:
            return ToolOutput(text=err or "git error", error=True)
        return ToolOutput(text=out.strip() or "(no commits)", title=f"Last {count} commits")


class GitCommit(ToolBase):
    name = "GitCommit"
    description = "Create a git commit with a message."
    aliases = ["gitc", "commit"]
    permission_level = "REQUIRES_APPROVAL"  # matches the approval-hook table
    parameters = {
        "message": {"type": "string", "description": "Commit message"},
    }

    async def execute(self, message: str) -> ToolOutput:
        code, out, err = await _run_git(["commit", "-m", message])
        if code != 0:
            return ToolOutput(text=err or "git error", error=True)
        return ToolOutput(text=out.strip(), title="Committed")


class GitAdd(ToolBase):
    name = "GitAdd"
    description = "Stage files for commit."
    aliases = ["gita", "add"]
    permission_level = "REQUIRES_APPROVAL"  # matches the approval-hook table
    parameters = {
        "files": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Files to stage (default: all)",
        },
    }

    async def execute(self, files: list[str] | None = None) -> ToolOutput:
        args = ["add"]
        if files:
            # `--` marks every following entry as a pathspec, never a git
            # option: a model-supplied name starting with "-" ("-f", "-A",
            # "--patch") must be staged as a file, not parsed as a flag.
            # Without it, files=["-f", ".env"] ran `git add -f .env` and
            # force-staged a gitignored credential file. Same convention
            # as core/git_workflow.py's ["add", "--", *files].
            args.append("--")
            args.extend(files)
        else:
            args.append(".")
        code, _out, err = await _run_git(args)
        if code != 0:
            return ToolOutput(text=err or "git error", error=True)
        return ToolOutput(text="Staged.", title="git add")


class GitPush(ToolBase):
    name = "GitPush"
    description = "Push commits to remote."
    aliases = ["gitp", "push"]
    permission_level = "REQUIRES_APPROVAL"  # matches the approval-hook table
    parameters = {
        "branch": {"type": "string", "description": "Branch to push"},
    }

    async def execute(self, branch: str = "") -> ToolOutput:
        args = ["push"]
        if branch:
            # `--` marks the branch as a refspec, never a git option: a
            # model-supplied value starting with "-" ("--force", "--all",
            # "--mirror", ...) must fail as a nonexistent refspec, not be
            # parsed as `git push` flags that rewrite remote history.
            # Same convention as GitAdd's ["add", "--", *files].
            args.extend(["origin", "--", branch])
        code, out, err = await _run_git(args)
        if code != 0:
            return ToolOutput(text=err or "git error", error=True)
        return ToolOutput(text=out.strip() or "Pushed.", title="git push")


class GitBranch(ToolBase):
    name = "GitBranch"
    description = "List and manage git branches."
    aliases = ["gitb", "branch"]
    permission_level = "ALWAYS_ALLOW"  # matches the approval-hook table
    parameters = {}

    async def execute(self) -> ToolOutput:
        code, out, err = await _run_git(["branch", "-a"])
        if code != 0:
            return ToolOutput(text=err or "git error", error=True)
        return ToolOutput(text=out.strip(), title="Branches")


class GitPR(ToolBase):
    name = "GitPR"
    description = "Push current branch and create a DRAFT pull request on GitHub."
    aliases = ["pr"]
    permission_level = "REQUIRES_APPROVAL"  # matches the approval-hook table
    parameters = {
        "title": {"type": "string", "description": "PR title"},
        "body": {"type": "string", "description": "PR body/description"},
    }

    async def execute(self, title: str, body: str = "") -> ToolOutput:
        # Push current branch first
        code, out, err = await _run_git(["push", "origin", "HEAD"])
        if code != 0:
            return ToolOutput(text=f"Push failed: {err}", error=True)

        # Create PR via gh CLI
        try:
            args = ["gh", "pr", "create", "--draft", "--title", title]
            if body:
                args.extend(["--body", body])
            proc = await asyncio.create_subprocess_exec(
                *args,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=60.0)
            except asyncio.TimeoutError:
                # Same kill-on-timeout contract as _run_git: never leak
                # a hung gh child, and say it timed out instead of
                # letting TimeoutError escape execute() as a generic
                # "Tool execution error".
                with contextlib.suppress(Exception):
                    proc.kill()
                    await proc.wait()
                return ToolOutput(
                    text="gh CLI timed out after 60s (PR creation abandoned)", error=True
                )
            out = stdout.decode("utf-8", errors="replace")
            err = stderr.decode("utf-8", errors="replace")
            if proc.returncode != 0:
                return ToolOutput(text=f"gh CLI error: {err}", error=True)
            return ToolOutput(text=out.strip(), title=f"PR: {title}")
        except FileNotFoundError:
            return ToolOutput(
                text="gh CLI not found. Install GitHub CLI: https://cli.github.com/", error=True
            )


for _tool in (
    GitStatus(),
    GitDiff(),
    GitLog(),
    GitCommit(),
    GitAdd(),
    GitPush(),
    GitBranch(),
    GitPR(),
):
    register_tool(_tool)
