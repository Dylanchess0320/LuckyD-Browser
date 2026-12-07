// LuckyD shared QWebChannel loader (persistent framework script).
//
// qwebchannel.js attaches the transport's single `onmessage` slot, so a
// page can host exactly ONE QWebChannel client — a second `new
// QWebChannel(qt.webChannelTransport, …)` silently steals the transport
// and the first client's handshake never completes (found live: pip's
// bridge stayed dead while translate's worked; script order decided the
// winner). This loader is the ONE client per page: it connects as soon
// as the native transport exists and publishes the channel as a promise
// every built-in userscript (autofill / translate / pip) then awaits.
//
// LuckyD-authored (not part of Qt's vendored LGPL qwebchannel.js).

(function () {
  if (window.__ldChannelReady) return;
  window.__ldChannelReady = new Promise(function (resolve) {
    var tries = 0;
    function connect() {
      if (typeof qt !== 'undefined' && qt.webChannelTransport) {
        try {
          new QWebChannel(qt.webChannelTransport, function (channel) {
            resolve(channel);
          });
        } catch (e) { resolve(null); }
        return;
      }
      if (++tries > 120) { resolve(null); return; }  // ~6s grace, then honest null
      setTimeout(connect, 50);
    }
    connect();
  });
})();
