"""
Slash commands defined as markdown files in the repo-root ``slash_commands/`` dir.

Each ``*.md`` file is one command: the command name is the file stem
(``compact.md`` -> ``/compact``), the optional first line ``# /name - description``
provides the help description, and the body is the prompt template with
optional ``{args}`` placeholder support.

``handle_slash`` never calls ``agent.run`` itself: it returns text for the REPL
to display or feed back into the agent (the REPL wiring lives in main.py).
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import os
from pathlib import Path
from typing import Any

COMMANDS_DIR = Path(__file__).resolve().parent.parent / "slash_commands"

# Built-in commands that don't need a .md file (or augment one).
BUILTIN_COMMANDS: dict[str, str] = {
    "help": "List all available slash commands",
    "compact": "Summarize the conversation so far to reclaim context",
    "resume": "Restore a saved session by id: /resume <id>",
    "init": "Generate project guidance for this repo",
    "review": "Review recent changes and give a verdict",
    "goal": "Set/show the active objective: /goal <text> | /goal budget=50K | /goal pause|resume|edit|clear|status",
    "steer": "Guide the current response mid-run: /steer <guidance>",
    "btw": "Queue a follow-up after the current response: /btw <text>",
    "key": "Paste a provider API key into the shared .env: /key <provider> [key]",
    "keys": "List providers that already have a saved API key",
    "diff": "Show this session's agent commits + the working tree status",
    "autocommit": "Per-change agent commits (opt-in): /autocommit on|off|status",
    "verify": "Post-edit verification loop: /verify on|off|status|review on|off",
    "sandbox": "OS sandbox for agent tools: /sandbox status|read-only|workspace-write|full-access|"
    " network on|off| allow-domain D | deny-domain D | add-root P | remove-root P",
}


def _parse_header(first_line: str, fallback_name: str) -> tuple[str, str]:
    """Parse ``# /name - description`` (or ``# name - description``) headers."""
    name = fallback_name
    description = ""
    header = first_line.lstrip("#").strip()
    if " - " in header:
        raw_name, description = header.split(" - ", 1)
    else:
        raw_name, description = header, ""
    raw_name = raw_name.strip()
    if raw_name.startswith("/"):
        raw_name = raw_name[1:]
    if raw_name:
        name = raw_name
    return name, description.strip()


def discover_commands() -> dict[str, dict[str, str]]:
    """Scan ``COMMANDS_DIR`` for ``*.md`` files and return name -> command dicts."""
    commands: dict[str, dict[str, str]] = {}
    if not COMMANDS_DIR.is_dir():
        return commands
    for path in sorted(COMMANDS_DIR.glob("*.md")):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        description = ""
        lines = text.splitlines()
        if lines and lines[0].lstrip().startswith("#"):
            _, description = _parse_header(lines[0], path.stem)
        commands[path.stem] = {
            "name": path.stem,
            "description": description,
            "template": text,
        }
    return commands


def list_commands() -> list[tuple[str, str]]:
    """Return [(name, description)] for built-ins plus discovered .md commands."""
    discovered = discover_commands()
    result: list[tuple[str, str]] = []
    for name, description in BUILTIN_COMMANDS.items():
        if name in discovered and discovered[name]["description"]:
            description = discovered[name]["description"]
        result.append((name, description))
    for name in sorted(discovered):
        if name not in BUILTIN_COMMANDS:
            result.append((name, discovered[name]["description"]))
    return result


def _command_template(name: str, fallback: str) -> str:
    """Return the discovered template for *name*, or *fallback* if the .md is missing."""
    command = discover_commands().get(name)
    if command:
        return command["template"]
    return fallback


def _handle_help() -> str:
    lines = ["Available slash commands:"]
    for name, description in list_commands():
        suffix = f" — {description}" if description else ""
        lines.append(f"  /{name}{suffix}")
    return "\n".join(lines)


