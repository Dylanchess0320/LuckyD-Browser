"""Regression tests for the v11.2.5 review fixes.

Covers:
  * BashTool absolute-Windows-path allowlist + no bypass coaching message.
  * ProcessTool requires approval and shares BashTool's allowlist gate.
  * LLMClient's native Anthropic /v1/messages transport (stream + fallback).
"""

from __future__ import annotations

import json

import httpx
import pytest

# ── BashTool / ProcessTool gates ─────────────────────────────────────


def test_bash_absolute_windows_path_is_allowlisted(monkeypatch):
    import tools.bash_tool as bt

    monkeypatch.setattr(bt, "IS_WINDOWS", True)
    tool = bt.BashTool()
    assert tool._is_safe(r"C:\Tools\foo.exe --flag")[0] is True
    assert tool._is_safe("C:/Tools/foo.exe --flag")[0] is True
    assert tool._is_safe('"C:\\Tools\\foo.exe" --flag')[0] is True
    # Drive-relative (no separator) is NOT an absolute executable path.
    assert tool._is_safe("C:foo.exe --flag")[0] is False


def test_bash_rejects_unlisted_prefix_without_bypass_hint():
    import asyncio

    from tools.bash_tool import BashTool

    out = asyncio.run(BashTool().execute(command="definitelynotacommand --x"))
    assert out.error is True
    low = out.text.lower()
    assert "bypass" not in low
    assert "script file" not in low
    assert "safety block" in low


def test_process_tool_requires_approval():
    from core.approval_hook import ToolPermissionLevel, lookup_permission
    from tools.utility_tools import ProcessTool

    assert ProcessTool.permission_level == "REQUIRES_APPROVAL"
    assert lookup_permission("Process") == ToolPermissionLevel.REQUIRES_APPROVAL


def test_process_tool_shares_bash_allowlist():
    import asyncio

    from tools.utility_tools import ProcessTool

    out = asyncio.run(ProcessTool().execute(op="start", command="bash -c whoami"))
    assert out.error is True
    assert "Refused to start background process" in out.text


# ── Native Anthropic transport in core.llm_client ────────────────────

ANTHROPIC_BASE = "https://api.anthropic.com/v1"


class _StreamResp:
    def __init__(self, lines, status=200):
        self.status_code = status
        self._lines = lines
        self.request = httpx.Request("POST", f"{ANTHROPIC_BASE}/messages")

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def aiter_lines(self):
        for line in self._lines:
            yield line

    async def aread(self):
        return b""

    @property
    def text(self):
        return "\n".join(self._lines)

    def json(self):
        return {"error": {"message": self.text}}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}", request=self.request, response=self
            )


class _PostResp:
    def __init__(self, payload, status=200):
        self.status_code = status
        self._payload = payload
        self.request = httpx.Request("POST", f"{ANTHROPIC_BASE}/messages")

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}", request=self.request, response=self
            )

    def json(self):
        return self._payload

    @property
    def text(self):
        return json.dumps(self._payload)


class _FakeAsyncClient:
    calls: list = []
    stream_action = None  # None | _StreamResp | Exception
    post_resp = None

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def stream(self, method, url, headers=None, json=None):
        type(self).calls.append(
            {
                "kind": "stream",
                "method": method,
                "url": url,
                "headers": headers or {},
                "json": json or {},
            }
        )
        action = type(self).stream_action
        if isinstance(action, Exception):
            raise action
        return action

    async def post(self, url, headers=None, json=None):
        type(self).calls.append(
            {"kind": "post", "url": url, "headers": headers or {}, "json": json or {}}
        )
        return type(self).post_resp


@pytest.fixture()
def anthropic_client(monkeypatch):
    from core.llm_client import LLMClient

    _FakeAsyncClient.calls = []
    _FakeAsyncClient.stream_action = None
    _FakeAsyncClient.post_resp = None
    monkeypatch.setattr("core.llm_client.httpx.AsyncClient", _FakeAsyncClient)
    return LLMClient(
        api_key="sk-ant-test",
        base_url=ANTHROPIC_BASE,
        model="claude-sonnet-5.5",
        max_tokens=1024,
        max_retries=0,
        base_delay=0.001,
        provider="anthropic",
    )


def test_is_anthropic_detection(anthropic_client):
    from core.llm_client import LLMClient

    assert anthropic_client._is_anthropic() is True
    other = LLMClient("k", "https://api.deepseek.com/v1", "deepseek-chat", provider="deepseek")
    assert other._is_anthropic() is False


def test_to_anthropic_messages_conversion():
    from core.llm_client import LLMClient

    system, msgs = LLMClient._to_anthropic_messages(
        [
            {"role": "system", "content": "be brief"},
            {"role": "user", "content": "hi"},
            {
                "role": "assistant",
                "content": "checking",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "Read", "arguments": '{"file_path": "a.py"}'},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call_1", "content": "file body"},
            {"role": "user", "content": "thanks"},
        ]
    )
    assert system == "be brief"
    assert msgs[0] == {"role": "user", "content": [{"type": "text", "text": "hi"}]}
    assert msgs[1]["role"] == "assistant"
    assert msgs[1]["content"][1]["type"] == "tool_use"
    assert msgs[1]["content"][1]["input"] == {"file_path": "a.py"}
    # tool result + following user text merged into one user turn
    assert msgs[2]["role"] == "user"
    assert msgs[2]["content"][0] == {
        "type": "tool_result",
        "tool_use_id": "call_1",
        "content": "file body",
    }
    assert msgs[2]["content"][1] == {"type": "text", "text": "thanks"}


