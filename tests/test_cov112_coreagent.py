"""Coverage tests for core.slash_commands / core.verify_loop / core.plugins.

Targets the clusters left by test_97_slash.py, test_verify_loop.py and
test_98_cli.py: slash dispatch for goal/steer/btw/key/sandbox/diff/
autocommit/verify error paths, verify-loop subprocess/timeout/TS/review/
render paths, and plugin discovery/state/error paths. Everything runs in
tmp_path with in-process fakes (no network, no display, no real user dirs).
"""

from __future__ import annotations

import asyncio
import gc
import importlib.util
import json
import sys
import types
import warnings
from pathlib import Path
from types import SimpleNamespace

import pytest

import core.slash_commands as sc
from core import credentials, plugins, verify_loop

# ── shared fixtures / helpers ────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _preserve_verify_state(monkeypatch):
    """Restore verify_loop globals + env so tests cannot leak state."""
    old_enabled, old_review = verify_loop._enabled, verify_loop._review_enabled
    monkeypatch.delenv("LUCKYD_NO_VERIFY", raising=False)
    monkeypatch.delenv("LUCKYD_VERIFY_REVIEW", raising=False)
    verify_loop.set_enabled(True)
    verify_loop.set_review_enabled(False)
    yield
    verify_loop._enabled = old_enabled
    verify_loop._review_enabled = old_review


def _install_compaction(monkeypatch, maybe_compact):
    """Install a fake core.compaction module (maybe_compact=None omits it)."""
    import core as core_pkg

    mod = types.ModuleType("core.compaction")
    if maybe_compact is not None:
        mod.maybe_compact = maybe_compact  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "core.compaction", mod)
    monkeypatch.setattr(core_pkg, "compaction", mod, raising=False)
    return mod


# ── slash_commands: header parsing + discovery ───────────────────────────


@pytest.mark.parametrize(
    ("first_line", "expected"),
    [
        ("# /demo - does things", ("demo", "does things")),
        ("# demo - does things", ("demo", "does things")),
        ("## demo - does things", ("demo", "does things")),
        ("# demo", ("demo", "")),  # no " - " separator (else branch)
        ("# /demo - a - b", ("demo", "a - b")),  # split on first separator only
        ("plain - text", ("plain", "text")),
        ("", ("fallback", "")),
        ("#", ("fallback", "")),
    ],
)
def test_parse_header_variants(first_line, expected):
    assert sc._parse_header(first_line, "fallback") == expected


def test_discover_missing_commands_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "COMMANDS_DIR", tmp_path / "does-not-exist")
    assert sc.discover_commands() == {}
    # /init and /review fall back to the placeholder template (line 101).
    handled, response = sc.handle_slash("/init", None)
    assert handled and response == "(No init.md template found.)"
    handled, response = sc.handle_slash("/review check this", None)
    assert handled
    assert response == "(No review.md template found.)\n\n/review args: check this"


def test_discover_skips_unreadable_md_entries(tmp_path, monkeypatch):
    # A *directory* named *.md makes read_text raise OSError on every OS.
    (tmp_path / "broken.md").mkdir()
    (tmp_path / "good.md").write_text("# /good - works\nbody {args}\n", encoding="utf-8")
    monkeypatch.setattr(sc, "COMMANDS_DIR", tmp_path)
    commands = sc.discover_commands()
    assert list(commands) == ["good"]
    assert commands["good"]["description"] == "works"


def test_discover_files_without_headers(tmp_path, monkeypatch):
    (tmp_path / "plain.md").write_text("just a body\n{args}\n", encoding="utf-8")
    (tmp_path / "empty.md").write_text("", encoding="utf-8")
    (tmp_path / "notitle.md").write_text("# only-a-title\nbody\n", encoding="utf-8")
    monkeypatch.setattr(sc, "COMMANDS_DIR", tmp_path)
    commands = sc.discover_commands()
    assert commands["plain"]["description"] == ""
    assert commands["empty"]["template"] == ""
    assert commands["notitle"]["description"] == ""
    # Empty descriptions render without the " — ..." suffix in /help.
    _, help_text = sc.handle_slash("/help", None)
    assert "  /plain\n" in help_text + "\n"
    assert "/notitle" in help_text


def test_list_commands_builtin_description_override_rules(tmp_path, monkeypatch):
    (tmp_path / "help.md").write_text("# /help - Custom help text\nx\n", encoding="utf-8")
    (tmp_path / "compact.md").write_text("# /compact\nx\n", encoding="utf-8")
    monkeypatch.setattr(sc, "COMMANDS_DIR", tmp_path)
    listed = dict(sc.list_commands())
    assert listed["help"] == "Custom help text"  # discovered description wins
    # Empty discovered description keeps the built-in text.
    assert listed["compact"] == sc.BUILTIN_COMMANDS["compact"]


def test_handle_slash_parsing_edges():
    assert sc.handle_slash("", None) == (False, None)
    assert sc.handle_slash("   ", None) == (False, None)
    assert sc.handle_slash("hello /help", None) == (False, None)
    handled, response = sc.handle_slash("  /HELP  ", None)
    assert handled and response.startswith("Available slash commands:")
    handled, response = sc.handle_slash("/ReSuMe", None)
    assert handled and "Usage" in response


# ── slash_commands: compact ──────────────────────────────────────────────


def test_compact_module_without_maybe_compact(monkeypatch):
    _install_compaction(monkeypatch, None)
    handled, response = sc.handle_slash("/compact", object())
    assert handled and "has no maybe_compact" in response


def test_compact_sync_results(monkeypatch):
    _install_compaction(monkeypatch, lambda agent: True)
    assert sc.handle_slash("/compact", object())[1] == "Compaction complete."
    _install_compaction(monkeypatch, lambda agent: False)
    assert sc.handle_slash("/compact", object())[1] == "No compaction needed yet."


def test_compact_sync_exception_is_reported(monkeypatch):
    def boom(agent):
        raise RuntimeError("summarizer down")

    _install_compaction(monkeypatch, boom)
    handled, response = sc.handle_slash("/compact", object())
    assert handled and response == "Compaction failed: summarizer down."


def test_compact_async_driven_without_running_loop(monkeypatch):
    async def maybe(agent):
        return True

    _install_compaction(monkeypatch, maybe)
    handled, response = sc.handle_slash("/compact", object())
    assert handled and response == "Compaction complete."


def test_compact_async_exception_is_reported(monkeypatch):
    async def maybe(agent):
        raise RuntimeError("async boom")

    _install_compaction(monkeypatch, maybe)
    handled, response = sc.handle_slash("/compact", object())
    assert handled and response == "Compaction failed: async boom."


async def test_compact_deferred_when_loop_running(monkeypatch):
    async def maybe(agent):
        return True

    _install_compaction(monkeypatch, maybe)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        handled, response = sc.handle_slash("/compact", object())
        gc.collect()
    assert handled and response == "COMPACT_DEFERRED"
    # The deferred coroutine is closed before returning, so dropping it
    # must NOT surface a "never awaited" RuntimeWarning at GC time.
    assert not any("never awaited" in str(w.message) for w in caught)


# ── slash_commands: resume / goal / steer / btw ──────────────────────────


