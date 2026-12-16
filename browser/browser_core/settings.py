"""Persistent browser settings stored as JSON."""

from __future__ import annotations

import contextlib
import copy
import json
import os
import secrets
import sys
import time
from pathlib import Path
from urllib.parse import quote_plus


def _data_dir() -> Path:
    if getattr(sys, "frozen", False):
        # Packaged build: per-user data dir (writable even under Program Files,
        # survives reinstalls — same model as Chrome/VS Code).
        base = os.environ.get("LOCALAPPDATA", "").strip()
        if base:
            return Path(base) / "LuckyDBrowser"
        # Fallback when LOCALAPPDATA is missing (rare) — not Path("").
        return Path.home() / "AppData" / "Local" / "LuckyDBrowser"
    return Path(__file__).resolve().parent.parent / "data"


DATA_DIR = _data_dir()
SETTINGS_PATH = DATA_DIR / "settings.json"

SEARCH_ENGINES = {
    "Bing": "https://www.bing.com/search?q={query}",
    "DuckDuckGo": "https://duckduckgo.com/?q={query}",
    "Brave": "https://search.brave.com/search?q={query}",
    "Startpage": "https://www.startpage.com/sp/search?query={query}",
}

DEFAULTS = {
    "homepage": "newtab",  # "newtab" or a full URL
    "search_engine": "DuckDuckGo",
    "adblock_enabled": True,
    # Per-site ad-block exceptions (10.9.7 continuation): hosts whose
    # PAGES keep all subresources — persisted, toggled via the Control
    # API /adblock/site and the Settings dialog.
    "adblock_site_exceptions": [],
    "download_dir": "",  # empty = system Downloads folder
    "zoom_factor": 1.0,
    # Session restore: "restore" reopens last session's tabs on launch,
    # "newtab" always starts fresh. Incognito windows are never saved.
    "startup_mode": "restore",
    # Bookmark bar under the navigation toolbar (Ctrl+Shift+B toggles).
    "bookmark_bar_visible": True,
    # Zoom: remember per-site levels (origin -> factor) in addition to the
    # global "zoom_factor" default above.
    "zoom_remember": True,
    "zoom_levels": {},
    # Browser Control API (localhost HTTP control of the live browser —
    # lets the luckyd-code.exe harness drive tabs; see browser/README.md).
    "browser_api_enabled": True,
    "browser_api_port": 9777,
    # Auto-generated on first run by SettingsStore — binding to 127.0.0.1
    # does NOT make this safe to leave
    # unauthenticated, since any page open in the browser itself can still
    # reach it with a normal cross-origin fetch(). Do not hand-set to "".
    "browser_api_token": "",
    # Embedded terminal: which LuckyD Code CLI to spawn. Empty = auto-detect
    # (Desktop exe → repo exe → live source). Set a full path to force one.
    "terminal_cli": "",
    # 2nd agent: standalone coding-agent CLI (exe, main.py, or run.bat).
    # Empty = auto-detect the coding-agent checkout on the Desktop.
    "terminal_cli2": "",
    # Port of the WebSocket↔PTY bridge the /terminal tab connects to.
    "terminal_port": 9881,
    # Auto-generated on first run if empty, same rationale as browser_api_token
    # — carried in the HttpOnly luckyd_term session cookie since the browser
    # WebSocket API can't set an Authorization header (4.0).
    "terminal_token": "",
    # Full-agent mode is on for new profiles; users can still opt out in the
    # sidebar, and that choice is persisted separately from auto-start.
    "harness_mode": True,
    "harness_autostart": True,
    # 10.9.1 new-user setup: the browser runs the bundled LuckyD-Bootstrap.ps1
    # once on first launch (installer marker opt-in), then records it here so
    # it never repeats. Users can re-run it from Start Menu > Agent Setup.
    "first_run_setup": True,
    "first_run_setup_done": False,
    "first_run_setup_groups": "core,free,ollama",
    # Auto-update: silently check for a newer release shortly after launch.
    "update_auto_check": True,
    # A version tag the user chose to skip (don't prompt for it again).
    "update_skipped_version": "",
    # Userscripts disabled by name (persisted in settings.json as
    # "userscript_disabled": [names]). Built-ins (YouTube ad-block,
    # video speed) are safe defaults, so nothing is disabled out of the box.
    "userscript_disabled": [],
    # HTTPS-Only: upgrade public http:// navigations to https://. Localhost
    # and private LAN addresses are never rewritten.
    "https_only": True,
    # Memory saver: freeze then discard idle background tabs.
    "memory_saver": True,
    "memory_saver_freeze_sec": 300,
    "memory_saver_discard_sec": 900,
    # Video decoding mode (see VIDEO_DECODE_MODES / webengine_chromium_flags):
    # "balanced" (default) allows hardware decode + GPU compositing/raster
    # with the sRGB color pin — smooth YouTube on GPUs with a working VP9
    # hardware path, correct colors on the software path. "software" forces
    # software decode (safest colors on drivers whose hardware video path is
    # broken — 2022-era AMD showed grayscale/tinted). "hardware" is the
    # no-flags fast path. Takes effect on restart (Chromium flags are read
    # once at engine startup). The legacy boolean "hw_video_decode" is kept
    # in sync by migration/the Settings dialog for older builds.
    "video_decode_mode": "balanced",
    # CDP remote debugging on loopback only. Default OFF since 2026-12-15:
    # an always-open CDP port is an automation tell that YouTube's pre-play
    # attestation keys on (fresh-context + CDP testing here and on real
    # Chromium 159 got the stream cut ~30-60s in every run; manual
    # no-CDP sessions with a consistent identity do not). The agent's CDP
    # driver + GPU-safe screenshots need the port at engine startup (it
    # cannot be enabled at runtime) - flip Settings > Advanced to enable
    # when you use the AI sidebar's page vision / tab-driving. Same trust
    # domain as the localhost control server. Takes effect on restart.
    "cdp_debugging": False,
    # 7.0 one-window model (Phase 2): these shipped in the UI/settings file
    # before they were registered here, so fresh SettingsStore defaults and
    # headless tests saw KeyErrors/missing toggles. Canonical values:
    "vertical_tabs": False,
    "dashboard_newtab": True,
    "assistant_visible_startup": True,
    # Custom browser display name (2026-10-22): "" = the default
    # "LuckyD Browser". In-app surfaces only (window title, homepage
    # greeting, About) — never the exe/installer/package identity.
    "browser_display_name": "",
    "theme": "neon",
    "ai_provider": "",
    "ai_model_overrides": {},
    # In-page translation (browser_core/translate.py): target language for
    # the auto-offer bar + per-site opt-outs ("never offer on this site").
    "translate_target_lang": "en",
    "translate_site_exceptions": [],
    "update_last_checked": "",
    "last_seen_version": "",
}


