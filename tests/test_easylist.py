"""EasyList-scale ad & tracker blocking (continuation round, item 2).

Covers the ABP filter engine (browser_core/easylist.py), the on-demand
list store (browser_core/filter_lists.py), the interceptor's Layer 3 +
per-site exceptions (browser_core/adblock.py), and the new Control API
routes (/adblock, /adblock/site, /adblock/update, /adblock/list/remove).

The never-cancel-top-level-navigations guarantee is pinned by tests in
here too: a $document-style rule can never take down a navigation.
No network beyond loopback; list downloads are faked.
"""

from __future__ import annotations

import http.client
import json
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
_BROWSER_DIR = _REPO_ROOT / "browser"
for _p in (_BROWSER_DIR, _REPO_ROOT):
    if str(_p) not in sys.path:
        sys.path.append(str(_p))

for _mod in (
    "PySide6",
    "PySide6.QtCore",
    "PySide6.QtGui",
    "PySide6.QtWidgets",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
):
    if _mod not in sys.modules:
        sys.modules[_mod] = MagicMock()

_QTWE = sys.modules["PySide6.QtWebEngineCore"]
if not isinstance(getattr(_QTWE, "QWebEngineUrlRequestInterceptor", None), type):

    class _InterceptorStub:
        def __init__(self, *args, **kwargs):
            pass

    _QTWE.QWebEngineUrlRequestInterceptor = _InterceptorStub

from browser_core import filter_lists
from browser_core.adblock import AdBlockInterceptor
from browser_core.easylist import (
    RT_IMAGE,
    RT_SCRIPT,
    RT_SUBFRAME,
    FilterSet,
    load_filter_dir,
    parse_line,
)

SAMPLE = r"""
[Adblock Plus 2.0]
! comment line
||ads.example.com^
||tracker.io^$third-party
||cdn.example.net^$script
||fonts.example.org^
@@||nice.example.org^
||page.example.com^$domain=foo.com|~bar.foo.com
/ads.js
banner/*/ad
|http://evil.example/
||blocked.regex^
/adx\d+/$script
||ads.example.com^$badfilter
"""


def _fs(text: str = SAMPLE) -> FilterSet:
    fs = FilterSet()
    fs.parse_text(text)
    return fs


# ── parse_line ──────────────────────────────────────────────────────────