def test_resume_restore_exception_and_unsupported_agent():
    class Exploding:
        def restore_session(self, session_id):
            raise RuntimeError("no such session")

    handled, response = sc.handle_slash("/resume abc", Exploding())
    assert handled and response == "Could not restore session 'abc': no such session."
    handled, response = sc.handle_slash("/resume abc", None)
    assert handled and "not supported" in response


def test_goal_dispatch_variants():
    # No agent / no store / store without handle_command.
    assert "not supported" in sc.handle_slash("/goal ship it", None)[1]
    assert "not supported" in sc.handle_slash("/goal x", SimpleNamespace(goals=object()))[1]

    class Store:
        def handle_command(self, args):
            return 42 if args == "count" else f"goal:{args}"

    agent = SimpleNamespace(goals=Store())
    assert sc.handle_slash("/goal ship it", agent)[1] == "goal:ship it"
    assert sc.handle_slash("/goal count", agent)[1] == "42"  # str() coercion

    class BadStore:
        def handle_command(self, args):
            raise ValueError("bad goal")

    handled, response = sc.handle_slash("/goal x", SimpleNamespace(goals=BadStore()))
    assert handled and response == "Could not update goal: bad goal."


def test_steer_dispatch_variants():
    assert "not supported" in sc.handle_slash("/steer go", None)[1]
    agent = SimpleNamespace(steer=lambda text: f"steered:{text}")
    assert "Usage" in sc.handle_slash("/steer", agent)[1]
    assert sc.handle_slash("/steer faster", agent)[1] == "steered:faster"

    def boom(text):
        raise RuntimeError("no channel")

    handled, response = sc.handle_slash("/steer go", SimpleNamespace(steer=boom))
    assert handled and response == "Could not steer: no channel."


def test_btw_dispatch_variants():
    assert "not supported" in sc.handle_slash("/btw later", None)[1]
    agent = SimpleNamespace(queue=lambda text: f"queued:{text}")
    assert "Usage" in sc.handle_slash("/btw", agent)[1]
    assert sc.handle_slash("/btw remind me", agent)[1] == "queued:remind me"

    def boom(text):
        raise RuntimeError("queue full")

    handled, response = sc.handle_slash("/btw x", SimpleNamespace(queue=boom))
    assert handled and response == "Could not queue follow-up: queue full."


# ── slash_commands: key / keys ───────────────────────────────────────────


def test_keys_empty_and_listing_variants(monkeypatch, tmp_path):
    fake_env = tmp_path / "shared.env"
    monkeypatch.setattr(credentials, "configured", lambda: [])
    monkeypatch.setattr(credentials, "user_env_path", lambda: fake_env)
    handled, response = sc.handle_slash("/keys", None)
    assert handled and response == "No API keys saved yet. Use: /key <provider> <key>"

    rows = [
        {
            "provider": "openrouter",
            "env_var": "OPENROUTER_API_KEY",
            "masked": "sk-…1234",
            "shared_label": "same key as openai",
        },
        {"provider": "anthropic", "env_var": "ANTHROPIC_API_KEY", "masked": "sk-…9999"},
    ]
    monkeypatch.setattr(credentials, "configured", lambda: rows)
    for command in ("/keys", "/key list", "/key LS"):
        handled, response = sc.handle_slash(command, None)
        assert handled and "Providers with a saved API key:" in response
        assert "same key as openai" in response  # shared_label branch
        assert "anthropic" in response and "sk-…9999" in response
        assert f"file: {fake_env}" in response


def test_key_save_and_usage_variants(monkeypatch):
    monkeypatch.setattr(credentials, "key_providers", lambda: ["openrouter", "anthropic"])
    handled, response = sc.handle_slash("/key openrouter", None)
    assert handled
    assert response == "Usage: /key <provider> <key>\nProviders: openrouter, anthropic"

    seen = {}

    def fake_set(provider, key):
        seen["call"] = (provider, key)
        return {}  # no "message" key -> default text

    monkeypatch.setattr(credentials, "set_api_key", fake_set)
    handled, response = sc.handle_slash("/key openrouter my-key", None)
    assert handled and response == "Could not save the key."
    assert seen["call"] == ("openrouter", "my-key")

    monkeypatch.setattr(credentials, "set_api_key", lambda p, k: {"message": f"Saved {p}."})
    assert sc.handle_slash("/key anthropic k", None)[1] == "Saved anthropic."


# ── slash_commands: diff / autocommit (mocked tracker) ───────────────────


class _FakeTracker:
    def __init__(self):
        self.calls = []

    def diff_view(self, cwd):
        self.calls.append(("diff_view", cwd))
        return "DIFFVIEW"

    def set_enabled(self, value, cwd):
        self.calls.append(("set_enabled", value, cwd))
        return f"set:{value}"

    def status(self):
        self.calls.append(("status",))
        return "STATUS"


def test_diff_and_autocommit_dispatch(monkeypatch):
    import core.git_workflow as gw

    tracker = _FakeTracker()
    monkeypatch.setattr(gw, "get_autocommit", lambda: tracker)
    assert sc.handle_slash("/diff", None) == (True, "DIFFVIEW")
    assert sc.handle_slash("/autocommit on", None)[1] == "set:True"
    assert sc.handle_slash("/autocommit YES", None)[1] == "set:True"
    assert sc.handle_slash("/autocommit off", None)[1] == "set:False"
    assert sc.handle_slash("/autocommit 0", None)[1] == "set:False"
    assert sc.handle_slash("/autocommit", None)[1] == "STATUS"
    assert sc.handle_slash("/autocommit bogus", None)[1] == "STATUS"
    assert tracker.calls[0] == ("diff_view", ".")


def test_diff_and_autocommit_failures(monkeypatch):
    import core.git_workflow as gw

    def boom():
        raise RuntimeError("git gone")

    monkeypatch.setattr(gw, "get_autocommit", boom)
    assert sc.handle_slash("/diff", None)[1] == "/diff failed: git gone."
    assert sc.handle_slash("/autocommit on", None)[1] == "/autocommit failed: git gone."


# ── slash_commands: sandbox ──────────────────────────────────────────────


class _FakeSandboxPolicy:
    def __init__(self):
        self.mode = "workspace-write"
        self.roots = ["ws-root"]
        self.network = {"enabled": False, "allowed_domains": [], "denied_domains": []}
        self.calls = []

    def set_mode(self, mode):
        self.calls.append(("set_mode", mode))
        self.mode = mode

    def set_network(self, enabled):
        self.calls.append(("set_network", enabled))
        self.network["enabled"] = enabled

    def allow_domain(self, domain):
        self.calls.append(("allow_domain", domain))
        self.network["allowed_domains"].append(domain)

    def deny_domain(self, domain):
        self.calls.append(("deny_domain", domain))
        self.network["denied_domains"].append(domain)

    def add_root(self, root):
        self.calls.append(("add_root", root))
        self.roots.append(root)

    def remove_root(self, root):
        self.calls.append(("remove_root", root))
        self.roots.remove(root)


@pytest.fixture
def fake_sandbox(monkeypatch):
    import core.sandbox_policy as sp

    policy = _FakeSandboxPolicy()
    monkeypatch.setattr(sp, "get_sandbox_policy", lambda: policy)
    return policy


