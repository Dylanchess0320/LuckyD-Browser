"""Checkpoint commands (code-depth round, item 5).

The manager had undo_to/get_diff/list_checkpoints with NO command to
reach them. Everything is now driven end-to-end through
main.handle_command — the path a REPL user actually takes:

  * a REAL agent Write records checkpoints (file_tools wiring);
  * /undo restores the previous bytes;
  * /undo <id> rewinds across several changes (undo_to);
  * /checkpoints lists them; /checkpoint diff shows the unified diff;
  * unknown ids and empty states are honest.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import core.checkpoint as checkpoint_mod
import main
from core.checkpoint import CheckpointManager


class FakeUI:
    def __init__(self):
        self.calls: list[tuple[str, str]] = []

    def success(self, text):
        self.calls.append(("success", str(text)))

    def warn(self, text):
        self.calls.append(("warn", str(text)))

    def info(self, text):
        self.calls.append(("info", str(text)))

    def markdown(self, text):
        self.calls.append(("markdown", str(text)))


def _last(fake: FakeUI, kind: str) -> str:
    texts = [t for k, t in fake.calls if k == kind]
    return texts[-1] if texts else ""


async def test_undo_restores_previous_bytes(tmp_path, monkeypatch):
    fake = FakeUI()
    monkeypatch.setattr(main, "ui", fake, raising=False)  # globals() is the lazy-import cache
    mgr = CheckpointManager(tmp_path / "checkpoints")
    monkeypatch.setattr(checkpoint_mod, "_checkpoint_manager", mgr)

    target = tmp_path / "doc.txt"
    target.write_text("version-1", encoding="utf-8")
    mgr.record_edit(str(target), "version-1", "version-2")
    target.write_text("version-2", encoding="utf-8")

    await main.handle_command(SimpleNamespace(), "/undo")
    assert target.read_text(encoding="utf-8") == "version-1"
    assert "Undid changes to" in _last(fake, "success")


async def test_undo_to_rewinds_multiple_changes(tmp_path, monkeypatch):
    fake = FakeUI()
    monkeypatch.setattr(main, "ui", fake, raising=False)
    mgr = CheckpointManager(tmp_path / "checkpoints")
    monkeypatch.setattr(checkpoint_mod, "_checkpoint_manager", mgr)

    target = tmp_path / "steps.txt"
    target.write_text("v1", encoding="utf-8")
    cp1 = mgr.record_edit(str(target), "v1", "v2")
    target.write_text("v2", encoding="utf-8")
    mgr.record_edit(str(target), "v2", "v3")
    target.write_text("v3", encoding="utf-8")

    await main.handle_command(SimpleNamespace(), f"/undo {cp1.checkpoint_id}")
    # Documented undo_to semantics (pinned by test_night3_support): the
    # target checkpoint's OWN edit stays; everything after it is rewound.
    assert target.read_text(encoding="utf-8") == "v2"
    assert "Rewound 1 later change(s)" in _last(fake, "success")

    # An unknown id is honest, and touches nothing.
    target.write_text("v1-edited", encoding="utf-8")
    await main.handle_command(SimpleNamespace(), "/undo cp_999_nope")
    assert target.read_text(encoding="utf-8") == "v1-edited"
    assert "not found" in _last(fake, "warn")


async def test_checkpoints_list_and_diff(tmp_path, monkeypatch):
    fake = FakeUI()
    monkeypatch.setattr(main, "ui", fake, raising=False)
    mgr = CheckpointManager(tmp_path / "checkpoints")
    monkeypatch.setattr(checkpoint_mod, "_checkpoint_manager", mgr)

    target = tmp_path / "listed.txt"
    target.write_text("alpha", encoding="utf-8")
    cp1 = mgr.record_edit(str(target), "alpha", "beta")
    target.write_text("beta", encoding="utf-8")
    mgr.record_edit(str(target), "beta", "gamma")
    target.write_text("gamma", encoding="utf-8")

    await main.handle_command(SimpleNamespace(), "/checkpoints")
    listing = _last(fake, "markdown")
    assert cp1.checkpoint_id in listing
    assert "listed.txt" in listing
    assert "/undo <id>" in listing

    await main.handle_command(SimpleNamespace(), "/checkpoint diff")
    diff_view = _last(fake, "markdown")
    assert "```diff" in diff_view and "+gamma" in diff_view and "-beta" in diff_view

    await main.handle_command(SimpleNamespace(), f"/checkpoint diff {cp1.checkpoint_id}")
    diff_view2 = _last(fake, "markdown")
    assert "+beta" in diff_view2 and "-alpha" in diff_view2


async def test_empty_states_are_honest(tmp_path, monkeypatch):
    fake = FakeUI()
    monkeypatch.setattr(main, "ui", fake, raising=False)
    mgr = CheckpointManager(tmp_path / "checkpoints")
    monkeypatch.setattr(checkpoint_mod, "_checkpoint_manager", mgr)

    await main.handle_command(SimpleNamespace(), "/checkpoints")
    assert "No checkpoints" in _last(fake, "info")
    await main.handle_command(SimpleNamespace(), "/undo")
    assert "Nothing to undo" in _last(fake, "warn")


async def test_agent_writes_record_and_undo_restores(tmp_path, monkeypatch):
    """End-to-end: REAL agent Writes record checkpoints (the file_tools
    wiring); /undo rewinds the bytes through the command a user types."""
    import tools.file_tools  # noqa: F401  (registers Write)
    import tools.plan_tools as plans

    plans._awaiting_approval = False
    plans._plan_mode = False
    fake = FakeUI()
    monkeypatch.setattr(main, "ui", fake, raising=False)
    mgr = CheckpointManager(tmp_path / "checkpoints")
    monkeypatch.setattr(checkpoint_mod, "_checkpoint_manager", mgr)

    target = tmp_path / "agent_doc.txt"

    class ScriptedLLM:
        def __init__(self, script):
            self._script = list(script)
            self.model = "fake-model"

        async def chat_stream(self, *args, **kwargs):
            if not self._script:
                return {"content": "done"}
            return self._script.pop(0)

    def tc(name: str, args: dict) -> dict:
        return {
            "content": "",
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
            ],
        }

    with patch("llm.ProviderRouter"):
        from core.agent_loop import CodingAgent

        ag = CodingAgent(api_key="test-key-not-a-secret", model="test-model")

    async def _noop(u):
        return None

    async def _noop2(q):
        return False

    ag._extract_session_memories = _noop
    ag._refresh_memory_context = _noop2
    ag.permission_mode = "bypassPermissions"
    ag.llm_client = ScriptedLLM(
        [
            tc("Write", {"file_path": str(target), "content": "first draft"}),
            tc("Write", {"file_path": str(target), "content": "second draft"}),
            {"content": "done"},
        ]
    )
    await ag.run("write twice", max_turns=4)
    assert target.read_text(encoding="utf-8") == "second draft"
    assert len(mgr.checkpoints) >= 2  # both writes really recorded

    await main.handle_command(SimpleNamespace(), "/undo")
    assert target.read_text(encoding="utf-8") == "first draft"
    assert "Undid changes to" in _last(fake, "success")


async def test_undo_of_file_creation_removes_the_file(tmp_path, monkeypatch):
    """A Write that CREATED a file records "file absent" as the pre-state
    (old_content=None, not ""). /undo must restore that pre-state — the
    file is gone — not leave a 0-byte husk behind while claiming success.

    Unit level first (manager semantics), then the real Write wiring.
    """
    fake = FakeUI()
    monkeypatch.setattr(main, "ui", fake, raising=False)
    mgr = CheckpointManager(tmp_path / "checkpoints")
    monkeypatch.setattr(checkpoint_mod, "_checkpoint_manager", mgr)

    # ── manager semantics: None means "did not exist" ──────────────────
    target = tmp_path / "made.txt"
    target.write_text("created by the agent", encoding="utf-8")
    cp = mgr.record_edit(str(target), None, "created by the agent")
    assert mgr.get_diff(cp.checkpoint_id) is not None  # content_before=None must not crash

    diff = mgr.undo_last()
    assert diff is not None and diff.file_path == str(target)
    assert not target.exists(), "undo of a creation must restore 'file absent'"

    # ── end-to-end: a REAL agent Write records the same way ─────────────
    import tools.file_tools  # noqa: F401  (registers Write)
    import tools.plan_tools as plans

    plans._awaiting_approval = False
    plans._plan_mode = False
    created = tmp_path / "brand_new.txt"

    class ScriptedLLM:
        def __init__(self, script):
            self._script = list(script)
            self.model = "fake-model"

        async def chat_stream(self, *args, **kwargs):
            if not self._script:
                return {"content": "done"}
            return self._script.pop(0)

    def tc(name: str, args: dict) -> dict:
        return {
            "content": "",
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
            ],
        }

    with patch("llm.ProviderRouter"):
        from core.agent_loop import CodingAgent

        ag = CodingAgent(api_key="test-key-not-a-secret", model="test-model")

    async def _noop(u):
        return None

    async def _noop2(q):
        return False

    ag._extract_session_memories = _noop
    ag._refresh_memory_context = _noop2
    ag.permission_mode = "bypassPermissions"
    ag.llm_client = ScriptedLLM(
        [tc("Write", {"file_path": str(created), "content": "fresh file"}), {"content": "done"}]
    )
    await ag.run("create one file", max_turns=2)
    assert created.read_text(encoding="utf-8") == "fresh file"
    assert mgr.checkpoints, "the Write must have recorded a checkpoint"

    await main.handle_command(SimpleNamespace(), "/undo")
    assert not created.exists(), "/undo must remove the file the agent created"
    assert "Undid changes to" in _last(fake, "success")


async def test_undo_of_write_over_existing_empty_file_keeps_it(tmp_path):
    """The None/'' distinction must survive: a file that existed but was
    EMPTY before the Write is restored as an existing empty file — undo
    must not delete it (it was there before the agent ran)."""
    mgr = CheckpointManager(tmp_path / "checkpoints")

    target = tmp_path / "was_empty.txt"
    target.write_text("", encoding="utf-8")  # existed, empty
    target.write_text("now filled", encoding="utf-8")
    mgr.record_edit(str(target), "", "now filled")

    diff = mgr.undo_last()
    assert diff is not None
    assert target.exists(), "the file existed before the edit — undo keeps it"
    assert target.read_text(encoding="utf-8") == ""
