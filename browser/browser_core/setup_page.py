"""Guided first-run setup page (``/setup``) — one-click provider onboarding.

10.9.x gave new users a PowerShell bootstrap for TOOLS, but AI provider
setup had no guided surface: the machinery existed (``/onboarding/status``,
``/onboarding/ollama-pull``, ``/keys``, ``/chat/provider`` pinning) with no
page stitching it together. A new user had to know to open LuckyD Chat and
read its provider dropdown.

This page is that surface, in three moves:

  * status — what (if anything) answers today
  * free local — Ollama one-click model pull
  * cloud key — paste a provider key, verified + saved to the private .env
    (nothing leaves this machine except the provider's own verify call)

Served by the Control API like /chat and /dashboard, so the session cookie
authenticates fetches automatically. No Qt import — pure HTML builder.
"""

from __future__ import annotations

import html as _html
import json as _json

try:
    from browser_core.page_shell import page_head
except ImportError:  # imported as browser.browser_core.setup_page
    from browser.browser_core.page_shell import page_head

#: Ollama model the pull button offers (matches AIBridge.onboarding_status
#: and the selftest's recommendation).
RECOMMENDED_MODEL = "llama3.2:3b"

_SETUP_CSS = """
main { max-width: 760px; margin: 0 auto; padding: 28px 20px 60px; }
h1 { font-size: 24px; margin: 6px 0 2px; font-weight: 600; }
.sub { color: var(--ld-muted, #8b93a7); font-size: 13px; margin-bottom: 18px; }
#st { display: flex; align-items: center; gap: 10px; padding: 12px 16px; margin-bottom: 22px;
  border: 1px solid var(--ld-border, #232c42); border-radius: var(--ld-r-md, 10px);
  background: var(--ld-card, #1a2132); font-size: 14px; }
#st.ok { border-color: var(--ld-ok, #34d399); }
#st.warn { border-color: var(--ld-accent, #5b9dff); }
#st .dot { width: 9px; height: 9px; border-radius: 50%; flex: 0 0 auto;
  background: var(--ld-muted, #8b93a7); }
#st.ok .dot { background: var(--ld-ok, #34d399); }
#st.warn .dot { background: var(--ld-accent, #5b9dff); }
.card { border: 1px solid var(--ld-border, #232c42); border-radius: var(--ld-r-lg, 14px);
  background: var(--ld-card, #1a2132); padding: 18px 20px; margin-bottom: 18px; }
.card h2 { font-size: 16px; margin: 0 0 6px; font-weight: 600; }
.card p { color: var(--ld-muted, #8b93a7); font-size: 13px; margin: 4px 0 12px; line-height: 1.45; }
.row { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
button { padding: 9px 16px; border-radius: var(--ld-r-md, 10px); cursor: pointer;
  border: 1px solid var(--ld-accent, #5b9dff); background: var(--ld-accent, #5b9dff);
  color: #fff; font-size: 13px; font-weight: 600; }
button.ghost { background: transparent; color: var(--ld-accent, #5b9dff); }
button:disabled { opacity: .55; cursor: default; }
select, input[type=password] { padding: 9px 12px; border-radius: var(--ld-r-md, 10px);
  border: 1px solid var(--ld-border, #232c42); background: var(--ld-window, #0b0f16);
  color: var(--ld-text, #e8ecf5); font-size: 13px; }
input[type=password] { flex: 1 1 240px; min-width: 200px; }
.state { font-size: 13px; color: var(--ld-muted, #8b93a7); margin-top: 10px; }
.state b { color: var(--ld-text, #e8ecf5); }
a { color: var(--ld-accent, #5b9dff); text-decoration: none; }
a:hover { text-decoration: underline; }
.tag { display: inline-block; margin-left: 8px; padding: 2px 8px; border-radius: 999px;
  border: 1px solid var(--ld-border, #232c42); color: var(--ld-muted, #8b93a7); font-size: 11px; }
details { border-top: 1px solid var(--ld-border, #232c42); padding: 10px 2px; font-size: 13px; }
details summary { cursor: pointer; color: var(--ld-muted, #8b93a7); }
details p { color: var(--ld-text, #e8ecf5); line-height: 1.5; margin: 8px 0 2px; }
"""

