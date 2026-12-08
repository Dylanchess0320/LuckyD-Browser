"""Engine media-codec capability detection + honest UX for missing H.264/AAC.

Why this exists (stability round, 2026-12-07): the stock PyPI PySide6
wheels build Qt WebEngine WITHOUT proprietary codecs — a compile-time flag
(``-webengine-proprietary-codecs``) gated inside Chromium. Qt WebEngine
6.8+ loads its LGPL FFmpeg DLLs at runtime (frozen builds must bundle
them), but Qt's builds contain no H.264/AAC decoders, and swapping DLLs
cannot add codecs the engine refuses at build time (no drop-in codec
pack exists, unlike Electron).
Empirically, on PySide6 6.11.3 / Chromium 140:

* ``canPlayType('video/mp4; codecs="avc1.42E01E"')`` -> ``''``
* ``canPlayType('audio/mp4; codecs="mp4a.40.2"')``   -> ``''``
* a real H.264+AAC mp4 fails with ``MEDIA_ELEMENT_ERROR: Format error``
* VP9 / Opus / WebM play fine — which is why YouTube works (it serves
  open codecs to Chromium-family UAs) while H.264-only videos do not.

Enabling the codecs requires a custom Qt WebEngine build, and SHIPPING the
result means redistributing patent-pool-licensed codecs (Qt's own warning:
distributors must acquire the licences). That is deliberately NOT done
here — it is a decision for the project owner. Instead, the browser
detects the gap once at startup and explains it, so a failed video reads
as a known licensing constraint instead of a mysterious bug.

This module is Qt-free: the JS probe constant, the classification, and the
notice text are pure contracts (see tests/test_browser_codecs.py); the
one-shot QWebEnginePage plumbing lives in browser_app.BrowserApp.
"""

from __future__ import annotations

# Evaluated in an offscreen page. Codec-qualified MIME strings only: the
# bare 'video/mp4' container can answer 'maybe' with no H.264 decoder
# present, so it is useless as evidence. VP9 is the open-codec control.
CODEC_PROBE_JS = """(function () {
  var v = document.createElement('video');
  function cp(t) { try { return v.canPlayType(t); } catch (e) { return ''; } }
  return JSON.stringify({
    h264: cp('video/mp4; codecs="avc1.42E01E"'),
    h264_high: cp('video/mp4; codecs="avc1.640028"'),
    aac: cp('audio/mp4; codecs="mp4a.40.2"'),
    vp9: cp('video/webm; codecs="vp9"')
  });
})()"""

# Longer explainer for /status consumers and docs. Keep factual: what is
# missing, what still works, why, and what to do about it.
CODEC_EXPLAINER = (
    "This engine build ships without H.264/AAC decoders (Qt WebEngine is "
    "built without proprietary codecs, and redistributing codec-enabled "
    "builds requires patent licences). VP9/Opus/WebM play fine, so YouTube "
    "and most sites work; H.264-only videos fail with a format error. Open "
    "those in your default browser, or ask the project owner about a "
    "codec-enabled custom build."
)


def classify_codec_support(report: object) -> dict:
    """Turn a CODEC_PROBE_JS result into ``{h264, aac, vp9, probed}``.

    ``h264``/``aac`` are True only when a codec-qualified MIME string was
    "probably"/"maybe" playable. A report carrying none of the expected
    keys (None, junk, or an empty object) yields ``probed: False`` and
    None values, so a malformed probe can never masquerade as a missing
    codec and trigger the user-facing notice.
    """
    if not isinstance(report, dict) or not (
        {"h264", "h264_high", "aac", "vp9"} & report.keys()
    ):
        return {"h264": None, "aac": None, "vp9": None, "probed": False}

    def _ok(value: object) -> bool:
        return value in ("probably", "maybe")

    return {
        "h264": _ok(report.get("h264")) or _ok(report.get("h264_high")),
        "aac": _ok(report.get("aac")),
        "vp9": _ok(report.get("vp9")),
        "probed": True,
    }


def codecs_missing(support: dict | None) -> bool | None:
    """True when the engine lacks proprietary codecs; None when unknown.

    A missing *either* counts: Chromium refuses an mp4 whose audio track
    it cannot decode even when the video track alone would play.
    """
    if not isinstance(support, dict) or not support.get("probed"):
        return None
    return not (bool(support.get("h264")) and bool(support.get("aac")))


def codec_notice_text(support: dict | None) -> str | None:
    """One-time toast copy when proprietary codecs are missing.

    Returns None when codecs are fine or the probe never ran (no nagging,
    no false alarm from a failed probe).
    """
    if codecs_missing(support) is not True:
        return None
    return (
        "Some sites' videos won't play: this build ships without the "
        "patent-licensed H.264/AAC codecs. YouTube and WebM video play "
        "fine; open a failed video in your default browser. "
        "Details: browser/README.md."
    )
