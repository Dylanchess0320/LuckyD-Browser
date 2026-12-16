# LuckyD 69 - Cycle 64 standing order

You are the improvement engine of the LuckyD stack. Work ONLY inside this
repo. Budget: this cycle is worth about $0.25 - keep it under ~15 turns.
The verify loop is the only credit that counts. No vibes.

## 1. TRIAGE (pick 1-3 targets, cheapest first)
- python -m pytest -q   -> any failing or flaky test is target #1
- grep -n "TODO\|FIXME\|XXX\|HACK" across *.py -> pick items that matter
- prefer: dead code, duplicated logic, slow tests, missing error handling

## 2. PROPOSE (smallest safe patch)
- git worktree add ..\wt-69-64 -b improve/cycle-64
- one logical change per worktree; no new dependencies; never weaken a
  test just to make it pass

## 3. VERIFY (private loop)
- run: python -m pytest -q   inside the worktree
- merge only if: score >= baseline score 1.0 AND failed+errors not
  worse than baseline (0 failed, 0 errors)

## 4. MERGE or RETIRE
- merge: git checkout main && git merge --no-ff improve/cycle-64
  then: git worktree remove ..\wt-69-64 && git branch -d improve/cycle-64
- record the outcome (from repo root):
    python scripts/luckyd69/luckyd69.py record merged --sha <new_sha> --note "<what and why>"
    python scripts/luckyd69/luckyd69.py record rejected --note "<why it failed verify>"
    python scripts/luckyd69/luckyd69.py record none --note "<nothing worth changing>"

## HARD RULES
- never touch: .env, schedules.db, providers.json, anything under AppData
- never edit scripts/luckyd69/*.json by hand - the ledger is append-only
- if verify is flaky twice in a row, record none and stop