_BODY = """<body>
<main>
  <h1>🍀 Get started</h1>
  <div class="sub">Pick one path — you can add or change providers any time in <a href="/chat">LuckyD Chat</a>.</div>
  <div id="st"><span class="dot"></span><span id="st-t">checking your setup…</span></div>

  <div class="card">
    <h2>Free local AI <span class="tag">recommended · offline · unlimited</span></h2>
    <p>LuckyD works best with a local model: no account, no key, nothing leaves
       this machine. Install <a href="https://ollama.com/download" target="_blank" rel="noopener">Ollama</a>,
       then pull the starter model — it downloads in the background while you browse.</p>
    <div class="row">
      <button id="pull" type="button">Install &amp; pull __MODEL__</button>
      <button id="chat1" class="ghost" type="button">Try it in LuckyD Chat</button>
    </div>
    <div class="state" id="oll">Ollama: checking…</div>
  </div>

  <div class="card">
    <h2>Cloud provider key <span class="tag">one paste · verified locally</span></h2>
    <p>Paste one API key from a provider you already use. It is saved to your
       private <b>.env</b> and verified with a single provider call — LuckyD
       never copies it anywhere else.</p>
    <div class="row">
      <select id="prov" aria-label="Provider"></select>
      <input id="key" type="password" placeholder="Paste API key" autocomplete="off">
      <button id="save" type="button">Save &amp; verify</button>
    </div>
    <div class="state" id="kres"></div>
  </div>

  <div class="card">
    <h2>Good to know</h2>
    <div id="faq"></div>
  </div>
</main>
"""