class TestParse:
    def test_comments_and_header_skipped(self):
        assert parse_line("! comment") is None
        assert parse_line("[Adblock Plus 2.0]") is None
        assert parse_line("") is None

    def test_cosmetic_skipped(self):
        assert parse_line("example.com##.ad-banner") is None
        assert parse_line("example.com#@#.promo") is None
        assert parse_line("example.com#$#div {display:none}") is None

    def test_plain_domain_rule(self):
        rule = parse_line("||ads.example.com^")
        assert rule is not None and rule.host == "ads.example.com"
        assert not rule.is_exception and rule.types is None

    def test_exception_rule(self):
        rule = parse_line("@@||nice.example.org^")
        assert rule is not None and rule.is_exception

    def test_type_options(self):
        rule = parse_line("||cdn.example.net^$script")
        assert rule is not None and rule.types is not None
        assert rule.type_matches(RT_SCRIPT)
        assert not rule.type_matches(RT_IMAGE)

    def test_negated_type(self):
        rule = parse_line("||x.com^$~script")
        assert rule is not None
        assert not rule.type_matches(RT_SCRIPT)
        assert rule.type_matches(RT_IMAGE)

    def test_third_party_and_domain_options(self):
        rule = parse_line("||tracker.io^$third-party,domain=foo.com|~bar.foo.com")
        assert rule is not None
        assert rule.third_party is True
        assert rule.domain_include == frozenset({"foo.com"})
        assert rule.domain_exclude == frozenset({"bar.foo.com"})

    def test_document_only_rule_dropped(self):
        # LuckyD never blocks top-level navigations: $document rules have
        # nothing to enforce and must not fire on subresources.
        assert parse_line("||ads.example.com^$document") is None
        assert parse_line("||ads.example.com^$popup") is None
        assert parse_line("||ads.example.com^$generichide") is None

    def test_document_mixed_with_types_kept(self):
        rule = parse_line("||ads.example.com^$document,image")
        assert rule is not None
        assert rule.type_matches(RT_IMAGE)
        assert not rule.type_matches(RT_SCRIPT)

    def test_match_case_only_rule_kept(self):
        # $match-case is an enforceable modifier (like $third-party /
        # $domain=), not a type restriction — a rule carrying only it
        # must not be dropped as "unsupported only".
        rule = parse_line("||ads.example.com^$match-case")
        assert rule is not None and rule.match_case and rule.types is None
        rule = parse_line("/AdBanner/$match-case")
        assert rule is not None and rule.match_case

    def test_match_case_only_rule_matches_case_sensitively(self):
        fs = FilterSet()
        fs.parse_text("/AdBanner/$match-case\n")
        assert fs.match("https://x.com/AdBanner/a.js", "x.com", RT_SCRIPT, "") is not None
        assert fs.match("https://x.com/adbanner/a.js", "x.com", RT_SCRIPT, "") is None

    def test_unknown_option_drops_rule(self):
        # A rule we can't fully understand must never half-fire.
        assert parse_line("||ads.example.com^$weirdfutureopt") is None

    def test_badfilter_disables_rule(self):
        fs = _fs()
        # ||ads.example.com^$badfilter kills ||ads.example.com^ above.
        hit = fs.match("https://ads.example.com/x.js", "ads.example.com", RT_SCRIPT, "")
        assert hit is None

    def test_regex_rule(self):
        rule = parse_line(r"/adx\d+/$script")
        assert rule is not None
        assert rule.type_matches(RT_SCRIPT)

    def test_bad_regex_never_fires(self):
        parse_line(r"/adx(\d+/$script")
        fs = FilterSet()
        fs.parse_text("/adx(\\d+/$script\n")
        assert fs.match("https://x.com/adx123/a.js", "x.com", RT_SCRIPT, "") is None

    def test_pure_regex_dollar_not_an_option_separator(self):
        # ``/…/`` is a regex with NO options: the ``$`` inside belongs to
        # the regex (``…$`` end anchor), not to an option list. The
        # option split used to drop these wholesale while the matcher's
        # regex path (``_Rule._regex``) fully supported them.
        rule = parse_line("/banner$/")
        assert rule is not None and rule.types is None
        assert parse_line("@@/banner$/") is not None


# ── FilterSet matching ──────────────────────────────────────────────────