def test_to_anthropic_tools_conversion():
    from core.llm_client import LLMClient

    out = LLMClient._to_anthropic_tools(
        [
            {
                "type": "function",
                "function": {
                    "name": "Read",
                    "description": "read a file",
                    "parameters": {"type": "object", "properties": {}},
                },
            }
        ]
    )
    assert out == [
        {
            "name": "Read",
            "description": "read a file",
            "input_schema": {"type": "object", "properties": {}},
        }
    ]


def test_anthropic_stream_assembles_text_thinking_and_tool_calls(anthropic_client):
    import asyncio

    lines = [
        "event: message_start",
        'data: {"type":"message_start","message":{"usage":{"input_tokens":10,"output_tokens":0}}}',
        'data: {"type":"content_block_start","index":0,"content_block":{"type":"thinking","thinking":""}}',
        'data: {"type":"content_block_delta","index":0,"delta":{"type":"thinking_delta","thinking":"hmm"}}',
        'data: {"type":"content_block_start","index":1,"content_block":{"type":"text","text":""}}',
        'data: {"type":"content_block_delta","index":1,"delta":{"type":"text_delta","text":"Hel"}}',
        'data: {"type":"content_block_delta","index":1,"delta":{"type":"text_delta","text":"lo"}}',
        'data: {"type":"content_block_start","index":2,"content_block":{"type":"tool_use","id":"toolu_1","name":"Read","input":{}}}',
        'data: {"type":"content_block_delta","index":2,"delta":{"type":"input_json_delta","partial_json":"{\\"file_path\\": "}}',
        'data: {"type":"content_block_delta","index":2,"delta":{"type":"input_json_delta","partial_json":"\\"a.py\\"}"}}',
        'data: {"type":"message_delta","delta":{"stop_reason":"tool_use"},"usage":{"output_tokens":5}}',
        'data: {"type":"message_stop"}',
    ]
    _FakeAsyncClient.stream_action = _StreamResp(lines)
    tokens: list[str] = []
    thinks: list[str] = []
    msg = asyncio.run(
        anthropic_client.chat_stream(
            [
                {"role": "system", "content": "sys"},
                {"role": "user", "content": "hi"},
            ],
            tools=[
                {
                    "type": "function",
                    "function": {
                        "name": "Read",
                        "description": "d",
                        "parameters": {"type": "object"},
                    },
                }
            ],
            stream_callback=tokens.append,
            think_callback=thinks.append,
        )
    )
    call = _FakeAsyncClient.calls[0]
    assert call["kind"] == "stream"
    assert call["url"] == f"{ANTHROPIC_BASE}/messages"
    assert call["headers"]["x-api-key"] == "sk-ant-test"
    assert call["headers"]["anthropic-version"] == "2023-06-01"
    assert "Authorization" not in call["headers"]
    assert call["json"]["system"] == "sys"
    assert call["json"]["stream"] is True
    assert call["json"]["tools"][0]["input_schema"] == {"type": "object"}

    assert msg["content"] == "Hello"
    assert tokens == ["Hel", "lo"]
    assert msg["reasoning_content"] == "hmm"
    assert thinks == ["hmm"]
    tc = msg["tool_calls"][0]
    assert tc["id"] == "toolu_1"
    assert tc["function"]["name"] == "Read"
    assert json.loads(tc["function"]["arguments"]) == {"file_path": "a.py"}
    assert msg["_usage"] == {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
    assert msg["_finish_reason"] == "tool_calls"


def test_anthropic_stream_falls_back_to_non_streaming(anthropic_client):
    import asyncio

    _FakeAsyncClient.stream_action = httpx.ConnectError("nope")
    _FakeAsyncClient.post_resp = _PostResp(
        {
            "content": [
                {"type": "text", "text": "fallback ok"},
                {"type": "tool_use", "id": "toolu_2", "name": "Bash", "input": {"command": "ls"}},
            ],
            "usage": {"input_tokens": 3, "output_tokens": 4},
            "stop_reason": "max_tokens",
        }
    )
    msg = asyncio.run(
        anthropic_client.chat_stream(
            [{"role": "user", "content": "hi"}],
            stream_callback=lambda _t: None,
        )
    )
    assert [c["kind"] for c in _FakeAsyncClient.calls] == ["stream", "post"]
    assert _FakeAsyncClient.calls[1]["json"]["stream"] is False
    assert msg["content"] == "fallback ok"
    assert msg["tool_calls"][0]["function"]["arguments"] == '{"command": "ls"}'
    assert msg["_finish_reason"] == "length"
    assert msg["_usage"]["total_tokens"] == 7


def test_anthropic_401_returns_api_error_without_retry(anthropic_client):
    import asyncio

    _FakeAsyncClient.stream_action = _StreamResp(
        ['{"error":{"message":"invalid x-api-key"}}'], status=401
    )
    msg = asyncio.run(anthropic_client.chat_stream([{"role": "user", "content": "hi"}]))
    assert len(_FakeAsyncClient.calls) == 1
    assert msg["content"].startswith("[API Error: 401]")
    assert "invalid x-api-key" in msg["content"]
