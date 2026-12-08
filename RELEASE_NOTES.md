# LuckyD Browser v11.0.0 - Release Notes

> **The security and correctness release: credentials, passwords and private sessions are isolated by construction.**

**[`LuckyDBrowserSetup-11.0.0.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v11.0.0/LuckyDBrowserSetup-11.0.0.exe)** - Windows 10/11 x64 - per-user install - no admin needed

**[`LuckyDBrowser-Portable-11.0.0.zip`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v11.0.0/LuckyDBrowser-Portable-11.0.0.zip)** - unzip and run, for locked-down PCs.

---

## What's new in 11.0.0

### Per-tab autofill isolation (security)

Every page now owns a private QWebChannel and autofill bridge bound to that page's URL. A background or malicious tab can no longer impersonate the active tab and ask for another site's credentials. Logins are matched on the full origin - scheme, host and effective port - so an HTTPS password is never offered to an HTTP page and one loopback port cannot read another port's logins.

Live proof: with a saved login on port A, a second tab on port B received an empty result for its own request and never observed port A's credential broadcast. The legitimate page on port A still received and filled its own login.

### Password edits can no longer lose the original

Updating a saved login encrypts the replacement first, then performs delete + insert in one SQLite transaction. If encryption or the insert fails, the whole edit rolls back and the original DPAPI-encrypted password stays readable. A forced-trigger regression test proves the old delete-first sequence would have lost it.

### Incognito stays incognito

Incognito windows no longer write browsing history, download history, or site-permission choices into stores shared with normal windows. Permission prompts still work for the session, but an incognito choice cannot be saved later by another window.

### Imports include the newest data

Chrome/Edge/Brave history and saved-login imports now use SQLite's backup API instead of copying only the main database file. Recent rows committed to the `-wal` file are included, even while the source browser is running.

### Clear Cookies keeps built-in pages signed in

Clearing cookies now immediately reseeds the local HttpOnly session cookies used by the dashboard and terminal tabs, instead of logging those pages out until restart.

### Workspaces tolerate corrupt numbers

Malformed `current` or `updated_at` values in `workspaces.json` are sanitized on load. A hand-edited or partially corrupted file can no longer block browser startup.

### Agent Mesh on Windows

npm global Agent Mesh launchers are `.cmd` shims, which Windows cannot execute directly. They now start through `cmd.exe /d /s /c` with correct quoting for paths containing spaces, fixing `cline`, `mcode`, `mmx` and the other mesh shells.

### LuckyD Code correctness

- **Goal budget hard stop** - after the token budget is exhausted, no tool calls execute, pending calls receive valid provider tool results, and background memory extraction does not spend more tokens.
- **Effort dial reaches reasoning** - the configured effort level now flows into provider reasoning payloads.
- **CLI discoverability** - `/help` and `--help` now surface goal budgets, checkpoints, autocommit, sandbox, verify, doctor, contributor and key workflows.

### Verification

- Full pytest suite: 4,057 passed, 30 skipped, zero failed.
- Browser selftest: 135/135 live checks.
- Live two-tab autofill proof: the bank page received its own credentials; a second page on another loopback port received neither its request result nor the bank tab's broadcast.
- New regressions cover failed password replacement rollback, WAL-only import rows, malformed workspace numbers, incognito persistence, and batch-file spawning.

### Full 11.0.0 unification

Browser, installer, in-browser terminal HUD, LuckyD Code REPL, ACP server, web harness, package metadata, and docs all report **11.0.0**.

## Upgrading

Run `LuckyDBrowserSetup-11.0.0.exe` over your existing install - profiles, tabs, settings, workspaces, and stored keys carry over automatically. The portable ZIP is the same build with no installer.

## Known limitations

- **Windows 10/11 x64 only** for the browser. The coding-agent CLI is cross-platform Python.
- **No Chrome Web Store extensions.** Built-in userscripts are supported under Tools -> Extensions.
- **No H.264/AAC decoders** in the bundled Qt WebEngine build - some video and game-audio sites won't play.
- **Installer is not code-signed yet**, so Windows SmartScreen may warn. Upgrades are manual via the releases page.
- **Verify-loop reviewer (opt-in)**: the independent review runs a second-model pass per edit (bounded by `LUCKYD_VERIFY_REVIEW_TIMEOUT=240s`), so it is off by default. Enable with `LUCKYD_VERIFY_REVIEW=1` or `/verify review on`; disable with `/verify review off`.
- **Chromium 140** is pinned via PySide6 6.11.3 for rendering stability; security patches follow Qt's release cadence.