def test_sandbox_status_default_and_populated(fake_sandbox):
    handled, response = sc.handle_slash("/sandbox", None)
    assert handled and "mode: workspace-write" in response
    assert "network: off" in response and "— | deny: —" in response

    fake_sandbox.set_network(True)
    fake_sandbox.allow_domain("pypi.org")
    fake_sandbox.deny_domain("evil.example")
    fake_sandbox.add_root("extra-root")
    _, response = sc.handle_slash("/sandbox status", None)
    assert "network: on (allow: pypi.org | deny: evil.example)" in response
    assert "ws-root, extra-root" in response


@pytest.mark.parametrize("mode", ["read-only", "workspace-write", "full-access"])
def test_sandbox_set_mode(fake_sandbox, mode):
    handled, response = sc.handle_slash(f"/sandbox {mode}", None)
    assert handled and response == f"Sandbox mode set to {mode}."
    assert fake_sandbox.mode == mode


def test_sandbox_network_and_domain_root_ops(fake_sandbox):
    assert "network enabled" in sc.handle_slash("/sandbox network on", None)[1]
    assert fake_sandbox.network["enabled"] is True
    assert "network disabled" in sc.handle_slash("/sandbox network OFF", None)[1]
    assert fake_sandbox.network["enabled"] is False
    assert sc.handle_slash("/sandbox network", None)[1] == "Usage: /sandbox network on|off"
    assert "Usage" in sc.handle_slash("/sandbox network maybe", None)[1]

    response = sc.handle_slash("/sandbox allow-domain a.example b.example", None)[1]
    assert response == "Allowed domain(s): a.example b.example"
    assert sc.handle_slash("/sandbox deny-domain x.example", None)[1] == (
        "Denied domain(s): x.example"
    )
    assert sc.handle_slash("/sandbox add-root /tmp/r1", None)[1] == (
        "Added workspace root(s): /tmp/r1"
    )
    assert sc.handle_slash("/sandbox remove-root /tmp/r1", None)[1] == (
        "Removed workspace root(s): /tmp/r1"
    )
    # Subcommands that need an operand fall through to the usage text.
    for text in ("/sandbox allow-domain", "/sandbox add-root", "/sandbox frobnicate"):
        assert sc.handle_slash(text, None)[1].startswith("Usage: /sandbox status")


def test_sandbox_failure_is_reported(monkeypatch):
    import core.sandbox_policy as sp

    def boom():
        raise RuntimeError("policy unreadable")

    monkeypatch.setattr(sp, "get_sandbox_policy", boom)
    assert sc.handle_slash("/sandbox status", None)[1] == ("/sandbox failed: policy unreadable.")


# ── slash_commands: verify dispatch extras ───────────────────────────────


def test_verify_status_variants_and_failure(monkeypatch):
    verify_loop.set_enabled(True)
    verify_loop.set_review_enabled(True)
    handled, response = sc.handle_slash("/verify whatever", None)
    assert handled and "Verify loop is enabled." in response
    assert "Independent reviewer is enabled" in response

    monkeypatch.setenv("LUCKYD_NO_VERIFY", "1")
    handled, response = sc.handle_slash("/verify status", None)
    assert "disabled (LUCKYD_NO_VERIFY=1 forces it off)" in response

    monkeypatch.delenv("LUCKYD_NO_VERIFY")
    monkeypatch.setattr(
        verify_loop, "set_enabled", lambda v: (_ for _ in ()).throw(RuntimeError("flag stuck"))
    )
    assert sc.handle_slash("/verify on", None)[1] == "/verify failed: flag stuck."


def test_verify_alias_values_stay_on_same_branches():
    for alias in ("1", "true", "yes"):
        assert "ENABLED" in sc.handle_slash(f"/verify {alias}", None)[1]
        assert verify_loop.is_enabled() and verify_loop.is_review_enabled()
    for alias in ("review yes", "review true", "review 1"):
        assert "REVIEWER enabled" in sc.handle_slash(f"/verify {alias}", None)[1]
    for alias in ("0", "false", "no"):
        assert "DISABLED" in sc.handle_slash(f"/verify {alias}", None)[1]
        assert not verify_loop.is_enabled()
    verify_loop.set_enabled(True)
    for alias in ("review 0", "review false", "review no"):
        assert "REVIEWER disabled" in sc.handle_slash(f"/verify {alias}", None)[1]


# ── verify_loop: enable flags ────────────────────────────────────────────


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes", "on", " Yes "])
def test_is_enabled_env_opt_out_values(monkeypatch, value):
    monkeypatch.setenv("LUCKYD_NO_VERIFY", value)
    verify_loop.set_enabled(True)
    assert verify_loop.is_enabled() is False


@pytest.mark.parametrize("value", ["0", "false", "off", "", "banana"])
def test_is_enabled_env_non_opt_out_values(monkeypatch, value):
    monkeypatch.setenv("LUCKYD_NO_VERIFY", value)
    verify_loop.set_enabled(True)
    assert verify_loop.is_enabled() is True
    verify_loop.set_enabled(False)
    assert verify_loop.is_enabled() is False


def test_set_enabled_coerces_truthiness():
    verify_loop.set_enabled(1)
    assert verify_loop._enabled is True
    verify_loop.set_enabled("")
    assert verify_loop._enabled is False
    verify_loop.set_review_enabled("x")
    assert verify_loop._review_enabled is True


@pytest.mark.parametrize(
    ("env", "session", "expected"),
    [
        ("1", False, True),  # env opt-in wins over session off
        ("on", False, True),
        ("0", True, False),  # env opt-out wins over session on
        ("off", True, False),
        ("banana", True, True),  # unrecognized env falls back to session
        ("banana", False, False),
    ],
)
def test_is_review_enabled_precedence(monkeypatch, env, session, expected):
    monkeypatch.setenv("LUCKYD_VERIFY_REVIEW", env)
    verify_loop.set_enabled(True)
    verify_loop.set_review_enabled(session)
    assert verify_loop.is_review_enabled() is expected


def test_is_code_file_case_and_types():
    assert verify_loop.is_code_file("A.PY")
    assert verify_loop.is_code_file(Path("b.TsX"))
    assert verify_loop.is_code_file("c.mjs")
    assert not verify_loop.is_code_file("no-extension")
    assert not verify_loop.is_code_file("archive.py.txt")


# ── verify_loop: _run_cmd plumbing ───────────────────────────────────────


class _FakeProc:
    def __init__(self, out=b"", returncode=0, hang=False):
        self._out = out
        self.returncode = returncode
        self._hang = hang
        self.killed = False

    async def communicate(self):
        if self._hang:
            await asyncio.Event().wait()  # only wait_for(timeout) ends this
        return self._out, b""

    def kill(self):
        self.killed = True


async def test_run_cmd_spawn_failure(monkeypatch):
    async def fake_exec(*args, **kwargs):
        raise OSError("no such binary")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    code, out = await verify_loop._run_cmd(["missing-prog"], timeout=5)
    assert code == 127 and "could not run missing-prog" in out


async def test_run_cmd_timeout_kills_process(monkeypatch):
    proc = _FakeProc(hang=True)

    async def fake_exec(*args, **kwargs):
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    code, out = await verify_loop._run_cmd(["slow-prog"], timeout=0.05)
    assert (code, out) == (124, "timed out")
    assert proc.killed is True