def _handle_compact(agent: Any) -> str:
    try:
        from core import compaction
    except Exception as e:
        return f"Compaction is unavailable: could not import core.compaction ({e})."
    maybe_compact = getattr(compaction, "maybe_compact", None)
    if maybe_compact is None:
        return "Compaction is unavailable: core.compaction has no maybe_compact()."
    try:
        pending = maybe_compact(agent)
        if inspect.iscoroutine(pending):
            # maybe_compact is async. The interactive REPL (main.py) awaits it
            # directly; here we can only drive it when no loop is running.
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                compacted = asyncio.run(pending)
            else:
                # Close the dropped coroutine so it does not surface as a
                # "never awaited" RuntimeWarning at GC time.
                with contextlib.suppress(Exception):
                    pending.close()
                return "COMPACT_DEFERRED"
        else:
            compacted = pending
    except Exception as e:
        return f"Compaction failed: {e}."
    return "Compaction complete." if compacted else "No compaction needed yet."


def _handle_resume(agent: Any, resume_id: str) -> str:
    if not resume_id:
        return "Usage: /resume <session-id>"
    restore = getattr(agent, "restore_session", None)
    if restore is None:
        return "/resume is not supported by this agent (no restore_session)."
    try:
        restore(resume_id)
    except Exception as e:
        return f"Could not restore session '{resume_id}': {e}."
    return f"Restored session '{resume_id}'."


def _handle_goal(agent: Any, args: str) -> str:
    """Route /goal to the agent's GoalStore (honest when agent lacks one)."""
    store = getattr(agent, "goals", None)
    if store is None or not hasattr(store, "handle_command"):
        return "/goal is not supported by this agent (no goal store)."
    try:
        return str(store.handle_command(args or ""))
    except Exception as e:
        return f"Could not update goal: {e}."


def _handle_steer(agent: Any, args: str) -> str:
    """Route /steer to agent.steer() — mid-run guidance for this response."""
    fn = getattr(agent, "steer", None)
    if fn is None:
        return "/steer is not supported by this agent."
    if not (args or "").strip():
        return "Usage: /steer <guidance>"
    try:
        return str(fn(args))
    except Exception as e:
        return f"Could not steer: {e}."


def _handle_btw(agent: Any, args: str) -> str:
    """Route /btw to agent.queue() — deferred follow-up after this response."""
    fn = getattr(agent, "queue", None)
    if fn is None:
        return "/btw is not supported by this agent."
    if not (args or "").strip():
        return "Usage: /btw <follow-up text>"
    try:
        return str(fn(args))
    except Exception as e:
        return f"Could not queue follow-up: {e}."


def _handle_key(command: str, args: str) -> str:
    """Save or list provider API keys in the shared per-user .env.

    The interactive REPL (main.py) prompts for a missing key with hidden
    input; this path covers one-shot/JSON callers that already passed the
    key inline.
    """
    from core import credentials

    if command == "keys" or args.strip().lower() in ("list", "ls"):
        rows = credentials.configured()
        if not rows:
            return "No API keys saved yet. Use: /key <provider> <key>"
        lines = ["Providers with a saved API key:"]
        for row in rows:
            note = f"  ({row['shared_label']})" if row.get("shared_label") else ""
            lines.append(f"  {row['provider']:<12} {row['env_var']:<22} {row['masked']}{note}")
        lines.append(f"  file: {credentials.user_env_path()}")
        return "\n".join(lines)

    parts = (args or "").strip().split(None, 1)
    if len(parts) < 2:
        return "Usage: /key <provider> <key>\nProviders: " + ", ".join(credentials.key_providers())
    result = credentials.set_api_key(parts[0], parts[1])
    return str(result.get("message", "Could not save the key."))


def _handle_diff(agent: Any) -> str:
    """/diff — session commits + working-tree status for the current repo."""
    try:
        from core.git_workflow import get_autocommit

        return get_autocommit().diff_view(".")
    except Exception as e:
        return f"/diff failed: {e}."


