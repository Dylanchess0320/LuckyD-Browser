# LuckyD Browser v10.9.7 - Release Notes

> **The stability release: the ad blocker can no longer take the browser
> down with it.**

**[`LuckyDBrowserSetup-10.9.7.exe`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.9.7/LuckyDBrowserSetup-10.9.7.exe)** - Windows 10/11 x64 - per-user install - no admin needed

**[`LuckyDBrowser-Portable-10.9.7.zip`](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v10.9.7/LuckyDBrowser-Portable-10.9.7.zip)** - unzip and run, for locked-down PCs.

---

## What's new in 10.9.7

### The search-result crash is fixed

The known `0x80000003` crash on some search result pages came from the
ad/tracker interceptor cancelling a **top-level navigation**. Sponsored
search links frequently go through a redirect chain, and cancelling the
main-frame request in that chain could trip a fatal Qt WebEngine check and
terminate the entire browser process - taking every tab with it.

The interceptor now never cancels a main-frame navigation. Requests for
images, scripts, frames, and other subresources are still filtered exactly
as before, so ad blocking keeps working; the browser just no longer risks
its own life to block a document load.

### Full 10.9.7 version unification

Browser, installer, in-browser terminal HUD, LuckyD Code REPL, ACP server,
web harness, package metadata, and docs all report **10.9.7**. The version
shown in the title bar, the terminal, and the installer now match the tag.

### Everything from 10.9.6, included

- **Crashed-tab recovery** - after a URL crashes repeatedly in 60 seconds, a
  native overlay with a Reload button replaces the retry loop.
- **HTTPS-Only fallback** - a one-time HTTP fallback when an upgraded
  navigation fails, instead of a dead end.
- **YouTube fixed** - over-broad ad-block rules that broke the player,
  captions, and playback are gone; real ad blocking remains.
- **Consent pages** - Google and YouTube consent pages are no longer blocked.

### Test and release hygiene

- The version-consistency test now checks docs against the installer this
  build actually produces.
- The browser-use availability test is hermetic: it forces `ImportError`
  instead of depending on what the developer has installed.
- Full suite: **3,588 passed, 29 skipped, 0 failed** at release time.

## Upgrading

Run `LuckyDBrowserSetup-10.9.7.exe` over your existing install - profiles,
tabs, settings, workspaces, and stored keys carry over automatically. The
portable ZIP is the same build with no installer.

## Known limitations

- **Windows 10/11 x64 only** for the browser. The coding-agent CLI is
  cross-platform Python.
- **No Chrome Web Store extensions.** Built-in userscripts are supported
  under Tools -> Extensions.
- **No H.264/AAC decoders** in the bundled Qt WebEngine build, so some
  video and game-audio sites will not play.
- **The installer is not code-signed yet**, so Windows SmartScreen may
  warn. Upgrades are manual (or one-click from the in-app update prompt).
- **Chromium 140** is pinned via PySide6 6.11.3 for rendering stability;
  security patches follow Qt's release cadence.
