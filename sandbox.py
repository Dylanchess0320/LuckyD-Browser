"""
Sandboxed command execution for Windows.
Guards against destructive operations — the heart of principle #3.
"""

import logging
import platform
import re
import shutil
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from config import COMMAND_TIMEOUT_SEC, MAX_OUTPUT_CHARS, PROJECT_DIR

# ── Safety: Blocklist ──────────────────────────────────────────────────
# Any command containing these patterns is blocked (case-insensitive).
#
# SINGLE SOURCE OF TRUTH: every command gate in the repo (the Bash tool,
# the background Process tool, and this module's execute()) checks this
# list via is_safe(). Do not fork a second copy — a pattern added to only
# one of two lists reopens exactly the kind of gap that let bash-only
# patterns miss every PowerShell-native destructive cmdlet.
BLOCKLIST = [
    # Destructive filesystem ops
    # rm with recursive/force flags in any spelling (combined -rf/-fr,
    # split -r -f, long --recursive/--force, PowerShell-style -Recurse
    # -Force via the rm alias) aimed at an absolute/system target.
    # Relative targets (rm -rf ./build) stay allowed.
    r"\brm\s+(?=(?:-\S+\s+)*(?:--\w*r|-\w*r))(?=(?:-\S+\s+)*(?:--\w*f|-\w*f))(?:-\S+\s+)*[\"']?(?:/|~(?:/|\s|$)|[a-z]:[\\/])",
    r"\b(?:rd|rmdir)\s+(?:/[a-z]+\s+)*[a-z]:\\",
    # Drive formatting only: bare "format" also matches harmless
    # "ruff format ." and "git log --format %h".
    r"\bformat(?:\.com|\.exe)?\s+[a-z]:(?:\s|\\|/|$)",
    r"(?:^|[;&|]\s*)format(?:\.com|\.exe)?\s+/",
    # del with /f and /s in either order (same command segment).
    r"\bdel\b(?=[^;&|]*\s/f(?:\s|$))(?=[^;&|]*\s/s(?:\s|$))",
    r"del\s+/[fsq].*\\windows",
    r"deltree",
    r"mkfs",
    # PowerShell-native destructive cmdlets. Parameter names may be
    # abbreviated to any unambiguous prefix (-r, -rec, -fo, ...), so
    # match the prefix, not just the full -Recurse/-Force spelling.
    r"\b(?:remove-item|ri)\b[^;&|]*\s-r[a-z]*(?=\s|:|$)[^;&|]*\s-f[a-z]*(?=\s|:|$)",
    r"\b(?:remove-item|ri)\b[^;&|]*\s-f[a-z]*(?=\s|:|$)[^;&|]*\s-r[a-z]*(?=\s|:|$)",
    r"clear-disk",
    r"clear-recyclebin\s+.*-f[a-z]*(?:\s|:|$)",
    r"initialize-disk",
    r"format-volume",
    r"remove-partition",
    # Dangerous system ops
    r"shutdown",
    r"\breboot\b",
    r"restart-computer",
    r"stop-computer",
    r"bcdedit",
    r">\s*/dev/sda",
    r"dd\s+if=",
    # Fork bombs / resource exhaustion
    r":\(\)\s*\{",
    r"while\s*\(\s*1\s*\)",
    r"%0\|%0",
    # Privilege escalation
    r"sudo\s",
    r"runas\s+/user:",
    # Network havoc
    r"netsh\s+.*delete",
    r"ipconfig\s+/release",
    r"wmic\s+.*delete",
    # Registry destruction
    r"reg\s+delete\s+hklm",
    r"reg\s+delete\s+/f",
    # Python self-destruct
    r"os\.remove\(",
    r"shutil\.rmtree\(['\"]/['\"]",
]

# Patterns that are allowed (these override the blocklist)
ALLOWLIST: list[str] = [
    # Allow deleting files in project dir (not system)
    # handled by path checks below
]


class CommandResult(NamedTuple):
    exit_code: int
    stdout: str
    stderr: str
    blocked: bool
    duration_ms: int


