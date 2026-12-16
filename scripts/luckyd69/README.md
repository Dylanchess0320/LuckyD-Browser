# LuckyD 69

Recursive artifact improvement loop for the LuckyD stack. The script is the
constitution (budget gates + append-only ledger + standing-order generator).
The intelligence is a LuckyD Code agent session that follows the generated
`cycle-prompt.md`. Manual start only: you are the budget gate.

## The ritual (per cycle)

```
python scripts/luckyd69/luckyd69.py begin        # 1. open a gated cycle
# 2. point a LuckyD Code session at scripts/luckyd69/cycle-prompt.md and let it work
python scripts/luckyd69/luckyd69.py record merged --sha <sha> --note "..."   # 3. log outcome
```

Or double-click `run-69.bat` for step 1.

## First-time setup (once)

```
python scripts/luckyd69/luckyd69.py selftest      # must end with: SELFTEST OK
python scripts/luckyd69/luckyd69.py baseline      # captures HEAD sha + pytest score
```

## Budget gates (enforced by the script, not by willpower)

| Gate | Default | Dollar mapping (~$0.25/cycle) |
|---|---|---|
| cycles per day | 4 | ~$1/day |
| cycles per month | 60 | ~$15/month hard ceiling |
| plateau stop | 3 consecutive no-merge cycles | stops at the ceiling instead of burning cash |

`begin` refuses to open a cycle when a gate trips. Nothing is spent on a
refusal. Plateau release requires an explicit `begin --reset-plateau` — that
is you deciding the ceiling was premature.

## What counts as a win

Only the private verify loop: `python -m pytest -q` inside a worktree.
A merge is legal only if score >= baseline score AND failed+errors are not
worse than baseline. Never weaken a test to make it pass. No new deps.

## Files

- `luckyd69.py` — engine (stdlib only)
- `baseline.json` — current ratchet: sha + verify score
- `state.json` — gate counters (do not hand-edit)
- `history.jsonl` — append-only ledger of every begin/record/baseline
- `cycle-prompt.md` — the standing order, regenerated each cycle
- `selftest-report.txt` — output of the last selftest

## Hard rules (also baked into every cycle prompt)

Never touch `.env`, `schedules.db`, `providers.json`, or anything under
AppData. The ledger is append-only. If verify is flaky twice in a row,
record `none` and stop.

After notable merges, re-run `baseline` to refresh full pass/fail counts.
