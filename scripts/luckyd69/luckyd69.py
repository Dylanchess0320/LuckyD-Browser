#!/usr/bin/env python3
"""LuckyD 69 - recursive artifact improvement loop for the LuckyD stack.

This script is the constitution: budget gates, an append-only ledger,
and generation of the standing order (cycle-prompt.md). The intelligence
(triage, patches, verification) is executed by a LuckyD Code agent session
that follows the generated prompt. Manual start only - the human is the
budget gate. Stdlib only. ASCII output only.

Commands (run from repo root or anywhere):
  selftest   run internal checks, write selftest-report.txt
  baseline   capture HEAD sha + pytest score -> baseline.json
  begin      budget-gated: open a cycle, write cycle-prompt.md
  record     log a cycle outcome: merged | rejected | none
  status     show counters, gates, baseline, last events
"""

import json
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent  # scripts/luckyd69
REPO = HERE.parents[1]  # repo root
BASELINE = HERE / "baseline.json"
STATE = HERE / "state.json"
HISTORY = HERE / "history.jsonl"
PROMPT = HERE / "cycle-prompt.md"
REPORT = HERE / "selftest-report.txt"

# Budget gates (count-based; see README.md for the dollar mapping).
MAX_PER_DAY = 4  # ~1 USD/day at ~0.25 USD per cycle
MAX_PER_MONTH = 60  # ~15 USD/month hard ceiling
PLATEAU_AFTER = 3  # consecutive no-merge cycles before a hard stop


def utcnow():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def today():
    return datetime.now().strftime("%Y-%m-%d")


def month():
    return datetime.now().strftime("%Y-%m")


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, sort_keys=True)
        f.write("\n")


def log_event(evt):
    evt = dict(evt)
    evt["ts"] = utcnow()
    with open(HISTORY, "a", encoding="utf-8") as f:
        f.write(json.dumps(evt, ensure_ascii=True) + "\n")


def load_state():
    st = load_json(STATE, {})
    if st.get("today") != today():
        st["today"] = today()
        st["cycles_today"] = 0
    if st.get("month") != month():
        st["month"] = month()
        st["cycles_month"] = 0
    st.setdefault("cycles_total", 0)
    st.setdefault("cycles_today", 0)
    st.setdefault("cycles_month", 0)
    st.setdefault("consecutive_no_merge", 0)
    st.setdefault("plateau_stop", False)
    return st


def git_sha():
    try:
        p = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(REPO),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        return (p.stdout or "").strip()
    except Exception:
        return ""


