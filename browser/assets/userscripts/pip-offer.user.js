// ==UserScript==
// @name        LuckyD Pop-out Video
// @match       *://*/*
// @run-at      document-end
// ==/UserScript==
//
// Chromium-style PiP pill for LuckyD's native pop-out window. QtWebEngine
// does not expose documentPictureInPicture (probed live), so the pop-out
// is a native always-on-top Qt window (browser_ui/pip_window.py) fed by
// re-embedding the video. This script:
//   1. shows a small "⧉ Pop out" pill when hovering a visible video,
//   2. on click, reports the video's currentSrc + currentTime + page URL
//      to the lpip bridge — PYTHON classifies (direct URL / YouTube embed
//      / honest refusal), never this script,
//   3. pauses the page's own video when the pop-out actually opened
//      (pipOpened signal) so the same stream isn't playing twice.
// window.__luckydPopOutNow() lets the context menu / control API trigger
// the same collection on the page's first visible video.

(() => {
  if (!/^https?:$/.test(location.protocol)) return;
  if (typeof qt === 'undefined' || !qt.webChannelTransport) return;
  if (window.__luckydPip) return;
  window.__luckydPip = true;
  if (!document.body) return;

  const TOKEN = (crypto.getRandomValues
    ? Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16)).join('')
    : String(Math.random()).slice(2));

  let pill = null, pillFor = null;

  function removePill() {
    if (pill) { pill.remove(); pill = null; pillFor = null; }
  }

  function visible(el) {
    return el && el.getClientRects().length > 0 &&
      el.videoWidth >= 160 && el.videoHeight >= 90;
  }

  function showPill(video) {
    removePill();
    pill = document.createElement('button');
    pill.textContent = '⧉ Pop out';
    pill.id = 'luckyd-pip-pill';
    const r = video.getBoundingClientRect();
    pill.style.cssText = 'position:fixed;z-index:2147483647;padding:6px 12px;' +
      'background:#4f7cff;color:#fff;border:0;border-radius:8px;' +
      'font:600 12px system-ui,sans-serif;cursor:pointer;opacity:.92';
    pill.style.left = Math.max(8, r.right - 110) + 'px';
    pill.style.top = Math.max(8, r.top + 8) + 'px';
    document.body.appendChild(pill);
    pillFor = video;
    pill.addEventListener('click', (e) => {
      e.stopPropagation();
      if (pillFor) request(pillFor);
      removePill();
    });
  }

  function collect(video) {
    return {
      src: String(video.currentSrc || video.src || ''),
      current_time: isFinite(video.currentTime) ? video.currentTime : 0,
      page_url: String(location.href),
      title: String(document.title || '').slice(0, 80),
    };
  }

  let bridge = null;

  function request(video) {
    if (!bridge) return false;
    const info = collect(video);
    bridge.popOut(TOKEN, info.src, info.page_url, JSON.stringify(info));
    return true;
  }

  window.__luckydPopOutNow = function () {
    const videos = Array.from(document.querySelectorAll('video')).filter(visible);
    if (!videos.length) return 'no visible video';
    if (!request(videos[0])) return 'bridge unavailable';
    return 'pop-out requested';
  };

  (window.__ldChannelReady ? window.__ldChannelReady : Promise.resolve(null))
    .then((channel) => {
      try {
        if (!channel) { window.__luckydPipBridge = 'no-channel'; return; }
        const obj = channel.objects.lpip;
        if (!obj) { window.__luckydPipBridge = 'no-obj'; return; }
        bridge = obj;
        window.__luckydPipBridge = 'ok';
        obj.pipOpened.connect((token) => {
          if (token !== TOKEN) return;
          // The overlay is now playing the video: pause ours.
          const videos = Array.from(document.querySelectorAll('video')).filter(visible);
          if (videos.length) { try { videos[0].pause(); } catch (e) {} }
        });
        for (const video of Array.from(document.querySelectorAll('video'))) {
          video.addEventListener('mouseenter', () => { if (visible(video)) showPill(video); });
          video.addEventListener('mouseleave', () => {
            // Keep the pill while the pointer is on it.
            setTimeout(() => {
              if (pill && pillFor === video && !pill.matches(':hover')) removePill();
            }, 220);
          });
        }
      } catch (e) {
        window.__luckydPipBridge = 'error: ' + (e && e.message ? e.message : String(e));
      }
    });
})();