async def test_run_cmd_resolves_via_which_and_decodes(monkeypatch):
    seen = {}

    async def fake_exec(*args, **kwargs):
        seen["args"] = args
        seen["kwargs"] = kwargs
        return _FakeProc(out="héllo".encode() + b"\xff", returncode=3)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(verify_loop.shutil, "which", lambda cmd: "/resolved/" + cmd)
    code, out = await verify_loop._run_cmd(["tool", "check"], timeout=5, cwd=Path("/tmp"))
    assert seen["args"] == ("/resolved/tool", "check")  # which() resolution applied
    assert code == 3
    assert "héllo" in out and "�" in out  # errors="replace" decoding


# ── verify_loop: lint leg ────────────────────────────────────────────────


def _find_spec_for(monkeypatch, present: str):
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name=None, package=None: object() if name == present else None,
    )


async def test_lint_leg_skipped_without_ruff(tmp_path, monkeypatch):
    _find_spec_for(monkeypatch, "mypy")  # ruff absent
    result = await verify_loop._lint_leg(tmp_path / "m.py")
    assert result == {"state": "skipped", "note": "ruff not installed"}


async def test_lint_leg_unreadable_file(tmp_path, monkeypatch):
    _find_spec_for(monkeypatch, "ruff")
    result = await verify_loop._lint_leg(tmp_path / "gone.py")
    assert result == {"state": "error", "note": "unreadable file"}


async def test_lint_leg_autofix_then_clean(tmp_path, monkeypatch):
    _find_spec_for(monkeypatch, "ruff")
    target = tmp_path / "dirty.py"
    target.write_text("import os\n\nx = 1\n", encoding="utf-8")
    calls = []

    async def fake_run(args, timeout, cwd=None):
        calls.append(args)
        if len(calls) == 1:  # the --fix pass cleans the file
            target.write_text("x = 1\n", encoding="utf-8")
            return 1, "fixed"
        return 0, ""

    monkeypatch.setattr(verify_loop, "_run_cmd", fake_run)
    result = await verify_loop._lint_leg(target)
    assert result == {"state": "clean", "autofixed": True, "issues": []}
    # Fix pass changed the file (code 1) -> second cycle runs (code 0 -> break),
    # then the final clean check: 3 calls total.
    assert len(calls) == 3


async def test_lint_leg_file_vanishes_mid_fix(tmp_path, monkeypatch):
    _find_spec_for(monkeypatch, "ruff")
    target = tmp_path / "vanish.py"
    target.write_text("x = 1\n", encoding="utf-8")
    calls = []

    async def fake_run(args, timeout, cwd=None):
        calls.append(args)
        if len(calls) == 1:
            target.unlink()  # read_bytes after the fix pass now fails -> break
            return 1, ""
        return 2, "vanish.py:1:1: F401 unused import\nFound 1 error.\n[see-rule]\n"

    monkeypatch.setattr(verify_loop, "_run_cmd", fake_run)
    result = await verify_loop._lint_leg(target)
    assert result["state"] == "issues"
    assert result["autofixed"] is False
    assert result["issues"] == ["vanish.py:1:1: F401 unused import"]  # Found/[ filtered


async def test_lint_leg_issues_capped(tmp_path, monkeypatch):
    _find_spec_for(monkeypatch, "ruff")
    target = tmp_path / "many.py"
    target.write_text("x = 1\n", encoding="utf-8")
    body = "\n".join(f"many.py:{i}:1: E{i} issue" for i in range(1, 15))

    async def fake_run(args, timeout, cwd=None):
        return 1, body

    monkeypatch.setattr(verify_loop, "_run_cmd", fake_run)
    result = await verify_loop._lint_leg(target)
    assert result["state"] == "issues"
    assert len(result["issues"]) == verify_loop._MAX_ISSUES


# ── verify_loop: types leg (mypy) ────────────────────────────────────────


async def test_types_leg_mypy_not_installed(tmp_path, monkeypatch):
    _find_spec_for(monkeypatch, "ruff")  # mypy absent
    result = await verify_loop._types_leg(tmp_path / "m.py")
    assert result == {"state": "skipped", "note": "mypy not installed"}


async def test_types_leg_mypy_timeout(tmp_path, monkeypatch):
    _find_spec_for(monkeypatch, "mypy")
    target = tmp_path / "m.py"
    target.write_text("x = 1\n", encoding="utf-8")

    async def fake_run(args, timeout, cwd=None):
        assert "--follow-imports=silent" in args
        return 124, ""

    monkeypatch.setattr(verify_loop, "_run_cmd", fake_run)
    result = await verify_loop._types_leg(target)
    assert result == {"state": "error", "note": "mypy timed out"}


async def test_types_leg_mypy_output_parsing(tmp_path, monkeypatch):
    _find_spec_for(monkeypatch, "mypy")
    target = tmp_path / "m.py"
    target.write_text("x = 1\n", encoding="utf-8")
    output = "\n".join(
        [
            "Success: no issues found",  # noise: skipped
            "m.py:3:5: error: bad type",  # with column
            "m.py:7: warning: no column here",  # column defaults to 1
            "garbage line",
            *[f"m.py:{i}: error: e{i}" for i in range(10, 20)],
        ]
    )

    async def fake_run(args, timeout, cwd=None):
        return 1, output

    monkeypatch.setattr(verify_loop, "_run_cmd", fake_run)
    result = await verify_loop._types_leg(target)
    assert result["engine"] == "mypy" and result["state"] == "issues"
    assert result["issues"][0] == "3:5 error: bad type"
    assert result["issues"][1] == "7:1 warning: no column here"
    assert len(result["issues"]) == verify_loop._MAX_ISSUES

    async def clean_run(args, timeout, cwd=None):
        return 0, "Success: no issues found"

    monkeypatch.setattr(verify_loop, "_run_cmd", clean_run)
    result = await verify_loop._types_leg(target)
    assert result == {"engine": "mypy", "state": "clean", "issues": []}


# ── verify_loop: types leg (TS via lsp_diagnostics) ──────────────────────


def _install_fake_lsp(monkeypatch, diagnose):
    mod = types.ModuleType("tools.lsp_diagnostics")
    mod.diagnose_file = diagnose  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "tools.lsp_diagnostics", mod)
    return mod


async def test_types_leg_ts_diagnose_raises(tmp_path, monkeypatch):
    async def diagnose(path):
        raise RuntimeError("tsc exploded")

    _install_fake_lsp(monkeypatch, diagnose)
    result = await verify_loop._types_leg(tmp_path / "a.ts")
    assert result["state"] == "error"
    assert result["note"] == "diagnose_file failed: tsc exploded"


async def test_types_leg_ts_unavailable_and_clean(tmp_path, monkeypatch):
    async def unavailable(path):
        return {"state": "unavailable", "error": "no tsc on PATH"}

    _install_fake_lsp(monkeypatch, unavailable)
    result = await verify_loop._types_leg(tmp_path / "a.ts")
    assert result == {"state": "skipped", "note": "no tsc on PATH"}

    async def clean(path):
        return {"state": "ready"}  # no engine/diagnostics keys at all

    _install_fake_lsp(monkeypatch, clean)
    result = await verify_loop._types_leg(tmp_path / "a.tsx")
    assert result == {"engine": "tsc", "state": "clean", "issues": []}