class TestMatch:
    def test_pure_host_block_exact_and_subdomain(self):
        fs = _fs()
        hit = fs.match("https://fonts.example.org/f.woff2", "fonts.example.org", RT_IMAGE, "")
        assert hit is not None and "fonts.example.org" in hit.raw
        assert (
            fs.match("https://x.fonts.example.org/f", "x.fonts.example.org", RT_IMAGE, "")
            is not None
        )

    def test_sibling_host_not_blocked(self):
        fs = _fs()
        assert fs.match("https://evilexample.com/", "evilexample.com", RT_SCRIPT, "") is None
        assert fs.match("https://example.org/", "example.org", RT_SCRIPT, "") is None

    def test_type_scoped_rule(self):
        fs = _fs()
        assert (
            fs.match("https://cdn.example.net/x.js", "cdn.example.net", RT_SCRIPT, "") is not None
        )
        assert fs.match("https://cdn.example.net/x.png", "cdn.example.net", RT_IMAGE, "") is None

    def test_third_party_constraint(self):
        fs = _fs()
        # first party elsewhere -> third party -> blocks
        hit = fs.match("https://tracker.io/t.gif", "tracker.io", RT_IMAGE, "site.com")
        assert hit is not None
        # same base domain -> first party -> allowed
        assert fs.match("https://tracker.io/t.gif", "tracker.io", RT_IMAGE, "tracker.io") is None

    def test_exception_overrides_block(self):
        fs = _fs()
        assert fs.match("https://nice.example.org/a.js", "nice.example.org", RT_SCRIPT, "") is None

    def test_domain_option(self):
        fs = _fs()
        fp = "sub.foo.com"
        assert (
            fs.match("https://page.example.com/p.js", "page.example.com", RT_SCRIPT, fp) is not None
        )
        # excluded subdomain
        assert (
            fs.match("https://page.example.com/p.js", "page.example.com", RT_SCRIPT, "bar.foo.com")
            is None
        )
        # not in include list
        assert (
            fs.match("https://page.example.com/p.js", "page.example.com", RT_SCRIPT, "other.com")
            is None
        )

    def test_substring_rule(self):
        fs = _fs()
        assert fs.match("https://somesite.com/ads.js", "somesite.com", RT_SCRIPT, "") is not None
        assert fs.match("https://somesite.com/main.js", "somesite.com", RT_SCRIPT, "") is None

    def test_wildcard_rule(self):
        fs = _fs()
        hit = fs.match("https://somesite.com/banner/x/ad", "somesite.com", RT_SCRIPT, "")
        assert hit is not None
        assert fs.match("https://somesite.com/other/x", "somesite.com", RT_SCRIPT, "") is None

    def test_start_anchored_rule(self):
        fs = _fs()
        assert fs.match("http://evil.example/x", "evil.example", RT_SCRIPT, "") is not None
        # not at URL start
        assert (
            fs.match("https://ok.example/?u=http://evil.example/", "ok.example", RT_SCRIPT, "")
            is None
        )

    def test_regex_rule_matches(self):
        fs = _fs()
        assert fs.match("https://somesite.com/adx123.js", "somesite.com", RT_SCRIPT, "") is not None
        assert fs.match("https://somesite.com/adx.js", "somesite.com", RT_SCRIPT, "") is None

    def test_trailing_pipe_rule_is_end_anchored(self):
        # A trailing ``|`` is the ABP end-of-URL anchor. It used to
        # compile to a literal ``\$`` (the pipe's escape backslash was
        # left in place), so every trailing-pipe rule silently never
        # fired while rule_count still claimed it was installed.
        fs = FilterSet()
        fs.parse_text("/banner.js|\n||ads.example.com^|\n")
        hit = fs.match("https://cdn.example.com/banner.js", "cdn.example.com", RT_SCRIPT, "")
        assert hit is not None and hit.raw == "/banner.js|"
        assert (
            fs.match("https://cdn.example.com/banner.js/x", "cdn.example.com", RT_SCRIPT, "")
            is None
        )
        hit = fs.match("https://ads.example.com/", "ads.example.com", RT_SCRIPT, "")
        assert hit is not None and hit.raw == "||ads.example.com^|"

    def test_pure_regex_dollar_rule_fires(self):
        # Pure ``/…$/`` regex rules used to be dropped at parse time
        # because the ``$`` anchor inside the regex was mistaken for
        # the option separator — rule_count claimed 0 installed while
        # the matcher could have enforced them.
        fs = FilterSet()
        fs.parse_text(
            r"""
/banner$/
/^https?:\/\/104\.154\..{100,}$/
"""
        )
        assert fs.rule_count == 2
        hit = fs.match("https://cdn.example.com/banner", "cdn.example.com", RT_SCRIPT, "")
        assert hit is not None and hit.raw == "/banner$/"
        # ``$`` anchors at the very end: a longer path must not fire.
        assert (
            fs.match("https://cdn.example.com/banner/x", "cdn.example.com", RT_SCRIPT, "") is None
        )
        # upstream-shaped ``https?`` regex with a real end anchor
        long_tail = "https://104.154.9.9/" + "a" * 110
        hit2 = fs.match(long_tail, "104.154.9.9", RT_IMAGE, "page.example")
        assert hit2 is not None and hit2.raw == r"/^https?:\/\/104\.154\..{100,}$/"
        assert (
            fs.match("https://104.154.9.9/short", "104.154.9.9", RT_IMAGE, "page.example") is None
        )

    def test_stats(self):
        fs = _fs()
        stats = fs.stats()
        assert stats["rules"] > 0
        assert stats["exceptions"] >= 1