def _handle_autocommit(agent: Any, args: str) -> str:
    """/autocommit on|off|status — per-change agent commits (opt-in).

    Turning it ON first commits any pre-existing dirty work as ONE
    baseline commit, then every agent Write/Edit lands as its own
    commit.
    """
    try:
        from core.git_workflow import get_autocommit

        tracker = get_autocommit()
        arg = (args or "").strip().lower()
        if arg in ("on", "1", "true", "yes"):
            return tracker.set_enabled(True, ".")
        if arg in ("off", "0", "false", "no"):
            return tracker.set_enabled(False, ".")
        return tracker.status()
    except Exception as e:
        return f"/autocommit failed: {e}."


def _handle_sandbox(agent: Any, args: str) -> str:
    """/sandbox — view and change the OS sandbox policy for agent tools.

    Modes are SEPARATE from approval gates: read-only / workspace-write /
    full-access decide WHAT the tools may touch; the trust policy
    (ask/auto/step-through) still decides who gets asked. Refusals happen
    before approval, so a sandbox-refused call never prompts.
    """
    del agent  # policy is process-wide, not per-agent
    try:
        from core.sandbox_policy import get_sandbox_policy

        policy = get_sandbox_policy()
        parts = (args or "").split()
        if not parts:
            parts = ["status"]
        sub = parts[0].lower()
        rest = parts[1:]

        if sub == "status":
            net = policy.network
            return "\n".join(
                [
                    "OS sandbox policy:",
                    f"  mode: {policy.mode}",
                    f"  workspace roots: {', '.join(policy.roots)}",
                    f"  network: {'on' if net.get('enabled') else 'off'}"
                    f" (allow: {', '.join(net.get('allowed_domains', [])) or '—'}"
                    f" | deny: {', '.join(net.get('denied_domains', [])) or '—'})",
                    "Modes: read-only (no writes/exec) · workspace-write (confined"
                    " to roots, network off by default) · full-access (default).",
                    "Changes: /sandbox <mode> | network on|off |"
                    " allow-domain D | deny-domain D | add-root P | remove-root P",
                ]
            )
        if sub in ("read-only", "workspace-write", "full-access"):
            policy.set_mode(sub)
            return f"Sandbox mode set to {sub}."
        if sub == "network":
            value = (rest[0] if rest else "").lower()
            if value in ("on", "1", "true", "yes"):
                policy.set_network(True)
                return "Sandbox network enabled (allow/deny domain rules apply)."
            if value in ("off", "0", "false", "no"):
                policy.set_network(False)
                return "Sandbox network disabled — agent network tools are refused."
            return "Usage: /sandbox network on|off"
        if sub == "allow-domain" and rest:
            for domain in rest:
                policy.allow_domain(domain)
            return f"Allowed domain(s): {' '.join(rest)}"
        if sub == "deny-domain" and rest:
            for domain in rest:
                policy.deny_domain(domain)
            return f"Denied domain(s): {' '.join(rest)}"
        if sub == "add-root" and rest:
            for root in rest:
                policy.add_root(root)
            return f"Added workspace root(s): {' '.join(rest)}"
        if sub == "remove-root" and rest:
            for root in rest:
                policy.remove_root(root)
            return f"Removed workspace root(s): {' '.join(rest)}"
        return (
            "Usage: /sandbox status | read-only | workspace-write | full-access"
            " | network on|off | allow-domain D | deny-domain D"
            " | add-root P | remove-root P"
        )
    except Exception as e:
        return f"/sandbox failed: {e}."


