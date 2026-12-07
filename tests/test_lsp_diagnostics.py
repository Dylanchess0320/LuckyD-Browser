"""Ground-truth LSP diagnostics (continuation item 5): pyright/mypy + tsc.

Unit tests mock the engine subprocesses so they run on any machine;
the live-engine tests execute pyright, mypy and tsc for real (installed
on the shipped platform) and are skipped elsewhere. The tool never
raises: missing binaries surface as honest "unavailable" results naming
the install. The real pyright/tsc runs also pin the Windows npm .cmd-shim
fix: bare binary names can't be spawned there, resolved paths can.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

import agent  # noqa: F401  (registers the full production tool set)
from tools.lsp_diagnostics import (
    _MYPY_LINE,
    _TSC_LINE,
    Diagnostic,
    LspDiagnosticsTool,
    availability,
    diagnose_file,
)
from tools.registry import registry

IS_MYPY = availability()["mypy"]
IS_PYRIGHT = availability()["pyright"]
IS_TSC = availability()["tsc"]


# ── parsers ──────────────────────────────────────────────────────────────


class TestParsers:
    def test_mypy_line_regex(self):
        line = "mod.py:12:7: error: Incompatible types in assignment  [assignment]"
        m = _MYPY_LINE.match(line)
        assert m
        file, line_no, col, severity, message, code = m.groups()
        assert (file, line_no, col, severity) == ("mod.py", "12", "7", "error")
        assert code == "assignment"
        assert "Incompatible types" in message

    def test_mypy_line_without_column(self):
        m = _MYPY_LINE.match("mod.py:3: error: boom")
        assert m and m.group(2) == "3" and m.group(5) == "boom"

    def test_tsc_line_regex(self):
        m = _TSC_LINE.match("app.ts(5,7): error TS2322: Type 'x' is not assignable")
        assert m
        assert m.group(5) == "TS2322"
        assert "not assignable" in m.group(6)

    def test_diagnostic_render(self):
        d = Diagnostic("a.py", 3, 1, "error", "boom", "assignment")
        assert d.render() == "a.py:3:1 error: boom [assignment]"
        d2 = Diagnostic("a.py", 3, 1, "warning", "w")
        assert d2.render().endswith("warning: w")


# ── routing ──────────────────────────────────────────────────────────────


class TestRouting:
    @pytest.mark.asyncio
    async def test_missing_file(self):
        result = await diagnose_file("Z:/definitely/not/here.py")
        assert result["state"] == "error"

    @pytest.mark.asyncio
    async def test_unsupported_extension(self, tmp_path: Path):
        f = tmp_path / "data.txt"
        f.write_text("hello", encoding="utf-8")
        result = await diagnose_file(str(f))
        assert result["state"] == "error"
        assert "unsupported" in result["error"]

    @pytest.mark.asyncio
    async def test_missing_ts_engine_is_honest(self, tmp_path: Path):
        f = tmp_path / "app.ts"
        f.write_text("const x: number = 'oops';\n", encoding="utf-8")
        with patch("tools.lsp_diagnostics._has", return_value=False):
            result = await diagnose_file(str(f))
        assert result["state"] == "unavailable"
        assert "npm install -g typescript" in result["error"]

    @pytest.mark.asyncio
    async def test_missing_python_engines_are_honest(self, tmp_path: Path):
        f = tmp_path / "mod.py"
        f.write_text("x: int = 'oops'\n", encoding="utf-8")
        with (
            patch("tools.lsp_diagnostics._has", return_value=False),
            patch("tools.lsp_diagnostics._mypy", return_value=None),
        ):
            result = await diagnose_file(str(f))
        assert result["state"] == "unavailable"
        assert "npm install -g pyright" in result["error"]


# ── engine outputs (mocked subprocess) ────────────────────────────────────


class TestEngines:
    @pytest.mark.asyncio
    async def test_pyright_json_parsed(self, tmp_path: Path):
        f = tmp_path / "mod.py"
        f.write_text("x: int = 'oops'\n", encoding="utf-8")
        payload = {
            "summary": {"errorCount": 1},
            "generalDiagnostics": [
                {
                    "file": str(f),
                    "severity": "error",
                    "message": "Expression of type cannot be assigned",
                    "range": {"start": {"line": 0, "character": 0}},
                    "rule": "reportAssignmentType",
                }
            ],
        }

        async def fake_run(args, cwd):
            return 1, json.dumps(payload)

        with (
            patch("tools.lsp_diagnostics._has", return_value=True),
            patch("tools.lsp_diagnostics._run", fake_run),
        ):
            result = await diagnose_file(str(f))
        assert result["state"] == "ok"
        assert result["engine"] == "pyright"
        assert result["errors"] == 1
        assert "reportAssignmentType" in result["diagnostics"][0]
        assert ":1:1 error:" in result["diagnostics"][0]

    @pytest.mark.asyncio
    async def test_pyright_preferred_over_mypy(self, tmp_path: Path):
        f = tmp_path / "mod.py"
        f.write_text("x = 1\n", encoding="utf-8")
        called = []

        async def fake_run(args, cwd):
            called.append(args[0])
            return 0, ""

        async def fake_mypy(path):
            called.append("mypy")
            return []

        with (
            patch("tools.lsp_diagnostics._has", return_value=True),
            patch("tools.lsp_diagnostics._run", fake_run),
            patch("tools.lsp_diagnostics._mypy", fake_mypy),
        ):
            result = await diagnose_file(str(f))
        assert result["engine"] == "pyright"
        assert "mypy" not in called

    @pytest.mark.asyncio
    async def test_mypy_fallback_used_when_no_pyright(self, tmp_path: Path):
        f = tmp_path / "mod.py"
        f.write_text("x = 1\n", encoding="utf-8")

        async def fake_mypy(path):
            return [Diagnostic(str(path), 1, 1, "error", "bad type", "assignment")]

        with (
            patch("tools.lsp_diagnostics._has", return_value=False),
            patch("tools.lsp_diagnostics._mypy", fake_mypy),
        ):
            result = await diagnose_file(str(f))
        assert result["engine"] == "mypy"
        assert result["errors"] == 1

    @pytest.mark.asyncio
    async def test_tsc_filters_other_files(self, tmp_path: Path):
        f = tmp_path / "app.ts"
        f.write_text("const x: number = 'oops';\n", encoding="utf-8")
        out = (
            "node_modules/other.ts(1,1): error TS2304: Cannot find name 'y'\n"
            "app.ts(1,7): error TS2322: bad assignment\n"
        )

        async def fake_run(args, cwd):
            return 2, out

        with (
            patch("tools.lsp_diagnostics._has", return_value=True),
            patch("tools.lsp_diagnostics._run", fake_run),
        ):
            result = await diagnose_file(str(f))
        assert result["engine"] == "tsc"
        assert result["total"] == 1
        assert "TS2322" in result["diagnostics"][0]

    @pytest.mark.asyncio
    async def test_timeout_becomes_one_error(self, tmp_path: Path):
        f = tmp_path / "app.ts"
        f.write_text("const x = 1;\n", encoding="utf-8")

        async def fake_run(args, cwd):
            return 124, "diagnostics timed out"

        with (
            patch("tools.lsp_diagnostics._has", return_value=True),
            patch("tools.lsp_diagnostics._run", fake_run),
        ):
            result = await diagnose_file(str(f))
        assert result["diagnostics"] == [
            f"{f}:1:1 error: diagnostics timed out".replace("\\", "/")
        ] or result["diagnostics"][0].endswith("diagnostics timed out")


# ── tool shape ───────────────────────────────────────────────────────────


class TestTool:
    def test_registered_and_advertised(self):
        from core.agent_loop import ALWAYS_ADVERTISED_TOOLS

        assert registry.get("lspdiagnostics") is not None
        assert "lspdiagnostics" in ALWAYS_ADVERTISED_TOOLS

    def test_permission_always_allow(self):
        from core.approval_hook import resolve_permission_level

        level = resolve_permission_level("lspdiagnostics", registry.get("lspdiagnostics"))
        assert level.value.upper() == "ALWAYS_ALLOW"

    @pytest.mark.asyncio
    async def test_execute_unavailable_is_not_an_error(self, tmp_path: Path):
        f = tmp_path / "app.ts"
        f.write_text("const x = 1;\n", encoding="utf-8")
        with patch("tools.lsp_diagnostics._has", return_value=False):
            out = await LspDiagnosticsTool().execute(file_path=str(f))
        assert out.error is False
        assert "npm install -g typescript" in out.text

    @pytest.mark.asyncio
    async def test_execute_missing_file(self):
        out = await LspDiagnosticsTool().execute(file_path="Z:/nope.py")
        assert out.error is True


# ── live engine (mypy is installed on the shipped platform) ──────────────


class TestLiveMypy:
    @pytest.mark.asyncio
    @pytest.mark.skipif(not IS_MYPY, reason="mypy not installed")
    async def test_real_type_error_caught(self, tmp_path: Path):
        f = tmp_path / "broken.py"
        f.write_text(
            "def add(a: int, b: int) -> int:\n    return a + b\n\n"
            "result: str = add(1, 2)  # int assigned to str\n",
            encoding="utf-8",
        )
        result = await diagnose_file(str(f))
        assert result["state"] == "ok"
        assert result["engine"] in ("pyright", "mypy")
        assert result["errors"] >= 1
        assert any(":4:" in d for d in result["diagnostics"])

    @pytest.mark.asyncio
    @pytest.mark.skipif(not IS_MYPY, reason="mypy not installed")
    async def test_clean_file_passes(self, tmp_path: Path):
        f = tmp_path / "clean.py"
        f.write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
        result = await diagnose_file(str(f))
        assert result["state"] == "ok"
        assert result["errors"] == 0


# ── live engines (npm .cmd shims — regression: bare-name spawn) ───────────


class TestLivePyright:
    """Real pyright run — regression guard for the Windows .cmd-shim fix.

    _run() used to spawn the bare binary name, which Windows CreateProcess
    can't resolve to npm's .cmd shims (FileNotFoundError WinError 2); these
    tests fail loudly if that ever comes back.
    """

    @pytest.mark.asyncio
    @pytest.mark.skipif(not IS_PYRIGHT, reason="pyright not installed")
    async def test_real_type_error_caught(self, tmp_path: Path):
        f = tmp_path / "broken.py"
        f.write_text(
            "def add(a: int, b: int) -> int:\n    return a + b\n\n"
            "result: str = add(1, 2)  # int assigned to str\n",
            encoding="utf-8",
        )
        result = await diagnose_file(str(f))
        assert result["state"] == "ok"
        assert result["engine"] == "pyright"
        assert result["errors"] >= 1
        assert any(":4:" in d for d in result["diagnostics"])


class TestLiveTsc:
    """Real tsc run — regression guard for the Windows .cmd-shim fix."""

    @pytest.mark.asyncio
    @pytest.mark.skipif(not IS_TSC, reason="tsc not installed")
    async def test_real_type_error_caught(self, tmp_path: Path):
        f = tmp_path / "broken.ts"
        f.write_text('const n: number = "oops";\n', encoding="utf-8")
        result = await diagnose_file(str(f))
        assert result["state"] == "ok"
        assert result["engine"] == "tsc"
        assert result["errors"] >= 1
        assert any("TS2322" in d and ":1:" in d for d in result["diagnostics"])
