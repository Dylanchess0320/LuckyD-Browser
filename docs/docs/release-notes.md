# LuckyD Browser - Release Notes

## [11.3.5] - the to-10 overhaul: sandbox, signed updates, browser agent - 2026-12-31

**[`LuckyDBrowserSetup-11.3.5.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v11.3.5/LuckyDBrowserSetup-11.3.5.exe)** - Windows 10/11 x64, per-user install, no admin needed.
**[`LuckyDBrowser-Portable-11.3.5.zip`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v11.3.5/LuckyDBrowser-Portable-11.3.5.zip)** - unzip and run, for locked-down PCs.

OS-level sandbox isolation, detached Ed25519 update-signature verification (fail-closed), cross-platform keyring passwords, hardware-aware local-model recommendations, atomic edits with diffs, opt-in live evals, shadow-DOM/iframe-piercing browser agent with multi-tab actions and step timeline, encrypted sync bundles, VS Code extension upgrade. 5,377 tests passing, 87% measured coverage. Honest limits: Windows-first packaged installer, unsigned installer, no H.264/AAC or Chrome Web Store extensions.

## [11.3.4] - one-shot failures, blocklist hardening - 2026-12-23

**[`LuckyDBrowserSetup-11.3.4.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v11.3.4/LuckyDBrowserSetup-11.3.4.exe)** - Windows 10/11 x64, per-user install, no admin needed.
**[`LuckyDBrowser-Portable-11.3.4.zip`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v11.3.4/LuckyDBrowser-Portable-11.3.4.zip)** - unzip and run, for locked-down PCs.

One-shot and --json runs exit 1 on failures that return error text instead of raising; -p/--print is parsed, not sent to the model; command blocklist hardened (split/long rm flags, abbreviated PowerShell parameters, reversed del switches) with format false positives removed; Dependabot alerts cleared.

## [11.3.2] - print mode fixed - 2026-12-23

Print-mode fix: LuckyD Code -p/--print exits nonzero on agent error and prints unstreamed answers; hang protection preserved.

## [11.3.1] - tab-agent approval gates - 2026-12-23

**[`LuckyDBrowserSetup-11.3.1.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v11.3.1/LuckyDBrowserSetup-11.3.1.exe)** - Windows 10/11 x64, per-user install, no admin needed.
**[`LuckyDBrowser-Portable-11.3.1.zip`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v11.3.1/LuckyDBrowser-Portable-11.3.1.zip)** - unzip and run, for locked-down PCs.

Security patch: the built-in tab agent asks before clicking, typing, or navigating; page text is fenced as untrusted so a malicious page cannot steer it while you are logged in.

## [11.3.0] — review fixes + dependency security — 2026-12-16

**[`LuckyDBrowserSetup-11.3.0.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v11.3.0/LuckyDBrowserSetup-11.3.0.exe)** — Windows 10/11 x64 · per-user install · no admin needed.
**[`LuckyDBrowser-Portable-11.3.0.zip`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v11.3.0/LuckyDBrowser-Portable-11.3.0.zip)** — unzip and run, for locked-down PCs.

Review-fix release: loopback auth hardening, Reader Mode sanitizer, tool approval gates, native Anthropic transport, and dependency security updates (Dependabot alerts 32 to 0).

# LuckyD 11.3.0

- Origin-scoped loopback bearer auth replaces port-unscoped cookies; in-browser terminal uses an authenticated token route and WebSocket subprotocol; harness prompts reference a token file instead of embedding the token.
- Reader Mode HTML is sanitized (active content and dangerous URLs stripped) with single-pass template substitution.
- BashTool absolute Windows paths are allowlisted correctly without bypass-coaching messages; ProcessTool now requires approval and shares the allowlist gate.
- LLMClient gains a native Anthropic /v1/messages transport with streaming and fallback.
- main.py --json reads the prompt from stdin and flushes JSON events; VS Code extension parsing updated.
- pyproject.toml runtime dependencies mirror requirements.txt; coding-eval baseline is labeled as a deterministic scripted smoke test.
- UI dependencies patched (vite, tar, cross-spawn, glob, minimatch, semver): GitHub Dependabot alerts went from 32 open to 0.

**Platform:** Windows only. This release does not include an auto-updater.


## [11.2.4] — 64 gated improvement cycles — 2026-12-16

**[`LuckyDBrowserSetup-11.2.4.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v11.2.4/LuckyDBrowserSetup-11.2.4.exe)** — Windows 10/11 x64 · per-user install · no admin needed.
**[`LuckyDBrowser-Portable-11.2.4.zip`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v11.2.4/LuckyDBrowser-Portable-11.2.4.zip)** — unzip and run, for locked-down PCs.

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

On top of everything from 11.2.3 below.

## [11.2.3] — Long sessions fixed — 2026-12-11

**[`LuckyDBrowserSetup-11.2.3.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v11.2.3/LuckyDBrowserSetup-11.2.3.exe)** — Windows 10/11 x64 · per-user install · no admin needed.
**[`LuckyDBrowser-Portable-11.2.3.zip`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v11.2.3/LuckyDBrowser-Portable-11.2.3.zip)** — unzip and run, for locked-down PCs.

- **/clear now resets the tool-result session cap** - tool results are budgeted by a process-global handler with a cumulative 100,000-char session cap. Once that cap tripped, every later tool result was trimmed to 0 chars for the life of the process, so the agent kept working without ever seeing tool output. `CodingAgent.reset()` now resets the backpressure counter with the conversation, so `/clear` (or any reset) truly starts fresh in the same process.


- **Scripted (-p) runs terminate; interactive sessions are safe** - the streamed-response cleanup now force-exits only in `-p`/`--print` mode, where a hung process previously burned the full harness timeout on every run. Interactive sessions can no longer be killed after a streamed turn.


- **Verification** - full pytest suite: 4,884 passed, 30 skipped (coverage 91.97%); ruff format/check and mypy clean. The print-mode exit gate is regression-tested against pytest's own `-p` plugin flag, which it previously mistook for print mode and silently truncated the suite at ~48% with a success exit code.

On top of everything from 11.2.2 below.

## [11.2.2] — Smoother YouTube, no more seek freezes — 2026-12-10

**[`LuckyDBrowserSetup-11.2.2.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v11.2.2/LuckyDBrowserSetup-11.2.2.exe)** — Windows 10/11 x64 · per-user install · no admin needed.
**[`LuckyDBrowser-Portable-11.2.2.zip`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v11.2.2/LuckyDBrowser-Portable-11.2.2.zip)** — unzip and run, for locked-down PCs.

- **Balanced video decoding is the new default** - Settings → Video decoding now offers Balanced (recommended), Software, and Hardware. Balanced keeps hardware decode and GPU compositing/rasterization on with the sRGB color pin; the old software default also disabled GPU compositing, which measured ~29% extra CPU during 1080p60 playback for no color benefit. Software mode is still one click away for drivers whose hardware video path corrupts colors. Existing `hw_video_decode` settings migrate automatically (hardware opt-in → Balanced, software choice stays Software).
- **VP9 instead of software AV1 on GPUs without AV1 hardware** - new built-in "YouTube AV1 Block (prefer VP9)" userscript hides AV1 support so YouTube serves VP9, which GPUs like AMD Vega decode in hardware instead of falling back to software dav1d. It self-reverts on hardware that does accelerate AV1, and can be toggled in Extensions (userscripts).
- **Ad-block script no longer fights seeks or hitches playback** - it never acts while a seek is in progress, inspects only added DOM nodes instead of re-scanning the whole document on every mutation batch, passes unchanged player responses through untouched, and identity-guards its periodic scrub so it stops walking megabyte-scale page objects every 1.5 seconds.


- **Seek-stall rescue** - on this engine, skipping to an unbuffered position intermittently stalls (spinner for ~19 seconds, then "Something went wrong"). If a seek is still dead after 6 seconds, the YouTube ad-block script now reloads the watch page at that timestamp — initial loads take the reliable path — one-shot per target so it cannot loop.


- **Stable dock width** - the AI sidebar is a dock widget and took its width from its contents: it jumped from 293px to 368px at launch and drifted again as models loaded or agent buttons appeared, visibly stretching the page while the assistant processed. It now has a constant minimum width, fixed combo-box minimums, and a settled 360px allocation after first show. Dragging it wider still works.


- **Verification** - full pytest suite: 4,884 passed, 30 skipped; ruff format/check and mypy clean on changed files. Live engine checks: 1080p60 YouTube CPU during playback dropped from 55.0s to 20.3s of process time with zero dropped frames, hardware-decode colors match the software path on the dev machine's AMD driver, the seek-stall rescue lands playback on the skipped-to timestamp, and the sidebar width stays constant through navigation and simulated agent processing.

On top of everything from 11.2.1 below.

## [11.2.1] — 11.2.1 - coverage restored to 92% — 2026-12-10

**[`LuckyDBrowserSetup-11.2.1.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v11.2.1/LuckyDBrowserSetup-11.2.1.exe)** — Windows 10/11 x64 · per-user install · no admin needed.
**[`LuckyDBrowser-Portable-11.2.1.zip`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v11.2.1/LuckyDBrowser-Portable-11.2.1.zip)** — unzip and run, for locked-down PCs.

