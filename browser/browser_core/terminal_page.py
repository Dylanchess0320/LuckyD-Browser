"""HTML for the in-browser LuckyD Code terminal (xterm.js + PTY bridge)."""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path

try:
    from browser_core.page_shell import page_head
except ImportError:  # imported as browser.browser_core.terminal_page
    from browser.browser_core.page_shell import page_head

try:  # same dual-import situation as page_head above
    import browser

    _APP_VERSION = browser.__version__
except ImportError:  # pragma: no cover - last-resort fallback
    _APP_VERSION = "11.2.5"

# Displayed on the Agent 1/2 buttons and tab labels. Prefers the agent CLI's
# own version when set (lucky-code --agent N exports LUCKYD_AGENT_VERSION),
# otherwise tracks the browser release so the header never goes stale.
_AGENT_VERSION = os.environ.get("LUCKYD_AGENT_VERSION", f"v{_APP_VERSION}")

# Vendored xterm assets: browser/browser_core/terminal_page.py → ../assets/terminal
STATIC_DIR = Path(__file__).resolve().parent.parent / "assets" / "terminal"

_WS_HOST = "127.0.0.1"
_WS_PORT = 9881  # must match browser_app's "terminal_port" default


def _system_shell_meta() -> dict[str, tuple[str, str]]:
    """(label, hover-title) for the two system-shell slots on this OS.

    Windows ships PowerShell + cmd.exe. Linux/macOS have neither cmd.exe nor
    PowerShell by default, so those slots run pwsh (PowerShell 7, when it is
    installed) and bash — and are labeled accordingly instead of promising
    shells the OS doesn't have. (The shell *names* "powershell"/"cmd" stay
    the same everywhere: they are the bridge's allowlisted slot ids.)
    """
    if os.name == "nt":
        return {
            "powershell": ("PowerShell", "Plain PowerShell console"),
            "cmd": ("CMD", "Plain cmd.exe console"),
        }
    import shutil

    has_pwsh = bool(shutil.which("pwsh") or shutil.which("powershell"))
    return {
        "powershell": (
            "pwsh" if has_pwsh else "Terminal",
            "PowerShell 7 (pwsh) console"
            if has_pwsh
            else "Terminal (bash) — install PowerShell 7 as `pwsh` for PowerShell",
        ),
        "cmd": ("Bash", "Bash terminal"),
    }


_SYS_SHELL_META = _system_shell_meta()

# Keep in sync with terminal_server.SHELLS (allowlist lives there).
_SHELL_LABELS = {
    "agent": f"Agent 1 (LuckyD Code {_AGENT_VERSION})",
    "agent2": f"Agent 2 (LuckyD Code {_AGENT_VERSION})",
    "powershell": _SYS_SHELL_META["powershell"][0],
    "cmd": _SYS_SHELL_META["cmd"][0],
    "mesh-agy": "Antigravity",
    "mesh-antigravity": "Antigravity",
    "agy": "Antigravity",
    "antigravity": "Antigravity",
    "mesh-hermes": "Hermes",
    "mesh-grok": "Grok",
    "grok": "Grok",
    "mesh-muse": "Muse Code",
    "muse": "Muse Code",
    "mesh-cline": "Cline",
    "cline": "Cline",
    "mesh-jules": "Jules",
    "jules": "Jules",
    "mesh-aider": "Aider",
    "aider": "Aider",
}


# Agent Mesh dock — the CLIs wired in via terminal_server.MESH_SHELLS, shown
# as an agent picker in the terminal tab. (shell, label, emoji, accent, blurb)
# Dylan 2026-09-14: DeepSeek (mesh-dsh) and Muse Spark removed — Muse Code stays.
# 9.4: Gemini CLI dropped in favor of Antigravity (agy) for plan/build stages;
# Cline CLI kept (free rotating FREE models) — both work in Agent 1 + Agent 2.
# OpenCode (mesh-opencode) rides alongside MiniMax Code (mcode).
# 10.1: Google Jules (mesh-jules) joins them — async cloud coder.
_MESH_AGENTS = {
    "mesh-agy": ("Antigravity", "🛸", "#38bdf8", "Google DeepMind · AGY"),
    "mesh-claude": ("Claude", "🟠", "#d97706", "Anthropic · architect"),
    "mesh-codex": ("Codex", "🟢", "#10b981", "OpenAI · builder"),
    "mesh-copilot": ("Copilot", "⚫", "#8b9bb4", "GitHub · reviewer"),
    "mesh-qwen": ("Qwen", "🟣", "#a855f7", "Qwen · test writer"),
    "mesh-opencode": ("OpenCode", "🔵", "#3b82f6", "Anomaly · implementer"),
    "mesh-mcode": ("MiniMax Code", "🟥", "#ef4444", "MiniMax · implementer"),
    "mesh-cline": ("Cline", "🟡", "#eab308", "autonomous builder · free tier"),
    "mesh-openclaw": ("OpenClaw", "🦞", "#ef4444", "100+ skills"),
    "mesh-hermes": ("Hermes", "⚕", "#fb923c", "Nous Research · self-improving"),
    "mesh-pi": ("Pi", "⚪", "#94a3b8", "minimal toolkit"),
    "mesh-grok": ("Grok", "𝕏", "#f1f5f9", "xAI · builder"),
    "mesh-muse": ("Muse Code", "Ⓜ️", "#0082fb", "Meta · native via WSL Ubuntu"),
    "mesh-jules": ("Jules", "☁️", "#34a853", "Google · async coder"),
    # 2026-09-24: Aider — open-source git-native pair programmer.
    "mesh-aider": ("Aider", "⌨️", "#a3e635", "Aider · git-native pair programmer"),
}

