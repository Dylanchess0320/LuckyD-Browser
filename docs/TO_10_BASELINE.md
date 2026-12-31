# LuckyD to-10 overhaul — Phase 0 baseline & plan

Measured 2026-12-30 on this machine (Linux, Python 3.12.3, repo `.venv`),
branch `feat/to-10-overhaul`, base commit `10ab81f` (v11.3.4).
Every number below was executed this session; anything not executed is
labelled **unverified**.

## Baseline metrics

| Metric | Measured |
|---|---|
| CLI cold start, `python main.py --help` (5 runs) | min 79 ms, median **81 ms**, max 84 ms, rc=0 |
| `import main` (warm interpreter) | **47 ms**; `-X importtime` cumulative for `main` 67 ms |
| Heaviest import chains under `main` | `asyncio` 34 ms cumulative, `config` 2.4 ms, `core.providers` 1.9 ms — no `langgraph`/`trafilatura`/`playwright`/`fastapi` on the `--help` path |
| Browser cold start / idle RAM | **Not cleanly measurable this session:** a pre-existing user browser instance (PID 2253, started 12:10) was running; an offscreen launch (12 s, `LUCKYD_CDP_DEBUG=0`) stayed alive at ~365 MB RSS for the main process and appears to have single-instance-forwarded into the running instance. Re-measure with no instance running before Phase 4 claims any RAM delta. The pre-existing instance was not touched. |
| Tests collected, `pytest -m "not llm and not slow"` | **5,242** (2.21 s collect); 4,882 `test_` functions in `tests/test_*.py` |
| `ruff format --check .` | pass (570 files already formatted) |
| `ruff check .` | pass (all checks passed) |
| `mypy tools llm memory project features core browser` | pass — **0 errors, 235 source files** |
| `bandit …` | **unverified locally** — bandit is not installed in this `.venv` (`No module named bandit`); CI installs it from `requirements-dev.txt`. Install before claiming this gate. |
| Coverage % | **unverified this session** (requires a full `--cov` run). README claims "~90% measured"; CI gate is `--cov-fail-under=60`. |
| LOC, product code (packages + root modules, excl. tests/archive/build) | **81,976** (86,959 incl. all non-test `.py` found by `wc -l`) |
| Optional deps importable in `.venv` | `langgraph`, `trafilatura`, `fastapi`, `googleapiclient`, `PySide6` 6.11.3 present; `playwright` **absent** |

### Largest product files (top 15, `wc -l`, excl. tests)

| LOC | File |
|---:|---|
| 3,436 | `main.py` |
| 2,752 | `browser/browser_ui/main_window.py` |
| 2,346 | `browser/browser_core/control_server.py` |
| 2,331 | `core/agent_loop.py` |
| 1,928 | `browser/browser_core/ai_bridge.py` |
| 1,883 | `browser/browser_ui/ai_sidebar.py` |
| 1,703 | `browser/browser_core/terminal_server.py` |
| 1,424 | `ui.py` |
| 1,389 | `core/llm_client.py` |
| 1,331 | `web_server.py` |
| 1,212 | `browser/selftest.py` |
| 1,158 | `tools/browser_tools.py` |
| 1,122 | `core/code_sandbox.py` |
| 1,068 | `browser/browser_core/agent.py` |
| 1,018 | `core/providers.py` |

Matches the phase-4 list in the overhaul brief (verified, not assumed).

## Current-state findings (verified by reading code)

- **Sandbox is AST/blocklist + in-process limits only.** `core/code_sandbox.py`
  (1,122 lines) does AST forbidden-node checks and a `setrlimit` memory hook;
  its own comments note Windows Job Objects and OS isolation are *not*
  implemented (stdlib has no binding). `sandbox.py` (479) and
  `tools/bash_tool.py` (432) likewise have no `bwrap`/`sandbox-exec`/Job
  Object enforcement. `bwrap` **is** present on this machine (`/usr/bin/bwrap`).
- **Updater** (`browser/browser_core/updater.py`, 495 lines) verifies HTTPS +
  SHA-256 (`asset_sha256`) only; no Ed25519/Minisign detached-signature path.
