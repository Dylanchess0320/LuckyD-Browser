"""Built-in verify loop — lint + affected tests + typecheck after code edits.

The single-shot LspDiagnostics tool answers "is this file correct" when the
model asks; this module answers it AUTOMATICALLY: after every agent
Write/Edit on a code file, the agent loop runs this loop and appends the
report to the tool result, so ground truth reaches the model without it
having to remember to ask:

  1. lint    — ruff ``check --fix`` on the file (safe fixes only, bounded
               cycles), then a final re-check; what remains is reported;
  2. types   — mypy single-file for Python (persistent per-process cache,
               follow-imports silent) or the real compiler via
               tools.lsp_diagnostics (tsc) for TS/JS;
  3. tests   — the affected pytest files discovered next to the edited
               file (``tests/test_<stem>*.py``, capped), run with a hard
               timeout;
  4. review  — an INDEPENDENT fresh-context pass over the diff (reviewer
               supplied by the agent loop: different prompt, no shared
               working memory) before the change is declared done.
               OPT-IN, off by default (see above): a second model pass
               per edit, so it only runs when explicitly enabled.

Opt-out: ``LUCKYD_NO_VERIFY=1`` (env) or ``/verify off`` (session).
The independent reviewer is OPT-IN (off by default): it only runs when
``LUCKYD_VERIFY_REVIEW=1`` (env) or ``/verify review on`` (session)
enables it - the mechanical legs (lint/types/tests) always run while
the loop is on. The reviewer agent itself runs with the loop disabled
— no nested loops. Fail-open by design: every leg degrades to an
honest note and the edit result itself is never lost.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

_RUFF_TIMEOUT = 60.0
_MYPY_TIMEOUT = 120.0
_TEST_TIMEOUT = float(os.environ.get("LUCKYD_VERIFY_TEST_TIMEOUT", "150"))
_REVIEW_TIMEOUT = float(os.environ.get("LUCKYD_VERIFY_REVIEW_TIMEOUT", "240"))
_MAX_AUTOFIX_CYCLES = 2
_MAX_TEST_FILES = 3
_MAX_ISSUES = 8
_MAX_FAILURES = 5
_MAX_DIFF_CHARS = 6000
_MAX_VERDICT_CHARS = 600

_PY_SUFFIX = ".py"
_TS_SUFFIXES = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")

_MYPY_LINE = re.compile(r"^(.+?):(\d+)(?::(\d+))?: (error|warning): (.*)$")

#: Per-process mypy cache (pid-suffixed: xdist workers never contend).
_MYPY_CACHE = Path(tempfile.gettempdir()) / f"luckyd-verify-mypy-{os.getpid()}"

#: Reviewer callback: fresh-context pass over the diff -> verdict text.
Reviewer = Callable[[str], Awaitable[str]]

_enabled = True

#: Independent-reviewer default: OFF. The reviewer costs a second model
#: pass (and up to _REVIEW_TIMEOUT latency) per edit, so it only runs
#: when explicitly opted in (LUCKYD_VERIFY_REVIEW=1 or /verify review on).
_review_enabled = False


def is_enabled() -> bool:
    """Loop state: session flag AND the env opt-out both apply."""
    if os.environ.get("LUCKYD_NO_VERIFY", "").strip().lower() in ("1", "true", "yes", "on"):
        return False
    return _enabled


def set_enabled(value: bool) -> None:
    global _enabled
    _enabled = bool(value)


def is_review_enabled() -> bool:
    """Reviewer state: the loop must be on, then env opt-in or session flag."""
    if not is_enabled():
        return False
    env = os.environ.get("LUCKYD_VERIFY_REVIEW", "").strip().lower()
    if env in ("1", "true", "yes", "on"):
        return True
    if env in ("0", "false", "no", "off"):
        return False
    return _review_enabled


def set_review_enabled(value: bool) -> None:
    global _review_enabled
    _review_enabled = bool(value)


def is_code_file(path: str | Path) -> bool:
    suffix = Path(path).suffix.lower()
    return suffix == _PY_SUFFIX or suffix in _TS_SUFFIXES


# ── process plumbing ────────────────────────────────────────────────────


async def _run_cmd(args: list[str], timeout: float, cwd: Path | None = None) -> tuple[int, str]:
    """Run one CLI leg; returns (exit_code, combined output). Never raises.

    npm-style .cmd shims can't be spawned by bare name on Windows — resolve
    with which() first (the lsp_diagnostics lesson).
    """
    resolved = shutil.which(args[0])
    if resolved is not None:
        args = [resolved, *args[1:]]
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            cwd=str(cwd) if cwd else None,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
    except Exception as exc:
        return 127, f"could not run {args[0]}: {exc}"
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        with contextlib.suppress(Exception):
            proc.kill()
        return 124, "timed out"
    return proc.returncode or 0, (out or b"").decode("utf-8", errors="replace")


# ── leg 1: lint with bounded auto-fix cycles ─────────────────────────────


async def _lint_leg(path: Path) -> dict:
    """ruff --fix (safe fixes, bounded cycles) then a final clean check."""
    if importlib.util.find_spec("ruff") is None:
        return {"state": "skipped", "note": "ruff not installed"}
    try:
        before = path.read_bytes()
    except Exception:
        return {"state": "error", "note": "unreadable file"}
    autofixed = False
    for _ in range(_MAX_AUTOFIX_CYCLES):
        code, _ = await _run_cmd(
            [sys.executable, "-m", "ruff", "check", "--fix", str(path)],
            _RUFF_TIMEOUT,
            cwd=path.parent,
        )
        try:
            after = path.read_bytes()
        except Exception:
            break
        changed = after != before
        if changed:
            autofixed = True
            before = after
        if code == 0 or not changed or code in (124, 127):
            break  # done, or --fix has nothing more it can do
    code, out = await _run_cmd(
        [sys.executable, "-m", "ruff", "check", str(path)], _RUFF_TIMEOUT, cwd=path.parent
    )
    if code == 0:
        return {"state": "clean", "autofixed": autofixed, "issues": []}
    issues = [
        line.strip() for line in out.splitlines() if line.strip() and not line.startswith("Found ")
    ]
    issues = [i for i in issues if not i.startswith("[")]  # rule-closing markers
    return {
        "state": "issues",
        "autofixed": autofixed,
        "issues": issues[:_MAX_ISSUES],
    }


# ── leg 2: typecheck (mypy single-file, or the real TS compiler) ─────────


async def _types_leg(path: Path) -> dict:
    suffix = path.suffix.lower()
    if suffix == _PY_SUFFIX:
        if importlib.util.find_spec("mypy") is None:
            return {"state": "skipped", "note": "mypy not installed"}
        code, out = await _run_cmd(
            [
                sys.executable,
                "-m",
                "mypy",
                "--follow-imports=silent",
                "--no-error-summary",
                f"--cache-dir={_MYPY_CACHE}",
                str(path),
            ],
            _MYPY_TIMEOUT,
            cwd=path.parent,
        )
        if code == 124:
            return {"state": "error", "note": "mypy timed out"}
        issues: list[str] = []
        for line in out.splitlines():
            match = _MYPY_LINE.match(line.strip())
            if match:
                issues.append(
                    f"{match.group(2)}:{match.group(3) or '1'} {match.group(4)}: {match.group(5)}"
                )
        issues = issues[:_MAX_ISSUES]
        return {"engine": "mypy", "state": "clean" if not issues else "issues", "issues": issues}
    # TS/JS: the real compiler through the existing single-shot engine.
    try:
        from tools.lsp_diagnostics import diagnose_file

        result = await diagnose_file(str(path))
    except Exception as exc:
        return {"state": "error", "note": f"diagnose_file failed: {exc}"[:120]}
    if result.get("state") == "unavailable":
        return {"state": "skipped", "note": str(result.get("error", ""))[:120]}
    diags = [str(d) for d in (result.get("diagnostics") or [])][:_MAX_ISSUES]
    return {
        "engine": str(result.get("engine") or "tsc"),
        "state": "clean" if not diags else "issues",
        "issues": diags,
    }


# ── leg 3: the affected tests ────────────────────────────────────────────


def find_affected_tests(path: Path) -> list[Path]:
    """tests/test_<stem>*.py discovered near the file (walk up, capped).

    Stops at the first ``tests`` directory found above the file — that is
    the project's test tree; no match there means no affected tests.

    A file that is itself a test (``tests/test_widget.py`` — pytest's own
    ``test_*.py`` collection pattern) is included directly: its stem already
    starts with ``test_``, so the ``test_<stem>*`` globs below would look
    for ``test_test_widget.py`` and never find it.
    """
    stem = path.stem
    matches: set[Path] = set()
    if path.name.startswith("test_") and path.suffix.lower() == _PY_SUFFIX:
        matches.add(path)
    for base in [path.parent, *list(path.parent.parents)[:3]]:
        tests_dir = base / "tests"
        if not tests_dir.is_dir():
            continue
        globbed = set(tests_dir.glob(f"test_{stem}.py")) | set(tests_dir.glob(f"test_{stem}_*.py"))
        return sorted(m for m in (matches | globbed) if m.is_file())[:_MAX_TEST_FILES]
    return sorted(m for m in matches if m.is_file())[:_MAX_TEST_FILES]


async def _tests_leg(path: Path) -> dict:
    if path.suffix.lower() != _PY_SUFFIX:
        return {"state": "skipped", "note": "non-Python file: no pytest leg", "files": []}
    files = find_affected_tests(path)
    if not files:
        return {"state": "skipped", "note": "no matching tests found near the file", "files": []}
    root = files[0].parent.parent
    code, out = await _run_cmd(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "--tb=line",
            "-rf",
            "-p",
            "no:cacheprovider",
            *[str(f) for f in files],
        ],
        _TEST_TIMEOUT,
        cwd=root,
    )
    if code == 124:
        return {
            "state": "error",
            "note": "affected tests timed out",
            "files": [f.name for f in files],
        }
    failures = [line.strip() for line in out.splitlines() if line.startswith("FAILED")][
        :_MAX_FAILURES
    ]
    summary = ""
    for line in reversed(out.splitlines()):
        if " passed" in line or " failed" in line or " error" in line or " no tests ran" in line:
            summary = line.strip()
            break
    if code == 5:
        return {
            "state": "skipped",
            "note": "matching test file collected no tests",
            "files": [f.name for f in files],
        }
    return {
        "state": "passed" if code == 0 else "failed",
        "summary": summary,
        "failures": failures,
        "files": [f.name for f in files],
    }


# ── leg 4: independent fresh-context review ─────────────────────────────


def _git_root(path: Path) -> Path | None:
    for base in [path.parent, *list(path.parent.parents)[:5]]:
        if (base / ".git").exists():
            return base
    return None


def _full_as_new(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""
    return f"(new file: {path.name})\n{text}"


def _diff_for_review(path: Path) -> str:
    """Best-effort diff of the just-edited file for the reviewer.

    Working-tree diff first; if the edit was already committed (the
    opt-in auto-commit-per-change flow commits inside the tool), fall back
    to the last commit's change to this file; otherwise show the full
    content as a new file. Never raises.
    """
    try:
        root = _git_root(path)
        git = shutil.which("git")
        if root is not None and git is not None:
            rel = path.relative_to(root)
            out = subprocess.run(  # nosec B603 (fixed argv, no shell)
                [git, "diff", "--", str(rel)],
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=15,
            )
            if out.stdout.strip():
                return out.stdout[:_MAX_DIFF_CHARS]
            out = subprocess.run(  # nosec B603
                [git, "diff", "HEAD~1", "--", str(rel)],
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=15,
            )
            if out.stdout.strip():
                return out.stdout[:_MAX_DIFF_CHARS]
    except Exception:
        pass
    return _full_as_new(path)[:_MAX_DIFF_CHARS]


async def _review_leg(path: Path, reviewer: Reviewer | None) -> dict:
    if reviewer is None:
        return {"state": "skipped", "note": "no independent reviewer available"}
    diff = _diff_for_review(path)
    if not diff.strip():
        return {"state": "skipped", "note": "no diff/content available to review"}
    try:
        verdict = await asyncio.wait_for(reviewer(diff), timeout=_REVIEW_TIMEOUT)
    except asyncio.TimeoutError:
        return {"state": "error", "note": "independent review timed out"}
    except Exception as exc:
        return {"state": "error", "note": f"reviewer failed: {exc}"[:140]}
    return {"state": "ok", "verdict": str(verdict or "").strip()[:_MAX_VERDICT_CHARS]}


# ── the loop ────────────────────────────────────────────────────────────


async def run_verify_loop(file_path: str | Path, reviewer: Reviewer | None = None) -> dict:
    """Run all verify legs for one just-edited file. Never raises."""
    path = Path(file_path)
    report: dict[str, Any] = {"file": str(path)}
    try:
        if not path.is_file():
            report["skipped"] = "file not found"
            return report
        if not is_enabled():
            report["skipped"] = "verify loop disabled"
            return report
        suffix = path.suffix.lower()
        if suffix == _PY_SUFFIX:
            report["lint"] = await _lint_leg(path)
            report["types"] = await _types_leg(path)
            report["tests"] = await _tests_leg(path)
        elif suffix in _TS_SUFFIXES:
            report["types"] = await _types_leg(path)
            report["tests"] = {
                "state": "skipped",
                "note": "non-Python file: no pytest leg",
                "files": [],
            }
        else:
            report["skipped"] = "not a code file"
            return report
        if is_review_enabled():
            report["review"] = await _review_leg(path, reviewer)
        # Reviewer is opt-in: when off, no review key at all, so the
        # rendered [verify] block shows only the legs that actually ran.
    except Exception as exc:  # fail-open: the report degrades, never raises
        report["internal_error"] = str(exc)[:200]
    return report


def render_report(report: dict) -> str:
    """The compact ``[verify]`` block appended to the tool result."""
    if not report or report.get("skipped"):
        return ""
    parts: list[str] = []

    lint = report.get("lint") or {}
    if lint:
        if lint.get("state") == "clean":
            parts.append("ruff: clean" + (" (auto-fixed)" if lint.get("autofixed") else ""))
        elif lint.get("state") == "issues":
            detail = "; ".join(lint.get("issues", []))[:280]
            parts.append(f"ruff: {len(lint.get('issues', []))} issue(s) remain — {detail}")
        else:
            parts.append(f"ruff: {lint.get('state')}: {lint.get('note', '')}"[:120])

    types = report.get("types") or {}
    if types:
        engine = str(types.get("engine") or "mypy")
        if types.get("state") == "clean":
            parts.append(f"{engine}: clean")
        elif types.get("state") == "issues":
            detail = "; ".join(types.get("issues", []))[:280]
            parts.append(f"{engine}: {len(types.get('issues', []))} issue(s) — {detail}")
        else:
            parts.append(f"{engine}: {types.get('state')}: {types.get('note', '')}"[:120])

    tests = report.get("tests") or {}
    if tests:
        if tests.get("state") == "passed":
            parts.append(
                f"tests: {tests.get('summary') or 'passed'} ({', '.join(tests.get('files', []))})"
            )
        elif tests.get("state") == "failed":
            detail = (tests.get("failures") or [""])[0][:200]
            parts.append(f"tests: FAILED ({', '.join(tests.get('files', []))}) — {detail}")
        elif tests.get("state") == "error":
            parts.append(f"tests: {tests.get('note', 'error')}"[:120])
        else:
            parts.append(f"tests: {tests.get('note', 'skipped')}"[:120])

    review = report.get("review") or {}
    if review:
        if review.get("state") == "ok":
            verdict = str(review.get("verdict", ""))
            verdict_lines = reversed(verdict.splitlines())
            line = next((v for v in verdict_lines if "VERDICT:" in v), verdict)
            parts.append(f"review (fresh-context): {line.strip()}"[:300])
        elif review.get("state") == "error":
            parts.append(f"review: {review.get('note', 'error')}"[:140])
        else:
            parts.append(f"review: {review.get('note', 'skipped')}"[:140])

    if report.get("internal_error"):
        parts.append(f"internal: {report['internal_error']}"[:140])

    if not parts:
        return ""
    return ("\n\n[verify] " + " | ".join(parts))[:1400]