# Billing/auth tier per Agent Mesh backend ("free" | "keyed" | "credit-billed").
# Kept in sync with terminal_server.MESH_BACKEND_SPECS.
_MESH_TIERS: dict[str, str] = {
    "mesh-agy": "free",
    "mesh-claude": "credit-billed",
    "mesh-codex": "credit-billed",
    "mesh-copilot": "credit-billed",
    "mesh-qwen": "free",
    "mesh-opencode": "keyed",
    "mesh-mcode": "keyed",
    "mesh-cline": "credit-billed",
    "mesh-openclaw": "free",
    "mesh-hermes": "free",
    "mesh-pi": "free",
    "mesh-grok": "keyed",
    "mesh-muse": "keyed",
    "mesh-jules": "free",
    "mesh-aider": "keyed",
}


def _mesh_available() -> dict:
    """Which mesh agent CLIs are installed (probed via terminal_server)."""
    try:
        from browser_core import terminal_server

        return terminal_server.mesh_shells_available()
    except Exception:
        return {}


def _mesh_dock_html() -> str:
    """Render the Agent Mesh dock: one chip per agent, dimmed when the CLI
    isn't installed (clicking it explains how to install via `mesh install`)."""
    avail = _mesh_available()
    chips = []
    for shell, (label, emoji, color, blurb) in _MESH_AGENTS.items():
        ok = avail.get(shell, False)
        cls = "chip" + (" on" if ok else " off")
        state = "ready" if ok else "not installed"
        tier = _MESH_TIERS.get(shell, "keyed")
        chips.append(
            f'<button class="{cls}" data-sh="{shell}" data-avail="{str(ok).lower()}" '
            f'data-tier="{tier}" style="--ac:{color}" '
            f'title="{label} — {blurb} [{tier}] ({state})">'
            f'<span class="ce">{emoji}</span>{label}</button>'
        )
    return (
        '<div id="meshdock"><div id="meshhead"><span class="mh-t">◈ MULTI AGENT TERMINAL</span>'
        '<span class="mh-s">pick an agent — each gets its own live PTY session · '
        "tiers: free · keyed · credit-billed</span></div>"
        '<div id="meshchips">' + "".join(chips) + "</div></div>"
    )


def _mesh_dock_css() -> str:
    return (
        "#meshdock{position:fixed;top:37px;left:0;right:0;z-index:50;"
        "background:var(--ld-panel);"
        "border-bottom:1px solid var(--ld-border);padding:10px 14px 12px}"
        "#meshhead{display:flex;align-items:baseline;gap:10px;margin-bottom:9px}"
        "#meshhead .mh-t{color:var(--ld-text);letter-spacing:.14em;font-size:12px;font-weight:800}"
        "#meshhead .mh-s{color:var(--ld-faint);font-size:11px;font-weight:500}"
        "#meshchips{display:flex;flex-wrap:wrap;gap:8px}"
        ".chip{display:flex;align-items:center;gap:7px;padding:6px 12px;border-radius:999px;"
        "border:1px solid var(--ld-border);background:var(--ld-panel);color:var(--ld-text);cursor:pointer;"
        "font:600 12px/1 system-ui,Segoe UI,Arial;transition:all .15s ease}"
        ".chip .ce{font-size:13px}"
        ".chip::after{content:attr(data-tier);font-size:9px;font-weight:600;padding:2px 5px;"
        "border-radius:999px;letter-spacing:.02em;opacity:.78;"
        "background:color-mix(in srgb,var(--ld-border) 60%,transparent);color:var(--ld-muted)}"
        '.chip[data-tier="free"]::after{color:var(--ld-ok)}'
        ".chip:hover{border-color:var(--ac);transform:translateY(-1px);"
        "box-shadow:0 4px 14px rgba(0,0,0,.4)}"
        ".chip.on{border-color:color-mix(in srgb,var(--ac) 55%,transparent)}"
        ".chip.sel,.chip.on:active{border-color:var(--ac);color:#fff;"
        "background:color-mix(in srgb,var(--ac) 18%,var(--ld-panel));"
        "box-shadow:0 0 12px color-mix(in srgb,var(--ac) 35%,transparent)}"
        ".chip.off{opacity:.42}.chip.off:hover{opacity:.75}"
    )


