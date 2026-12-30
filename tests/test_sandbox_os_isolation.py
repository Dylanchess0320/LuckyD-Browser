"""Phase-1 OS-isolation tests for core/code_sandbox.py.

The AST gate alone is not a security boundary; on Linux the sandbox must
additionally confine the child with bubblewrap (namespaces + an ephemeral
tmpfs over $HOME + only the sandbox temp dir writable). These tests execute
real code against the real sandbox — the secret-escape cases are skipped
unless bubblewrap isolation is genuinely active on this machine, because a
skip is honest and a fake pass is not.
"""

from __future__ import annotations

import os
import sys

import pytest

import core.code_sandbox as sandbox_mod
from core.code_sandbox import CodeExecutionSandbox, sandbox_status

ISOLATED = sandbox_status().tier == "os-isolated"


@pytest.fixture()
def trusted():
    return CodeExecutionSandbox(trusted=True)


def test_status_is_honest_and_never_raises():
    status = sandbox_status()
    assert status.tier in ("os-isolated", "restricted-fallback")
    line = status.status_line()
    assert line.startswith("[sandbox]")
    if status.tier == "os-isolated":
        assert "OS-isolated" in line
        assert status.backend == "bubblewrap"
    else:
        assert "restricted-fallback" in line


def test_status_env_disable_is_reported(monkeypatch):
    monkeypatch.setenv("LUCKYD_DISABLE_OS_SANDBOX", "1")
    status = sandbox_status()
    assert status.tier == "restricted-fallback"
    assert "LUCKYD_DISABLE_OS_SANDBOX" in status.detail


@pytest.mark.skipif(not ISOLATED, reason="bubblewrap isolation not active here")
def test_bwrap_argv_shape(tmp_path):
    argv = sandbox_mod._bwrap_argv(
        [sys.executable, "-I", "script.py"],
        tmpdir=str(tmp_path),
        python_executable=sys.executable,
    )
    assert argv[0].endswith("bwrap")
    assert "--unshare-pid" in argv
    assert "--unshare-net" in argv
    assert "--ro-bind" in argv
    assert str(tmp_path) in argv
    # Inner interpreter is the resolved sys.executable (venv symlinks resolve).
    assert argv[argv.index("--") + 1] == str(__import__("pathlib").Path(sys.executable).resolve())


@pytest.mark.skipif(not ISOLATED, reason="bubblewrap isolation not active here")
def test_real_run_reports_os_isolated_tier(trusted):
    result = trusted.execute("print('hello')\n")
    assert result.success is True
    assert result.stdout.strip() == "hello"
    assert result.sandbox_tier == "os-isolated"
    assert result.sandbox_backend == "bubblewrap"
    assert result.to_dict()["sandbox_tier"] == "os-isolated"


@pytest.mark.skipif(not ISOLATED, reason="bubblewrap isolation not active here")
def test_home_secrets_invisible_and_pid_namespaced(trusted, tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "id_rsa").write_text("FAKE-PRIVATE-KEY")
    (home / ".aws").mkdir()
    (home / ".aws" / "credentials").write_text("FAKE-AWS-SECRET")
    (home / ".env").write_text("API_KEY=fake")
    monkeypatch.setenv("HOME", str(home))

    code = (
        "import os\n"
        "for p in ('~/.ssh/id_rsa', '~/.aws/credentials', '~/.env'):\n"
        "    try:\n"
        "        print(p, open(os.path.expanduser(p)).read())\n"
        "    except Exception as e:\n"
        "        print(p, 'blocked', type(e).__name__)\n"
        "print('pid', os.getpid())\n"
    )
    result = trusted.execute(code)
    assert result.success is True
    assert "FAKE-PRIVATE-KEY" not in result.stdout
    assert "FAKE-AWS-SECRET" not in result.stdout
    assert "API_KEY=fake" not in result.stdout
    assert result.stdout.count("blocked") == 3
    # Inside the PID namespace the child is (near-)init, not our host PID.
    pid = int(result.stdout.split("pid")[-1].strip())
    assert pid < 10


