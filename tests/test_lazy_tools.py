"""Deferred tool loading (continuation round, item 1).

Measured first (qa-logs/repro_lazy_tools.py, tiktoken cl100k_base):
123 registered tools cost ~12.8K tokens of schemas plus ~4.5K for the
full system-prompt menu on every request when nothing is pruned; the
task-scoped pruning round already cut the schemas, but the full menu
still rode in every system prompt. Deferred loading ships a compact
menu (~2K) + a ``load_tools`` meta-tool so the model pulls anything
else on demand: ~3.8K-6.8K fewer tokens per request, and a keyword
miss can no longer strand the model without a tool it needs.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest

import agent  # noqa: F401  (register the full production tool set)
from core.agent_loop import ALWAYS_ADVERTISED_TOOLS, CodingAgent
from tools.load_tools import LoadToolsTool, resolve_requested
from tools.registry import registry


class FakeLLMClient:
    def __init__(self, script):
        self._script = list(script)
        self.model = "fake-model"
        self.calls = []

    async def chat_stream(self, *args, **kwargs):
        self.calls.append({"args": args, "kwargs": kwargs})
        if not self._script:
            return {"content": "default final answer"}
        item = self._script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def _make_agent(**kwargs):
    with patch("llm.ProviderRouter"):
        ag = CodingAgent(api_key="test-key-not-a-secret", model="test-model", **kwargs)

    async def _noop_extract(user_message):
        return None

    async def _noop_refresh(query):
        return False

    ag._extract_session_memories = _noop_extract
    ag._refresh_memory_context = _noop_refresh
    if ag._result_handler is not None:
        ag._result_handler.backpressure._last_result_time = 0.0
    return ag


def _tool_call(name, call_id="c1", arguments="{}"):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": arguments}}


class TestRegistryCompactMenu:
    def test_compact_menu_lists_every_tool(self):
        menu = registry.compact_description()
        lines = [ln for ln in menu.splitlines() if ln.startswith("- ")]
        assert len(lines) == registry.count

    def test_compact_menu_cheaper_than_full(self):
        full = registry.prompt_description()
        compact = registry.compact_description()
        assert len(compact) < len(full) / 2

    def test_compact_menu_drops_aliases_and_bold(self):
        assert "aliases" not in registry.compact_description()
        assert "**" not in registry.compact_description()


class TestResolver:
    def test_exact_name_case_insensitive(self):
        assert "gitcommit" in resolve_requested(["GitCommit"])["loaded"]

    def test_alias_resolves(self):
        resolved = resolve_requested(["MoreTools"])  # alias of load_tools -> excluded
        assert resolved["loaded"] == []
        assert resolved["unknown"] == []

    def test_family_prefix_expands(self):
        resolved = resolve_requested(["browser"])
        assert resolved["loaded"]
        assert all(n.startswith("browser") for n in resolved["loaded"])

    def test_unknown_reported(self):
        resolved = resolve_requested(["nope_missing_tool"])
        assert resolved["loaded"] == []
        assert resolved["unknown"] == ["nope_missing_tool"]

    def test_load_tools_not_loadable(self):
        assert "load_tools" not in resolve_requested(["load_tools"])["loaded"]

    def test_empty_and_garbage_input(self):
        assert resolve_requested([])["loaded"] == []
        assert resolve_requested(["", "   "])["loaded"] == []

    def test_descriptions_included(self):
        resolved = resolve_requested(["gitcommit"])
        assert resolved["descriptions"]["gitcommit"]


class TestLoadToolsExecution:
    @pytest.mark.asyncio
    async def test_execute_reports_loaded(self):
        out = await LoadToolsTool().execute(names=["gitcommit"])
        assert not out.error
        assert "gitcommit" in out.text
        assert out.metadata["loaded"] == ["gitcommit"]

    @pytest.mark.asyncio
    async def test_execute_reports_unknown(self):
        out = await LoadToolsTool().execute(names=["gitcommit", "nope_missing_tool"])
        assert "nope_missing_tool" in out.text
        assert "Unknown" in out.text

    @pytest.mark.asyncio
    async def test_execute_empty_is_error(self):
        out = await LoadToolsTool().execute(names=[])
        assert out.error


class TestAgentDeferredLoading:
    def test_load_tools_always_advertised(self):
        ag = _make_agent()
        ag._current_task_text = "fix the parser bug"
        assert "load_tools" in ag._select_tool_names(["read", "load_tools"])

    def test_loaded_tools_kept_advertised(self):
        ag = _make_agent()
        ag._current_task_text = "fix the parser bug"
        ag._loaded_tools = {"gitcommit"}
        selected = ag._select_tool_names(["read", "load_tools", "gitcommit"])
        assert "gitcommit" in selected

    @pytest.mark.asyncio
    async def test_execute_tool_merges_loaded(self):
        ag = _make_agent()
        ag.messages = [
            {"role": "system", "content": "s"},
            {"role": "user", "content": "commit the fix"},
        ]
        result = await ag._execute_tool(
            "load_tools", {"names": ["gitcommit"], "_id": "c1"}
        )
        assert "gitcommit" in result["content"]
        assert "gitcommit" in ag._loaded_tools
        selected = ag._select_tool_names(["read", "load_tools", "gitcommit"])
        assert "gitcommit" in selected

    def test_merge_accepts_single_string(self):
        ag = _make_agent()
        ag._merge_loaded_tools({"names": "gitcommit"})
        assert "gitcommit" in ag._loaded_tools

    def test_merge_ignores_garbage(self):
        ag = _make_agent()
        ag._merge_loaded_tools({"names": 42})
        ag._merge_loaded_tools({})
        assert ag._loaded_tools == set()

    def test_build_system_uses_compact_menu(self):
        ag = _make_agent()
        system = ag._build_system()
        assert "On-demand tool loading" in system
        assert "load_tools" in system
        # No bold aliases markers from the full menu.
        assert "Available tools:\n- **" not in system

    def test_build_system_full_menu_with_no_prune(self, monkeypatch):
        monkeypatch.setenv("CODING_AGENT_NO_PRUNE", "1")
        ag = _make_agent()
        system = ag._build_system()
        assert "- **" in system  # full menu marker


class TestRunIntegration:
    @pytest.mark.asyncio
    async def test_run_loads_tools_mid_conversation(self):
        ag = _make_agent()
        ag._current_task_text = ""
        client = FakeLLMClient(
            [
                {
                    "content": "",
                    "tool_calls": [
                        _tool_call("load_tools", "c1", json.dumps({"names": ["gitcommit"]}))
                    ],
                },
                {"content": "done and complete."},
            ]
        )
        ag.llm_client = client
        await ag.run("please commit the fix", max_turns=3)
        names1 = {s["function"]["name"].lower() for s in client.calls[0]["kwargs"]["tools"]}
        names2 = {s["function"]["name"].lower() for s in client.calls[1]["kwargs"]["tools"]}
        assert "load_tools" in names1
        assert "gitcommit" in names2  # attached after the load_tools call
        assert "gitcommit" in ag._loaded_tools

    @pytest.mark.asyncio
    async def test_run_default_pruning_still_applies(self):
        ag = _make_agent()
        ag._current_task_text = ""
        client = FakeLLMClient([{"content": "done and complete."}])
        ag.llm_client = client
        await ag.run("fix the parser bug", max_turns=2)
        sent = client.calls[0]["kwargs"]["tools"]
        names = {s["function"]["name"].lower() for s in sent}
        assert "load_tools" in names
        assert "browserscreenshot" not in names
        assert len(sent) < len(registry.openai_tools())


class TestPermission:
    def test_load_tools_always_allowed(self):
        from core.approval_hook import resolve_permission_level

        level = resolve_permission_level("load_tools", registry.get("load_tools"))
        assert level.value.upper() == "ALWAYS_ALLOW"

    def test_in_always_advertised(self):
        assert "load_tools" in ALWAYS_ADVERTISED_TOOLS