def run_pytest(cwd, timeout=900):
    """Private verify loop. Returns (passed, failed, errors, tail_line)."""
    try:
        p = subprocess.run(
            [sys.executable, "-m", "pytest", "-q"],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        out = (p.stdout or "") + "\n" + (p.stderr or "")
    except subprocess.TimeoutExpired:
        return None, None, None, f"TIMEOUT after {timeout}s"
    except Exception as e:
        return None, None, None, f"ERROR: {e}"
    stripped = out.strip()
    lines = stripped.splitlines()
    tail = lines[-1] if lines else ""
    # Prefer the real pytest summary line over any noise flushed after it
    # (e.g. a leaked test server's socketserver traceback on stderr).
    for line in reversed(lines):
        if re.search(r"\d+ passed", line):
            tail = line
            break
    passed = failed = errors = None
    m = re.search(r"(\d+) passed", out)
    if m:
        passed = int(m.group(1))
    m = re.search(r"(\d+) failed", out)
    if m:
        failed = int(m.group(1))
    m = re.search(r"(\d+) error", out)
    if m:
        errors = int(m.group(1))
    return passed, failed, errors, tail


def score_of(passed, failed, errors):
    bad = (failed or 0) + (errors or 0)
    good = passed or 0
    total = good + bad
    if total == 0:
        return 0.0
    return round(good / total, 4)


def cycle_prompt(n, base):
    return """# LuckyD 69 - Cycle {n} standing order

You are the improvement engine of the LuckyD stack. Work ONLY inside this
repo. Budget: this cycle is worth about $0.25 - keep it under ~15 turns.
The verify loop is the only credit that counts. No vibes.

## 1. TRIAGE (pick 1-3 targets, cheapest first)
- python -m pytest -q   -> any failing or flaky test is target #1
- grep -n "TODO\\|FIXME\\|XXX\\|HACK" across *.py -> pick items that matter
- prefer: dead code, duplicated logic, slow tests, missing error handling

## 2. PROPOSE (smallest safe patch)
- git worktree add ..\\wt-69-{n} -b improve/cycle-{n}
- one logical change per worktree; no new dependencies; never weaken a
  test just to make it pass

## 3. VERIFY (private loop)
- run: python -m pytest -q   inside the worktree
- merge only if: score >= baseline score {score} AND failed+errors not
  worse than baseline ({failed} failed, {errors} errors)

## 4. MERGE or RETIRE
- merge: git checkout main && git merge --no-ff improve/cycle-{n}
  then: git worktree remove ..\\wt-69-{n} && git branch -d improve/cycle-{n}
- record the outcome (from repo root):
    python scripts/luckyd69/luckyd69.py record merged --sha <new_sha> --note "<what and why>"
    python scripts/luckyd69/luckyd69.py record rejected --note "<why it failed verify>"
    python scripts/luckyd69/luckyd69.py record none --note "<nothing worth changing>"

## HARD RULES
- never touch: .env, schedules.db, providers.json, anything under AppData
- never edit scripts/luckyd69/*.json by hand - the ledger is append-only
- if verify is flaky twice in a row, record none and stop
""".format(
        n=n,
        score=base.get("score", "?"),
        failed=base.get("failed", "?"),
        errors=base.get("errors", "?"),
    )


def cmd_baseline(args):
    sha = git_sha()
    if not sha:
        print("ERROR: could not read git HEAD sha. Is this inside the repo?")
        return 2
    print("Running private verify loop: python -m pytest -q (may take a while)")
    passed, failed, errors, tail = run_pytest(REPO)
    if passed is None and failed is None:
        print("ERROR: pytest produced no summary. Last line was:")
        print("  " + tail[:200])
        return 2
    data = {
        "sha": sha,
        "captured_at": utcnow(),
        "passed": passed or 0,
        "failed": failed or 0,
        "errors": errors or 0,
        "score": score_of(passed, failed, errors),
        "verify_cmd": "python -m pytest -q",
        "summary": tail[:200],
    }
    save_json(BASELINE, data)
    log_event(
        {
            "action": "baseline",
            "sha": sha,
            "score": data["score"],
            "passed": data["passed"],
            "failed": data["failed"],
        }
    )
    print("baseline.json written:")
    print(json.dumps(data, indent=2))
    return 0


def cmd_begin(args):
    st = load_state()
    if not BASELINE.exists():
        print("No baseline.json. Run first:")
        print("  python scripts/luckyd69/luckyd69.py baseline")
        return 2
    if st.get("plateau_stop"):
        print(f"PLATEAU: {PLATEAU_AFTER} consecutive cycles with no merge.")
        print("The loop has hit its ceiling and is stopped.")
        if "--reset-plateau" not in args:
            print("To force another cycle anyway:")
            print("  python scripts/luckyd69/luckyd69.py begin --reset-plateau")
            return 2
        st["plateau_stop"] = False
        st["consecutive_no_merge"] = 0
        print("Plateau manually reset. Continuing.")
    daily_override = False
    if st["cycles_today"] >= MAX_PER_DAY:
        if "--override-daily" not in args:
            print(f"DAILY CEILING reached ({st['cycles_today']}/{MAX_PER_DAY} cycles today).")
            print("Budget gate closed until tomorrow. Nothing was spent.")
            print("Owner may override on Dylan's explicit instruction:")
            print("  python scripts/luckyd69/luckyd69.py begin --override-daily")
            return 2
        # Dylan 2026-12-15: only stop at absolute best (plateau). Daily
        # gate may be overridden explicitly; monthly + plateau stay hard.
        # Every override is written to the append-only ledger.
        daily_override = True
        print(
            f"DAILY OVERRIDE: {st['cycles_today']}/{MAX_PER_DAY} today; "
            "continuing on Dylan's absolute-best instruction."
        )
    monthly_override = False
    if st["cycles_month"] >= MAX_PER_MONTH:
        if "--override-monthly" not in args:
            print(
                f"MONTHLY CEILING reached ({st['cycles_month']}/{MAX_PER_MONTH} cycles this month)."
            )
            print("Owner may override on Dylan's explicit instruction:")
            print("  python scripts/luckyd69/luckyd69.py begin --override-daily --override-monthly")
            return 2
        # Dylan 2026-12-16: override monthly gate too, keep cycling
        # until 3-no-merge plateau. Ledger-logged like daily override.
        monthly_override = True
        print(
            f"MONTHLY OVERRIDE: {st['cycles_month']}/{MAX_PER_MONTH} this month; "
            "continuing on Dylan's plateau instruction."
        )
    st["cycles_today"] += 1
    st["cycles_month"] += 1
    st["cycles_total"] += 1
    save_json(STATE, st)
    n = st["cycles_total"]
    base = load_json(BASELINE, {})
    try:
        PROMPT.write_text(cycle_prompt(n, base), encoding="utf-8")
    except Exception as e:
        print(f"ERROR: could not write cycle prompt: {e}")
        return 2
    evt = {"action": "begin", "cycle": n}
    if daily_override:
        evt["daily_override"] = True
        evt["cycles_today"] = st["cycles_today"]
    if monthly_override:
        evt["monthly_override"] = True
        evt["cycles_month"] = st["cycles_month"]
    log_event(evt)
    print(
        f"Cycle {n} opened. Gates: "
        f"{st['cycles_today']}/{MAX_PER_DAY} today, "
        f"{st['cycles_month']}/{MAX_PER_MONTH} this month."
    )
    print("Standing order written to:")
    print(f"  {PROMPT}")
    print("Next: point a LuckyD Code session at that file and let it work.")
    print("When it finishes, record the outcome:")
    print('  python scripts/luckyd69/luckyd69.py record merged|rejected|none --note "..."')
    return 0


def cmd_record(args):
    if not args or args[0] not in ("merged", "rejected", "none"):
        print('usage: record merged|rejected|none [--sha X] [--score S] [--note "..."]')
        return 2
    outcome = args[0]
    sha = ""
    score = None
    note = ""
    i = 1
    while i < len(args):
        if args[i] == "--sha" and i + 1 < len(args):
            sha = args[i + 1]
            i += 2
        elif args[i] == "--score" and i + 1 < len(args):
            try:
                score = float(args[i + 1])
            except ValueError:
                score = None
            i += 2
        elif args[i] == "--note" and i + 1 < len(args):
            note = args[i + 1]
            i += 2
        else:
            i += 1
    st = load_state()
    evt = {"action": "record", "outcome": outcome, "note": note[:300]}
    if sha:
        evt["sha"] = sha
    if score is not None:
        evt["score"] = score
    if outcome == "merged":
        st["consecutive_no_merge"] = 0
        if sha or score is not None:
            base = load_json(BASELINE, {})
            if sha:
                base["sha"] = sha
            if score is not None:
                base["score"] = score
            base["captured_at"] = utcnow()
            save_json(BASELINE, base)
    else:
        st["consecutive_no_merge"] = int(st.get("consecutive_no_merge", 0)) + 1
        if st["consecutive_no_merge"] >= PLATEAU_AFTER:
            st["plateau_stop"] = True
    save_json(STATE, st)
    log_event(evt)
    print(f"Recorded: {outcome}")
    if note:
        print(f"  note: {note[:300]}")
    if st.get("plateau_stop"):
        print(f"PLATEAU REACHED: {st['consecutive_no_merge']} consecutive no-merge cycles.")
        print("begin will refuse new cycles until --reset-plateau is passed.")
    return 0


def cmd_status(args):
    st = load_state()
    base = load_json(BASELINE, {})
    print("LuckyD 69 status")
    print(
        f"  cycles: {st['cycles_total']} total | "
        f"{st['cycles_today']}/{MAX_PER_DAY} today | "
        f"{st['cycles_month']}/{MAX_PER_MONTH} this month"
    )
    print(f"  consecutive no-merge: {st['consecutive_no_merge']} (plateau stop at {PLATEAU_AFTER})")
    if st.get("plateau_stop"):
        print("  PLATEAU STOP IS ACTIVE.")
    if base:
        print(
            f"  baseline: sha {base.get('sha')} score {base.get('score')} "
            f"({base.get('passed', 0)} passed / {base.get('failed', 0)} failed / "
            f"{base.get('errors', 0)} errors)"
        )
    else:
        print("  baseline: NOT CAPTURED")
        print("    run: python scripts/luckyd69/luckyd69.py baseline")
    if HISTORY.exists():
        try:
            lines = HISTORY.read_text(encoding="utf-8", errors="replace").strip().splitlines()
            print("  last events:")
            for ln in lines[-5:]:
                print("    " + ln[:160])
        except Exception as e:
            print(f"  (could not read history: {e})")
    return 0


def cmd_selftest(args):
    global BASELINE, STATE, HISTORY, PROMPT
    real = (BASELINE, STATE, HISTORY, PROMPT)
    tmp = Path(tempfile.mkdtemp(prefix="luckyd69-selftest-"))
    lines = []
    ok = True

    def check(name, fn):
        nonlocal ok
        try:
            fn()
            lines.append("PASS " + name)
        except Exception as e:
            ok = False
            lines.append(f"FAIL {name}: {e}")

    try:
        BASELINE = tmp / "baseline.json"
        STATE = tmp / "state.json"
        HISTORY = tmp / "history.jsonl"
        PROMPT = tmp / "cycle-prompt.md"

        def t_paths():
            assert REPO.exists() and (REPO / ".git").exists(), "repo root not found"

        def t_json():
            save_json(tmp / "j.json", {"a": 1})
            assert load_json(tmp / "j.json", {})["a"] == 1

        def t_rollover():
            save_json(
                STATE,
                {"today": "2000-01-01", "month": "2000-01", "cycles_today": 9, "cycles_month": 99},
            )
            st = load_state()
            assert st["cycles_today"] == 0 and st["cycles_month"] == 0

        def t_score():
            assert score_of(90, 10, 0) == 0.9
            assert score_of(0, 0, 0) == 0.0

        def t_parse():
            _p, _f, _e, _t = run_pytest(REPO)  # real run: must not crash
            # regex sanity on a synthetic summary instead of the live one
            out = "=== 90 passed, 2 failed, 1 error in 12.3s ==="
            mp = re.search(r"(\d+) passed", out)
            mf = re.search(r"(\d+) failed", out)
            me = re.search(r"(\d+) error", out)
            assert mp and mf and me
            assert (int(mp.group(1)), int(mf.group(1)), int(me.group(1))) == (90, 2, 1)

        def t_sha():
            assert git_sha(), "git HEAD sha unreadable"

        def t_begin_gate():
            rc = cmd_begin([])
            assert rc == 2, "begin must refuse without baseline.json"

        def t_begin_ok():
            save_json(BASELINE, {"sha": "test", "score": 0.5, "failed": 0, "errors": 0})
            rc = cmd_begin([])
            assert rc == 0 and PROMPT.exists(), "begin failed with baseline"

        def t_plateau():
            save_json(STATE, {"consecutive_no_merge": PLATEAU_AFTER - 1})
            rc = cmd_record(["none", "--note", "selftest"])
            assert rc == 0
            st = load_state()
            assert st["plateau_stop"], "plateau_stop not set"
            assert cmd_begin([]) == 2, "begin must refuse at plateau"
            assert cmd_begin(["--reset-plateau"]) == 0, "reset-plateau failed"

        def t_record_merged():
            rc = cmd_record(
                ["merged", "--sha", "abc1234", "--score", "0.91", "--note", "selftest merge"]
            )
            assert rc == 0
            st = load_state()
            assert st["consecutive_no_merge"] == 0
            base = load_json(BASELINE, {})
            assert base.get("sha") == "abc1234" and base.get("score") == 0.91

        check("paths and repo root", t_paths)
        check("json roundtrip", t_json)
        check("state day/month rollover", t_rollover)
        check("score math", t_score)
        check("pytest summary parsing", t_parse)
        check("git sha readable", t_sha)
        check("begin refuses without baseline", t_begin_gate)
        check("begin opens cycle with baseline", t_begin_ok)
        check("plateau trip and reset", t_plateau)
        check("record merged ratchets baseline", t_record_merged)
    finally:
        BASELINE, STATE, HISTORY, PROMPT = real

    lines.append("SELFTEST " + ("OK" if ok else "FAILED"))
    try:
        REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except Exception as e:
        lines.append(f"FAIL could not write report: {e}")
    for ln in lines:
        print(ln)
    print(f"report: {REPORT}")
    return 0 if ok else 2


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    rest = sys.argv[2:]
    if cmd == "selftest":
        return cmd_selftest(rest)
    if cmd == "baseline":
        return cmd_baseline(rest)
    if cmd == "begin":
        return cmd_begin(rest)
    if cmd == "record":
        return cmd_record(rest)
    if cmd == "status":
        return cmd_status(rest)
    print("usage: luckyd69.py selftest|baseline|begin|record|status")
    return 2


if __name__ == "__main__":
    sys.exit(main())