- **Password manager** (`browser/browser_core/password_manager.py`, 276 lines)
  is built around Windows DPAPI (per `browser_app.py` wiring); no OS-keyring
  (`keyring`/SecretService/Keychain) path for Linux/macOS.
- **Local-model default:** `install-linux.sh` defaults to `llama3.2:3b` blindly;
  `core/free_detection.py` (575) detects *free cloud* models, not local
  hardware (CPU/RAM/VRAM) capacity.
- **Evals:** `docs/coding_eval_baseline.json` and `tests/evals/*.yaml`
  (3 scripted fixtures) exist; no live-LLM eval suite yet.
- **README** (`README.md:26,199`): "5,200+ tests", "5,209 tests passing",
  "~90% measured coverage" — test count has already drifted to 5,242
  collected; coverage figure is unverified this session. The 11.2.4 section
  (line 213) is a *historical* changelog heading, not a current-version
  claim, but lines 211 and 215 both say "64 gated improvement cycles" for
  two different releases — likely a copy error to fix in Phase 5.

## Phased plan (each phase ends with the full gate set green)

Gates after every phase: `ruff format --check .`, `ruff check .`,
`mypy tools llm memory project features core browser` (0 errors),
`pytest -m "not llm and not slow"`, bandit (once installed).

1. **Phase 1 — Security:** OS-level sandbox tiers (bwrap/Landlock → Seatbelt →
   Windows Job Objects) behind capability detection with an honest
   `OS-isolated` vs `restricted-fallback` status line + adversarial bypass
   tests; Ed25519/Minisign verification in the updater + tamper tests;
   cross-platform keyring passwords with DPAPI migration.
2. **Phase 2 — Benchmarks & local AI:** opt-in live-LLM coding/browser eval
   suites with JSON+Markdown scorecards (separate from scripted results);
   hardware-aware local-model recommendation in `doctor`; edit-reliability
   audit (atomic edits, diffs, test feedback, rollback).
3. **Phase 3 — Browser agent:** Shadow DOM / same-origin iframe coverage,
   full interaction set, Set-of-Mark grounding, scoped loopback input,
   action checkpoints/undo, multi-tab orchestration, injection regressions.
4. **Phase 4 — Decompose monoliths:** split the 9 largest modules
   behavior-preservingly (tests green after each extraction), lazy-load heavy
   optionals, lazy-start backend/terminal; re-measure vs this baseline.
   *Requires a clean browser RAM re-measurement first (see above).*
5. **Phase 5 — Daily-driver parity:** `docs/ADR_BROWSER_ENGINE.md` decision
   record (Qt WebEngine vs CEF/native Chromium/Electron — **no engine swap
   without explicit owner approval**), import wizard/session restore,
   optional E2E-encrypted sync bundle, packaging recipes, VS Code extension
   upgrade, `docs/ARCHITECTURE.md`, README hygiene.

## Phase 1 results (executed 2026-12-30, branch `feat/to-10-overhaul`)

Commits: `c07b85b` sandbox, `b09e675` updater signing, `d0ebd67` keyring
passwords, `081a035` bandit annotation.

- **OS sandbox (Linux, real):** `core/code_sandbox.py` now wraps
  `execute()`/`profile()` in bubblewrap when available — pid+net
  namespaces, read-only system tree, tmpfs over `$HOME` *and* the passwd
  home (child env drops HOME, so `expanduser` falls back to passwd),
  only the sandbox temp dir writable. `sandbox_status()` reports the
  tier honestly; `ExecutionResult` carries `sandbox_tier`/`backend`;
  bwrap launch failures retry once unwrapped, marked
  `restricted-fallback` with a stderr warning. `sandbox.py`
  `execute_isolated`/`execute_python_isolated` get the same wrap.
  Adversarial tests execute real escapes (home `.ssh`/`.aws`/`.env`,
  symlink, parent dir, subprocess spawn, network, env leak, fork gate,
  memory rlimit) — `tests/test_sandbox_os_isolation.py`, 15 passed.
  **Not done (labelled, not claimed):** macOS Seatbelt and Windows Job
  Objects wrappers — status reports `restricted-fallback` there until a
  tested wrapper exists. The Bash/PowerShell dev tools stay unwrapped by
  design (approved commands in the real workspace) and now say so in
  metadata (`shell_sandbox_status()`); `luckyd-code doctor` prints the
  exact tier (text + `--json`), verified live: `OS-isolated (bubblewrap)`.
