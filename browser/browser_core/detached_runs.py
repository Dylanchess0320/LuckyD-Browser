"""Detached agent runs — long jobs that survive tab close.

A browser-side process manager for one-shot agent runs. The run is a
REAL subprocess owned by the BROWSER APP (not any tab): closing the
/runs tab — or never opening one — changes nothing for the job. State
persists in the user data dir, so:

* submit → POST /runs/submit (or the /runs page) spawns the coding-agent
  CLI one-shot (``--json --max-turns N <prompt>``) with output streaming
  to ``DATA_DIR/detached/<id>.log``;
* reconnect → GET /runs lists every run with live status; GET
  /runs/log streams incremental output — any tab, any time;
* completion → a QTimer in BrowserApp polls the manager and toasts
  "Detached run finished" the moment a run completes (the page also
  shows it);
* cancel → POST /runs/cancel kills the whole process tree
  (``taskkill /T /F`` on Windows — a plain kill leaves the CLI's
  children alive, the crash repros learned this the hard way).

Honesty: runs whose process vanished with a previous browser shutdown
are listed as ``abandoned``, never silently resurrected.

The CLI discovery reuses terminal_server._cli_command (setting → env →
Desktop exe → repo exe → frozen bundle → live source) so detached runs
launch exactly the CLI the terminal tab uses.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import threading
import time
import uuid
from pathlib import Path

from browser_core.settings import DATA_DIR

RUNS_DIR = DATA_DIR / "detached"
STATE_PATH = DATA_DIR / "detached_runs.json"
#: Prompt is stored truncated (it can be huge and may carry user text).
PROMPT_SNIPPET = 200
DEFAULT_MAX_TURNS = 8
DEFAULT_TIMEOUT_SEC = 1800


def _now() -> float:
    return time.time()


class DetachedRunManager:
    """Owns the run processes + persisted state. Thread-safe enough for
    HTTP worker threads + the GUI poll timer (a lock around the dict)."""

    def __init__(self, state_path: Path | None = None, cmd_builder=None):
        self._state_path = Path(state_path) if state_path else STATE_PATH
        self._cmd_builder = cmd_builder  # tests: (prompt, max_turns) -> [cmd]
        self._runs: dict[str, dict] = {}
        self._procs: dict[str, subprocess.Popen] = {}
        self._lock = threading.Lock()
        RUNS_DIR.mkdir(parents=True, exist_ok=True)
        self._load()

    # ── persistence ─────────────────────────────────────────────────

    def _load(self) -> None:
        try:
            data = json.loads(self._state_path.read_text(encoding="utf-8-sig"))
        except Exception:
            data = {}
        if isinstance(data, dict):
            self._runs = {
                k: v for k, v in data.items() if isinstance(v, dict)
            }
        # A previous browser process owned these — its death took the
        # processes with it. Say so instead of lying "running".
        for run in self._runs.values():
            if run.get("status") == "running":
                run["status"] = "abandoned"

    def _save(self) -> None:
        try:
            tmp = self._state_path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(self._runs, indent=1), encoding="utf-8"
            )
            tmp.replace(self._state_path)
        except Exception:
            pass  # persistence is best-effort; the processes don't care

    # ── CLI discovery ────────────────────────────────────────────────

    def _command(self, prompt: str, max_turns: int) -> list[str]:
        if self._cmd_builder is not None:
            return list(self._cmd_builder(prompt, max_turns))
        from browser_core.terminal_server import _cli_command

        cmd = _cli_command("")
        # Unattended like worktree children: nobody will click an
        # approval for a detached run — the queued approval path would
        # deadlock it (probed live in the worktree round). The sandbox
        # hook, blocklist and audit log still bound the child.
        cmd += [
            "--json",
            "--permission-mode",
            "bypassPermissions",
            "--max-turns",
            str(max_turns),
            prompt,
        ]
        return cmd

    @staticmethod
    def _cwd_for(cmd: list[str]) -> str:
        """Work next to the CLI's own project (frozen semantics)."""
        for part in cmd[1:]:
            if str(part).lower().endswith((".py", ".exe")):
                try:
                    return str(Path(part).resolve().parent)
                except (OSError, ValueError):
                    break
        return os.getcwd()

    # ── lifecycle ─────────────────────────────────────────────────────

    def submit(
        self,
        prompt: str,
        name: str = "",
        max_turns: int = DEFAULT_MAX_TURNS,
        timeout_sec: int = DEFAULT_TIMEOUT_SEC,
    ) -> dict:
        prompt = str(prompt or "").strip()
        if not prompt:
            return {"state": "error", "error": "prompt required"}
        max_turns = max(1, min(int(max_turns or DEFAULT_MAX_TURNS), 40))
        run_id = f"{time.strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}"
        log_path = RUNS_DIR / f"{run_id}.log"
        try:
            cmd = self._command(prompt, max_turns)
        except Exception as exc:
            return {"state": "error", "error": f"agent CLI unavailable: {exc}"}
        entry = {
            "id": run_id,
            "name": (str(name or "").strip() or prompt[:40]),
            "prompt": prompt[:PROMPT_SNIPPET],
            "status": "running",
            "started": _now(),
            "ended": None,
            "exit": None,
            "timeout_sec": int(timeout_sec),
            "max_turns": max_turns,
            "log": str(log_path),
        }
        try:
            log_fh = log_path.open("w", encoding="utf-8", errors="replace")
            flags = 0
            if os.name == "nt":
                flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            proc = subprocess.Popen(
                cmd,
                cwd=self._cwd_for(cmd),
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                creationflags=flags,
            )
        except Exception as exc:
            return {"state": "error", "error": f"spawn failed: {exc}"}
        entry["pid"] = proc.pid
        with self._lock:
            self._runs[run_id] = entry
            self._procs[run_id] = proc
            self._save()
        return {"state": "ok", "id": run_id, "name": entry["name"]}

    def poll(self) -> list[dict]:
        """Refresh statuses; return runs that JUST completed this poll."""
        finished: list[dict] = []
        with self._lock:
            for run_id, run in self._runs.items():
                proc = self._procs.get(run_id)
                if run.get("status") != "running" or proc is None:
                    continue
                code = proc.poll()
                if code is None:
                    # Enforce the run's own timeout budget.
                    if _now() - float(run.get("started", _now())) > int(
                        run.get("timeout_sec", DEFAULT_TIMEOUT_SEC)
                    ):
                        self._cancel_pid(run_id, run)
                        run["status"] = "timeout"
                        run["ended"] = _now()
                        run["exit"] = "timeout"
                        finished.append(run)
                    continue
                run["status"] = "done" if code == 0 else "failed"
                run["exit"] = code
                run["ended"] = _now()
                self._procs.pop(run_id, None)
                finished.append(run)
            if finished:
                self._save()
        return finished

    def list(self) -> list[dict]:
        self.poll()
        with self._lock:
            runs = sorted(
                self._runs.values(),
                key=lambda r: float(r.get("started", 0)),
                reverse=True,
            )
            return [
                {k: v for k, v in run.items() if k != "prompt"} for run in runs
            ]

    def get(self, run_id: str) -> dict | None:
        self.poll()
        with self._lock:
            run = self._runs.get(str(run_id))
            return dict(run) if run else None

    def log_tail(self, run_id: str, since_chars: int = 0) -> dict:
        run = self.get(run_id)
        if run is None:
            return {"state": "error", "error": "no such run"}
        try:
            text = Path(run.get("log", "")).read_text(
                encoding="utf-8", errors="replace"
            )
        except Exception:
            text = ""
        since = max(0, int(since_chars or 0))
        return {
            "state": "ok",
            "id": run.get("id"),
            "status": run.get("status"),
            "total_chars": len(text),
            "text": text[since:][-8000:],
        }

    def cancel(self, run_id: str) -> dict:
        with self._lock:
            run = self._runs.get(str(run_id))
            if run is None:
                return {"state": "error", "error": "no such run"}
            if run.get("status") not in ("running",):
                return {"state": "ok", "already": run.get("status")}
            self._cancel_pid(str(run_id), run)
            run["status"] = "cancelled"
            run["ended"] = _now()
            run["exit"] = "cancelled"
            self._procs.pop(str(run_id), None)
            self._save()
        return {"state": "ok", "id": run_id, "status": "cancelled"}

    def _cancel_pid(self, run_id: str, run: dict) -> None:
        """Kill the process TREE — a bare kill leaves the CLI's children."""
        pid = run.get("pid")
        if os.name == "nt" and pid:
            with contextlib.suppress(Exception):
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    capture_output=True, timeout=15,
                )
            return
        proc = self._procs.get(run_id)
        if proc is not None:
            with contextlib.suppress(Exception):
                proc.kill()


#: Process-wide manager (BrowserApp owns it).
_manager: DetachedRunManager | None = None


def get_run_manager() -> DetachedRunManager:
    global _manager
    if _manager is None:
        _manager = DetachedRunManager()
    return _manager