def terminal_html(settings=None, shell: str = "agent") -> str:
    """The terminal tab page. Connects to the PTY bridge over WebSocket.

    Honors the browser's ``terminal_port`` setting so the page always dials
    the same port the WS->PTY bridge actually bound (default 9881). ``shell``
    picks the spawned process — the agent CLI, PowerShell, or CMD; every tab
    gets its own independent ConPTY session, so terminals multiply freely.
    """
    port = _WS_PORT
    if settings is not None:
        with contextlib.suppress(TypeError, ValueError, AttributeError):
            port = int(settings.get("terminal_port", _WS_PORT) or _WS_PORT)
    shell = (shell or "agent").strip().lower()
    labels = dict(_SHELL_LABELS)
    labels.update({name: meta[0] for name, meta in _MESH_AGENTS.items()})
    if shell not in labels:
        shell = "agent"
    return (
        _HTML.replace("__WS_URL__", f"ws://{_WS_HOST}:{port}")
        .replace("__SHELL__", shell)
        .replace("__AGENT_VERSION__", _AGENT_VERSION)
        .replace("__PS_LABEL__", _SYS_SHELL_META["powershell"][0])
        .replace("__PS_TITLE__", _SYS_SHELL_META["powershell"][1])
        .replace("__CMD_LABEL__", _SYS_SHELL_META["cmd"][0])
        .replace("__CMD_TITLE__", _SYS_SHELL_META["cmd"][1])
        .replace("__MESH_CSS__", _mesh_dock_css())
        .replace("__MESH_DOCK__", _mesh_dock_html())
        .replace("__MESH_META__", json.dumps({k: v[0] for k, v in _MESH_AGENTS.items()}))
    )


def mesh_html() -> str:
    """Four live, independent terminal sessions in one Agent Mesh workspace.

    Each pane is the same authenticated terminal page used by a normal
    terminal tab, so every session receives its own WebSocket and ConPTY.
    Keeping the renderer in an iframe avoids a fragile second xterm bridge
    and means the one-terminal and mesh experiences stay feature-identical.

    Authentication uses the HttpOnly session cookie (4.0) — no token is
    embedded in the page.
    """
    return _MESH_HTML.replace("__PS_LABEL__", _SYS_SHELL_META["powershell"][0]).replace(
        "__CMD_LABEL__", _SYS_SHELL_META["cmd"][0]
    )


# Shortcuts the terminal page itself documents (the hint bar and the
# right-click menu) — only existing shortcuts are listed.
_TERM_SHORTCUTS = [
    ("Ctrl+Shift+C", "Copy the terminal selection"),
    ("Ctrl+Shift+V", "Paste from the clipboard"),
    ("Ctrl+Insert / Shift+Insert", "Copy / paste"),
    ("Right-click", "Open the context menu"),
    ("Esc", "Close the context menu"),
]

