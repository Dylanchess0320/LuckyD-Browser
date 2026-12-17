# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [11.2.5] - 2026-12-16

Review-fix release: loopback auth hardening, Reader Mode sanitizer, tool approval gates, native Anthropic transport, and dependency security updates (Dependabot alerts 32 to 0).

# LuckyD 11.2.5

- Origin-scoped loopback bearer auth replaces port-unscoped cookies; in-browser terminal uses an authenticated token route and WebSocket subprotocol; harness prompts reference a token file instead of embedding the token.
- Reader Mode HTML is sanitized (active content and dangerous URLs stripped) with single-pass template substitution.
- BashTool absolute Windows paths are allowlisted correctly without bypass-coaching messages; ProcessTool now requires approval and shares the allowlist gate.
- LLMClient gains a native Anthropic /v1/messages transport with streaming and fallback.
- main.py --json reads the prompt from stdin and flushes JSON events; VS Code extension parsing updated.
- pyproject.toml runtime dependencies mirror requirements.txt; coding-eval baseline is labeled as a deterministic scripted smoke test.
- UI dependencies patched (vite, tar, cross-spawn, glob, minimatch, semver): GitHub Dependabot alerts went from 32 open to 0.

**Platform:** Windows only. This release does not include an auto-updater.

## [11.2.4] - 2026-12-16

64 gated improvement cycles: trust approvals, sandbox, downloads, adblock and reliability fixes; 5,056 tests.

# LuckyD 11.2.4

LuckyD 11.2.4 ships 64 gated improvement cycles focused on security, trust, downloads, browser correctness, and reliability. The test suite grew from 4884 to 5056 tests.

**Platform:** Windows only. This release does not include an auto-updater.

## Security & trust approvals

- `mcode` approval now asks for approval instead of being auto-approved.
- `WorktreeAgent` requires approval before spawning its `bypassPermissions` child.
- `jules_dispatch` is approval-gated instead of being auto-approved.
- Registered tool aliases are resolved before approval verdicts, closing an approval bypass.
- Kit tool scopes resolve case-insensitively, and scheduler `VALID_SCOPES` uses trust's lowercase `mcp` id so lowercase names cannot bypass gates and granted scopes match at runtime.
- Tool names are canonicalized in `AuditHook` receipts, unattended scope verdicts, and Write/Edit verify gates.
- Kit redacts secrets nested in list arguments so receipts never store credentials, and Grep enforces the sensitive-path policy so `.env` contents cannot leak.
- `GitPush` treats its branch as a refspec and `GitAdd` uses a pathspec separator, so entries cannot act as git options.
- The Bash allowlist gate splits on bare `&` and newlines, and the PowerShell tool enforces the shared sandbox blocklist before spawning `powershell.exe`.

## Sandbox

- Closed code sandbox static-gate evasions via `importlib`, builtins, dunder attributes, and from-import aliases.
- Blocked aliased forbidden calls referenced without a direct call.

## Downloads

- An empty `download_dir` now means the system Downloads folder instead of a home-directory guess.
- Download history rows open the restored file itself, not just its folder.
- Shared-profile downloads route to a persisting window instead of an incognito dock.
- Download names are uniquified against files on disk, not just the current session, and concurrent same-named downloads can no longer race one file.
- Download history tie-breaks by id so same-tick finishes stay newest-first.

## Adblock

- Match-case-only EasyList rules are kept instead of being dropped.
- Pure `/regex$/` adblock rules parse as regexes rather than options.
- Trailing-pipe adblock rules compile to a real end anchor.
- Added an env-gated blocked-request trace for ad-block QA.

## Browser correctness

- Honest engine identity in the user agent, CDP off by default, the default-off marker stamped on fresh installs, and old persisted `cdp_debugging=true` migrated off once.
- Persistent named profiles are supported; the default profile is no longer off-the-record.
- CDP press sends Enter as `keyDown` so its text is honored, and network monitor marks redirected request hops with their real status.
- `plan_restore` caps tabs at `MAX_TABS_PER_WINDOW`, and the terminal session cap reserves its slot atomically.
- Malformed login origins are normalized instead of raising, and `normalize_origin` keeps IPv6 brackets so saved logins round-trip.
- `https_only` never rewrites Chromium's alias spellings of loopback/LAN hosts, and signed or underscored IPv4 parts Chromium never parses as IPs are rejected.
- `/tab/activate` activates the current tab when index is omitted, and select undo entries are recorded only on real success.
- Bookmarks preserve their original created time when re-added, and id DESC tie-breaking makes bulk-imported bookmark order deterministic.

## LuckyD Code reliability

- `AskUserQuestion` is allowed in plan mode.
- One shared cost tracker makes `/cost` show real usage.
- Streaming skips the `include_usage` final chunk with empty choices.
- `summarize_messages` counts only leading system messages for the head slice.
- The free rotation's `gemini` slot aliases to the registered `google` provider, and explicit custom-provider ids and `--model` are honored at startup.
- The Read truncation banner reports lines actually cut by the 30000-character cap, and `find_affected_tests` includes the edited test file itself.
- MCP in-flight requests fail with `RuntimeError` when the server dies, and hung git/gh children are killed on timeout instead of leaking.
- Deep research includes inline `[eID]` citations in the Sources appendix, and socketserver traceback noise on oversized-body requests is silenced.

## Data-loss fixes

- Undo of a file creation removes the file instead of leaving it empty, and child worktrees are never force-removed.
- The hub uses unique per-write staging files and workspaces uses unique per-save staging files, so concurrent writes cannot clobber each other.
- LIKE metacharacters are escaped in memory id-prefix lookup, notes search, and history search so queries match literally.
- `session_store.load()` treats the id as a literal prefix rather than a glob pattern, memory keeps `active=False` through a save/load round-trip, and corrupt non-dict permission site rows are dropped on load so prompts never crash.

## [11.2.3] - 2026-12-11

Long sessions fixed - /clear now resets the tool-result cap, and print mode exits cleanly.

### Long conversations no longer go blind

- **/clear now resets the tool-result session cap** - tool results are budgeted by a process-global handler with a cumulative 100,000-char session cap. Once that cap tripped, every later tool result was trimmed to 0 chars for the life of the process, so the agent kept working without ever seeing tool output. `CodingAgent.reset()` now resets the backpressure counter with the conversation, so `/clear` (or any reset) truly starts fresh in the same process.

### Print mode exits cleanly, interactive never does

- **Scripted (-p) runs terminate; interactive sessions are safe** - the streamed-response cleanup now force-exits only in `-p`/`--print` mode, where a hung process previously burned the full harness timeout on every run. Interactive sessions can no longer be killed after a streamed turn.

### Verification

- **Verification** - full pytest suite: 4,884 passed, 30 skipped (coverage 91.97%); ruff format/check and mypy clean. The print-mode exit gate is regression-tested against pytest's own `-p` plugin flag, which it previously mistook for print mode and silently truncated the suite at ~48% with a success exit code.

## [11.2.2] - 2026-12-10

Smoother YouTube playback, seek-stall rescue, and a stable AI sidebar that no longer resizes the page.

### Smoother YouTube playback

- **Balanced video decoding is the new default** - Settings → Video decoding now offers Balanced (recommended), Software, and Hardware. Balanced keeps hardware decode and GPU compositing/rasterization on with the sRGB color pin; the old software default also disabled GPU compositing, which measured ~29% extra CPU during 1080p60 playback for no color benefit. Software mode is still one click away for drivers whose hardware video path corrupts colors. Existing `hw_video_decode` settings migrate automatically (hardware opt-in → Balanced, software choice stays Software).
- **VP9 instead of software AV1 on GPUs without AV1 hardware** - new built-in "YouTube AV1 Block (prefer VP9)" userscript hides AV1 support so YouTube serves VP9, which GPUs like AMD Vega decode in hardware instead of falling back to software dav1d. It self-reverts on hardware that does accelerate AV1, and can be toggled in Extensions (userscripts).
- **Ad-block script no longer fights seeks or hitches playback** - it never acts while a seek is in progress, inspects only added DOM nodes instead of re-scanning the whole document on every mutation batch, passes unchanged player responses through untouched, and identity-guards its periodic scrub so it stops walking megabyte-scale page objects every 1.5 seconds.

### Skip-ahead no longer freezes

- **Seek-stall rescue** - on this engine, skipping to an unbuffered position intermittently stalls (spinner for ~19 seconds, then "Something went wrong"). If a seek is still dead after 6 seconds, the YouTube ad-block script now reloads the watch page at that timestamp — initial loads take the reliable path — one-shot per target so it cannot loop.

### AI assistant sidebar no longer resizes the browser

- **Stable dock width** - the AI sidebar is a dock widget and took its width from its contents: it jumped from 293px to 368px at launch and drifted again as models loaded or agent buttons appeared, visibly stretching the page while the assistant processed. It now has a constant minimum width, fixed combo-box minimums, and a settled 360px allocation after first show. Dragging it wider still works.

### Verification

- **Verification** - full pytest suite: 4,884 passed, 30 skipped; ruff format/check and mypy clean on changed files. Live engine checks: 1080p60 YouTube CPU during playback dropped from 55.0s to 20.3s of process time with zero dropped frames, hardware-decode colors match the software path on the dev machine's AMD driver, the seek-stall rescue lands playback on the skipped-to timestamp, and the sidebar width stays constant through navigation and simulated agent processing.

## [11.2.1] - 2026-12-10

Coverage restored to 92% with fixes for the verify loop, plugin safety, and control server.

### Coverage restored to 92%

- **781 new tests close the biggest gaps** - control_server, browser_tools, ai_bridge, slash_commands, verify_loop, plugins, translate_bridge, pip_bridge, first_run_setup, harness_bridge, agent_loop, minimax_cli, and openrouter_catalog now sit at 99-100% in the combined run. Combined CI-style coverage: 86.25% -> 92.03% with 4,881 tests passing.
- **Verify loop autofix actually iterates** - the lint leg assigned the post-fix snapshot before its break check, so the second autofix cycle could never run; fixed and pinned with a two-cycle regression test.
- **Plugin path traversal closed** - plugin names containing separators or `../` could escape the plugins directory and reach remove/enable/disable unchecked; names are now validated to a single path component inside the plugins root.
- **Control server correctness fixes** - the press action always failed (`str.format` on JS with literal braces and a `__KEY__` token; now substituted by replace), bare `::1` Host headers were rejected, `/notes/page` and `/runs/page` joined the friendly-unauthorized nav set, `POST /chat/task` now maps error states to HTTP 400 like its sibling routes, and `/passwords/add` rejects whitespace-only passwords.
- **Browser tools fail honestly** - emulate/headless state rolls back when the restart fails, intercepts are recorded only after their route is live (and cleared only after a successful restart), console `limit=0` explicitly returns none, and non-dict JSON from the Control API is reported as a protocol error instead of a fake network failure. The pip bridge likewise degrades on non-dict JSON, bridge installs publish their singleton only after registration succeeds, the first-run launcher honors its never-raises contract, and harness stop survives a failing process wait.

### Verification

- **MiniMax Media (mmx) removed** - the mesh-mmx terminal pane was dead on arrival (bare `mmx` exits after printing help) and no MiniMax credentials are configured by default (`mmx auth login` is an interactive OAuth flow), so the broken shell and its `mmx` passthrough tool are gone. MiniMax Code (`mcode`) stays.
- **Verification** - full pytest suite: 4,881 passed, 30 skipped, 0 failed; coverage 92.03%; ruff format/check, mypy, and bandit clean; browser selftest 135/135; coding eval 14/14.

## [11.2.0] - 2026-12-10

Upgrades now replace stale coding-agent backends automatically instead of failing on port 8000.

### Backend self-repair after upgrades

- **Stale coding-agent backends replace themselves** - when a previous version's backend is still holding `http://127.0.0.1:8000`, the browser now stops it gracefully via the authenticated `/api/shutdown` route, falling back to terminating the verified harness PID (command line checked, never a blind kill), then starts the matching backend. The old "Close the old LuckyD Browser/harness process (or reboot) and retry" dead end is gone.
- **HQ token read from the install root** - the harness bridge now looks for `.luckyd-code/hq_token` at the install root first, where the current backend writes it (its project dir since the `_internal` layout fix). A lingering legacy `_internal` token no longer shadows it and causes 401s on every agent call after an upgrade.
- **Installer stops orphaned Python harnesses** - upgrades now also stop `python.exe`/`pythonw.exe` processes running `luckyd-harness.py` or `web_server.py` (command-line filtered — never all of Python), plus the same cleanup on uninstall, so a force-killed browser can no longer leave a locked, stale backend behind.
- **Sidebar and supervisor respect stale state** - the AI sidebar harness worker falls through to backend start/replace instead of adopting a mismatched backend, and `ensure_started` no longer skips startup when the responding backend is up-but-stale.

### Verification

- **Verification** - full pytest suite: 4,106 passed, 30 skipped, 0 failed; coverage 86%; ruff format/check and mypy clean; browser selftest 135/135; coding eval 14/14.

## [11.1.0] - 2026-12-09

Approvals that stick, trust that applies live, and no more double-pasted terminal text.

The correctness release: approvals that stick, a trust policy that applies live, and no more double-pasted terminal text.