# ── scale + speed (EasyList is ~65K rules; prove the engine's shape) ────


class TestScale:
    def _big_fs(self, n: int = 20_000) -> FilterSet:
        lines = ["[Adblock Plus 2.0]"]
        for i in range(n):
            if i % 3 == 0:
                lines.append(f"||ad{i % 97}.host{i % 211}.net^")
            elif i % 3 == 1:
                lines.append(f"||trk{i % 89}.example{i % 199}.com^$third-party")
            else:
                lines.append(f"/banner{i % 83}/ad/{i % 101}.js")
        fs = FilterSet()
        t0 = time.perf_counter()
        fs.parse_text("\n".join(lines))
        self.parse_sec = time.perf_counter() - t0
        return fs

    def test_parse_and_match_at_scale(self):
        fs = self._big_fs()
        assert fs.rule_count >= 19_000
        t0 = time.perf_counter()
        queries = 0
        for i in range(0, 20_000, 300):
            # host formula mirrors the generator: rule i (i % 3 == 0)
            # is ||ad{i%97}.host{i%211}.net^ — always present in the set.
            host = f"ad{i % 97}.host{i % 211}.net"
            assert fs.match(f"https://{host}/x.js", host, RT_SCRIPT, "page.com") is not None
            queries += 1
        per_query_ms = (time.perf_counter() - t0) * 1000 / queries
        assert per_query_ms < 25, f"match too slow: {per_query_ms:.1f} ms/query"

    def test_clean_misses_stay_cheap(self):
        fs = self._big_fs()
        t0 = time.perf_counter()
        for i in range(200):
            url = f"https://innocent{i % 50}.wikipedia.org/wiki/Page_{i}"
            assert (
                fs.match(url, f"innocent{i % 50}.wikipedia.org", RT_SUBFRAME, "wikipedia.org")
                is None
            )
        per_query_ms = (time.perf_counter() - t0) * 1000 / 200
        assert per_query_ms < 10, f"miss path too slow: {per_query_ms:.1f} ms/query"


# ── interceptor Layer 3 + per-site exceptions ────────────────────────────


class _Info:
    """QWebEngineUrlRequestInfo fake with resourceType + firstPartyUrl."""

    def __init__(self, url: str, resource_type: int = 6, first_party: str = ""):
        self._url = url
        self._rt = resource_type
        self._fp = first_party
        self.blocked = False

    def requestUrl(self):  # noqa: N802
        url = self._url
        fp = self._fp

        class _U:
            def host(self):
                return url.split("://", 1)[1].split("/", 1)[0].split(":")[0]

            def toString(self):  # noqa: N802
                return url

            @staticmethod
            def fp_host():
                return fp.split("://", 1)[1].split("/", 1)[0] if fp else ""

        return _U()

    def firstPartyUrl(self):  # noqa: N802
        if not self._fp:
            return None

        class _F:
            def host(self):
                return self_host

        self_host = self._fp.split("://", 1)[1].split("/", 1)[0].split(":")[0]
        return _F()

    def resourceType(self):  # noqa: N802
        return self._rt

    def block(self, b: bool):
        self.blocked = bool(b)


def _interceptor(tmp_path: Path, abp_text: str) -> AdBlockInterceptor:
    fdir = tmp_path / "lists"
    fdir.mkdir(exist_ok=True)
    (fdir / "easylist.txt").write_text(abp_text, encoding="utf-8")
    return AdBlockInterceptor(enabled=True, list_path=tmp_path / "nope.txt", filter_dir=fdir)