def is_safe(command: str, cwd: str | None = None) -> tuple[bool, str]:
    """
    Check if a command is safe to execute.
    Returns (is_safe, reason).
    """
    cmd_lower = command.lower().strip()

    # ── Check blocklist ────────────────────────────────────────────
    for pattern in BLOCKLIST:
        if re.search(pattern, cmd_lower):
            return False, f"BLOCKED: matches dangerous pattern '{pattern}'"

    # ── Check for path escapes ─────────────────────────────────────
    # Prevent writing outside project dir
    dangerous_paths = [
        r"C:\Windows",
        r"C:\WINDOWS",
        r"/Windows",
        r"C:\Program Files",
        r"C:\ProgramData",
        r"/etc/",
        r"/bin/",
        r"/boot/",
        r"/root",
        r"~/",
        r"$HOME",
        r"%SystemRoot%",
        r"%ProgramFiles%",
        r"%AppData%",
    ]

    # Only flag path escapes if they're in write/destructive context
    destructive_ops = r"(>|>>|rm\s|del\s|rd\s|rmdir|mv\s|move\s|copy\s|xcopy)"  # Added delete ops
    if re.search(destructive_ops, cmd_lower):
        for path in dangerous_paths:
            if path.lower() in cmd_lower:
                return False, f"BLOCKED: references system path '{path}'"

    return True, "ok"


def os_sandbox_status() -> dict:
    """OS-isolation status dict (delegates to core.code_sandbox).

    ``execute_isolated`` wraps its command in bubblewrap on Linux when the
    machine supports it; the general ``execute`` path (approved dev
    commands) is NOT wrapped — it runs in the real workspace by design.
    This dict says which tier is active instead of letting callers guess.
    """
    try:
        from core.code_sandbox import sandbox_status

        status = sandbox_status().to_dict()
    except Exception as exc:  # core package unavailable in embedded layouts
        status = {
            "tier": "restricted-fallback",
            "backend": "none",
            "detail": f"core.code_sandbox unavailable: {exc}",
            "platform": sys.platform,
        }
    status["isolated_execute_wrapped"] = status.get("tier") == "os-isolated"
    return status


def execute(
    command: str,
    cwd: str | None = None,
    timeout: int | None = None,
    _os_isolate: bool = False,
) -> CommandResult:
    """
    Execute a shell command safely.
    Returns a CommandResult with exit_code, stdout, stderr, and blocked flag.

    ``_os_isolate`` (internal, used by execute_isolated): when True and
    bubblewrap is available, the shell runs OS-confined (namespaces,
    tmpfs $HOME, only *cwd* writable). A bubblewrap launch failure retries
    once unwrapped with a loud stderr warning — restricted-fallback is
    never silent.
    """
    if timeout is None:
        timeout = COMMAND_TIMEOUT_SEC

    cwd = cwd or str(PROJECT_DIR)

    # Safety check
    safe, reason = is_safe(command, cwd)
    if not safe:
        return CommandResult(-1, "", reason, True, 0)

    import time

    start = time.time()

    try:
        # Use the native shell: PowerShell on Windows, bash on Linux/macOS
        if platform.system() == "Windows":
            shell_cmd = [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-NoLogo",
                "-Command",
                command,
            ]
        else:
            shell_cmd = ["bash", "-c", command]

        run_cmd = shell_cmd
        isolated = False
        if _os_isolate:
            try:
                from core.code_sandbox import _bwrap_argv, _is_bwrap_launch_failure, sandbox_status

                if sandbox_status().tier == "os-isolated":
                    resolved = [shutil.which(shell_cmd[0]) or shell_cmd[0], *shell_cmd[1:]]
                    run_cmd = _bwrap_argv(resolved, tmpdir=cwd, python_executable=sys.executable)
                    isolated = True
            except Exception:
                run_cmd, isolated = shell_cmd, False

        proc = subprocess.run(
            run_cmd,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=False,
            stdin=subprocess.DEVNULL,
        )
        if isolated and _is_bwrap_launch_failure(proc.returncode, proc.stderr or ""):
            # bubblewrap itself refused to start: retry once direct, marked.
            proc = subprocess.run(
                shell_cmd,
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=timeout,
                shell=False,
                stdin=subprocess.DEVNULL,
            )
            return CommandResult(
                proc.returncode,
                proc.stdout or "",
                "[sandbox] bubblewrap failed to start; ran WITHOUT OS isolation "
                "(restricted-fallback)\n" + (proc.stderr or ""),
                False,
                int((time.time() - start) * 1000),
            )
        elapsed = int((time.time() - start) * 1000)

        stdout = proc.stdout or ""
        stderr = proc.stderr or ""

        # Truncate
        if len(stdout) > MAX_OUTPUT_CHARS:
            stdout = (
                stdout[:MAX_OUTPUT_CHARS]
                + f"\n... [truncated {len(stdout) - MAX_OUTPUT_CHARS} chars]"
            )
        if len(stderr) > MAX_OUTPUT_CHARS:
            stderr = (
                stderr[:MAX_OUTPUT_CHARS]
                + f"\n... [truncated {len(stderr) - MAX_OUTPUT_CHARS} chars]"
            )

        return CommandResult(proc.returncode, stdout, stderr, False, elapsed)

    except subprocess.TimeoutExpired:
        elapsed = int((time.time() - start) * 1000)
        return CommandResult(-1, "", f"TIMEOUT: command exceeded {timeout}s limit", False, elapsed)
    except Exception as e:
        elapsed = int((time.time() - start) * 1000)
        return CommandResult(-1, "", f"ERROR: {e}", False, elapsed)


