"""Domain-suffix & URL-pattern ad/tracker blocking via QWebEngineUrlRequestInterceptor.

Layer 3 adds EasyList/EasyPrivacy-scale ABP rules (easylist.py) fetched
on demand into the user data dir (filter_lists.py), with a per-site
exception list so blocking can be turned off for one site at a time.
"""

from __future__ import annotations

import contextlib
import os
import re
import time
from pathlib import Path

from browser_core.easylist import load_filter_dir
from browser_core.filter_lists import LISTS_DIR
from browser_core.loopback_auth import LoopbackAuthRegistry
from PySide6.QtWebEngineCore import QWebEngineUrlRequestInterceptor

ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"
LIST_PATH = ASSETS_DIR / "adblock.txt"

# ── Google CAPTCHA-safe allowlist ─────────────────────────────────────
# Every google.com search was landing in an unsolvable "I'm not a robot"
# sorry-image CAPTCHA. The adblocker must never break the challenge flow:
# google /search, /sorry/*, and consent.google.com must always load even if
# an aggressive list blocks "google.com" outright.
_CAPTCHA_SAFE_HOSTS = frozenset(
    {"www.google.com", "google.com", "consent.google.com", "sorry.google.com"}
)

# Consent / messaging hosts must never be blocked: they gate sign-in,
# playback, and cookie choices on Google/YouTube. Blocking them used to
# strand the consent redirect and made YouTube look like it had "broken".
_CONSENT_SAFE_HOSTS = frozenset(
    {
        "consent.google.com",
        "consent.youtube.com",
        "fundingchoicesmessages.google.com",
    }
)

# CAPTCHA-safe URL regexes — any match means NEVER block (checked before
# both Layer 1 domain blocking and Layer 2 pattern blocking).
_CAPTCHA_SAFE_RES: list[re.Pattern] = [
    re.compile(r"google\.com/sorry/"),  # CAPTCHA-safe: challenge flow
    re.compile(r"consent\.google\.com"),  # CAPTCHA-safe: consent redirect
    re.compile(r"[?&]id="),  # CAPTCHA-safe: challenge token (scoped in _is_captcha_safe_url)
    re.compile(r"/sorry/image"),  # CAPTCHA-safe: challenge image
    re.compile(r"sorry/image"),  # CAPTCHA-safe: challenge image (any prefix)
    re.compile(r"sorry/index"),  # CAPTCHA-safe: challenge page
]


def _is_captcha_safe_url(url_str: str, host: str) -> bool:
    """True when the URL is part of Google search/consent/challenge flow.

    Checked before every blocking layer so an aggressive blocklist entry
    (e.g. "google.com") can never break CAPTCHA rendering.
    """
    lowered = url_str.lower()
    host_lower = (host or "").lower()
    # Consent pages are navigation, not ads. Never block them, even if a
    # future blocklist entry (or an old installed list) contains the host.
    if host_lower in _CONSENT_SAFE_HOSTS:
        return True
    # CAPTCHA-safe: "[?&]id=" is the sorry-image challenge token — but only
    # for Google consent/sorry challenge URLs, NOT every "?id=" URL on the
    # web (otherwise ordinary ad URLs with an id param would slip through).
    id_token = re.search(r"[?&]id=", url_str)
    if id_token and (
        "google.com/sorry" in lowered
        or "consent.google" in lowered
        or "sorry/image" in lowered
        or "sorry/index" in lowered
    ):
        return True
    # CAPTCHA-safe: never break the sorry/consent challenge rendering.
    for pattern in _CAPTCHA_SAFE_RES:
        if pattern.pattern == r"[?&]id=":
            continue  # handled above with google/sorry scoping
        if pattern.search(url_str) or pattern.search(lowered):
            return True
    # CAPTCHA-safe: Google search/consent hosts always allow their
    # search and challenge paths.
    path = _url_path(url_str)
    # CAPTCHA-safe: return the host/path condition directly (ruff SIM103).
    return host_lower in _CAPTCHA_SAFE_HOSTS and (
        path.startswith("/search") or path.startswith("/sorry") or "consent.google" in lowered
    )


def _url_path(url_str: str) -> str:
    """Extract the URL path without requiring a real QUrl (test fakes too)."""
    try:
        from urllib.parse import urlsplit

        return urlsplit(url_str).path or ""
    except Exception:
        return ""