_JS = """<script>
const MODEL = '__MODEL__';
const PROVIDERS = __PROVIDERS__;

function $(id) { return document.getElementById(id); }

async function api(path, payload) {
  const opts = payload === undefined ? {} : {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(payload),
  };
  const r = await fetch(path, opts);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || ('HTTP ' + r.status));
  return data;
}

function renderStatus(s) {
  const st = $('st'), t = $('st-t');
  st.classList.remove('ok', 'warn');
  if (s.ready) {
    st.classList.add('ok');
    t.innerHTML = '';
    t.appendChild(document.createTextNode('AI is ready — ' + (s.default_provider || 'provider') + '.'));
    const a = document.createElement('a');
    a.href = '/chat'; a.textContent = ' Open LuckyD Chat →';
    t.appendChild(a);
  } else {
    st.classList.add('warn');
    t.textContent = 'No AI provider configured yet — pick a path below.';
  }
  const oll = $('oll');
  oll.innerHTML = '';
  const b = document.createElement('b');
  if (!s.ollama_installed) {
    b.textContent = 'not installed';
    oll.appendChild(document.createTextNode('Ollama: '));
    oll.appendChild(b);
    oll.appendChild(document.createTextNode(' — install it from ollama.com, then come back.'));
    $('pull').disabled = true;
    $('pull').textContent = 'Install Ollama first';
  } else if (s.ollama_has_models) {
    b.textContent = 'ready';
    oll.appendChild(document.createTextNode('Ollama: '));
    oll.appendChild(b);
    oll.appendChild(document.createTextNode(' — local models are available' +
      (s.ready ? '.' : '. LuckyD will use them next time the chat loads.')));
    $('pull').disabled = false;
    $('pull').textContent = 'Pull another model';
  } else {
    b.textContent = 'installed, no models yet';
    oll.appendChild(document.createTextNode('Ollama: '));
    oll.appendChild(b);
    oll.appendChild(document.createTextNode(' — pulling a model makes local AI work.'));
    $('pull').disabled = false;
  }
}

async function refresh() {
  try { renderStatus(await api('/onboarding/status')); }
  catch (e) { $('st-t').textContent = 'status unavailable: ' + e.message; }
}

function renderFaq(topics) {
  const wrap = $('faq');
  (topics || []).forEach(tp => {
    const d = document.createElement('details');
    const sm = document.createElement('summary');
    sm.textContent = tp.title || '';
    const p = document.createElement('p');
    p.textContent = tp.summary || '';
    d.appendChild(sm); d.appendChild(p); wrap.appendChild(d);
  });
}

$('pull').addEventListener('click', async () => {
  const btn = $('pull');
  btn.disabled = true; btn.textContent = 'Starting pull…';
  try {
    const r = await api('/onboarding/ollama-pull', {model: MODEL});
    toast(r.already_running ? 'Pull already running — check the Ollama tray'
      : 'Pull started — ' + (r.command || ('ollama pull ' + MODEL)), 'ok');
    btn.textContent = 'Pull running…';
  } catch (e) {
    toast('Could not start pull: ' + e.message, 'err');
    btn.disabled = false; btn.textContent = 'Install & pull ' + MODEL;
  }
  // The pull takes a while; watch for it to finish so the status turns green
  // without the user babysitting a refresh.
  for (let i = 0; i < 12; i++) {
    await new Promise(res => setTimeout(res, 10000));
    try {
      const s = await api('/onboarding/status');
      renderStatus(s);
      if (s.ollama_has_models) { toast('Local model ready — AI is set up.', 'ok'); break; }
    } catch (e) { /* transient */ }
  }
});

$('chat1').addEventListener('click', () => { location.href = '/chat'; });

function fillProviders() {
  const sel = $('prov');
  if (!PROVIDERS.length) {
    const o = document.createElement('option');
    o.textContent = 'no key providers available';
    sel.appendChild(o); sel.disabled = true; $('save').disabled = true;
    return;
  }
  PROVIDERS.forEach(p => {
    const o = document.createElement('option');
    o.value = p.id; o.textContent = p.label;
    sel.appendChild(o);
  });
}

$('save').addEventListener('click', async () => {
  const btn = $('save'), res = $('kres');
  const provider = $('prov').value, key = $('key').value.trim();
  if (!key) { res.textContent = 'Paste a key first.'; return; }
  btn.disabled = true; btn.textContent = 'Verifying…'; res.textContent = '';
  try {
    const r = await api('/keys', {provider, key, verify: true});
    if (!r.ok) throw new Error(r.message || 'rejected');
    res.textContent = r.message || ('Saved ' + (r.env_var || provider) + ' (' + (r.masked || '') + ').');
    toast('Key saved for ' + provider, 'ok');
    // One click should end with a WORKING default, not just a saved file:
    // pin the provider so /chat and the sidebar pick it up immediately.
    try {
      await api('/chat/provider', {provider});
      toast(provider + ' is now your default provider', 'ok');
    } catch (e) { /* pinning is best-effort; the key is still saved */ }
    $('key').value = '';
    await refresh();
  } catch (e) {
    res.textContent = e.message;
    toast('Key not saved: ' + e.message, 'err');
  }
  btn.disabled = false; btn.textContent = 'Save & verify';
});

fillProviders();
refresh();
api('/onboarding/status').then(s => renderFaq(s.faq_topics)).catch(() => {});
</script>
"""


def _provider_options() -> list[dict[str, str]]:
    """Key-capable providers for the dropdown — ids + display labels.

    Lazy import with a fallback: the page must render even when the repo's
    ``core`` package is not importable (frozen browser builds import it via
    a different path — see the /keys route doing the same).
    """
    try:
        from core.credentials import key_providers, provider_display

        return [
            {"id": pid, "label": _html.escape(provider_display(pid))}
            for pid in key_providers()
        ]
    except Exception:
        return []


def setup_html(settings=None) -> str:
    """The guided first-run page (served at ``/setup``)."""
    providers = _json.dumps(_provider_options())
    body = (
        _BODY.replace("__MODEL__", RECOMMENDED_MODEL)
        + _JS.replace("__MODEL__", RECOMMENDED_MODEL)
        .replace("__PROVIDERS__", providers)
    )
    return (
        page_head("Get Started — LuckyD", _SETUP_CSS, settings=settings)
        + body
    )