DEFAULT_DISPLAY_NAME = "LuckyD Browser"


def display_name(settings=None) -> str:
    """The browser's user-facing display name.

    The user's custom name (Settings → Appearance → Browser name) when one
    is set; empty/whitespace (or no settings) falls back to the default.
    Display only — executable, installer and package identity never change.
    """
    try:
        custom = str(settings.get("browser_display_name", "") or "").strip() if settings else ""
    except Exception:
        custom = ""
    return custom or DEFAULT_DISPLAY_NAME


class SettingsStore:
    """Tiny JSON key/value store with defaults and safe writes."""

    def __init__(self, path: Path = SETTINGS_PATH):
        self._path = path
        self._data = copy.deepcopy(DEFAULTS)
        self.load()
        # Fresh install (or defaults reset): the CDP default-off marker is
        # only stamped by load() when a settings file already exists, so a
        # brand-new file carried no marker — and the user's FIRST explicit
        # CDP opt-in (Settings > Advanced) was indistinguishable from the
        # old persisted default: the next store constructed anywhere
        # (next launch, profile.py's desktop_ua(), …) re-loaded that
        # file, "migrated" the opt-in back off and saved it. The user had
        # to opt in twice before it stuck. Stamp the marker here so the
        # very first save records it; load() stamps (and flips) old files.
        changed = not self._data.get("cdp_default_off_migrated")
        if changed:
            self._data["cdp_default_off_migrated"] = True
        changed = self._ensure_local_tokens() or changed
        changed = self._sync_legacy_video_decode_bool() or changed
        if changed:
            self.save()

    def load(self) -> None:
        try:
            if self._path.exists():
                # utf-8-sig accepts the UTF-8 BOM that PowerShell 5's Set-Content
                # prepends — without it the BOM breaks JSON parsing silently and
                # settings silently fall back to defaults (ask me how I know).
                text = self._path.read_text(encoding="utf-8-sig")
                try:
                    loaded = json.loads(text)
                except Exception as exc:
                    # Preserve corrupt file for debugging instead of silently dropping.
                    with contextlib.suppress(Exception):
                        corrupt = self._path.with_name(f"settings.corrupt.{int(time.time())}.json")
                        self._path.replace(corrupt)
                    raise exc
                if isinstance(loaded, dict):
                    self._data.update(loaded)
                    changed = self._migrate_legacy_terminal_cli()
                    changed = self._migrate_retired_search_engine() or changed
                    changed = self._migrate_video_decode_mode(loaded) or changed
                    changed = self._migrate_cdp_default_off(loaded) or changed
                    if changed:
                        self.save()
        except Exception:
            pass  # corrupted settings fall back to defaults

    def _migrate_retired_search_engine(self) -> bool:
        """Move users off search engines we no longer offer.

        Google was removed as a built-in provider: its bot challenge turns a
        meaningful share of searches into a dead end. Users who had it saved
        fall back to the DuckDuckGo default instead of a blank picker entry.
        """
        raw = str(self._data.get("search_engine", "") or "").strip()
        if raw.casefold() != "google":
            return False
        self._data["search_engine"] = DEFAULTS["search_engine"]
        return True

    def _migrate_video_decode_mode(self, loaded: dict) -> bool:
        """Map the retired hw_video_decode boolean onto video_decode_mode.

        Explicit True (hardware opt-in) becomes "balanced" — hardware
        decode kept, sRGB pin added. Explicit False (software choice made
        for color safety) stays "software", now with the faster flags.
        Files with neither key keep the DEFAULTS mode ("balanced").
        """
        changed = False
        if "video_decode_mode" in loaded:
            mode = normalize_video_decode_mode(loaded.get("video_decode_mode"))
        elif loaded.get("hw_video_decode") is True:
            mode = "balanced"
        elif "hw_video_decode" in loaded:
            mode = "software"
        else:
            mode = normalize_video_decode_mode(self._data.get("video_decode_mode"))
        if self._data.get("video_decode_mode") != mode:
            self._data["video_decode_mode"] = mode
            changed = True
        return self._sync_legacy_video_decode_bool() or changed

    def _sync_legacy_video_decode_bool(self) -> bool:
        """Keep "hw_video_decode" mirroring the mode for older builds.

        True means "hardware path allowed" (balanced/hardware), False
        means software decode. Only the mismatch case writes.
        """
        legacy = normalize_video_decode_mode(self._data.get("video_decode_mode")) != "software"
        if self._data.get("hw_video_decode") is not legacy:
            self._data["hw_video_decode"] = legacy
            return True
        return False

    def _migrate_cdp_default_off(self, loaded: dict) -> bool:
        """One-time: clear the old-persisted ``cdp_debugging: true`` default.

        Before 2026-12-15 CDP was ON by default, so every existing
        settings.json materialised ``"cdp_debugging": true``. Without this
        migration upgraded installs would keep the always-open CDP port —
        an automation tell YouTube's pre-play attestation keys on —
        forever, never picking up the default-off fix. Flip it off once,
        recorded by ``cdp_default_off_migrated`` so a later explicit
        opt-in (Settings > Advanced, or LUCKYD_CDP_DEBUG=1) sticks.
        """
        if loaded.get("cdp_default_off_migrated"):
            return False
        self._data["cdp_default_off_migrated"] = True
        if self._data.get("cdp_debugging") is True:
            self._data["cdp_debugging"] = False
        return True

    def _migrate_legacy_terminal_cli(self) -> bool:
        """Repair the old terminal setting that targeted the HQ web server.

        Older browser releases wrote ``luckyd-code.exe`` into ``terminal_cli``.
        That executable runs ``web_server.py`` and has no interactive prompt,
        so terminal tabs appeared to hang.  Replace it with the sibling
        ``luckyd-cli.exe`` when available; otherwise clear it so normal
        auto-discovery can select the packaged interactive CLI.
        """
        raw = str(self._data.get("terminal_cli", "") or "").strip()
        if not raw:
            return False
        # Expand %VARS% / ~ so is_file check works for user-copied paths.
        expanded = Path(os.path.expandvars(os.path.expanduser(raw)))
        if expanded.name.casefold() != "luckyd-code.exe":
            return False
        cli = expanded.with_name("luckyd-cli.exe")
        self._data["terminal_cli"] = str(cli) if cli.is_file() else ""
        return True

    def _ensure_local_tokens(self) -> bool:
        """Create secrets for localhost control surfaces on first run.

        Loopback is not a trust boundary for browser features: an arbitrary
        website can ask the user's browser to connect to a loopback port.
        Both the tab-control HTTP API and the terminal's WebSocket-to-PTY
        bridge therefore need unguessable, per-profile credentials.  The
        values stay in the user's settings file and never need to be entered
        manually.
        """
        changed = False
        for key in ("browser_api_token", "terminal_token"):
            if not str(self._data.get(key, "") or "").strip():
                self._data[key] = secrets.token_urlsafe(32)
                changed = True
        return changed

    def save(self) -> bool:
        """Persist settings atomically. Returns True on success; logs and
        returns False on failure instead of silently dropping the write."""
        tmp = None
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            # Unique tmp name per process: a second window/process saving at
            # the same moment must not clobber this staging file (the final
            # replace is last-writer-wins; a torn shared tmp is corruption).
            tmp = self._path.with_name(
                f"{self._path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
            )
            tmp.write_text(json.dumps(self._data, indent=2), encoding="utf-8")
            # Atomic replace — power loss or AV lock can't leave a truncated file.
            tmp.replace(self._path)
        except Exception as exc:
            print(f"[settings] save failed for {self._path}: {exc}")
            return False
        finally:
            if tmp is not None:
                with contextlib.suppress(Exception):
                    tmp.unlink(missing_ok=True)
        return True

    def get(self, key: str, default=None):
        return self._data.get(key, default)

    def set(self, key: str, value) -> None:
        # Skip the disk write when nothing changed — callers like per-site
        # zoom memory re-assert the same value on ordinary navigations,
        # and each save is a full-file write + atomic replace.
        #
        # get() hands out the live object, so a caller that mutated a dict or
        # list in place and passes the SAME object back (ai_sidebar's model
        # overrides) would always compare equal to itself — that case must
        # still save. Skip only for immutable scalars or a distinct-but-equal
        # container (e.g. zoom.remember() returns a fresh dict).
        if key in self._data:
            current = self._data[key]
            if current == value and (
                current is not value
                or isinstance(value, (str, int, float, bool, bytes, type(None)))
            ):
                return
        self._data[key] = value
        self.save()

    def search_url_for(self, query: str) -> str:
        engine = str(self._data.get("search_engine", "DuckDuckGo"))
        template = SEARCH_ENGINES.get(engine, SEARCH_ENGINES["DuckDuckGo"])
        return template.format(query=quote_plus(query))


