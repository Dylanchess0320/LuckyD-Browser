"""The /runs page — submit detached agent runs, watch them live.

Server-side state (browser_core/detached_runs.py) means closing this tab
changes nothing for a running job: reopen /runs anywhere and the same
runs are there with live status + streamed output. The page is a
cookie-authed loopback surface like /dashboard: it POSTs to the control
API same-origin, so the bearer token never appears in served HTML.
"""

from __future__ import annotations


def runs_html() -> str:
    return """<!doctype html><html><head><meta charset="utf-8">
<title>Agent Runs — LuckyD</title><style>
body { background:#0f1622; color:#dbe4f0; font:14px 'Segoe UI',system-ui,sans-serif;
  margin:0; padding:32px 20px 60px; }
.wrap { max-width: 900px; margin:0 auto; }
h1 { font-size:22px; margin:0 0 4px; }
.sub { color:#8b93a7; font-size:12.5px; margin-bottom:24px; }
form { background:#141b2b; border:1px solid #232c42; border-radius:12px;
  padding:14px; display:flex; flex-direction:column; gap:10px; }
textarea { background:#0b0f1a; color:#e8ecf5; border:1px solid #2a3450;
  border-radius:8px; padding:10px; font:14px system-ui; min-height:70px; resize:vertical; }
textarea:focus, input:focus { outline:1px solid #4f7cff; }
.row { display:flex; gap:10px; align-items:center; }
input.name { flex:1; background:#0b0f1a; color:#e8ecf5; border:1px solid #2a3450;
  border-radius:8px; padding:8px 10px; font:13px system-ui; }
button { background:#4f7cff; color:#fff; border:0; border-radius:8px;
  padding:9px 20px; font-weight:650; cursor:pointer; font-size:13.5px; }
button:hover { filter:brightness(1.12); }
button.ghost { background:transparent; border:1px solid #2a3450; color:#9fb0c9;
  font-weight:500; padding:7px 14px; }
.list { margin-top:26px; }
.run { background:#141b2b; border:1px solid #232c42; border-radius:10px;
  padding:12px 14px; margin-bottom:10px; }
.run header { display:flex; align-items:center; gap:10px; flex-wrap:wrap; }
.run .name { font-weight:650; }
pill { font-size:11px; padding:3px 10px; border-radius:99px; letter-spacing:.4em; }
.p-running { background:#1c2a4a; color:#7c5cff; }
.p-done { background:#12351f; color:#4bd37b; }
.p-failed, .p-timeout, .p-abandoned, .p-cancelled { background:#3b1d24; color:#ff7b72; }
.run .meta { color:#8b93a7; font-size:11.5px; margin-top:4px; }
pre { background:#0b0f1a; border:1px solid #232c42; border-radius:8px; color:#c9d5e8;
  font:12px 'Cascadia Mono',Consolas,monospace; padding:10px; margin-top:8px;
  white-space:pre-wrap; word-break:break-word; max-height:260px; overflow:auto; }
.err { color:#ff7b72; font-size:12.5px; margin-top:8px; }
</style></head><body><div class="wrap">
<h1>🏃 Agent Runs</h1>
<div class="sub">Detached coding-agent runs. Server-side: closing this tab
never stops a job — reopen the page anytime to reconnect.</div>
<form id="f">
  <textarea id="prompt" placeholder="Task for the detached agent…"></textarea>
  <div class="row">
    <input class="name" id="name" placeholder="Run name (optional)">
    <button type="submit" id="go">Start run</button>
  </div>
</form>
<div class="err" id="formerr"></div>
<div class="list" id="runs"></div>
</div>
<script>
const $ = id => document.getElementById(id);
let openLogs = new Set();

function fmt(ts) {
  if (!ts) return '';
  return new Date(ts * 1000).toLocaleTimeString();
}

function pill(status) {
  return `<pill class="p-${status}">${status.toUpperCase()}</pill>`;
}

async function refresh() {
  try {
    const r = await fetch('/runs');
    const data = await r.json();
    const runs = (data.runs || []).slice(0, 40);
    $('runs').innerHTML = runs.map(run => `
      <div class="run" id="run-${run.id}">
        <header>
          <span class="name">${run.name || run.id}</span>
          ${pill(run.status)}
          <span style="flex:1"></span>
          ${run.status === 'running'
            ? `<button class="ghost" onclick="cancelRun('${run.id}')">Cancel</button>`
            : ''}
          <button class="ghost" onclick="toggleLog('${run.id}')">
            ${openLogs.has(run.id) ? 'Hide output' : 'Output'}</button>
        </header>
        <div class="meta">started ${fmt(run.started)}${
          run.ended ? ` · ended ${fmt(run.ended)}` : ''}${
          typeof run.exit === 'number' ? ` · exit ${run.exit}` : ''}</div>
        <pre id="log-${run.id}" style="display:${
          openLogs.has(run.id) ? 'block' : 'none'}"></pre>
      </div>`).join('');
    for (const id of openLogs) await streamLog(id);
  } catch (e) { /* transient */ }
}

async function streamLog(id) {
  try {
    const pre = $('log-' + id);
    if (!pre) return;
    const since = pre.dataset.chars || 0;
    const r = await fetch(`/runs/log?id=${id}&since=${since}`);
    const data = await r.json();
    if (data.state !== 'ok') return;
    pre.textContent += (data.text || '');
    pre.dataset.chars = data.total_chars || (pre.textContent.length);
    pre.scrollTop = pre.scrollHeight;
  } catch (e) { /* transient */ }
}

function toggleLog(id) {
  const pre = $('log-' + id);
  if (openLogs.has(id)) { openLogs.delete(id); if (pre) pre.style.display = 'none'; }
  else { openLogs.add(id); if (pre) pre.style.display = 'block'; streamLog(id); }
}

async function cancelRun(id) {
  await fetch('/runs/cancel', {method:'POST',
    headers:{'Content-Type':'application/json'},
    body: JSON.stringify({id})});
  refresh();
}

$('f').addEventListener('submit', async ev => {
  ev.preventDefault();
  const prompt = $('prompt').value.trim();
  if (!prompt) return;
  $('formerr').textContent = '';
  try {
    const r = await fetch('/runs/submit', {method:'POST',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify({prompt, name: $('name').value.trim()})});
    const data = await r.json();
    if (data.state !== 'ok') { $('formerr').textContent = data.error || 'failed'; return; }
    $('prompt').value = ''; $('name').value = '';
    refresh();
  } catch (e) { $('formerr').textContent = 'could not reach the control API'; }
});

refresh();
setInterval(refresh, 2500);
</script></body></html>"""