_TERM_CSS = r"""  html,body{margin:0;height:100%;background:var(--ld-window);overflow:hidden}
  #bar{display:flex;align-items:center;gap:10px;padding:8px 14px;
       background:var(--ld-panel);border-bottom:1px solid var(--ld-border);
       font:600 13px/1 system-ui,Segoe UI,Arial;color:var(--ld-text)}
  #bar .dot{width:9px;height:9px;border-radius:50%;background:var(--ld-muted);flex:0 0 auto}
  #bar .dot.on{background:var(--ld-ok)}
  #bar .dot.off{background:var(--ld-danger)}
  #status{color:var(--ld-muted);font-weight:500;font-size:12px}
  #hint{margin-left:auto;color:var(--ld-faint);font-weight:500;font-size:11px}
  #wrap{position:absolute;top:37px;left:0;right:0;bottom:0;padding:6px 4px}
  body.has-mesh #wrap{top:calc(37px + var(--dockh,110px))}
  /* Embed mode (Multi Agent Terminal panes): the pane supplies its own
     header, so the terminal's bar + agent dock hide and the xterm gets
     the full pane — four readable terminals instead of four chrome
     stacks (Dylan 2026-10-22). */
  body.embed #bar{display:none}
  body.embed #meshdock{display:none}
  body.embed #wrap{top:0;padding:2px}
  #term{height:100%}
  #menu{position:fixed;z-index:99;min-width:200px;background:var(--ld-panel);
        border:1px solid var(--ld-border);border-radius:var(--ld-r-sm);padding:4px;display:none;
        box-shadow:var(--ld-sh-2);
        font:500 13px/1.4 system-ui,Segoe UI,Arial;color:var(--ld-text)}
  #menu .mi{display:flex;justify-content:space-between;gap:18px;padding:6px 10px;
        border-radius:5px;cursor:default;white-space:nowrap}
  #menu .mi:hover{background:var(--ld-border)}
  #menu .mi.off{opacity:.38;pointer-events:none}
  #menu .mi span{color:var(--ld-muted);font-size:11px}
  #menu .sep{height:1px;background:var(--ld-border);margin:4px 6px}
  .sh{border:1px solid var(--ld-border);background:transparent;color:var(--ld-muted);
      font:600 11px/1 system-ui;padding:4px 10px;border-radius:6px;cursor:pointer}
  .sh:hover{color:var(--ld-text);border-color:color-mix(in srgb, var(--ld-border) 55%, var(--ld-text))}
  .sh.on{color:var(--ld-ok);border-color:var(--ld-ok);
      background:color-mix(in srgb, var(--ld-ok) 8%, transparent)}
  #provider-label{font:600 11px/1 system-ui;color:var(--ld-muted);white-space:nowrap}
  #provider-select{border:1px solid var(--ld-border);background:var(--ld-panel);color:var(--ld-text);
      font:600 11px/1 system-ui;padding:4px 6px;border-radius:6px;cursor:pointer;max-width:160px}
  #provider-select:disabled{opacity:.5;cursor:wait}
  __MESH_CSS__
"""

