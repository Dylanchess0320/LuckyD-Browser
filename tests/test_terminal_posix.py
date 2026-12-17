"""POSIX terminal backend + platform-aware shell resolution.

The bridge is Windows-first (pywinpty/ConPTY) but runs unchanged on
Linux/macOS through the stdlib pty. These tests pin:

* the platform switch (``terminal_server._IS_WINDOWS``): system shells map to
  pwsh (when installed) / bash instead of powershell.exe / cmd.exe,
* ``_spawn_pty`` routing to ``_PosixPty`` with the same env-pinning rules
  (agent slot identity, provider pin, inherited-identity stripping),
* Muse Code resolving as a native CLI on POSIX (no WSL bridge),
* native per-user bin probing (~/.local/bin) and extensionless CLI binaries,
* a real pty round-trip — output, interactive write, resize, teardown —
  skipped on Windows where pywinpty is the backend.
"""

from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

for _mod in (
    "PySide6",
    "PySide6.QtCore",
    "PySide6.QtGui",
    "PySide6.QtWidgets",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
):
    if _mod not in sys.modules:
        sys.modules[_mod] = MagicMock()

_REPO_ROOT = Path(__file__).resolve().parent.parent
_BROWSER_DIR = _REPO_ROOT / "browser"
for _dir in (str(_BROWSER_DIR), str(_REPO_ROOT)):
    if _dir not in sys.path:
        sys.path.append(_dir)

import browser_core.terminal_server as ts
import pytest
from browser_core.terminal_server import (
    TERMINAL_PROVIDER_ENV,
    _find_mesh_exe,
    _mesh_shell_command,
    _shell_command,
    _spawn_pty,
    mesh_doctor,
    mesh_shells_available,
)

posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX pty backend")


class _FakePosixPty:
    """Records the spawn call made through the POSIX backend."""

    instances: list = []

    def __init__(self, cols, rows):
        self.dims = (cols, rows)
        self.spawn_kwargs = None
        _FakePosixPty.instances.append(self)

    def spawn(self, argv, cwd=None, env=None):
        self.spawn_kwargs = {"argv": argv, "cwd": cwd, "env": env}
        return self


def _install_fake_posix_pty(monkeypatch) -> None:
    _FakePosixPty.instances.clear()
    monkeypatch.setattr(ts, "_IS_WINDOWS", False)
    monkeypatch.setattr(ts, "_PosixPty", _FakePosixPty)


# ── system shell mapping ─────────────────────────────────────────────


def test_posix_shell_command_uses_pwsh_when_installed(monkeypatch) -> None:
    monkeypatch.setattr(ts, "_IS_WINDOWS", False)
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: {"pwsh": "/usr/bin/pwsh", "bash": "/usr/bin/bash"}.get(name),
    )
    assert _shell_command("powershell") == ["/usr/bin/pwsh", "-NoLogo", "-NoExit"]
    assert _shell_command("cmd") == ["/usr/bin/bash"]


def test_posix_shell_command_falls_back_to_bash_without_pwsh(monkeypatch) -> None:
    monkeypatch.setattr(ts, "_IS_WINDOWS", False)
    monkeypatch.setattr(shutil, "which", lambda name: {"bash": "/usr/bin/bash"}.get(name))
    assert _shell_command("powershell") == ["/usr/bin/bash"]
    assert _shell_command("cmd") == ["/usr/bin/bash"]


def test_posix_shell_command_sh_last_resort(monkeypatch) -> None:
    monkeypatch.setattr(ts, "_IS_WINDOWS", False)
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert _shell_command("powershell") == ["/bin/sh"]
    assert _shell_command("cmd") == ["/bin/sh"]


def test_windows_shell_command_unchanged_on_windows_flag(monkeypatch) -> None:
    monkeypatch.setattr(ts, "_IS_WINDOWS", True)
    assert _shell_command("powershell") == ["powershell.exe", "-NoLogo", "-NoExit"]
    assert _shell_command("cmd") == ["cmd.exe"]


# ── _spawn_pty on the POSIX backend ──────────────────────────────────


def test_posix_spawn_pty_system_shell_env(monkeypatch) -> None:
    _install_fake_posix_pty(monkeypatch)
    monkeypatch.setattr(shutil, "which", lambda name: {"bash": "/usr/bin/bash"}.get(name))
    monkeypatch.setenv("LUCKYD_AGENT_SLOT", "9")  # inherited identity must be stripped
    monkeypatch.setenv(TERMINAL_PROVIDER_ENV, "stale")  # never leaks into a plain shell
    monkeypatch.delenv("TERM", raising=False)

    pty = _spawn_pty(shell="cmd", cols=90, rows=25)

    assert pty is _FakePosixPty.instances[-1]
    kw = pty.spawn_kwargs
    assert pty.dims == (90, 25)
    assert kw["argv"] == ["/usr/bin/bash"]
    assert kw["cwd"] == str(Path.home())
    env = kw["env"]
    assert isinstance(env, dict)
    assert env["TERM"] == "xterm-256color"
    assert not any(k.startswith(("LUCKYD_AGENT_", "LUCKYD_HUB_URL")) for k in env)
    assert TERMINAL_PROVIDER_ENV not in env