# ── Google sign-in hosts: never blocked, never rewritten ────────────
# Google refuses sign-in from browsers whose identity is inconsistent
# ("browser or app may not be secure"). The consistent identity lives in
# the PROFILE (browser_core/profile.py): one UA whose major matches the
# real engine, with engine-generated Client Hints. A previous version of
# this module rewrote sign-in request headers with a fabricated
# full-version UA and a "Google Chrome" sec-ch-ua brand; the JS-visible
# navigator.userAgent / userAgentData contradicted both, which is
# precisely the embedded-browser tell Google rejects. So the
# interceptor's only job for sign-in hosts is to stand aside: never
# block them (even if a future list entry would), never rewrite them.
GOOGLE_SIGNIN_HOSTS = frozenset({"accounts.google.com", "myaccount.google.com"})


def _is_google_signin_host(host: str) -> bool:
    """True for Google sign-in hosts — those requests pass through untouched."""
    return (host or "").lower() in GOOGLE_SIGNIN_HOSTS


# ── YouTube ad-serving URL regexes ────────────────────────────────────
# These match against the full request URL.  googlevideo.com / ytimg.com
# are deliberately NOT blocked by domain (they serve content); ad patterns
# on those hosts are matched individually.
_YT_AD_PATTERNS: list[re.Pattern] = [
    # Google IMA SDK — THE primary ad delivery mechanism for YouTube
    re.compile(r"imasdk\.googleapis\.com/"),
    re.compile(r"googleads\.g\.doubleclick\.net/"),
    # YouTube ad endpoints (specific paths only — never the player, captions,
    # embeds, watch pages, or youtubei/v1 content requests)
    re.compile(r"youtube\.com/pagead/"),
    re.compile(r"youtube\.com/get_midroll_info"),
    re.compile(r"youtube\.com/ptracking"),
    re.compile(r"youtube\.com/adunit/"),
    # YouTube Stats for Ads (telemetry)
    re.compile(r"youtube\.com/api/stats/ads"),
    re.compile(r"youtube\.com/api/stats/ads/tv"),
    re.compile(r"youtube\.com/get_midroll_"),
    # googlevideo.com ad-specific query params. Content URLs (ctier, id,
    # mime, xtags, videoplayback) must pass untouched: broad "ad" substring
    # matches broke Shorts, captions, and ordinary playback.
    re.compile(r"googlevideo\.com/.*[?&]ad=(?:1|true)\b"),
    re.compile(r"googlevideo\.com/.*[?&]ad_type="),
    re.compile(r"googlevideo\.com/.*[?&]adunit="),
    re.compile(r"googlevideo\.com/.*[?&]sideplay="),
    re.compile(r"googlevideo\.com/.*[?&]adblock="),
    re.compile(r"googlevideo\.com/.*[?&]oad="),
    # DoubleClick / AdSense
    re.compile(r"(?:pagead|static2|tdns)\.googlesyndication\.com/"),
    re.compile(r"securepubads\.g\.doubleclick\.net/"),
    re.compile(r"ad\.doubleclick\.net/"),
    re.compile(r"static\.doubleclick\.net/"),
    re.compile(r"adservice\.google\.com/"),
    # GTM & Optimize (analytics, not consent)
    re.compile(r"googletagmanager\.com/"),
    re.compile(r"googleoptimize\.com/"),
    # Third-party ad servers
    re.compile(r"2mdn\.net/"),
    re.compile(r"partneradserver\.dailymotion\.com/"),
    # VPAID / VAST ad containers (only from known ad domains)
    re.compile(r"(?:doubleclick|googlesyndication|2mdn)\.net/.*vast"),
    re.compile(r"(?:doubleclick|googlesyndication|2mdn)\.net/.*vpaid"),
]


#: Qt WebEngine resource type for a top-level document navigation.
#: Qt exposes no ``isMainFrame()`` on QWebEngineUrlRequestInfo, and the enum
#: value is stable (``ResourceTypeMainFrame == 0``).
_MAIN_FRAME_RESOURCE_TYPE = 0


