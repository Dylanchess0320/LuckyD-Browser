"""Command blocklist hardening: bypass spellings blocked, false positives allowed.

The blocklist is a backstop, not a sandbox, but the spellings a reviewer
demonstrated must not slip through: split/long rm flags, abbreviated
PowerShell parameters, and reversed del switches. Equally, harmless
commands that merely contain the word "format" must pass.
"""

from __future__ import annotations

import pytest

from sandbox import is_safe

BLOCKED = [
    # rm: combined, split, reversed, and long flag spellings
    "rm -rf /",
    "rm -r -f /",
    "rm -f -r /home",
    "rm -fr /etc",
    "rm --recursive --force /",
    "rm --force --recursive /var",
    "rm -v -rf /",
    'rm -rf "/"',
    "rm -rf ~",
    "rm -rf C:\\Users",
    # PowerShell: abbreviated parameters, either order, ri alias
    "Remove-Item C:\\Users -r -fo",
    "Remove-Item C:\\Users -fo -r",
    "Remove-Item C:\\Users -Recurse -Force",
    "remove-item ./logs -Force -Recurse",
    "Remove-Item -r -fo C:\\Users",
    "ri C:\\Users -r -fo",
    # cmd: del switches either order; rd/rmdir on a drive root
    "del /f /s C:\\x",
    "del /s /f C:\\x",
    "rd /s /q C:\\",
    "rmdir /q /s D:\\data",
    # drive formatting still blocked
    "format C:",
    "format.com D: /fs:ntfs",
    "Clear-RecycleBin -f",
]

ALLOWED = [
    # false positives the old bare "format" pattern caught
    "ruff format .",
    "ruff format --check .",
    "git log --format %h",
    "git log --format=%h -5",
    # relative / single-flag deletes stay allowed
    "rm -rf ./build",
    "rm -f file.txt",
    "rm file.txt",
    "Remove-Item ./logs -Recurse",
    "Remove-Item file.txt -Force",
    "del /f file.txt",
    "echo hello",
]


@pytest.mark.parametrize("cmd", BLOCKED)
def test_blocklist_bypass_spellings_blocked(cmd: str) -> None:
    safe, reason = is_safe(cmd)
    assert safe is False, cmd
    assert "BLOCKED" in reason


@pytest.mark.parametrize("cmd", ALLOWED)
def test_blocklist_false_positives_allowed(cmd: str) -> None:
    safe, reason = is_safe(cmd)
    assert safe is True, f"{cmd}: {reason}"