def test_posix_spawn_pty_agent_pins_provider_and_workspace(monkeypatch, tmp_path) -> None:
    _install_fake_posix_pty(monkeypatch)
    script = tmp_path / "main.py"
    script.write_text("# cli")
    monkeypatch.setattr(ts, "_python_for_scripts", lambda: "/usr/bin/python3")

    _spawn_pty(shell="agent", cli_path=str(script), provider="ollama")

    kw = _FakePosixPty.instances[-1].spawn_kwargs
    assert kw["argv"] == ["/usr/bin/python3", str(script)]
    assert kw["cwd"] == str(tmp_path)
    env = kw["env"]
    assert env["LUCKYD_AGENT_SLOT"] == "1"
    assert env["LUCKYD_AGENT_NAME"] == "Agent 1"
    assert env[TERMINAL_PROVIDER_ENV] == "ollama"
    assert env["LUCKYD_HUB_URL"].startswith("http://127.0.0.1:")


def test_posix_spawn_pty_auto_clears_inherited_provider(monkeypatch, tmp_path) -> None:
    _install_fake_posix_pty(monkeypatch)
    script = tmp_path / "main.py"
    script.write_text("# cli")
    monkeypatch.setattr(ts, "_python_for_scripts", lambda: "/usr/bin/python3")
    monkeypatch.setenv(TERMINAL_PROVIDER_ENV, "stale-provider")

    _spawn_pty(shell="agent", cli_path=str(script), provider="auto")

    env = _FakePosixPty.instances[-1].spawn_kwargs["env"]
    assert TERMINAL_PROVIDER_ENV not in env


# ── native Muse + per-user bin dirs (no WSL on POSIX) ───────────────


def test_posix_muse_resolves_native(monkeypatch, tmp_path) -> None:
    muse = tmp_path / "muse"
    muse.touch()
    monkeypatch.setattr(ts, "_IS_WINDOWS", False)
    monkeypatch.setattr(ts, "_find_mesh_exe", lambda name: str(muse) if name == "muse" else None)
    ts._reset_mesh_availability_cache()
    try:
        avail = mesh_shells_available()
        assert avail["mesh-muse"] is True
        assert avail["muse"] is True
        assert avail["mesh-codex"] is False
        assert _mesh_shell_command("mesh-muse") == [str(muse.resolve())]
        rows = {r["shell"]: r for r in mesh_doctor()}
        assert rows["mesh-muse"]["exe"] == "muse"
        assert rows["mesh-muse"]["installed"] is True
        assert rows["mesh-muse"]["exe_path"] == str(muse)
        assert "dev.meta.ai" in rows["mesh-muse"]["install_hint"]
    finally:
        ts._reset_mesh_availability_cache()


def test_posix_muse_not_installed_reports_native_hint(monkeypatch) -> None:
    monkeypatch.setattr(ts, "_IS_WINDOWS", False)
    monkeypatch.setattr(ts, "_find_mesh_exe", lambda name: None)
    ts._reset_mesh_availability_cache()
    try:
        avail = mesh_shells_available()
        assert avail["mesh-muse"] is False
        assert avail["muse"] is False
        with pytest.raises(FileNotFoundError, match="missing: muse"):
            _mesh_shell_command("mesh-muse")
        rows = {r["shell"]: r for r in mesh_doctor()}
        assert rows["mesh-muse"]["status"] == "not_installed"
        assert "dev.meta.ai" in rows["mesh-muse"]["install_hint"]
    finally:
        ts._reset_mesh_availability_cache()