_TERM_BODY = """<body>
<div id="bar"><span id="dot" class="dot"></span><b id="title">&#9000; Terminal</b>
  <button class="sh" data-sh="agent" title="LuckyD Code __AGENT_VERSION__ Nuitka Agent CLI (Agent 1)">Agent 1 (__AGENT_VERSION__)</button>
  <button class="sh" data-sh="agent2" title="LuckyD Code __AGENT_VERSION__ Standalone Agent CLI (Agent 2)">Agent 2 (__AGENT_VERSION__)</button>
  <button class="sh" data-sh="powershell" title="__PS_TITLE__">__PS_LABEL__</button>
  <button class="sh" data-sh="cmd" title="__CMD_TITLE__">__CMD_LABEL__</button>
  <label id="provider-label" for="provider-select" title="Which AI provider the Agent terminal (Agent 1/2) runs on. Same pick as the AI Assistant sidebar and Chat page. Changing it starts a new Agent session on that provider; resume your old conversation with /resume. PowerShell/CMD tabs are unaffected.">AI&nbsp;provider:</label>
  <select id="provider-select" aria-label="AI provider for the Agent terminal" title="Which AI provider the Agent terminal (Agent 1/2) runs on. Same pick as the AI Assistant sidebar and Chat page. Changing it starts a new Agent session on that provider; resume your old conversation with /resume. PowerShell/CMD tabs are unaffected."><option value="auto">Provider: Auto</option></select>
  <span id="status">connecting&hellip;</span>
  <span id="hint">Ctrl+Shift+C copy &middot; Ctrl+Shift+V paste &middot; right-click for menu</span></div>
__MESH_DOCK__
<div id="wrap"><div id="term"></div></div>
<div id="menu">
  <div class="mi" data-a="copy">Copy <span>Ctrl+Shift+C</span></div>
  <div class="mi" data-a="paste">Paste <span>Ctrl+Shift+V</span></div>
  <div class="sep"></div>
  <div class="mi" data-a="selall">Select All</div>
  <div class="mi" data-a="clear">Clear</div>
</div>
<script src="/static/terminal/xterm.js"></script>
<script src="/static/terminal/xterm-addon-fit.js"></script>
<script>
const WS_URL = "__WS_URL__";
let SHELL = "__SHELL__";
const EMBED = new URLSearchParams(location.search).get('embed') === '1';
if (EMBED) document.body.classList.add('embed');
const S_CORE = {agent:'Agent 1 (__AGENT_VERSION__)', agent2:'Agent 2 (__AGENT_VERSION__)', powershell:'__PS_LABEL__', cmd:'__CMD_LABEL__', cline:'Cline'};
const MESH_META = __MESH_META__;
const SHELL_LABELS = Object.assign({}, S_CORE, MESH_META);
const dot = document.getElementById('dot');
const statusEl = document.getElementById('status');
const titleEl = document.getElementById('title');
function paintShell(){
  document.querySelectorAll('.sh').forEach(b =>
    b.classList.toggle('on', b.dataset.sh === SHELL));
  document.querySelectorAll('.chip').forEach(c =>
    c.classList.toggle('sel', c.dataset.sh === SHELL));
  const label = SHELL_LABELS[SHELL] || 'Agent';
  titleEl.innerHTML = '&#9000; Terminal — ' + label;
  document.title = 'Terminal — ' + label;
}
function reconnect(){
  // Drop the current PTY session and dial a fresh one — the new agent
  // boots with the current shared provider pick in its environment.
  try { if (ws) ws.onclose = null, ws.close(); } catch(e) {}
  retry = 0;
  term.reset();
  connect();
}
function switchShell(name){
  if (!SHELL_LABELS[name] || name === SHELL) return;
  SHELL = name;  // reconnect spawns a fresh, independent PTY for the shell
  paintShell();
  reconnect();
}
document.querySelectorAll('.sh').forEach(b =>
  b.addEventListener('click', () => switchShell(b.dataset.sh)));
// Agent Mesh chips: installed agents switch shells; missing ones explain how
// to install instead of spawning a dead PTY.
document.querySelectorAll('.chip').forEach(c =>
  c.addEventListener('click', () => {
    if (c.dataset.avail === 'true') { switchShell(c.dataset.sh); }
    else flash((c.textContent.trim() || 'Agent') + ' is not installed — run: mesh install ' + c.dataset.sh.replace('mesh-',''));
  }));
const dock = document.getElementById('meshdock');
if (dock) {
  document.body.classList.add('has-mesh');
  const setDockH = () => document.body.style.setProperty('--dockh', dock.offsetHeight + 'px');
  setDockH();
  if (typeof ResizeObserver !== 'undefined')
    new ResizeObserver(() => { setDockH(); setTimeout(refit, 30); }).observe(dock);
}
// ── one-tap provider switching (Hub slice 8) ──────────────────────
// The same shared ai_provider pick as the Chat page (slice 2): the
// picker lists the providers /chat/state reports; one change pins the
// pick (POST /chat/provider, persisted server-side so it survives
// restart), and an Agent session respawns on the new provider. Other
// shells keep their session — the pick still applies the next time an
// Agent session starts.
async function api(path, body){
  const opt = body ? {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)} : {};
  const r = await fetch(path, opt);
  return r.json();
}
function renderProviders(p){
  const sel = document.getElementById('provider-select');
  if (!p || !sel) return;
  const current = p.current || 'auto';
  sel.innerHTML = '';
  const auto = document.createElement('option');
  auto.value = 'auto'; auto.textContent = 'Provider: Auto' + (p.default ? ' (' + p.default + ')' : '');
  sel.appendChild(auto);
  for (const name of (p.available || [])) {
    const o = document.createElement('option');
    o.value = name; o.textContent = 'Provider: ' + name;
    sel.appendChild(o);
  }
  // The server is the source of truth: a pinned provider that is no
  // longer available falls back to Auto in the picker (the pin itself
  // is only cleared by picking Auto or another provider).
  sel.value = Array.from(sel.options).some(o => o.value === current) ? current : 'auto';
}
async function loadProviders(){
  try { const s = await api('/chat/state'); if (s.providers) renderProviders(s.providers); } catch (_) {}
}
document.getElementById('provider-select').addEventListener('change', async ev => {
  const sel = ev.target; sel.disabled = true;
  try {
    const r = await api('/chat/provider', {provider: sel.value});
    if (r.state === 'ok' && r.providers) {
      renderProviders(r.providers);
      if (SHELL === 'agent' || SHELL === 'agent2') {
        flash('switched to ' + r.providers.current + ' — new Agent session');
        reconnect();
      } else {
        flash('provider saved — applies to new Agent sessions');
      }
    } else { await loadProviders(); }
  } catch (_) { await loadProviders(); }
  sel.disabled = false;
});
loadProviders();
paintShell();
const term = new Terminal({
  cursorBlink: true, convertEol: false, fontSize: EMBED ? 13 : 14,
  fontFamily: 'Cascadia Mono, Consolas, "Courier New", monospace',
  scrollback: 5000, allowProposedApi: true,
  theme: { background:'#0b0f16', foreground:'#e2e8f0', cursor:'#00e5ff',
           selectionBackground:'#264f78' }
});
const fit = new FitAddon.FitAddon();
term.loadAddon(fit);
term.open(document.getElementById('term'));
function refit(){
  try { fit.fit(); } catch(e) {}
  if (ws && ws.readyState === 1)
    ws.send(JSON.stringify({type:'resize', cols:term.cols, rows:term.rows}));
}
window.addEventListener('resize', refit);
let ws = null, retry = 0, termToken = '', connectSeq = 0;
function setState(cls, msg){ dot.className = 'dot ' + cls; statusEl.textContent = msg; }
async function fetchTermToken(){
  // Same-origin request to the control server: the browser's auth
  // interceptor attaches the credential; no token is embedded in this page.
  if (termToken) return termToken;
  try {
    const r = await fetch('/terminal-token', {credentials: 'same-origin'});
    if (!r.ok) return '';
    const j = await r.json();
    termToken = String((j && j.token) || '');
  } catch (e) { termToken = ''; }
  return termToken;
}
function connect(){
  setState('', 'connecting…');
  const seq = ++connectSeq;
  fetchTermToken().then(token => {
    if (seq !== connectSeq) return;
    // Advertise real dimensions so the bridge spawns the PTY at the right
    // size. Auth rides a WebSocket subprotocol entry (browsers cannot set
    // custom WS headers, and cookies ignore ports) — never the URL.
    const base = WS_URL + '?cols=' + term.cols + '&rows=' + term.rows + '&shell=' + SHELL;
    ws = token ? new WebSocket(base, ['luckyd-term.' + token]) : new WebSocket(base);
    ws.onopen = () => { retry = 0; setState('on', 'connected'); refit(); term.focus(); };
    ws.onmessage = (ev) => {
      if (typeof ev.data === 'string') term.write(ev.data);
      else ev.data.arrayBuffer().then(b => term.write(new Uint8Array(b)));
    };
    ws.onclose = () => {
      setState('off', 'disconnected — retrying…');
      retry = Math.min(retry + 1, 8);
      setTimeout(() => { if (seq === connectSeq) connect(); }, 400 * retry);
    };
    ws.onerror = () => { try { ws.close(); } catch(e) {} };
  });
}
term.onData(d => { if (ws && ws.readyState === 1) ws.send(d); });
term.onBinary(d => {
  if (!ws || ws.readyState !== 1) return;
  const buf = new Uint8Array(d.length);
  for (let i = 0; i < d.length; i++) buf[i] = d.charCodeAt(i) & 255;
  ws.send(buf);
});
// ── copy & paste ──────────────────────────────────────────────────────
// Plain Ctrl+C stays SIGINT and Ctrl+V stays readline quoted-insert — like
// every real terminal, the clipboard lives on the Shift variants (plus
// Ctrl/Shift+Insert and a right-click menu). Paste goes through term.paste()
// so bracketed-paste-aware CLIs receive it properly wrapped.
const menu = document.getElementById('menu');
function flash(msg){
  const prev = statusEl.textContent;
  statusEl.textContent = msg;
  clearTimeout(flash._t);
  flash._t = setTimeout(() => { statusEl.textContent = prev; }, 1400);
}
// Clipboard promises can HANG forever in engines that block the API (the
// permission request never settles) — race every call against a timeout so
// the user always gets feedback instead of a silently dead menu.
function clipTimeout(promise){
  return Promise.race([
    promise,
    new Promise((_, rej) => setTimeout(() => rej(new Error('clipboard timeout')), 1500)),
  ]);
}
async function clipWrite(text){
  if (!text) return false;
  try { await clipTimeout(navigator.clipboard.writeText(text)); return true; } catch(e) {}
  try {  // execCommand fallback for locked-down engines
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.cssText = 'position:fixed;top:0;left:0;opacity:0';
    document.body.appendChild(ta);
    ta.focus(); ta.select();
    const ok = document.execCommand('copy');
    ta.remove();
    return ok;
  } catch(e) { return false; }
}
async function clipRead(){
  try { return await clipTimeout(navigator.clipboard.readText()); }
  catch(e) { return null; }
}
function copySelection(){
  const sel = term.getSelection();
  if (!sel) return false;
  clipWrite(sel).then(ok => flash(ok ? 'copied ' + sel.length + ' chars' : 'copy failed'));
  return true;
}
async function pasteClipboard(){
  const text = await clipRead();
  if (!text) { flash('clipboard unavailable'); term.focus(); return; }
  // Chunk large pastes: term.paste() emits ONE onData → ONE ws.send() →
  // ONE pty.write(). Pastes over ~1MB kill the WS (max_size), and large
  // single writes garble in ConPTY ("too much info corrupts"). 16KB chunks
  // stay safe; bracketed-paste wrap is preserved (first chunk opens, last
  // closes) so CLIs still receive it as one paste.
  const CHUNK = 16384;
  if (ws && ws.readyState === 1 && text.length > CHUNK) {
    for (let i = 0; i < text.length; i += CHUNK) {
      let chunk = text.slice(i, i + CHUNK);
      if (i === 0) chunk = '\x1b[200~' + chunk;
      if (i + CHUNK >= text.length) chunk += '\x1b[201~';
      ws.send(chunk);
    }
  } else if (text) {
    term.paste(text);
  }
  flash('pasted ' + text.length + ' chars');
  term.focus();
}
term.attachCustomKeyEventHandler(ev => {
  if (ev.type !== 'keydown') return true;
  const code = ev.code || '';
  if (ev.ctrlKey && ev.shiftKey && code === 'KeyC') { copySelection(); ev.preventDefault(); return false; }
  // Paste keys MUST preventDefault: returning false alone does not stop
  // Chromium firing its native paste event into xterm's textarea, so the
  // text landed twice (native paste + pasteClipboard's term.paste()).
  // Holding the keys down (ev.repeat) must not paste repeatedly either.
  if (ev.ctrlKey && ev.shiftKey && code === 'KeyV') {
    if (!ev.repeat) { ev.preventDefault(); ev.stopPropagation(); pasteClipboard(); }
    return false;
  }
  if (ev.ctrlKey && !ev.shiftKey && code === 'Insert') { copySelection(); ev.preventDefault(); return false; }
  if (!ev.ctrlKey && ev.shiftKey && code === 'Insert') {
    if (!ev.repeat) { ev.preventDefault(); ev.stopPropagation(); pasteClipboard(); }
    return false;
  }
  return true;
});
function hideMenu(){ menu.style.display = 'none'; }
document.getElementById('wrap').addEventListener('contextmenu', ev => {
  ev.preventDefault();
  menu.querySelector('[data-a=copy]').classList.toggle('off', !term.hasSelection());
  menu.style.display = 'block';
  menu.style.left = Math.min(ev.clientX, innerWidth - menu.offsetWidth - 6) + 'px';
  menu.style.top = Math.min(ev.clientY, innerHeight - menu.offsetHeight - 6) + 'px';
});
menu.addEventListener('click', ev => {
  const item = ev.target.closest('.mi');
  hideMenu();
  const a = item ? item.dataset.a : '';
  if (a === 'copy') copySelection();
  else if (a === 'paste') pasteClipboard();
  else if (a === 'selall') { term.selectAll(); term.focus(); }
  else if (a === 'clear') { term.clear(); term.focus(); }
});
document.addEventListener('click', ev => { if (!menu.contains(ev.target)) hideMenu(); });
document.addEventListener('keydown', ev => { if (ev.key === 'Escape') hideMenu(); });
// Fit BEFORE the first connect so the URL carries the true cols/rows.
try { fit.fit(); } catch(e) {}
connect();
setTimeout(refit, 60);
</script></body></html>"""