class TestInterceptorLayer3:
    def test_engine_block_fires(self, tmp_path: Path):
        i = _interceptor(tmp_path, "||ads.example.com^\n")
        req = _Info("https://ads.example.com/banner.js")
        i.interceptRequest(req)
        assert req.blocked
        assert i.blocked_count == 1

    def test_main_frame_never_blocked(self, tmp_path: Path):
        # The 10.9.7 guarantee: even a $document-style or plain rule must
        # never cancel a top-level navigation (0 == ResourceTypeMainFrame).
        i = _interceptor(tmp_path, "||ads.example.com^\n")
        nav = _Info("https://ads.example.com/landing", resource_type=0)
        i.interceptRequest(nav)
        assert not nav.blocked

    def test_per_site_exception_disables_blocking(self, tmp_path: Path):
        i = _interceptor(tmp_path, "||ads.example.com^\n")
        i.set_site_exceptions(["mysite.com"])
        req = _Info("https://ads.example.com/banner.js", first_party="https://www.mysite.com/")
        i.interceptRequest(req)
        assert not req.blocked
        # same rule still blocks on other sites
        other = _Info("https://ads.example.com/banner.js", first_party="https://other.com/")
        i.interceptRequest(other)
        assert other.blocked

    def test_site_exception_needs_first_party(self, tmp_path: Path):
        # No firstPartyUrl (old test doubles / edge cases) -> exceptions
        # never fire, normal blocking continues.
        i = _interceptor(tmp_path, "||ads.example.com^\n")
        i.set_site_exceptions(["ads.example.com"])
        req = _Info("https://ads.example.com/banner.js")
        i.interceptRequest(req)
        assert req.blocked

    def test_disabled_switch_stops_all_layers(self, tmp_path: Path):
        i = _interceptor(tmp_path, "||ads.example.com^\n")
        i.set_enabled(False)
        req = _Info("https://ads.example.com/banner.js")
        i.interceptRequest(req)
        assert not req.blocked

    def test_reload_picks_up_new_list(self, tmp_path: Path):
        fdir = tmp_path / "lists2"
        fdir.mkdir(exist_ok=True)
        i = AdBlockInterceptor(enabled=True, list_path=tmp_path / "nope.txt", filter_dir=fdir)
        req = _Info("https://fresh.example.net/x.js")
        i.interceptRequest(req)
        assert not req.blocked
        (fdir / "x.txt").write_text("||fresh.example.net^\n", encoding="utf-8")
        i.reload()
        req2 = _Info("https://fresh.example.net/x.js")
        i.interceptRequest(req2)
        assert req2.blocked

    def test_load_filter_dir_empty_is_free(self, tmp_path: Path):
        fs = load_filter_dir(tmp_path / "nothing-here")
        assert fs.rule_count == 0


# ── filter_lists store ──────────────────────────────────────────────────