- **781 new tests close the biggest gaps** - control_server, browser_tools, ai_bridge, slash_commands, verify_loop, plugins, translate_bridge, pip_bridge, first_run_setup, harness_bridge, agent_loop, minimax_cli, and openrouter_catalog now sit at 99-100% in the combined run. Combined CI-style coverage: 86.25% -> 92.03% with 4,881 tests passing.
- **Verify loop autofix actually iterates** - the lint leg assigned the post-fix snapshot before its break check, so the second autofix cycle could never run; fixed and pinned with a two-cycle regression test.
- **Plugin path traversal closed** - plugin names containing separators or `../` could escape the plugins directory and reach remove/enable/disable unchecked; names are now validated to a single path component inside the plugins root.
- **Control server correctness fixes** - the press action always failed (`str.format` on JS with literal braces and a `__KEY__` token; now substituted by replace), bare `::1` Host headers were rejected, `/notes/page` and `/runs/page` joined the friendly-unauthorized nav set, `POST /chat/task` now maps error states to HTTP 400 like its sibling routes, and `/passwords/add` rejects whitespace-only passwords.
- **Browser tools fail honestly** - emulate/headless state rolls back when the restart fails, intercepts are recorded only after their route is live (and cleared only after a successful restart), console `limit=0` explicitly returns none, and non-dict JSON from the Control API is reported as a protocol error instead of a fake network failure. The pip bridge likewise degrades on non-dict JSON, bridge installs publish their singleton only after registration succeeds, the first-run launcher honors its never-raises contract, and harness stop survives a failing process wait.


- **MiniMax Media (mmx) removed** - the mesh-mmx terminal pane was dead on arrival (bare `mmx` exits after printing help) and no MiniMax credentials are configured by default (`mmx auth login` is an interactive OAuth flow), so the broken shell and its `mmx` passthrough tool are gone. MiniMax Code (`mcode`) stays.
- **Verification** - full pytest suite: 4,881 passed, 30 skipped, 0 failed; coverage 92.03%; ruff format/check, mypy, and bandit clean; browser selftest 135/135; coding eval 14/14.

On top of everything from 11.2.0 below.

## [11.2.0] — 11.2 - backend self-repair after upgrades — 2026-12-10