def _resource_type_value(info: object) -> int | None:
    """Return a request's resource type as an int, or None if unavailable.

    PySide6 enums are not ``int`` subclasses - ``int(ResourceTypeMainFrame)``
    raises ``TypeError`` - so read ``.value`` first. Lightweight test doubles
    return plain integers, which fall through unchanged.
    """
    getter = getattr(info, "resourceType", None)
    if not callable(getter):
        return None
    try:
        resource_type = getter()
    except Exception:
        return None
    value = getattr(resource_type, "value", resource_type)
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class AdBlockInterceptor(QWebEngineUrlRequestInterceptor):
    """Blocks ad/tracker requests by domain suffix or known ad URL patterns.

    Three-layer approach:
      1. Domain-suffix blocklist (text file) - cheap, catches most trackers
      2. URL path patterns - catch YouTube/Google ads co-located on content domains
      3. Query-param stripping - removes ad params from allowed URLs (googlevideo.com)

    Top-level document navigations are never cancelled here. Qt WebEngine
    6.11.3 can hit a fatal ``CHECK`` in
    ``RenderFrameHostManager::GetSiteInstanceForNavigation`` when a request
    in a redirect chain is blocked (Windows exception 0x80000003); that is
    the browser-process crash users saw after clicking sponsored search
    results with the ad blocker on. Subresources on the resulting page are
    still filtered as usual.
    """

    def __init__(
        self,
        enabled: bool = True,
        list_path: Path = LIST_PATH,
        filter_dir: Path | None = None,
        loopback_auth: LoopbackAuthRegistry | None = None,
    ):
        super().__init__()
        self._enabled = enabled
        self._list_path = list_path
        self._blocked_domains = self._load(list_path)
        # EasyList-scale ABP rules: downloaded lists live in the user
        # data dir (empty until /adblock/update installs one — the
        # engine costs nothing when no lists are installed).
        self._filter_dir = Path(filter_dir) if filter_dir is not None else LISTS_DIR
        self._filters = load_filter_dir(self._filter_dir)
        # Per-site exceptions (hosts where blocking is off for that
        # site's pages). Bare hosts; subdomains inherit.
        self._site_exceptions: set[str] = set()
        # Origin-scoped loopback credentials (control API bearer). Applied
        # before every blocking layer/main-frame early return, so it works
        # even with the ad blocker toggled off.
        self._loopback_auth = loopback_auth
        self.blocked_count = 0

    def set_loopback_auth(self, registry: LoopbackAuthRegistry | None) -> None:
        self._loopback_auth = registry

    # ── helpers ────────────────────────────────────────────────────────

    @staticmethod
    def _load(path: Path) -> set[str]:
        domains: set[str] = set()
        try:
            if path.exists():
                for line in path.read_text(encoding="utf-8").splitlines():
                    line = line.strip().lower()
                    if line and not line.startswith("#"):
                        domains.add(line)
        except Exception:
            pass
        return domains

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = enabled

    def is_enabled(self) -> bool:
        return self._enabled

    def reload(self) -> None:
        self._blocked_domains = self._load(self._list_path)
        self._filters = load_filter_dir(self._filter_dir)

    # ── per-site exception list ──────────────────────────────────────

    def set_site_exceptions(self, hosts: list[str]) -> None:
        """Replace the per-site exception list (bare hosts, any case)."""
        self._site_exceptions = {str(h).strip().lower() for h in hosts if str(h).strip()}

    def site_exceptions(self) -> list[str]:
        return sorted(self._site_exceptions)

    def _first_party_excepted(self, first_party_host: str) -> bool:
        """True when blocking is off for the page's site (subdomains inherit)."""
        host = (first_party_host or "").lower()
        while host:
            if host in self._site_exceptions:
                return True
            _, _, host = host.partition(".")
        return False

    @staticmethod
    def _first_party_host(info: object) -> str:
        """Host of the page a subresource belongs to ('' when unknown)."""
        getter = getattr(info, "firstPartyUrl", None)
        if not callable(getter):
            return ""
        try:
            url = getter()
        except Exception:
            return ""
        host_getter = getattr(url, "host", None)
        if not callable(host_getter):
            return ""
        try:
            return str(host_getter() or "")
        except Exception:
            return ""

    def _domain_is_blocked(self, host: str) -> bool:
        host = host.lower()
        while host:
            if host in self._blocked_domains:
                return True
            _, _, host = host.partition(".")
        return False

    def _url_matches_ad_pattern(self, url_str: str) -> bool:
        # CAPTCHA-safe: never treat Google sorry/consent challenge URLs as
        # ads, even if an aggressive ad pattern happens to match (e.g. a
        # googlevideo "?id=" + "ad" pattern against /sorry/image?id=...).
        lowered = url_str.lower()
        if "google.com/sorry" in lowered or "consent.google" in lowered:
            return False
        if "sorry/image" in lowered or "sorry/index" in lowered:
            return False
        return any(pattern.search(url_str) for pattern in _YT_AD_PATTERNS)

    # ── Qt interceptor ────────────────────────────────────────────────

    def _apply_loopback_auth(self, info, url_str: str) -> None:
        """Attach the bearer header for exact registered loopback origins."""
        registry = self._loopback_auth
        if registry is None:
            return
        setter = getattr(info, "setHttpHeader", None)
        if not callable(setter):
            return
        first_party = ""
        fp = getattr(info, "firstPartyUrl", None)
        if callable(fp):
            try:
                fp = fp()
            except Exception:
                fp = ""
        if fp is not None:
            to_string = getattr(fp, "toString", None)
            try:
                first_party = str(to_string() if callable(to_string) else fp) or ""
            except Exception:
                first_party = ""
        try:
            header = registry.authorization_for(url_str, first_party)
        except Exception:
            header = None
        if not header:
            return
        with contextlib.suppress(Exception):
            setter(b"Authorization", header.encode("latin-1"))

    def interceptRequest(self, info) -> None:  # noqa: N802 (Qt API name)
        url = info.requestUrl()
        host = url.host()
        url_str = url.toString()
        if not host or not url_str:
            return

        # Origin-scoped loopback auth (replaces port-unscoped cookies). Runs
        # first, before main-frame early-returns and the enabled check, so
        # the dashboard/terminal tabs stay authenticated with adblock off.
        self._apply_loopback_auth(info, url_str)

        # Optional blocked-URL trace (LDK_ADBLOCK_TRACE=1): appends every
        # blocked request to <data dir>/adblock-trace.log for QA runs.
        # Zero behavior change when disabled.
        _trace = os.environ.get("LDK_ADBLOCK_TRACE", "") == "1"

        def _blocked(layer: str) -> None:
            if _trace:
                try:
                    from browser_core.settings import DATA_DIR

                    with (DATA_DIR / "adblock-trace.log").open("a", encoding="utf-8") as fh:
                        fh.write(f"{time.strftime('%H:%M:%S')} [{layer}] {url_str[:400]}\n")
                except Exception:
                    pass

        # Never cancel a top-level navigation. Cancelling one (especially in
        # a redirect chain) trips a Qt WebEngine CHECK and kills the whole
        # browser process (0x80000003); see the class docstring. Older test
        # doubles without resourceType() keep the pre-fix behaviour.
        if _resource_type_value(info) == _MAIN_FRAME_RESOURCE_TYPE:
            return

        # Google sign-in hosts: pass through BEFORE the enabled check and
        # the blocking layers — never blocked, never rewritten (identity
        # consistency is the profile's job; see GOOGLE_SIGNIN_HOSTS).
        if _is_google_signin_host(host):
            return

        if not self._enabled:
            return

        # CAPTCHA-safe allowlist: checked BEFORE Layer 1 so Google
        # search/consent/challenge URLs always load even when the domain
        # list aggressively blocks "google.com".
        if _is_captcha_safe_url(url_str, host):
            return

        # Per-site exception: the model the user toggled "don't block on
        # this site" keeps its subresources. First-party host of the
        # page (subdomain-inheriting); '' when Qt doesn't report one,
        # which never excepts.
        first_party = self._first_party_host(info)
        if first_party and self._first_party_excepted(first_party):
            return

        # Layer 1: Domain-suffix blocklist
        if self._domain_is_blocked(host):
            info.block(True)
            self.blocked_count += 1
            _blocked("domain")
            return

        # Layer 2: URL path patterns
        if self._url_matches_ad_pattern(url_str):
            info.block(True)
            self.blocked_count += 1
            _blocked("pattern")
            return

        # Layer 3: EasyList/EasyPrivacy-scale ABP rules (no-op until a
        # list is installed in the user data dir). Top-level navigations
        # already returned above — the never-cancel-navigations
        # guarantee holds for every layer.
        rtype = _resource_type_value(info)
        if self._filters.rule_count and rtype is not None:
            rule = self._filters.match(url_str, host, rtype, first_party)
            if rule is not None:
                info.block(True)
                self.blocked_count += 1
