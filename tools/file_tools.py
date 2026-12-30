"""
File manipulation tools: Read, Write, Edit, Glob, Grep.
These are the core tools every coding agent needs.
"""

from __future__ import annotations

import asyncio
import contextlib
import difflib
import fnmatch
import os
import re
import stat
import tempfile
from pathlib import Path

from .base import ToolBase, ToolOutput
from .registry import register_tool

# Credential / system paths the agent should never read or write, even though
# these tools are intentionally unconfined to any single project directory.
_SENSITIVE_PATH_MARKERS = {
    ".env",
    ".ssh",
    ".aws",
    ".netrc",
    ".npmrc",
    ".docker",
    ".gnupg",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "authorized_keys",
    "known_hosts",
    ".bash_history",
    ".zsh_history",
    ".python_history",
    ".bashrc",
    ".zshrc",
    ".bash_profile",
    ".profile",
    "shadow",
    "sam",
    "credentials",
}


def _is_sensitive_path(path: Path) -> bool:
    """Block reads/writes to credential stores and shell/system config,
    regardless of which project directory the agent is currently working in.
    Catches both the exact filename and any ancestor directory (e.g. ~/.ssh/config).
    """
    name_lower = path.name.lower()
    if name_lower in _SENSITIVE_PATH_MARKERS:
        return True
    return any(part.lower() in _SENSITIVE_PATH_MARKERS for part in path.parts)


_MAX_DIFF_CHARS = 4000


def _atomic_write_text(path: Path, content: str) -> None:
    """Write *content* atomically: temp file in the same dir + os.replace.

    A plain ``write_text`` truncates the target first, so a crash or kill
    mid-write leaves a torn file. The temp file preserves the original
    permission bits (mkstemp defaults to 0600, which would silently
    tightened every edited file) and is fsynced before the rename.
    The parent directory must exist (callers mkdir first).
    """
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        if path.exists():
            os.chmod(tmp, stat.S_IMODE(path.stat().st_mode))
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def _unified_diff(old: str, new: str, name: str) -> str:
    """Capped unified diff (empty string for a no-op change)."""
    diff = "".join(
        difflib.unified_diff(
            old.splitlines(keepends=True),
            new.splitlines(keepends=True),
            fromfile=f"a/{name}",
            tofile=f"b/{name}",
        )
    )
    if len(diff) > _MAX_DIFF_CHARS:
        return diff[:_MAX_DIFF_CHARS] + "\n... [diff truncated]"
    return diff


def _suggest_near_miss(text: str, old_string: str) -> str:
    """'Did you mean line N: ...' hint for a not-found old_string (no auto-apply)."""
    lines = text.splitlines()
    target = old_string.strip().splitlines()[0].strip() if old_string.strip() else ""
    if not target or not lines:
        return ""
    stripped = [ln.strip() for ln in lines]
    matches = difflib.get_close_matches(target, stripped, n=3, cutoff=0.6)
    if not matches:
        return ""
    hints = []
    for match in matches:
        lineno = stripped.index(match) + 1
        hints.append(f"line {lineno}: {match[:120]}")
    return " Closest existing line(s): " + "; ".join(hints) + "."