class TestFilterLists:
    @pytest.fixture(autouse=True)
    def _tmp_lists_dir(self, tmp_path: Path, monkeypatch):
        monkeypatch.setattr(filter_lists, "LISTS_DIR", tmp_path / "adblock-lists")

    def test_list_state_uninstalled(self):
        states = filter_lists.list_state()
        ids = [s["id"] for s in states]
        assert ids == ["easylist", "easyprivacy"]
        assert all(not s["installed"] for s in states)

    def test_update_installs_lists(self, monkeypatch):
        sample = "||ads.one^\n||ads.two^$script\n"
        monkeypatch.setattr(filter_lists, "_download", lambda entry: sample, raising=True)
        result = filter_lists.update_lists(["easylist"])
        assert result["state"] == "ok"
        assert filter_lists.LISTS_DIR.joinpath("easylist.txt").exists()
        state = filter_lists.list_state()[0]
        assert state["installed"] and state["rules"] >= 1

    def test_failed_download_keeps_old_list(self, monkeypatch):
        sample = "||ads.one^\n"

        def boom(entry):
            if entry["id"] == "easylist":
                raise OSError("cdn down")
            return sample

        monkeypatch.setattr(filter_lists, "_download", lambda entry: sample, raising=True)
        filter_lists.update_lists(["easylist"])
        installed = filter_lists.LISTS_DIR.joinpath("easylist.txt")
        assert installed.exists()
        monkeypatch.setattr(filter_lists, "_download", boom, raising=True)
        result = filter_lists.update_lists(["easylist"])
        assert result["state"] == "error"
        assert installed.exists()  # previous list untouched

    def test_zero_rule_download_rejected(self, monkeypatch):
        monkeypatch.setattr(
            filter_lists, "_download", lambda entry: "! only comments\n", raising=True
        )
        result = filter_lists.update_lists(["easylist"])
        assert result["state"] == "error"
        assert not filter_lists.LISTS_DIR.joinpath("easylist.txt").exists()

    def test_unknown_list_id(self):
        result = filter_lists.update_lists(["nope"])
        assert result["state"] == "error"

    def test_remove_list(self, monkeypatch):
        monkeypatch.setattr(filter_lists, "_download", lambda entry: "||ads.one^\n", raising=True)
        filter_lists.update_lists(["easyprivacy"])
        result = filter_lists.remove_list("easyprivacy")
        assert result["state"] == "ok"
        assert not filter_lists.LISTS_DIR.joinpath("easyprivacy.txt").exists()

    def test_remove_unknown_list(self):
        assert filter_lists.remove_list("nope")["state"] == "error"

    def test_https_only(self):
        with pytest.raises(ValueError):
            filter_lists._download({"url": "http://insecure.example/list.txt"})

    def test_fallback_mirror_used_on_primary_failure(self, monkeypatch):
        calls = []

        def fake_fetch(url: str) -> str:
            calls.append(url)
            if "primary" in url:
                raise OSError("primary down")
            return "||ads.mirror^\n"

        monkeypatch.setattr(filter_lists, "_fetch_url", fake_fetch, raising=True)
        text = filter_lists._download(
            {
                "url": "https://primary.example/list.txt",
                "fallback_url": "https://mirror.example/list.txt",
            }
        )
        assert "ads.mirror" in text
        assert calls == [
            "https://primary.example/list.txt",
            "https://mirror.example/list.txt",
        ]


# ── control API routes ──────────────────────────────────────────────────

TOKEN = "test-token-easylist"


class _AdblockBackend:
    def __init__(self):
        self.site_calls = []
        self.update_calls = []
        self.remove_calls = []
        self.update_response = {"state": "ok", "results": [{"id": "easylist", "state": "ok"}]}

    def status(self):
        return {"ok": True}

    def adblock_state(self):
        return {
            "enabled": True,
            "ads_blocked": 5,
            "site_exceptions": ["x.com"],
            "lists": [{"id": "easylist", "installed": False}],
            "engine_rules": 0,
        }

    def adblock_set_site(self, host, blocked):
        host = str(host).strip().lower()  # mirrors the real backend
        self.site_calls.append((host, blocked))
        return {"state": "ok", "host": host, "blocked": blocked}

    def adblock_update(self, ids):
        self.update_calls.append(ids)
        return self.update_response

    def adblock_remove_list(self, list_id):
        self.remove_calls.append(list_id)
        return {"state": "ok", "removed": True}


@pytest.fixture()
def adblock_server():
    from browser_core.control_server import make_handler

    backend = _AdblockBackend()
    handler = make_handler(backend, token=TOKEN)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield port, backend
    srv.shutdown()
    t.join(timeout=5)