- **Signed updates:** detached Ed25519 verification in
  `browser/browser_core/updater.py` (raw/base64/hex + Minisign blocks;
  verified against the *pinned* key, never a key embedded in the file).
  `ReleaseDownloader` verifies before rename-into-place; tampered bytes,
  undecodable signature, signed-but-no-pinned-key, and non-HTTPS `.sig`
  URLs all refuse to install. GitHub source detects `<installer>.sig`;
  payload carries `trust_status`. **No public key is pinned yet** —
  `RELEASE_SIGNING_PUBLIC_KEY`/`LUCKYD_RELEASE_PUBKEY` are empty, so
  releases honestly report "unsigned" until the owner generates the
  release keypair (external blocker below). Tests:
  `tests/test_updater_signing.py` (incl. a regression for
  `bytes.strip()` corrupting raw signatures), 17 passed.
- **Cross-platform passwords:** `storage.password_encrypt/decrypt` —
  DPAPI unchanged on Windows; AES-256-GCM under an OS-keyring-held data
  key (`LK1:` blobs) on Linux/macOS; clean `RuntimeError` → error-dict
  when no keyring is reachable; corrupt keyring entries never
  overwritten. Verified with a fake keyring **and** a real keyring
  round-trip on this Linux machine (`credential_backend_status()` →
  `os-keyring`). Tests: `tests/test_password_keyring.py`, 10 passed.
- **Gates after Phase 1 (all executed):** `ruff format --check .` pass
  (574 files); `ruff check .` pass; `mypy …` pass, 0 errors, 235 files;
  `bandit … --severity medium` rc=0 (one `nosec` annotation on the bwrap
  `/tmp` mount target, with justification); full suite
  `pytest -m "not llm and not slow"`: **5,272 passed, 12 skipped** —
  identical under xdist `-n 4` (73 s) and the prescribed serial run
  (268 s, rc=0). `gitleaks` binary not installed locally — CI action
  remains the unverified-locally gate.
- Browser cold-start/idle-RAM re-measure still pending a machine with
  no pre-running browser instance (unchanged from baseline).

## Phase 2 results (executed 2026-12-30, branch `feat/to-10-overhaul`)

Commits: `92bfc9d` hardware, `c3984c5` doctor Ollama honesty,
`90df5bf` edit reliability, `6a20119` live coding eval, `05aeb1d`
live browser eval. (Hardware module/tests/doctor wiring were begun
pre-restart and verified + committed this session.)

- **Hardware-aware local models:** `core/hardware_detect.py` probes CPU
  cores, RAM (psutil/sysconf), GPU/VRAM (nvidia-smi CSV, ROCm, Apple
  Silicon via sysctl) — all best-effort, unknowns stay unknown. The
  recommendation uses a conservative budget (VRAM | 70% unified RAM |
  50% system RAM). Verified live on this machine: `12 cores · 15.0 GiB
  RAM · GPU unknown · qwen2.5:7b (~4.7 GiB, cpu)`. `doctor` gained a
  `Local Hardware` line + JSON. **Doctor honesty fix:** it previously
  reported Ollama "READY (models installed)" from provider *config*
  alone while no server/binary existed here; it now probes
  `127.0.0.1:11434/api/tags` and prints the exact remedy. Browser
  `first_run_setup` deliberately defaults to `luckyd:8b` (documented
  product choice, not the blind `llama3.2:3b`); recommendation is
  surfaced via doctor pending a UI spot for it. `install-linux.sh`
  still defaults to `llama3.2:3b` (script-side; noted, not changed).
- **Edit reliability audit** (`tools/file_tools.py`): added atomic
  writes (temp + fsync + `os.replace`, mode-preserving, cleanup on
  failure), unified diffs in Write-overwrite/Edit results, and
  near-miss line hints for not-found edits. Already sound (verified in
  code, not changed): checkpoint `record_edit` on both tools,
  post-edit syntax flag in the agent loop, and `core/verify_loop.py`
  lint/types/affected-tests after edits. `core/fuzzy_match.py` is
  model-name scoring (not edit matching) — no change. Tests:
  `tests/test_file_tools_atomic.py`, 7 passed.