class ReadTool(ToolBase):
    name = "Read"
    description = "Read the contents of a file. Supports line offsets and limits."
    permission_level = "ALWAYS_ALLOW"  # matches the approval-hook table
    parameters = {
        "file_path": {"type": "string", "description": "Absolute path to the file to read"},
        "offset": {
            "type": "integer",
            "description": "Line number to start reading from (0-indexed)",
        },
        "limit": {"type": "integer", "description": "Maximum number of lines to read"},
    }

    async def execute(
        self, file_path: str, offset: int = 0, limit: int | None = None
    ) -> ToolOutput:
        try:
            path = Path(file_path).expanduser().resolve()
            if _is_sensitive_path(path):
                return ToolOutput(
                    text=f"Error: Refusing to read credential/system path: {file_path}",
                    error=True,
                )
            if not path.exists():
                return ToolOutput(text=f"Error: File not found: {file_path}", error=True)
            if path.is_dir():
                return ToolOutput(text=f"Error: Path is a directory: {file_path}", error=True)

            def _read_and_split():
                return path.read_text(encoding="utf-8", errors="replace").splitlines()

            lines = await asyncio.to_thread(_read_and_split)
            display_lines = []
            # A negative offset would wrap around via lines[-i]; clamp to 0.
            offset = max(0, offset)
            end = len(lines) if limit is None else min(offset + limit, len(lines))
            for i in range(offset, end):
                display_lines.append(f"{i:4d} | {lines[i]}")

            output = "\n".join(display_lines)
            if len(output) > 30000:
                cut = output[:30000]
                # The banner must report the lines this 30000-char cut
                # actually dropped. The old count (`len(lines) - end`)
                # tallied lines beyond the requested *range*: with
                # limit=None, end == len(lines), so a truncated read
                # always claimed "0 more lines" and the model believed
                # it had seen the whole file.
                shown = cut.count("\n")
                if cut and not cut.endswith("\n"):
                    shown += 1  # the line at the cut is partially shown
                remaining = max(len(display_lines) - shown, 0)
                output = cut + f"\n\n... [truncated, {remaining} more lines]"

            return ToolOutput(
                text=output,
                title=f"{path.name} ({len(lines)} lines, showing {offset}-{end})",
                metadata={
                    "file": str(path),
                    "total_lines": len(lines),
                    "shown_range": [offset, end],
                },
            )
        except Exception as e:
            return ToolOutput(text=f"Error reading file: {e}", error=True)


class WriteTool(ToolBase):
    name = "Write"
    description = "Create a new file or overwrite an existing file with new content."
    permission_level = "REQUIRES_APPROVAL"
    tracks_files = True
    parameters = {
        "file_path": {"type": "string", "description": "Absolute path to the file to write"},
        "content": {"type": "string", "description": "Content to write to the file"},
    }

    async def execute(self, file_path: str, content: str) -> ToolOutput:
        try:
            path = Path(file_path).expanduser().resolve()
            if _is_sensitive_path(path):
                return ToolOutput(
                    text=f"Error: Refusing to write to credential/system path: {file_path}",
                    error=True,
                )
            # Snapshot before for checkpoint
            old_content = None
            if path.exists():
                old_content = path.read_text(encoding="utf-8", errors="replace")
            path.parent.mkdir(parents=True, exist_ok=True)
            existed = path.exists()
            _atomic_write_text(path, content)
            size = path.stat().st_size
            # Record checkpoint
            try:
                from core.checkpoint import get_checkpoint_manager

                cm = get_checkpoint_manager()
                # Record checkpoint (old_content=None when the file is new —
                # undo then restores "file absent", not an empty file)
                cm.record_edit(str(path), old_content, content)
            except Exception:
                pass
            verb = "Updated" if existed else "Created"
            commit_note = ""
            try:
                from core.git_workflow import get_autocommit

                commit_note = get_autocommit().record_change(str(path), "write")
            except Exception:
                pass
            # Overwrites carry the unified diff so the model (and any
            # approval surface reading this result) sees exactly what
            # changed; brand-new files have nothing to diff against.
            diff_text = ""
            metadata: dict = {"file": str(path), "size": size, "created": not existed}
            if existed and old_content is not None:
                diff_text = _unified_diff(old_content, content, path.name)
                if diff_text:
                    metadata["diff"] = diff_text
            return ToolOutput(
                text=f"{verb} {path} ({size:,} bytes){commit_note}\n{diff_text}".rstrip(),
                title=f"{verb} {path.name}",
                metadata=metadata,
            )
        except Exception as e:
            return ToolOutput(text=f"Error writing file: {e}", error=True)


