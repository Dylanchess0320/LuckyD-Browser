# Getting Started

> **New in 10.4.0:** provider-credit honesty — a Cline HTTP 402 records a
> 24-hour marker in `~/.luckyd/cline_credit_state.json`, auto-selection
> skips Cline while valid, and the provider list shows an exhausted
> indicator (clear it with `lucky-code providers --clear-credit-state`).

>
> **New in 10.2.1:** cleaner home dashboard (AI preset chips removed),
> Ask Lucky reliability fixes, and LuckyD HQ auto-rotation to a working AI
> model when the configured one is retired or down.
>
> **New in 10.2.0 (Performance + hardening):** async non-blocking agent
> tools, command-injection hardening, Windows-safe process execution, green
> everywhere, and Agent 1 + Agent 2 unified on LuckyD Code v10.2.0.
>
> **New in 10.1.0 (Google AI Pro edition):** OpenCode is back in the Agent Mesh
> (keyed via `OPENCODE_API_KEY`), Gemini models refreshed, Nano Banana image
> generation + Veo 3.1 video generation through the Gemini API, and one-command
> backup to the 2TB Google Drive.
>
> **New in 9.9.0:** anti-block hardening — the installer no longer uses
> `-ExecutionPolicy Bypass` (the #1 behavioral red flag for tools like
> Halcyon), every release now ships a portable ZIP (`LuckyDBrowser-Portable-9.9.0.zip`)
> for locked-down PCs, and code signing is wired into the build (unsigned
> until a certificate is provided — free for open source via SignPath).
>
> **New in 9.8.0:** Zen retired, Cline is the free default — plus goals
> (`/goal`) with token budgets, mid-run steering (`/steer`) and follow-up
> queue (`/btw`), plugins (`lucky-code plugin`), custom providers
> (`lucky-code custom-provider`), ACP stdio server (`lucky-code --acp`),
> MiniMax Code (`mcode`) + media (`mmx`) in the Agent Mesh and as agent
> tools, deep research on the assistant's connected providers via the
> bridge, and Google-CAPTCHA-proof browsing (DDG default).
>
> **New in 9.6.0:** honest Deep Research (engine chip, fail-fast keys,
> evidence, honest cancel) + opt-in `muse-spark` contributor tier
> (`/contributor on`).
>
> **New in 9.5.0:** agent terminal crash fix — a malformed Bash tool call can no
> longer kill the terminal session (error result instead).

## Requirements

- **Windows 10/11 x64** — LuckyD Browser is a Windows desktop app
- No admin rights needed — the installer is per-user
- ~2 GB extra if you want the free local AI bundle (Ollama + `llama3.2:3b`)

## Install the browser

1. Download [**LuckyDBrowserSetup-11.3.3.exe**](https://github.com/Dylanchess0320/LuckyD-Browser/releases/download/v11.3.3/LuckyDBrowserSetup-11.3.3.exe)
2. Run it — installs to `%LOCALAPPDATA%\Programs\LuckyDBrowser`
3. Optional: run `ollama_setup.ps1` from the install folder for free offline AI (Ollama + `llama3.2:3b`, ~2 GB one-time download)

Silent install for scripts and fleets:

```powershell
LuckyDBrowserSetup-11.3.3.exe /VERYSILENT /NORESTART
```

## First launch in 60 seconds

| Step | Do this |
|---|---|
| Open the AI sidebar | `Ctrl+Shift+A` — chat works offline with the local model |
| Summarize any page | `Ctrl+Shift+U` or the ✨ toolbar button |
| Try Deep Research | `Ctrl+Shift+R` — ask a hard question, get a cited report |
| Open a terminal | `` Ctrl+` `` — a real ConPTY shell, in a tab |
| Meet the coding agent | `Ctrl+Shift+H` — the full agent HQ in a tab |
| Command palette | `Ctrl+K` — every action, fuzzy-searchable |

## Bring your own keys (optional)

Local Ollama is the default and needs nothing. To use cloud models, add keys in Settings — supported providers:

Gemini · Groq · DeepSeek · OpenAI · Anthropic · Z.ai · OpenRouter · Cline · OpenCode

Prompts only leave your machine when *you* pick a cloud provider.

## Build from source

```powershell
git clone https://github.com/Dylanchess0320/LuckyD-Browser.git
cd LuckyD-Browser
pip install -r browser\requirements.txt
browser\run_browser.bat

# Shareable installer (needs Inno Setup 6)
powershell -NoProfile -ExecutionPolicy Bypass -File browser\installer\build_installer.ps1
# → browser\installer\output\LuckyDBrowserSetup-11.3.3.exe
```

## Upgrading

**Help → Check for Updates** checks GitHub releases and, on the frozen Windows build, downloads and runs the installer silently before relaunching; your profile, settings, and workspaces carry over. You can also turn the startup check on/off in **Settings → Updates**, or install a new `LuckyDBrowserSetup-11.3.3.exe` right over your existing install.

Next: [Features →](features.md)
