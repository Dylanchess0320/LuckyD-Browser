#!/usr/bin/env python3
"""
LuckyD Code — VSCode Bridge

JSON-RPC-style stdin/stdout bridge between the VSCode extension
and the Python coding agent. Handles one-shot prompts, streaming
responses, and tool execution with VSCode-provided context.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import traceback
from pathlib import Path

# Ensure coding-agent is on path
AGENT_DIR = Path(__file__).parent
sys.path.insert(0, str(AGENT_DIR))

from agent import CodingAgent
from config import get_config
from memory.store import get_memory
from model_resolver import resolve_model

# Overridden by vscode-bridge.py (thin shim) to identify itself on the wire.
READY_MESSAGE = "LuckyD Code bridge ready"


async def run_agent(prompt: str, *, model: str = "auto", thinking: bool = False) -> dict:
    """Run the agent with the given prompt and return a result dict."""
    cfg = get_config()

    resolved_model = resolve_model(
        api_key=cfg["api_key"],
        base_url=cfg.get("base_url") or "",
        preferred=model,
        thinking=thinking,
    )

    agent = CodingAgent(model=resolved_model)

    try:
        response = await agent.run(prompt)
        return {
            "type": "response",
            "content": response,
            "model": resolved_model,
        }
    except Exception as e:
        return {
            "type": "error",
            "content": str(e),
            "traceback": traceback.format_exc(),
        }


async def run_agent_stream(prompt: str, *, model: str = "auto", thinking: bool = False):
    """Run the agent with streaming, yielding partial messages."""
    cfg = get_config()

    resolved_model = resolve_model(
        api_key=cfg["api_key"],
        base_url=cfg.get("base_url") or "",
        preferred=model,
        thinking=thinking,
    )

    agent = CodingAgent(model=resolved_model)

    try:
        if hasattr(agent, "stream"):
            async for chunk in agent.stream(prompt):
                yield json.dumps({"type": "chunk", "content": chunk})
            return

        # Real CodingAgent emits tokens via stream_callback during run().
        import threading as _threading

        loop = asyncio.get_running_loop()
        loop_tid = _threading.get_ident()
        queue: asyncio.Queue[object] = asyncio.Queue()
        sentinel = object()
        emitted = False

        def _on_chunk(chunk: str) -> None:
            if _threading.get_ident() == loop_tid:
                queue.put_nowait(chunk)
            else:
                loop.call_soon_threadsafe(queue.put_nowait, chunk)

        prev_cb = getattr(agent, "stream_callback", None)
        agent.stream_callback = _on_chunk

        async def _run() -> str:
            try:
                return await agent.run(prompt)
            finally:
                agent.stream_callback = prev_cb
                queue.put_nowait(sentinel)

        task = asyncio.create_task(_run())
        while True:
            item = await queue.get()
            if item is sentinel:
                break
            emitted = True
            yield json.dumps({"type": "chunk", "content": item})
        result = await task
        if not emitted and result:
            yield json.dumps({"type": "chunk", "content": result})
    except Exception as e:
        yield json.dumps({"type": "error", "content": str(e), "traceback": traceback.format_exc()})


async def handle_request(request: dict) -> dict:
    """Handle a single JSON-RPC request."""
    method = request.get("method", "")
    params = request.get("params", {})
    req_id = request.get("id", "")

    try:
        if method == "chat":
            prompt = params.get("prompt", "")
            model = params.get("model", "auto")
            thinking = params.get("thinking", False)
            result = await run_agent(prompt, model=model, thinking=thinking)
            result["id"] = req_id
            return result

        elif method == "chat_stream":
            prompt = params.get("prompt", "")
            model = params.get("model", "auto")
            thinking = params.get("thinking", False)
            async for chunk_json in run_agent_stream(prompt, model=model, thinking=thinking):
                chunk = json.loads(chunk_json)
                chunk["id"] = req_id
                print(json.dumps(chunk), flush=True)
            return {"type": "done", "id": req_id}

        elif method == "get_context":
            memory = get_memory()
            cfg = get_config()
            return {
                "type": "context",
                "id": req_id,
                "content": {
                    "model": cfg.get("model", "auto"),
                    "cwd": os.getcwd(),
                    "memory_summary": memory.summarize() if memory else "",
                },
            }

        elif method == "reset":
            return {"type": "ok", "id": req_id, "content": "Agent reset"}

        else:
            return {"type": "error", "id": req_id, "content": f"Unknown method: {method}"}

    except Exception as e:
        return {
            "type": "error",
            "id": req_id,
            "content": str(e),
            "traceback": traceback.format_exc(),
        }


def _ensure_approval_hook() -> None:
    """Register the VSCode bridge's ApprovalHook exactly once.

    Without it this entry point was the one agent surface executing
    Write/Bash/Git with no approval gate. origin="browser" is explicit:
    prompts arrive from the editor UI (browser-originated), so
    consequential calls always require individual approval. There is no
    interactive approval channel on the stdio protocol, so the callback
    denies immediately with actionable text instead of parking the call
    in the pending queue for the 300s timeout.
    """
    from core.approval_hook import ApprovalHook
    from core.hooks import get_hooks, register_plugin

    for hook in get_hooks().before_tool:
        target = getattr(hook, "__self__", hook)
        if getattr(target, "name", "") == "approval":
            return

    from core.types import ToolApprovalResult

    def _deny(request) -> ToolApprovalResult:
        scope = request.tool_name
        return ToolApprovalResult(
            approved=False,
            reason=(
                f"VSCode bridge has no interactive approval channel for '{scope}'. "
                "Allow the scope in Trust policy (Trust dashboard), or run the "
                "task in the LuckyD Browser/CLI where approvals can be answered."
            ),
        )

    register_plugin(
        ApprovalHook(approval_callback=_deny, session_id="vscode-bridge", origin="browser")
    )


async def main():
    """Main loop: read JSON requests from stdin, write JSON responses to stdout."""
    _ensure_approval_hook()
    print(json.dumps({"type": "ready", "content": READY_MESSAGE}), flush=True)

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue

        try:
            request = json.loads(line)
        except json.JSONDecodeError as e:
            print(json.dumps({"type": "error", "content": f"Invalid JSON: {e}"}), flush=True)
            continue

        result = await handle_request(request)

        # For streaming, the handle_request already printed chunks
        if result.get("type") == "done":
            continue

        print(json.dumps(result), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
