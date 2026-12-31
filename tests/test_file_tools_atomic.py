"""Phase-2 edit-reliability tests for tools/file_tools.py.

Guarantees pinned here:
- Write/Edit land atomically (temp file + os.replace): no torn files, no
  leftover temp files, original permission bits preserved.
- Results carry a unified diff (text + metadata) so the model and any
  approval surface see exactly what changed.
- A not-found old_string returns the closest existing line(s) as a hint
  (suggestion only — nothing is auto-applied).
"""

from __future__ import annotations

import os
import stat

import pytest

import tools.file_tools  # noqa: F401  (registers the tools)
from tools.registry import registry


@pytest.fixture()
def write_tool():
    return registry.get("write")


@pytest.fixture()
def edit_tool():
    return registry.get("edit")


def _leftovers(directory) -> list[str]:
    return [p.name for p in directory.iterdir() if p.name.endswith(".tmp")]


@pytest.mark.asyncio
async def test_write_creates_file_atomically_no_leftovers(write_tool, tmp_path):
    target = tmp_path / "created.py"
    result = await write_tool.execute(file_path=str(target), content="x = 1\n")
    assert not result.error
    assert target.read_text(encoding="utf-8") == "x = 1\n"
    assert _leftovers(tmp_path) == []
    assert result.metadata.get("created") is True
    assert "diff" not in result.metadata  # nothing to diff a new file against


@pytest.mark.asyncio
async def test_write_overwrite_preserves_mode_and_carries_diff(write_tool, tmp_path):
    target = tmp_path / "existing.txt"
    target.write_text("version: 1\n", encoding="utf-8")
    os.chmod(target, 0o640)
    result = await write_tool.execute(file_path=str(target), content="version: 2\n")
    assert not result.error
    assert target.read_text(encoding="utf-8") == "version: 2\n"
    if os.name != "nt":  # Windows has no POSIX mode bits
        assert stat.S_IMODE(target.stat().st_mode) == 0o640
    assert _leftovers(tmp_path) == []
    assert "-version: 1" in result.text and "+version: 2" in result.text
    assert result.metadata.get("diff", "").endswith("version: 2\n") or (
        "+version: 2" in result.metadata.get("diff", "")
    )


@pytest.mark.asyncio
async def test_edit_atomic_mode_preserved_and_diff(edit_tool, tmp_path):
    target = tmp_path / "app.py"
    target.write_text('GREETING = "hi"\nprint(GREETING)\n', encoding="utf-8")
    os.chmod(target, 0o644)
    result = await edit_tool.execute(
        file_path=str(target),
        old_string='GREETING = "hi"',
        new_string='GREETING = "hello"',
    )
    assert not result.error
    assert target.read_text(encoding="utf-8") == 'GREETING = "hello"\nprint(GREETING)\n'
    if os.name != "nt":  # Windows has no POSIX mode bits
        assert stat.S_IMODE(target.stat().st_mode) == 0o644
    assert _leftovers(tmp_path) == []
    assert result.metadata.get("replacements") == 1
    assert '-GREETING = "hi"' in result.text
    assert '+GREETING = "hello"' in result.text


@pytest.mark.asyncio
async def test_edit_not_found_suggests_closest_line(edit_tool, tmp_path):
    target = tmp_path / "app.py"
    target.write_text('GREETING = "hello"\nprint(GREETING)\n', encoding="utf-8")
    result = await edit_tool.execute(
        file_path=str(target),
        old_string='GREETING = "helo"',
        new_string='GREETING = "hey"',
    )
    assert result.error
    assert "not found" in result.text
    assert 'GREETING = "hello"' in result.text  # the suggestion
    assert "line 1" in result.text
    # Suggestion only: the file is untouched.
    assert target.read_text(encoding="utf-8") == 'GREETING = "hello"\nprint(GREETING)\n'


@pytest.mark.asyncio
async def test_edit_not_found_without_close_match(edit_tool, tmp_path):
    target = tmp_path / "app.py"
    target.write_text("x = 1\n", encoding="utf-8")
    result = await edit_tool.execute(
        file_path=str(target),
        old_string="something entirely unrelated here",
        new_string="y = 2",
    )
    assert result.error
    assert "not found in file" in result.text


@pytest.mark.asyncio
async def test_edit_replace_all_and_noop_diff(edit_tool, tmp_path):
    target = tmp_path / "many.txt"
    target.write_text("foo foo foo\n", encoding="utf-8")
    result = await edit_tool.execute(
        file_path=str(target),
        old_string="foo",
        new_string="bar",
        replace_all=True,
    )
    assert not result.error
    assert result.metadata.get("replacements") == 3
    assert target.read_text(encoding="utf-8") == "bar bar bar\n"


@pytest.mark.asyncio
async def test_failed_atomic_write_cleans_up(edit_tool, tmp_path, monkeypatch):
    """If os.replace fails, the temp file is removed and the original kept."""
    target = tmp_path / "keep.py"
    target.write_text("original\n", encoding="utf-8")

    def boom_replace(src, dst):
        raise OSError("simulated replace failure")

    monkeypatch.setattr("tools.file_tools.os.replace", boom_replace)
    result = await edit_tool.execute(
        file_path=str(target), old_string="original", new_string="changed"
    )
    assert result.error
    assert target.read_text(encoding="utf-8") == "original\n"
    assert _leftovers(tmp_path) == []
