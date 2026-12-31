# LuckyD Architecture

Two products, one repo, one trust model: local-first AI with receipts.
LuckyD Code is the coding agent; LuckyD Browser is the daily-driver
browser with its own AI sidebar. They share providers, credentials, and
the Trust Kit, and talk to each other over a loopback-only Control API.

```mermaid
flowchart LR
    subgraph Code["LuckyD Code (CLI / HQ web server)"]
        CLI["main.py + cli/doctor.py<br/>entry, REPL, doctor"]
        LOOP["core/agent_loop.py<br/>turn runner, tools, verify loop"]
        TOOLS["tools/<br/>file, bash, git, browser, LSP..."]
        LLM["llm/ + core/llm_client.py<br/>providers, rotation, cost tracker"]
        CLI --> LOOP --> TOOLS
        LOOP --> LLM
    end

    subgraph Browser["LuckyD Browser (Qt WebEngine shell)"]
        UI["browser/browser_ui/<br/>main window, AI sidebar, dialogs"]
        CORE["browser/browser_core/<br/>agent, control server, storage,<br/>importer, updater, sync bundle"]
        UI --> CORE
    end

    subgraph Trust["Trust Kit (both products)"]
        APPROVE["Approval gates<br/>agent.approval_request_for<br/>core approval hooks"]
        SANDBOX["OS sandbox tiers<br/>core/code_sandbox.py<br/>bubblewrap / fallback"]
        FENCE["Prompt-injection fencing<br/>PAGE_DATA blocks, innerText-only"]
        AUTH["Loopback auth<br/>Bearer token file, Origin checks"]
        CREDS["Credentials<br/>DPAPI / OS keyring, env keys"]
        AUDIT["Audit + checkpoints<br/>undo stacks, session journals"]
    end

    LOOP -.-> APPROVE
    TOOLS -.-> SANDBOX
    CORE -.-> APPROVE
    CORE -.-> FENCE
    CORE -.-> AUTH
    CORE -.-> CREDS
    LOOP -.-> AUDIT
    CORE -.-> AUDIT

    LLM -->|provider APIs / local Ollama| EXT["Cloud providers · Ollama (loopback)"]
    CORE -->|CDP :9222 loopback| ENG["Qt WebEngine (Chromium)"]
    CODE2["VS Code extension"] -->|spawns main.py --json| CLI
    HS["web_server.py (HQ)"] --> LOOP
    CTRL["Control API :9777<br/>127.0.0.1 + Bearer"] --> CORE
```

## Components

### LuckyD Code

- `main.py` — entry point, REPL, subcommand dispatch; `cli/doctor.py`
  owns `lucky-code doctor` diagnostics (providers, sandbox tier,
  hardware-aware local-model advice, Ollama server probe).
- `core/agent_loop.py` — the turn runner: LLM → tool calls → results,
  with post-edit verify loop (`core/verify_loop.py`: ruff + mypy +
  affected tests), checkpoints (`core/checkpoint.py`), and cost
  tracking (`llm/__init__.py:CostTracker`).
- `tools/` — registry of agent tools (file ops with atomic writes +
  diffs, bash with blocklist/allowlist gates in `sandbox.py`,
  git, browser control, LSP, …). Untrusted-code execution goes through
  `core/code_sandbox.py` (AST gate + bubblewrap OS isolation where
  available; honest `restricted-fallback` otherwise).
- `llm/` + `core/providers.py` — provider resolution (configured key,
  free rotation, local Ollama), streaming client, retry/rotation.

### LuckyD Browser

- `browser/browser_ui/` — PySide6/Qt WebEngine shell: main window,
  AI sidebar, dialogs. Engine strategy: see `docs/ADR_BROWSER_ENGINE.md`.
- `browser/browser_core/agent.py` — autonomous tab agent: snapshot
  (shadow-DOM + same-origin-iframe piercing, cross-origin frames
  reported), actions (click/dblclick/hover/drag/type incl.
  contenteditable, combos, select, upload via CDP), step timeline,
  findings journal with page citations.
- `browser/browser_core/cdp_driver.py` — same interface over raw CDP:
  trusted Input events for React/Vue, coords across frames, file
  upload, Set-of-Mark screenshots. Loopback-only endpoints enforced.
- `browser/browser_core/control_server.py` — loopback Control API
  (`127.0.0.1:9777`, Bearer token from the per-user token file):
  `/status`, `/tabs`, `/snapshot`, `/act`, `/eval`, `/undo`, tab ops,
  mesh/terminal surfaces. Route catalog: `control_routes.py`.
- `browser/browser_core/storage.py` — SQLite history/bookmarks/logins;
  passwords encrypted with DPAPI (Windows) or OS-keyring AES-GCM
  (Linux/macOS). `sync_bundle.py` exports/imports zero-knowledge
  encrypted bundles (scrypt + AES-GCM) for user-owned storage.
- `browser/browser_core/updater.py` — GitHub-release updater: HTTPS +
  SHA-256 always, detached Ed25519 signature verification (fail-closed)
  when a release ships `.sig` and a public key is pinned.

### Trust Kit (shared)

- **Approvals:** `approval_request_for` classifies consequential
  actions (destructive labels, cross-origin navigations, all typing,
  uploads, tab closes) and asks a human; invisible-label (aria/alt)
  spoofs never earn read-only exemptions. No approver wired = deny.
- **Sandbox tiers:** `sandbox_status()` reports `os-isolated`
  (bubblewrap) vs `restricted-fallback` per platform/result — fallback
  is always surfaced, never hidden. macOS Seatbelt / Windows Job
  Objects wrappers are not yet implemented and say so.
- **Fencing:** page-derived content (URL, title, elements, text,
  dialogs) enters prompts inside `<PAGE_DATA>` blocks labelled
  untrusted; snapshot text uses `innerText` (hidden payloads excluded).
- **Loopback auth:** Control/HQ servers bind loopback only and require
  a per-install Bearer token (0600 token files); Origin checks reject
  cross-origin browser requests.
- **Receipts:** checkpoint undo stacks, agent step timelines, findings
  journals with visited-page citations, audit hooks on tool execution.

### Companion surfaces

- `web_server.py` / `web_auth.py` — HQ web UI over the same agent loop,
  token-authenticated.
- `vscode-extension/` — chat panel spawning `main.py --json`, with
  diff rendering, test-run and checkpoint-revert commands.
- `tests/evals/live_coding.py`, `tests/evals/live_browser.py` — opt-in
  live-LLM / live-browser eval suites (`LUCKYD_LIVE_EVAL=1`), strictly
  separated from the deterministic scripted baseline in
  `docs/coding_eval_baseline.json`.
