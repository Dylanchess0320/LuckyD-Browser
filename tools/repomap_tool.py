"""RepoMap tool — compact, relevance-ranked repo map for agent context."""

from __future__ import annotations

from .base import ToolBase, ToolOutput
from .registry import register_tool


class RepoMapTool(ToolBase):
    """Compact repo map: symbols + signatures, ranked for the task."""

    name = "RepoMap"
    description = (
        "Show a compact map of the repository: every code file distilled to its "
        "classes/functions with signatures, relevance-ranked against a query and "
        "fitted to a token budget. Call this BEFORE Glob/Grep when you need to "
        "understand where things live — it costs one tool call instead of a "
        "dozen exploratory reads."
    )
    permission_level = "ALWAYS_ALLOW"
    aliases = ["RepoIndex", "CodeMap"]
    parameters = {
        "query": {
            "type": "string",
            "description": "Task terms (e.g. 'password storage dpapi') — files whose "
            "names/symbols match rank first",
        },
        "max_tokens": {
            "type": "integer",
            "description": "Approximate token budget for the map (default 3000)",
        },
    }

    async def execute(self, query: str = "", max_tokens: int = 3000) -> ToolOutput:
        try:
            max_tokens = max(500, min(int(max_tokens), 12000))
        except (TypeError, ValueError):
            max_tokens = 3000
        try:
            from core.repo_map import build_repo_map

            text = build_repo_map(query=query, max_tokens=max_tokens)
        except Exception as exc:
            return ToolOutput(text=f"Error building repo map: {exc}", error=True)
        return ToolOutput(
            text=text,
            title="Repo map",
            metadata={"query": query, "max_tokens": max_tokens},
        )


register_tool(RepoMapTool())