def _handle_verify(agent: Any, args: str) -> str:
    """``/verify on|off|status|review on|off`` - the post-edit verification loop.

    The loop runs after every agent Write/Edit on a code file: ruff with
    safe auto-fixes, mypy (or tsc), and the affected pytest files. The
    independent fresh-context review of the diff is OPT-IN (off by
    default): it costs a second model pass per edit, so enable it only
    when you want it - ``LUCKYD_VERIFY_REVIEW=1`` (env), ``/verify on``
    (loop + reviewer), or ``/verify review on`` (reviewer only).
    ``/verify off`` (or ``LUCKYD_NO_VERIFY=1``) disables the whole loop.
    """
    del agent  # the loop is process-wide, not per-agent
    try:
        from core import verify_loop

        arg = (args or "").strip().lower()
        if arg in ("review on", "review 1", "review true", "review yes"):
            verify_loop.set_review_enabled(True)
            return (
                "Verify REVIEWER enabled: after the mechanical checks, an "
                "independent fresh-context review runs over each edit's diff "
                "(a second model pass per edit - bounded by "
                "LUCKYD_VERIFY_REVIEW_TIMEOUT=240s). Turn it off with "
                "/verify review off."
            )
        if arg in ("review off", "review 0", "review false", "review no"):
            verify_loop.set_review_enabled(False)
            return (
                "Verify REVIEWER disabled: edits still get ruff(+fix) + "
                "mypy/tsc + the affected tests, but no second-model review."
            )
        if arg in ("on", "1", "true", "yes"):
            verify_loop.set_enabled(True)
            verify_loop.set_review_enabled(True)
            return (
                "Verify loop ENABLED (reviewer ON): every code edit is "
                "followed by ruff(+fix) + mypy/tsc + the affected tests + an "
                "independent fresh-context review."
            )
        if arg in ("off", "0", "false", "no"):
            verify_loop.set_enabled(False)
            return (
                "Verify loop DISABLED for this session (LUCKYD_NO_VERIFY=1 "
                "also works). Agent edits are no longer auto-verified."
            )
        state = "enabled" if verify_loop.is_enabled() else "disabled"
        note = " (LUCKYD_NO_VERIFY=1 forces it off)" if os.environ.get("LUCKYD_NO_VERIFY") else ""
        review_state = "enabled" if verify_loop.is_review_enabled() else "disabled (opt-in)"
        return (
            f"Verify loop is {state}{note}.\n"
            f"Independent reviewer is {review_state} - enable with "
            "/verify review on or LUCKYD_VERIFY_REVIEW=1.\n"
            "After each agent Write/Edit on a code file it runs: ruff check "
            "--fix + re-check, mypy (Python) or tsc (TS/JS), and the affected "
            "pytest files."
        )
    except Exception as e:
        return f"/verify failed: {e}."


def handle_slash(text: str, agent: Any = None) -> tuple[bool, str | None]:
    """Handle a ``/command args`` line.

    Returns ``(handled, response)`` where *response* is text for the REPL to
    display or feed back into the agent. Never calls ``agent.run``.
    """
    if not text or not text.strip().startswith("/"):
        return False, None

    stripped = text.strip()[1:]
    parts = stripped.split(None, 1)
    if not parts:
        return True, "Unknown command. Try /help."
    command = parts[0].lower()
    args = parts[1] if len(parts) > 1 else ""

    if command == "help":
        return True, _handle_help()
    if command == "compact":
        return True, _handle_compact(agent)
    if command == "resume":
        return True, _handle_resume(agent, args.strip())
    if command == "goal":
        return True, _handle_goal(agent, args)
    if command == "steer":
        return True, _handle_steer(agent, args)
    if command == "btw":
        return True, _handle_btw(agent, args)
    if command in ("key", "keys"):
        return True, _handle_key(command, args)
    if command == "diff":
        return True, _handle_diff(agent)
    if command == "autocommit":
        return True, _handle_autocommit(agent, args)
    if command == "verify":
        return True, _handle_verify(agent, args)
    if command == "sandbox":
        return True, _handle_sandbox(agent, args)
    if command in ("init", "review"):
        fallback = (
            f"(No {command}.md template found.)\n\n/{command} args: {args}"
            if args
            else f"(No {command}.md template found.)"
        )
        return True, _command_template(command, fallback).replace("{args}", args)

    discovered = discover_commands()
    if command in discovered:
        template = discovered[command]["template"].replace("{args}", args)
        note = f"\n\n_Follow the prompt template above to handle this /{command} request._"
        return True, template + note

    return True, "Unknown command. Try /help."
