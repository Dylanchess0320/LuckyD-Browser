// ==UserScript==
// @name        LuckyD Autofill Prompt
// @match       *://*/*
// @run-at      document-end
// ==/UserScript==
//
// In-page login autofill prompt. Talks to the LuckyD AutofillBridge over
// the profile's QWebChannel (see browser_core/autofill.py):
//   1. only runs on http/https pages WITH a visible password field,
//   2. asks the bridge for saved logins for THIS page's host (the bridge
//      cross-checks against the active tab's URL — other sites' logins
//      can never be requested),
//   3. shows a small dismissible bar with usernames only,
//   4. Fill asks the bridge for credentials; the response is token-gated
//      so only this page-load can use it.
// Passwords are never displayed or logged here — only written into the
// form fields.

(() => {
  if (!/^https?:$/.test(location.protocol)) return;
  if (typeof qt === 'undefined' || !qt.webChannelTransport) return;
  if (!document.querySelector('input[type=password]')) return;
  if (window.__luckydAutofill) return;  // one prompt per page-load
  window.__luckydAutofill = true;

  const TOKEN = (crypto.getRandomValues
    ? Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16)).join('')
    : String(Math.random()).slice(2));

  let bridge = null;
  let entries = [];

  function setValue(el, value) {
    el.value = value;
    el.dispatchEvent(new Event('input', {bubbles: true}));
    el.dispatchEvent(new Event('change', {bubbles: true}));
  }

  function visible(el) {
    return el && el.offsetParent !== null && !el.disabled;
  }

  function fillForm(username, password) {
    const pws = Array.from(document.querySelectorAll('input[type=password]')).filter(visible);
    if (!pws.length) return false;
    const pw = pws[0];
    setValue(pw, password);
    const scope = pw.form || document;
    const cands = Array.from(scope.querySelectorAll(
      'input[type=text],input[type=email],input[type=tel],input:not([type])')).filter(visible);
    if (cands.length) {
      const before = cands.filter(e =>
        e.compareDocumentPosition(pw) & Node.DOCUMENT_POSITION_FOLLOWING);
      setValue((before.length ? before : cands)[0], username);
    }
    return true;
  }

  function bar() {
    if (document.getElementById('luckyd-autofill-bar')) return;
    const bar = document.createElement('div');
    bar.id = 'luckyd-autofill-bar';
    bar.style.cssText = 'position:fixed;top:0;left:0;right:0;z-index:2147483647;' +
      'display:flex;align-items:center;gap:10px;padding:10px 14px;' +
      'background:#141b2b;color:#e6edf3;font:13px system-ui,sans-serif;' +
      'border-bottom:1px solid #2a3450;box-shadow:0 2px 10px rgba(0,0,0,.35)';
    bar.innerHTML = '<span style="flex:1"></span>';
    const label = bar.firstChild;
    const fill = document.createElement('button');
    fill.textContent = 'Fill';
    fill.style.cssText = 'background:#4f7cff;color:#fff;border:0;border-radius:6px;' +
      'padding:5px 12px;font-weight:600;cursor:pointer';
    const no = document.createElement('button');
    no.textContent = 'Not now';
    no.style.cssText = 'background:transparent;color:#9fb0c9;border:0;cursor:pointer';
    bar.appendChild(fill); bar.appendChild(no);
    document.body.appendChild(bar);
    no.addEventListener('click', () => bar.remove());
    fill.addEventListener('click', () => {
      const id = bar.dataset.loginId;
      if (id === undefined) return;
      bridge.fillLogin(TOKEN, parseInt(id, 10));
    });
    return {bar, label, fill};
  }

  function render() {
    if (!entries.length) return;
    const ui = bar();
    if (!ui) return;
    ui.bar.dataset.loginId = String(entries[0].id);
    ui.label.textContent = '🔑 LuckyD Passwords — fill as ' +
      entries.map(e => e.username).join(' / ') + '?';
    if (entries.length > 1) {
      ui.bar.addEventListener('click', ev => {
        if (ev.target !== ui.label) return;
        const cur = parseInt(ui.bar.dataset.loginId, 10);
        const idx = entries.findIndex(e => e.id === cur);
        const nxt = entries[(idx + 1) % entries.length];
        ui.bar.dataset.loginId = String(nxt.id);
        ui.label.textContent = '🔑 fill as ' + nxt.username + '?';
      });
      ui.label.style.cursor = 'pointer';
      ui.label.title = 'Click to switch account';
    }
  }

  // The shared channel client (assets/vendor/ld_channel_loader.js) —
  // qwebchannel.js owns the transport's single onmessage slot, so only
  // ONE QWebChannel may connect per page; every bridge userscript awaits
  // the loader's promise instead of opening its own connection.
  (window.__ldChannelReady ? window.__ldChannelReady : Promise.resolve(null))
    .then(channel => {
      if (!channel) return;
      bridge = channel.objects.autofill;
      if (!bridge) return;
      bridge.loginsReady.connect((token, payload) => {
        if (token !== TOKEN) return;  // token-gated: ignore other pages' data
        try { entries = JSON.parse(payload) || []; } catch (e) { entries = []; }
        if (entries.length) render();
      });
      bridge.fillReady.connect((token, username, password) => {
        if (token !== TOKEN) return;
        if (fillForm(username, password)) {
          const b = document.getElementById('luckyd-autofill-bar');
          if (b) b.remove();
        }
      });
      bridge.requestLogins(location.hostname, TOKEN);
    });
})();