- **Console "always allow" actually sticks** - the approval prompt's `a` answer searched the hook registry for `set_permission` on bound-method entries (never matched), so it re-prompted on every call despite printing "auto-approved". `main.py` now unwraps `__self__`, and `ApprovalHook` itself honors `reason="always allow"` (session memory + permission table).
- **Terminal paste no longer doubles** - `Ctrl+Shift+V`/`Shift+Insert` now `preventDefault()` so Chromium's native paste doesn't fire alongside `term.paste()`; key-repeat while held is ignored. The terminal Provider dropdown (which AI the Agent terminal runs on, shared with the sidebar) is now labeled, and the AI Assistant Ask/Agent input placeholder is blank so nothing overflows the narrow sidebar.
- **Trust policy changes apply live** - `TrustPolicy` re-reads `policy.json` when another process changes it, so dashboard mode changes reach running CLIs without a restart.
- **Frozen builds prefer `_internal` backend exes** - terminal/harness resolution and the installer's upgrade cleanup prevent stale root exes from shadowing shipped 11.0+ backends; frozen `PROJECT_DIR` resolves to the install root so sessions survive upgrades in `<root>/data`.
- **Approval prompt fits the terminal** - width-aware rendering in `core/approval_box.py`; fuzzy model scoring extracted to `core/fuzzy_match.py`.
- **Release signing now verifies** - `sign_binaries.ps1` runs `signtool verify` after every signature; Help → About shows the probed H.264/AAC state.
- **Verification** - full pytest suite: 4,096 passed, 30 skipped, zero failed; browser selftest: 135/135 live checks; deterministic coding eval: 14/14 (baseline in `docs/coding_eval_baseline.json`); mypy and ruff clean.

## [11.0.0] - 2026-12-07

Browser security release: per-tab autofill isolation, atomic password edits, incognito isolation.

The security and correctness release: credentials, passwords, and private sessions are now isolated by construction.

- **Per-tab autofill isolation** - every page gets its own QWebChannel and autofill bridge bound to that page's URL. A background or malicious tab can no longer impersonate the active tab and ask for another site's credentials.
- **Full-origin credential matching** - logins require the exact scheme, host, and effective port, so an HTTPS password is never offered to an HTTP page and one loopback port cannot read another port's logins.
- **Atomic password edits** - updating a saved login encrypts the replacement first, then performs delete + insert in one SQLite transaction. A failed encryption or insert rolls back completely and the original password survives.
- **Incognito isolation** - incognito windows no longer write browsing history, download history, or site-permission choices into the shared persistent stores.
- **Imports include WAL rows** - Chrome, Edge, and Brave history and saved-login imports now use SQLite's backup API, so recent rows still in the `-wal` file are included even while the source browser runs.
- **Clear Cookies keeps built-in pages signed in** - clearing cookies now reseeds the local HttpOnly dashboard and terminal session cookies immediately.
- **Workspaces tolerate corrupt numbers** - malformed `current` or `updated_at` values in `workspaces.json` are sanitized on load instead of blocking startup.
- **Goal budget hard stop** - once a LuckyD Code token budget is exhausted, no further tool calls execute, pending calls receive valid provider tool results, and background memory extraction does not spend more tokens.
- **Effort dial reaches reasoning requests** - the configured effort level now flows into provider reasoning payloads.
- **CLI discoverability** - `/help` and `--help` now surface goal budgets, checkpoints, autocommit, sandbox, verify, doctor, contributor, and key workflows.
- **Agent Mesh on Windows** - npm `.cmd` launchers (`cline`, `mcode`, `mmx`, and friends) now start through `cmd.exe /d /s /c` with correct quoting for paths containing spaces.
- **Verification** - full pytest suite: 4,057 passed, 30 skipped, zero failed; browser selftest: 135/135 live checks; live two-tab autofill proof passed, including a second port receiving neither its request result nor the bank tab's broadcast.

## [10.9.9] - 2026-12-07

The LuckyD Code depth release.

### Added

- **Full stdio LSP server** - hover, go-to-definition, incremental edits, and live diagnostics for the coding agent (9/9 tests, 10/10 live stdio session).
- **Plan mode + AGENTS.md (`/init`)** - `/init` scaffolds a project AGENTS.md; plan mode blocks writes until approved and project rules reach the system prompt (12/12 live).
- **Built-in verify loop** - ruff/tests/typecheck auto-fix after every code edit plus an opt-in independent fresh-context reviewer over the diff (`LUCKYD_VERIFY_REVIEW=1` or `/verify review on`; 12/12 live).
- **Live session meter** - per-turn tokens/context%/$ on the CLI and context fields on `/api/cost` (14/14 live).
- **Reachable checkpoints** - `/undo <id>` rewind, `/checkpoints` list, `/checkpoint diff` (8/8 live, bytes-restored proof).
- **Worktree subagents + detached agent runs** - isolated git worktrees, per-subagent context, server-side jobs that survive tab close.
- **OS sandbox for tool execution** - workspace confinement with a network allowlist.
- **Browser translate, picture-in-picture, and notes.**
- **EasyList-scale ad blocking, password manager with in-page autofill, lazy tool loading, git-native workflow with auto-commit and RepoMap, guided `/setup` first-run page.**

### Fixed

- **LSP hover/diagnostics** - jedi `hover()` replaced with `help()`, engine diagnostics corrected from 1-based lines to 0-based LSP positions, word-level fallback for unresolved symbols.
- **Diagnostics crash on npm shims** - resolved via `shutil.which`.
- **Toast teardown crash** - auto-dismiss timer and fade signals no longer fire on dead C++ objects.
- **Control-API 500 observability** - failures now logged with traceback to `control-errors.log`.
- **Approval lookups case-insensitive; permission-mode gate consults the approval table.**

## [10.9.8] - 2026-12-07

The OpenCode Go provider release.

### Added

