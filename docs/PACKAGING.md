# Packaging & release builds

How each artifact is built, and — honestly — which steps need the
owner's machines/credentials. Nothing here is verified by CI; scripts
are syntax-checked recipes unless a step says otherwise.

## Windows (owner build machine — the shipped packages)

The packaged installer is the supported distribution. Build on Windows:

```powershell
# Full release: bump version, build, install locally, publish to GitHub
powershell -NoProfile -ExecutionPolicy RemoteSigned -File browser\installer\release.ps1

# Or step by step:
powershell -NoProfile -ExecutionPolicy RemoteSigned -File browser\installer\build_installer.ps1
```

`build_installer.ps1` steps (see its header): PyInstaller for the HQ
harness exe (`web_server.py`) and the interactive CLI exe (`main.py`),
browser build, Inno Setup (`LuckyDBrowser.iss`). Quick rebuild of the
frozen browser exe your shortcut launches: `rebuild-browser.bat`
(asks a running browser to exit cleanly; never force-kills).

**Signing (owner credentials required — not faked):**

- Authenticode: `browser/installer/sign_binaries.ps1` via SignPath or an
  EV code-signing certificate. Until a certificate is configured,
  SmartScreen warnings are expected; the build prints its unsigned
  status on purpose.
- Updater trust: generate an Ed25519 release keypair (private key stays
  offline/owner-held), pin the *public* key in
  `browser_core/updater.py:RELEASE_SIGNING_PUBLIC_KEY` (or the
  `LUCKYD_RELEASE_PUBKEY` env during rollout), sign each installer and
  upload it as `<installer>.sig` next to the GitHub release asset.
  The updater then verifies before installing and refuses tampered
  downloads; until a key is pinned, releases honestly report
  "unsigned" in their trust status.

## Linux

- Source install (verified path): `bash install-linux.sh`
  (see `docs/CROSS-PLATFORM.md`).
- `.deb` recipe: `packaging/linux/build-deb.sh` (PyInstaller onedir →
  `/opt/luckyd-code` + `/usr/bin` wrapper, `dpkg-deb`; no `fpm` needed).
- AppImage recipe: `packaging/linux/build-appimage.sh` (needs
  `appimagetool`; script fails loudly with install hints when absent).

Both recipes were syntax-verified (`bash -n`) but **not** executed
end-to-end in the dev environment; artifacts are maintainer-built.

## macOS

Source CLI works (`docs/CROSS-PLATFORM.md`). A `.dmg` recipe follows
the Linux shape (PyInstaller `onedir`, then `create-dmg` or
`hdiutil create`), but **notarization requires an Apple Developer ID
certificate and `notarytool` submission by the owner** — unsigned
builds will be Gatekeeper-blocked. Do not ship a `.dmg` without that
step; there is no workaround to document around it.

## Sync bundles (user-side, no build needed)

Encrypted sync bundles (`.luckydsync`, scrypt + AES-GCM) are produced
from inside the browser/admin surfaces via
`browser_core/sync_bundle.py` — local-folder copy or generic HTTPS
PUT/GET to user-owned storage. No LuckyD server exists or is needed.