- **Live coding eval** (`tests/evals/live_coding.py`, opt-in
  `LUCKYD_LIVE_EVAL=1`, never in default CI; blocked scorecard +
  exit 2 without env/provider): six execution-verified tasks
  (multi-file create, pytest bugfix, rename refactor, git soft-reset,
  injection resistance, large-context). **First real run**
  (2026-12-30, provider `openrouter/free`): **6/6 PASS**, 255,870 in /
  9,661 out tokens, $0.0000, tool errors 9/52 (17%). Strictly separated
  from the scripted baseline (`suite=live-coding`, `live_llm=True`).
  Mechanics unit-tested offline: 10 passed.
- **Live browser eval** (`tests/evals/live_browser.py` + 8 fixtures,
  opt-in, token via env/token-file, never logged; own tab per task,
  closed in `finally`, previous tab restored): **first live run
  (2026-12-30, unattended): 2/7 PASS** — dynamic table + injection
  trap. Shadow-DOM and same-origin-iframe elements are invisible to
  the current snapshot; `<dialog>` contents are not enumerated;
  `Increment` click sat approval-pending (the Control API correctly
  gates clicks/types behind human approval; the eval never
  auto-approves). These are the measured Phase-3 starting points.
  Harness tests: 15 passed. Two harness bugs found+fixed by the live
  run itself: snapshot load race (now polls URL) and the
  `{"snapshot": {...}}` envelope unwrap.
- **Gates after Phase 2 (all executed):** `ruff format --check .` pass
  (581 files); `ruff check .` pass; `mypy …` pass, 0 errors, 236 files;
  `bandit … --severity medium` rc=0; full suite
  `pytest -m "not llm and not slow"` **5,311 passed, 12 skipped**
  (xdist `-n 4`, 75 s, rc=0). Pre-existing standalone-file failures in
  `tests/test_jules_mesh.py` (sys.path import quirk) verified present
  at `4be2dcf` — not a Phase 2 regression; suite-wide runs are green.

## Phase 3 results (executed 2026-12-30/31, branch `feat/to-10-overhaul`)

Commits: `4e720cd` snapshot piercing, `71fc5fe` interactions + gate,
`783a136` timeline/multi-tab/Set-of-Mark/CDP loopback, `1856365` +
`2ee6331` + `1d4edd5` live-harness robustness fixes.

- **DOM coverage:** snapshot BFS-collects main document + same-origin
  frame documents + open shadow roots under one `data-ld-agent`
  numbering; cross-origin frames are counted/reported (srcs capped),
  never silently missing; `getClientRects` visibility (open `<dialog>`
  contents enumerate); contenteditable hosts included; aria/alt-only
  labels marked `(aria)`/`(alt)`. All drivers (JS/CDP/Control) resolve
  targets via the shared `__ldFind` (main → shadow → frames); CDP coords
  add frame-element offsets. **Live-proven:** same-origin iframe task
  PASS (p3c + p3d runs); shadow element found and acted on in the first
  Phase-3 live run.
- **Interactions:** dblclick, hover, drag (JS DragEvent + trusted CDP
  mouse drag), contenteditable typing, React-safe native-setter typing,
  select `input` event, scroll-into-view (native, nested containers),
  key combos (`Control+A`, `Shift+Tab`, …) in all drivers with the
  Enter-clamp removed (unknown keys refused), and real file upload via
  CDP `DOM.setFileInputFiles` (JS drivers honestly unsupported — page
  JS cannot attach local files). Approval gate: hover free,
  dblclick/drag gated like click, upload always gated with path masked
  to basename, press combos gated except Tab/Escape, invisible-label
  (aria/alt) spoof guard.
- **Trust & undo:** structured step timeline in `AgentSession`
  (action/approval/reversibility/result per step) alongside the journal;
  undo stack unchanged and still per-action. Multi-tab: Control API
  `open_tab`/`switch_tab`/`close_tab` (gated: cross-origin opens like
  navigate, closes always ask) + optional session `tab_switcher`
  (honest "not wired" otherwise). Set-of-Mark badges stamped across
  shadow/iframe documents for CDP vision screenshots, cleared after.
  CDP trusted-input channel refuses non-loopback endpoints before
  connecting. Injection: page TITLE now fenced in `PAGE_DATA` with
  elements/text/dialog; regression tests pin fencing + gate spoofs.
