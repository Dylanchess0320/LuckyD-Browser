"""
Deferred tool loading — the model pulls extra tool schemas on demand.

Task-scoped pruning (see core.agent_loop._select_tool_names) keeps per-turn
schemas small, and the system prompt carries a compact menu of every tool.
This tool closes the loop: the model sees the menu, calls ``load_tools``
with the names (or a family prefix like ``browser``) it needs, and the
schemas are attached from the next model call. Measured effect
(qa-logs/repro_lazy_tools.py, tiktoken cl100k_base): ~3.8K-6.8K fewer
tokens per request than the pre-existing full menu + pruned schemas, and
a task-mismatched keyword match can no longer strand the model without a
tool it needs.
"""

from __future__ import annotations

from typing import TypedDict

from .base import ToolBase, ToolOutput
from .registry import _first_sentence, register_tool, registry

#: Tool-name prefixes that expand to the whole family when requested.
_FAMILY_PREFIXES = (
    "browser",
    "desktop",
    "git",
    "lsp",
    "memory",
    "web",
    "webmcp",
    "http",
    "mcp",
    "schedule",
    "skill",
    "task",
    "todo",
    "subagent",
    "delegate",
    "worktree",
    "graphify",
    "minimax",
    "session",
    "data",
    "deepresearch",
    "config",
    "harness",
    "brief",
    "datetime",
    "plan",
    "context",
)


class _Resolved(TypedDict):
    loaded: list[str]
    unknown: list[str]
    descriptions: dict[str, str]


def resolve_requested(items: list[str]) -> _Resolved:
    """Resolve requested tool names / family prefixes against the registry.

    Returns ``{"loaded": [names], "unknown": [originals],
    "descriptions": {name: description}}``. Names are matched
    case-insensitively and through aliases; a bare family prefix
    (``"browser"``) expands to every tool whose name starts with it.
    ``load_tools`` itself is never a load result.
    """
    loaded: list[str] = []
    unknown: list[str] = []
    seen: set[str] = set()

    for raw in items or []:
        key = str(raw or "").strip().lower()
        if not key:
            continue
        if key == "load_tools":
            continue
        tool = registry.get(key)
        if tool is not None:
            name = tool.name.lower()
            if name not in seen and name != "load_tools":
                seen.add(name)
                loaded.append(name)
            continue
        if key in _FAMILY_PREFIXES:
            matches = [n for n in registry.list_tools() if n.startswith(key)]
            if matches:
                for name in matches:
                    if name not in seen and name != "load_tools":
                        seen.add(name)
                        loaded.append(name)
                continue
        unknown.append(str(raw).strip())

    descriptions = {}
    for name in loaded:
        tool = registry.get(name)
        if tool is not None:
            descriptions[name] = getattr(tool, "description", "") or ""
    return {"loaded": sorted(loaded), "unknown": unknown, "descriptions": descriptions}


class LoadToolsTool(ToolBase):
    """Attach more tool schemas by name (see the system prompt menu)."""

    name = "load_tools"
    description = (
        "Load additional tool schemas by name. Every available tool is listed in "
        "the tool menu in the system prompt; pass the names you need (or a single "
        "family prefix like 'browser'), and their schemas are attached from the "
        "next turn. Already-loaded tools are safe to request again."
    )
    permission_level = "ALWAYS_ALLOW"
    aliases = ["MoreTools", "LoadTool"]
    parameters = {
        "names": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Tool names or one family prefix (e.g. 'git', 'browser')",
            "required": True,
        },
    }

    async def execute(self, names: list[str] | None = None) -> ToolOutput:
        resolved = resolve_requested(list(names or []))
        loaded = resolved["loaded"]
        unknown = resolved["unknown"]
        descriptions = resolved["descriptions"]

        if not loaded and not unknown:
            return ToolOutput(
                text="Error: load_tools received no tool names. Pass names from the "
                "tool menu or a family prefix like 'browser'.",
                error=True,
            )

        lines = []
        if loaded:
            lines.append(f"Loaded {len(loaded)} tool(s); schemas attached next turn:")
            for name in loaded:
                desc = _first_sentence(descriptions.get(name, ""))
                lines.append(f"- {name}: {desc}" if desc else f"- {name}")
        else:
            lines.append("No tools loaded.")
        if unknown:
            lines.append(
                "Unknown (not in the registry): "
                + ", ".join(unknown)
                + ". Check the exact names in the tool menu."
            )
        return ToolOutput(
            text="\n".join(lines),
            title=f"Loaded {len(loaded)} tool(s)",
            metadata={"loaded": loaded, "unknown": unknown},
        )


register_tool(LoadToolsTool())