@dataclass
class BatchOptions:
    cwd: str | None = None
    timeout: int | None = None
    stop_on_failure: bool = True


def execute_batch(commands: list[str], options: BatchOptions | None = None) -> list[CommandResult]:
    """Execute a list of commands sequentially, stopping on first failure."""
    if options is None:
        options = BatchOptions()

    results = []
    for cmd in commands:
        result = execute(cmd, cwd=options.cwd, timeout=options.timeout)
        results.append(result)
        if result.exit_code != 0 and not result.blocked and options.stop_on_failure:
            break  # stop on first failure
    return results


# ── E2B-style Isolated Execution ───────────────────────────────────────

import tempfile
from contextlib import contextmanager


@contextmanager
def isolated_workspace(prefix: str = "agent_sandbox_"):
    """Create an isolated temporary workspace for safe code execution.

    The workspace is a fresh temp directory that gets cleaned up on exit.
    Commands run inside this directory, preventing accidental damage
    to the real project files.

    Usage:
        with isolated_workspace() as workspace:
            result = execute("python -c 'print(1+1)'", cwd=workspace)
            print(result.stdout)  # "2"
        # workspace is automatically cleaned up
    """
    workspace = tempfile.mkdtemp(prefix=prefix)
    try:
        yield workspace
    finally:
        shutil.rmtree(workspace, ignore_errors=True)


def _copy_files_to_workspace(copy_files: list[str] | None, workspace: str | Path) -> None:
    """Helper to copy requested files into the sandbox workspace."""
    if not copy_files:
        return
    for file_path in copy_files:
        src = Path(file_path)
        if src.exists():
            dst = Path(workspace) / src.name
            if src.is_file():
                shutil.copy2(src, dst)
            elif src.is_dir():
                shutil.copytree(src, dst, dirs_exist_ok=True)


def execute_isolated(
    command: str,
    timeout: int | None = None,
    copy_files: list[str] | None = None,
) -> CommandResult:
    """Execute a command in an isolated workspace.

    Args:
        command: The shell command to run
        timeout: Max execution time in seconds
        copy_files: List of file paths to copy into the sandbox before running

    Returns:
        CommandResult with output from the isolated execution
    """
    with isolated_workspace() as workspace:
        # Copy requested files into the sandbox
        _copy_files_to_workspace(copy_files, workspace)

        return execute(command, cwd=workspace, timeout=timeout, _os_isolate=True)


def execute_python_isolated(
    code: str,
    timeout: int | None = None,
    copy_files: list[str] | None = None,
) -> CommandResult:
    """Execute Python code in an isolated workspace.

    Writes the code to a temp file and runs it with the system Python.
    """
    with isolated_workspace() as workspace:
        # Write the code to a file
        script_path = Path(workspace) / "_sandbox_script.py"
        script_path.write_text(code, encoding="utf-8")

        # Copy any additional files
        _copy_files_to_workspace(copy_files, workspace)

        # Run the script (OS-isolated: the workspace is a throwaway copy,
        # so bubblewrap confinement costs nothing and buys a real boundary)
        return execute(
            f'"{sys.executable}" "{script_path}"',
            cwd=workspace,
            timeout=timeout,
            _os_isolate=True,
        )


_CHECKPOINT_IGNORE_DIRS = frozenset({".git", "__pycache__", "node_modules", ".venv"})


def _restore_checkpoint(cwd: str, checkpoint_path: Path) -> None:
    """Restore the working directory from a checkpoint without deleting ignored dirs."""
    try:
        root = Path(cwd)
        # Only remove entries outside _CHECKPOINT_IGNORE_DIRS so .git, .venv,
        # node_modules, and __pycache__ are never wiped by a rollback.
        if root.exists():
            for entry in list(root.iterdir()):
                if entry.name in _CHECKPOINT_IGNORE_DIRS:
                    continue
                if entry.is_dir() and not entry.is_symlink():
                    shutil.rmtree(entry)
                else:
                    entry.unlink()
        shutil.copytree(checkpoint_path, cwd, dirs_exist_ok=True)
    except Exception as exc:
        logging.getLogger(__name__).warning("Rollback failed for %s: %s", cwd, exc)
        raise


