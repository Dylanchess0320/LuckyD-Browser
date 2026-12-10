"""Headless coverage for LuckyD Browser 3.9 daily-driver upgrades."""

from __future__ import annotations

from pathlib import Path

from browser.browser_core.https_only import is_upgradable, upgrade_url
from browser.browser_core.lifecycle import (
    ACTIVE,
    DISCARDED,
    FROZEN,
    is_protected_url,
    next_state,
    should_protect,
)
from browser.browser_core.permissions import (
    ALLOW,
    ASK,
    DENY,
    PermissionStore,
    feature_key,
    feature_label,
    origin_of,
)
from browser.browser_core.settings import DEFAULTS
from browser.browser_core.workspaces import WorkspaceStore, sanitize_tabs


def test_https_only_upgrades_public_http() -> None:
    assert is_upgradable("http://example.com/a")
    assert upgrade_url("http://example.com/a") == "https://example.com/a"
    assert upgrade_url("http://example.com:80/x?q=1") == "https://example.com/x?q=1"
    assert upgrade_url("https://example.com/") is None


def test_https_only_skips_localhost_and_lan() -> None:
    for url in (
        "http://127.0.0.1:9777/dashboard",
        "http://localhost/hq",
        "http://192.168.1.1/",
        "http://10.0.0.5/admin",
        "http://printer.local/",
        "file:///C:/page.html",
    ):
        assert not is_upgradable(url), url
        assert upgrade_url(url) is None


def test_permission_store_round_trip(tmp_path: Path) -> None:
    store = PermissionStore(tmp_path / "permissions.json")
    origin = origin_of("https://meet.example.com/room")
    assert origin == "https://meet.example.com"
    assert store.get(origin, "camera") == ASK
    store.set(origin, "camera", ALLOW)
    store.set(origin, "microphone", DENY)
    again = PermissionStore(tmp_path / "permissions.json")
    assert again.get(origin, "camera") == ALLOW
    assert again.get(origin, "microphone") == DENY
    again.clear_origin(origin)
    assert again.get(origin, "camera") == ASK
    assert feature_key("MediaVideoCapture") == "camera"
    assert "Camera" in feature_label("camera")


def test_workspace_store_create_switch_delete(tmp_path: Path) -> None:
    store = WorkspaceStore(tmp_path / "workspaces.json")
    tabs = sanitize_tabs(
        [
            {"url": "https://example.com", "title": "Example", "pinned": True},
            {"url": "about:blank", "title": "skip me"},
            {"url": "https://news.example", "title": "News"},
        ]
    )
    assert len(tabs) == 2
    created = store.create("Research", tabs, current=1)
    assert store.active_id == created["id"]
    assert store.get(created["id"])["tabs"][0]["pinned"]
    other = store.create("Shopping", [{"url": "https://shop.example", "title": "Shop"}], 0)
    assert len(store.list()) == 2
    store.set_active(created["id"])
    assert store.active_id == created["id"]
    store.delete(other["id"])
    assert store.get(other["id"]) is None
    assert store.active_id == created["id"]


def test_memory_saver_policy() -> None:
    assert is_protected_url("http://127.0.0.1:9777/dashboard")
    assert is_protected_url("http://localhost:8000/hq")
    assert not is_protected_url("https://example.com/article")
    assert should_protect(url="https://a.com", is_current=True, pinned=False, audible=False)
    assert should_protect(url="https://a.com", is_current=False, pinned=True, audible=False)
    assert should_protect(url="https://a.com", is_current=False, pinned=False, audible=True)
    assert not should_protect(url="https://a.com", is_current=False, pinned=False, audible=False)
    assert next_state(10) == ACTIVE
    assert next_state(5 * 60) == FROZEN
    assert next_state(15 * 60) == DISCARDED
    assert next_state(120, freeze_after=30, discard_after=60) == DISCARDED


def test_new_defaults_are_on() -> None:
    assert DEFAULTS["https_only"] is True
    assert DEFAULTS["memory_saver"] is True
    assert DEFAULTS["memory_saver_freeze_sec"] == 300
    assert DEFAULTS["memory_saver_discard_sec"] == 900