- **OpenCode Go provider** - `opencode-go` targets the OpenCode Go
  subscription gateway (`https://opencode.ai/inference/go/openai/v1`) with the
  shared `OPENCODE_API_KEY`. The client sends the required stable
  `x-opencode-session` header and a real User-Agent; the browser bridge and
  model picker register Go separately from Zen, and a missing Go plan is
  reported as a 401/403 instead of a generic auth failure. The Add API key
  dialog and `/keys` list Go explicitly while storing the shared
  `OPENCODE_API_KEY`. Deep Research accepts `DRS_PROVIDER=opencode-go`
  (and the tool's `provider` argument), routing planner/critic/worker
  roles onto the Go catalog with the same session header.

### Fixed

- **Hermetic suite on dev machines that run LuckyD** - `config.load_env()`
  executes at import and injected the developer's real saved keys from
  `%LOCALAPPDATA%/LuckyDBrowser/.env` into the pytest process the first
  time a test imported `config`/`web_server`/`agent`, silently flipping
  provider-rotation results. `config.py` now honors the `LUCKYD_ENV_FILE`
  override (the same one `core/credentials.py` already honors, since both
  surfaces share the file), and the test suite points it at a nonexistent
  path at collection time. The autouse fixture also isolates the
  free-detection cache (`LUCKYD_FREE_MODELS_CACHE`) like the other
  home-dir state files, so a real `~/.luckyd/free_models_cache.json` can
  never steer `effective_free_priority()`/`best_free_provider()` mid-suite.

## [10.9.7] - 2026-12-04

Search-page stability and full version unification.

### Fixed

- **Search-result crash (`0x80000003`)** - the ad/tracker interceptor no longer
  cancels top-level navigation requests. Cancelling a main-frame request inside
  a redirect chain (typical for sponsored search results) could trip a fatal Qt
  WebEngine check and terminate the browser process. Subresources on the
  resulting page are still filtered as usual.
- **Version consistency** - every runtime surface and the docs now report
  10.9.7, and the installer link names the file this build produces.
- **Hermetic browser-use test** - the unavailable-library test forces
  `ImportError` instead of depending on the developer's installed packages.

## [10.9.6] - 2026-11-30

### Fixed

- **Repeated page crashes** - a native overlay with a Reload button replaces
  the retry loop after a URL crashes repeatedly within 60 seconds.
- **HTTPS-Only fallback** - one-time fallback to HTTP when an upgraded
  navigation fails.
- **YouTube playback** - removed over-broad ad-block rules that broke the
  player, captions, and video playback.
- **Consent pages** - Google and YouTube consent pages are no longer blocked.

## [10.9.5] - 2026-11-26

Agent task review safety gate and interactive /apikey provider setup.

﻿- **AI Sidebar Task Review**: Added pre-execution review confirmation when running autonomous browser agents, prompting users to inspect plans before driving open tabs.
- **Interactive `/apikey` Command**: Securely paste, save, and activate provider API keys with masked input prompt, provider aliases, and atomic `.env` management.
- **Unified 10.9.5 Runtime**: Full version unification across LuckyD Browser, LuckyD Code REPL, and Multi-Agent Terminal backend.

## [10.9.3] - 2026-11-25

Hardening release: approval gates are wired exactly once at every entry point, retries and turn limits are consistent, and the test suite is hermetic.

### Security
- Fixed approval gating: the CLI, HQ web server, and ACP server each register one configured `ApprovalHook`; the agent no longer installs a duplicate bare hook that parked approvals for 300s.
- `Edit` now requires approval, matching `Write` and `Bash`.
- ACP sessions deny approval-requiring tools by default (no interactive channel). Opt in with `LUCKYD_ACP_AUTO_APPROVE=1` or a Trust-policy allow rule.
- PTY spawn strips inherited `LUCKYD_AGENT_*` and `LUCKYD_HUB_URL`, so plain terminal tabs are not branded as agent sessions.

### Changed
- Unified retry policy at 2 retries (3 attempts) with a 120s elapsed cap across `_with_retry`, `LLMClient`, and `CodingAgent`.
- `CODING_AGENT_MAX_TURNS` defaults to 10000 for long autonomous runs; the one-shot cost preview estimates a typical 30-turn task.
- Version references across the browser, installer, UI, package metadata, and docs now agree on 10.9.3.

### Tests
- Replaced source-inspection assertions with behavioral tests for approval ownership, retry alignment, the turn ceiling, and the Edit permission level.
- Made LSP, rotation, provider, and control-server tests independent of the developer machine's jedi install, Ollama daemon, settings file, and Cline session.
- Added regressions for the PTY env leak and ACP approval wiring.

## [10.9.2] - 2026-11-24

Paste API keys in LuckyD Code and the browser AI Assistant — /key saves to the shared .env, so OpenRouter and every provider connect without manual edits.

### Paste API keys without editing .env

- **`/key` in LuckyD Code** — `/key openrouter` asks for the key with hidden input, checks it against the provider, and saves it to the shared per-user `.env` (`%LOCALAPPDATA%/LuckyDBrowser/.env`). `/keys` lists saved providers (masked); `/key <provider> <key>` works inline for scripts.
- **`/key` in the browser AI Assistant** — type `/key` in the chat input, or use Actions → 🔑 Add API key…, to paste a key without leaving the browser. The provider picker refreshes immediately — no restart.
- **One key store for both apps** — LuckyD Code and the browser read the same file, so a key pasted in either surface connects both. Existing keys keep working.
- **`GET /keys` and `POST /keys`** on the local Browser Control API for scripted setup.

### Reliability

- Fixed the CI quality gate (ruff format, unused `noqa`, mypy) so the full pipeline runs again.
- Corrected the OpenRouter catalog cache typing; no behavior change.

## [10.9] - 2026-11-17

Local-first Chat: Hub and Claw are optional.

### Changed
- LuckyD Chat opens in a local-only state: the provider pick and shared handoff note are always available, while the Hub chat and Claw task panels only render after both an address and a token are set in Settings → Connections. Unconfigured is treated as normal, not an error.
- Removed the baked-in Tailscale/LAN service defaults (`100.96.167.54`) and the matching placeholder addresses from Settings → Connections, so a shipped build never points at a personal machine.
- Dropped the stale Puck bridge row from the Chat status line; the status block now covers only connected services.
- A configured-but-offline Hub or Claw shows one plain line naming the route to the fix.

## [10.8.9] - 2026-11-11

Agent setup built into the installer, plus crash and fullscreen stability fixes.

### Agent setup
- Agent setup is now part of the installer: optional Local AI and Agent Mesh tasks, Start Menu shortcuts for Agent Setup and Setup Guide, and the complete setup guide bundled with the app.
- One-command bootstrap installs or repairs Node.js, Git, GitHub CLI, Python 3.12, Ollama, and the supported agent CLIs; the Python user Scripts path is added to PATH so `hermes` and `aider` work in a fresh terminal.
- GitHub Copilot CLI and Google Antigravity CLI are wired in through winget.

### Fixes
- Pinned PySide6 to 6.11.3 (Chromium 140.0.7339.264) to stop real crashes on legacy-encoding sites such as ISO-8859-2, Windows-1251, and hvg.hu. The 6.12.0 engine crashed on those pages.
- Fixed the stretched, forced-fullscreen window left behind after element/video fullscreen or an AI-sidebar transition. Window geometry and chrome visibility are snapshotted and restored exactly, with ownership tracking for nested fullscreen, F11 toggles, and tab close.
- The crash restore overlay is deferred until a page settles, ignores intentional terminations, and no longer starts retry loops.
- Permission dialogs are guarded against stale tabs and shutdown.

## [10.8.8] - 2026-11-10

Model refresh: LuckyD models by default, live free detection, Pareto catalogs.

### Model refresh — LuckyD models by default, live free detection
- LuckyD models are now the default: the Browser assistant and LuckyD Code start on Ollama `luckyd:8b`; OpenCode stays a one-tap switchable option, with automatic fallback to OpenCode's free DeepSeek V4.1 when the PC / Ollama is off.
- Dead Cline usage is never offered as the current or default provider any more — when Cline credits are exhausted, Auto routes to `luckyd:8b` instead; Cline stays selectable when it is usable.
- Live free-model detection: the Browser re-probes the free gateways (OpenRouter `:free`, Cline gateway, OpenCode Zen, the local OpenCode roster, RankLLMs benchmarks) and refreshes its cached free list at most daily — dead or capped ids drop out, new free ids appear, so the free pick never goes stale.
- Pareto catalogs rebuilt from live LMArena + Artificial Analysis scores: best overall, best bang-for-buck, cheapest — with $/1M prices shown in the picker. New picks include Muse Ember 1.0 and DeepSeek V4.1 Flash.
- Auto is now free-only; paid models stay in the catalog with their prices shown.

### Fixes
- Fixed a mypy type error in the new live free-detection module (benchmark indices could be missing).

## [10.8.7] - 2026-11-10

Hub unification: one chat, one memory, one-tap providers.

### Hub unification — one chat, one memory, one-tap providers
- One Hub status surface: Browser, Hub, Claw and puck reachability on `/chat/state`.
- One-tap provider switching on the Chat page and in the terminal, sharing the same `ai_provider` pick; fresh Agent PTYs boot on the picked provider.
- Shared handoff note: a note written in Browser Chat shows in LuckyD Code and vice versa (`/chat/handoff`).
- Growth watch arrives as a dismissible proactive card on Chat; a no-change day stays silent.
- Retired tools removed: HQ, Workflows, Deep Researcher, Deck Studio.
- Eval set run for the first time (4/16) with a team-brain doc (`docs/TEAM_BRAIN.md`).

### Security and maintenance
- Security Scan green: filelock CVEs fixed (scan now runs on Python 3.11).
- Dependabot: langgraph 1.2.14, vite 6.4.5, undici 6.29.1, fast-uri 3.1.9.
- Fixes: pytest 9.2 `QUrl` monkeypatch failure and a mypy `getattr` type-inference error in the terminal bridge.

## [10.8.1] - 2026-10-22

The polish pass: every finding from real-world testing of 10.8.0 fixed, plus cursor-reactive homepage animation themes and LuckyD Chat built into the browser.

### Added
- **LuckyD Chat built into the browser**: Hub chat and Claw tasks in one built-in surface — submit a job (project, prompt, profile), watch live status, read the result receipt, cancel a run. Hub and Claw tokens are entered once in Settings → Connections; nothing is baked into the app.
- **Homepage animation themes**: Settings → Appearance → Homepage animation — Aurora Glow, Particle Drift, Gentle Parallax, or Off. The effects react to the mouse cursor, are GPU-light, pause while the window is hidden, respect reduced-motion, and take their colors from the active theme.
- **Ask/Agent toggle** beside the AI Assistant input: one visible mode switch; Enter sends in whichever mode is active.

### Changed
- **Agent Mesh renamed to Multi Agent Terminal** (the `/mesh` command still works): balanced 2×2 panes, per-pane scrolling, and a focus mode that enlarges one pane and restores the grid.
- **AI Assistant status lives in the transcript**: "thinking…" and the "answered by …" attribution render inside the chat area, never in a strip below the input.
- **Homepage shortcut tiles are uniform**: one neutral, theme-consistent treatment — the per-button accent colors are gone.
- Dropdown-arrow decoration removed from the AI Assistant actions and the Settings window (all actions remain reachable).

### Removed
- **Homepage tips**: all tip/hint text is off the homepage; guidance lives in the keyboard shortcuts page and Help.

### Fixed
- **Agent runs ending in silence**: "Run as agent task" could finish with no visible output; the run now falls back on every exit path and always ends with the findings summary in the transcript.
- **Enter-to-send** in the AI Assistant input bar (Shift+Enter inserts a newline).
- **Keyboard shortcuts dialog**: capped to ~90% of the screen with a scrollable, compact layout; colors fully theme-derived — readable on Arctic Light.
- **Logo square plate**: the icon's background is now chroma-keyed across the whole image with edge defringe and the .ico set rebuilt — verified transparent on every surface (window, taskbar, homepage, About, installer).
- **Blank strip** between the homepage content and the search bar (leftover spacing from the removed header row).
- **New-tab (+) button** now sits immediately beside the last open tab in both layouts instead of the far side of the window.

## [10.8.0] - 2026-10-22

The big cleanup release: a rebuilt browser chrome and AI Assistant, with the broken and duplicate surfaces retired from view.

### Added
- **Custom browser name**: Settings → Appearance → Browser name renames the browser in-app (window title, homepage, About); defaults to "LuckyD Browser".
- **AI Assistant findings summaries**: every autonomous agent run now ends with a visible summary of the pages visited and what it found — on every exit path (done, stopped, error, step limit).

### Changed
- **Tabs on top**: the tab strip now sits above the address bar.
- **One menu button**: File, History, Bookmarks, View, Tools, and Help live in a single ☰ menu at the top right; the menu-bar row and the update arrow are gone (updates stay under Help → Check for Updates).
- **AI Assistant simplified**: one input bar for questions and agent tasks; the full coding agent, page context, and vision are always on — the checkboxes and the Research button are gone; the remaining actions live in one Actions dropdown; an empty chat is truly empty.
- **Homepage decluttered**: status pills and the clock removed, a single search form, 35% lighter; the internal control-server address no longer shows in the address bar on the home page.
- **Settings window** now resizes down to 360×300 with scrollable pages.
- **Arctic Light fixes**: homepage tiles and the keyboard-shortcuts dialog now use theme-derived colors instead of hardcoded dark-theme values.
- **Logo regenerated** with a true transparent background (app icon set rebuilt).

### Removed
- **Retired tools hidden**: LuckyD HQ, Workflows, Deep Researcher, and Deck Studio no longer appear in the UI (menus, palette, dashboard). The code stays in the build; one switch (Settings → General → "Show retired tools") brings them back.
- **Google as a web/search provider**: removed everywhere; saved Google choices migrate to DuckDuckGo (already the default). Gmail, Google Calendar, and Gemini AI models are untouched.
- Notification tip toasts and the green status dots/pills (homepage + AI Assistant).

### Fixed
- **Focus Mode toggle**: Ctrl+Shift+F now turns focus mode off as well as on (window-level shortcut).
- **Gmail sign-in**: Google sign-in pages now receive a consistent, current Chrome identity (user agent + Client Hints pinned on accounts.google.com), fixing the "browser may not be secure" block.
- **Silent agent runs**: the autonomous agent no longer returns blank results (see findings summaries above).

## [10.7.8] - 2026-10-21

Theme-matched native header, visible tab close buttons, Google search removed, HQ stale-harness handshake, reliable Deep Researcher cancellation, and dead free-model cleanup.

### Fixed
- **Theme-matched native header**: the Windows title bar now follows the app's dark/light palette (DWM dark mode + caption/text/border colors), including after live theme changes.
- **Visible tab close buttons**: every tab shows a dedicated close button that is always readable, with danger-red hover styling instead of a hidden/white default glyph.
- **LuckyD HQ startup and stale backends**: `/health` now reports the harness version, PID, and start time. The browser rejects a harness left behind by an older version with an actionable message instead of silently talking to it, re-seeds the HQ auth cookie after first boot, and stops only the harness it spawned when the app quits.
- **Empty HQ replies at the turn limit**: the agent loop now names the provider/model and the turn-limit cause instead of returning an empty final answer.
- **Deep Researcher cancellation**: cancel requests are honored at every stage boundary, and a new run starts after a short grace period instead of blocking for 10+ seconds. Completed runs opened from history now load their saved report even when no run is active.
- **Deep Researcher provider calls**: Gemini and Anthropic/MiniMax use their native APIs, DDG redirect links are resolved to real URLs, and failed fetches expire from the cache after one hour instead of poisoning results for the full TTL.
- **Dead model ids**: removed `deepseek/deepseek-v4-flash` and `cline-free/longcat-2.0` from the Cline usage catalog (both return a real 403 on that gateway), refreshed the stale paid fallback catalog, and changed the OpenRouter default to `openrouter/free`.
- **Agent terminal CLI selection**: a packaged browser now always launches the `luckyd-cli.exe` shipped with its own build instead of an older one left on the Desktop; source checkouts prefer the current `main.py` over stale repo-root executables.

### Changed
- **Google web search removed**: Google is no longer a search provider. Saved Google preferences migrate to DuckDuckGo automatically; the web view's sorry-page guidance now lists DuckDuckGo, Bing, Startpage, and Brave.

### Removed
- Google from the built-in web search provider list (Gemini AI models remain supported).

## [10.7.4] - 2026-10-19

Agent Mesh Doctor (`lucky-code mesh --doctor` / `--json` / `--recommend`) with cost-tier badges across all 19 mesh agents, reversible tab action undo (`Ctrl+Alt+Z` + `POST /tabs/undo`), one-click Ollama setup and onboarding status endpoints (`/onboarding/status`, `/onboarding/ollama-setup`), steadier Cline credit fallback with exponential cooldown (`1h` -> `6h` -> `24h`) and HQ inspection/reset routes, CLI session prefix/title resolution (`--resume`), `-p` run cost/token summary (`--no-cost`), and an 18-module strict mypy typing burn-down.

## [10.7.3] - 2026-10-17

Lazy session restore, smoother terminal, stable tabs.

## [10.7.2] - 2026-10-12

New AI providers: Meta Muse Wonder (`muse-wonder-1.0`) + Mistral AI (`mistral-large-4`) join the roster, with automatic `META_API_KEY` / `MISTRAL_API_KEY` detection in the free-first rotation order. 16 Jules improvement PRs merged: 2 security fixes (RCE in `CodeExecutionSandbox.profile` now runs in subprocess isolation; `analyze_performance` exec() sandboxed), plus test-assertion upgrades and exception-handler cleanups. Full suite: 3354 passed, 0 failed.

## [10.7.1] - 2026-10-10

Jules async delegate: dispatch real Jules cloud coding sessions from the mesh — `jules_dispatch` (approval-gated), `jules_status`/`jules_activities`/`jules_pr` (read-only), quota guards for the Google AI Pro plan (100 tasks/day, 15 concurrent), prompt-injection hardening, PRs ingested into the existing review flow. Live-shakedown verified against the real API. Hardening sweep: `_http_post` now raises the real HTTP error instead of returning None past the retry budget; local delegate concurrency capped at 8; task registries/HQ tasks/smart-context cache bounded with eviction; untrusted tool-error excerpts fenced out of system messages; quarantine timestamps microsecond + dir capped. Full suite: 3349 passed, 0 failed.

## [10.7.0] - 2026-10-10

One unified agent loop: LuckyD Terminal's /mesh routing and LuckyD Code agents merged into the browser's `CodingAgent` (ported: lazy-load pstats, quarantine+pointer-note for subagent results, checkpoints-before-write verified present). Reliability hardening: oversized user input rejected with a clear error (1M chars) and HTTP bodies over 10MB get a 413 (same bug class as the 10.6.3 paste corruption); PTY→WS output chunked at 8KB; every mid-run model/provider rotation now recorded as a `MODEL_ROTATED` event, with `CODING_AGENT_PIN_PROVIDER=1` opt-in pin mode; background task registry persisted to disk with stale-task recovery on restart; classified retry policy wired into the LLM HTTP layer; context truncation now compacts/summarizes instead of silently dropping middle history. New task-completion eval suite (`tests/coding_eval.py`, 14 scenarios incl. reliability + context-overflow): 12/14 before → 14/14 after. Full suite: 3327 passed, 0 failed.

## [10.6.3] - 2026-10-10

Antigravity agent paste fix: large pastes no longer corrupt in the terminal (chunked pty.write at 8KB, frontend chunks at 16KB with bracketed-paste wrap). 33 code-health PRs merged (exception handlers, test assertions, sandbox hardening including CodeExecutionSandbox RCE fix). Provider-health UI polish (live status badges, one-click best-working switch). LuckyD AI section in README.

## [10.6.1] - 2026-09-24

Google bot-detection auto-fallback: when Google serves its "unusual traffic"
sorry page on a search, the tab now re-runs the same query on the configured
non-Google engine, or DuckDuckGo → Bing → Brave → Startpage, with a toast
naming the engine. The blocked query is recovered from the sorry page's
`continue` parameter. Nothing else changed since 10.6.0.

## [10.6.0] - 2026-09-24

Latest AI tools: xAI Grok 4.7 + Moonshot Kimi K3 providers, fresh flagship model defaults, and the Aider agent joins the mesh.

### New AI providers

- **xAI (Grok 4.7)** — keyed provider (`XAI_API_KEY`), OpenAI-compatible
  endpoint, xAI's current flagship for coding and long agentic runs.
- **Moonshot (Kimi K3)** — keyed provider (`MOONSHOT_API_KEY`), huge
  open-weight MoE with 1M context and native vision.

### Fresh flagship model defaults

No more stale 2025 picks: OpenAI → `gpt-6-sol`, Anthropic →
`claude-opus-5-5`, Google → `gemini-3.8-flash`, DeepSeek → `deepseek-v4`,
Z.ai → `glm-5.3-flash`. Free-tier rotation is untouched — Gemini free
(`gemini-2.5-flash`) stays the cost-conscious default.

### Aider joins the agent mesh

The open-source, git-native pair programmer now runs alongside
Jules, OpenCode, and Cline in the agent mesh.

### Also in this release

- Dead-code cleanup: 57 lines removed across 5 files, zero behavior change.
- New README hero image showing the agent terminal and the HQ dashboard.

## [10.5.0] - 2026-09-24

Provider/model switching polish: HQ Models view now shows per-provider health badges (Ready / Needs key / Exhausted) with rotation order, a one-click 'Switch to best working' button, and the live answering provider/model in the sidebar. LuckyD remembers the last working provider and prefers it automatically.

### Added
- **Provider/model switching polish** — HQ Models view shows per-provider health
  badges (Ready / Needs key / Exhausted) with rotation order, a one-click
  "Switch to best working" button, and the live answering provider/model in the
  sidebar. LuckyD remembers the last working provider and prefers it automatically.
- **BEAST speed pass** — CLI `--help` cold start 2.6s → 0.14s, `providers`/`model`
  commands ~2.3s → ~1.3s, HQ first dashboard load ~500ms → 65ms. Lazy heavy
  imports, cached sys.path/model catalog, eager free-rotation init at HQ startup.

## [10.4.0] - 2026-09-24

Provider-credit honesty + version unification. Shipped
as `LuckyDBrowserSetup-10.4.0.exe` + `LuckyDBrowser-Portable-10.4.0.zip`.

### Added
- **Cline credit honesty** — a Cline HTTP 402 records
  `~/.luckyd/cline_credit_state.json` (24-hour TTL); auto-selection skips
  Cline while valid, the provider list shows an exhausted indicator, and
  `lucky-code providers --clear-credit-state` clears it.
- **Version unification to 10.4.0** — pyproject, browser `__version__`, Inno
  Setup script, version_info, AI bridge User-Agent, docs, and version-pinned
  tests.

## [10.2.3] - 2026-09-23

Smarter-agent edition + 402 balance-exhausted failover. Shipped
as `LuckyDBrowserSetup-10.2.3.exe` + `LuckyDBrowser-Portable-10.2.3.zip`.

### Fixed
- **402 balance-exhausted failover** — HQ auto-rotation treats HTTP 402
  like other recoverable codes; the escape chain tries ClinePass
  subscription models, then local Ollama.
- **Browser hardening** — trust/debug/harness/GUI/updater/catalog fixes.

### Added
- **Live goals, enforced plan mode, MCP everywhere, `--verify`**,
  token-aware compaction, task tool pruning, `FindRelevantFiles`
  retrieval, trajectory log + eval harness.

## [10.2.1] - 2026-09-23

Dashboard cleanup + Ask Lucky reliability + HQ model auto-rotation. Shipped
as `LuckyDBrowserSetup-10.2.1.exe` + `LuckyDBrowser-Portable-10.2.1.zip`.

### Removed
- Home dashboard AI preset chips (AI News Digest, Agent Architecture,
  Python Automation, Security Checklist) —
  `browser/browser_core/dashboard.py`.

### Fixed
- **Ask Lucky reliability** — the dashboard's `/ask` call now surfaces the
  real server error instead of a bare HTTP status, handles `ok: false`
  payloads, guards double-submits with a busy state + 2-minute timeout, and
  the backend rebuilds a stale AI bridge when no usable provider is cached
  (`browser/browser_core/dashboard.py`,
  `browser/browser_core/control_server.py`).
- **LuckyD HQ auto-rotation** — the agent loop now rotates to a working
  model on any rotation-worthy `[API Error]` (retired model 400/404,
  rate-limit 429, gateway 5xx) instead of only free-tier models: same-gateway
  rotation first, provider-default retry, then a cross-provider escape to the
  Cline free tier when usable; the winner is pinned and the original model is
  restored when everything fails. OpenCode Zen's dead `nemotron-3-ultra-free`
  default is now `gemini-3.5-flash-lite` (`core/agent_loop.py`,
  `core/providers.py`).

## [10.2.0] - 2026-09-23

Performance + hardening edition. The agent's hot-path tools no longer block
the event loop, `ProcessTool` is hardened against command injection and runs
Windows builtins correctly, and the suite is green on stock Windows boxes as
well as Linux CI. Agent 1 and Agent 2 both run LuckyD Code v10.2.0. Shipped
as `LuckyDBrowserSetup-10.2.0.exe` + `LuckyDBrowser-Portable-10.2.0.zip`.

### Added
- **Windows-safe `ProcessTool` execution** — `shell=True` with the existing
  blocklist gate, so plain builtins (`echo`, pipes, redirects, env vars)
  work on a default Windows PATH (`tools/utility_tools.py`).
- **POSIX/desktop test guards** — tests that need `cat`/`ls`/`sleep`/`true`
  or optional desktop packages (`mss`, `pyautogui`, `pygetwindow`,
  `pyperclip`) skip cleanly instead of failing
  (`tests/test_cov_shelltools.py`, `tests/test_night6_desktop.py`).

### Changed
- **Async non-blocking tools** — `GrepTool`, `ReadTool`/`EditTool`,
  `CSVTool`, `LspRenameTool`, `SecretsTool`, `FileWatcher`, diff tool,
  memory-decay batching, and the WebMCP shim cache all offload blocking I/O
  to threads / batched SQL, keeping the agent loop responsive.
- **Agent 1 + Agent 2 unified on v10.2.0** — `LUCKYD_AGENT_VERSION`,
  terminal labels, and CLI help all report v10.2.0; the CLI resolver also
  probes `luckyd-code-v10.2.exe` candidates (with v9.7 fallback).
- **Version unification to 10.2.0** — pyproject, browser `__version__`, Inno
  Setup script, version_info, AI bridge User-Agent, docs, and version-pinned
  tests.

### Fixed
- **Command-injection risk in `ProcessTool`** — `shell=False` + `shlex`
  parsing with empty/invalid-command guards.
- **CI green** — ruff format + lint fixes, flaky-test repairs
  (slash commands, browser tools, parallel speedup), and salvage-PR
  coverage (model catalog, checkpoints, bridge error paths, correlation
  IDs, redaction guards).

## [10.1.0] - 2026-09-21

Google AI Pro edition. OpenCode is restored to the Agent Mesh (keyed,
alongside MiniMax and Cline), Gemini models are refreshed, Nano Banana image
generation and Veo 3.1 video generation are wired through the Gemini API, and
there's a one-command backup to the 2TB Google Drive. Shipped as
`LuckyDBrowserSetup-10.1.0.exe` + `LuckyDBrowser-Portable-10.1.0.zip`.

### Added
- **OpenCode restored to the Agent Mesh** — `mesh-opencode` allowlist, command
  map, and visible mesh agent (Python + web UI). Keyed via `OPENCODE_API_KEY`.
- **Gemini media generation** — `browser/models/gemini_media.py` (Nano Banana
  images on the free tier; Veo 3.1 video needs a billing-enabled key).
- **2TB Google Drive backup** — `browser/browser_core/drive_backup.py`
  (one-time OAuth, then one command).
- **Refreshed Gemini models** — `gemini-2.5-flash` default; 2.5 Pro and 3
  previews in the free list.

## [9.9.0] - 2026-09-21

Anti-block hardening for Windows installs, a portable ZIP for locked-down
PCs, code-signing wired into the build, and a fully green CI. Shipped as
`LuckyDBrowserSetup-9.9.0.exe` + `LuckyDBrowser-Portable-9.9.0.zip`.

### Added
- **Portable ZIP on every release** — `LuckyDBrowser-Portable-9.9.0.zip`
  built alongside the installer (`browser/installer/build_installer.ps1`);
  unzip-and-run with no installer heuristics, aimed at locked-down work PCs.
- **Code-signing support in the build** — `browser/installer/sign_binaries.ps1`
  signs all binaries and the final installer when `LUCKYD_CERT_PFX_B64` /
  `LUCKYD_CERT_PASSWORD` are configured; cleanly skips when no certificate
  is set. CI workflow maps the secrets and uploads both assets.
- **Installer regression tests** — fail if `-ExecutionPolicy Bypass` ever
  returns to the Inno script; assert signing + portable ZIP stay wired in.

### Changed
- **No more `-ExecutionPolicy Bypass` anywhere in the installer sources** —
  `browser/installer/` is fully Bypass-free (Inno script and all `.ps1`
  helpers use `-ExecutionPolicy RemoteSigned`), removing the biggest
  behavioral red flag for endpoint protection (e.g. Halcyon
  anti-ransomware).
- **Ollama bootstrap is opt-in, never automatic** — the installer no longer
  downloads/installs Ollama post-setup (a post-install third-party download
  is exactly what behavioral engines flag). `ollama_setup.ps1` still ships
  in the install folder for one-click manual setup.
- **Version unification to 9.9.0** — pyproject, browser `__version__`, Inno
  Setup script, version_info, AI bridge User-Agent, docs, and version-pinned
  tests.

### Fixed
- **3 mypy errors in `browser/browser_core/research_page.py`** that kept the
  9.8 CI red (aliased fallback `AIBridge` import, renamed shadowed config
  variable) — CI is fully green on 9.9.0.
- **Agent crash when MiniMax CLI tools were imported** — `McodeTool`/`MmxTool`
  are now real `ToolBase` subclasses, so `registry.openai_tools()` (called
  on every agent turn) no longer raises `AttributeError`
  (`tools/minimax_cli.py`).
- **Stale free-model fallback tests** — updated to the 9.8 Cline-gateway
  fallback pool (`tests/test_cov_agent_loop.py`).

> **Note:** 9.9.0 ships unsigned until a code-signing certificate is
> configured, so SmartScreen still shows "Unknown publisher" and strict IT
> allowlists may need an admin-approved hash. Free signing for open source
> is available via SignPath Foundation.

## [9.8.0] - 2026-09-21

OpenCode Zen retired, Cline is the free default — plus goals, plugins,
custom providers, ACP, MiniMax CLIs, bridge deep research, and a
Google-CAPTCHA-proof browser. Shipped as `LuckyDBrowserSetup-9.8.0.exe`.

### Added
- **Goals with token budgets** — `/goal <text>`, `/goal budget=50K|2M|clear`,
  `/goal pause|resume|edit|clear|status` (`core/goals.py`); the active
  objective persists across `--continue`/`/resume` and is servable over ACP.
- **Mid-run steering + follow-up queue** — `/steer <guidance>` injects guidance
  into the current response, `/btw <text>` queues the next turn
  (`core/agent_loop.py`, `core/slash_commands.py`).
- **Plugin management** — `lucky-code plugin list --available`, `add`,
  `enable|disable`, `remove` for local (`~/.luckyd-code/plugins`) + official
  (`kit/skills`) catalogs (`core/plugins.py`).
- **User-defined providers** — `lucky-code custom-provider add|list|remove|test|use`
  for any OpenAI-compatible gateway (`core/custom_providers.py`).
- **ACP stdio server** — `lucky-code --acp` speaks JSON-RPC (`initialize`,
  `prompt`, `goal`, `steer`, `ping`, `shutdown`) for editor extensions
  (`acp_server.py`, bundled in all three frozen builds).
- **MiniMax Code + media CLIs** — `mcode`/`mmx` agent tools
  (`tools/minimax_cli.py`, auto-registered), `mesh-mcode`/`mesh-mmx` dock
  shells replacing the retired `mesh-opencode`.
- **Deep research on the assistant's providers** — `DRS_PROVIDER=bridge|cline|…`
  rides `AIBridge` (locals → Cline gateways → keyed clouds) via
  `features/deep_research/models/luckyd_bridge.py`; OpenRouter `:free` is the
  compat-pool default after the Zen backend removal.
- **Google-CAPTCHA-proof browsing** — DDG default search, adblock allowlist for
  `google.com/sorry/*` + `consent.google.com`, desktop UA + language hardening
  (`tests/test_98_google_captcha.py`).

### Changed
- **OpenCode Zen retired** — the keyless `$0` tier died and the gateway blocks
  these accounts, so `opencode` is gone from providers, catalogs, the mesh,
  and docs; `CODING_AGENT_PROVIDER=opencode` migrates to `cline-usage` with a
  notice, and `default_provider` is `cline-usage` when authed.
- **Cline session-first detection** — a logged-in Cline CLI session makes
  `cline-usage` the free default for the CLI, HQ, and research.
- **Version unification to 9.8.0** — pyproject, browser `__version__`, Inno
  Setup script, version_info, AI bridge User-Agent, docs, and version-pinned
  tests.

### Fixed
- **Stale Zen tests migrated** — `test_ai_bridge_fallback`, `test_cov_ai_bridge`,
  `test_night1_ai_bridge`, `test_cov_providers` now assert the Cline-first
  9.8 behavior; new `tests/test_98_cli.py` covers goals/plugins/providers/ACP/mmx.
- **Frozen-build wiring** — `acp_server`, `core.goals`, `core.plugins`,
  `core.custom_providers`, `tools.minimax_cli`, `luckyd_bridge` added to all
  three PyInstaller specs; `mcode` fallback probing in the mesh.

## [9.7.0] - 2026-09-21

LuckyD Code CLI becomes the flagship terminal agent: best-of-minimax-code
ports (permission modes, background subagent delegation, slash commands,
context compaction, classified retry), MiniMax as a first-class model
provider, and the agent mesh's Agent 1 / Agent 2 shells unified on v9.7.
Shipped as `LuckyDBrowserSetup-9.7.0.exe`.

- **Permission modes** — `--permission-mode`: `default`, `auto`, `acceptEdits`,
  `bypassPermissions`, `off`.
- **Background subagent delegation** — `delegate_task` / `task_output` /
  `task_stop` tools.
- **Slash commands as Markdown files** — `/compact`, `/review`, `/init`,
  `/skills`, auto-discovered from `slash_commands/`.
- **Context compaction** — automatic past 30 turns / 60 messages, or `/compact`.
- **Classified retry** — 5 retries, 1s→30s backoff, 120s budget, fail-fast on
  400/401/403.
- **Session autosave** — every 5 turns; `-c`/`--continue` and `/resume`.
- **MiniMax provider** — `--provider minimax` (`MiniMax-M3` default).
- **Agent mesh** — Agent 1 & 2 both run LuckyD Code v9.7.

## [9.6.0] - 2026-09-19

Honest research + opt-in contributor tier, on top of everything from 9.5.0.
Shipped as `LuckyDBrowserSetup-9.6.0.exe`.

## [9.5.0] - 2026-09-16

Terminal crash fix: a null/non-string Bash `command` used to raise
`AttributeError` out of the tool and kill the agent's terminal session — the
shell tools now validate input and return an error result instead, and the
timeout kill path is regression-tested (`tests/test_95_terminal_crash.py`).
On top of everything from 9.4.0.
Shipped as `LuckyDBrowserSetup-9.5.0.exe`.

## [9.4.0] - 2026-09-16

Antigravity replaces Gemini in the Agent Mesh: `agy` / `mesh-agy` covers the
plan/build stages (PATH plus `%LOCALAPPDATA%\agy\bin` fallback), `gemini` /
`mesh-gemini` shells, dock chips, and fallback probing are removed, and Cline
CLI (`cline` alongside `mesh-cline`) stays first-class in both agent
terminals. On top of everything from 9.3.0.
Shipped as `LuckyDBrowserSetup-9.4.0.exe`.

## [9.3.0] - 2026-09-15

Everything from 9.1.0, plus: **AI provider list** (`lucky-code providers` /
`/providers` / `GET /api/providers` — all 13 providers with live status and
cost tier), **offline-proof model resolver** (stale cache fallback instead of
hardcoded defaults), **honest cost tracking** (deepseek-v4 at real rates,
every free-tier model at $0), and the **duplicate Deep Research tile fix**.
Shipped as `LuckyDBrowserSetup-9.3.0.exe`.

## [9.1.0] - 2026-09-15

Agent-terminals upgrade: Gemini CLI + Cline CLI first-class in both Agent 1
(v3.6) and Agent 2 (v2.2) terminals, every free model in `/model`
(Gemini free tier, Cline free tier x12, new ClinePass glm-5.3/glm-5.2/
qwen3.8-max), `gemini`/`cline` provider aliases. Shipped as
`LuckyDBrowserSetup-9.1.0.exe`.

## [9.0.0] - 2026-09-14

Reliability release, shipped: **`LuckyDBrowserSetup-9.0.0.exe`** (303,971,333 bytes,
SHA-256 `4F5503801D6F41EB39F0454A4E71E2C747725F79DFA229E108C8FF894095CD9B`)
from the [v9.0.0 release](https://github.com/Dylanchess0320/LuckyD-Browser/releases/tag/v9.0.0).

Overnight hardening pass: **1,855 tests passing** (1,389 added), coverage
**52% → 81%** with the 60% CI gate enforced, and **24 production bugs fixed**
across `browser_core`, `core`, `tools`, and `memory` — plus the reliability
fixes below (proxy-proof local AI, honest AI status, keyed OpenCode Zen,
DeepSeek Harness boot, Ctrl+K focus, readable shortcuts, sRGB video).

**Added**

- **Ctrl+K palette overhaul** — Tab focus trap, Enter activates the top result,
  fuzzy ranking, Home/End navigation.
- **Dashboard keyboard + ARIA** — fully keyboard-operable dashboard with ARIA
  landmarks and labels.
- **AI sidebar honest states** — provider and error states say what is actually
  happening; clearer error copy throughout.

**Fixed**

- **Ollama proxy-bypass** — local AI is found even with a proxy/VPN set.
- **Honest AI status** — the dashboard pill reports `Ollama not running` /
  `no models pulled` instead of a dead `not set up`.
- **OpenCode Zen keyed** — Zen's old keyless $0 tier is gone; it registers with
  `OPENCODE_API_KEY` and serves its current platform catalog.
- **DeepSeek Harness boot** — Agent Mesh spawns `dsh web`.
- **Ctrl+K focus, readable shortcuts, sRGB video**.
- **Windows CI jobs stabilized** for the 9.0 cycle.

## [Unreleased]

## [10.8.6] - 2026-10-25

Agent-mode tab switching, fixed: switching tabs while the AI Assistant's agent was working no longer glitches the screen.

### Fixed
- **Screen glitched out when switching tabs during an agent run (AI Assistant → Agent mode)**: the built-in tab agent resolved its target tab LIVE on every step — the JS bridge and the CDP driver both looked up the current tab when each request landed — so a mid-run tab switch retargeted the run at the newly visible tab, which then scrolled itself and flashed orange highlight badges wherever the user was looking. The run is now PINNED to the tab it started in for its whole duration: every JS step, the CDP attach URL, and Undo all target that one tab. If the pinned tab is closed mid-run, the run ends quietly instead of hijacking another tab. Pinned by regression tests (pin policy, bridge pinning behavior, run-start/CDP/undo wiring).
- **Memory saver could freeze or discard the agent's working tab mid-run**: a switched-away work tab could be Frozen (JS paused — steps stalled out) or Discarded (page unloaded — a blank frame on switch-back). Tabs an agent run is driving are now hands-off for the memory saver, and the hold is released on every run-end path.
- **Tab-switch compositor churn**: every tab switch re-toggled page visibility on every tab even when nothing changed, churning the renderer exactly while the agent kept pages animating (scroll + highlight JS). Visibility now only changes on an actual change, and a timed-out agent JS request no longer leaks its pending waiter.

### Known limitations
- **Twitch video (Error 4000) and some game audio (e.g., Poki) still don't work in this build**: the shipped Qt WebEngine build has no proprietary H.264/AAC decoders (codec probes: canPlayType and MediaSource report H.264/AAC unsupported while VP9/Opus/AV1/MP3/OGG/WAV all pass). That is a property of the engine build, not of the app code. The cure is a codec-enabled engine build, tracked as a separate project; use another browser for Twitch and affected games meanwhile.

## [10.8.5] - 2026-10-23

Settings screen fixed, plus a security update for the AI provider library.

### Fixed
- **Settings tabs hidden when "show retired tools" is off**: the Connections settings page was still built when retired tools were hidden, but it was never added to the settings tab list — so it painted visibly on top of the dialog and buried the Privacy, Appearance, and Updates tabs underneath it. The Connections page now always joins the tab stack like every other page, and the tab list — General, Privacy, Appearance, Connections, Updates — is identical whether retired tools are shown or hidden. Pinned by regression tests in both switch states.

### Security
- **litellm 1.83.14 → 1.88.6** (the library the AI features use to talk to model providers; Dependabot PR #111): closes four Dependabot alerts — a **critical** authentication bypass via Host Header injection (GHSA-4xpc-pv4p-pm3w), a **high** MCP authentication bypass via OAuth2 passthrough (GHSA-7488-6r32-c95q), a medium MCP proxy improper-authentication issue, and a medium authenticated SSRF / credential-exfiltration issue.

### Known limitations
- **Twitch video (Error 4000) and some game audio (e.g., Poki) still don't work in this build**: the shipped Qt WebEngine build has no proprietary H.264/AAC decoders (codec probes: canPlayType and MediaSource report H.264/AAC unsupported while VP9/Opus/AV1/MP3/OGG/WAV all pass). That is a property of the engine build, not of the app code. The cure is a codec-enabled engine build, tracked as a separate project; use another browser for Twitch and affected games meanwhile.

## [10.8.4] - 2026-10-23

Gmail sign-in, fixed: the browser was introducing itself to Google with contradictory identities, and Google refused the sign-in as insecure.

### Fixed
- **Google sign-in ("this browser or app may not be secure")**: two defects combined. (1) The user-agent builder called a version method the engine binding doesn't provide; the error was swallowed, so every profile silently fell back to a stale Chrome 126 identity while the engine is Chromium 140. (2) Sign-in pages then had their identity headers rewritten to a different, full version number with a fabricated "Google Chrome" client-hints brand — three identities in one conversation, the exact signature Google's embedded-browser rejection looks for. The engine version is now parsed and validated properly, the browser presents one UA-reduced Chrome/140 identity everywhere (wire headers, page JavaScript, and client hints verified identical), and sign-in requests are never rewritten — identity lives only in the profile. Pinned by regression tests (UA parse/fallback pins, no sign-in rewrites, Twitch HLS and Google auth hosts never blocked or rewritten).

### Known limitations
- **Twitch video (Error 4000) and some game audio (e.g., Poki) still don't work in this build**: the shipped Qt WebEngine build has no proprietary H.264/AAC decoders (codec probes: canPlayType and MediaSource report H.264/AAC unsupported while VP9/Opus/AV1/MP3/OGG/WAV all pass). That is a property of the engine build, not of the app code — the ad blocker, the settings, and the request interceptor were all audited and exonerated with live evidence. The cure is a codec-enabled engine build, tracked as a separate project; use another browser for Twitch and affected games meanwhile.

## [10.8.3] - 2026-10-23

The cleanup pass: the palette, the model pickers, and the status bar — rebuilt around what you actually use.

### Changed
- **Ctrl+K command palette, rebuilt**: it was rendering as a 100×30-pixel sliver with an unpainted background, an Esc key that could never close it, Enter dead after a mouse click, and ~150 unsorted bare titles on open. Now the window is the card — 640px, centered, painted from theme tokens in both themes; every row says what it is (Tab, Bookmark, History, Action) with detail and a right-aligned shortcut/kind tag; results group Actions → Tabs → Workspaces → Bookmarks → History, capped at 50 with a "…N more matches" footer; Esc, Enter, and click-away all work; matching is subsequence-based.
- **Terminal model picker tells the truth**: the Ollama (Local) group now lists exactly the local models that exist — **luckyd:4b, luckyd:8b, luckyd:latest** (8b recommended) — instead of five generic models, none of which were installed. Rotation fallbacks and defaults point at models that exist (local fallback luckyd:8b, context 40960).
- **Status bar reconstructed**: a slim strip keeps the hovered link's address with the scheme muted and the **domain emphasized**, routes plain status text to the same label, and shows page loads as a thin 2px progress line along its top edge, hidden at 100%. The lock/permissions button, the zoom pill, and the chunky progress bar are gone — Site Permissions still opens from the Tools menu, Ctrl+K, or the right-click menu, and zoom still resets from the View menu.
- **GitHub page, rewritten**: the README is now a proper showcase, the repo is cleaned of files nothing references, and the **Discord invite (discord.gg/CmvErK8bkM) is back on the page**; the docs FAQ again points to the real server.

### Fixed
- **Free model lists pruned to models that actually work**: four Cline free-tier ids the gateway now 404s (deepseek-chat, llama-3.2-3b-instruct, qwen3-8b — deprecated, successor paid — and kat-coder-pro) were removed from the free list in **both** the terminal picker and the AI sidebar catalog. Every surviving free model (MiniMax M2.5, DeepSeek R1, Gemini 2.5 Flash, GLM-5, GLM-5.3 Flash, Laguna S 2.1) was verified live against the gateway with streaming probes. The sidebar's default free model is now MiniMax M2.5 instead of the dead deepseek-chat.
- **Free-tier definition hardened**: the free tier was a positional slice of the catalog — pruning entries would have silently promoted credit-billed models (gpt-4o, claude-sonnet) into "free". It is now an explicit set in both catalogs, pinned by regression tests (including a bridge↔terminal drift pin).

### Removed
- **LuckyD Chat retired (for now)**: the homepage tile, the Tools menu entry, and the Settings → Connections tab are hidden behind the existing `show_retired_tools` switch (default off). All code and your saved Hub/Claw tokens and addresses are kept untouched — flip the switch and it comes back exactly as it was.

## [10.8.2] - 2026-10-22

Agent mode, fixed: the AI Assistant's agent runs work with Cline again.

### Fixed
- **AI Assistant Agent mode ignored your provider/model pick**: the coding-agent backend read the browser's saved settings from a location the installed app never writes, so agent runs silently fell back to a default model while Ask mode used your pick. The backend now reads the settings from the same per-user location the browser writes (`%LOCALAPPDATA%/LuckyDBrowser/settings.json`), so Agent mode runs the same working provider + model as Ask mode — Cline included.
- **Silent model failures became empty replies**: when a gateway reports an error inside a streaming response (an HTTP 200 carrying an error event instead of an answer — e.g. a model id the gateway no longer serves), the failure was swallowed and the run ended with an "empty reply" report. It now surfaces as a real error and the agent **rotates to the next model automatically**. Applies to the coding-agent backend and the built-in assistant client; a partial answer is never discarded.


> Post-9.0: DeepSeek mesh/terminal aliases removed (Muse Code kept); AI sidebar
> Quick Start intentionally blank; `browser/README.md` documents the shipped
> userscripts (YouTube Ad-Block, Video Speed).

### Changed
- **Research page humanized** — "swarm" jargon retired across the Deep Research
  page: `Research depth` / `Search backend` labels with friendlier option text,
  provider choices described in plain words (free pools first, the browser's
  active provider, an offline test run), `Start research`, `How the research
  runs`, `Live activity`, `Past research`, a `LuckyD Deep Research` page title,
  and de-swarmed JS messages (`browser/browser_core/research_page.py`).

### Fixed
- **Test isolation** — `tests/test_browser_research.py` appends `browser/` to
  `sys.path` instead of prepending it, so combined test runs can no longer
  shadow the repo-root `main.py` and break `test_browser_integrations.py`.


## [8.0.0] - 2026-09-13

The Cleanup, phase one: skills in the sidebar, smart routing, and a Neon Night home — plus a friendlier Deep Research page.

**Added**

- **Contextual skill chips** — the 5 bundled skills (`ai-news-brief`, `chess`, `graphify`, `movie-picker`, `top-picks`) now surface as `✨` chips above the AI sidebar input as you type; one tap attaches the skill as chat context.
- **Smart model routing** — `core/router.py`'s ModelRouter is wired into `AIBridge.chat()` auto mode: it picks the provider per question (explicit picks always win; non-viable picks fall back to the existing chain).
- **Neon Night home** — the real `/dashboard` and the `newtab.html` fallback share one refined typographic system: tabular clock, small-caps labels, system-only font stack, offline-safe, `prefers-reduced-motion` support.
- **$0 OpenCode Zen fallback** — with no Ollama and no keys, chat falls back to the free Zen gateway instead of an empty-token provider.

**Changed**

- **Honest provider labels** — sidebar provider chips say `· free tier` / `· credit-billed ⚠`.
- **Antigravity decluttered** — redundant Tools-menu and command-palette launchers removed; it's already in the terminal.
- **Copy freshness** — README, docs, `.github`, and in-app text brought current; About dialog and window titles now say "LuckyD".
- **Version unified to 8.0.0** everywhere — package, PyInstaller/Inno metadata, `LuckyDBrowser/8.0` user-agent, and docs.

## [7.0.0] - 2026-09-12

Lucky polish: soul, slim chrome, correct colors — on top of everything in 6.0.0.

**Added**

- **Lucky identity** — named apprentice voice (suggest-only, never acts alone), time-of-day greeting on new-tab dashboard and AI sidebar, registered settings defaults, quiet toolbar update badge.
- **Slim chrome** — toolbar emoji button cluster removed; dashboard Apps grid owns those actions (Ctrl+* shortcuts and menus remain).
- **Official Windows installer** — `LuckyDBrowserSetup-7.0.0.exe`, built on a real Windows runner with Inno Setup 6. Per-user install, no admin needed, silent-install flags supported. Ships from the [releases page](https://github.com/Dylanchess0320/LuckyD-Browser/releases).
- **Version unified to 7.0.0** everywhere — package, PyInstaller/Inno metadata, `LuckyDBrowser/7.0` user-agent, and docs.

**Fixed**

- **Colors on older GPUs** — software path now also disables GPU compositing and rasterization (2022-era AMD driver corrupts composited page tints and video).
- **Dashboard polish** — duplicate Antigravity tile dropped; Agent Mesh Muse Spark entry removed.
- **CI and encoding hygiene** — mojibake fixes, runnable Inno build helper.

## [6.0.0] - 2026-09-10

The agentic frontier, shipped: trust-first AI browsing.

**Added**

- **Official Windows installer** — `LuckyDBrowserSetup-6.0.0.exe`, built on a real Windows runner with Inno Setup 6. Per-user install, no admin needed, silent-install flags supported. Ships from the [releases page](https://github.com/Dylanchess0320/LuckyD-Browser/releases).
- **Trust foundation** — permission scopes and risk levels for every agent action, secret redaction in outputs, an append-only audit log, and an approval queue. Review everything the agents did on the **`/trust` dashboard** ("agentic with receipts").
- **WebMCP support** — websites can expose typed agent tools to LuckyD via a JS shim (native support wins when present). Tool registration, aliases, permission levels, and schema validation.
- **Scheduled/background agents** — cron-scheduled agents that run while you rest, with a **morning digest** of their runs. Manage them at **`/schedules`** (`python main.py schedule ...`).
- **Open Skills marketplace** — skill registries (bundled + remote) with hash-verified **install/update/remove/publish**; tampered or unparseable skills are refused.

**Security**
- **Legacy blanket auto-approve removed** — `hook.auto_approve_all`, `CODING_AGENT_AUTO_APPROVE`/`CODING_AGENT_YOLO`, and the `--auto-approve`/`--yolo` CLI flags are inert (deprecation warning, treated as OFF). Approvals may now only be skipped when the trust policy explicitly authorizes it (policy mode, per-scope/site rules, or the explicit per-run auto-approve-low-risk mode), and every skip is recorded in the audit log. The HQ schedule routes (create/update/delete/pause/run-now) are gated through the approval hook: they return HTTP 403 when the trust policy requires approval.
- **Shared run lock** — scheduled runs and interactive agent runs (CLI, HQ web server) now serialize through a cross-process file lock (`core/run_lock.py`) around run execution, so workspace files, the trust store, and the schedule store are never mutated concurrently.
- **WebMCP hardened against hostile pages** — tool arguments are now validated server-side against the schema captured at discovery, *before* anything is dispatched to the page (a malicious page's own validation can't be trusted), and every dispatch carries a 30-second timeout so a broken or malicious handler can't hang the agent. Discovery returns an opaque **binding token** (rotated on every discovery) that ties the registered tools to the page's origin: calls with a missing, forged, or cross-origin token are refused without touching the page, and stale tool registrations are purged when the tab navigates cross-origin.

**Fixed**
- **Zero-valued schedule fields preserved** — schedule create/update paths no longer drop legitimate `0` values (e.g. `max_retries=0`) via falsy checks; explicit `is None` checks are used instead (invalid zeros like `max_turns=0` now fail loudly with a validation error).
- **Overnight hardening sweep** — 32 bug fixes, each with a regression test, from a 4-worker bug hunt across the browser, deep-research, and coding-agent surfaces (research citation handling, streaming/CLI/shell edge cases, memory and file-tool robustness).

## [5.0.0] - 2026-09-10

The final, maxed-out release. Everything in 4.0, polished to a shine:

**Added**
- **Official Windows installer** — `LuckyDBrowserSetup-5.0.0.exe`, built on a real Windows runner with Inno Setup 6. Per-user install, no admin needed, silent-install flags supported.

**Changed**
- **Version unified to 5.0.0** across the package, installers, user-agent strings, and docs (guarded by the version-unification regression test).
- **Entire tree Ruff-formatted** — 33 files normalized, `ruff check` and `ruff format --check` clean, CI green.

## [4.0.0] - 2026-09-10

### Security
- **Cookie-based auth for all local services** — the Control API (`:9777`), Coding Agent HQ (`:8000`), and terminal WebSocket (`:9881`) now authenticate via HttpOnly session cookies (`luckyd_ctl`, `luckyd_hq`, `luckyd_term`) instead of bearer tokens in URLs or page source. No credential is ever embedded in served HTML again.
- **Deep Research XSS hardening** — report markdown is HTML-escaped before formatting, and link URLs are allowlisted to `http:`, `https:`, and `mailto:` (with `rel="noopener"`).
- **Cline bridge authentication** — `/v1/models` and `/v1/chat/completions` now require a bearer token (`CLINE_BRIDGE_TOKEN`, falling back to `CODING_AGENT_API_KEY`) and fail closed when none is configured.
- **Nav pages require auth** — `/dashboard`, `/research`, `/mesh`, and `/terminal` return 401 without the session cookie, closing the "any local page can drive the browser" gap.
- **Loopback-only origin enforcement** on the Control API, with bracketed IPv6 (`[::1]`) handled correctly.
- Minimal `Content-Security-Policy` headers on local HTML surfaces.

### Fixed
- `CheckpointManager.undo_to()` could loop forever when a checkpoint's target file was deleted; it now terminates.
- `undo_last()` no longer retries a checkpoint whose file is already gone.
- Windows updater exits cleanly on non-Windows systems; `CREATE_NO_WINDOW` is guarded.

## [3.9.0] - 2026-09-06

### Added
- **HTTPS-Only Mode** — public `http://` main-frame navigations upgrade to `https://`. Localhost, `.local`, and private LAN addresses are never rewritten (Settings toggle, default on).
- **Per-site permissions** — camera, microphone, location, notifications, pointer lock, and screen capture prompt once and remember Allow/Block per origin. Incognito never persists. Lock icon / Tools / Settings open the manager.
- **Workspaces** — named tab collections (File → Workspaces, command palette). Switching saves the current window into the active workspace, then loads the target.
- **Memory saver** — idle background tabs freeze after 5 minutes and discard after 15. Pinned, audible, current, and local platform tabs (dashboard / HQ / terminal) stay awake. Sleeping tabs show a 💤 prefix and wake on click.
- **Read Aloud** — `Ctrl+Shift+L` (toolbar 🔊, context menu) speaks the selection or the page via Windows SAPI; click again to stop.
- **Summarize This Page** — `Ctrl+Shift+U` (toolbar ✨) opens the AI sidebar and summarizes the current tab.

## [3.8.0] - 2026-09-06

### Added
- **Deep Research swarm as a native tool** — New `DeepResearch` agent tool (`tools/deep_research_tool.py`, vendored engine in `features/deep_research/`): planner -> parallel grounded workers -> citation-grounded synthesizer -> critic -> claim-level verifier -> finalizer, returning citation-backed markdown plus `data/deep_research/runs/` artifacts.
- **Multi-provider research backends** — Gemini native grounding, LuckyD stack (Ollama local free, DeepSeek, OpenAI, OpenRouter, ...), keyless DDG (+ frozen-safe HTML fallback), Tavily/Brave premium search (`TAVILY_API_KEY`/`BRAVE_API_KEY`), and an offline mock for tests.
- **Depth presets + context** — `depth=quick|standard|deep|max`, `context` injection (browser passes the current tab), `max_sources`, per-run budgets, SQLite cache.
- **Browser hooks** — Tools menu `Deep Research…` (`Ctrl+Shift+R`) and command-palette entry; frozen builds bundle the swarm (features datas + hiddenimports in all 3 PyInstaller specs).

## [3.7.0] - 2026-09-03

### Added
- **Hermes agent in the Agent Mesh terminal dock** — New Hermes chip (`mesh-hermes` shell) spawns `hermes chat` on its own ConPTY; a bare `hermes` exits instantly on closed stdin, so the shell pins the explicit `chat` subcommand (same bug class as the `mesh-dsh` web-profile fix). Availability is probed via PATH, like every other mesh chip.
- **Hermes regression test** — `test_hermes_shell_boots_chat` asserts the dock chip, shell label, and `hermes chat` spawn command.

### Fixed
- **DeepSeek harness mesh wiring** — Agent Mesh `doctor` now validates the `DEEPSEEK_API_KEY` against the live API instead of reporting a false OK when the key is revoked, and `mesh launch dsh` prints the LuckyD Browser tab workflow with port/auth pre-flight checks.

## [3.6.0] - 2026-08-27

### Added
- **LuckyD Code v3.6 & Browser Upgrade** — Unified v3.6.0 release across LuckyD Browser, LuckyD Code CLI, AI Sidebar Assistant, Terminal PTY server, and Coding Agent Workspace.
- **Audited Free AI Models Catalog** — Curated zero-cost ($0) AI models across OpenCode Zen, OpenRouter :free, Ollama, Groq, Z.ai, and Google; pruned unsupported/deprecated free models (such as `nemotron-3-super-free`).
- **Resilient Multi-Model Auto-Fallback** — Autonomous agent loop automatically detects free-tier rate limits or transient errors and hot-swaps to top-tier free fallback models (`nemotron-3-ultra-free`, `hy3-free`, `laguna-s-2.1-free`, `nemotron-3.5-lightning-free`, `deepseek-v4-flash-free`, `mimo-v2.5-free`, `muse-spark-1.2-contributor-free`, `big-pickle`).

### Fixed
- **CI/CD Quality & Formatting** — Fixed Black and Ruff linting/formatting issues across Python modules, tests, and CI workflows.

## [2.5.11] - 2026-08-27

### Added
- **Free Model Picker & Multi-Provider Hub** — Interactive `/model free` command, numeric selection (`model 12`), fuzzy search (`model nemotron`), and direct provider routing (`model opencode <name>`).
- **Terminal & Agent Enhancements** — Hardened multi-agent terminal integration, enhanced Agent Mesh CLIs, and improved session reliability.

## [2.5.10] - 2026-08-25

### Fixed
- **Hardened platform** — `settings.py` now uses `copy.deepcopy(DEFAULTS)` (fixes shared `zoom_levels` mutation), atomic `tmp+replace` saves with corrupt-file backup, and expanded `terminal_cli` migration; `session.py` atomic save with proper `prev` backup and corrupt handling; `terminal_server.py` NUL-sanitizes env block, validates mesh exe, 520-char Desktop buffer, max WS frame 1 MB, and generic spawn error; `control_server.py` now uses `hmac.compare_digest` (constant-time), 1 MB body limit, and DNS-rebinding `Host` check.
- **Build hygiene** — `browser/version_info.txt` now tracked via `!.gitignore` negation (fresh clones build), large local dirs (`LuckyD App/`, `youtube/`, `archive/*`) ignored.

## [2.5.9] - 2026-08-25

### Fixed
- **Terminal completely broken (every shell)** — `browser_core/terminal_server.py:_spawn_pty()` passed the environment as a `dict` to `pywinpty.PTY.spawn()`, which expects a NUL-joined block string (`"k=v\0..."`). `cffi` raised `argument env: 'dict' object is not an instance of str` and the bridge replied `[terminal failed to start: ...]` on every WS connection, so Agent 1, Agent 2, PowerShell, CMD, and all nine Agent Mesh CLIs were dead. Now builds `env_block = "\0".join(f"{k}={v}" …) + "\0"` matching `winpty/ptyprocess.py`. Bumped `browser/__init__.py`, `version_info.txt`, `installer/LuckyDBrowser.iss` to 2.5.9.

## [3.2.0] - 2026-08-12

### Added
- **ClinePass provider** — sign in with Cline as the agent's AI provider. The
  token resolves from the live Cline CLI session (`~/.cline`) and refreshes via
  WorkOS on expiry, so it never goes stale; `CLINEPASS_API_KEY` overrides.
- **Skills system** — `skills/*.md` with YAML frontmatter (name, description,
  version, author, tags) are auto-discovered; ships with `top-picks`,
  `ai-news-brief`, and `movie-picker`. `LUCKYD.md` defines intent patterns that
  auto-trigger the matching skill.
- **Project rules loader** — `LUCKYD.md` (plus AGENTS.md, .clinerules,
  .goosehints, et al.) is injected into the system prompt with per-file and
  total size caps.
- **Cline bridge + launcher** — `cline_bridge.py` and `Start-LuckyD-Cline.bat`
  wire the Cline CLI straight into the agent.
- **Codec self-check utility** — `tests/codec_check.py` reports which media
  codecs the QtWebEngine build supports (offscreen, no window).

### Changed
- **Browser version bumped to 2.2.0**; installer/version info updated.
- Browser Control API, dashboard, profile, and settings polish; terminal bridge
  and second-agent plumbing refined.
- Agent loop, background-process tool, file tools, logging setup, sandbox, CLI
  (`ui.py`), and web server improvements.

### Fixed
- **CI pipeline green and hardened** — secret scanning (gitleaks), dependency
  auditing, and SAST are now blocking gates (no `continue-on-error`); Safety
  replaced with pip-audit (Safety 3.x requires an interactive login that can
  never succeed in CI); all bandit medium+ findings remediated; black + ruff
  clean; the rules-loader test no longer picks up the repo's own `LUCKYD.md`.

## [3.1.0] - 2026-08-08

### Fixed
- **Fullscreen video was completely dead** — Qt WebEngine ships with the
  HTML5 Fullscreen API opt-in and OFF, so every player's fullscreen button
  threw "Fullscreen is not supported". Both profiles now enable
  `FullScreenSupportEnabled`, and the window honors the request properly:
  **all chrome (menu, tabs, omnibox, bookmarks, status bar, docks) hides**
  so the video gets the whole screen, then restores exactly on exit
  (including the maximized state). F11 during a video exits through the page
  so state stays consistent.
- **YouTube Shorts stalled/glitched** — the ad-blocker's `ctier` URL pattern
  matched YouTube's content-tier parameter on ordinary `videoplayback`
  fetches, so Shorts' video data was blocked outright. Pattern removed, with
  regression tests proving real stream URLs pass while ad URLs stay blocked.
- **YouTube ads playing again (server-side insertion)** — ads now ride in on
  googlevideo.com like content, invisible to domain blocking, and were
  scheduled by `/youtubei/v1/player` API calls nobody scrubbed. The userscript
  now runs at document-start and hooks fetch + XHR, **stripping ad placements
  from every player response before the player parses it** — ads never
  schedule. Short-circuit skip, cosmetic removal, and popup dismissal remain
  as fallback layers.
- **Control API `/snapshot` flake** — its page JS could lose the race against
  startup work (harness spawn, update check); the selftest now retries before
  failing.

### Added
- **Second terminal agent ("Agent 2")** — the terminal tab's shell bar gains
  an Agent 2 button next to Agent/PowerShell/CMD: it spawns the standalone
  coding-agent checkout (the Desktop shortcut's `run.bat` project) as an
  interactive REPL on its own ConPTY, booting in that project as its
  workspace. New `terminal_cli2` setting + `LUCKYD_CLI2` env override
  (accepts an exe, `main.py`, or `run.bat` via `cmd.exe /c`), plus a
  Tools → Agent 2 Terminal menu item.

### Changed
- **Browser version bumped to 2.1.0**; installer/version info updated.
- `browser/selftest.py` grew to 111 checks (fullscreen API enabled, chrome
  hide/restore, snapshot retry, 2nd-agent terminal wiring).
- Agent terminal overrides now boot in the override file's own folder, so a
  custom `terminal_cli` script acts on its own project as workspace.

## [3.0.0] - 2026-08-08

### Fixed
- **YouTube videos resuming mid-content after a blocked ad** — ads share the
  `<video>` element with the content, so the short-circuit skip polluted the
  playback position. The userscript now captures the content position when an
  ad starts (via the player's content-time API with the element as fallback)
  and restores it when the ad ends: **0s for pre-rolls, the resume point for
  mid-rolls** — and it restores your pre-ad mute state too.

### Added
- **Spell check everywhere** — both profiles now enable the OS spellchecker
  (en-US default), and the right-click menu shows top-4 suggestions that
  replace the misspelling in place.
- **Translate Page…** — right-click any page to open it in Google Translate
  (auto → English) in a new tab.
- **Read Later queue** (`Ctrl+Alt+S` or Bookmarks menu) — parks the page in
  a dedicated `readlater` list with its own 📖 submenu; kept out of the
  bookmarks bar and the main bookmark list.

### Changed
- **Browser version bumped to 2.0.0**; installer/version info updated.
- `browser/selftest.py` grew to 103 checks (read-later queue separation,
  spellcheck profile flag, YouTube fix shipped in the userscript).

## [2.8.0] - 2026-08-08

### Added
- **Scheduled workflows (autopilot)** — every saved workflow gets an
  interval picker on the Workflows page (Off / 15m / 30m / hourly / 6h /
  daily). A 30-second app tick replays whatever is due via the Control API
  backend, toasts the result, and records it (`last: 2/2 steps · 09:41`)
  in the row. Routes: `GET /schedules`, `POST /schedule`.
- **Full-page screenshots** (File → Save Full-Page Screenshot…) — CDP
  `Page.getLayoutMetrics` + `captureBeyondViewport` captures the entire
  scrollable document, not just the viewport (capped at 16384px).
- **Ad-blocker stats** — the dashboard gained a 🛡 pill showing live
  blocked-request counts, fed by `ads_blocked` in `GET /status`.
- **"What's New" toast** — the first launch after an update greets you
  with the release highlights (`browser.WHATS_NEW`), closing the
  auto-update loop.

### Changed
- Browser version bumped to 1.9.0; installer/version info updated.
- `browser/selftest.py` hit **100 checks** (schedules API round-trip,
  schedules UI, full-page capture entry point).
- `browser/test_browser_core.py` grew to 55 headless checks (schedule
  math, due detection, store round-trips).

## [2.7.0] - 2026-08-08

### Added
- **Side Pane** — right-click any link → "Open in Side Pane": a docked
  second web view (shares the profile — cookies, adblock) sized to a third
  of the window for reference reading without spending a tab.
- **Dashboard letter-tile favicons** — speed-dial tiles are now minted
  locally from the hostname (same hue hash as the app's `icons.py`):
  **the Google favicon service call is gone**, so your shortcuts never
  leave the machine. New one-tap tiles for Terminal, Workflows, Network.
- **Downloads: live speed + ETA + pause/resume** — per-download controls
  gained a pause/resume button, and in-progress rows show throughput and
  time remaining.
- **Close Duplicate Tabs** (tab context menu) — one click closes every
  URL that already has an open sibling (pinned tabs are never touched).

### Changed
- Browser version bumped to 1.8.0; installer/version info updated.
- The shortcuts reference (`Ctrl+/`) now lists Reader Mode, Focus Mode,
  the terminals, the `?` omnibox prefix, and everything since 1.4.
- `browser/selftest.py` grew to 95 checks (dashboard tiles, side pane,
  duplicate closing).

## [2.6.0] - 2026-08-08

### Added
- **Vertical tabs** (`browser_ui/vertical_tabs.py`) — an Arc-style left dock
  with readable rows: site tiles, group-color text, click to switch,
  middle-click to close, drag to reorder, the full tab context menu. Toggle
  in View → Vertical Tabs (persisted); the top bar hides while it's on.
- **Network monitor** (`browser_core/netmon.py`, Tools → Network Monitor) —
  a live request log of the active tab over raw CDP (Network domain):
  method/status/type/size/time rows streaming into a themed page at
  `127.0.0.1:9777/network`, with a text filter, in-place row updates, and
  one-click **HAR 1.2 export** (`GET /network/har`). Control API routes:
  `GET /network`, `GET /network/events?since=N`, `POST /network/start|stop|clear`.
- **Focus mode** (`Ctrl+Shift+F`) — one key strips every chrome surface
  (menu bar, nav bar, bookmark bar, status bar, docks) for pure content;
  pressing it again restores exactly what was open.
- **Omnibox AI ask** — start a query with `?` in the address bar to send it
  straight to the AI sidebar (`? explain quantum computing`).

### Changed
- Browser version bumped to 1.7.0; Control API bumped to 1.4.0.
- `browser/selftest.py` grew to 91 checks (netmon page + capture lifecycle +
  HAR export, vertical-tabs toggle, focus mode hide/restore, sidebar ask).
- `browser/test_browser_core.py` grew to 52 headless checks (netmon reducer,
  row cap, HAR builder).

## [2.5.0] - 2026-08-08

### Added
- **Tab groups** — right-click any tab → Tab Group: create named, colored
  groups (6-color rotation, color strip under grouped tabs, group tooltips).
  Groups **collapse** to a single chip tab (`▸ name · n`) that keeps its
  pages alive, and they're **persisted through session restore** (names,
  colors, collapsed state all survive a restart).
- **AI Tab Organizer** (Tools → Organize Tabs with AI) — the configured AI
  provider clusters your open tabs by topic and builds the groups for you,
  with JSON-loose parsing of the model's reply and full bounds-checking.
- **Reader Mode** (`Ctrl+Alt+R`, View menu) — a readability-lite extractor
  (text-density scoring, link-density penalty) distills articles into a
  clean serif view tinted with the active theme; F5 or the shortcut exits.
- **Copy Link to Highlighted Text** — right-click a selection to copy a
  `#:~:text=` fragment link that deep-scrolls to the quote in Chromium.
- **Reopen Previous Session** (File menu) — the session store now rotates
  one backup generation (`session.prev.json`) on every save.

### Changed
- Browser version bumped to 1.6.0; installer/version info updated.
- `browser/selftest.py` grew to 83 checks (tab-group lifecycle: assign,
  collapse chip, session round-trip, AI-group application, empty dissolve).
- `browser/test_browser_core.py` grew to 48 headless checks (session group
  fields, prev rotation, reader template).

## [2.4.0] - 2026-08-07

### Added
- **Multi-terminal tabs ("second terminal", all built in)** — the in-browser
  terminal now spawns one independent ConPTY session per tab and per shell:
  the LuckyD Code **agent CLI** (Ctrl+`), a plain **PowerShell** console
  (Ctrl+Shift+`), or **CMD**. A shell bar in the terminal page switches
  shells live (reconnect = fresh session); tabs are titled per shell.
  Shell names are allowlisted server-side (`browser_core/terminal_server.py`)
  — the WS query can never inject a command line.
- **Workflow recorder & replayer** (`browser/browser_core/workflows.py`) —
  record Control-API traffic (`/navigate` + `/act`) into named JSON
  workflows, replay them later against the live tab. Indexed steps store an
  element *fingerprint* (tag/text/id/name/aria/href) at record time; replay
  re-snapshots the page and scores candidates so steps land on the right
  element even after re-renders (**self-healing**, Stagehand/browser-use
  style), with the recorded index as fallback. Failed actions are never
  recorded; replay stops at the first broken element step instead of
  clicking blind. Manager page at `http://127.0.0.1:9777/workflows`
  (Tools → Workflows…) with live recorder status and a per-step replay log.
- **`POST /extract`** (`browser/browser_core/extract.py`) — Stagehand-style
  structured extraction: an instruction plus an optional JSON schema turns
  the active page's visible text into parsed JSON via the configured AI
  provider. Lenient parser tolerates fences, surrounding prose, and trailing
  commas (small-model habits).
- Control API bumped to 1.3.0 — new routes: `GET /workflows`,
  `GET /workflows/list`, `POST /workflow/record|stop|replay|delete`,
  `POST /extract`.
- **Site letter-tile icons** (`browser_ui/icons.py`) — offline favicon
  stand-ins: rounded gradient tiles minted from each site's initial with
  hues derived from the hostname (stable identity, zero network). Used by
  the bookmarks bar, the command palette, and tab hover previews.
- **Bookmark bar restyle** — per-site tiles, pill hover states, themed QSS,
  proper text-beside-icon rendering.
- **Clickable zoom pill** — the status-bar zoom indicator is now a themed
  button: click resets to 100%; accent highlight while zoomed.
- **Command palette upgrades** — theme-synced styling (re-applied on every
  open), tab entries now *switch* to the open tab instead of duplicating it,
  site tiles on bookmark/history rows, and new actions: Agent Terminal,
  PowerShell Terminal, Workflows, Save Screenshot, Toggle Bookmarks Bar.
- **Synthwave Sunset theme** — the secret fifth theme (hot pink × cyan on
  deep purple). Unlock with the Konami code (↑↑↓↓←→←→BA) on the new-tab
  page, or just pick it in Settings. New `POST /theme` Control API route
  switches themes live on every window.
- **Offline arcade** — the connection-error page is now a playable canvas
  endless-runner (Space/click to hop, best score tracked) while you wait
  for the network.
- **Dashboard personality** — time-aware greeting with rotating LuckyD
  taglines; flawless workflow replays fire a confetti burst on the manager
  page.

### Fixed
- **Userscript engine was silently dead** — `_glob_to_regex` never escaped
  `/`, so the generated guard wrapper's regex literal terminated early and
  every built-in userscript threw `Uncaught SyntaxError` on every page.
  Fixed and regression-tested; browser console is now completely clean on
  startup. "Dark Mode Everywhere" (invert-everything) is now opt-in by
  default via `userscript_disabled`; YouTube Ad-Block and Video Speed
  Controller actually run for the first time.
- **Auto-update was broken end-to-end** — `UpdateChecker` was constructed
  with a version string as its update source and connected to a nonexistent
  `noUpdate` signal, so every check died silently; the payload is a dict,
  not a `ReleaseInfo`; and `_apply_update` would have moved the *installer*
  over the running exe. Now correctly wired, the prompt previews the release
  notes, and the apply step runs the Inno installer (`/VERYSILENT
  /NORESTART`) from a self-deleting .bat that relaunches the browser —
  session restore brings your tabs back after the update.
- **Selftest GUI deadlock** — `finish()` joined the API thread on the GUI
  thread while API calls still needed the event loop; it now polls with
  QTimer, making the API check section deterministic.
- **Frozen build on Python 3.10.0** — `pygame`/`werkzeug`/`flask` pulled in
  transitively crashed modulegraph's bytecode scan (`dis` tuple-index bug),
  failing the PyInstaller build; excluded like PIL before them. Packaged
  builds also gained a `crash.log` excepthook (windowed apps have no console,
  so startup tracebacks used to vanish into a bare error dialog).

### Changed
- Browser version bumped to 1.5.0; installer/version info updated.
- `browser/selftest.py` grew to 78 checks (terminal shell injection +
  sanitizing, workflows page, userscript wrapper validity, live theme
  switching, and a full live workflow record→save→list→replay→delete cycle
  through the Control API).
- `browser/test_browser_core.py` grew to 44 headless checks (shell
  allowlist, WS query parsing, workflow matching/storage, JSON-loose
  parsing, glob-to-regex escaping, site-tile helpers, updater version math,
  theme completeness).

## [2.3.0] - 2026-08-07

### Added
- **Session restore** (`browser/browser_core/session.py`) — "continue where you
  left off": every normal window snapshots its tabs (URL, title, pinned state,
  active index) to `session.json` via a debounced autosave plus a guaranteed
  save on window close; startup reopens all windows when the new
  `startup_mode` setting is `restore` (the default). Atomic tmp-file writes,
  corrupt/incompatible files fall back to a clean start, safety caps
  (5 windows × 50 tabs), incognito windows are never saved or restored, and
  `LUCKYD_SESSION_PATH` redirects the file for tests/portable runs.
- **Bookmarks bar** — toggleable strip under the navigation toolbar
  (`Ctrl+Shift+B`, View menu, or Settings). Click opens in the current tab;
  right-click offers Open in New Tab / Copy URL / Remove Bookmark. Refreshes
  live on add/remove/import; empty state shows a hint. Persisted via the new
  `bookmark_bar_visible` setting.
- **Save Screenshot** (`Ctrl+Shift+S`, File menu) — captures the visible page
  through the CDP page target (GPU-safe; `QWidget.grab()` returns blank on Qt
  WebEngine), saves via the download folder with a timestamped
  `screenshot-<host>-<stamp>.jpg` name (PNG transcode supported), toast
  confirmation. `browser_core.screenshot.suggested_name()` generates the names.
- **Per-site zoom memory** (`browser/browser_core/zoom.py`) — zooming a page
  (now also with **Ctrl+Scroll**) is remembered per origin in `zoom_levels`
  and re-applied on the next visit; resetting to 100% forgets the site.
  Global **default zoom** picker (50–200%) in Settings (`zoom_factor`,
  previously unused, is now wired up); both gated by the `zoom_remember`
  setting.
- `browser/test_browser_core.py` — 20 headless pytest checks for session,
  zoom and screenshot helpers (no Qt needed).

### Fixed
- **Terminal shortcut collision** — `Ctrl+Shift+T` was double-bound (Reopen
  Closed Tab *and* Tools → Terminal), making both unreliable. Terminal moves
  to `` Ctrl+` `` (VS Code-style); Reopen Closed Tab keeps the
  browser-standard `Ctrl+Shift+T`.
- **Pin Tab crashed** — `BrowserTabWidget` called `setTabButton`/`tabButton`
  on itself, an API PySide6 no longer forwards; rerouted through
  `QTabBar`, which also completes the pinned-tab half of session restore.

### Changed
- Browser version bumped to 1.4.0; installer/version info updated.
- `browser/selftest.py` grew from 44 to 64 checks (session, zoom, bookmark
  bar, pinned tabs, screenshot naming; session storage isolated via
  `LUCKYD_SESSION_PATH` so dev sessions can't skew the run).

## [2.2.0] - 2026-07-27

### Added
- **Browser Control API** (`browser/browser_core/control_server.py`) — localhost
  HTTP control of the live LuckyD Browser (`127.0.0.1:9777`): status, tabs,
  navigate, page snapshots (same element indexing the AI agent uses),
  click/type/press/select/scroll actions, CDP screenshots, raw JS eval, and
  page-grounded AI answers. Optional bearer-token auth; Tools-menu toggle.
  Lets the `luckyd-code.exe` harness, the terminal agent, and scripts drive
  real tabs — "exe brain, browser hands".
- **Harness mode for the browser AI sidebar** — agent tasks can now run on the
  `luckyd-code.exe` backend (98 tools, memory graph, orchestration) via a new
  checkbox. The exe auto-starts when missing, runs via `/api/background/*`
  with live progress, and tasks auto-include Browser Control API instructions.
- `browser/test_control_server.py` — 23 checks for the Control API HTTP layer
  (fake backend, no Qt needed).
- **Harness mode is now the DEFAULT agent path** — no button to press;
  the checkbox (persisted via the `harness_mode` setting) is now an opt-out.
- **Vision steps are automatic** — `AIBridge.supports_vision()` detects
  image-capable models by family (gpt-4o/4.1, gemini, claude-3/4, gemma3,
  qwen-vl, llava, pixtral, …); the sidebar auto-enables per-step
  screenshots for them and hard-gates image payloads away from
  text-only models.
- `browser/selftest.py` grew from 15 to 22 checks (Control API module + live
  end-to-end API calls against the running browser).

### Fixed
- **PyInstaller build** — excluded `PIL` from `LuckyDBrowser.spec`: Pillow
  12.3's `Image.py` crashes Python 3.10.0's `dis` during modulegraph scanning
  (`IndexError: tuple index out of range`); the browser never imports PIL at
  runtime. `websockets` pinned as a hidden import.
- Harness-mode checkbox was dead code — `_start_agent` never routed to it.
- Harness worker emitted `None` on a `Signal(str)`, dropped the orchestrate
  result on the floor, and stopped via `terminate()` — replaced with a
  cooperative-cancel worker that renders results in chat.
- `default_provider()` always preferred `cline-usage` (registered even with no
  credentials), so keyless local providers could never be the default —
  restored the documented local-first order, Cline providers only when
  authed.
- Control API `close_tab` read a closure variable before assignment
  (would crash when closing the current tab).
- `main_window.py` duplicate `show_downloads` definition removed.
- `_body_gemini` / `_body_anthropic` now forward image parts
  (`inlineData` / base64 image blocks) — vision previously only worked
  on OpenAI-compatible endpoints; images were silently dropped.

### Changed
- Browser version bumped to 1.2.0; `browser_api_enabled` (default on),
  `browser_api_port`, `browser_api_token`, `harness_mode` (default on)
  settings added.

## [2.1.0] - 2026-07-22

### Added
- **MCP (Model Context Protocol) support** — connect to any MCP server via
  `mcp_config.json` (claude-desktop / goose / cline compatible). Discovered
  tools auto-register in the tool registry as `mcp__<server>__<tool>`.
- **Z.ai (GLM) provider** — `ZAI_API_KEY` / `glm-4.5` (OpenAI-compatible endpoint).
- **OpenRouter provider** — `OPENROUTER_API_KEY` with 200+ models.
- **AGENTS.md / project rules** — auto-loads `AGENTS.md`, `.clinerules`,
  `.goosehints`, `CLAUDE.md` from the workspace into the system prompt.
- **Session persistence** — every run is auto-saved to `data/sessions/`.
  Resume with `--continue`, `--resume <id>`, or `/sessions` + `/resume`.
- **Tool approval system** — interactive y/n/a prompts in the REPL, `--yes`
  to auto-approve (non-interactive / CI mode). Permission levels per tool.
- **Token & cost tracking** — `/cost` command and cost summary in goodbye.
- **New slash commands** — `/cost`, `/undo`, `/sessions`, `/resume`, `/mcp`,
  `/version`.
- **CLI flags** — `--yes/-y`, `--max-turns`, `--continue/-c`, `--resume`,
  `--provider`, `--version/-v`.
- `mcp_config.example.json` — example MCP server configuration.
- `core/session_store.py` — file-backed session persistence (save/load/list).
- `core/rules_loader.py` — multi-format project rules loader.
- `core/mcp_client.py` — MCP stdio transport + manager.
- `tools/mcp_tools.py` — MCP tool adapter + `MCPList` management tool.

### Fixed
- `switch_provider()` now rebuilds `llm_client` with new credentials (was
  only updating the router, so runtime provider switching was broken).
- Streaming now captures token usage (`include_usage`) for cost tracking.
- `conftest.py` mocks for new providers (zai, openrouter).

### Changed
- `MessageBuilder.build_system()` accepts `project_rules` parameter.
- Version bumped to 2.1.0.
- `test_tools.py` — file tools, bash tool, registry tests
- `agent.py` rewritten as backward-compatibility shim re-exporting `core.agent_loop.CodingAgent`
- `LLMResult` now has `get()` and `to_dict()` for dict-like interface compatibility
- `MemoryGraph.summarize()` implemented (was missing)
- `core/agent_loop.py` — fixed parameter names (`on_token`/`on_think`), added `_emit_event()`, added `try/except` around `chat_stream`

### Fixed
- SyntaxError: stray `]` in `logging_setup.py`
- `ProjectDetector().detect()` throwing `AttributeError` (missing `_detect_package_manager`)
- `toml` hard dependency in `config.py` — now falls back to JSON if `pyproject.toml` missing
- All Python files now parse cleanly (verified with `ast.parse` sweep)

### Security
- No real API keys or network calls in test suite (all mocked)
- Sensitive keys redacted in logs

---


## [2.0.0] - 2026-07-22

### Added
- Complete project infrastructure overhaul
- `pyproject.toml` with Ruff, Black, Mypy, pytest config
- `setup.py` for pip-installable package
- `requirements.txt` and `requirements-dev.txt` with pinned dependencies
- `Makefile` with 30+ commands (test, lint, format, security, docker, etc.)
- `.pre-commit-config.yaml` with 15+ automated checks
- `.editorconfig` for consistent editor settings
- `.github/workflows/ci.yml` — full CI/CD pipeline with 5 job stages
- `Dockerfile` — multi-stage build (builder → slim runtime)
- `docker-compose.yml` with optional Ollama and Redis services
- `logging_setup.py` — structured JSON logging with redaction and timing
- `CHANGELOG.md`, `CONTRIBUTING.md`, `SECURITY.md`, `CODE_OF_CONDUCT.md`
- `docs/` directory — MkDocs-based documentation site
- Test directory structure with conftest.py and async fixtures
- `.env.example` template with all providers documented
- `.dockerignore` for lean images

### Changed
- Enhanced `.gitignore` to cover all build artifacts and secrets
- Project version bumped from 1.3.6 → 2.0.0

### Fixed
- [List fixed issues]

### Security
- Added dependency scanning (Safety) to CI
- Bandit security scanning in CI pipeline
- Sensitive data redaction in logging
- Pre-commit hooks for detecting private keys

## [1.3.6] - 2026-07-XX

### Added
- Initial public release
- Multi-provider LLM support (DeepSeek, OpenAI, Anthropic, Google, Ollama)
- 20+ coding tools
- Memory graph with BM25 search and ONNX embeddings
- VS Code extension integration
- Web chat interface
- Project intelligence engine
