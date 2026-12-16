"""Built-in verify loop (code-depth round, item 3).

Real edits through the real engines: ruff really auto-fixes a written
file, mypy really flags a type error, the affected pytest files really
run, the independent-reviewer callback really rides the report, and the
agent loop really appends the [verify] block to a Write tool result.

Opt-outs (LUCKYD_NO_VERIFY=1, /verify off, reviewer-disable attribute),
the reviewer's opt-in default (LUCKYD_VERIFY_REVIEW=1, /verify review on),
and the honest skip paths are pinned too.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from core import verify_loop

# ── unit: discovery + opt-outs ──────────────────────────────────────────


def test_find_affected_tests_walks_up_and_caps(tmp_path: Path):
    proj = tmp_path / "proj"
    tests = proj / "tests"
    tests.mkdir(parents=True)
    for name in ("test_widget.py", "test_widget_extra.py", "test_widget_third.py", "test_other.py"):
        (tests / name).write_text("def test_x():\n    assert True\n", encoding="utf-8")
    deep = proj / "src" / "pkg"
    deep.mkdir(parents=True)
    found = verify_loop.find_affected_tests(deep / "widget.py")
    names = [f.name for f in found]
    assert "test_widget.py" in names
    assert len(found) <= verify_loop._MAX_TEST_FILES
    assert "test_other.py" not in names


def test_find_affected_tests_none_near_file(tmp_path: Path):
    assert verify_loop.find_affected_tests(tmp_path / "lonely.py") == []


def test_find_affected_tests_includes_the_edited_test_file_itself(tmp_path: Path):
    # A test file's stem already starts with "test_", so the test_<stem>*
    # globs can never discover it (they look for test_test_widget.py):
    # editing tests/test_widget.py must still run that file.
    tests = tmp_path / "tests"
    tests.mkdir()
    own = tests / "test_widget.py"
    own.write_text("def test_x():\n    assert True\n", encoding="utf-8")
    found = verify_loop.find_affected_tests(own)
    assert [f.name for f in found] == ["test_widget.py"]
    # Non-test files keep the old behavior: no self-inclusion, no match here.
    helper = tests / "conftest.py"
    helper.write_text("# fixtures\n", encoding="utf-8")
    assert verify_loop.find_affected_tests(helper) == []


def test_disabled_flag_and_env(monkeypatch):
    verify_loop.set_enabled(False)
    assert verify_loop.is_enabled() is False
    verify_loop.set_enabled(True)
    assert verify_loop.is_enabled() is True
    monkeypatch.setenv("LUCKYD_NO_VERIFY", "1")
    assert verify_loop.is_enabled() is False


def test_review_opt_in_default_off(monkeypatch):
    """The reviewer is OFF by default; env opt-in and the session flag turn it on."""
    monkeypatch.delenv("LUCKYD_VERIFY_REVIEW", raising=False)
    monkeypatch.delenv("LUCKYD_NO_VERIFY", raising=False)
    old_enabled = verify_loop.is_enabled()
    old_review = verify_loop.is_review_enabled()
    verify_loop.set_enabled(True)
    verify_loop.set_review_enabled(False)
    try:
        assert verify_loop.is_review_enabled() is False
        verify_loop.set_review_enabled(True)
        assert verify_loop.is_review_enabled() is True
        verify_loop.set_review_enabled(False)
        monkeypatch.setenv("LUCKYD_VERIFY_REVIEW", "1")
        assert verify_loop.is_review_enabled() is True
        monkeypatch.setenv("LUCKYD_VERIFY_REVIEW", "0")
        assert verify_loop.is_review_enabled() is False
        monkeypatch.delenv("LUCKYD_VERIFY_REVIEW", raising=False)
        verify_loop.set_review_enabled(True)
        monkeypatch.setenv("LUCKYD_NO_VERIFY", "1")
        assert verify_loop.is_review_enabled() is False  # loop off vetoes review
    finally:
        verify_loop.set_enabled(old_enabled)
        verify_loop.set_review_enabled(old_review)


async def test_review_off_by_default_no_callback(tmp_path: Path, monkeypatch):
    """Default: the reviewer callback is never invoked and no review key lands."""
    monkeypatch.delenv("LUCKYD_VERIFY_REVIEW", raising=False)
    monkeypatch.delenv("LUCKYD_NO_VERIFY", raising=False)
    verify_loop.set_enabled(True)
    verify_loop.set_review_enabled(False)
    target = tmp_path / "default_off_mod.py"
    target.write_text("x = 1\n", encoding="utf-8")
    called = []

    async def fake_reviewer(diff_text: str) -> str:
        called.append(diff_text)
        return "VERDICT: OK"

    report = await verify_loop.run_verify_loop(target, reviewer=fake_reviewer)
    assert called == []
    assert "review" not in report
    assert "VERDICT" not in verify_loop.render_report(report)
    assert "lint" in report  # mechanical legs still ran


async def test_disabled_loop_returns_skipped(tmp_path: Path):
    target = tmp_path / "m.py"
    target.write_text("import os\n", encoding="utf-8")
    old = verify_loop.is_enabled()
    verify_loop.set_enabled(False)
    try:
        report = await verify_loop.run_verify_loop(target)
        assert report.get("skipped") == "verify loop disabled"
        assert verify_loop.render_report(report) == ""
    finally:
        verify_loop.set_enabled(old)


def test_is_code_file():
    assert verify_loop.is_code_file("a/b.py")
    assert verify_loop.is_code_file("c.ts")
    assert verify_loop.is_code_file("d.jsx")
    assert not verify_loop.is_code_file("notes.md")
    assert not verify_loop.is_code_file("data.json")


# ── real legs (engines installed on this machine) ────────────────────────


@pytest.mark.skipif(
    __import__("importlib.util", fromlist=["util"]).find_spec("ruff") is None,
    reason="ruff not installed",
)
async def test_lint_autofix_real_edit(tmp_path: Path):
    target = tmp_path / "autofix_mod.py"
    target.write_text("import os\n\n\ndef f():\n    return 1\n", encoding="utf-8")
    report = await verify_loop.run_verify_loop(target)
    lint = report.get("lint") or {}
    assert lint.get("state") == "clean"
    assert lint.get("autofixed") is True
    assert "import os" not in target.read_text(encoding="utf-8")
    rendered = verify_loop.render_report(report)
    assert "ruff: clean (auto-fixed)" in rendered


@pytest.mark.skipif(
    __import__("importlib.util", fromlist=["util"]).find_spec("ruff") is None,
    reason="ruff not installed",
)
async def test_lint_reports_unfixable(tmp_path: Path):
    target = tmp_path / "unfixable_mod.py"
    target.write_text("def f():\n    return undefined_thing\n", encoding="utf-8")
    report = await verify_loop.run_verify_loop(target)
    lint = report.get("lint") or {}
    assert lint.get("state") == "issues"
    assert lint.get("autofixed") is False
    issues = " ".join(lint.get("issues", []))
    assert "undefined_thing" in issues
    assert "undefined_thing" in target.read_text(encoding="utf-8")  # untouched


@pytest.mark.skipif(
    __import__("importlib.util", fromlist=["util"]).find_spec("mypy") is None,
    reason="mypy not installed",
)
async def test_types_leg_catches_real_type_error(tmp_path: Path):
    target = tmp_path / "types_mod.py"
    target.write_text("def f(x: int) -> int:\n    return 'nope'\n", encoding="utf-8")
    report = await verify_loop.run_verify_loop(target)
    types = report.get("types") or {}
    assert types.get("engine") == "mypy"
    assert types.get("state") == "issues"
    assert any("return" in str(i).lower() for i in types.get("issues", []))


async def test_tests_leg_pass_and_fail(tmp_path: Path):
    proj = tmp_path / "proj"
    tests = proj / "tests"
    tests.mkdir(parents=True)
    (proj / "mod_b.py").write_text("def add(a):\n    return a + 1\n", encoding="utf-8")
    header = (
        "import sys\n"
        "from pathlib import Path\n"
        "sys.path.insert(0, str(Path(__file__).resolve().parent.parent))\n\n"
    )
    (tests / "test_mod_b.py").write_text(
        header + "import mod_b\n\n\ndef test_add():\n    assert mod_b.add(2) == 3\n",
        encoding="utf-8",
    )
    report = await verify_loop.run_verify_loop(proj / "mod_b.py")
    tests_leg = report.get("tests") or {}
    assert tests_leg.get("state") == "passed"
    assert "1 passed" in str(tests_leg.get("summary"))

    # Break the module -> the affected test FAILS and is reported. The
    # rewrite must differ in SIZE (trailing comment): CPython validates
    # cached bytecode by (mtime-seconds, size), and a same-size rewrite
    # within the same second would silently reuse the stale .pyc from the
    # first run and false-pass (observed flake on CI ubuntu/py312).
    (proj / "mod_b.py").write_text("def add(a):\n    return a + 2  # broken\n", encoding="utf-8")
    report = await verify_loop.run_verify_loop(proj / "mod_b.py")
    tests_leg = report.get("tests") or {}
    assert tests_leg.get("state") == "failed"
    assert tests_leg.get("failures")
    assert "test_mod_b.py" in tests_leg.get("files", [])


async def test_reviewer_callback_and_skips(tmp_path: Path, monkeypatch):
    target = tmp_path / "reviewed_mod.py"
    target.write_text("x = 1\n", encoding="utf-8")
    monkeypatch.delenv("LUCKYD_VERIFY_REVIEW", raising=False)
    verify_loop.set_review_enabled(True)
    try:

        async def fake_reviewer(diff_text: str) -> str:
            assert "x = 1" in diff_text or "new file" in diff_text
            return "Independent pass looks fine.\nVERDICT: OK"

        report = await verify_loop.run_verify_loop(target, reviewer=fake_reviewer)
        review = report.get("review") or {}
        assert review.get("state") == "ok"
        assert "VERDICT: OK" in str(review.get("verdict"))
        assert "VERDICT: OK" in verify_loop.render_report(report)

        async def boom(diff_text: str) -> str:
            raise RuntimeError("review channel down")

        report = await verify_loop.run_verify_loop(target, reviewer=boom)
        review = report.get("review") or {}
        assert review.get("state") == "error"
        assert "lint" in report  # the other legs still ran

        report = await verify_loop.run_verify_loop(target, reviewer=None)
        review = report.get("review") or {}
        assert review.get("state") == "skipped"
        assert "no independent reviewer" in str(review.get("note"))
    finally:
        verify_loop.set_review_enabled(False)


# ── slash command ───────────────────────────────────────────────────────


def test_slash_verify_on_off_status(monkeypatch):
    from core import slash_commands as sc

    monkeypatch.delenv("LUCKYD_VERIFY_REVIEW", raising=False)
    monkeypatch.delenv("LUCKYD_NO_VERIFY", raising=False)
    old = verify_loop.is_enabled()
    old_review = verify_loop.is_review_enabled()
    try:
        handled, off = sc.handle_slash("/verify off", None)
        assert handled and "DISABLED" in str(off)
        assert verify_loop.is_enabled() is False
        handled, on = sc.handle_slash("/verify on", None)
        assert handled and "ENABLED" in str(on)
        assert verify_loop.is_enabled() is True
        assert verify_loop.is_review_enabled() is True  # /verify on opts the reviewer in
        handled, status = sc.handle_slash("/verify status", None)
        assert handled and "enabled" in str(status)
        assert "reviewer" in str(status).lower()
        # Granular reviewer toggle; the loop itself is untouched.
        handled, roff = sc.handle_slash("/verify review off", None)
        assert handled and "REVIEWER disabled" in str(roff)
        assert verify_loop.is_review_enabled() is False
        assert verify_loop.is_enabled() is True
        handled, ron = sc.handle_slash("/verify review on", None)
        assert handled and "enabled" in str(ron).lower()
        assert verify_loop.is_review_enabled() is True
        handled, help_text = sc.handle_slash("/help", None)
        assert handled and "/verify" in str(help_text)
    finally:
        verify_loop.set_enabled(old)
        verify_loop.set_review_enabled(old_review)


# ── agent-loop integration: the report rides a REAL Write ────────────────


class _FakeLLMClient:
    def __init__(self, script):
        self._script = list(script)
        self.model = "fake-model"

    async def chat_stream(self, *args, **kwargs):
        if not self._script:
            return {"content": "default final answer"}
        item = self._script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def _make_agent():
    import tools.file_tools  # noqa: F401  (registers Write)
    import tools.plan_tools as plans

    plans._awaiting_approval = False
    plans._plan_mode = False
    with patch("llm.ProviderRouter"):
        from core.agent_loop import CodingAgent

        ag = CodingAgent(api_key="test-key-not-a-secret", model="test-model")

    async def _noop_extract(user_message):
        return None

    async def _noop_refresh(query):
        return False

    ag._extract_session_memories = _noop_extract  # type: ignore[method-assign]
    ag._refresh_memory_context = _noop_refresh  # type: ignore[method-assign]
    return ag


def _tool_call(name: str, call_id: str, args: dict) -> dict:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }


async def test_agent_write_gets_verify_report(tmp_path: Path, monkeypatch):
    target = tmp_path / "agent_written.py"
    content = "import os\n\n\ndef g():\n    return 2\n"
    monkeypatch.delenv("LUCKYD_NO_VERIFY", raising=False)
    monkeypatch.setenv("LUCKYD_VERIFY_REVIEW", "1")  # opt the reviewer in for this test
    verify_loop.set_enabled(True)

    async def fake_review(diff_text: str) -> str:
        return "Fresh-context pass: nothing suspicious.\nVERDICT: OK"

    ag = _make_agent()
    ag._fresh_context_review = fake_review
    ag.llm_client = _FakeLLMClient(
        [
            {
                "content": "",
                "tool_calls": [
                    _tool_call("Write", "c1", {"file_path": str(target), "content": content})
                ],
            },
            {"content": "done"},
        ]
    )
    await ag.run("write it", max_turns=4)

    results = {
        m.get("tool_call_id"): str(m.get("content", ""))
        for m in ag.messages
        if m.get("role") == "tool"
    }
    out = results.get("c1", "")
    assert "Error" not in out[:20]
    assert "[verify]" in out
    assert "ruff: clean (auto-fixed)" in out
    assert "VERDICT: OK" in out
    # The auto-fix REALLY happened through the whole chain.
    assert "import os" not in target.read_text(encoding="utf-8")


async def test_agent_write_review_off_by_default(tmp_path: Path, monkeypatch):
    """Default end to end: [verify] rides the Write, but no reviewer runs."""
    target = tmp_path / "agent_default_off.py"
    content = "import os\n\n\ndef g():\n    return 2\n"
    monkeypatch.delenv("LUCKYD_NO_VERIFY", raising=False)
    monkeypatch.delenv("LUCKYD_VERIFY_REVIEW", raising=False)
    verify_loop.set_enabled(True)
    verify_loop.set_review_enabled(False)

    async def fake_review(diff_text: str) -> str:
        return "Fresh-context pass: nothing suspicious.\nVERDICT: OK"

    ag = _make_agent()
    ag._fresh_context_review = fake_review
    ag.llm_client = _FakeLLMClient(
        [
            {
                "content": "",
                "tool_calls": [
                    _tool_call("Write", "c1", {"file_path": str(target), "content": content})
                ],
            },
            {"content": "done"},
        ]
    )
    await ag.run("write it", max_turns=4)

    results = {
        m.get("tool_call_id"): str(m.get("content", ""))
        for m in ag.messages
        if m.get("role") == "tool"
    }
    out = results.get("c1", "")
    assert "[verify]" in out
    assert "ruff: clean (auto-fixed)" in out
    assert "VERDICT" not in out  # reviewer never ran


async def test_agent_verify_opt_outs(tmp_path: Path, monkeypatch):
    target = tmp_path / "plain.txt"
    verify_loop.set_enabled(True)

    # Non-code file: no verify block.
    ag = _make_agent()
    ag.llm_client = _FakeLLMClient(
        [
            {
                "content": "",
                "tool_calls": [
                    _tool_call("Write", "c1", {"file_path": str(target), "content": "hi"})
                ],
            },
            {"content": "done"},
        ]
    )
    await ag.run("write a note", max_turns=4)
    results = {
        m.get("tool_call_id"): str(m.get("content", ""))
        for m in ag.messages
        if m.get("role") == "tool"
    }
    assert "[verify]" not in results.get("c1", "")

    # Reviewer agents (marked _verify_disabled) never trigger the loop.
    code_target = tmp_path / "reviewer_scratch.py"
    ag2 = _make_agent()
    ag2._verify_disabled = True
    ag2.llm_client = _FakeLLMClient(
        [
            {
                "content": "",
                "tool_calls": [
                    _tool_call("Write", "c2", {"file_path": str(code_target), "content": "y = 3\n"})
                ],
            },
            {"content": "done"},
        ]
    )
    await ag2.run("write it", max_turns=4)
    results = {
        m.get("tool_call_id"): str(m.get("content", ""))
        for m in ag2.messages
        if m.get("role") == "tool"
    }
    assert "[verify]" not in results.get("c2", "")

    # The env opt-out kills the loop globally.
    monkeypatch.setenv("LUCKYD_NO_VERIFY", "1")
    code_target2 = tmp_path / "env_scratch.py"
    ag3 = _make_agent()
    ag3.llm_client = _FakeLLMClient(
        [
            {
                "content": "",
                "tool_calls": [
                    _tool_call(
                        "Write", "c3", {"file_path": str(code_target2), "content": "z = 4\n"}
                    )
                ],
            },
            {"content": "done"},
        ]
    )
    await ag3.run("write it", max_turns=4)
    results = {
        m.get("tool_call_id"): str(m.get("content", ""))
        for m in ag3.messages
        if m.get("role") == "tool"
    }
    assert "[verify]" not in results.get("c3", "")