def test_balanced_video_decode_is_default() -> None:
    """Balanced default: hardware decode allowed, sRGB pin kept.

    The previous software default also disabled GPU compositing and
    rasterization, which measured ~29% extra CPU during 1080p60 YouTube
    playback for no color benefit — only the decode path is disabled in
    the software mode now.
    """
    from browser.browser_core.settings import webengine_chromium_flags

    assert DEFAULTS["video_decode_mode"] == "balanced"
    assert webengine_chromium_flags("balanced") == "--force-color-profile=srgb"
    assert webengine_chromium_flags("software") == (
        "--disable-accelerated-video-decode --force-color-profile=srgb"
    )
    assert webengine_chromium_flags("hardware") == ""
    # Legacy booleans normalize onto the same modes (True = hardware path
    # allowed -> balanced, False = software choice).
    assert webengine_chromium_flags(True) == "--force-color-profile=srgb"
    assert webengine_chromium_flags(False) == (
        "--disable-accelerated-video-decode --force-color-profile=srgb"
    )
    assert webengine_chromium_flags("nonsense") == "--force-color-profile=srgb"
    assert webengine_chromium_flags(None) == "--force-color-profile=srgb"


def test_video_decode_mode_migration(tmp_path: Path) -> None:
    """Legacy hw_video_decode booleans map onto video_decode_mode once,
    and the boolean stays mirrored for older builds."""
    import json

    from browser.browser_core.settings import SettingsStore

    def store_with(payload: dict) -> SettingsStore:
        p = tmp_path / "settings.json"
        p.write_text(json.dumps(payload), encoding="utf-8")
        return SettingsStore(p)

    hw = store_with({"hw_video_decode": True})
    assert hw.get("video_decode_mode") == "balanced"
    assert hw.get("hw_video_decode") is True

    sw = store_with({"hw_video_decode": False})
    assert sw.get("video_decode_mode") == "software"
    assert sw.get("hw_video_decode") is False

    explicit = store_with({"video_decode_mode": "hardware", "hw_video_decode": False})
    assert explicit.get("video_decode_mode") == "hardware"
    assert explicit.get("hw_video_decode") is True  # re-synced from the mode

    fresh = SettingsStore(tmp_path / "fresh.json")
    assert fresh.get("video_decode_mode") == "balanced"
    assert fresh.get("hw_video_decode") is True


def test_ai_sidebar_width_is_stable() -> None:
    """The AI dock must not auto-resize the page while it processes.

    Regression: the dock took its width from the contents' sizeHint
    (293px pre-polish jumping to 368px, and drifting again whenever the
    model combos populated or the agent buttons appeared), visibly
    stretching/resizing the browser on page load. The fix pins a constant
    minimum width + combo minimum-contents lengths and allocates a stable
    360px width from showEvent after layout polish.
    """
    root = Path(__file__).resolve().parent.parent / "browser" / "browser_ui"
    sidebar = (root / "ai_sidebar.py").read_text(encoding="utf-8")
    assert "self.setMinimumWidth(320)" in sidebar
    assert "body.setMinimumWidth(320)" in sidebar
    assert sidebar.count("setMinimumContentsLength(12)") == 2

    main_window = (root / "main_window.py").read_text(encoding="utf-8")
    assert "def _settle_ai_sidebar_width" in main_window
    assert "resizeDocks" in main_window and "[360]" in main_window
    assert "_ai_width_settled" in main_window


def test_youtube_smoothness_userscripts() -> None:
    """AV1 block exists and the ad-block script avoids seek-time fights
    and per-mutation full-document scans (regression anchors)."""
    root = Path(__file__).resolve().parent.parent / "browser" / "assets" / "userscripts"
    av1 = (root / "youtube-av1-block.user.js").read_text(encoding="utf-8")
    assert "av01" in av1 and "canPlayType" in av1
    assert "powerEfficient" in av1  # self-reverts on hardware-AV1 GPUs
    assert "@run-at" in av1 and "document-start" in av1

    adblock = (root / "youtube-adblock.user.js").read_text(encoding="utf-8")
    # never act while the user is seeking (skip-ahead freeze guard)
    assert "v.seeking" in adblock
    # observer inspects added nodes instead of full-document scans
    assert "addedNodes" in adblock
    # unchanged player responses pass through untouched
    assert "if(!stripAdSlots(json))return resp;" in adblock
