# LuckyD on Linux and macOS

LuckyD's packaged installer is Windows 10/11 x64. The browser and coding
agent also run from source on Linux, and the coding-agent CLI (plain Python)
runs on macOS. There is no packaged Mac/Linux release yet — these are the
supported source setups.

## Linux (Linux Mint / Ubuntu / Debian) — one command

```bash
git clone https://github.com/Dylanchess0320/LuckyD-Browser.git
cd LuckyD-Browser
bash install-linux.sh
```

Or without cloning first:

```bash
curl -fsSL https://raw.githubusercontent.com/Dylanchess0320/LuckyD-Browser/main/install-linux.sh | bash
```

What it does:

- Installs the Qt/XCB system libraries, a Python `.venv`, and the browser
  dependencies
- Creates a launcher and desktop shortcuts
- Safe to re-run to update

Options: `--with-ollama` (also installs Ollama and pulls `llama3.2:3b` for
local AI), `--dir PATH`, `--no-deps`, `--no-desktop`, `--uninstall`,
`--help`.

The in-browser terminal uses a POSIX PTY backend on Linux, so shell tools
work the same as on Windows. Agent tools that are easier to set up on Linux
(such as OpenCode) can be pointed at the same repo — LuckyD Code itself is
plain Python 3.10–3.12.

Troubleshooting:

- **Black/blank window on Wayland:** log in with an X11/Cinnamon session, or
  run with `QT_QPA_PLATFORM=xcb`.
- **Missing Qt libraries:** re-run `bash install-linux.sh` without
  `--no-deps` so it reinstalls the system packages.
- **Update:** `git pull && bash install-linux.sh`.

## macOS — tutorial (source setup)

No packaged `.dmg` yet. The coding-agent CLI runs today; the full browser
is experimental on Mac.

1. Install Python 3.10–3.12 (python.org or `brew install python@3.12`) and
   Git (`xcode-select --install`).
2. Clone and set up:

   ```bash
   git clone https://github.com/Dylanchess0320/LuckyD-Browser.git
   cd LuckyD-Browser
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   pip install -r browser/requirements.txt
   ```

3. Run the coding agent:

   ```bash
   python main.py
   ```

4. Try the browser (experimental):

   ```bash
   python -m browser
   ```

   If Qt WebEngine fails to load, install the matching PySide6 wheel for
   your Python version and retry; Apple Silicon needs an arm64 Python.

5. Local AI (optional): install Ollama from ollama.com, then
   `ollama pull llama3.2:3b`. LuckyD's picker finds installed models
   automatically. You can also use your own API keys / free gateways —
   no account is required to start.

Notes:

- Gatekeeper may warn about unsigned binaries built from source; building
  and running locally avoids the quarantine prompt.
- The Electron UI shell (`apps/luckyd-ui`) builds cross-platform:
  `cd apps/luckyd-ui && npm install && npm run build`, then
  `npx electron .` for a dev run. `electron-builder` targets for
  `--mac`/`--linux` are configured but not part of the official release
  yet.
