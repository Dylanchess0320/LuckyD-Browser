# LuckyD Browser v10.9.9 - Release Notes

> **The LuckyD Code depth release: the coding agent, finished.**

**[`LuckyDBrowserSetup-10.9.9.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.9.9/LuckyDBrowserSetup-10.9.9.exe)** - Windows 10/11 x64 - per-user install - no admin needed

**[`LuckyDBrowser-Portable-10.9.9.zip`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.9.9/LuckyDBrowser-Portable-10.9.9.zip)** - unzip and run, for locked-down PCs.

---

## What's new in 10.9.9

### Full stdio LSP server

LuckyD Code now understands your code like a real editor: hover, go-to-definition, incremental edits, and live diagnostics over a stdio LSP server. Verified with a real-editor session (10/10) and 9/9 tests.

### Plan mode + AGENTS.md (`/init`)

`/init` scaffolds a project AGENTS.md, plan mode blocks writes until you approve, and project rules reach the system prompt. Verified live through full scripted sessions (12/12).

### Built-in verify loop

After every code edit, ruff + tests + typecheck auto-fix. The independent fresh-context reviewer is opt-in (off by default): enable it with `LUCKYD_VERIFY_REVIEW=1` or `/verify review on`.

### Live session meter

Tokens, context %, and $ per turn on the CLI, plus context fields on the existing `/api/cost` endpoint.

### Reachable checkpoints

`/undo <id>` rewind, `/checkpoints` list, `/checkpoint diff` - every edit snapshotted and restorable, proven by bytes-restored rewinds through real agent writes.

### Everything from the rounds since 10.9.8

- **Worktree subagents + detached agent runs** - isolated git worktrees, per-subagent context, and server-side jobs that survive tab close.
- **OS sandbox for tool execution** - workspace confinement with a network allowlist.
- **Browser translate, picture-in-picture, and notes.**
- **EasyList-scale ad blocking, password manager with in-page autofill, lazy tool loading, git-native workflow with auto-commit and RepoMap, and a guided `/setup` first-run page.**
- **Crash pass** - 0 crashes across a 15-phase smoke run (YouTube, Vimeo, Reddit, GitHub, Amazon, X, Facebook, Google Docs, and more).

### Everything from 10.9.8, included

- **OpenCode Go provider** - the $10/mo OpenCode subscription gateway as a first-class provider everywhere LuckyD talks to models.
- **Hermetic test suite on dev machines.**

### Full 10.9.9 unification

Browser, installer, in-browser terminal HUD, LuckyD Code REPL, ACP server, web harness, package metadata, and docs all report **10.9.9**.

### Test and release hygiene

- Full suite: **4,005 passed, 30 skipped, 0 failed** at release time.
- Browser selftest: **135/135**.
- New repros this round: LSP live (10/10), plan live (12/12), verify live (12/12), meter live (14/14), checkpoint live (8/8).

## Upgrading

Run `LuckyDBrowserSetup-10.9.9.exe` over your existing install - profiles, tabs, settings, workspaces, and stored keys carry over automatically. The portable ZIP is the same build with no installer.

## Known limitations

- **Windows 10/11 x64 only** for the browser. The coding-agent CLI is cross-platform Python.
- **No Chrome Web Store extensions.** Built-in userscripts are supported under Tools -> Extensions.
- **No H.264/AAC decoders** in the bundled Qt WebEngine build - some video and game-audio sites won't play.
- **Installer is not code-signed yet**, so Windows SmartScreen may warn. Upgrades are manual via the releases page.
- **Verify-loop reviewer (opt-in)**: the independent review runs a second-model pass per edit (bounded by `LUCKYD_VERIFY_REVIEW_TIMEOUT=240s`), so it is off by default. Enable with `LUCKYD_VERIFY_REVIEW=1` or `/verify review on`; disable with `/verify review off`.
- **Chromium 140** is pinned via PySide6 6.11.3 for rendering stability; security patches follow Qt's release cadence.
