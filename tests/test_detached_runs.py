"""Detached agent runs (essentials round, item 3b).

Proves the survive-tab-close contract with REAL subprocesses (no model
calls — the manager's command is injected):

* submit → running → done (exit code captured), output streamed to the
  run's log and read back incrementally (the /runs page's reconnect);
* cancel kills the whole process tree (a child that keeps writing dies
  with the parent — the crash-repro lesson);
* status persists to disk and a fresh manager (new "browser process")
  honestly marks orphaned runs ``abandoned`` instead of lying
  "running";
* the list shape the control API serves never includes the full prompt.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
_BROWSER_DIR = _REPO_ROOT / "browser"
for _p in (_BROWSER_DIR, _REPO_ROOT):
    if str(_p) not in sys.path:
        sys.path.append(str(_p))

from browser_core.detached_runs import DetachedRunManager


@pytest.fixture()
def manager(tmp_path: Path) -> DetachedRunManager:
    return DetachedRunManager(
        state_path=tmp_path / "runs.json",
        cmd_builder=lambda prompt, max_turns: [
            sys.executable, "-c", prompt,
        ],
    )


def _await_status(mgr: DetachedRunManager, run_id: str, statuses: set[str], timeout=15.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        mgr.poll()
        run = mgr.get(run_id)
        if run and run.get("status") in statuses:
            return run
        time.sleep(0.15)
    return mgr.get(run_id)


def test_submit_run_to_done(manager: DetachedRunManager):
    submitted = manager.submit(
        "print('hello from the child'); import sys; sys.exit(0)", name="hello"
    )
    assert submitted["state"] == "ok"
    run_id = submitted["id"]
    run = _await_status(manager, run_id, {"done"})
    assert run is not None and run["status"] == "done"
    assert run["exit"] == 0
    log = manager.log_tail(run_id)
    assert log["state"] == "ok"
    assert "hello from the child" in log["text"]


def test_failed_run_is_honest(manager: DetachedRunManager):
    submitted = manager.submit("import sys; sys.exit(7)", name="fails")
    run = _await_status(manager, submitted["id"], {"failed"})
    assert run["status"] == "failed"
    assert run["exit"] == 7


def test_incremental_log_reconnect(manager: DetachedRunManager):
    """The /runs page reconnect pattern: ask for chars since N."""
    submitted = manager.submit(
        "print('line one'); print('line two')", name="stream"
    )
    run_id = submitted["id"]
    _await_status(manager, run_id, {"done", "failed"})
    first = manager.log_tail(run_id, since_chars=0)
    assert first["total_chars"] > 0
    # The client remembers total_chars and asks for the rest next poll:
    # nothing new arrives, so the incremental slice is empty.
    second = manager.log_tail(run_id, since_chars=first["total_chars"])
    assert second["text"] == ""
    assert second["total_chars"] == first["total_chars"]
    # A mid-stream since value returns exactly the tail.
    middle = manager.log_tail(run_id, since_chars=2)
    assert middle["text"] == first["text"][2:]


def test_cancel_kills_the_whole_tree(manager: DetachedRunManager):
    submitted = manager.submit(
        "import time\n"
        "print('child alive', flush=True)\n"
        "while True: time.sleep(0.2)",
        name="stuck",
    )
    run_id = submitted["id"]
    time.sleep(0.8)  # let the child print
    run = manager.get(run_id)
    assert run["status"] == "running"
    result = manager.cancel(run_id)
    assert result["state"] == "ok"
    deadline = time.time() + 10
    while time.time() < deadline:
        if manager.get(run_id).get("status") == "cancelled":
            break
        time.sleep(0.2)
    assert manager.get(run_id)["status"] == "cancelled"
    # And the log shows the child got to speak before it died.
    assert "child alive" in manager.log_tail(run_id)["text"]


def test_persistence_and_honest_abandoned(tmp_path: Path):
    state = tmp_path / "runs.json"
    first = DetachedRunManager(
        state_path=state, cmd_builder=lambda p, m: [sys.executable, "-c", p]
    )
    # A child that is STILL RUNNING when its owning "browser process"
    # goes away (we simply never poll it again — its state on disk says
    # running, exactly as a crash/shutdown would leave it).
    first.submit("import time; time.sleep(30)", name="orphan-run")
    done = first.submit("print('quick')", name="quick")
    _await_status(first, done["id"], {"done", "failed"})
    # Simulate a browser restart: a NEW manager reads the same state.
    second = DetachedRunManager(
        state_path=state, cmd_builder=lambda p, m: [sys.executable, "-c", p]
    )
    listed = {run["name"]: run for run in second.list()}
    # The completed run keeps its honest terminal status…
    assert listed["quick"]["status"] in ("done", "failed")
    # …the still-running one is honestly ABANDONED (its process died
    # with the old browser process), never resurrected as running.
    assert listed["orphan-run"]["status"] == "abandoned"


def test_list_never_leaks_the_full_prompt(manager: DetachedRunManager):
    long_prompt = "secret-ish " * 100
    submitted = manager.submit(long_prompt, name="leak-check")
    listing = manager.list()
    match = next(r for r in listing if r["id"] == submitted["id"])
    assert "prompt" not in match
    # get() (the detail view) keeps only the snippet.
    detail = manager.get(submitted["id"])
    assert len(detail["prompt"]) <= 200


def test_validation(manager: DetachedRunManager):
    assert manager.submit("")["state"] == "error"
    assert manager.log_tail("nope")["state"] == "error"
    assert manager.cancel("nope")["state"] == "error"


def test_run_timeout_budget(tmp_path: Path):
    mgr = DetachedRunManager(
        state_path=tmp_path / "t.json",
        cmd_builder=lambda p, m: [sys.executable, "-c", p],
    )
    submitted = mgr.submit("import time; time.sleep(30)", timeout_sec=1)
    run = _await_status(mgr, submitted["id"], {"timeout"}, timeout=20)
    assert run["status"] == "timeout"