_HTML = (
    page_head(
        "Terminal",
        _TERM_CSS,
        extra_head='<link rel="stylesheet" href="/static/terminal/xterm.css">\n',
        shortcuts=_TERM_SHORTCUTS,
    )
    + _TERM_BODY
)


_MESH_CSS = """  :root{color-scheme:dark}
  html,body{margin:0;height:100%;background:var(--ld-window);color:var(--ld-text);
    font:13px/1.35 system-ui,-apple-system,"Segoe UI",sans-serif;overflow:hidden}
  header{height:54px;box-sizing:border-box;display:flex;align-items:center;gap:12px;padding:0 18px;
    border-bottom:1px solid var(--ld-border);background:var(--ld-panel)}
  h1{font-size:15px;margin:0;color:var(--ld-text);letter-spacing:.01em}h1 span{color:var(--ld-accent)}
  .sub{color:var(--ld-muted);font-size:12px}.key{margin-left:auto;color:var(--ld-muted);font-size:11px}
  main{height:calc(100% - 54px);box-sizing:border-box;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));
    grid-template-rows:repeat(2,minmax(0,1fr));gap:8px;padding:8px}
  section{min-width:0;min-height:0;border:1px solid var(--ld-border);border-radius:var(--ld-r-sm);
    overflow:hidden;background:var(--ld-card);display:flex;flex-direction:column;box-shadow:var(--ld-sh-1)}
  .pane-head{height:31px;box-sizing:border-box;display:flex;align-items:center;gap:8px;padding:0 10px;
    background:var(--ld-panel);border-bottom:1px solid var(--ld-border);color:var(--ld-text);font-weight:650}
  .dot{width:8px;height:8px;border-radius:50%;background:var(--ld-ok);
    box-shadow:0 0 10px color-mix(in srgb,var(--ld-ok) 60%,transparent)}
  .role{color:var(--ld-muted);font-weight:500;font-size:11px}
  .open{margin-left:2px;color:var(--ld-accent);text-decoration:none;font-weight:600;font-size:11px}
  .open:hover{color:var(--ld-text);text-decoration:underline}
  .expand{margin-left:auto;background:transparent;border:1px solid var(--ld-border);
    color:var(--ld-muted);border-radius:6px;padding:2px 8px;cursor:pointer;
    font-size:12px;line-height:1.4;flex:none;font-family:inherit}
  .expand:hover{color:var(--ld-text);border-color:var(--ld-accent)}
  /* Focus mode: the chosen pane takes the main area; the other three
     stay live in a rail — nothing is hidden, any pane can take focus. */
  main.focused{grid-template-columns:minmax(0,1fr) 210px;grid-template-rows:repeat(3,minmax(0,1fr))}
  main.focused section.focused{grid-column:1;grid-row:1/4}
  main.focused section:not(.focused){grid-column:2}
  iframe{border:0;display:block;flex:1;min-height:0;width:100%;background:var(--ld-window)}
  @media(max-width:760px){header{height:48px;padding:0 11px}.sub,.key{display:none}
    main{height:calc(100% - 48px);grid-template-columns:1fr;grid-template-rows:repeat(4,minmax(220px,1fr));
      overflow:auto}.pane-head{position:sticky;top:0;z-index:1}}
"""

