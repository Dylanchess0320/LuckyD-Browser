"""MiniMax external CLI launcher (LuckyD 9.8): the `mcode` tool.

The MiniMax Media (`mmx`) tool was removed in 11.2.1: bare ``mmx`` in a
terminal pane prints help and exits (no interactive session), and no
credentials are configured by default, so the mesh-mmx entry was dead on
arrival. MiniMax Code (`mcode`) is unaffected.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .base import ToolBase

MCODE_INSTALL_HINT = "Install it: npm i -g @minimax-ai/code (provides the `mcode` command)"

_MCODE_EXE = "mcode.cmd" if os.name == "nt" else "mcode"


def find_mcode_exe() -> str | None:
    """Locate the mcode CLI (PATH + %USERPROFILE%/.minimax-code fallback)."""
    found = shutil.which("mcode") or shutil.which(_MCODE_EXE)
    if found:
        return found
    # The installer drops mcode.cmd directly in ~/.minimax-code (no bin/
    # subfolder on Windows); probe both layouts plus the USERPROFILE root.
    for cand in (
        Path.home() / ".minimax-code" / _MCODE_EXE,
        Path.home() / ".minimax-code" / "bin" / _MCODE_EXE,
    ):
        try:
            if cand.is_file():
                return str(cand)
        except OSError:
            pass
    up = os.environ.get("USERPROFILE", "").strip()
    if up:
        cand2 = Path(up) / ".minimax-code" / _MCODE_EXE
        try:
            if cand2.is_file():
                return str(cand2)
        except OSError:
            pass
    return None


def _run_capture(cmd: list[str], timeout_sec: float, runner: Any = None) -> dict[str, Any]:
    """Run cmd, capturing output. Never raises — errors become error results."""
    try:
        run = runner or subprocess.run
        completed = run(cmd, capture_output=True, text=True, timeout=timeout_sec)
    except FileNotFoundError:
        return {"ok": False, "output": "", "error": f"command not found: {cmd[0]}"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "output": "", "error": f"command timed out after {timeout_sec}s"}
    except Exception as exc:
        return {"ok": False, "output": "", "error": f"{type(exc).__name__}: {exc}"}
    output = (
        (getattr(completed, "stdout", "") or "") + (getattr(completed, "stderr", "") or "")
    ).strip()
    code = int(getattr(completed, "returncode", 1) or 0)
    if code != 0:
        return {"ok": False, "output": output, "error": f"exit code {code}"}
    return {"ok": True, "output": output, "error": ""}


def run_mcode(
    prompt: str,
    model: str = "",
    timeout_sec: float = 120.0,
    runner: Any = None,
) -> dict[str, Any]:
    """Run `mcode exec <prompt> [--model p/m]`, capturing output."""
    exe = find_mcode_exe()
    if not exe:
        return {"ok": False, "output": "", "error": f"mcode CLI not found. {MCODE_INSTALL_HINT}"}
    if not (prompt or "").strip():
        return {"ok": False, "output": "", "error": "mcode needs a prompt"}
    cmd = [exe, "exec", prompt.strip()]
    if (model or "").strip():
        cmd += ["--model", model.strip()]
    return _run_capture(cmd, timeout_sec, runner)


class McodeTool(ToolBase):
    """Passthrough to the external MiniMax Code CLI (`mcode exec`)."""

    name = "mcode"
    description = (
        "Run the external MiniMax Code CLI headless: `mcode exec <prompt>`. "
        "Missing binary returns an error result with an install hint."
    )
    parameters = {
        "prompt": {"type": "string", "description": "Task for mcode.", "required": True},
        "model": {
            "type": "string",
            "description": "Optional provider/model ref.",
            "required": False,
        },
    }
    aliases: list[str] = []
    permission_level = "REQUIRES_APPROVAL"
    tracks_files = False
    timeout_sec: float | None = None

    async def execute(self, **kwargs: Any) -> Any:
        from .base import ToolOutput

        result = run_mcode(str(kwargs.get("prompt", "")), str(kwargs.get("model", "") or ""))
        if result["ok"]:
            return ToolOutput(
                text=result["output"] or "(mcode produced no output)", metadata={"tool": "mcode"}
            )
        return ToolOutput(
            text=f"mcode failed: {result['error']}\n{result['output']}".strip(), error=True
        )


try:
    from .registry import register_tool

    register_tool(McodeTool())
except Exception:
    pass