class EditTool(ToolBase):
    name = "Edit"
    description = "Edit an existing file by replacing text. Performs an exact string replacement."
    permission_level = "REQUIRES_APPROVAL"
    tracks_files = True
    parameters = {
        "file_path": {"type": "string", "description": "Absolute path to the file to edit"},
        "old_string": {
            "type": "string",
            "description": "Text to replace (must be unique in the file)",
        },
        "new_string": {"type": "string", "description": "Text to replace it with"},
        "replace_all": {
            "type": "boolean",
            "description": "Replace all occurrences instead of just the first",
        },
    }

    async def execute(
        self, file_path: str, old_string: str, new_string: str, replace_all: bool = False
    ) -> ToolOutput:
        try:
            path = Path(file_path).expanduser().resolve()
            if _is_sensitive_path(path):
                return ToolOutput(
                    text=f"Error: Refusing to edit credential/system path: {file_path}",
                    error=True,
                )
            if not path.exists():
                return ToolOutput(text=f"Error: File not found: {file_path}", error=True)

            # An empty old_string matches between every character (and str.count
            # reports len+1 hits), so replace_all=True would shred the file.
            if not old_string:
                return ToolOutput(text="Error: old_string must not be empty", error=True)

            def _not_found(original: str) -> ToolOutput:
                hint = _suggest_near_miss(original, old_string)
                return ToolOutput(text=f"Error: old_string not found in file.{hint}", error=True)

            def _do_edit() -> ToolOutput | tuple[int, str, str]:
                original = path.read_text(encoding="utf-8")
                if not replace_all:
                    count = original.count(old_string)
                    if count == 0:
                        return _not_found(original)
                    if count > 1:
                        return ToolOutput(
                            text=f"Error: old_string found {count} times in file. Use replace_all=True or make it more specific.",
                            error=True,
                        )
                    new_content = original.replace(old_string, new_string, 1)
                else:
                    count = original.count(old_string)
                    if count == 0:
                        return _not_found(original)
                    new_content = original.replace(old_string, new_string)

                _atomic_write_text(path, new_content)
                return count, original, new_content

            result = await asyncio.to_thread(_do_edit)
            if isinstance(result, ToolOutput):
                return result

            count, original, new_content = result
            try:
                from core.checkpoint import get_checkpoint_manager

                cm = get_checkpoint_manager()
                cm.record_edit(str(path), original, new_content)
            except Exception:
                pass
            commit_note = ""
            try:
                from core.git_workflow import get_autocommit

                commit_note = get_autocommit().record_change(str(path), "edit")
            except Exception:
                pass
            diff_text = _unified_diff(original, new_content, path.name)
            metadata = {"file": str(path), "replacements": count}
            if diff_text:
                metadata["diff"] = diff_text
            text_out = f"Replaced {count} occurrence(s) in {path.name}{commit_note}"
            if diff_text:
                text_out += f"\n{diff_text}"
            return ToolOutput(
                text=text_out,
                title=f"Edited {path.name}",
                metadata=metadata,
            )
        except Exception as e:
            return ToolOutput(text=f"Error editing file: {e}", error=True)


class GlobTool(ToolBase):
    name = "Glob"
    description = "Find files matching a glob pattern. Supports ** and * wildcards."
    permission_level = "ALWAYS_ALLOW"  # matches the approval-hook table
    parameters = {
        "pattern": {
            "type": "string",
            "description": "Glob pattern (e.g., '**/*.py', 'src/**/*.ts')",
        },
        "path": {
            "type": "string",
            "description": "Directory to search in (defaults to current directory)",
        },
    }

    async def execute(self, pattern: str, path: str = ".") -> ToolOutput:
        try:
            base = Path(path).expanduser().resolve()
            matches = sorted(base.glob(pattern))
            # Filter out common ignore dirs
            ignore = {".git", "__pycache__", "node_modules", ".venv", "venv", ".tox", ".mypy_cache"}
            filtered = [str(m) for m in matches if not any(p.name in ignore for p in m.parents)]

            shown = filtered[:200]
            output = "\n".join(f"  {p}" for p in shown)
            if len(filtered) > 200:
                output += f"\n  ... and {len(filtered) - 200} more matches"
            return ToolOutput(
                text=output,
                title=f"{len(filtered)} matches for '{pattern}'",
                metadata={"pattern": pattern, "count": len(filtered)},
            )
        except Exception as e:
            return ToolOutput(text=f"Error in glob: {e}", error=True)


