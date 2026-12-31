# ADR: Browser engine strategy (Qt WebEngine vs CEF vs Chromium fork vs Electron)

- **Status:** Proposed — awaiting owner decision (no engine swap without explicit approval)
- **Date:** 2026-12-31
- **Context:** Phases 0–4 of the to-10 overhaul (`docs/TO_10_BASELINE.md`)

## Context

LuckyD Browser today is PySide6 on Qt WebEngine 6.11.3 (Chromium 140
snapshot; pinned in `browser/requirements.txt` because 6.12's renderer
SIGTRAPs on legacy-charset pages). The Python browser core around the
engine is now substantial and engine-agnostic in layers: Control API
(`browser_core/control_server.py`, loopback Bearer auth), agent drivers
(JS + raw CDP in `agent.py`/`cdp_driver.py`), storage with DPAPI/OS-keyring
credentials, importer, updater with Ed25519 signature support.

Three daily-driver capabilities are structurally unavailable on Qt
WebEngine:

1. **Chrome Web Store extensions.** Qt WebEngine exposes user scripts
   (`QWebEngineScript`) but no MV3 extension APIs, no Web Store, no
   `chrome.*` permission model. Users' uBlock/AdGuard-class extensions
   cannot be installed.
2. **Widevine DRM.** Qt's bundled Chromium ships without the Widevine
   CDM; Netflix/Spotify/Disney+ playback-blocked pages result. The
   matching codec limits (no H.264/AAC in official Qt wheels) are
   documented in `browser/requirements.txt` / `browser_core/codecs.py`.
3. **WebAuthn/passkeys.** No platform-authenticator integration is
   exposed through Qt WebEngine's public API, so passkey flows that
   Chrome/Edge handle natively cannot complete.

This ADR evaluates whether/when to change engines. **No migration is
approved by this document**; it exists so the decision is made on
trade-offs and costs, not impulse.

## Options

### A. Stay on Qt WebEngine; maximize daily-driver quality (recommended for 11.x)

Keep PySide6 shell; invest in import wizard (bookmarks/history/passwords
via OS keyring — importer exists), session restore reliability, tab
sleeping, downloads/PDF/media polish, Wayland-clean startup.

- *Extensions:* user-script equivalence only (Greasemonkey-style), no store.
- *Widevine/WebAuthn:* remains unavailable. Mitigation is honest UX copy
  ("open in Chrome" affordance), not emulation.
- *Cost:* lowest by an order of magnitude; every existing line of the
  Python core/UI stays. Security-update burden stays with Qt's cadence.
- *Risk:* permanent parity ceiling vs Chrome/Comet/Dia for power users
  whose workflow depends on store extensions or DRM streaming.

### B. CEF (Chromium Embedded Framework)

CEF is a Chromium-based embeddable framework with C/C++ (and limited
Python via cefpython3, effectively unmaintained) bindings.

- *Extensions:* CEF has a Chrome-extension API surface (loading CRX/
  unpacked extensions, `chrome.storage`-subset) — materially better
  than Qt, but not full Web Store parity; MV3 coverage is partial and
  must be validated per-extension.
- *Widevine:* possible with a Google Widevine license + proprietary
  Chromium build (CDN-delivered CDM is Chrome-only; CEF builds ship
  without it by default). Licensing is an owner-held external blocker.
- *WebAuthn:* Chromium's WebAuthn exists under CEF, but platform
  authenticator wiring (Windows Hello / Touch ID / security keys) is
  manual platform work.
- *Cost:* the PySide6 UI layer (main window ≈2,700 lines, AI sidebar,
  dialogs) does not port — CEF Views is C++. Realistic shape: new
  native (C++) or Electron-ish shell reusing the Python core over the
  Control API/CDP. Estimate: several person-months for parity shell,
  plus binding/maintenance risk if Python CEF bindings are chosen.
- *Risk:* two-engine maintenance during migration; CEF/Qt Chromium
  version skew bugs (the 6.12 SIGTRAP class) recur per engine.

### C. Native Chromium fork (e.g. ungoogled-chromium base + custom UI)