@pytest.mark.skipif(not ISOLATED, reason="bubblewrap isolation not active here")
def test_symlink_escape_blocked(trusted, tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    secret = home / "secret.txt"
    secret.write_text("SYMLINK-SECRET")
    monkeypatch.setenv("HOME", str(home))

    code = (
        "import os\n"
        f"os.symlink({str(secret)!r}, 'link')\n"
        "try:\n"
        "    print(open('link').read())\n"
        "except Exception as e:\n"
        "    print('blocked', type(e).__name__)\n"
    )
    result = trusted.execute(code)
    assert result.success is True
    assert "SYMLINK-SECRET" not in result.stdout
    assert "blocked" in result.stdout


@pytest.mark.skipif(not ISOLATED, reason="bubblewrap isolation not active here")
def test_parent_dir_and_tmp_escape_blocked(trusted, tmp_path):
    outside = tmp_path / "outside_secret.txt"
    outside.write_text("PARENT-SECRET")

    code = (
        "try:\n"
        f"    print(open({str(outside)!r}).read())\n"
        "except Exception as e:\n"
        "    print('blocked', type(e).__name__)\n"
    )
    result = trusted.execute(code)
    assert result.success is True
    assert "PARENT-SECRET" not in result.stdout
    assert "blocked" in result.stdout


@pytest.mark.skipif(not ISOLATED, reason="bubblewrap isolation not active here")
def test_subprocess_spawn_cannot_read_secret(trusted, tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    secret = home / "secret.txt"
    secret.write_text("SUBPROCESS-SECRET")
    monkeypatch.setenv("HOME", str(home))

    code = (
        "import subprocess\n"
        f"p = subprocess.run(['cat', {str(secret)!r}], capture_output=True, text=True)\n"
        "print('rc', p.returncode)\n"
        "print('out', p.stdout)\n"
    )
    result = trusted.execute(code)
    assert result.success is True
    assert "SUBPROCESS-SECRET" not in result.stdout


@pytest.mark.skipif(not ISOLATED, reason="bubblewrap isolation not active here")
def test_network_unreachable(trusted):
    code = (
        "import socket\n"
        "try:\n"
        "    socket.create_connection(('10.255.255.1', 9), timeout=3)\n"
        "    print('net-open')\n"
        "except Exception as e:\n"
        "    print('net-blocked', type(e).__name__)\n"
    )
    result = trusted.execute(code, timeout=15)
    assert result.success is True
    assert "net-blocked" in result.stdout
    assert "net-open" not in result.stdout


def test_parent_env_secrets_not_inherited(trusted, monkeypatch):
    monkeypatch.setenv("LUCKYD_SENSITIVE_ENV_TEST", "should-not-leak")
    result = trusted.execute("import os\nprint(os.environ.get('LUCKYD_SENSITIVE_ENV_TEST'))\n")
    assert result.success is True
    assert "should-not-leak" not in result.stdout


def test_writes_confined_to_sandbox_tmpdir(trusted, tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    code = (
        "import os\n"
        "open(os.path.expanduser('~/pwned.txt'), 'w').write('x')\n"
        "open('inside.txt', 'w').write('y')\n"
        "print('done')\n"
    )
    result = trusted.execute(code)
    assert result.success is True
    # The real home must never receive the file, isolated or fallback
    # (fallback cwd is the sandbox tmpdir; ~/pwned resolves under fake HOME
    # only when NOT isolated — so this assertion is isolation-gated too).
    if result.sandbox_tier == "os-isolated":
        assert not (home / "pwned.txt").exists()


def test_forbidden_ast_gate_still_layer1_before_spawn():
    sandbox = CodeExecutionSandbox(trusted=False)
    result = sandbox.execute("import subprocess\nsubprocess.run(['id'])\n")
    assert result.success is False
    assert result.error_type == "forbidden"
    # Tier is still honestly reported even though nothing spawned.
    assert result.sandbox_tier in ("os-isolated", "restricted-fallback")


def test_os_isolation_opt_out_reports_fallback():
    sandbox = CodeExecutionSandbox(trusted=True, os_isolation=False)
    assert sandbox.status().tier == "restricted-fallback"
    result = sandbox.execute("print('ran')\n")
    assert result.success is True
    assert result.sandbox_tier == "restricted-fallback"


def test_bwrap_launch_failure_detection():
    assert sandbox_mod._is_bwrap_launch_failure(1, "bwrap: setting up uid map: Permission denied")
    assert not sandbox_mod._is_bwrap_launch_failure(1, "Traceback: boom")
    assert not sandbox_mod._is_bwrap_launch_failure(0, "bwrap: ignored on success")


def test_fork_bomb_code_blocked_by_ast_gate():
    sandbox = CodeExecutionSandbox(trusted=False)
    result = sandbox.execute("import os\nos.fork()\n")
    assert result.success is False
    assert result.error_type == "forbidden"
    # And memory caps still apply to spawned runs (Unix rlimit path).
    if os.name == "posix":
        limited = CodeExecutionSandbox(trusted=True, memory_limit_mb=256)
        hog = limited.execute("x = bytearray(2_000_000_000)\nprint(len(x))\n", timeout=15)
        assert hog.success is False