class GrepTool(ToolBase):
    name = "Grep"
    description = "Search for a regex pattern in file contents."
    permission_level = "ALWAYS_ALLOW"  # matches the approval-hook table
    parameters = {
        "pattern": {"type": "string", "description": "Regular expression pattern to search for"},
        "path": {"type": "string", "description": "Directory or file to search in"},
        "glob": {"type": "string", "description": "File glob pattern to filter (e.g., '*.py')"},
        "output_mode": {
            "type": "string",
            "description": "Output format: content, files_with_matches, or count",
        },
    }

    async def execute(
        self, pattern: str, path: str = ".", glob: str = "", output_mode: str = "content"
    ) -> ToolOutput:
        try:
            base = Path(path).expanduser().resolve()
            if not base.is_dir() and _is_sensitive_path(base):
                return ToolOutput(
                    text=f"Error: Refusing to search credential/system path: {path}",
                    error=True,
                )
            compiled = re.compile(pattern)

            def _search():
                files = list(base.rglob("*")) if base.is_dir() else [base]
                if glob:
                    files = [f for f in files if fnmatch.fnmatch(f.name, glob)]

                results: list[str] = []
                match_count = 0
                seen_files = set()

                for f in sorted(files):
                    if not f.is_file():
                        continue
                    # Matched lines are file contents: apply the same
                    # credential-path policy as Read so .env & friends can
                    # never leak into the transcript from a directory walk.
                    if _is_sensitive_path(f):
                        continue
                    if any(
                        p.name in {".git", "__pycache__", "node_modules", ".venv"}
                        for p in f.parents
                    ):
                        continue
                    try:
                        content = f.read_text(encoding="utf-8", errors="replace")
                    except Exception:
                        continue

                    file_matches = []
                    for i, line in enumerate(content.splitlines(), 1):
                        if compiled.search(line):
                            file_matches.append((i, line))
                            match_count += 1

                    if file_matches:
                        seen_files.add(str(f))
                        if output_mode == "files_with_matches":
                            results.append(str(f))
                        elif output_mode == "count":
                            results.append(f"{f!s}: {len(file_matches)} matches")
                        else:
                            results.append(f"\n  {f}:")
                            for lineno, line in file_matches[:20]:
                                results.append(f"    {lineno:4d}: {line[:150]}")
                            if len(file_matches) > 20:
                                results.append(f"    ... and {len(file_matches) - 20} more matches")

                return results, match_count, seen_files

            results, match_count, seen_files = await asyncio.to_thread(_search)

            if not results:
                return ToolOutput(text=f"No matches for '{pattern}'", title="0 matches")
            output = "\n".join(results)
            if len(output) > 8000:
                output = output[:8000] + "\n... [truncated]"
            return ToolOutput(
                text=output,
                title=f"{match_count} matches in {len(seen_files)} files",
                metadata={
                    "pattern": pattern,
                    "match_count": match_count,
                    "files_count": len(seen_files),
                },
            )
        except re.error as e:
            return ToolOutput(text=f"Invalid regex: {e}", error=True)
        except Exception as e:
            return ToolOutput(text=f"Error in grep: {e}", error=True)


# Auto-register
for _tool in (ReadTool(), WriteTool(), EditTool(), GlobTool(), GrepTool()):
    register_tool(_tool)
