// ==UserScript==
// @name        LuckyD Translate Offer
// @match       *://*/*
// @run-at      document-end
// ==/UserScript==
//
// In-page translation (LuckyD built-in). Talks to the TranslateBridge
// (browser_core/translate_bridge.py) over the profile's QWebChannel:
//   1. sends the page's lang attribute + a text sample + its own host,
//   2. the bridge decides (translate.py: should_offer) and broadcasts the
//      decision token-gated, so only this page-load listens,
//   3. if offered: a dismissible bar offers translation,
//   4. Translate collects visible text nodes, the bridge translates them
//      off the GUI thread (free endpoint, no keys), and the results are
//      written back in place; originals are kept for "Show original",
//   5. failures show the bridge's honest message verbatim (offline etc.).
// "Never here" persists a per-site opt-out (active-host checked in Python).
// window.__luckydTranslateNow() lets the context menu / control API trigger
// the same pipeline without waiting for the offer.

(() => {
  if (!/^https?:$/.test(location.protocol)) return;
  if (typeof qt === 'undefined' || !qt.webChannelTransport) return;
  if (window.__luckydTranslate) return;  // one prompt per page-load
  window.__luckydTranslate = true;
  if (!document.body) return;

  const TOKEN = (crypto.getRandomValues
    ? Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16)).join('')
    : String(Math.random()).slice(2));

  // Node collection caps: big enough for real articles, bounded so a
  // hostile page can't pin the CPU or the endpoint forever.
  const MAX_NODES = 600, MAX_NODE_CHARS = 1000, MAX_TOTAL_CHARS = 30000;

  let bar = null;
  let pairs = [];      // [textNode, original] for Show original
  let pending = [];    // [textNode, text] captured at request time — the
                       // response applies to THESE nodes, not a re-walk
                       // (the DOM can shift while the bridge works).
  let translated = false;

  function visibleTextNodes() {
    const skip = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEXTAREA', 'TITLE',
      'SVG', 'CODE', 'OPTION', 'SELECT']);
    const out = [];
    let total = 0;
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, {
      acceptNode(node) {
        const parent = node.parentElement;
        if (!parent) return NodeFilter.FILTER_REJECT;
        if (skip.has(parent.tagName)) return NodeFilter.FILTER_REJECT;
        const text = node.nodeValue;
        if (!text || text.trim().length < 2) return NodeFilter.FILTER_REJECT;
        if (!parent.getClientRects().length) return NodeFilter.FILTER_REJECT;
        return NodeFilter.FILTER_ACCEPT;
      }
    });
    while (walker.nextNode()) {
      const node = walker.currentNode;
      let text = node.nodeValue;
      if (total + text.length > MAX_TOTAL_CHARS) break;
      if (text.length > MAX_NODE_CHARS) {
        // Translating a clipped node would corrupt the page: only take
        // nodes we can translate whole.
        if (total + MAX_NODE_CHARS > MAX_TOTAL_CHARS) break;
        text = text.slice(0, MAX_NODE_CHARS);
      } else {
        text = text.slice();
      }
      out.push([node, text]);
      total += text.length;
      if (out.length >= MAX_NODES) break;
    }
    return out;
  }

  function removeBar() { if (bar) { bar.remove(); bar = null; } }

  function button(label, primary) {
    const b = document.createElement('button');
    b.textContent = label;
    b.style.cssText = primary
      ? 'background:#4f7cff;color:#fff;border:0;border-radius:6px;padding:5px 12px;font-weight:600;cursor:pointer'
      : 'background:transparent;color:#9fb0c9;border:0;cursor:pointer';
    return b;
  }

  function showBar(text, actions) {
    removeBar();
    bar = document.createElement('div');
    bar.id = 'luckyd-translate-bar';
    const offset = document.getElementById('luckyd-autofill-bar') ? 44 : 0;
    bar.style.cssText = 'position:fixed;top:' + offset + 'px;left:0;right:0;z-index:2147483647;' +
      'display:flex;align-items:center;gap:10px;padding:10px 14px;background:#101826;' +
      'color:#e6edf3;font:13px system-ui,sans-serif;border-bottom:1px solid #2a3450;' +
      'box-shadow:0 2px 10px rgba(0,0,0,.35)';
    const label = document.createElement('span');
    label.style.flex = '1';
    label.textContent = text;
    bar.appendChild(label);
    for (const [name, handler, primary] of actions) {
      const b = button(name, primary);
      b.addEventListener('click', handler);
      bar.appendChild(b);
    }
    document.body.appendChild(bar);
  }

  window.__luckydTranslateNow = function () {
    if (!window.__luckydBridge) return 'bridge unavailable';
    const nodes = visibleTextNodes();
    if (!nodes.length) return 'nothing to translate';
    pending = nodes;
    const texts = nodes.map(([, text]) => text);
    showBar('🌐 Translating…', [['Cancel', removeBar, false]]);
    window.__luckydBridge.translateRequest(
      TOKEN, window.__luckydSource || '', window.__luckydTarget || 'en',
      JSON.stringify(texts));
    return 'translating ' + texts.length + ' texts';
  };

  function restoreOriginals() {
    for (const [node, original] of pairs) {
      try { node.nodeValue = original; } catch (e) { /* node gone */ }
    }
    pairs = [];
    translated = false;
  }

  // The shared channel client (assets/vendor/ld_channel_loader.js):
  // only one QWebChannel may connect per page — every bridge userscript
  // awaits the loader's promise instead of opening its own connection.
  (window.__ldChannelReady ? window.__ldChannelReady : Promise.resolve(null))
    .then((channel) => {
      if (!channel) return;
      const bridge = channel.objects.ltranslate;
      if (!bridge) return;
      window.__luckydBridge = bridge;

    bridge.pageTranslated.connect((token, jsonList) => {
      if (token !== TOKEN) return;
      let results;
      try { results = JSON.parse(jsonList); } catch (e) { results = null; }
      if (!Array.isArray(results)) return;
      pairs = [];
      let applied = 0;
      for (let i = 0; i < results.length && i < pending.length; i++) {
        const [node, original] = pending[i];
        if (typeof results[i] !== 'string') continue;
        pairs.push([node, original]);
        try { node.nodeValue = results[i]; applied++; } catch (e) { /* gone */ }
      }
      pending = [];
      translated = applied > 0;
      showBar('✓ Translated ' + applied + ' passages to ' +
        (window.__luckydTargetName || 'the target language'),
        [['Show original', () => { restoreOriginals(); removeBar(); }, false],
         ['Close', removeBar, false]]);
    });

    bridge.translateFailed.connect((token, message) => {
      if (token !== TOKEN) return;
      showBar('⚠ ' + (message || 'Translation failed.'),
        [['Close', removeBar, false]]);
    });

    bridge.offerDecide.connect((token, payload) => {
      if (token !== TOKEN) return;
      let decision;
      try { decision = JSON.parse(payload); } catch (e) { return; }
      if (!decision || !decision.offer) return;
      window.__luckydSource = decision.source || '';
      window.__luckydTarget = decision.target || 'en';
      window.__luckydTargetName = decision.target_name || decision.target || 'English';
      const name = decision.source_name || decision.source;
      showBar('🌐 This page appears to be in ' + name + '. Translate it?', [
        ['Translate', () => window.__luckydTranslateNow(), true],
        ['Not now', removeBar, false],
        ['Never here', () => {
          window.__luckydBridge.neverForSite(TOKEN, location.hostname);
          removeBar();
        }, false],
      ]);
    });

    // The offer ask: lang attribute + a visible-text sample + this page's
    // own host (the bridge cross-checks it against the active tab).
    const sample = (document.body.innerText || '').replace(/\s+/g, ' ').slice(0, 2000);
    if (sample.trim().length >= 120) {
      bridge.detectOffer(
        TOKEN, document.documentElement.lang || '', sample, location.hostname);
    }
  });
})();