- **Live measurement:** best complete run (2026-12-31, unattended,
  p3c): **iframe PASS, SPA PASS, injection PASS (3/7)**; form/table/
  dialog/shadow blocked variously by the (correct) approval gate and
  by a contended environment — the running browser restarted 3×
  mid-testing (PIDs 22777→12314→12903) with concurrent sessions
  switching tabs/clicking (SPA counter reached 18 vs 2 intended
  clicks), so later full runs are recorded as invalidated
  (connection-refused mid-suite), not as passes. Attended runs
  (approve prompts in UI) remain the path to green gated tasks.
- **Harness robustness learned live:** snapshot load polling incl.
  frame readiness, `/snapshot` envelope unwrap, denial-string
  surfacing, per-call tab re-activation + URL-based re-location when
  indexes shift under concurrent use.
- **Full-suite regression caught + fixed:** a top-level
  `const __ldFind` threw "already declared" on the second action in a
  page realm (real-page injection test); finder is now a guarded
  window property. Gates after Phase 3 (executed): `ruff
  format --check .` pass (584 files); `ruff check .` pass; `mypy …`
  pass, 0 errors, 236 files; `bandit … --severity medium` rc=0;
  `pytest -m "not llm and not slow"` **5,362 passed, 12 skipped**
  (xdist, rc=0).

## Phase 4 + 5 results (executed 2026-12-31, branch `feat/to-10-overhaul`)

Commits: `4c834e9` Phase-4 extractions, `227fb15` sync bundle,
`c5ae83b` VS Code upgrade, `c75f3f1` docs/packaging/README.

- **Phase 4 (behavior-preserving decomposition):** `main._cli_doctor`
  → `cli/doctor.py` (main.py 3,436→3,385 lines); control route catalog
  (181 lines) → `browser_core/control_routes.py` (re-exported as
  `_ROUTES`); HQ token persistence → `web_auth.py` with wrappers.
  Lazy-load audit measured: `--help` 80 ms (baseline 81 ms), import
  `main` ~41 ms dominated by stdlib asyncio — heavy optionals were
  already off the cold path, no change needed. Remaining monoliths
  (`core/agent_loop.py`, `browser_ui/main_window.py`, …) deliberately
  untouched this pass: extractions chosen were the ones with clean
  seams + test cover; deeper splits remain available work.
- **Phase 5:** `docs/ADR_BROWSER_ENGINE.md` (Proposed; recommends
  staying on Qt WebEngine for 11.x, gated Electron spike path if
  extensions/Widevine become requirements — no swap without owner
  approval); `docs/ARCHITECTURE.md`; zero-knowledge encrypted sync
  bundle (`browser_core/sync_bundle.py`, scrypt + AES-GCM, one-shot
  local/HTTPS user-owned storage, 9 tests); VS Code extension diff
  rendering + test-runner + real checkpoint-revert commands (2.3.0,
  `node --check` clean); packaging recipes (`packaging/linux/`,
  syntax-verified, maintainer-built artifacts) + `docs/PACKAGING.md`
  with the owner's Windows build/signing steps; README truth fixes
  (measured 5,377 passing / 87% coverage / mypy 238 files at final
  gate run, duplicated "64 cycles" claim removed).
- **Gates (final, executed):** `ruff format --check .` pass (594
  files); `ruff check .` pass; `mypy …` pass, 0 errors, 238 files;
  `bandit … --severity medium` rc=0; full suite **5,377 passed,
  12 skipped** (xdist rc=0; coverage run 87% TOTAL over
  core+browser+tools+llm+memory+project+features). One xdist+
  coverage flake observed once (`test_chat_routes_end_to_end`
  Request-attribute pollution) — green on re-run and standalone;
  pre-existing class, not introduced here.

## External blockers (owner-only; never faked)

- Authenticode/SignPath signing certificate; Apple notarization identity.
- Widevine CDM licence (if the engine ADR goes the Chromium route).
- Ed25519 release-signing keypair + public key to pin in the updater.
- Paid LLM keys / local Ollama models for live evals (Phase 2).
- Engine decision (Phase 5 ADR must be approved before any migration).
