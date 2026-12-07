"""ReadMore — page through a truncated tool result (continuation, S2).

The ToolResultHandler registers a continuation whenever a result is
truncated (serving chunks of the original text via a callback). This tool
is the agent-facing retrieval path: pass the truncated result's call_id
and receive the next chunk. Read-only replay of already-approved output,
so it is ALWAYS_ALLOW.
"""

from __future__ import annotations

from typing import Any

from core.tool_result_handler import get_tool_result_handler

from .base import ToolBase, ToolOutput
from .registry import register_tool


class ReadMoreTool(ToolBase):
    name = "ReadMore"
    description = (
        "Read the next part of a previously truncated tool result. When a "
        "result was truncated, its text ends with a ReadMore hint naming the "
        "call_id; pass that call_id here to page through the remaining parts. "
        "Each call returns the next chunk and says whether more parts remain."
    )
    aliases = ["ContinueReading", "ReadNext"]
    permission_level = "ALWAYS_ALLOW"  # matches the approval-hook table
    parameters = {
        "call_id": {
            "type": "string",
            "description": "The tool_call_id of the truncated result",
            "required": True,
        },
    }

    async def execute(self, call_id: str = "", **kwargs: Any) -> ToolOutput:
        handler = get_tool_result_handler()
        cid = str(call_id or "").strip()
        if not cid:
            return ToolOutput(text="Error: call_id is required.", error=True)
        chunk = handler.advance_continuation(cid)
        if chunk is None:
            return ToolOutput(
                text=(
                    f"No remaining parts for call_id '{cid}' (unknown id, "
                    "already fully read, or the continuation expired)."
                ),
                error=True,
            )
        has_more = bool(chunk.metadata.get("has_more"))
        # Raw chunk text: the agent loop's result pipeline records it and
        # applies backpressure exactly like any other tool result.
        suffix = "" if has_more else "\n[final part]"
        return ToolOutput(
            text=chunk.text + suffix,
            metadata={"has_more": has_more, "call_id": cid},
        )


register_tool(ReadMoreTool())