#: Video-decode modes, fastest/smoothest first. See DEFAULTS.
VIDEO_DECODE_MODES = ("balanced", "software", "hardware")


def normalize_video_decode_mode(value: object) -> str:
    """Canonical video-decode mode for a stored value (never raises).

    Accepts the mode names plus the legacy boolean: True (the old opt-in to
    hardware decoding) maps to "balanced" — hardware decode with the sRGB
    pin, the fast path that does not reintroduce the tint bug — and False
    maps to "software". Unknown/missing values fall back to "balanced".
    """
    if value is True:
        return "balanced"
    if value is False:
        return "software"
    text = str(value or "").strip().lower()
    return text if text in VIDEO_DECODE_MODES else "balanced"


def effective_video_decode_mode(settings=None) -> str:
    """The mode a settings store/dict will actually run with.

    Prefers "video_decode_mode"; falls back to the legacy
    "hw_video_decode" boolean so an unmigrated store still resolves.
    """
    get = getattr(settings, "get", None)
    if callable(get):
        try:
            mode = get("video_decode_mode", None)
            if mode is not None:
                return normalize_video_decode_mode(mode)
            return normalize_video_decode_mode(get("hw_video_decode", None))
        except Exception:
            pass
    elif isinstance(settings, dict):
        if settings.get("video_decode_mode") is not None:
            return normalize_video_decode_mode(settings.get("video_decode_mode"))
        return normalize_video_decode_mode(settings.get("hw_video_decode"))
    return "balanced"