async def test_types_leg_ts_issues_stringified_and_capped(tmp_path, monkeypatch):
    async def dirty(path):
        return {
            "state": "ready",
            "engine": "tsc",
            "diagnostics": [404, *[f"err-{i}" for i in range(12)]],
        }

    _install_fake_lsp(monkeypatch, dirty)
    result = await verify_loop._types_leg(tmp_path / "a.js")
    assert result["state"] == "issues" and result["engine"] == "tsc"
    assert result["issues"][0] == "404"  # str(d) coercion
    assert len(result["issues"]) == verify_loop._MAX_ISSUES


# ── verify_loop: tests leg + discovery stop rule ─────────────────────────


def _project_with_tests(tmp_path: Path) -> tuple[Path, Path]:
    proj = tmp_path / "proj"
    (proj / "tests").mkdir(parents=True)
    (proj / "tests" / "test_widget.py").write_text("def test_x():\n    pass\n", encoding="utf-8")
    (proj / "widget.py").write_text("x = 1\n", encoding="utf-8")
    return proj, proj / "widget.py"


async def test_tests_leg_non_python_and_no_matches(tmp_path):
    assert (await verify_loop._tests_leg(tmp_path / "a.ts"))["state"] == "skipped"
    result = await verify_loop._tests_leg(tmp_path / "lonely.py")
    assert result["state"] == "skipped" and "no matching tests" in result["note"]


def test_find_affected_tests_stops_at_first_tests_dir(tmp_path):
    # Innermost tests/ wins even when it has no match for the stem: the walk
    # must not continue to a parent project's tests/.
    outer = tmp_path / "outer"
    (outer / "tests").mkdir(parents=True)
    (outer / "tests" / "test_deep.py").write_text("def test_x():\n    pass\n", encoding="utf-8")
    inner = outer / "inner"
    (inner / "tests").mkdir(parents=True)
    src = inner / "src"
    src.mkdir()
    assert verify_loop.find_affected_tests(src / "deep.py") == []


async def test_tests_leg_timeout(tmp_path, monkeypatch):
    _, target = _project_with_tests(tmp_path)

    async def fake_run(args, timeout, cwd=None):
        assert "-m" in args and "pytest" in args
        return 124, ""

    monkeypatch.setattr(verify_loop, "_run_cmd", fake_run)
    result = await verify_loop._tests_leg(target)
    assert result["state"] == "error" and result["files"] == ["test_widget.py"]


async def test_tests_leg_no_tests_collected(tmp_path, monkeypatch):
    _, target = _project_with_tests(tmp_path)

    async def fake_run(args, timeout, cwd=None):
        return 5, "collected 0 items\nno tests ran"

    monkeypatch.setattr(verify_loop, "_run_cmd", fake_run)
    result = await verify_loop._tests_leg(target)
    assert result["state"] == "skipped" and "collected no tests" in result["note"]


async def test_tests_leg_pass_and_fail_parsing(tmp_path, monkeypatch):
    _, target = _project_with_tests(tmp_path)
    failed_lines = [f"FAILED tests/test_widget.py::t{i}" for i in range(8)]
    body = "\n".join([*failed_lines, "8 failed, 1 passed in 0.1s"])

    async def fake_run(args, timeout, cwd=None):
        return 1, body

    monkeypatch.setattr(verify_loop, "_run_cmd", fake_run)
    result = await verify_loop._tests_leg(target)
    assert result["state"] == "failed"
    assert result["summary"] == "8 failed, 1 passed in 0.1s"
    assert len(result["failures"]) == verify_loop._MAX_FAILURES  # capped

    async def ok_run(args, timeout, cwd=None):
        return 0, "noise\n1 passed in 0.2s"

    monkeypatch.setattr(verify_loop, "_run_cmd", ok_run)
    result = await verify_loop._tests_leg(target)
    assert result["state"] == "passed" and result["summary"] == "1 passed in 0.2s"


# ── verify_loop: diff-for-review plumbing ────────────────────────────────


def _git_fake_run(monkeypatch, outputs):
    calls = []

    def fake_run(args, **kwargs):
        calls.append(list(args))
        out = outputs.pop(0) if outputs else ""
        if isinstance(out, BaseException):
            raise out
        return SimpleNamespace(stdout=out)

    monkeypatch.setattr(verify_loop.shutil, "which", lambda cmd: "git-fake")
    monkeypatch.setattr(verify_loop.subprocess, "run", fake_run)
    return calls


