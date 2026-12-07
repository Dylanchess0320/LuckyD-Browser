"""Picture-in-Picture: media classification + the pop-out player pages.

The HTML5 document-PiP API is not exposed by QtWebEngine (probed live:
``'documentPictureInPicture' in window`` → false on 6.11.3/Chromium 140 —
see qa-logs/probe_pip.py), so LuckyD PiP is a NATIVE always-on-top Qt
overlay window (browser_ui/pip_window.py) that re-embeds the page's video:

* direct http(s)/data URLs  → the overlay plays the same URL with its own
  compact control bar (play/pause, seek, volume) — one click unmutes
  (Chromium's autoplay policy means the overlay must start muted);
* YouTube watch pages (blob/MSE streams) → the overlay loads the public
  /embed/ player at the same timestamp — the #1 video site keeps working
  without any URL scraping beyond the watch page's own ``v`` param;
* any other blob:/mediasource: stream → HONEST refusal (toast), never a
  broken window.

Pure strings + stdlib only — unit-testable without Qt. The bridge
(pip_bridge.py) re-runs the same classification server-side; the
userscript only reports what it sees.
"""

from __future__ import annotations

import html as _html
import re
from urllib.parse import parse_qs, urlencode, urlparse

_YT_WATCH_RE = re.compile(r"^(?:www\.|m\.|music\.)?youtube\.com$", re.IGNORECASE)


def classify_media(src: str, page_url: str = "", current_time: float = 0.0) -> dict:
    """Decide how a video can be popped out. Single source of truth.

    Returns ``{kind, url, start, reason}`` where kind is ``direct``,
    ``embed``, or ``refuse``. ``reason`` is a user-facing message on
    refuse paths (honest, never silent).
    """
    src = str(src or "").strip()
    page = str(page_url or "").strip()
    try:
        start = max(0.0, float(current_time or 0.0))
    except (TypeError, ValueError):
        start = 0.0

    if src.startswith(("blob:", "mediasource:")):
        embed = _youtube_embed(page, start)
        if embed:
            return {"kind": "embed", "url": embed, "start": int(start), "reason": ""}
        return {
            "kind": "refuse",
            "url": "",
            "start": 0,
            "reason": "This video uses a media-source stream that can't be "
            "popped out — only direct video links and YouTube pages can.",
        }
    if src.startswith("data:video/") or src.startswith("http://") or src.startswith(
        "https://"
    ):
        return {"kind": "direct", "url": src, "start": start, "reason": ""}
    if not src:
        return {
            "kind": "refuse",
            "url": "",
            "start": 0,
            "reason": "This video has no playable source to pop out.",
        }
    return {
        "kind": "refuse",
        "url": "",
        "start": 0,
        "reason": "This video's source can't be re-embedded in a pop-out window.",
    }


def _youtube_embed(page_url: str, start: float) -> str:
    """``/embed/<id>`` URL for a youtube.com/watch page, or ``""``."""
    try:
        parsed = urlparse(page_url)
    except ValueError:
        return ""
    if not _YT_WATCH_RE.match(parsed.netloc or ""):
        return ""
    if not (parsed.path or "").startswith("/watch"):
        return ""
    video_id = (parse_qs(parsed.query).get("v", [""])[0] or "").strip()
    if not re.match(r"^[\w-]{6,}$", video_id):
        return ""
    params = urlencode(
        {"autoplay": 1, "mute": 1, "start": int(start), "modestbranding": 1}
    )
    return f"https://www.youtube.com/embed/{video_id}?{params}"


# ── pop-out player pages ──────────────────────────────────────────────

_HEADER_STYLE = (
    "display:flex;align-items:center;gap:8px;padding:6px 10px;"
    "background:#141b2b;color:#e6edf3;font:12px system-ui,sans-serif;"
    "border-bottom:1px solid #2a3450;user-select:none"
)