def webengine_chromium_flags(mode: object = "balanced") -> str:
    """Extra QTWEBENGINE_CHROMIUM_FLAGS for a video-decode mode.

    ``--force-color-profile=srgb`` pins YUV→RGB conversion to sRGB —
    without it Chromium converts with BT.601 coefficients and YouTube
    renders visibly wrong colors. It is kept in BOTH the balanced and
    software modes: it costs nothing measurable and is what makes GPU
    compositing safe to leave on.

    The old software default also passed --disable-gpu-compositing and
    --disable-gpu-rasterization. Measured on the Ryzen 5 5600G dev box
    (Chromium 140, 1080p60 YouTube): dropping just those two flags cut
    process CPU by ~29% during playback with no dropped-frame increase —
    the broken path on old drivers is hardware *video decode*, not page
    compositing/rasterization, so only decode is disabled in software
    mode now. Pure function so main.py can apply it before QtWebEngine
    starts (and tests can pin it).
    """
    canonical = normalize_video_decode_mode(mode)
    if canonical == "hardware":
        return ""
    if canonical == "software":
        return "--disable-accelerated-video-decode --force-color-profile=srgb"
    return "--force-color-profile=srgb"


#: Loopback-only CDP endpoint (Qt WebEngine accepts no other host:port).
CDP_DEBUG_ENDPOINT = "127.0.0.1:9222"


def cdp_debugging_endpoint(settings=None, env=None) -> str | None:
    """Effective CDP endpoint, or None when remote debugging is disabled.

    ``LUCKYD_CDP_DEBUG=0/1`` overrides the ``cdp_debugging`` setting.
    Fails CLOSED: no explicit setting or env opt-in means no CDP port -
    an always-open automation port is a YouTube pre-play attestation
    tell (see the cdp_debugging default note above). Pure function so
    main.py can apply it before QtWebEngine starts (and tests can pin
    it).
    """
    env = {} if env is None else env
    flag = str(env.get("LUCKYD_CDP_DEBUG", "") or "").lower().strip()
    if flag in ("0", "false", "no", "off"):
        return None
    if flag in ("1", "true", "yes", "on"):
        return CDP_DEBUG_ENDPOINT
    if settings is not None:
        get = getattr(settings, "get", None)
        try:
            if callable(get):
                return CDP_DEBUG_ENDPOINT if get("cdp_debugging", False) else None
            if isinstance(settings, dict):
                return CDP_DEBUG_ENDPOINT if settings.get("cdp_debugging", False) else None
        except Exception:
            pass
    return None