def test_diff_working_tree_branch_and_truncation(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    target = tmp_path / "mod.py"
    target.write_text("x = 1\n", encoding="utf-8")
    monkeypatch.setattr(verify_loop, "_MAX_DIFF_CHARS", 5)
    calls = _git_fake_run(monkeypatch, ["diff-body-here"])
    assert verify_loop._diff_for_review(target) == "diff-"
    assert calls[0][1] == "diff"


def test_diff_head_branch_when_edit_already_committed(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    target = tmp_path / "mod.py"
    target.write_text("x = 1\n", encoding="utf-8")
    calls = _git_fake_run(monkeypatch, ["", "committed-diff"])
    assert verify_loop._diff_for_review(target) == "committed-diff"
    assert calls[1][1:3] == ["diff", "HEAD~1"]


def test_diff_fallbacks_to_full_file(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    target = tmp_path / "mod.py"
    target.write_text("content-here\n", encoding="utf-8")
    # Both git diffs empty -> full content as a new file.
    _git_fake_run(monkeypatch, ["", ""])
    assert verify_loop._diff_for_review(target) == "(new file: mod.py)\ncontent-here\n"
    # git explodes -> exception swallowed, same fallback.
    _git_fake_run(monkeypatch, [RuntimeError("git died")])
    assert verify_loop._diff_for_review(target) == "(new file: mod.py)\ncontent-here\n"
    # No git binary -> fallback without invoking git at all.
    monkeypatch.setattr(verify_loop.shutil, "which", lambda cmd: None)
    assert verify_loop._diff_for_review(target).startswith("(new file: mod.py)")


def test_diff_no_git_root_and_git_root_discovery(tmp_path):
    target = tmp_path / "outer" / "mod.py"
    target.parent.mkdir(parents=True)
    target.write_text("v = 2\n", encoding="utf-8")
    assert verify_loop._git_root(target) is None
    (tmp_path / "outer" / ".git").mkdir()
    assert verify_loop._git_root(target) == tmp_path / "outer"
    # Unreadable/missing file reads as empty, never raises.
    assert verify_loop._full_as_new(tmp_path / "missing.py") == ""


# ── verify_loop: review leg ──────────────────────────────────────────────


async def test_review_leg_empty_diff_skipped(tmp_path):
    result = await verify_loop._review_leg(tmp_path / "missing.py", reviewer=None)
    assert result["state"] == "skipped"  # reviewer-None branch first

    async def reviewer(diff):
        return "VERDICT: OK"

    result = await verify_loop._review_leg(tmp_path / "missing.py", reviewer=reviewer)
    assert result == {"state": "skipped", "note": "no diff/content available to review"}


async def test_review_leg_timeout_and_failure(tmp_path, monkeypatch):
    target = tmp_path / "m.py"
    target.write_text("x = 1\n", encoding="utf-8")
    monkeypatch.setattr(verify_loop, "_REVIEW_TIMEOUT", 0.05)

    async def hangs(diff):
        await asyncio.Event().wait()
        return "never"

    result = await verify_loop._review_leg(target, reviewer=hangs)
    assert result == {"state": "error", "note": "independent review timed out"}

    async def boom(diff):
        raise RuntimeError("channel down")

    result = await verify_loop._review_leg(target, reviewer=boom)
    assert result["state"] == "error" and "reviewer failed: channel down" in result["note"]


async def test_review_leg_ok_truncates_and_coerces(tmp_path, monkeypatch):
    target = tmp_path / "m.py"
    target.write_text("x = 1\n", encoding="utf-8")
    seen = {}

    async def reviewer(diff):
        seen["diff"] = diff
        return "v" * 5000

    result = await verify_loop._review_leg(target, reviewer=reviewer)
    assert result["state"] == "ok"
    assert len(result["verdict"]) == verify_loop._MAX_VERDICT_CHARS
    assert "x = 1" in seen["diff"]

    async def returns_none(diff):
        return None

    result = await verify_loop._review_leg(target, reviewer=returns_none)
    assert result == {"state": "ok", "verdict": ""}


# ── verify_loop: run_verify_loop orchestration ───────────────────────────


def _patch_legs(monkeypatch, *, lint=None, types_=None, tests=None, review=None):
    async def fake_lint(path):
        return lint if lint is not None else {"state": "clean"}

    async def fake_types(path):
        return types_ if types_ is not None else {"state": "clean", "engine": "mypy"}

    async def fake_tests(path):
        return tests if tests is not None else {"state": "passed", "files": []}

    async def fake_review(path, reviewer):
        return review if review is not None else {"state": "ok", "verdict": "done"}

    monkeypatch.setattr(verify_loop, "_lint_leg", fake_lint)
    monkeypatch.setattr(verify_loop, "_types_leg", fake_types)
    monkeypatch.setattr(verify_loop, "_tests_leg", fake_tests)
    monkeypatch.setattr(verify_loop, "_review_leg", fake_review)


async def test_run_loop_missing_and_non_code_files(tmp_path):
    report = await verify_loop.run_verify_loop(tmp_path / "gone.py")
    assert report["skipped"] == "file not found"
    notes = tmp_path / "notes.md"
    notes.write_text("hi\n", encoding="utf-8")
    report = await verify_loop.run_verify_loop(notes)
    assert report["skipped"] == "not a code file"


async def test_run_loop_ts_branch_skips_py_legs(tmp_path, monkeypatch):
    _patch_legs(monkeypatch, types_={"state": "issues", "engine": "tsc", "issues": ["e"]})
    target = tmp_path / "a.ts"
    target.write_text("let x = 1\n", encoding="utf-8")
    report = await verify_loop.run_verify_loop(target)
    assert "lint" not in report
    assert report["types"]["engine"] == "tsc"
    assert report["tests"]["state"] == "skipped"
    assert "no pytest leg" in report["tests"]["note"]


async def test_run_loop_python_branch_with_review_wiring(tmp_path, monkeypatch):
    _patch_legs(monkeypatch)
    target = tmp_path / "m.py"
    target.write_text("x = 1\n", encoding="utf-8")

    async def reviewer(diff):
        return "VERDICT: OK"

    verify_loop.set_review_enabled(True)
    report = await verify_loop.run_verify_loop(target, reviewer=reviewer)
    assert report["lint"]["state"] == "clean"
    assert report["review"] == {"state": "ok", "verdict": "done"}

    verify_loop.set_review_enabled(False)
    report = await verify_loop.run_verify_loop(target, reviewer=reviewer)
    assert "review" not in report  # opt-in off: no review key at all


async def test_run_loop_internal_error_fails_open(tmp_path, monkeypatch):
    async def exploding_lint(path):
        raise RuntimeError("x" * 300)

    monkeypatch.setattr(verify_loop, "_lint_leg", exploding_lint)
    target = tmp_path / "m.py"
    target.write_text("x = 1\n", encoding="utf-8")
    report = await verify_loop.run_verify_loop(target)
    assert len(report["internal_error"]) == 200
    assert "internal:" in verify_loop.render_report(report)


# ── verify_loop: render_report ───────────────────────────────────────────


def test_render_report_leg_states():
    report = {
        "file": "m.py",
        "lint": {"state": "issues", "autofixed": True, "issues": ["a", "b"]},
        "types": {"state": "issues", "engine": "mypy", "issues": ["t1"]},
        "tests": {"state": "failed", "files": ["test_m.py"], "failures": ["FAILED x"]},
        "review": {"state": "ok", "verdict": "notes\nVERDICT: SHIP IT"},
    }
    rendered = verify_loop.render_report(report)
    assert rendered.startswith("\n\n[verify] ")
    assert "ruff: 2 issue(s) remain — a; b" in rendered
    assert "mypy: 1 issue(s) — t1" in rendered
    assert "tests: FAILED (test_m.py) — FAILED x" in rendered
    assert "review (fresh-context): VERDICT: SHIP IT" in rendered


def test_render_report_fallback_states():
    report = {
        "lint": {"state": "skipped", "note": "ruff not installed"},
        "types": {"state": "error", "note": "mypy timed out", "engine": "mypy"},
        "tests": {"state": "passed", "files": ["test_m.py"]},  # no summary
        "review": {"state": "error", "note": "independent review timed out"},
    }
    rendered = verify_loop.render_report(report)
    assert "ruff: skipped: ruff not installed" in rendered
    assert "mypy: error: mypy timed out" in rendered
    assert "tests: passed (test_m.py)" in rendered  # summary defaults to 'passed'
    assert "review: independent review timed out" in rendered

    report["tests"] = {"state": "error", "note": "affected tests timed out"}
    report["review"] = {"state": "skipped", "note": "no independent reviewer available"}
    rendered = verify_loop.render_report(report)
    assert "tests: affected tests timed out" in rendered
    assert "review: no independent reviewer available" in rendered

    # Failed tests with no failure lines render an empty detail, not a crash.
    report["tests"] = {"state": "failed", "files": [], "failures": []}
    assert "tests: FAILED" in verify_loop.render_report(report)
    # Skipped tests state falls into the generic else branch.
    report["tests"] = {"state": "skipped", "note": "no matching tests found near the file"}
    assert "tests: no matching tests" in verify_loop.render_report(report)


def test_render_report_review_without_verdict_marker_and_empties():
    rendered = verify_loop.render_report(
        {"review": {"state": "ok", "verdict": "looks fine\nsecond line"}}
    )
    assert "review (fresh-context): looks fine" in rendered
    assert verify_loop.render_report({}) == ""
    assert verify_loop.render_report({"file": "m.py"}) == ""  # no legs -> no block
    assert verify_loop.render_report({"skipped": "verify loop disabled"}) == ""


# ── plugins: paths / names / state ───────────────────────────────────────


def test_plugin_paths_default_and_explicit(tmp_path):
    assert plugins.plugins_dir(tmp_path) == tmp_path / ".luckyd-code" / "plugins"
    assert plugins.plugins_state_file(tmp_path) == tmp_path / ".luckyd-code" / "plugins.json"
    assert plugins.plugins_dir().parts[-2:] == (".luckyd-code", "plugins")
    assert plugins.official_catalog_dir(tmp_path) == tmp_path / "kit" / "skills"
    default_catalog = plugins.official_catalog_dir()
    assert default_catalog.parts[-2:] == ("kit", "skills")


def test_plugin_info_defaults_and_to_dict():
    info = plugins.PluginInfo(name="demo")
    assert info.marketplace == "local" and info.enabled is True
    assert info.to_dict() == {
        "name": "demo",
        "marketplace": "local",
        "enabled": True,
        "description": "",
        "path": "",
    }


@pytest.mark.parametrize(
    ("ref", "expected"),
    [
        ("", ("", "")),
        (None, ("", "")),
        ("foo@", ("foo", "")),
        ("@official", ("", "official")),
        ("a@B@c", ("a", "b@c")),  # partition on first '@'; market lowercased
    ],
)
def test_split_name_ref_edge_cases(ref, expected):
    assert plugins.split_name_ref(ref) == expected


def test_read_state_tolerates_damage(tmp_path):
    missing = tmp_path / "nope.json"
    assert plugins._read_state(missing) == {"disabled": []}
    corrupt = tmp_path / "bad.json"
    corrupt.write_text("{not json", encoding="utf-8")
    assert plugins._read_state(corrupt) == {"disabled": []}
    non_dict = tmp_path / "list.json"
    non_dict.write_text("[1, 2]", encoding="utf-8")
    assert plugins._read_state(non_dict) == {"disabled": []}
    as_dir = tmp_path / "dir.json"
    as_dir.mkdir()  # read_text raises OSError
    assert plugins._read_state(as_dir) == {"disabled": []}
    good = tmp_path / "good.json"
    good.write_text('{"disabled": ["x"], "extra": 1}', encoding="utf-8")
    assert plugins._read_state(good) == {"disabled": ["x"], "extra": 1}


def test_disabled_set_shape_guards(tmp_path):
    state = plugins.plugins_state_file(tmp_path)
    state.parent.mkdir(parents=True)
    state.write_text('{"disabled": "demo"}', encoding="utf-8")  # not a list
    assert plugins.disabled_set(tmp_path) == set()
    state.write_text('{"disabled": ["demo", "  ", "other"]}', encoding="utf-8")
    assert plugins.disabled_set(tmp_path) == {"demo", "other"}


def test_set_enabled_validation_and_key_preservation(tmp_path):
    with pytest.raises(ValueError, match="name is required"):
        plugins.set_enabled("  ", True, tmp_path)
    state = plugins.plugins_state_file(tmp_path)
    state.parent.mkdir(parents=True)
    state.write_text('{"disabled": [], "keep": true}', encoding="utf-8")
    plugins.set_enabled("demo", False, tmp_path)
    data = json.loads(state.read_text(encoding="utf-8"))
    assert data == {"disabled": ["demo"], "keep": True}  # unrelated keys preserved
    plugins.set_enabled("demo", True, tmp_path)
    assert json.loads(state.read_text(encoding="utf-8"))["disabled"] == []


# ── plugins: manifest descriptions ───────────────────────────────────────


def _plugin_dir(tmp_path: Path, name: str = "demo") -> Path:
    directory = tmp_path / name
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def test_describe_manifest_plugin_json_wins(tmp_path):
    directory = _plugin_dir(tmp_path)
    (directory / "plugin.json").write_text(
        json.dumps({"description": "from json"}), encoding="utf-8"
    )
    (directory / "SKILL.md").write_text("description: from skill\n", encoding="utf-8")
    assert plugins._describe_manifest(directory) == "from json"
    # Non-string description is coerced.
    (directory / "plugin.json").write_text(json.dumps({"description": 7}), encoding="utf-8")
    assert plugins._describe_manifest(directory) == "7"


def test_describe_manifest_fallbacks(tmp_path):
    directory = _plugin_dir(tmp_path)
    (directory / "SKILL.md").write_text(
        "# Title\nDescription:   spaced out  \nmore\n", encoding="utf-8"
    )
    assert plugins._describe_manifest(directory) == "spaced out"
    # Corrupt plugin.json falls through to SKILL.md.
    (directory / "plugin.json").write_text("{broken", encoding="utf-8")
    assert plugins._describe_manifest(directory) == "spaced out"
    # plugin.json without a description also falls through.
    (directory / "plugin.json").write_text('{"name": "demo"}', encoding="utf-8")
    assert plugins._describe_manifest(directory) == "spaced out"


def test_describe_manifest_skill_only_scans_first_20_lines(tmp_path):
    directory = _plugin_dir(tmp_path)
    body = "\n".join(["filler"] * 25 + ["description: too late"])
    (directory / "SKILL.md").write_text(body, encoding="utf-8")
    assert plugins._describe_manifest(directory) == ""
    (directory / "SKILL.md").write_text("no description here\n", encoding="utf-8")
    assert plugins._describe_manifest(directory) == ""


def test_describe_manifest_read_errors(tmp_path, monkeypatch):
    directory = _plugin_dir(tmp_path)
    (directory / "plugin.json").write_text("{}", encoding="utf-8")
    (directory / "SKILL.md").write_text("description: unreachable\n", encoding="utf-8")
    real_read_text = Path.read_text

    def flaky_read_text(self, *args, **kwargs):
        raise OSError("denied")

    monkeypatch.setattr(Path, "read_text", flaky_read_text)
    assert plugins._describe_manifest(directory) == ""
    monkeypatch.setattr(Path, "read_text", real_read_text)
    bare = _plugin_dir(tmp_path, "bare")
    assert plugins._describe_manifest(bare) == ""


# ── plugins: discovery / listing ─────────────────────────────────────────


def _catalog(tmp_path: Path, name: str, body: str) -> Path:
    directory = tmp_path / "kit" / "skills" / name
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "SKILL.md").write_text(body, encoding="utf-8")
    return directory


def test_list_official_skips_non_plugins(tmp_path):
    assert plugins.list_official(tmp_path) == []  # catalog root missing
    root = tmp_path / "kit" / "skills"
    _catalog(tmp_path, "zeta", "description: z\n")
    (root / "afile.txt").write_text("x", encoding="utf-8")  # non-dir child
    (root / "nomanifest").mkdir()  # dir without plugin.json/SKILL.md
    rows = plugins.list_official(tmp_path)
    assert [r.name for r in rows] == ["zeta"]
    assert rows[0].marketplace == "official" and rows[0].enabled is True
    assert rows[0].description == "z"


def test_list_local_skips_and_reflects_disabled(tmp_path):
    home = tmp_path / "home"
    assert plugins.list_local(home) == []  # plugins root missing
    root = plugins.plugins_dir(home)
    demo = root / "demo"
    demo.mkdir(parents=True)
    (demo / "plugin.json").write_text('{"description": "d"}', encoding="utf-8")
    (root / "plain.txt").write_text("x", encoding="utf-8")
    (root / "empty-dir").mkdir()
    plugins.set_enabled("demo", False, home)
    rows = plugins.list_local(home)
    assert [(r.name, r.enabled, r.description) for r in rows] == [("demo", False, "d")]


def test_list_plugins_marketplace_rules(tmp_path):
    home = tmp_path / "home"
    demo = plugins.plugins_dir(home) / "demo"
    demo.mkdir(parents=True)
    (demo / "SKILL.md").write_text("description: installed\n", encoding="utf-8")
    _catalog(tmp_path, "demo", "description: official demo\n")
    _catalog(tmp_path, "fresh", "description: not installed\n")

    with pytest.raises(ValueError, match="unknown marketplace"):
        plugins.list_plugins(marketplace="bogus", home=home, repo_root=tmp_path)

    assert [r.name for r in plugins.list_plugins(" LOCAL ", home=home)] == ["demo"]
    assert plugins.list_plugins("official", home=home, repo_root=tmp_path) == []
    available = plugins.list_plugins(
        "official", include_available=True, home=home, repo_root=tmp_path
    )
    assert [(r.name, r.marketplace) for r in available] == [("fresh", "official")]
    both = plugins.list_plugins("", include_available=True, home=home, repo_root=tmp_path)
    assert [r.name for r in both] == ["demo", "fresh"]  # installed demo not duplicated
    local_only = plugins.list_plugins(
        "local", include_available=True, home=home, repo_root=tmp_path
    )
    assert [r.name for r in local_only] == ["demo"]


def test_marketplace_names():
    assert plugins.marketplace_names() == ["official", "local"]
    assert plugins.marketplace_names(Path("whatever"), Path("else")) == [
        "official",
        "local",
    ]


# ── plugins: add / remove / enable / disable ─────────────────────────────


def test_add_plugin_rejections(tmp_path):
    home = tmp_path / "home"
    _catalog(tmp_path, "known", "description: k\n")
    for ref in ("", "   ", "@official"):
        with pytest.raises(ValueError, match="name is required"):
            plugins.add_plugin(ref, home=home, repo_root=tmp_path)
    for ref in ("https://example.com/p", "http://x/p", "ftp://h/p"):
        with pytest.raises(ValueError, match="not supported"):
            plugins.add_plugin(ref, home=home, repo_root=tmp_path)
    with pytest.raises(ValueError, match="unknown marketplace"):
        plugins.add_plugin("known@bogus", home=home, repo_root=tmp_path)
    with pytest.raises(ValueError, match="not in the official catalog"):
        plugins.add_plugin("ghost@official", home=home, repo_root=tmp_path)
    with pytest.raises(ValueError, match=r"official catalog has: known"):
        plugins.add_plugin("ghost", home=home, repo_root=tmp_path)


def test_add_plugin_not_found_empty_catalog(tmp_path):
    with pytest.raises(ValueError, match="official catalog has: nothing"):
        plugins.add_plugin("ghost", home=tmp_path / "home", repo_root=tmp_path)


def test_add_plugin_already_installed(tmp_path):
    home = tmp_path / "home"
    _catalog(tmp_path, "known", "description: k\n")
    dest = plugins.plugins_dir(home) / "known"
    dest.mkdir(parents=True)
    (dest / "plugin.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="already installed"):
        plugins.add_plugin("known", home=home, repo_root=tmp_path)


def test_add_plugin_official_ref_installs_and_enables(tmp_path):
    home = tmp_path / "home"
    src = _catalog(tmp_path, "known", "description: k\n")
    (src / "plugin.json").write_text('{"description": "k"}', encoding="utf-8")
    info = plugins.add_plugin("known@official", home=home, repo_root=tmp_path)
    assert info.name == "known" and info.marketplace == "local" and info.enabled is True
    installed = plugins.plugins_dir(home) / "known"
    assert (installed / "SKILL.md").is_file()
    assert plugins.disabled_set(home) == set()


def test_remove_plugin_edge_cases(tmp_path):
    home = tmp_path / "home"
    assert plugins.remove_plugin("", home) is False
    assert plugins.remove_plugin("  ", home) is False
    assert plugins.remove_plugin("ghost", home) is False
    # A disabled-but-not-installed name is still cleaned out of the state.
    plugins.set_enabled("ghost", False, home)
    assert plugins.disabled_set(home) == {"ghost"}
    assert plugins.remove_plugin("ghost", home) is False
    assert plugins.disabled_set(home) == set()
    # Installed + disabled: directory removed and state cleaned.
    demo = plugins.plugins_dir(home) / "demo"
    demo.mkdir(parents=True)
    (demo / "SKILL.md").write_text("description: d\n", encoding="utf-8")
    plugins.set_enabled("demo", False, home)
    assert plugins.remove_plugin("demo", home) is True
    assert not demo.exists()
    assert plugins.disabled_set(home) == set()


def test_enable_disable_plugin_not_installed(tmp_path):
    home = tmp_path / "home"
    assert plugins.enable_plugin("ghost", home) is False
    assert plugins.disable_plugin("ghost", home) is False
    assert plugins.enable_plugin("", home) is False
    assert plugins.disable_plugin(" ", home) is False
    demo = plugins.plugins_dir(home) / "demo"
    demo.mkdir(parents=True)
    assert plugins.enable_plugin("demo", home) is True
    assert plugins.disable_plugin("demo", home) is True
    assert plugins.disabled_set(home) == {"demo"}


# ── bug-fix regressions (found by the cov112 audit, fixed in source) ────


def test_bare_slash_is_unknown_command() -> None:
    assert sc.handle_slash("/") == (True, "Unknown command. Try /help.")
    assert sc.handle_slash("/   ") == (True, "Unknown command. Try /help.")


async def test_lint_leg_second_autofix_cycle_runs_when_still_dirty(tmp_path, monkeypatch):
    _find_spec_for(monkeypatch, "ruff")
    target = tmp_path / "dirty2.py"
    target.write_text("v1\n", encoding="utf-8")
    fix_calls = []

    async def fake_run(args, timeout, cwd=None):
        if "--fix" in args:
            fix_calls.append(args)
            target.write_text(f"v{len(fix_calls) + 1}\n", encoding="utf-8")
            return 1, "still dirty"
        return 0, ""

    monkeypatch.setattr(verify_loop, "_run_cmd", fake_run)
    result = await verify_loop._lint_leg(target)
    assert len(fix_calls) == verify_loop._MAX_AUTOFIX_CYCLES
    assert result == {"state": "clean", "autofixed": True, "issues": []}


def test_add_plugin_git_at_ref_is_url_rejection(tmp_path) -> None:
    with pytest.raises(ValueError, match="GitHub-URL"):
        plugins.add_plugin("git@github.com:a/b", home=tmp_path / "home", repo_root=tmp_path)


def test_plugin_name_traversal_never_escapes_plugins_dir(tmp_path) -> None:
    home = tmp_path / "home"
    victim = plugins.plugins_dir(home).parent / "victim"  # ~/.luckyd-code/victim
    victim.mkdir(parents=True)
    keep = victim / "keep.txt"
    keep.write_text("keep", encoding="utf-8")
    assert plugins.remove_plugin("../victim", home) is False
    assert plugins.enable_plugin("../victim", home) is False
    assert plugins.disable_plugin("../victim", home) is False
    assert keep.exists()
    with pytest.raises(ValueError, match="invalid plugin name"):
        plugins.add_plugin("../evil@official", home=home, repo_root=tmp_path)
    assert keep.exists()
