"""
Safe command execution tool with sandboxing, timeout, and output capture.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import platform
import re
import signal
import subprocess
from typing import Any

from .base import ToolBase, ToolOutput
from .registry import register_tool
from .session_tools import record_shell_command

# Blocked patterns for safety.
#
# SINGLE SOURCE OF TRUTH lives in sandbox.py (BLOCKLIST / is_safe) — this
# module delegates to it so the two can never diverge again. BLOCKED_PATTERNS
# is kept as an alias for backward compatibility.
_sandbox_is_safe: Any = None
try:
    from sandbox import BLOCKLIST as BLOCKED_PATTERNS
    from sandbox import is_safe as _sandbox_is_safe
except ImportError:  # sandbox not importable (embedded/minimal layouts)
    BLOCKED_PATTERNS = []
    _sandbox_is_safe = None

# Allowlist for common dev commands
ALLOWED_PREFIXES = [
    "ls",
    "dir",
    "cat",
    "echo",
    "true",
    "sleep",
    "pwd",
    "cd",
    "mkdir",
    "python",
    "python3",
    "py",
    "node",
    "npm",
    "npx",
    "pip",
    "git",
    "gh",
    "curl",
    "wget",
    "dotnet",
    "cargo",
    "go",
    "javac",
    "java",
    "gcc",
    "g++",
    "make",
    "cmake",
    "ninja",
    "docker",
    "docker-compose",
    "kubectl",
    "helm",
    "tar",
    "zip",
    "unzip",
    "gzip",
    "gunzip",
    "cp",
    "copy",
    "mv",
    "move",
    "ren",
    "rename",
    "find",
    "grep",
    "rg",
    "fd",
    "awk",
    "sed",
    "sort",
    "uniq",
    "head",
    "tail",
    "wc",
    "diff",
    "md5sum",
    "sha256sum",
    "chmod",
    "chown",
    "stat",
    "file",
    "which",
    "where",
    "df",
    "du",
    "free",
    "top",
    "ps",
    "kill",
    "tasklist",
    "taskkill",
    "ping",
    "nslookup",
    "ipconfig",
    "ifconfig",
    "netstat",
    "ssh",
    "scp",
    "rsync",
    "type",
    "set",
    "export",
    "printenv",
    "env",
    "npx",
    "yarn",
    "pnpm",
    "tsc",
    "eslint",
    "prettier",
    "code",
    "notepad",
    "start",
    "open",
    "xdg-open",
]

IS_WINDOWS = platform.system() == "Windows"


def shell_sandbox_status() -> dict:
    """OS-isolation tier for shell execution, stated honestly.

    The Bash/PowerShell tools run *approved developer commands* in the real
    workspace, so they are deliberately NOT bubblewrap-wrapped (a wrapped
    `git`/`ssh`/`curl` would break normal dev flows). OS isolation applies
    to untrusted-code execution (core.code_sandbox) and isolated-workspace
    runs (sandbox.execute_isolated). This helper reports that tier so
    `doctor`/UI surfaces never imply the shell path is OS-confined when it
    is not.
    """
    try:
        from core.code_sandbox import sandbox_status

        status = sandbox_status().to_dict()
    except Exception as exc:
        status = {"tier": "restricted-fallback", "backend": "none", "detail": str(exc)}
    status["shell_wrapped"] = False
    status["detail"] = (
        "Bash/PowerShell dev commands run unwrapped in the workspace by design; "
        f"OS isolation (where available) covers untrusted code only. {status.get('detail', '')}"
    )
    return status


def check_command_safe(cmd: str) -> tuple[bool, str]:
    """Shared command gate for every shell-spawning tool.

    Checks the single-source sandbox blocklist first, then validates that
    EVERY segment of a chained/piped command starts with an allowlisted
    prefix (or is an absolute executable path). Used by BashTool and by
    ProcessTool's `start` op, so a background process gets the same gate as
    a foreground command.
    """
    # 9.5: a null/non-string command (e.g. the agent emitting
    # `"command": null`) used to blow up in sandbox.is_safe with
    # AttributeError and take down the whole terminal session. Reject it
    # here so execute() returns an error result instead of raising.
    if not isinstance(cmd, str) or not cmd.strip():
        return False, "no command provided (expected a non-empty string)"
    # Single-source blocklist + path-escape checks live in sandbox.py.
    if _sandbox_is_safe is not None:
        safe, reason = _sandbox_is_safe(cmd)
        if not safe:
            return False, reason
    else:  # fallback when sandbox is unavailable: local pattern scan
        for pattern in BLOCKED_PATTERNS:
            if re.search(pattern, cmd, re.IGNORECASE):
                return False, f"Blocked dangerous pattern: {pattern}"

    # Check allowlist — the first-word check alone only validated the
    # FIRST command in a chain. `<allowed> && rm -rf /` passed because
    # only "rm" (not the whole chain) is checked against the allowlist;
    # the blocklist regex above still scans the full string so the most
    # obvious bypasses were already caught, but any chained command
    # whose second half wasn't itself in BLOCKED_PATTERNS sailed through
    # unchecked. Split on chain/pipe operators and validate every segment.
    # A bare `&` chains unconditionally in cmd.exe (the Windows spawn
    # path) and backgrounds-then-continues in bash, and a newline ends
    # a command in both shells — split on those too, or a disallowed
    # second command rides through on the first segment's first word.
    segments = re.split(r"&&|\|\||;|\|(?!\|)|&|\r?\n", cmd)
    for segment in segments:
        segment = segment.strip()
        if not segment:
            continue
        first_word = segment.split()[0] if segment.split() else ""
        first_word = first_word.strip("\"'")
        first_word_lower = first_word.lower()
        if first_word_lower in [p.lower() for p in ALLOWED_PREFIXES]:
            continue
        # Absolute path to an executable. On Windows a drive-qualified path
        # is `C:\...` or `C:/...` — check the drive letter AND the separator
        # at index 2 (the old `[1:2] == ":\\"` could never match a 2-char
        # slice, so every absolute Windows command was wrongly rejected).
        if first_word.startswith("/") or (
            IS_WINDOWS
            and len(first_word) >= 3
            and first_word[1] == ":"
            and first_word[2] in ("\\", "/")
        ):
            continue
        return (
            False,
            f"Command prefix '{first_word}' is not in the allowlist. "
            "Use an allowlisted command or ask the user to run it.",
        )
    return True, ""


async def _kill_process_tree(proc: asyncio.subprocess.Process) -> None:
    """Best-effort kill of a subprocess and all of its descendants.

    proc.kill() alone only kills the direct child, leaving backgrounded
    grandchildren reparented and running. Kill the whole tree instead.
    """
    killed = False
    if not IS_WINDOWS:
        # The child runs in its own session (start_new_session=True), so it
        # leads its process group — killpg takes the whole tree with it.
        with contextlib.suppress(Exception):
            killpg = getattr(os, "killpg", None)
            getpgid = getattr(os, "getpgid", None)
            sigkill = getattr(signal, "SIGKILL", 9)
            if killpg is not None and getpgid is not None:
                killpg(getpgid(proc.pid), sigkill)
                killed = True
    else:
        # taskkill /T terminates the process tree on Windows.
        with contextlib.suppress(Exception):
            await asyncio.to_thread(
                subprocess.run,
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=10,
            )
            killed = True
    if not killed:
        with contextlib.suppress(Exception):
            proc.kill()


class BashTool(ToolBase):
    name = "Bash"
    description = "Execute a shell command and return its output. Use for dev tasks, file ops, package installs, git, etc."
    aliases = ["Shell", "Cmd", "Run"]
    permission_level = "REQUIRES_APPROVAL"  # matches the approval-hook table
    timeout_sec = 620.0
    parameters = {
        "command": {"type": "string", "description": "The shell command to execute"},
        "description": {
            "type": "string",
            "description": "Clear description of what this command does",
        },
        "timeout": {
            "type": "integer",
            "description": "Timeout in milliseconds (default 120000, max 600000)",
        },
        "cwd": {"type": "string", "description": "Working directory for the command"},
    }

    def _is_safe(self, cmd: str) -> tuple[bool, str]:
        return check_command_safe(cmd)

    async def execute(
        self, command: str, description: str = "", timeout: int = 120000, cwd: str = ""
    ) -> ToolOutput:
        safe, reason = self._is_safe(command)
        if not safe:
            return ToolOutput(
                text=f"SAFETY BLOCK: {reason}",
                error=True,
            )

        timeout_sec = min(timeout, 600000) / 1000
        work_dir = cwd or os.getcwd()

        try:
            if IS_WINDOWS:
                proc = await asyncio.create_subprocess_shell(
                    command,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=work_dir,
                )
            else:
                # start_new_session makes the child a process-group leader so
                # the timeout path can kill the whole tree (no leaked
                # grandchildren). POSIX-only; Windows uses taskkill /T.
                _popen_kwargs: dict = {}
                if not IS_WINDOWS:
                    _popen_kwargs["start_new_session"] = True
                proc = await asyncio.create_subprocess_exec(
                    "bash",
                    "-c",
                    command,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=work_dir,
                    **_popen_kwargs,
                )

            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
        except asyncio.TimeoutError:
            # Kill the whole process tree so nothing leaks
            with contextlib.suppress(Exception):
                await _kill_process_tree(proc)
                await asyncio.wait_for(proc.wait(), timeout=5)
            return ToolOutput(
                text=f"Command timed out after {timeout_sec:.0f}s",
                error=True,
                metadata={"exit_code": -1, "timed_out": True},
            )
        except Exception as e:
            return ToolOutput(text=f"Error executing command: {e}", error=True)

        out = stdout.decode("utf-8", errors="replace")
        err = stderr.decode("utf-8", errors="replace")

        text_parts = []
        if out:
            if len(out) > 12000:
                out = out[:12000] + "\n... [stdout truncated]"
            text_parts.append(out)
        if err:
            if len(err) > 4000:
                err = err[:4000] + "\n... [stderr truncated]"
            text_parts.append(f"\n[stderr]\n{err}")

        output = "\n".join(text_parts).strip() or "(no output)"

        exit_code = proc.returncode if proc.returncode is not None else 0
        record_shell_command(command, exit_code, output, shell_name="bash")

        return ToolOutput(
            text=output,
            title=f"$ {command[:80]}" + ("..." if len(command) > 80 else ""),
            metadata={
                "exit_code": proc.returncode,
                "command": command,
                "cwd": work_dir,
                "sandbox_tier": shell_sandbox_status()["tier"],
            },
            error=proc.returncode != 0,
        )


class PowerShellTool(ToolBase):
    name = "PowerShell"
    description = "Execute a PowerShell command and return its output."
    aliases = ["PS", "Pwsh"]
    permission_level = "REQUIRES_APPROVAL"  # matches the approval-hook table
    timeout_sec = 620.0
    parameters = {
        "command": {
            "type": "string",
            "description": "PowerShell command or script block to execute",
        },
        "description": {
            "type": "string",
            "description": "Human-readable description of what this command does",
        },
        "timeout": {"type": "integer", "description": "Timeout in milliseconds (default 120000)"},
    }

    async def execute(
        self, command: str, description: str = "", timeout: int = 120000
    ) -> ToolOutput:
        # 9.5: null/non-string command must come back as an error result,
        # never a raised TypeError from the subprocess spawn.
        if not isinstance(command, str) or not command.strip():
            return ToolOutput(
                text="PowerShell tool needs a command string (got empty/missing command).",
                error=True,
            )
        # Shared blocklist gate — the same single source of truth
        # (sandbox.BLOCKLIST via is_safe) BashTool and the background
        # Process tool already enforce. The list carries PowerShell-native
        # destructive cmdlets (Remove-Item ... -Recurse ... -Force,
        # Clear-Disk, Format-Volume, Restart-Computer, ...) added for
        # exactly this execution path, so without this gate the one tool
        # that actually runs PowerShell had no blocklist enforcement at
        # all. BashTool's prefix allowlist is deliberately NOT applied
        # here: it is bash-oriented and would refuse every ordinary
        # cmdlet (Get-ChildItem, Set-Location, ...).
        if _sandbox_is_safe is not None:
            safe, reason = _sandbox_is_safe(command)
        else:  # sandbox unimportable (embedded/minimal layouts): local scan
            safe, reason = True, ""
            for pattern in BLOCKED_PATTERNS:
                if re.search(pattern, command, re.IGNORECASE):
                    safe, reason = False, f"Blocked dangerous pattern: {pattern}"
                    break
        if not safe:
            return ToolOutput(
                text=f"SAFETY BLOCK: {reason}\n\nTo bypass, write the command to a .sh/.bat file and run that instead.",
                error=True,
            )
        timeout_sec = min(timeout, 600000) / 1000
        try:
            proc = await asyncio.create_subprocess_exec(
                "powershell.exe",
                "-NoProfile",
                "-Command",
                command,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
        except asyncio.TimeoutError:
            # Kill the whole process tree so nothing leaks
            with contextlib.suppress(Exception):
                await _kill_process_tree(proc)
                await asyncio.wait_for(proc.wait(), timeout=5)
            return ToolOutput(text="PowerShell command timed out", error=True)
        except Exception as e:
            # Startup failures (e.g. powershell.exe not installed) must come
            # back as an error result, not a raised exception.
            return ToolOutput(text=f"Error executing PowerShell command: {e}", error=True)

        out = stdout.decode("utf-8", errors="replace")[:12000]
        err = stderr.decode("utf-8", errors="replace")[:4000]

        parts = [out] if out else []
        if err:
            parts.append(f"\n[stderr]\n{err}")
        output = "\n".join(parts).strip() or "(no output)"
        exit_code = proc.returncode if proc.returncode is not None else 0
        record_shell_command(command, exit_code, output, shell_name="powershell")

        return ToolOutput(
            text=output,
            title=f"PS> {command[:80]}",
            metadata={"exit_code": proc.returncode},
            error=proc.returncode != 0,
        )


register_tool(BashTool())
register_tool(PowerShellTool())