**[`LuckyDBrowserSetup-11.2.0.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v11.2.0/LuckyDBrowserSetup-11.2.0.exe)** — Windows 10/11 x64 · per-user install · no admin needed.
**[`LuckyDBrowser-Portable-11.2.0.zip`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v11.2.0/LuckyDBrowser-Portable-11.2.0.zip)** — unzip and run, for locked-down PCs.

- **Stale coding-agent backends replace themselves** - when a previous version's backend is still holding `http://127.0.0.1:8000`, the browser now stops it gracefully via the authenticated `/api/shutdown` route, falling back to terminating the verified harness PID (command line checked, never a blind kill), then starts the matching backend. The old "Close the old LuckyD Browser/harness process (or reboot) and retry" dead end is gone.
- **HQ token read from the install root** - the harness bridge now looks for `.luckyd-code/hq_token` at the install root first, where the current backend writes it (its project dir since the `_internal` layout fix). A lingering legacy `_internal` token no longer shadows it and causes 401s on every agent call after an upgrade.
- **Installer stops orphaned Python harnesses** - upgrades now also stop `python.exe`/`pythonw.exe` processes running `luckyd-harness.py` or `web_server.py` (command-line filtered — never all of Python), plus the same cleanup on uninstall, so a force-killed browser can no longer leave a locked, stale backend behind.
- **Sidebar and supervisor respect stale state** - the AI sidebar harness worker falls through to backend start/replace instead of adopting a mismatched backend, and `ensure_started` no longer skips startup when the responding backend is up-but-stale.


- **Verification** - full pytest suite: 4,106 passed, 30 skipped, 0 failed; coverage 86%; ruff format/check and mypy clean; browser selftest 135/135; coding eval 14/14.

On top of everything from 11.1.0 below.

## [11.1.0] — 11.1 - approvals, trust, and paste fixes — 2026-12-09

**[`LuckyDBrowserSetup-11.1.0.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v11.1.0/LuckyDBrowserSetup-11.1.0.exe)** — Windows 10/11 x64 · per-user install · no admin needed.
**[`LuckyDBrowser-Portable-11.1.0.zip`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v11.1.0/LuckyDBrowser-Portable-11.1.0.zip)** — unzip and run, for locked-down PCs.

The correctness release: approvals that stick, a trust policy that applies live, and no more double-pasted terminal text.

- **Console "always allow" actually sticks** - the approval prompt's `a` answer searched the hook registry for `set_permission` on bound-method entries (never matched), so it re-prompted on every call despite printing "auto-approved". `main.py` now unwraps `__self__`, and `ApprovalHook` itself honors `reason="always allow"` (session memory + permission table).
- **Terminal paste no longer doubles** - `Ctrl+Shift+V`/`Shift+Insert` now `preventDefault()` so Chromium's native paste doesn't fire alongside `term.paste()`; key-repeat while held is ignored. The terminal Provider dropdown (which AI the Agent terminal runs on, shared with the sidebar) is now labeled, and the AI Assistant Ask/Agent input placeholder is blank so nothing overflows the narrow sidebar.
- **Trust policy changes apply live** - `TrustPolicy` re-reads `policy.json` when another process changes it, so dashboard mode changes reach running CLIs without a restart.
- **Frozen builds prefer `_internal` backend exes** - terminal/harness resolution and the installer's upgrade cleanup prevent stale root exes from shadowing shipped 11.0+ backends; frozen `PROJECT_DIR` resolves to the install root so sessions survive upgrades in `<root>/data`.
- **Approval prompt fits the terminal** - width-aware rendering in `core/approval_box.py`; fuzzy model scoring extracted to `core/fuzzy_match.py`.
- **Release signing now verifies** - `sign_binaries.ps1` runs `signtool verify` after every signature; Help → About shows the probed H.264/AAC state.
- **Verification** - full pytest suite: 4,096 passed, 30 skipped, zero failed; browser selftest: 135/135 live checks; deterministic coding eval: 14/14 (baseline in `docs/coding_eval_baseline.json`); mypy and ruff clean.

On top of everything from 11.0.0 below.

## [11.0.0] — Browser security, hardened — 2026-12-07

**[`LuckyDBrowserSetup-11.0.0.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v11.0.0/LuckyDBrowserSetup-11.0.0.exe)** — Windows 10/11 x64 · per-user install · no admin needed.
**[`LuckyDBrowser-Portable-11.0.0.zip`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v11.0.0/LuckyDBrowser-Portable-11.0.0.zip)** — unzip and run, for locked-down PCs.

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

On top of everything from 10.9.9 below.

## [10.9.9] - LuckyD Code depth release - 2026-12-07

**[`LuckyDBrowserSetup-10.9.9.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.9.9/LuckyDBrowserSetup-10.9.9.exe)** - Windows 10/11 x64 - per-user install - no admin needed.
**[`LuckyDBrowser-Portable-10.9.9.zip`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.9.9/LuckyDBrowser-Portable-10.9.9.zip)** - unzip and run, for locked-down PCs.

- **Full stdio LSP server** - hover, definition, incremental edits, live diagnostics.
- **Plan mode + AGENTS.md (`/init`)** - project rules scaffolded and enforced; writes blocked until approved.
- **Built-in verify loop** - ruff/tests/typecheck auto-fix plus an opt-in independent reviewer.
- **Live session meter** - tokens, context %, and $ per turn on the CLI and `/api/cost`.
- **Reachable checkpoints** - `/undo <id>`, `/checkpoints`, `/checkpoint diff`.
- **Worktree subagents, detached runs, OS sandbox, translate, PiP, notes, EasyList ad blocking, password manager** - from the stability and essentials rounds.
- **Version unification** - every runtime surface reports 10.9.9.
- Full suite: **4,005 passed, 30 skipped, 0 failed** at release time.

## [10.9.8] - OpenCode Go provider - 2026-12-07

**[`LuckyDBrowserSetup-10.9.8.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.9.8/LuckyDBrowserSetup-10.9.8.exe)** - Windows 10/11 x64 - per-user install - no admin needed.
**[`LuckyDBrowser-Portable-10.9.8.zip`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.9.8/LuckyDBrowser-Portable-10.9.8.zip)** - unzip and run, for locked-down PCs.

- **OpenCode Go (`opencode-go`)** - the $10/mo OpenCode subscription gateway is now a first-class provider in the AI assistant, LuckyD Code (`/model opencode-go <model>`), and Deep Research (`DRS_PROVIDER=opencode-go`). Shares `OPENCODE_API_KEY` with Zen, separate gateway and curated coding catalog, required stable `x-opencode-session` header sent automatically; a key without an active Go plan is reported as exactly that.
- **Hermetic test suite on dev machines** - the suite no longer reads the developer's real saved keys or home-dir free-detection cache, so actively-running installs can no longer flip provider-rotation results.
- **Version unification** - every runtime surface reports 10.9.8.
- Full suite: **3,611 passed, 29 skipped, 0 failed** at release time.

## [10.9.7] - Search-result crash fix, version unification - 2026-12-04

**[`LuckyDBrowserSetup-10.9.7.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.9.7/LuckyDBrowserSetup-10.9.7.exe)** - Windows 10/11 x64 - per-user install - no admin needed.
**[`LuckyDBrowser-Portable-10.9.7.zip`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.9.7/LuckyDBrowser-Portable-10.9.7.zip)** - unzip and run, for locked-down PCs.

- **Search-result crash fixed** - the ad/tracker interceptor no longer cancels top-level navigation requests. Cancelling a main-frame request in a redirect chain (typical for sponsored search results) could trip a fatal Qt WebEngine check (`0x80000003`) and terminate the browser process. Subresources are still filtered normally.
- **Version unification** - browser, installer, HUD, LuckyD Code REPL, ACP server, web harness, package metadata, and docs all report 10.9.7.
- **Test and docs hygiene** - version-consistency docs now match the installer this build produces, and the browser-use availability test is hermetic.

Includes everything from 10.9.6 below.

## [10.9.6] - Crash recovery, HTTPS fallback, YouTube fix - 2026-11-30

**[`LuckyDBrowserSetup-10.9.6.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.9.6/LuckyDBrowserSetup-10.9.6.exe)** - Windows 10/11 x64 - per-user install - no admin needed.

- **Repeated page crashes** - a native overlay with a Reload button replaces the retry loop after a URL crashes repeatedly within 60 seconds.
- **HTTPS-Only fallback** - one-time fallback to HTTP when an upgraded navigation fails.
- **YouTube playback** - removed over-broad ad-block rules that broke the player, captions, and video playback; real ad blocking is kept.
- **Consent pages** - Google and YouTube consent pages are no longer blocked.

## [10.9.4] - Sidebar fullscreen fix, version unification - 2026-11-26

**[`LuckyDBrowserSetup-10.9.4.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.9.4/LuckyDBrowserSetup-10.9.4.exe)** - Windows 10/11 x64 - per-user install - no admin needed.

- **Sidebar fullscreen glitch/crash fixed** - searching with the AI sidebar open no longer crashes when a page requests fullscreen. The sidebar is hidden first and the layout settles before `showFullScreen()`, and dock restore is deferred so it never re-shows in the same turn as `showNormal()/showMaximized()`.
- **Version unification** - browser, installer, UI labels, and docs all report 10.9.4.

## [10.9.3] - Hardening: approvals, retries, terminal isolation - 2026-11-25

**[`LuckyDBrowserSetup-10.9.3.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.9.3/LuckyDBrowserSetup-10.9.3.exe)** - Windows 10/11 x64 - per-user install - no admin needed.
**[`LuckyDBrowser-Portable-10.9.3.zip`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.9.3/LuckyDBrowser-Portable-10.9.3.zip)** - unzip and run, for locked-down PCs.

- **Approval gates fixed at every entry point** - the CLI, HQ web server, and ACP server each register one configured `ApprovalHook`. The agent no longer installs a duplicate bare hook that parked Write/Bash/Edit for 300s.
- **Edit requires approval** - `Edit` now matches `Write` and `Bash`, so the edit path can't bypass the write gate.
- **ACP deny-by-default** - ACP sessions have no interactive approval channel, so approval-requiring tools are denied with an actionable message. Opt in with `LUCKYD_ACP_AUTO_APPROVE=1` or allow the scope in the Trust policy.
- **Retry policy unified** - `_with_retry`, `LLMClient`, and `CodingAgent` all use 2 retries (3 attempts) with a 120s cap.
- **Stuck-loop circuit breaker** - four consecutive all-failed tool turns stop the run.
- **Long autonomous runs** - `CODING_AGENT_MAX_TURNS` defaults to 10000; the one-shot cost preview estimates a typical 30-turn task instead of a 10,000-turn price.
- **Terminal identity isolation** - PTY spawn strips inherited `LUCKYD_AGENT_*` and `LUCKYD_HUB_URL`, so plain shells never look like agent sessions.
- **Hermetic tests** - local settings, Cline sessions, Ollama, and jedi no longer change test results.
- **Version unification** - browser, installer, UI labels, package metadata, and docs all report 10.9.3.

On top of everything from 10.9.2 below.

## [10.9.2] - Paste API keys without editing .env - 2026-11-24

**[`LuckyDBrowserSetup-10.9.2.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.9.2/LuckyDBrowserSetup-10.9.2.exe)** — Windows 10/11 x64 · per-user install · no admin needed.
**[`LuckyDBrowser-Portable-10.9.2.zip`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.9.2/LuckyDBrowser-Portable-10.9.2.zip)** — unzip and run, for locked-down PCs.

- **`/key` in LuckyD Code** — `/key openrouter` asks for the key with hidden input, checks it against the provider, and saves it to the shared per-user `.env` (`%LOCALAPPDATA%/LuckyDBrowser/.env`). `/keys` lists saved providers (masked); `/key <provider> <key>` works inline for scripts.
- **`/key` in the browser AI Assistant** — type `/key` in the chat input, or use Actions → 🔑 Add API key…, to paste a key without leaving the browser. The provider picker refreshes immediately — no restart.
- **One key store for both apps** — LuckyD Code and the browser read the same file, so a key pasted in either surface connects both. Existing keys keep working.
- **`GET /keys` and `POST /keys`** on the local Browser Control API for scripted setup.

### Reliability

- Fixed the CI quality gate (ruff format, unused `noqa`, mypy) so the full pipeline runs again.
- Corrected the OpenRouter catalog cache typing; no behavior change.

On top of everything from 10.9.1 below.

## [10.9.0] - Local-first Chat - 2026-11-17

**[`LuckyDBrowserSetup-10.9.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.9/LuckyDBrowserSetup-10.9.exe)** - Windows 10/11 x64 · per-user install · no admin needed.
**[`LuckyDBrowser-Portable-10.9.zip`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.9/LuckyDBrowser-Portable-10.9.zip)** - unzip and run, for locked-down PCs.

- LuckyD Chat is local-first now: the provider pick and shared handoff note open immediately, and the Hub chat or Claw task panels only appear once that service has both an address and a token in Settings → Connections.
- No personal LAN or Tailscale addresses ship with the app: the baked-in `100.96.167.54` defaults and matching Settings placeholders are gone.
- The stale Puck bridge row is removed from the Chat status line; the status block lists only services that are actually connected.
- A configured service that is offline shows one plain line with the route to the fix, and unconfigured stays quiet instead of nagging.

## [10.8.9] — Agent setup + stability fixes — 2026-11-11

**[`LuckyDBrowserSetup-10.8.9.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.8.9/LuckyDBrowserSetup-10.8.9.exe)** — Windows 10/11 x64 · per-user install · no admin needed.
**[`LuckyDBrowser-Portable-10.8.9.zip`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.8.9/LuckyDBrowser-Portable-10.8.9.zip)** — unzip and run, for locked-down PCs.

- Agent setup is now part of the installer: optional Local AI and Agent Mesh tasks, Start Menu shortcuts for Agent Setup and Setup Guide, and the complete setup guide bundled with the app.
- One-command bootstrap installs or repairs Node.js, Git, GitHub CLI, Python 3.12, Ollama, and the supported agent CLIs; the Python user Scripts path is added to PATH so `hermes` and `aider` work in a fresh terminal.
- GitHub Copilot CLI and Google Antigravity CLI are wired in through winget.
- Fixed the real crashes on legacy-encoding sites (ISO-8859-2, Windows-1251, hvg.hu) by pinning the web engine to PySide6 6.11.3 (Chromium 140.0.7339.264).
- Fixed the stretched, forced-fullscreen window after element fullscreen or an AI-sidebar transition: window geometry and chrome visibility are snapshotted and restored, with ownership tracking for nested fullscreen, F11, and tab close.
- The crash restore overlay is deferred until a page settles, ignores intentional terminations, and no longer starts retry loops.

## [10.8.8] — Model refresh — 2026-11-10

**[`LuckyDBrowserSetup-10.8.8.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.8.8/LuckyDBrowserSetup-10.8.8.exe)** — Windows 10/11 x64 · per-user install · no admin needed.
**[`LuckyDBrowser-Portable-10.8.8.zip`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.8.8/LuckyDBrowser-Portable-10.8.8.zip)** — unzip and run, for locked-down PCs.

- LuckyD models are now the default: the Browser assistant and LuckyD Code start on Ollama `luckyd:8b`; OpenCode stays a one-tap switchable option, with automatic fallback to OpenCode's free DeepSeek V4.1 when the PC / Ollama is off.
- Dead Cline usage is never offered as the current or default provider any more — when Cline credits are exhausted, Auto routes to `luckyd:8b` instead; Cline stays selectable when it is usable.
- Live free-model detection: the Browser re-probes the free gateways (OpenRouter `:free`, Cline gateway, OpenCode Zen, the local OpenCode roster, RankLLMs benchmarks) and refreshes its cached free list at most daily — dead or capped ids drop out, new free ids appear, so the free pick never goes stale.
- Pareto catalogs rebuilt from live LMArena + Artificial Analysis scores: best overall, best bang-for-buck, cheapest — with $/1M prices shown in the picker. New picks include Muse Ember 1.0 and DeepSeek V4.1 Flash.
- Auto is now free-only; paid models stay in the catalog with their prices shown.

- Fixed a mypy type error in the new live free-detection module (benchmark indices could be missing).

On top of everything from 10.8.7 below.

## [10.8.7] — Hub unification — 2026-11-10

**[`LuckyDBrowserSetup-10.8.7.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.8.7/LuckyDBrowserSetup-10.8.7.exe)** — Windows 10/11 x64 · per-user install · no admin needed.
**[`LuckyDBrowser-Portable-10.8.7.zip`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.8.7/LuckyDBrowser-Portable-10.8.7.zip)** — unzip and run, for locked-down PCs.

- One Hub status surface: Browser, Hub, Claw and puck reachability on `/chat/state`.
- One-tap provider switching on the Chat page and in the terminal, sharing the same `ai_provider` pick; fresh Agent PTYs boot on the picked provider.
- Shared handoff note: a note written in Browser Chat shows in LuckyD Code and vice versa (`/chat/handoff`).
- Growth watch arrives as a dismissible proactive card on Chat; a no-change day stays silent.
- Retired tools removed: HQ, Workflows, Deep Researcher, Deck Studio.
- Eval set run for the first time (4/16) with a team-brain doc (`docs/TEAM_BRAIN.md`).

- Security Scan green: filelock CVEs fixed (scan now runs on Python 3.11).
- Dependabot: langgraph 1.2.14, vite 6.4.5, undici 6.29.1, fast-uri 3.1.9.
- Fixes: pytest 9.2 `QUrl` monkeypatch failure and a mypy `getattr` type-inference error in the terminal bridge.

On top of everything from 10.8.6 below.

## [10.8.6] — Agent mode: stable while it works — 2026-10-25

**[`LuckyDBrowserSetup-10.8.6.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.8.6/LuckyDBrowserSetup-10.8.6.exe)** — Windows 10/11 x64 · per-user install · no admin needed.

- **Switching tabs mid-task no longer glitches the screen**: in AI Assistant Agent mode the agent used to follow whichever tab was visible — switch tabs while it was working and the new tab would scroll itself and flash highlight badges under your cursor. The agent now stays locked to the tab it started on for the whole run; if you close its tab mid-run, the run ends quietly instead of hijacking another tab. Undo still lands on the tab where the action happened.
- **The memory saver leaves the working tab alone**: the tab the agent is driving can no longer be frozen (which stalled its steps) or discarded (which left a blank frame on switch-back) mid-run.
- **Known limitation**: Twitch video and some game audio (e.g., Poki) still don't work — the web engine ships without the H.264/AAC decoders those sites use. That's a separate engine project; use another browser for Twitch and affected games meanwhile.

## [10.8.5] — Settings fixed + AI library security update — 2026-10-23

**[`LuckyDBrowserSetup-10.8.5.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.8.5/LuckyDBrowserSetup-10.8.5.exe)** — Windows 10/11 x64 · per-user install · no admin needed.

- **Settings screen fixed**: with "show retired tools" turned off, the Connections settings page was painted over the Settings dialog and hid the Privacy, Appearance, and Updates tabs. All five Settings tabs — General, Privacy, Appearance, Connections, Updates — now show the same in both switch states.
- **Security update**: litellm (the library the AI features use to reach model providers) is updated 1.83.14 → 1.88.6, closing four Dependabot alerts including a critical authentication-bypass fix.
- **Known limitation**: Twitch video and some game audio (e.g., Poki) still don't work — the web engine ships without the H.264/AAC decoders those sites use. That's a separate engine project; use another browser for Twitch and affected games meanwhile.

## [10.8.4] — Gmail sign-in, fixed — 2026-10-23

**[`LuckyDBrowserSetup-10.8.4.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.8.4/LuckyDBrowserSetup-10.8.4.exe)** — Windows 10/11 x64 · per-user install · no admin needed.

- **Gmail sign-in works again**: Google was rejecting sign-ins with "this browser or app may not be secure" because the browser presented contradictory identities — a stale Chrome 126 user-agent (a swallowed version-read error) on a Chromium 140 engine, plus sign-in headers rewritten to a different version with a fabricated client-hints brand. The user-agent is now built from the real engine version, sign-in requests are never rewritten, and regression tests pin the behavior.
- **Known limitation**: Twitch video and some game audio (e.g., Poki) still don't work — the web engine ships without the H.264/AAC decoders those sites use. That's a separate engine project; use another browser for Twitch and affected games meanwhile.

## [10.8.3] — The cleanup pass — 2026-10-23

**[`LuckyDBrowserSetup-10.8.3.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.8.3/LuckyDBrowserSetup-10.8.3.exe)** — Windows 10/11 x64 · per-user install · no admin needed.

- **Ctrl+K palette rebuilt**: a real centered card in theme colors; every row labeled by kind with shortcut hints; grouped results with a sane cap; Esc, Enter, and click-away all fixed.
- **Model pickers list only working models**: the terminal's Ollama group is now your luckyd models (4b / 8b / latest); the free cloud list in the terminal and the AI sidebar was pruned to six models verified live against the gateway; the sidebar's default is now MiniMax M2.5.
- **Status bar, slimmed down**: the hovered link's address stays, domain emphasized, page loads shown as a thin top-edge line; the permissions button and zoom pill are gone (Site Permissions still in Tools / Ctrl+K / right-click).
- **LuckyD Chat retired for now**: homepage tile, menu entry, and Connections tab hidden behind the retired-tools switch; all code and your saved connection settings preserved — fully restorable.
- **GitHub page showcase**: the README rewritten, the repo cleaned up, and the Discord invite (discord.gg/CmvErK8bkM) back on the page and in the FAQ.

## [10.8.2] — Agent mode fixed — 2026-10-22

**[`LuckyDBrowserSetup-10.8.2.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.8.2/LuckyDBrowserSetup-10.8.2.exe)** — Windows 10/11 x64 · per-user install · no admin needed.

- **Agent mode works with Cline again**: agent runs ignored the provider/model picked in the browser and silently used a default model — the coding-agent backend now reads your saved settings from the location the installed app actually writes, so Agent mode runs the same working provider + model as Ask mode.
- **No more empty replies**: when a gateway reports an error inside a streaming response instead of an answer, the failure now surfaces as a real error and the agent rotates to the next model automatically. Partial answers are never discarded.

## [10.8.1] — The polish pass + LuckyD Chat built in — 2026-10-22

**[`LuckyDBrowserSetup-10.8.1.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.8.1/LuckyDBrowserSetup-10.8.1.exe)** — Windows 10/11 x64 · per-user install · no admin needed.

- **LuckyD Chat built into the browser**: Hub chat + Claw tasks (submit, watch, read receipts, cancel) in one surface; tokens entered once in Settings → Connections.
- **AI Assistant finished**: Ask ⇄ Agent toggle by the input, Enter sends in the active mode, status/attribution inside the transcript, and agent runs always end with their findings — no silent runs.
- **Animated homepage themes**: Aurora Glow, Particle Drift, Gentle Parallax — cursor-reactive, theme-true, with an Off switch in Settings → Appearance.
- **Multi Agent Terminal** (formerly Agent Mesh): readable panes, per-pane scrolling, focus mode; `/mesh` still works.
- **Shortcuts dialog rebuilt** (capped, scrollable, theme-true on Arctic Light); **logo truly transparent**; homepage tips removed; tiles uniform; blank strip closed; + button beside the last tab; dropdown arrows gone.

## [10.8.0] — The big cleanup: rebuilt UI + AI Assistant — 2026-10-22

**[`LuckyDBrowserSetup-10.8.0.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.8.0/LuckyDBrowserSetup-10.8.0.exe)** — Windows 10/11 x64 · per-user install · no admin needed.

- **Tabs on top**, and File/History/Bookmarks/View/Tools/Help in **one ☰ menu button**; the menu-bar row and update arrow are gone.
- **AI Assistant rebuilt**: one input bar; coding agent, page context, and vision always on; every agent run ends with a **findings summary**.
- **Retired tools hidden** (HQ, Workflows, Deep Researcher, Deck Studio) behind one Settings switch — code kept, recoverable.
- **Google removed as a web/search provider** everywhere; DuckDuckGo default (Gmail/Calendar/Gemini untouched).
- **Gmail sign-in fixed** (consistent Chrome identity on Google sign-in pages); **Focus Mode** toggles both ways.
- Homepage decluttered (no clock, no status pills, 35% lighter), transparent logo, customizable browser name, resizable Settings, Arctic Light contrast fixes.

## [10.7.7] — LiteLLM model router & terminal crash guards — 2026-10-21

**[`LuckyDBrowserSetup-10.7.7.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.7.7/LuckyDBrowserSetup-10.7.7.exe)** — Windows 10/11 x64 · per-user install · no admin needed


- **Added** — a **LiteLLM model router** for the AI bridge: one config-driven fallback chain (free tier models → cheap models → local Ollama) with per-provider health tracking and automatic cooldowns. Tier order and model lists are settings, not code; free-first remains the default, and without the optional LiteLLM install the bridge behaves exactly as before.
- **Fixed** — terminal/agent-mesh **crash guards**: a session cap (6) and an output flood throttle (512KB/s, 256KB burst) keep a runaway agent session from freezing the browser.


## [10.7.6] — MiniMax Media, Agent 2, Ask Lucky & free-model apps — 2026-10-20

**[`LuckyDBrowserSetup-10.7.6.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.7.6/LuckyDBrowserSetup-10.7.6.exe)** — Windows 10/11 x64 · per-user install · no admin needed


- **Fixed** — MiniMax Media (`mmx`) is found in the Agent Mesh even with a stale PATH (npm global probe; install hint corrected to `npm i -g mmx-cli`); Agent 2 boots in the terminal everywhere (falls back to the Agent 1 CLI as `--agent 2`); the homepage **Ask Lucky** button answers general questions instead of reading the homepage back at you; LuckyD HQ never returns a bare "(no reply)" — an empty model reply names the cause and the fix.
- **Added** — Workflows: **Generate with AI**. Describe an automation in plain English and your best free AI model turns it into a saved workflow that replays, self-heals drifted element targets, and runs on a schedule (`POST /workflow/generate`).
- **Simplified** — Deep Researcher, Workflows, and Deck Studio all run on the best free models with no configuration: verified $0 defaults (`openrouter/free` meta-router for research, a single Cline → Gemini → OpenRouter `:free` cascade for Deck Studio).


# LuckyD Browser — Release Notes

## [10.9.5] — Sidebar Task Review & API Key Setup — 2026-11-26

**[`LuckyDBrowserSetup-10.9.5.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.9.5/LuckyDBrowserSetup-10.9.5.exe)** — Windows 10/11 x64 · per-user install · no admin needed.
**[`LuckyDBrowser-Portable-10.9.5.zip`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.9.5/LuckyDBrowser-Portable-10.9.5.zip)** — unzip and run, for locked-down PCs.

﻿- **AI Sidebar Task Review**: Added pre-execution review confirmation when running autonomous browser agents, prompting users to inspect plans before driving open tabs.
- **Interactive `/apikey` Command**: Securely paste, save, and activate provider API keys with masked input prompt, provider aliases, and atomic `.env` management.
- **Unified 10.9.5 Runtime**: Full version unification across LuckyD Browser, LuckyD Code REPL, and Multi-Agent Terminal backend.

On top of everything from 10.9.4 below.

## [10.7.8] — Polished UI + reliable HQ — 2026-10-21

**[`LuckyDBrowserSetup-10.7.8.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.7.8/LuckyDBrowserSetup-10.7.8.exe)** — Windows 10/11 x64 · per-user install · no admin needed.

- **Theme-matched native header**: the Windows title bar now follows the app's dark/light palette (DWM dark mode + caption/text/border colors), including after live theme changes.
- **Visible tab close buttons**: every tab shows a dedicated close button that is always readable, with danger-red hover styling instead of a hidden/white default glyph.
- **LuckyD HQ startup and stale backends**: `/health` now reports the harness version, PID, and start time. The browser rejects a harness left behind by an older version with an actionable message instead of silently talking to it, re-seeds the HQ auth cookie after first boot, and stops only the harness it spawned when the app quits.
- **Empty HQ replies at the turn limit**: the agent loop now names the provider/model and the turn-limit cause instead of returning an empty final answer.
- **Deep Researcher cancellation**: cancel requests are honored at every stage boundary, and a new run starts after a short grace period instead of blocking for 10+ seconds. Completed runs opened from history now load their saved report even when no run is active.
- **Deep Researcher provider calls**: Gemini and Anthropic/MiniMax use their native APIs, DDG redirect links are resolved to real URLs, and failed fetches expire from the cache after one hour instead of poisoning results for the full TTL.
- **Dead model ids**: removed `deepseek/deepseek-v4-flash` and `cline-free/longcat-2.0` from the Cline usage catalog (both return a real 403 on that gateway), refreshed the stale paid fallback catalog, and changed the OpenRouter default to `openrouter/free`.
- **Agent terminal CLI selection**: a packaged browser now always launches the `luckyd-cli.exe` shipped with its own build instead of an older one left on the Desktop; source checkouts prefer the current `main.py` over stale repo-root executables.

- **Google web search removed**: Google is no longer a search provider. Saved Google preferences migrate to DuckDuckGo automatically; the web view's sorry-page guidance now lists DuckDuckGo, Bing, Startpage, and Brave.

- Google from the built-in web search provider list (Gemini AI models remain supported).

On top of everything from 10.7.7 below.

## [10.7.4] — Agent Mesh Doctor, reversible tab undo & one-click Ollama — 2026-10-19

**[`LuckyDBrowserSetup-10.7.4.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.7.4/LuckyDBrowserSetup-10.7.4.exe)** — Windows 10/11 x64 · per-user install · no admin needed.

- **Agent Mesh Doctor & tier badges** — `lucky-code mesh --doctor` inspects all 19 mesh agents, local/cloud providers, and Jules quota readiness (`--json` for scripts, `--recommend "<task>"` for auto-routing), with `[Free]` / `[Local]` / `[Paid]` / `[Cloud]` / `[Media]` badges in the terminal and UI.
- **Reversible tab action undo** — undo pin/unpin, mute/unmute, group/ungroup, close, move, and duplicate actions via `Ctrl+Alt+Z` or `POST /tabs/undo` on the Control API.
- **One-click Ollama setup & live onboarding status** — new `/onboarding/status` and `/onboarding/ollama-setup` Control API endpoints report local Ollama readiness and launch background setup from the UI.
- **Steadier Cline credit fallback & CLI ergonomics** — exponential 402 cooldown (`1h` -> `6h` -> `24h`) with `/api/providers/cline-credit` endpoints, prefix/title matching for `lucky-code --resume`, and token/cost summaries on `lucky-code -p`.

## [10.7.3] — Lazy session restore, smoother terminal, stable tabs — 2026-10-17

**[`LuckyDBrowserSetup-10.7.3.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.7.3/LuckyDBrowserSetup-10.7.3.exe)** — Windows 10/11 x64 · per-user install · no admin needed.

- **Lazy session restore** — restoring a saved session loads only the active tab's page; background tabs stay deferred without spawning Chromium renderers until clicked, while preserving URLs, titles, pin states, and tab groups across restarts.
- **Faster storage & settings** — SQLite history/bookmarks now run in WAL mode (`synchronous=NORMAL`, 5s busy timeout), and session/settings writes coalesce unchanged snapshots to eliminate redundant disk I/O.
- **Smoother terminal** — `mesh_shells_available()` caches PATH probes (5s TTL) and the PTY→WebSocket output pump batches small writes (8ms window) with exponential idle backoff.
- **Fixes** — tab loading spinners now track by view identity instead of tab index, `lucky-code providers` fails soft when `httpx` is absent, and Windows PE version tuples in `version_info.txt` are unified at `10.7.3.0`.

## [10.6.1] — Google bot-detection auto-fallback — 2026-09-24

**[`LuckyDBrowserSetup-10.6.1.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.6.1/LuckyDBrowserSetup-10.6.1.exe)** — Windows 10/11 x64 · per-user install · no admin needed.

When Google serves its "unusual traffic" sorry page on a search, the tab now
re-runs the same query on your configured non-Google engine — or
DuckDuckGo → Bing → Brave → Startpage — with a toast naming the engine.
No more dead-end CAPTCHA pages; the blocked query is recovered automatically.

Nothing else changed since 10.6.0.

## [10.6.0] — Latest AI tools — 2026-09-24

**[`LuckyDBrowserSetup-10.6.0.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.6.0/LuckyDBrowserSetup-10.6.0.exe)** — Windows 10/11 x64 · per-user install · no admin needed.

- **xAI (Grok 4.7)** — keyed provider (`XAI_API_KEY`), OpenAI-compatible
  endpoint, xAI's current flagship for coding and long agentic runs.
- **Moonshot (Kimi K3)** — keyed provider (`MOONSHOT_API_KEY`), huge
  open-weight MoE with 1M context and native vision.


No more stale 2025 picks: OpenAI → `gpt-6-sol`, Anthropic →
`claude-opus-5-5`, Google → `gemini-3.8-flash`, DeepSeek → `deepseek-v4`,
Z.ai → `glm-5.3-flash`. Free-tier rotation is untouched — Gemini free
(`gemini-2.5-flash`) stays the cost-conscious default.


The open-source, git-native pair programmer now runs alongside
Jules, OpenCode, and Cline in the agent mesh.


- Dead-code cleanup: 57 lines removed across 5 files, zero behavior change.
- New README hero image showing the agent terminal and the HQ dashboard.

On top of everything from 10.5.0 below.

## [10.5.0] — Provider/model switching polish — 2026-09-24

**[`LuckyDBrowserSetup-10.5.0.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.5.0/LuckyDBrowserSetup-10.5.0.exe)** — Windows 10/11 x64 · per-user install · no admin needed.

- **Provider/model switching polish** — HQ Models view shows per-provider health
  badges (Ready / Needs key / Exhausted) with rotation order, a one-click
  "Switch to best working" button, and the live answering provider/model in the
  sidebar. LuckyD remembers the last working provider and prefers it automatically.
- **BEAST speed pass** — CLI `--help` cold start 2.6s → 0.14s, `providers`/`model`
  commands ~2.3s → ~1.3s, HQ first dashboard load ~500ms → 65ms. Lazy heavy
  imports, cached sys.path/model catalog, eager free-rotation init at HQ startup.

On top of everything from 10.4.0 below.

## [10.4.0] — Provider-credit honesty — 2026-09-24

**[`LuckyDBrowserSetup-10.4.0.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.4.0/LuckyDBrowserSetup-10.4.0.exe)** — Windows 10/11 x64 · per-user install · no admin needed.

- **Cline credit honesty** — a Cline HTTP 402 (insufficient credits) records `~/.luckyd/cline_credit_state.json` (24-hour TTL). While valid, provider auto-selection skips Cline and the provider list shows an exhausted indicator; `lucky-code providers --clear-credit-state` clears the marker after topping up. No balance API — the 402 is the only trigger.
- **Version unification** — everything reports 10.4.0.

On top of everything from 10.2.3 below.

## [10.2.3] — Smarter-agent edition + 402 failover — 2026-09-23

**[`LuckyDBrowserSetup-10.2.3.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.2.3/LuckyDBrowserSetup-10.2.3.exe)** — Windows 10/11 x64 · per-user install · no admin needed.

- **Smarter agent** — live goals in the prompt, enforced plan mode, MCP in one-shot mode, opt-in `--verify`, token-aware compaction, task tool pruning, `FindRelevantFiles` retrieval.
- **402 failover** — exhausted Cline Credits balance escapes to ClinePass, then local Ollama, instead of dead-ending.
- **Browser hardening** — trust/debug/harness/GUI/updater/catalog fixes.

On top of everything from 10.2.1 below.

## [10.2.1] — Dashboard cleanup + HQ auto-rotation — 2026-09-23

**[`LuckyDBrowserSetup-10.2.1.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.2.1/LuckyDBrowserSetup-10.2.1.exe)** — Windows 10/11 x64 · per-user install · no admin needed.

- **Cleaner home dashboard** — the four AI preset chips are gone.
- **Ask Lucky reliability** — real error messages, no double-fires, picks up new keys without a restart.
- **HQ auto-rotates to a working model** — retired/rate-limited/down models rotate transparently and pin the winner; OpenCode Zen default fixed to `gemini-3.5-flash-lite`.

On top of everything from 10.2.0 below.

## [10.2.0] — Performance + hardening edition — 2026-09-23

**[`LuckyDBrowserSetup-10.2.0.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.2.0/LuckyDBrowserSetup-10.2.0.exe)** — Windows 10/11 x64 · per-user install · no admin needed.

- **Faster agent loop** — grep, file read/edit, CSV, LSP rename, secrets, file watching, and memory compression off the event loop; batched memory-decay SQL.
- **Safer + Windows-correct `ProcessTool`** — command-injection hardening plus `shell=True` behind the blocklist gate for builtins, pipes, and redirects.
- **Green everywhere** — POSIX/desktop-optional tests skip cleanly; CI green.
- **Agent 1 + Agent 2 on v10.2.0** — terminal, CLI, and ACP all report v10.2.0.

On top of everything from 10.1.0 below.

## [10.1.0] — Google AI Pro edition — 2026-09-21

**[`LuckyDBrowserSetup-10.1.0.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.1.0/LuckyDBrowserSetup-10.1.0.exe)** — Windows 10/11 x64 · per-user install · no admin needed.

- **OpenCode restored** — `mesh-opencode` is back in the Agent Mesh, keyed via `OPENCODE_API_KEY`, alongside MiniMax and Cline. (Old free tier is gone; keyed only.)
- **Gemini refreshed** — 2.5 Pro/Flash defaults, 3 previews in the model list.
- **Nano Banana + Veo 3.1** — image generation on the free API tier; video generation needs a billing-enabled key.
- **2TB Drive backup** — one command after a one-time Google sign-in.
- Note: Google AI Pro covers the Gemini app; the API LuckyD uses has its own free tier — Pro doesn't add API quota.

## [9.9.0] — Anti-block hardening + portable ZIP — 2026-09-21

**[`LuckyDBrowserSetup-9.9.0.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v9.9.0/LuckyDBrowserSetup-9.9.0.exe)** — Windows 10/11 x64 · per-user install · no admin needed.

- **Anti-block hardening** — no `-ExecutionPolicy Bypass` anywhere in the installer; the Ollama bootstrap no longer auto-runs post-install (manual opt-in only).
- **Portable ZIP** on every release — no installer heuristics fire at all.
- **Code signing wired in** — signs binaries + installer when a cert is configured (unsigned until then; free for open source via SignPath).
- **CI green** — fixed the 3 mypy errors that kept 9.8 red.
- **Fixed:** agent crash when MiniMax CLI tools were imported; stale free-model fallback tests updated for the 9.8 Cline-gateway pool.

On top of everything from 9.8.0 below.

## [9.8.0] — Zen retired, Cline default + goals, plugins, ACP — 2026-09-21

**[`LuckyDBrowserSetup-9.8.0.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v9.8.0/LuckyDBrowserSetup-9.8.0.exe)** — Windows 10/11 x64 · per-user install · no admin needed

- **OpenCode Zen retired, Cline is the free default** — the Zen keyless `$0`
  tier died and the gateway blocks these accounts, so LuckyD no longer offers
  it. A logged-in Cline CLI session (`cline auth`) gives free agent models
  with no API key; `CODING_AGENT_PROVIDER=opencode` auto-migrates to Cline.
- **Goals, steering, follow-ups** — `/goal <text>` (+ `budget=50K`, `pause`,
  `resume`, `clear`), `/steer <guidance>` mid-run, `/btw <text>` queued next.
- **Plugins + custom providers** — `lucky-code plugin add/enable/disable`,
  `lucky-code custom-provider add/test/use` for any OpenAI-compatible gateway.
- **ACP stdio server** — `lucky-code --acp` for editor extensions.
- **MiniMax Code + media in the mesh** — `mesh-mcode`/`mesh-mmx` replace the
  retired `mesh-opencode`; `mcode`/`mmx` also work as agent tools.
- **Deep research on your providers** — the swarm rides the sidebar's
  connected providers via the bridge (locals → Cline → keyed clouds).
- **Google-CAPTCHA-proof** — DDG default search, adblock allowlist for
  Sorry/consent pages, desktop UA hardening.

On top of everything from 9.7.0 below.

## [9.7.0] — Flagship Code CLI + MiniMax provider — 2026-09-21

**[`LuckyDBrowserSetup-9.7.0.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v9.7.0/LuckyDBrowserSetup-9.7.0.exe)** — Windows 10/11 x64 · per-user install · no admin needed

- **LuckyD Code CLI is now the flagship terminal agent** — permission modes
  (`--permission-mode`), background subagent delegation (`delegate_task`),
  slash commands from Markdown files (`/compact`, `/review`, `/init`),
  automatic context compaction, classified retry with backoff, and session
  autosave.
- **MiniMax is a first-class provider** — `--provider minimax` with
  `MiniMax-M3` (default), `MiniMax-M2.7-highspeed`, `MiniMax-M2.7`.
- **Agent mesh unified** — Agent 1 and Agent 2 both run LuckyD Code v9.7.

## [9.6.0] — Honest research + opt-in contributor tier — 2026-09-19

**[`LuckyDBrowserSetup-9.6.0.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v9.6.0/LuckyDBrowserSetup-9.6.0.exe)** — Windows 10/11 x64 · per-user install · no admin needed

- **Deep Research tells the truth** — live engine chip, fail-fast keyed
  backends, evidence from `evidence.json`, honest cancel.
- **Contributor tier opt-in only** — `muse-spark-1.3` vs `-contributor`,
  hidden unless `/contributor on`, honest cached-token costs.

On top of everything from 9.5.0 below.

---

## [9.5.0] — Terminal crash fix — 2026-09-16 (archive)

**[`LuckyDBrowserSetup-9.5.0.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v9.5.0/LuckyDBrowserSetup-9.5.0.exe)** — Windows 10/11 x64 · per-user install · no admin needed

- **Agent terminal crash fixed** — a Bash tool call with a missing/null `command`
  raised `AttributeError` and killed the terminal session. The shell tools now
  validate input and return an error result instead.
- **Timeout kill path regression-tested** — timed-out commands return a timeout
  error result and the whole process tree is reaped.

On top of everything from 9.4.0 below.

---

## [9.4.0] — Antigravity replaces Gemini — 2026-09-16 (archive)

**[`LuckyDBrowserSetup-9.4.0.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v9.4.0/LuckyDBrowserSetup-9.4.0.exe)** — Windows 10/11 x64 · per-user install · no admin needed

- **Antigravity (agy) mesh agent** — `agy` / `mesh-agy` covers the agent-mesh plan/build stages, probed via PATH plus `%LOCALAPPDATA%\agy\bin`.
- **Gemini CLI removed** — `gemini` / `mesh-gemini` shells, dock chips, and fallback probing are gone.
- **Cline CLI stays first-class** — `cline` alongside `mesh-cline` in both agent terminals.

On top of everything from 9.3.0 below.

---

## [9.3.0] — AI provider list + reliability — 2026-09-15 (archive)

**[`LuckyDBrowserSetup-9.3.0.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v9.3.0/LuckyDBrowserSetup-9.3.0.exe)** — Windows 10/11 x64 · per-user install · no admin needed

- **AI provider list** — `lucky-code providers`, `/providers`, `GET /api/providers`: all 13 providers with live status and cost tier.
- **Offline-proof model resolver** — stale cache fallback when the catalog fetch fails.
- **Honest cost tracking** — deepseek-v4 at real rates, free-tier models at $0.
- **Duplicate Deep Research tile fixed.**

On top of everything from 9.1.0 below.

---

## [9.1.0] — Agent terminals upgrade — 2026-09-15 (archive)

**[`LuckyDBrowserSetup-9.1.0.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v9.1.0/LuckyDBrowserSetup-9.1.0.exe)** — Windows 10/11 x64 · per-user install · no admin needed

- **Gemini CLI first-class** — `gemini` / `mesh-gemini` shells in both Agent 1 (v3.6) and Agent 2 (v2.2) terminals (free 1000 req/day Google login / 250 req/day API key, Flash models).
- **Cline CLI first-class** — `cline` shell alongside `mesh-cline` (free rotating FREE models, quota-limited).
- **Every free model in /model** — Gemini free tier (gemini-2.5-flash, gemini-2.5-flash-lite, gemini-2.0-flash, gemini-3.5-flash-lite, gemma-4-*), Cline free tier (12 models incl. kat-coder-pro, glm-5, deepseek-v4-flash, laguna-s-2.1:free, longcat-2.0), plus new ClinePass models (glm-5.3, glm-5.2, qwen3.8-max).
- **`gemini` / `cline` provider aliases** — `CODING_AGENT_PROVIDER=gemini` (= google) and `=cline` (= cline-usage) work everywhere.

On top of everything from 9.0.0.

---

## [9.0.0] — Reliability release — 2026-09-14

**[`LuckyDBrowserSetup-9.0.0.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v9.0.0/LuckyDBrowserSetup-9.0.0.exe)** (303,971,333 bytes, SHA-256 `4F5503801D6F41EB39F0454A4E71E2C747725F79DFA229E108C8FF894095CD9B`) — Windows 10/11 x64 · per-user install · no admin needed

- **Ollama detection fixed** — local AI is found even when a proxy/VPN is set
  (localhost no longer routed through the proxy), and the chat path bypasses
  it too.
- **Honest AI status** — the dashboard pill now says exactly what's wrong:
  "Ollama not running", "no models pulled", or the working providers.
- **OpenCode Zen updated** — Zen's old keyless $0 tier is gone (every keyless
  call 401s now). Zen registers only with `OPENCODE_API_KEY` and serves its
  current platform catalog; the default model is `gemini-3.5-flash-lite`.
- **DeepSeek Harness boots** — Agent Mesh now spawns `dsh web` (the old
  `--profile web --no-open` invocation is no longer valid).
- **Ctrl+K palette fixed** — the command palette takes keyboard focus again.
- **Readable home page** — shortcut labels get brighter type with text shadow.
- **YouTube colors fixed** — `--force-color-profile=srgb` on the software
  video path (was rendering with wrong BT.601 colorimetry).

On top of everything from 8.0.0. Verified: **1,855 tests passing**, coverage
**52% → 81%**, **24 production bugs fixed**. Installer hash verified
2026-09-14: the `v9.0.0` Release asset matches the local
`browser/installer/output/LuckyDBrowserSetup-9.0.0.exe` byte-for-byte.

---

## [8.0.0] — The Cleanup, phase one

**[⬇ Download `LuckyDBrowserSetup-8.0.0.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v8.0.0/LuckyDBrowserSetup-8.0.0.exe)** — Windows 10/11 x64 · per-user install · no admin needed

v8.0.0 is The Cleanup, phase one: contextual skills move into the AI sidebar,
the model router gets smart, and the home page gets the Neon Night treatment —
on top of everything from 7.0.0.

## What's new in 8.0.0

- **Contextual skill chips** — the 5 bundled skills (`ai-news-brief`, `chess`,
  `graphify`, `movie-picker`, `top-picks`) surface as ✨ chips above the AI
  sidebar input as you type; one tap attaches the skill as chat context.
- **Smart model routing** — `core/router.py`'s ModelRouter is wired into
  `AIBridge.chat()` auto mode: it picks the provider per question. Explicit
  provider picks always win; a non-viable router pick falls back to the
  existing chain.
- **Neon Night home** — the real `/dashboard` and the `newtab.html` fallback
  share one refined typographic system: tabular clock, small-caps labels,
  system-only font stack, fully offline-safe, `prefers-reduced-motion`.
- **Honest AI labels + $0 fallback** — provider chips say `· free tier` /
  `· credit-billed ⚠`; with no Ollama and no keys, chat falls back to the
  free OpenCode Zen gateway instead of an empty-token provider.
- **Antigravity decluttered** — redundant Tools-menu and command-palette
  launchers removed; it's already in the terminal.
- **Copy freshness** — README, docs, `.github`, and in-app text brought
  current; About dialog and window titles now say "LuckyD".
- **Version unified to 8.0.0** everywhere — package, PyInstaller/Inno metadata,
  `LuckyDBrowser/8.0` user-agent, and docs — guarded by a regression test so it
  can't drift again.
- **465 automated tests passing**, `ruff check` clean.

## Upgrade

Install `LuckyDBrowserSetup-8.0.0.exe` over your existing install — profile,
bookmarks, and settings are preserved.

## Verify

```powershell
# After install, the app reports 8.0.0 in Help → About and in the console banner.
```

<details>
<summary>Previously: 7.0.0 — Agentic</summary>

v7.0.0 was the agentic frontier: an AI browser you can trust with real agency.
It added a trust foundation that keeps receipts on everything the agents do —
a **`/trust` dashboard**, permission scopes and risk levels, secret redaction,
and an append-only audit log — plus **WebMCP** tool bindings for websites,
**scheduled background agents** with a morning digest, and an **open Skills
marketplace**, all shipped with the official Windows installer.

Also in 7.0.0: the legacy blanket auto-approve bypasses
(`hook.auto_approve_all`, `CODING_AGENT_AUTO_APPROVE`/`CODING_AGENT_YOLO`,
`--auto-approve`/`--yolo`) became inert (deprecation warning, treated as OFF);
schedule-dashboard routes were gated through the approval hook; scheduled and
interactive agent runs serialize through a shared cross-process run lock;
Lucky identity (named apprentice voice, time-of-day greetings); slim chrome;
correct colors on older GPUs.

</details>

---

*Full changelog: [CHANGELOG.md](changelog.md)*
