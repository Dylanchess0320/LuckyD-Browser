"""Pop-out video (PiP) — classification + player pages (essentials item 1b).

The HTML5 document-PiP path was probed live and is NOT exposed by
QtWebEngine 6.11.3 (qa-logs/probe_pip.py: ``api_present=False``), so
LuckyD PiP is the native overlay window fed by re-embedding the video.
These tests pin the decision logic that keeps it honest:

* direct http(s)/data URLs pop out;
* YouTube watch pages (blob/MSE) map to the public /embed/ player at the
  same timestamp — the #1 site keeps working;
* every other blob:/mediasource: stream is REFUSED with a user-facing
  reason, never a broken window;
* the generated player pages carry the URL/start and the unmute affordance.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO_ROOT / "browser"))
sys.path.insert(0, str(_REPO_ROOT))

from browser_core.pip import (
    _youtube_embed,
    classify_media,
    direct_html,
    embed_html,
)


def test_direct_urls_pop_out():
    d = classify_media("https://cdn.example.com/clip.webm", "https://x.example", 12.5)
    assert d["kind"] == "direct"
    assert d["url"] == "https://cdn.example.com/clip.webm"
    assert d["start"] == 12.5

    data = classify_media("data:video/webm;base64,QUJD", "", 0)
    assert data["kind"] == "direct"
    assert data["url"].startswith("data:video/")


def test_youtube_watch_maps_to_embed():
    page = "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=42s"
    d = classify_media("blob:https://www.youtube.com/uuid", page, 42.0)
    assert d["kind"] == "embed"
    assert d["url"] == (
        "https://www.youtube.com/embed/dQw4w9WgXcQ"
        "?autoplay=1&mute=1&start=42&modestbranding=1"
    )
    # The embed id must come from the page URL, never the blob src.
    assert "blob" not in d["url"]


def test_other_blob_streams_refuse_honestly():
    d = classify_media("blob:https://vimeo.com/uuid", "https://vimeo.com/12345", 5)
    assert d["kind"] == "refuse"
    assert "media-source stream" in d["reason"]
    assert "popped out" in d["reason"]

    empty = classify_media("", "https://example.com/video")
    assert empty["kind"] == "refuse"

    weird = classify_media("file:///C:/video.mp4", "")
    assert weird["kind"] == "refuse"


def test_youtube_embed_edge_cases():
    # Non-watch YouTube URLs never produce an embed.
    assert _youtube_embed("https://www.youtube.com/", 0) == ""
    assert _youtube_embed("https://www.youtube.com/shorts/abc", 0) == ""
    assert _youtube_embed("https://youtube.com/watch?v=", 0) == ""
    assert _youtube_embed("https://youtube.com/watch?v=bad id!", 0) == ""
    assert _youtube_embed("https://evil.example/watch?v=dQw4w9WgXcQ", 0) == ""
    # Mobile/music subdomains are still watch pages.
    assert _youtube_embed("https://m.youtube.com/watch?v=dQw4w9WgXcQ", 3.0) != ""


def test_classify_never_crashes_on_garbage():
    for src, page in ((None, None), ("", "x" * 500), ("blob:", ""), (123, 456)):
        d = classify_media(src, page)  # type: ignore[arg-type]
        assert d["kind"] in ("direct", "embed", "refuse")


def test_direct_html_carries_media_and_start():
    html = direct_html("https://cdn.example.com/a'b.webm", 7.5, "My Clip <script>")
    # URL is escaped so attributes can't be broken out of.
    assert "https://cdn.example.com/a&#x27;b.webm" in html
    # The TITLE is escaped (the page's own <script> tag is expected; the
    # untrusted title text must arrive entity-encoded).
    assert "&lt;script&gt;" in html
    assert "My Clip" in html
    assert "const START = 7.5" in html
    assert 'id="v"' in html and "autoplay muted playsinline" in html
    # The unmute affordance exists (autoplay policy honesty).
    assert "userUnmuted" in html


def test_embed_html_escapes_and_framing():
    html = embed_html(
        "https://www.youtube.com/embed/dQw4w9WgXcQ?autoplay=1&mute=1",
        'Title "quoted"',
    )
    assert "<iframe" in html
    assert 'allow="autoplay' in html
    assert "&quot;quoted&quot;" in html
    assert "<script>" not in html


def test_pip_userscript_exists():
    path = (
        _REPO_ROOT / "browser" / "assets" / "userscripts" / "pip-offer.user.js"
    )
    text = path.read_text(encoding="utf-8")
    assert "==UserScript==" in text
    assert "__luckydPopOutNow" in text
    assert "popOut" in text
    assert "pipOpened" in text
    # The pill must never decide classification itself — Python does.
    assert "classify" not in text.split("window.__luckydPip")[0]
    assert re.search(r"lpip", text)