def _create_checkpoint(cwd: str, checkpoint_dir: str) -> Path | None:
    """Create a checkpoint of the working directory."""
    checkpoint_path = Path(checkpoint_dir) / f"checkpoint_{time.time_ns()}_{uuid.uuid4().hex[:8]}"
    try:
        shutil.copytree(
            cwd,
            checkpoint_path,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns(*sorted(_CHECKPOINT_IGNORE_DIRS)),
        )
        return checkpoint_path
    except Exception:
        return None


def execute_with_rollback(
    command: str,
    cwd: str | None = None,
    timeout: int | None = None,
    checkpoint_dir: str | None = None,
) -> tuple[CommandResult, str | None]:
    """Execute a command with automatic rollback on failure.

    Creates a checkpoint of the working directory before execution.
    If the command fails, restores from the checkpoint.

    Returns:
        (result, checkpoint_path) — checkpoint_path is None if no checkpoint was created
    """
    cwd = cwd or str(PROJECT_DIR)

    # Create checkpoint
    checkpoint_path = None
    if checkpoint_dir:
        checkpoint_path = _create_checkpoint(cwd, checkpoint_dir)

    # Execute
    result = execute(command, cwd=cwd, timeout=timeout)

    # Rollback on failure
    if result.exit_code != 0 and not result.blocked and checkpoint_path:
        _restore_checkpoint(cwd, checkpoint_path)

    return result, str(checkpoint_path) if checkpoint_path else None


# ── Resource Limits ────────────────────────────────────────────────────


class ResourceLimits:
    """Track and enforce resource limits for sandboxed execution."""

    def __init__(
        self,
        max_memory_mb: int = 512,
        max_cpu_percent: int = 80,
        max_disk_mb: int = 1024,
        max_network_requests: int = 0,  # 0 = blocked
    ):
        self.max_memory_mb = max_memory_mb
        self.max_cpu_percent = max_cpu_percent
        self.max_disk_mb = max_disk_mb
        self.max_network_requests = max_network_requests

    def check_command(self, command: str) -> tuple[bool, str]:
        """Check if a command would violate resource limits."""
        cmd_lower = command.lower()

        # Network check
        if self.max_network_requests == 0:
            network_indicators = [
                "curl",
                "wget",
                "http",
                "fetch",
                "requests.get",
                "requests.post",
                "urllib",
                "aiohttp",
                "socket.connect",
            ]
            for indicator in network_indicators:
                if indicator in cmd_lower:
                    return False, f"BLOCKED: network access not allowed (found '{indicator}')"

        # Disk check
        if self.max_disk_mb < 100:
            write_indicators = [">", ">>", "write", "save", "download"]
            for indicator in write_indicators:
                if indicator in cmd_lower:
                    return False, f"BLOCKED: disk write not allowed (limit: {self.max_disk_mb}MB)"

        return True, "ok"

    def apply_to_process(self, proc):
        """Apply resource limits to a running process (Unix only)."""
        import platform

        if platform.system() != "Windows":
            try:
                import resource

                setrlimit = getattr(resource, "setrlimit", None)
                rlimit_as = getattr(resource, "RLIMIT_AS", None)
                rlimit_cpu = getattr(resource, "RLIMIT_CPU", None)
                if callable(setrlimit):
                    # Memory limit (soft + hard)
                    mem_bytes = self.max_memory_mb * 1024 * 1024
                    if rlimit_as is not None:
                        setrlimit(rlimit_as, (mem_bytes, mem_bytes))
                    # CPU time limit
                    cpu_seconds = int(self.max_cpu_percent / 100 * 60)  # rough
                    if rlimit_cpu is not None:
                        setrlimit(rlimit_cpu, (cpu_seconds, cpu_seconds))
            except Exception:
                pass  # Limits not supported on this platform


# ── Pre-built Sandboxes ────────────────────────────────────────────────

SANDBOX_PRESETS = {
    "strict": ResourceLimits(
        max_memory_mb=256,
        max_cpu_percent=50,
        max_disk_mb=100,
        max_network_requests=0,
    ),
    "standard": ResourceLimits(
        max_memory_mb=512,
        max_cpu_percent=80,
        max_disk_mb=1024,
        max_network_requests=0,
    ),
    "permissive": ResourceLimits(
        max_memory_mb=2048,
        max_cpu_percent=100,
        max_disk_mb=10240,
        max_network_requests=10,
    ),
}


def get_sandbox_preset(name: str = "standard") -> ResourceLimits:
    """Get a pre-configured sandbox preset."""
    return SANDBOX_PRESETS.get(name, SANDBOX_PRESETS["standard"])