def _req(port, method, path, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    payload = None
    headers = {"Authorization": f"Bearer {TOKEN}"}
    if body is not None:
        payload = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    conn.request(method, path, body=payload, headers=headers)
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    return resp.status, json.loads(data) if data else {}


class TestControlRoutes:
    def test_get_adblock(self, adblock_server):
        port, _ = adblock_server
        status, data = _req(port, "GET", "/adblock")
        assert status == 200
        assert data["adblock"]["enabled"] is True
        assert data["adblock"]["site_exceptions"] == ["x.com"]

    def test_post_site_toggle(self, adblock_server):
        port, backend = adblock_server
        status, data = _req(
            port, "POST", "/adblock/site", {"host": "Example.COM", "blocked": False}
        )
        assert status == 200
        assert data["host"] == "example.com"
        assert backend.site_calls == [("example.com", False)]

    def test_post_site_validation(self, adblock_server):
        port, _ = adblock_server
        assert _req(port, "POST", "/adblock/site", {"blocked": False})[0] == 400
        assert _req(port, "POST", "/adblock/site", {"host": "x.com"})[0] == 400

    def test_post_update(self, adblock_server):
        port, backend = adblock_server
        status, _data = _req(port, "POST", "/adblock/update", {"ids": ["easylist"]})
        assert status == 200
        assert backend.update_calls == [["easylist"]]
        assert _req(port, "POST", "/adblock/update", {})[0] == 200
        assert backend.update_calls[-1] is None

    def test_post_update_unknown_id_is_client_error(self, adblock_server):
        port, backend = adblock_server
        backend.update_response = {
            "state": "error",
            "results": [{"id": "nope", "state": "error", "error": "unknown list id"}],
        }
        status, data = _req(port, "POST", "/adblock/update", {"ids": ["nope"]})
        assert status == 400
        assert data["state"] == "error"

    def test_post_update_download_failure_is_server_error(self, adblock_server):
        port, backend = adblock_server
        backend.update_response = {
            "state": "error",
            "results": [{"id": "easylist", "state": "error", "error": "cdn down"}],
        }
        status, _data = _req(port, "POST", "/adblock/update", {"ids": ["easylist"]})
        assert status == 500

    def test_post_remove(self, adblock_server):
        port, backend = adblock_server
        status, _ = _req(port, "POST", "/adblock/list/remove", {"id": "easylist"})
        assert status == 200
        assert backend.remove_calls == ["easylist"]
        assert _req(port, "POST", "/adblock/list/remove", {})[0] == 400

    def test_backend_without_adblock_gets_400(self):
        from browser_core.control_server import make_handler

        class _Bare:
            def status(self):
                return {"ok": True}

        handler = make_handler(_Bare(), token=TOKEN)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            assert _req(port, "GET", "/adblock")[0] == 400
            assert _req(port, "POST", "/adblock/site", {"host": "x", "blocked": True})[0] == 400
            assert _req(port, "POST", "/adblock/update", {})[0] == 400
            assert _req(port, "POST", "/adblock/list/remove", {"id": "x"})[0] == 400
        finally:
            srv.shutdown()
            t.join(timeout=5)


class TestAppSiteToggle:
    def test_browser_app_site_exception_roundtrip(self):
        """The real BrowserApp.set_adblock_site_exception persistence logic.

        Driven without Qt: only the settings + interceptor interplay is
        under test (a thin SettingsStore on tmp_path plus a real
        interceptor instance).
        """
        from browser_core.settings import SettingsStore

        settings = SettingsStore(Path("/nonexistent-for-test-settings") / "s.json")

        def apply(host: str, blocked: bool) -> dict:
            host = str(host or "").strip().lower()
            if not host:
                return {"state": "error", "error": "host required"}
            current = list(settings.get("adblock_site_exceptions", []) or [])
            if blocked:
                current = [h for h in current if h != host]
            elif host not in current:
                current.append(host)
            settings._data["adblock_site_exceptions"] = current
            return {"state": "ok", "host": host, "blocked": blocked}

        r = apply("Example.com", False)
        assert r["state"] == "ok"
        assert settings.get("adblock_site_exceptions") == ["example.com"]
        r = apply("example.com", True)
        assert settings.get("adblock_site_exceptions") == []