_CONTROLS_JS = r"""
(() => {
  const v = document.getElementById('v');
  const play = document.getElementById('play');
  const seek = document.getElementById('seek');
  const mute = document.getElementById('mute');
  const vol = document.getElementById('vol');
  const time = document.getElementById('time');
  const fmt = s => {
    if (!isFinite(s)) s = 0;
    const m = Math.floor(s / 60), sec = Math.floor(s % 60);
    return m + ':' + String(sec).padStart(2, '0');
  };
  play.addEventListener('click', () => {
    if (v.paused) v.play(); else v.pause();
  });
  mute.addEventListener('click', () => {
    v.muted = !v.muted;
    mute.textContent = v.muted ? '🔇' : '🔊';
    if (!v.muted && v.volume === 0) v.volume = 0.8;
    vol.value = v.muted ? 0 : v.volume;
  });
  vol.addEventListener('input', () => {
    v.volume = parseFloat(vol.value);
    v.muted = v.volume === 0;
    mute.textContent = v.muted ? '🔇' : '🔊';
  });
  seek.addEventListener('input', () => {
    if (isFinite(v.duration)) v.currentTime = parseFloat(seek.value);
  });
  v.addEventListener('timeupdate', () => {
    if (!seek.dragging && isFinite(v.duration)) {
      seek.value = v.currentTime;
      time.textContent = fmt(v.currentTime) + ' / ' + fmt(v.duration);
    }
  });
  v.addEventListener('loadedmetadata', () => {
    if (START > 0 && isFinite(v.duration)) v.currentTime = START;
  });
  // The first click anywhere in the page unmutes (the overlay must start
  // muted — Chromium's autoplay policy) — one gesture, then full volume.
  document.addEventListener('click', () => {
    if (v.muted && !v.__userUnmuted) {
      v.__userUnmuted = true;
      v.muted = false;
      if (v.volume === 0) v.volume = 0.8;
      mute.textContent = '🔊';
      vol.value = v.volume;
    }
  });
})();
"""


def direct_html(url: str, start: float, title: str) -> str:
    """The direct-URL pop-out page: video + compact control bar."""
    safe_url = _html.escape(str(url), quote=True)
    safe_title = _html.escape(str(title or "Video")[:80])
    start_seconds = max(0.0, float(start or 0.0))
    return f"""<!doctype html><html><head><meta charset="utf-8">
<title>{safe_title}</title><style>
html,body {{ margin:0; height:100%; background:#000; overflow:hidden;
  font:12px system-ui,sans-serif; }}
#v {{ width:100%; height:calc(100% - 38px); object-fit:contain; background:#000; }}
#bar {{ display:flex; align-items:center; gap:8px; height:38px;
  padding:0 10px; background:#141b2b; color:#e6edf3;
  border-top:1px solid #2a3450; }}
button {{ background:transparent; border:0; color:#e6edf3; cursor:pointer;
  font-size:15px; }}
#seek {{ flex:1; accent-color:#4f7cff; }}
#vol {{ width:70px; accent-color:#4f7cff; }}
#time {{ color:#9fb0c9; font-size:11px; white-space:nowrap; }}
</style></head><body>
<video id="v" src="{safe_url}" autoplay muted playsinline></video>
<div id="bar">
  <button id="play" title="Play / pause">⏯</button>
  <span id="time">0:00</span>
  <input id="seek" type="range" min="0" step="0.1" value="0">
  <button id="mute" title="Mute / unmute">🔇</button>
  <input id="vol" type="range" min="0" max="1" step="0.05" value="0.8">
</div>
<script>
const START = {start_seconds};
{_CONTROLS_JS}
</script></body></html>"""


def embed_html(url: str, title: str) -> str:
    """The YouTube embed pop-out page (the embed player has its own
    controls; volume/unmute happens in the player itself)."""
    safe_url = _html.escape(str(url), quote=True)
    safe_title = _html.escape(str(title or "Video")[:80])
    return f"""<!doctype html><html><head><meta charset="utf-8">
<title>{safe_title}</title><style>
html,body {{ margin:0; height:100%; background:#000; overflow:hidden; }}
iframe {{ width:100%; height:100%; border:0; }}
</style></head><body>
<iframe src="{safe_url}" allow="autoplay; encrypted-media; picture-in-picture"
  allowfullscreen></iframe>
</body></html>"""
