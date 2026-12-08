"""Ground-truth LSP-style diagnostics: pyright (Python) + tsc (TypeScript).

The existing jedi tools (lsp_tools.py) answer "where is this symbol" —
this module answers "is this file correct": real-compiler diagnostics,
not editor heuristics.

Per-language priority (first available binary wins):
  *.py    → pyright --outputjson (best) → mypy single-file fallback
  *.ts    → tsc --noEmit (the tsserver engine)
  *.tsx/jsx/js → tsc --noEmit --allowJs

Every binary is optional: when none is installed the tool says so and
names the one-line install, instead of guessing. Single-shot CLI calls
(no long-lived LSP server) keep the agent loop simple and the process
tree clean; results are parsed into a uniform shape and capped so a
broken file can't flood the context window.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .base import ToolBase, ToolOutput
from .registry import register_tool

_CALL_TIMEOUT = float(os.environ.get("LUCKYD_DIAG_TIMEOUT", "120"))
_MAX_DIAGS = 40


@dataclass
class Diagnostic:
    file: str
    line: int
    column: int
    severity: str
    message: str
    code: str = ""

    def render(self) -> str:
        code = f" [{self.code}]" if self.code else ""
        return f"{self.file}:{self.line}:{self.column} {self.severity}: {self.message}{code}"


def _has(binary: str) -> bool:
    return shutil.which(binary) is not None


def availability() -> dict[str, object]:
    """Which diagnostic engines are installed (for the tool result + tests)."""
    try:
        mypy = importlib.util.find_spec("mypy") is not None
    except Exception:
        mypy = False
    return {
        "pyright": _has("pyright"),
        "mypy": mypy or _has("mypy"),
        "tsc": _has("tsc"),
        "node": _has("node"),
    }


async def _run(args: list[str], cwd: str) -> tuple[int, str]:
    """Run a diagnostic CLI; returns (exit_code, stdout+stderr text)."""
    # npm ships pyright/tsc as .cmd shims, and Windows CreateProcess can't
    # spawn those by bare name (WinError 2) — resolve the binary to the full
    # path. No-op for real executables (mypy's sys.executable); a which()
    # miss leaves args untouched, so unavailability behavior is unchanged.
    resolved = shutil.which(args[0])
    if resolved is not None:
        args = [resolved, *args[1:]]
    proc = await asyncio.create_subprocess_exec(
        *args,
        cwd=cwd,
        # Never inherit the caller's stdin. When this runs inside the LSP
        # server, stdin is the open JSON-RPC pipe; a child that touches
        # stdin would block forever waiting for protocol bytes and the
        # diagnostics notification would never be published.
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=_CALL_TIMEOUT)
    except asyncio.TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        return 124, "diagnostics timed out"
    return proc.returncode or 0, (out or b"").decode("utf-8", errors="replace")


# ── engines ──────────────────────────────────────────────────────────────


def _same_file(reported: str, target: Path, base: Path) -> bool:
    """True when a diagnostic's reported file IS the target file.

    Engines echo paths relative to their cwd — resolve against ``base``
    (the engine's working directory) before comparing.
    """
    p = Path(reported)
    if not p.is_absolute():
        p = base / p
    try:
        return p.resolve() == target.resolve()
    except OSError:
        return False


async def _pyright(path: Path) -> list[Diagnostic] | None:
    """pyright CLI diagnostics, or None when pyright isn't installed."""
    if not _has("pyright"):
        return None
    code, out = await _run(["pyright", "--outputjson", str(path)], cwd=str(path.parent))
    if code == 124:
        return [Diagnostic(str(path), 0, 0, "error", out)]
    try:
        data = json.loads(out or "{}")
    except json.JSONDecodeError:
        # A pyright crash must not look like "no diagnostics".
        return [Diagnostic(str(path), 0, 0, "error", f"pyright output not parseable: {out[:200]}")]
    diags: list[Diagnostic] = []
    for item in data.get("generalDiagnostics", []):
        rng = item.get("range") or {}
        start = rng.get("start") or {}
        diags.append(
            Diagnostic(
                file=str(item.get("file") or path),
                line=int(start.get("line", 0)) + 1,
                column=int(start.get("character", 0)) + 1,
                severity=str(item.get("severity", "error")),
                message=str(item.get("message", "")),
                code=str(item.get("rule", "") or ""),
            )
        )
    return diags


_MYPY_LINE = re.compile(r"^(.+?):(\d+)(?::(\d+))?: (error|warning|note): (.*?)(?:  \[([^]]+)\])?$")


async def _mypy(path: Path) -> list[Diagnostic] | None:
    """Single-file mypy fallback (pyright-class ground truth, always local)."""
    import sys

    code, out = await _run(
        [
            sys.executable,
            "-m",
            "mypy",
            "--follow-imports=silent",
            "--no-error-summary",
            "--no-incremental",
            "--cache-dir=" + str(path.parent / ".mypy_diag_cache"),
            str(path),
        ],
        cwd=str(path.parent),
    )
    if code == 124:
        return [Diagnostic(str(path), 0, 0, "error", out)]
    diags: list[Diagnostic] = []
    for line in out.splitlines():
        match = _MYPY_LINE.match(line.strip())
        if not match:
            continue
        file, line_no, col, severity, message, diag_code = match.groups()
        # Only diagnostics for the target file (follow-imports=silent
        # should guarantee it, but belt and braces).
        if not _same_file(file, path, path.parent):
            continue
        diags.append(
            Diagnostic(
                file=str(path),
                line=int(line_no),
                column=int(col or 1),
                severity=severity,
                message=message,
                code=diag_code or "",
            )
        )
    return diags


_TSC_LINE = re.compile(r"^(.+?)\((\d+),(\d+)\): (error|warning|info) (TS\d+): (.*)$")


async def _tsc(path: Path, extra_args: list[str]) -> list[Diagnostic] | None:
    """tsc --noEmit diagnostics (the tsserver engine, single-shot)."""
    if not _has("tsc"):
        return None
    args = [
        "tsc",
        "--noEmit",
        "--pretty",
        "false",
        "--skipLibCheck",
        *extra_args,
        str(path),
    ]
    code, out = await _run(args, cwd=str(path.parent))
    if code == 124:
        return [Diagnostic(str(path), 0, 0, "error", out)]
    diags: list[Diagnostic] = []
    for line in out.splitlines():
        match = _TSC_LINE.match(line.strip())
        if not match:
            continue
        file, line_no, col, severity, ts_code, message = match.groups()
        # Unresolved imports surface as errors in OTHER files (node
        # module resolution) — report only the target file's diagnostics.
        if not _same_file(file, path, path.parent):
            continue
        diags.append(
            Diagnostic(
                file=str(path),
                line=int(line_no),
                column=int(col),
                severity=severity,
                message=message,
                code=ts_code,
            )
        )
    return diags


async def diagnose_file(file_path: str) -> dict[str, Any]:
    """Run the best installed engine for one file. Never raises."""
    path = Path(file_path).expanduser().resolve()
    if not path.exists():
        return {"state": "error", "error": f"file not found: {file_path}"}
    suffix = path.suffix.lower()
    engine = ""
    diags: list[Diagnostic] | None = None

    if suffix == ".py":
        diags = await _pyright(path)
        engine = "pyright"
        if diags is None:
            diags = await _mypy(path)
            engine = "mypy"
    elif suffix in (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"):
        extra = ["--allowJs", "--checkJs"] if suffix in (".js", ".jsx", ".mjs", ".cjs") else []
        diags = await _tsc(path, extra)
        engine = "tsc"
    else:
        return {"state": "error", "error": f"unsupported file type: {suffix}"}

    if diags is None:
        return {
            "state": "unavailable",
            "error": (
                f"{engine} is not installed. "
                + (
                    "Enable it with: npm install -g pyright"
                    if suffix == ".py"
                    else "Enable it with: npm install -g typescript"
                )
            ),
        }
    errors = [d for d in diags if d.severity == "error"]
    return {
        "state": "ok",
        "engine": engine,
        "total": len(diags),
        "errors": len(errors),
        "diagnostics": [d.render() for d in diags[:_MAX_DIAGS]],
        "truncated": len(diags) > _MAX_DIAGS,
    }


class LspDiagnosticsTool(ToolBase):
    """Ground-truth diagnostics for one file (pyright/mypy for Python, tsc for TS)."""

    name = "LspDiagnostics"
    permission_level = "ALWAYS_ALLOW"  # matches the approval-hook table
    description = (
        "Run real-compiler diagnostics on one file — pyright (or mypy) for "
        "Python, tsc for TypeScript/JavaScript — and report every error/warning "
        "with line, column and rule. Use this after edits for ground truth; "
        "syntax-level checks alone miss type errors. Returns the engine used."
    )
    aliases = ["Diagnostics", "CheckFile", "Lint"]
    parameters = {
        "file_path": {
            "type": "string",
            "description": "Absolute path to the file",
            "required": True,
        },
    }

    async def execute(self, file_path: str) -> ToolOutput:
        result = await diagnose_file(file_path)
        if result.get("state") == "error":
            return ToolOutput(text=f"Error: {result.get('error')}", error=True)
        if result.get("state") == "unavailable":
            return ToolOutput(text=str(result.get("error")), title="Diagnostics unavailable")
        lines = [f"{result.get('total', 0)} diagnostic(s) via {result.get('engine')}"]
        diags = list(result.get("diagnostics") or [])
        if not diags:
            lines.append("  clean — no errors or warnings.")
        lines.extend(f"  {d}" for d in diags)
        if result.get("truncated"):
            lines.append("  … (list truncated)")
        return ToolOutput(
            text="\n".join(lines),
            title=f"{result.get('errors', 0)} error(s)",
            metadata={"engine": result.get("engine"), "errors": result.get("errors", 0)},
        )


register_tool(LspDiagnosticsTool())