- *Extensions/Widevine/WebAuthn:* full Chromium parity is achievable
  (store via Chromium's component model, Widevine with license,
  WebAuthn native).
- *Cost:* person-years. Chromium rebases land every ~2 weeks; a fork
  carries permanent security-rebase burden, build infra (hundreds of
  GB, large CI), and loses the Python velocity that produced the
  current agent/control surface. The existing Python core would
  survive only as an out-of-process service behind CDP/Control API.
- *Risk:* highest. This is a company-scale commitment, not an indie
  milestone.

### D. Electron shell

- *Extensions:* Electron supports loading extensions programmatically
  (session.loadExtension) with improving MV3 support, but **not** the
  Chrome Web Store — users sideload unpacked/CRX builds. Better than
  Qt, short of Chrome parity.
- *Widevine:* Electron's Chromium can play Widevine content under a
  Google license agreement for production apps (owner-held blocker).
- *WebAuthn:* modern Electron≥ (Chromium 120+) supports WebAuthn with
  platform authenticators on Windows/macOS.
- *Cost:* rewrite the shell/UI in TypeScript (the PySide6 UI is lost);
  Python core survives behind CDP (our raw-CDP driver design already
  proves the agent pattern) or the Control API. Installer grows
  (~180–250 MB class), multi-process memory higher, updater story
  must be rebuilt around electron-updater or our signed updater.
  Estimate: several person-months for shell parity; agent/control
  reuse saves real time here vs CEF.

## Criteria matrix (qualitative, 2026-12-31)

| Criterion | A: Qt (stay) | B: CEF | C: Chromium fork | D: Electron |
|---|---|---|---|---|
| Chrome Web Store extensions | ✗ (user scripts only) | ◐ (partial MV3) | ✓ | ◐ (sideload, no store) |
| Widevine DRM | ✗ | ◐ (license + custom build) | ◐ (license) | ◐ (license) |
| WebAuthn/passkeys | ✗ | ◐ (manual wiring) | ✓ | ◐–✓ (modern builds) |
| Reuse of current Python core/UI | ✓ full | ◐ core only | ◐ core only | ◐ core only |
| Maintenance burden | Low (Qt cadence) | Medium–high | Very high (2-wk rebases) | Medium (Electron majors) |
| Time to parity shell | — (already there) | Months | Person-years | Months |
| Installer size | Current | Large | Very large | Large |
| Risk to working browser | None | High during migration | Highest | High during migration |

## Recommendation

1. **Stay on Qt WebEngine for the 11.x line** and maximize daily-driver
   quality (import wizard, session restore, tab sleep/Memory Saver,
   downloads/PDF/media, Wayland). This is the only option that cannot
   regress a working browser.
2. **Gate any engine work on two owner decisions:** (a) is store-extension
   support a release-blocking market requirement? (b) is Widevine
   streaming a supported use case worth the license + build cost?
3. If (a)/(b) become yes, run a **time-boxed Electron spike** (Option D)
   first — it reuses the CDP agent design and Python core with the least
   new native code — and CEF only if the spike shows Electron's
   extension model insufficient. Treat a Chromium fork as out of scope
   unless the project staffs a permanent Chromium maintainer.

## Migration outline (only if approved later)

1. Spike (2–4 weeks): Electron shell loading the dashboard/control UI,
   CDP-driven agent smoke tasks (reuse `live_browser.py` fixtures as
   the acceptance suite), extension sideload test with 2–3 real MV3
   extensions, Widevine test page under license requirements.
2. Shell parity: tabs/windows/downloads/settings bridges over the
   existing Control API (routes already engine-shaped).
3. Data migration: SQLite storage, DPAPI/OS-keyring password blobs and
   the Ed25519-signed updater carry over unchanged (all engine-neutral).
4. Cutover behind a flag with the Qt build still shipped, measured by
   the live eval suites before defaulting.

## Consequences of staying (accepted limits, stated honestly)

- No Chrome Web Store; power users needing store extensions will keep
  a second browser for those workflows.
- DRM streaming sites will show playback errors; surface this in-app
  instead of letting it look broken.
- Passkey-only sites cannot complete WebAuthn flows in LuckyD Browser.