def test_find_mesh_exe_posix_local_bin_fallback(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(ts, "_IS_WINDOWS", False)
    exe = tmp_path / ".local" / "bin" / "aider"
    exe.parent.mkdir(parents=True)
    exe.write_text("#!/bin/sh\nexit 0\n")
    if os.name != "nt":
        exe.chmod(0o755)
    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    assert _find_mesh_exe("aider") == str(exe)


def test_posix_cli_command_resolves_extensionless_binary(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(ts, "_IS_WINDOWS", False)
    root = tmp_path / "repo"
    root.mkdir()
    exe = root / "luckyd-cli"
    exe.touch()
    monkeypatch.setattr(ts, "_REPO_ROOT", root)
    monkeypatch.setattr(ts, "_desktop_exe", lambda: None)
    monkeypatch.delenv("LUCKYD_CLI", raising=False)
    assert ts._cli_command("") == [str(exe)]


def test_posix_desktop_exe_extensionless(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(ts, "_IS_WINDOWS", False)
    # No Windows Known-Folder API on POSIX: windll is absent (ctypes has none).
    monkeypatch.setitem(
        sys.modules, "ctypes", SimpleNamespace(create_unicode_buffer=lambda n: None)
    )
    exe = tmp_path / "Desktop" / "luckyd-cli"
    exe.parent.mkdir(parents=True)
    exe.touch()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.delenv("ONEDRIVE", raising=False)
    assert ts._desktop_exe() == exe


# ── terminal page labels adapt to the OS ─────────────────────────────


def test_system_shell_meta_posix_labels(monkeypatch) -> None:
    from browser_core import terminal_page as tp

    monkeypatch.setattr(tp, "os", SimpleNamespace(name="posix"))
    monkeypatch.setattr(shutil, "which", lambda name: {"pwsh": "/usr/bin/pwsh"}.get(name))
    meta = tp._system_shell_meta()
    assert meta["powershell"][0] == "pwsh" and "pwsh" in meta["powershell"][1]
    assert meta["cmd"][0] == "Bash"

    monkeypatch.setattr(shutil, "which", lambda name: None)
    meta2 = tp._system_shell_meta()
    assert meta2["powershell"][0] == "Terminal"
    assert "bash" in meta2["powershell"][1].lower()
    assert meta2["cmd"][0] == "Bash"


def test_system_shell_meta_windows_labels_unchanged(monkeypatch) -> None:
    from browser_core import terminal_page as tp

    monkeypatch.setattr(tp, "os", SimpleNamespace(name="nt"))
    meta = tp._system_shell_meta()
    assert meta["powershell"] == ("PowerShell", "Plain PowerShell console")
    assert meta["cmd"] == ("CMD", "Plain cmd.exe console")


def test_terminal_page_renders_adapted_labels(monkeypatch) -> None:
    from browser_core import terminal_page as tp

    monkeypatch.setattr(
        tp,
        "_SYS_SHELL_META",
        {"powershell": ("pwsh", "PowerShell 7 (pwsh) console"), "cmd": ("Bash", "Bash terminal")},
    )
    page = tp.terminal_html(None, shell="powershell")
    assert 'data-sh="powershell" title="PowerShell 7 (pwsh) console">pwsh</button>' in page
    assert 'data-sh="cmd" title="Bash terminal">Bash</button>' in page
    assert "powershell:'pwsh', cmd:'Bash'" in page
    assert "__PS_" not in page and "__CMD_" not in page
    # shell *slot ids* stay "powershell"/"cmd" everywhere (allowlisted names)
    assert 'let SHELL = "powershell"' in page
    mesh = tp.mesh_html()
    assert '<i class="dot"></i>pwsh <span class="role">system shell</span>' in mesh
    assert '<i class="dot"></i>Bash <span class="role">system shell</span>' in mesh
    assert "__PS_LABEL__" not in mesh and "__CMD_LABEL__" not in mesh
    assert "shell=powershell" in mesh and "shell=cmd" in mesh


# ── real pty: skipped on Windows (pywinpty is the backend there) ────


@posix_only
def test_posix_pty_reads_output_and_reports_exit() -> None:
    pty = ts._PosixPty(80, 24).spawn(
        ["/bin/sh", "-c", "printf 'hello-pty\\n'"],
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "TERM": "xterm-256color"},
    )
    out = ""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        out += pty.read(blocking=True)
        if not pty.isalive():
            out += pty.read(blocking=False)
            break
    assert "hello-pty" in out
    assert pty.isalive() is False


@posix_only
def test_posix_pty_write_and_resize_roundtrip() -> None:
    script = 'stty size; read line; stty size; printf "got:%s\\n" "$line"'
    pty = ts._PosixPty(80, 24).spawn(
        ["/bin/sh", "-c", script],
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "TERM": "xterm-256color"},
    )

    def _read_until(needle: str, timeout: float = 10.0) -> str:
        buf = ""
        end = time.monotonic() + timeout
        while needle not in buf and time.monotonic() < end:
            buf += pty.read(blocking=True)
        return buf

    assert "24 80" in _read_until("24 80")  # born at cols x rows = 80x24
    pty.set_size(100, 30)  # (cols, rows) -> winsize rows=30 cols=100
    pty.write("ping\n")
    rest = _read_until("got:ping")
    assert "30 100" in rest
    assert "got:ping" in rest
    pty.cancel_io()
    assert pty.isalive() is False


@posix_only
def test_posix_pty_cancel_io_ends_session() -> None:
    pty = ts._PosixPty(80, 24).spawn(
        ["/bin/sh", "-c", "sleep 30"],
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "TERM": "xterm-256color"},
    )
    time.sleep(0.2)
    assert pty.isalive() is True
    started = time.monotonic()
    pty.cancel_io()
    assert time.monotonic() - started < 5
    assert pty.isalive() is False
    assert pty.read(blocking=False) == ""
    assert pty.write("ignored") is None  # no raise after teardown
