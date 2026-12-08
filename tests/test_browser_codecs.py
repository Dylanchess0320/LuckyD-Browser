"""Engine codec capability contracts (stability round, 2026-12-07).

PySide6's Qt WebEngine ships without proprietary codecs (compile-time
flag, statically linked FFmpeg — no drop-in pack exists). These tests pin
the detection that turns that fact into an honest one-time notice:

* ``classify_codec_support`` — codec-qualified MIME strings only; a bare
  container 'maybe' never counts as H.264 support.
* ``codecs_missing`` — either codec missing counts (Chromium refuses an
  mp4 whose AAC track it cannot decode).
* ``codec_notice_text`` — notices fire only when codecs are truly missing
  and the probe actually ran; a failed probe must never nag the user.
* ``CODEC_PROBE_JS`` — probes exactly the codec-qualified strings and
  returns JSON.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_BROWSER_DIR = _REPO_ROOT / "browser"
if str(_BROWSER_DIR) not in sys.path:
    sys.path.append(str(_BROWSER_DIR))
if str(_REPO_ROOT) not in sys.path:
    sys.path.append(str(_REPO_ROOT))

from browser_core.codecs import (
    CODEC_PROBE_JS,
    classify_codec_support,
    codec_notice_text,
    codecs_missing,
)

# The empirical result from the real engine (PySide6 6.11.3, probed
# 2026-12-07 via qa-logs/repro_crash_media.py): open codecs play,
# proprietary ones are absent.
_STOCK_WHEEL_REPORT = {"h264": "", "h264_high": "", "aac": "", "vp9": "probably"}

# A codec-enabled custom build answers "probably" for the avc1/aac
# codec-qualified strings.
_CODEC_ENABLED_REPORT = {
    "h264": "probably",
    "h264_high": "probably",
    "aac": "probably",
    "vp9": "probably",
}


def test_classify_detects_stock_wheel_as_missing() -> None:
    support = classify_codec_support(_STOCK_WHEEL_REPORT)
    assert support == {"h264": False, "aac": False, "vp9": True, "probed": True}


def test_classify_detects_codec_enabled_build() -> None:
    support = classify_codec_support(_CODEC_ENABLED_REPORT)
    assert support["h264"] is True and support["aac"] is True and support["probed"] is True


def test_classify_accepts_maybe_as_supported() -> None:
    support = classify_codec_support({"h264": "maybe", "h264_high": "", "aac": "maybe", "vp9": ""})
    assert support["h264"] is True and support["aac"] is True


def test_classify_h264_high_alone_counts() -> None:
    support = classify_codec_support({"h264": "", "h264_high": "probably", "aac": "", "vp9": ""})
    assert support["h264"] is True


def test_classify_bare_container_maybe_is_not_h264() -> None:
    # A page probing only the bare 'video/mp4' container gets 'maybe'
    # with no decoder present — that must never read as H.264 support.
    support = classify_codec_support({"h264": "", "h264_high": "", "aac": "", "vp9": ""})
    assert support["h264"] is False


def test_classify_unprobed_input() -> None:
    for bad in (None, "probably", 42, [], {}):
        support = classify_codec_support(bad)
        assert support["probed"] is False
        assert support["h264"] is None and support["aac"] is None


def test_codecs_missing_requires_both() -> None:
    assert codecs_missing(classify_codec_support(_STOCK_WHEEL_REPORT)) is True
    assert codecs_missing(classify_codec_support(_CODEC_ENABLED_REPORT)) is False
    # Either codec missing counts: Chromium refuses an mp4 whose AAC
    # audio track it cannot decode even if the video track alone plays.
    assert codecs_missing({"h264": True, "aac": False, "vp9": True, "probed": True}) is True


def test_codecs_missing_unknown_when_unprobed() -> None:
    assert codecs_missing(None) is None
    assert codecs_missing({}) is None
    assert codecs_missing({"probed": False, "h264": True, "aac": True}) is None


def test_notice_fires_for_stock_wheel() -> None:
    text = codec_notice_text(classify_codec_support(_STOCK_WHEEL_REPORT))
    assert text is not None
    # Honest explanation, not a bug report: names the constraint, says
    # what still works, and points at the docs.
    assert "H.264" in text and "YouTube" in text
    assert "default browser" in text
    assert "README" in text


def test_notice_silent_when_codecs_ok_or_unprobed() -> None:
    assert codec_notice_text(classify_codec_support(_CODEC_ENABLED_REPORT)) is None
    # A failed probe must never nag the user.
    assert codec_notice_text({"probed": False}) is None
    assert codec_notice_text(None) is None


def test_probe_js_uses_codec_qualified_strings() -> None:
    for needle in (
        'codecs="avc1.42E01E"',
        'codecs="avc1.640028"',
        'codecs="mp4a.40.2"',
        'codecs="vp9"',
    ):
        assert needle in CODEC_PROBE_JS
    # Returns JSON so the Python side can classify it.
    assert "JSON.stringify" in CODEC_PROBE_JS
    # No bare-container probe: 'video/mp4' alone answers 'maybe' with no
    # H.264 decoder present and would corrupt the classification.
    assert "cp('video/mp4')" not in CODEC_PROBE_JS
    # Offscreen IIFE — safe to runJavaScript verbatim.
    assert CODEC_PROBE_JS.startswith("(function () {") and CODEC_PROBE_JS.rstrip().endswith("})()")


def test_probe_report_round_trips_through_json() -> None:
    # Simulate the engine answering with the stock-wheel values.
    raw = json.dumps(_STOCK_WHEEL_REPORT)
    support = classify_codec_support(json.loads(raw))
    assert codecs_missing(support) is True
