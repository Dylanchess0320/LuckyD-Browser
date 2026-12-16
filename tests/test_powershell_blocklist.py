"""PowerShellTool must enforce the shared sandbox blocklist (cycle 60).

BashTool, the background Process tool, and sandbox.execute() all gate
commands through sandbox.BLOCKLIST — the single source of truth that
carries PowerShell-native destructive cmdlets (Remove-Item ... -Recurse
... -Force, Clear-Disk, Format-Volume, Restart-Computer, ...). The tool
that actually runs PowerShell had no gate at all, so those patterns were
dead code on the one execution path they were written for. These tests
lock the gate in:

- blocked commands are refused with a SAFETY BLOCK result BEFORE any
  spawn (proven pre-fix: the spawn was reached);
- benign cmdlets still pass the gate (it is the blocklist only —
  BashTool's bash-oriented prefix allowlist is intentionally not
  applied to PowerShell);
- the 9.5 null-command crash contract is unchanged.
"""

from __future__ import annotations

import tools.bash_tool as bash_tool
from tools.base import ToolOutput
from tools.bash_tool import PowerShellTool

#: BLOCKLIST patterns written for the PowerShell-native destructive paths.
BLOCKED_PS_COMMANDS = [
    "Remove-Item C:\\Users -Recurse -Force",
    "remove-item ./logs -Force -Recurse",  # reversed flag order
    "Clear-Disk -Number 1",
    "Format-Volume -DriveLetter D",
    "Initialize-Disk -Number 2",
    "Remove-Partition -DiskNumber 1",
    "Clear-RecycleBin -Force",
    "Restart-Computer",
    "Stop-Computer",
]

#: Ordinary cmdlets the gate must never touch.
BENIGN_PS_COMMANDS = [
    "Get-ChildItem",
    "Get-Process | Sort-Object CPU",
    "Set-Location .",
    "Write-Host 'done'",
]


async def test_powershell_blocklisted_commands_refused_before_spawn() -> None:
    """Every PowerShell-native destructive cmdlet is refused with no spawn."""
    spawn_called = False

    async def _spy_exec(*a, **k):  # pragma: no cover - must never run
        nonlocal spawn_called
        spawn_called = True
        raise AssertionError("blocked command reached the spawn")

    orig = bash_tool.asyncio.create_subprocess_exec
    bash_tool.asyncio.create_subprocess_exec = _spy_exec
    try:
        for cmd in BLOCKED_PS_COMMANDS:
            out = await PowerShellTool().execute(command=cmd, timeout=1000)
            assert isinstance(out, ToolOutput), cmd
            assert out.error is True, cmd
            assert out.text.startswith("SAFETY BLOCK"), (cmd, out.text[:60])
        assert spawn_called is False
    finally:
        bash_tool.asyncio.create_subprocess_exec = orig


async def test_powershell_blocklisted_matches_sandbox_verdicts() -> None:
    """The gate's verdict is exactly sandbox.is_safe's (single source of truth)."""
    from sandbox import is_safe

    for cmd in BLOCKED_PS_COMMANDS:
        safe, reason = is_safe(cmd)
        assert safe is False, cmd
        out = await PowerShellTool().execute(command=cmd, timeout=1000)
        assert out.error is True and reason in out.text, cmd


async def test_powershell_benign_cmdlets_pass_the_gate(monkeypatch) -> None:
    """The gate is the blocklist only: ordinary cmdlets still execute."""

    class _Proc:
        returncode = 0

        async def communicate(self):
            return b"ok", b""

    async def _fake_exec(*a, **k):
        return _Proc()

    monkeypatch.setattr(bash_tool.asyncio, "create_subprocess_exec", _fake_exec)
    for cmd in BENIGN_PS_COMMANDS:
        out = await PowerShellTool().execute(command=cmd, timeout=1000)
        assert out.error is False, (cmd, out.text[:60])
        assert out.text == "ok", cmd


async def test_powershell_fallback_scan_still_blocks(monkeypatch) -> None:
    """Sandbox unimportable (minimal layouts): the local BLOCKED_PATTERNS scan fires."""
    monkeypatch.setattr(bash_tool, "_sandbox_is_safe", None)
    out = await PowerShellTool().execute(command="Remove-Item . -Recurse -Force", timeout=1000)
    assert out.error is True and out.text.startswith("SAFETY BLOCK")


async def test_powershell_none_command_still_returns_error_result() -> None:
    """The 9.5 crash contract is unchanged: null command never raises."""
    res = await PowerShellTool().execute(None)  # type: ignore[arg-type]
    assert isinstance(res, ToolOutput)
    assert res.error is True
    assert res.text