_MESH_HTML = (
    page_head("Multi Agent Terminal — LuckyD", _MESH_CSS)
    + """<body>
<header><h1><span>🖥</span> Multi Agent Terminal</h1><span class="sub">Four independent sessions, one workspace</span>
<span class="key" id="mesh-status">Loading harness status…</span></header>
<main>
  <section><div class="pane-head"><i class="dot"></i>Agent 1 <span class="role">primary coding agent</span>
    <button class="expand" type="button" title="Expand this pane — Esc or double-click restores the grid">⤢</button>
    <a class="open" href="/terminal?shell=agent" target="_blank" rel="noopener">Open tab ↗</a></div>
    <iframe src="/terminal?shell=agent&embed=1" title="Agent 1 terminal"></iframe></section>
  <section><div class="pane-head"><i class="dot"></i>Agent 2 <span class="role">independent teammate</span>
    <button class="expand" type="button" title="Expand this pane — Esc or double-click restores the grid">⤢</button>
    <a class="open" href="/terminal?shell=agent2" target="_blank" rel="noopener">Open tab ↗</a></div>
    <iframe src="/terminal?shell=agent2&embed=1" title="Agent 2 terminal"></iframe></section>
  <section><div class="pane-head"><i class="dot"></i>__PS_LABEL__ <span class="role">system shell</span>
    <button class="expand" type="button" title="Expand this pane — Esc or double-click restores the grid">⤢</button>
    <a class="open" href="/terminal?shell=powershell" target="_blank" rel="noopener">Open tab ↗</a></div>
    <iframe src="/terminal?shell=powershell&embed=1" title="__PS_LABEL__ terminal"></iframe></section>
  <section><div class="pane-head"><i class="dot"></i>__CMD_LABEL__ <span class="role">system shell</span>
    <button class="expand" type="button" title="Expand this pane — Esc or double-click restores the grid">⤢</button>
    <a class="open" href="/terminal?shell=cmd" target="_blank" rel="noopener">Open tab ↗</a></div>
    <iframe src="/terminal?shell=cmd&embed=1" title="__CMD_LABEL__ terminal"></iframe></section>
</main><script>
async function refreshMeshStatus(){
  const status = document.getElementById('mesh-status');
  try {
    const r = await fetch('/status');
    const s = await r.json();
    const tools = Number(s.harness_tools || 0);
    status.textContent = s.harness
      ? 'Harness online · 4 sessions · ' + (tools || '…') + ' tools'
      : (s.harness_starting ? 'Harness starting · 4 sessions ready' : 'Harness offline · terminals still available');
  } catch (_) { status.textContent = '4 independent sessions'; }
}
refreshMeshStatus(); setInterval(refreshMeshStatus, 5000);
// Pane focus: expand one pane into the main area while the other three
// stay live in a rail. ⤢ button, double-click on the pane head, or Esc.
const meshMain = document.querySelector('main');
function clearFocus(){
  meshMain.classList.remove('focused');
  document.querySelectorAll('section.focused').forEach(s => s.classList.remove('focused'));
  document.querySelectorAll('.expand').forEach(b => { b.textContent = '⤢'; });
}
function setFocus(section){
  const was = section.classList.contains('focused');
  clearFocus();
  if (was) return;
  meshMain.classList.add('focused');
  section.classList.add('focused');
  section.querySelector('.expand').textContent = '✕';
  // The embedded terminals refit themselves on iframe resize.
}
document.querySelectorAll('section').forEach(sec => {
  sec.querySelector('.expand').addEventListener('click', () => setFocus(sec));
  sec.querySelector('.pane-head').addEventListener('dblclick', ev => {
    if (ev.target.closest('a')) return;
    setFocus(sec);
  });
});
document.addEventListener('keydown', ev => { if (ev.key === 'Escape') clearFocus(); });
</script></body></html>"""
)
