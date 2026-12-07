# LuckyD Browser v10.9.8 - Release Notes

> **The OpenCode Go provider release: one key, two OpenCode gateways.**

**[`LuckyDBrowserSetup-10.9.8.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.9.8/LuckyDBrowserSetup-10.9.8.exe)** - Windows 10/11 x64 - per-user install - no admin needed

**[`LuckyDBrowser-Portable-10.9.8.zip`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.9.8/LuckyDBrowser-Portable-10.9.8.zip)** - unzip and run, for locked-down PCs.

---

## What's new in 10.9.8

### OpenCode Go (`opencode-go`)

The [$10/mo OpenCode Go subscription](https://opencode.ai/inference/go) is now
a first-class provider everywhere LuckyD talks to models:

- **The AI assistant's model picker** lists OpenCode Go separately from
  OpenCode Zen, with its own curated coding catalog (DeepSeek V4.1 Flash,
  DeepSeek V4 Pro, GLM-5.4, Kimi K3.1 Pro, Minimax M4, Qwen4 Max,
  GPT-6 Luna, Claude Haiku 5.5, Grok 4.7, and more).
- **LuckyD Code** (`/model opencode-go <model>`) and the terminal HUD treat
  it as its own provider, and **Deep Research** accepts
  `DRS_PROVIDER=opencode-go` (or the tool's `provider` argument) with
  planner/critic/worker roles routed onto the Go catalog.
- It **shares `OPENCODE_API_KEY` with OpenCode Zen** - one key, two
  gateways. LuckyD sends the required stable `x-opencode-session` header
  plus a real User-Agent automatically, so no extra setup is needed.
- **Honest errors**: a key without an active Go / Go Plus / Go Teams plan
  answers 401/403, and LuckyD says exactly that ("OpenCode Go needs an
  active Go subscription on this key - check
  https://opencode.ai/console/go") instead of a generic auth failure.

### Hermetic test suite on dev machines

The suite no longer reads the developer's real saved keys
(`%LOCALAPPDATA%\LuckyDBrowser\.env`) or home-dir state
(`~/.luckyd/free_models_cache.json`) at import/collection time, so an
actively-running install can no longer flip provider-rotation test results.
`config.py` now honors the `LUCKYD_ENV_FILE` override - the same seam
`core/credentials.py` already honors - and the conftest autouse fixture
isolates the free-detection cache like the other home-dir state files.

### Full 10.9.8 unification

Browser, installer, in-browser terminal HUD, LuckyD Code REPL, ACP server,
web harness, package metadata, and docs all report **10.9.8**.

### Everything from 10.9.7, included

- **Search-result crash fixed** - the ad blocker no longer cancels
  top-level navigations, so sponsored search results can no longer trip the
  fatal Qt WebEngine check (`0x80000003`) and kill the browser process.

### Test and release hygiene

- Full suite: **3,611 passed, 29 skipped, 0 failed** at release time.
- New `tests/test_opencode_go.py` (16 tests) pins the Go registration,
  config resolution, session headers, and the browser bridge's Zen/Go
  separation.

## Upgrading

Run `LuckyDBrowserSetup-10.9.8.exe` over your existing install - profiles,
tabs, settings, workspaces, and stored keys carry over automatically. The
portable ZIP is the same build with no installer.

To use OpenCode Go after upgrading: make sure `OPENCODE_API_KEY` is saved
(`/key opencode-go <key>` in the assistant, or the Add API key dialog),
with an active Go plan on the account - then pick **OpenCode Go** in the
model picker.

## Known limitations

- **Windows 10/11 x64 only** for the browser. The coding-agent CLI is
  cross-platform Python.
- **No Chrome Web Store extensions.** Built-in userscripts are supported
  under Tools → Extensions.
- **No H.264/AAC decoders** in the bundled Qt WebEngine build - some video
  and game-audio sites won't play.
- **Installer is not code-signed yet**, so Windows SmartScreen may warn.
  Upgrades are manual via the releases page.
- **Chromium 140** is pinned via PySide6 6.11.3 for rendering stability;
  security patches follow Qt's release cadence.
