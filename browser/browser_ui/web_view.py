"""QWebEngineView subclass: popups become tabs, custom context menu."""

from __future__ import annotations

import contextlib
import html
import json
import random
import time
from string import Template
from urllib.parse import parse_qs, quote, quote_plus, unquote, urlparse

from browser_core import agent as _agent
from browser_core.https_only import upgrade_url
from browser_core.settings import SEARCH_ENGINES
from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QLabel, QMenu, QPushButton, QVBoxLayout, QWidget

from .theme import palette as _theme_palette


class WebPage(QWebEnginePage):
    """Shared page logic — intercepts luckyd:// internal links."""

    def __init__(self, profile, parent, main_window):
        super().__init__(profile, parent)
        self._mw = main_window
        # Private per-page channel: URL checks and credential responses are
        # bound to THIS page, never whichever tab happens to be active.
        with contextlib.suppress(Exception):
            from browser_core.autofill import channel_for_page

            _chan = channel_for_page(self)
            if _chan is not None:
                self._luckyd_channel = _chan
                self.setWebChannel(_chan)
        # URLs whose renderer already died in this tab. Kept so the generic
        # "transient network error" retry never fights the crash overlay and
        # loops a crashing page through setHtml/reload forever.
        self._renderer_crashed_urls: set[str] = set()
        self._crash_overlay_pending = False
        self._showing_crash_overlay = False
        self._crash_timer: QTimer | None = None
        # Crash-loop circuit breaker: timestamps per URL plus the URLs that
        # have crossed the threshold. A deterministic renderer crash must not
        # be retried in a tight loop.
        self._renderer_crash_times: dict[str, list[float]] = {}
        self._crash_circuit_open: set[str] = set()
        # HTTPS-Only downgrade state: (upgraded_https, original_http) for the
        # current main-frame navigation, the one-shot use marker, and hosts
        # already downgraded so a user click does not re-upgrade forever.
        self._https_fallback: tuple[str, str] | None = None
        self._https_fallback_used: set[str] = set()
        self._https_downgraded: set[str] = set()
        with contextlib.suppress(Exception):
            self.featurePermissionRequested.connect(self._on_feature_permission)
        with contextlib.suppress(Exception):
            self.renderProcessTerminated.connect(self._on_render_terminated)

    def acceptNavigationRequest(self, url, nav_type, is_main_frame):  # noqa: N802
        if url.scheme() == "luckyd":
            self._mw.open_internal_page(url.host() or url.path())
            return False
        if is_main_frame and bool(self._mw.settings.get("https_only", True)):
            original = url.toString()
            if original not in self._https_downgraded:
                upgraded = upgrade_url(original)
                if upgraded and upgraded != original:
                    # Remember the original so a failed https:// load can
                    # fall back to http:// exactly once (see WebView).
                    self._https_fallback = (upgraded, original)
                    QTimer.singleShot(0, lambda u=upgraded: self.setUrl(QUrl(u)))
                    return False
        return super().acceptNavigationRequest(url, nav_type, is_main_frame)

    def _on_feature_permission(self, origin, feature) -> None:
        handler = getattr(self._mw, "handle_feature_permission", None)
        if callable(handler):
            handler(self, origin, feature)

    @staticmethod
    def _is_normal_termination(status) -> bool:
        """Normal renderer shutdown (tab close/app exit) is not a crash.

        Qt emits renderProcessTerminated with NormalTerminationStatus during
        ordinary teardown. Showing the dead-tab overlay there replaced
        perfectly good pages with "Tab crashed" while the browser closed.
        """
        try:
            return status == QWebEnginePage.RenderProcessTerminationStatus.NormalTerminationStatus
        except Exception:
            return False

    def _log_renderer_termination(self, status, exit_code, url: str) -> None:
        """Record status/exit code/URL — the old handler discarded all three."""
        try:
            import time

            from browser_core.settings import DATA_DIR

            line = (
                f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] renderer terminated: "
                f"status={status!r} exit_code={exit_code!r} url={url or '(unknown)'}\n"
            )
            with (DATA_DIR / "crash.log").open("a", encoding="utf-8") as fh:
                fh.write(line)
        except Exception:
            pass

    def _on_render_terminated(self, status, exit_code) -> None:
        """Dead-tab overlay + toast when the renderer process dies.

        The overlay is shown after a short delay: Qt is still tearing down the
        renderer inside this signal, and calling setHtml() immediately can
        race the teardown (the Windows 0xC0000409 crash loop). The crashed URL
        is recorded so the transient-failure retry path cannot replace the
        crash overlay with "Connecting…" and retry a page that
        deterministically crashes this engine build.

        Repeated crashes for the same URL open a circuit: after the threshold
        the recovery UI is a native Qt widget, not another renderer page, so
        the browser cannot keep spawning renderers to display the crash notice.
        """
        if self._is_normal_termination(status):
            return
        try:
            crashed = self.url().toString()
        except Exception:
            crashed = ""
        if not crashed or crashed in ("about:blank", "chrome-error://chromewebdata/"):
            crashed = ""
        crash_key = crashed or "<unknown>"
        if crashed:
            self._renderer_crashed_urls.add(crashed)
        self._log_renderer_termination(status, exit_code, crashed)

        # Record the crash and prune old timestamps. A deterministic crash
        # must not spawn a fresh renderer once per second.
        history_map = getattr(self, "_renderer_crash_times", None)
        if not isinstance(history_map, dict):
            history_map = {}
            self._renderer_crash_times = history_map
        circuit = getattr(self, "_crash_circuit_open", None)
        if not isinstance(circuit, set):
            circuit = set()
            self._crash_circuit_open = circuit
        now = time.monotonic()
        history = history_map.setdefault(crash_key, [])
        history[:] = [t for t in history if now - t <= _CRASH_WINDOW_SECONDS]
        history.append(now)
        if len(history) >= _MAX_CRASHES_PER_URL:
            circuit.add(crash_key)

        # Cancel any pending auto-retry for the dead renderer.
        try:
            view = self.view()
            if view is not None:
                view._connecting_for = None
                timer = getattr(view, "_retry_timer", None)
                if timer is not None:
                    timer.stop()
        except Exception:
            pass

        if self._crash_overlay_pending:
            return
        self._crash_overlay_pending = True
        old_timer = getattr(self, "_crash_timer", None)
        if old_timer is not None:
            with contextlib.suppress(Exception):
                old_timer.stop()
        # Unparented single-shot timer, stored on the page. Parenting it to
        # self is not possible in every embedding (and a page may be torn
        # down before it fires); the callback validates the C++ object and
        # bails out quietly if the tab is gone.
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(lambda: self._deliver_crash_overlay(crashed, crash_key))
        self._crash_timer = timer
        delay = _CRASH_OVERLAY_DELAY_MS
        if crash_key in circuit:
            delay *= 4
        timer.start(delay)

    def _deliver_crash_overlay(self, crashed: str, crash_key: str) -> None:
        """Show recovery UI once the renderer teardown has settled."""
        self._crash_overlay_pending = False
        circuit: set[str] = getattr(self, "_crash_circuit_open", set())
        if crash_key in circuit:
            try:
                view = self.view()
            except Exception:
                view = None
            if view is not None and hasattr(view, "_show_native_crash_overlay"):
                try:
                    if view._show_native_crash_overlay(crashed):
                        with contextlib.suppress(Exception):
                            self._mw.toasts.show(
                                "Tab crashed repeatedly — use Reload in the tab",
                                kind="error",
                            )
                        return
                except Exception:
                    pass
        self._show_crash_overlay(crashed)

    def _show_crash_overlay(self, crashed: str) -> None:
        """Render the post-crash recovery page (safe to call directly)."""
        self._crash_overlay_pending = False
        try:
            palette = _theme_palette(self._mw.settings)
        except Exception:
            palette = _theme_palette(None)
        try:
            self._showing_crash_overlay = True
            self.setHtml(_crash_html(palette, crashed), QUrl(crashed or "about:blank"))
        except RuntimeError:
            return
        except Exception:
            pass
        with contextlib.suppress(Exception):
            self._mw.toasts.show("Tab crashed — Reload to try again", kind="error")

    # ── JavaScript dialogs (alert / confirm / prompt) ────────────────
    # While an agent session is active, a modal JS dialog would freeze the
    # agent's runJavaScript channel. Auto-dismiss it instead and record its
    # text into window.__ld_dialog so the next agent snapshot can READ what
    # the popup said and react. Normal browsing (no agent) is unaffected.
    def _record_dialog(self, kind: str, msg: str) -> None:
        payload = json.dumps(f"{kind}: {msg}"[:400])
        self.runJavaScript(f"window.__ld_dialog = {payload}")

    def javaScriptAlert(self, security_origin, msg):  # noqa: N802 (Qt API)
        if _agent.ACTIVE_SESSIONS:
            self._record_dialog("alert", msg)
            return
        super().javaScriptAlert(security_origin, msg)

    def javaScriptConfirm(self, security_origin, msg):  # noqa: N802
        if _agent.ACTIVE_SESSIONS:
            # Fail closed: an auto-accepted confirm would let a hostile page
            # click through destructive choices on the agent's behalf. The
            # text is still recorded so the agent can react deliberately.
            self._record_dialog("confirm (auto-declined)", msg)
            return False
        return super().javaScriptConfirm(security_origin, msg)

    def javaScriptPrompt(self, security_origin, msg, default_value):  # noqa: N802
        if _agent.ACTIVE_SESSIONS:
            self._record_dialog("prompt (auto-cancelled)", msg)
            return (False, "")
        return super().javaScriptPrompt(security_origin, msg, default_value)


_RETRY_DELAYS_MS = (1200, 2500, 4000)
_MAX_ATTEMPTS = 3
_RETRY_JITTER_RATIO = 0.2

# Renderer teardown is still in flight inside renderProcessTerminated. A 0ms
# setHtml() raced that teardown on Windows; deferring a little keeps the
# recovery page from becoming another crash.
_CRASH_OVERLAY_DELAY_MS = 150
_CRASH_WINDOW_SECONDS = 60.0
_MAX_CRASHES_PER_URL = 3


def _retry_delay_ms(attempt: int) -> int:
    """Backoff for a transient load failure (1-based attempt), with jitter.

    Jitter stops restored tabs from retrying in lockstep after a network
    blip. The ladder is capped so a permanently failing URL cannot pin a
    renderer forever.
    """
    index = min(max(int(attempt), 1), len(_RETRY_DELAYS_MS)) - 1
    base = _RETRY_DELAYS_MS[index]
    jitter = int(base * _RETRY_JITTER_RATIO)
    return base + (random.randint(0, jitter) if jitter else 0)


def _https_fallback_url(page, key: str) -> str | None:
    """Return the original http:// URL when an upgraded https:// load failed.

    One fallback per upgraded URL: if http:// also fails, the normal retry
    ladder takes over. Pure helper so the decision is unit-testable without
    a Qt runtime.
    """
    fallback = getattr(page, "_https_fallback", None)
    if not fallback:
        return None
    try:
        https_url, http_url = fallback
    except (TypeError, ValueError):
        return None
    if key != https_url:
        return None
    used = getattr(page, "_https_fallback_used", None)
    if isinstance(used, set) and key in used:
        return None
    return http_url


def _is_google_sorry_url(url_str: str) -> bool:
    """True when the URL is Google's "unusual traffic" bot-challenge page.

    Module-level so it is unit-testable without a Qt runtime.
    """
    lowered = (url_str or "").lower()
    return "google.com/sorry" in lowered or "sorry/index" in lowered


# Engines to re-run a blocked Google search on, in preference order.
# Google itself is never a fallback target (it is the engine that blocked us).
_SORRY_FALLBACK_ENGINES = ("DuckDuckGo", "Bing", "Brave", "Startpage")


def _sorry_continue_url(sorry_url: str) -> str | None:
    """Extract the blocked page URL from a Google sorry page's `continue` param.

    Google's sorry page looks like:
        https://www.google.com/sorry/index?continue=https://www.google.com/search%3Fq%3Dcats&hl=en
    Returns the decoded `continue` URL, or None when absent/unparseable.
    Module-level so it is unit-testable without a Qt runtime.
    """
    try:
        qs = parse_qs(urlparse(sorry_url or "").query)
        cont = qs.get("continue", [None])[0]
        if not cont:
            return None
        return unquote(cont)
    except Exception:
        return None


def _google_search_query(search_url: str) -> str | None:
    """Extract the `q` query from a google.com/search URL, or None.

    Module-level so it is unit-testable without a Qt runtime.
    """
    try:
        parsed = urlparse(search_url or "")
        if "google.com/search" not in (parsed.netloc + parsed.path).lower():
            return None
        q = parse_qs(parsed.query).get("q", [""])[0]
        return q.strip() or None
    except Exception:
        return None


def _sorry_fallback(sorry_url: str, preferred_engine: str = "DuckDuckGo") -> tuple[str, str] | None:
    """Pick a fallback search for a blocked Google search.

    Returns (engine_name, search_url) re-running the blocked query on the
    first usable non-Google engine — the user's preferred engine when it is
    not Google, else the fixed preference order. Returns None when the
    sorry page carries no recoverable Google search query.

    Module-level so it is unit-testable without a Qt runtime.
    """
    original = _sorry_continue_url(sorry_url)
    query = _google_search_query(original) if original else None
    if not query:
        return None
    ordered = [preferred_engine] if preferred_engine in SEARCH_ENGINES else []
    ordered += [e for e in _SORRY_FALLBACK_ENGINES if e != preferred_engine]
    for engine in ordered:
        if engine == "Google":
            continue
        template = SEARCH_ENGINES.get(engine)
        if template:
            return engine, template.format(query=quote_plus(query))
    return None


def _connecting_html(p: dict, attempt: int) -> str:
    """The transient "Connecting…" placeholder, tinted to the active palette."""
    return Template(
        "<!doctype html><html><head><meta charset='utf-8'><style>"
        "body{background:$window;color:$text;font:15px system-ui;display:flex;"
        "height:100vh;align-items:center;justify-content:center;margin:0}"
        ".wrap{text-align:center}.spin{font-size:34px;color:$accent}"
        ".dim{color:$muted;font-size:12px}</style></head><body><div class='wrap'>"
        "<div class='spin'>⟳</div><p>Connecting… (attempt $n)</p>"
        "<p class='dim'>Network hiccup — retrying automatically.</p>"
        "</div></body></html>"
    ).substitute(
        window=p["window"], text=p["text"], accent=p["accent"], muted=p["muted"], n=attempt
    )


# The offline page doubles as a tiny arcade: a canvas endless-runner while
# you wait for the network (Chrome-dino homage, LuckyD neon skin).
# Colors are $placeholders tinted to the active palette per render; the game
# logic itself is untouched.
_OFFLINE_TEMPLATE = Template("""<!doctype html><html><head><meta charset='utf-8'><style>
body{background:$window;color:$text;font:15px system-ui;margin:0;
  display:flex;min-height:100vh;align-items:center;justify-content:center}
.wrap{text-align:center;max-width:560px;padding:20px}
.dim{color:$muted;font-size:12px}
canvas{background:$panel;border:1px solid $border;border-radius:12px;
  margin-top:18px;cursor:pointer;display:block}
.hint{color:$muted;font-size:11px;margin-top:8px}
b.score{color:$accent}
</style></head><body><div class='wrap'>
<div style='font-size:34px'>⚠</div>
<p>Still can't reach this site.</p>
<p class='dim'>Check your connection, firewall, or VPN — then press F5 to try again.</p>
<canvas id='g' width='520' height='150'></canvas>
<div class='hint'>meanwhile… <b>SPACE / click</b> to hop · best: <b class=score id=best>0</b></div>
<script>
const c=document.getElementById('g'),x=c.getContext('2d');
const W=c.width,H=c.height,G=H-24;
let dino={x:46,y:G,w:22,h:26,vy:0,air:false},obs=[],t=0,score=0,best=0,speed=4.2,dead=false;
function hop(){if(dead){reset();return;}if(!dino.air){dino.vy=-9.4;dino.air=true;}}
addEventListener('keydown',e=>{if(e.code==='Space'){e.preventDefault();hop();}});
c.addEventListener('pointerdown',hop);
function reset(){obs=[];t=0;score=0;speed=4.2;dead=false;dino.y=G;dino.vy=0;}
function spawn(){const h=14+Math.random()*22;obs.push({x:W+10,w:10+Math.random()*10,h:h,y:G+26-h});}
function tick(){
 t++;speed+=0.0012;
 // physics
 dino.y+=dino.vy;dino.vy+=0.5;
 if(dino.y>=G){dino.y=G;dino.vy=0;dino.air=false;}
 // obstacles
 if(t%Math.max(38,70-Math.floor(speed*3))===0||t===1)spawn();
 for(const o of obs)o.x-=speed;
 obs=obs.filter(o=>o.x>-30);
 // collision
 for(const o of obs){
  if(dino.x<o.x+o.w&&dino.x+dino.w>o.x&&dino.y+26>o.y){dead=true;best=Math.max(best,Math.floor(score));document.getElementById('best').textContent=best;}
 }
 if(!dead)score+=speed/60;
 // draw
 x.clearRect(0,0,W,H);
 x.strokeStyle='$border';x.beginPath();x.moveTo(0,G+27);x.lineTo(W,G+27);x.stroke();
 x.fillStyle=dead?'$danger':'$accent';
 x.fillRect(dino.x,dino.y,dino.w,26);
 x.fillStyle='$window';x.fillRect(dino.x+14,dino.y+6,4,4); // eye
 x.fillStyle='$accent2';
 for(const o of obs)x.fillRect(o.x,o.y,o.w,o.h);
 x.fillStyle='$muted';x.font='11px system-ui';
 x.fillText((dead?'💀 press SPACE to retry · ':'')+Math.floor(score),8,16);
 requestAnimationFrame(tick);
}
tick();
</script></div></body></html>""")


def _offline_html(p: dict) -> str:
    """The offline arcade page, tinted to the active palette (dino kept!)."""
    return _OFFLINE_TEMPLATE.substitute(
        window=p["window"],
        text=p["text"],
        muted=p["muted"],
        panel=p["panel"],
        border=p["border"],
        accent=p["accent"],
        accent2=p["accent2"],
        danger=p["danger"],
    )


# Default-theme rendering, kept as a module constant for the selftest sanity
# check (browser/selftest.py asserts the offline page still has the arcade).
_OFFLINE_HTML = _offline_html(_theme_palette(None))

_CRASH_TEMPLATE = Template(
    """<!doctype html><html><head><meta charset="utf-8"><style>
body{background:$window;color:$text;font-family:'Segoe UI',system-ui,sans-serif;
display:flex;align-items:center;justify-content:center;height:100vh;margin:0}
.card{background:$panel;border:1px solid $border;border-radius:12px;
padding:32px 40px;max-width:460px;text-align:center}
h1{font-size:20px;margin:0 0 8px;color:$danger}
p{color:$muted;font-size:14px;line-height:1.5}
a.reload{display:inline-block;margin-top:12px;background:$accent;color:#fff;
text-decoration:none;font-weight:600;padding:10px 28px;border-radius:8px}
.url{font-size:12px;word-break:break-all;margin-top:12px}
</style></head><body><div class="card">
<h1>☠ Tab crashed</h1>
<p>The page's renderer process died. Your other tabs are fine — reload to try again.</p>
<a class="reload" href="$url">Reload tab</a>
<div class="url">$url</div>
</div></body></html>"""
)


def _crash_html(p: dict, url: str) -> str:
    """Dead-tab overlay, tinted to the active palette.

    The Reload link is a plain anchor to the crashed URL — clicking it
    navigates, which spawns a fresh renderer, so no custom scheme or JS
    bridge is needed to recover the tab.
    """
    safe = html.escape(url or "about:blank", quote=True)
    return _CRASH_TEMPLATE.substitute(
        window=p["window"],
        text=p["text"],
        muted=p["muted"],
        panel=p["panel"],
        border=p["border"],
        accent=p["accent"],
        danger=p["danger"],
        url=safe,
    )


class WebView(QWebEngineView):
    """A single browser tab's web view."""

    def __init__(self, main_window, profile):
        super().__init__()
        self._mw = main_window
        self.setPage(WebPage(profile, self, main_window))
        # Let pages use the async Clipboard API — the in-browser terminal's
        # copy/paste (Ctrl+Shift+C/V, right-click menu) depends on it. The
        # engine still gates per-origin; this only removes the hard block.
        self.settings().setAttribute(
            QWebEngineSettings.WebAttribute.JavascriptCanAccessClipboard, True
        )
        # Transient network errors (ERR_NETWORK_ACCESS_DENIED & friends at
        # startup / on flaky links) would otherwise flash Chromium's scary
        # "Your Internet access is blocked" page — retry quietly instead.
        self._load_attempts: dict[str, int] = {}
        self._connecting_for: QUrl | None = None
        self._retry_timer: QTimer | None = None
        # Native (browser-process) recovery UI, shown only when the HTML
        # crash overlay itself would spawn yet another renderer.
        self._native_crash_overlay: QWidget | None = None
        self.loadFinished.connect(self._on_load_finished)
        self.loadStarted.connect(self._on_load_started)

    # ── transient-failure auto-retry ─────────────────────────────────
    def _on_load_started(self) -> None:
        # Any fresh navigation means the user is leaving the dead tab —
        # remove the native crash notice so it cannot cover the new page.
        self._dismiss_native_crash_overlay()
        if self._connecting_for is not None and self.url() != self._connecting_for:
            self._connecting_for = None  # user navigated away — cancel retry

    def _on_load_finished(self, ok: bool) -> None:
        url = self.url()
        key = url.toString()
        page = self.page()
        crashed = getattr(page, "_renderer_crashed_urls", None)
        if ok:
            if getattr(page, "_showing_crash_overlay", False):
                # The crash overlay itself finishing a load is NOT proof the
                # real site recovered — keep the URL marked until a genuine
                # reload succeeds.
                page._showing_crash_overlay = False
            else:
                if isinstance(crashed, set):
                    crashed.discard(key)
                # A real successful load proves the URL works: close the
                # crash-loop circuit and forget its failure history.
                circuit = getattr(page, "_crash_circuit_open", None)
                if isinstance(circuit, set):
                    circuit.discard(key)
                history = getattr(page, "_renderer_crash_times", None)
                if isinstance(history, dict):
                    history.pop(key, None)
                fallback = getattr(page, "_https_fallback", None)
                if fallback and isinstance(fallback, tuple) and key in fallback:
                    page._https_fallback = None
            # Don't count our own "Connecting…" placeholder as a success —
            # only a real page load resets the attempt counter.
            if self._connecting_for != url:
                self._load_attempts.pop(key, None)
            self._connecting_for = None
            self._handle_google_sorry(url)
            return
        if url.scheme() not in ("http", "https"):
            return
        if isinstance(crashed, set) and key in crashed:
            # The renderer just died for this URL. The crash overlay is the
            # recovery path; auto-retrying would loop the crash.
            self._connecting_for = None
            return
        # HTTPS-Only upgraded this navigation; the TLS/host failure may be
        # because the site is plain http. Fall back exactly once, then let
        # the normal retry ladder handle a real outage.
        fallback_url = _https_fallback_url(page, key)
        if fallback_url:
            used = getattr(page, "_https_fallback_used", None)
            if isinstance(used, set):
                used.add(key)
            downgraded = getattr(page, "_https_downgraded", None)
            if isinstance(downgraded, set):
                downgraded.add(fallback_url)
            page._https_fallback = None
            self._connecting_for = None
            self.load(QUrl(fallback_url))
            return
        if len(self._load_attempts) > 20:
            self._load_attempts.clear()
        attempts = self._load_attempts.get(key, 0) + 1
        self._load_attempts[key] = attempts
        if attempts > _MAX_ATTEMPTS:
            # Give up gracefully: clear the retry marker so the offline page
            # is not mistaken for a pending navigation (which used to keep
            # the tab stuck in a Connecting…/offline loop).
            self._connecting_for = None
            timer = self._retry_timer
            if timer is not None:
                with contextlib.suppress(Exception):
                    timer.stop()
            self.setHtml(_offline_html(_theme_palette(self._mw.settings)), url)
            return
        self._connecting_for = url
        self.setHtml(_connecting_html(_theme_palette(self._mw.settings), attempts + 1), url)
        # Schedule the retry on a timer OWNED BY THIS VIEW (never a global
        # QTimer.singleShot): if the tab is closed mid-retry the timer is
        # destroyed together with the view, so the callback can never fire
        # on a deleted C++ object. A global timer used to crash here with
        # "RuntimeError: libshiboken: Internal C++ object (WebView) already
        # deleted" (see %LOCALAPPDATA%\LuckyDBrowser\crash.log).
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(lambda u=url: self._retry(u))
        self._retry_timer = timer
        timer.start(_retry_delay_ms(attempts))

    def _retry(self, url: QUrl) -> None:
        try:
            if self._connecting_for == url or self.url() == url:
                self._connecting_for = None
                self.load(url)
        except RuntimeError:
            pass  # view torn down between scheduling and firing — nothing to do

    # ── native crash recovery (circuit breaker) ──────────────────────
    def _dismiss_native_crash_overlay(self) -> None:
        overlay = getattr(self, "_native_crash_overlay", None)
        self._native_crash_overlay = None
        if overlay is None:
            return
        with contextlib.suppress(Exception):
            overlay.hide()
        with contextlib.suppress(Exception):
            overlay.deleteLater()

    def _show_native_crash_overlay(self, crashed: str) -> bool:
        """Show the crash notice as a Qt widget, without a renderer.

        The HTML overlay is itself a page, so on a build where a URL crashes
        the renderer deterministically it can crash again while rendering the
        notice. This overlay lives entirely in the browser process, so the
        crash loop stops even when every renderer dies.
        """
        try:
            palette = _theme_palette(self._mw.settings)
        except Exception:
            palette = _theme_palette(None)
        try:
            self._dismiss_native_crash_overlay()
            overlay = QWidget(self)
            overlay.setObjectName("ldNativeCrashOverlay")
            overlay.setStyleSheet(
                "QWidget#ldNativeCrashOverlay {"
                f"background: {palette['window']};"
                "}"
                f"QLabel {{ color: {palette['text']}; }}"
                f"QLabel#ldCrashDetail {{ color: {palette['muted']}; font-size: 12px; }}"
                "QPushButton {"
                f"background: {palette['accent']}; color: #ffffff; border: 0;"
                "border-radius: 8px; padding: 10px 24px; font-weight: 600;"
                "}"
                f"QPushButton:hover {{ background: {palette['accent2']}; }}"
            )
            layout = QVBoxLayout(overlay)
            layout.setContentsMargins(48, 48, 48, 48)
            layout.setSpacing(10)
            layout.addStretch(1)
            title = QLabel("Tab crashed repeatedly")
            title.setAlignment(Qt.AlignmentFlag.AlignCenter)
            title.setStyleSheet(f"color: {palette['danger']}; font-size: 20px; font-weight: 700;")
            layout.addWidget(title)
            body = QLabel(
                "This page keeps killing its renderer. The recovery notice is "
                "shown natively so it cannot crash again."
            )
            body.setAlignment(Qt.AlignmentFlag.AlignCenter)
            body.setWordWrap(True)
            layout.addWidget(body)
            detail = QLabel(crashed or "(unknown URL)")
            detail.setObjectName("ldCrashDetail")
            detail.setAlignment(Qt.AlignmentFlag.AlignCenter)
            detail.setWordWrap(True)
            detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            layout.addWidget(detail)
            button = QPushButton("Reload tab")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(
                lambda _checked=False, u=crashed: self._recover_from_native_crash(u)
            )
            layout.addWidget(button, 0, Qt.AlignmentFlag.AlignHCenter)
            layout.addStretch(1)
            overlay.setGeometry(self.rect())
            overlay.show()
            overlay.raise_()
            self._native_crash_overlay = overlay
            return True
        except Exception:
            return False

    def _recover_from_native_crash(self, crashed: str) -> None:
        """User-initiated retry from the native overlay: reset the breaker."""
        self._dismiss_native_crash_overlay()
        key = crashed or "<unknown>"
        try:
            page = self.page()
        except Exception:
            page = None
        if page is not None:
            for attr in ("_crash_circuit_open", "_renderer_crashed_urls"):
                values = getattr(page, attr, None)
                if isinstance(values, set):
                    values.discard(key)
            history = getattr(page, "_renderer_crash_times", None)
            if isinstance(history, dict):
                history.pop(key, None)
            if getattr(page, "_showing_crash_overlay", False):
                page._showing_crash_overlay = False
        if crashed and crashed not in ("about:blank", "<unknown>"):
            with contextlib.suppress(Exception):
                self.load(QUrl(crashed))

    def resizeEvent(self, event):  # noqa: N802 (Qt API name)
        super().resizeEvent(event)
        overlay = getattr(self, "_native_crash_overlay", None)
        if overlay is not None:
            with contextlib.suppress(Exception):
                overlay.setGeometry(self.rect())

    def _handle_google_sorry(self, url) -> None:
        """Recover from Google's "unusual traffic" bot page instead of stranding the user.

        Some of Google's risk scoring is IP/reputation-based and no browser
        code can fully defeat it — so when the challenge page appears on a
        Google search, re-run the same query on a fallback engine (the user's
        configured engine when it isn't Google, else DuckDuckGo → Bing →
        Brave → Startpage). Non-Google engines never produce sorry pages, so
        the fallback cannot loop back onto itself.
        """
        try:
            url_str = url.toString()
        except Exception:
            return
        if not _is_google_sorry_url(url_str):
            return
        toast = getattr(self._mw, "toast", None)
        try:
            preferred = str(self._mw.settings.get("search_engine", "DuckDuckGo"))
        except Exception:
            preferred = "DuckDuckGo"
        fallback = _sorry_fallback(url_str, preferred)
        if fallback is not None:
            engine, fallback_url = fallback
            if callable(toast):
                toast(
                    f"Google flagged this search as automated traffic — re-ran it on {engine}.",
                    "warning",
                )
            with contextlib.suppress(Exception):
                self.load(QUrl(fallback_url))
            return
        # No recoverable query (sorry page reached some other way) — keep the
        # old advisory, once per session.
        if getattr(self._mw, "_google_sorry_warned", False):
            return
        self._mw._google_sorry_warned = True
        if callable(toast):
            toast(
                "Google flagged this as automated traffic. You can switch the "
                "default search engine in Settings (DuckDuckGo, Bing, Brave, "
                "Startpage).",
                "warning",
            )

    # ── popups ───────────────────────────────────────────────────────
    # target=_blank / window.open -> open as a new tab in this window.
    def createWindow(self, _window_type):  # noqa: N802 (Qt API name)
        return self._mw.create_popup_view()

    # ── mouse back/forward buttons ──────────────────────────────────
    def wheelEvent(self, event):  # noqa: N802
        # Ctrl + wheel = zoom (standard browser muscle memory).
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            if event.angleDelta().y() > 0:
                self._mw.zoom_in()
            else:
                self._mw.zoom_out()
            event.accept()
            return
        super().wheelEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.XButton1:
            self.back()
            event.accept()
            return
        if event.button() == Qt.MouseButton.XButton2:
            self.forward()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    # ── context menu ─────────────────────────────────────────────────
    def _translate_page(self, page_url: str) -> None:
        """In-page translation via the built-in userscript pipeline.

        The userscript's __luckydTranslateNow() collects visible texts and
        the bridge translates them in place (free endpoint, no keys). The
        legacy Google proxy page stays as the fallback when the bridge is
        unavailable (QtWebChannel missing, internal pages) — honest
        degradation, never a dead menu entry.
        """

        def _on_result(res) -> None:
            if res:
                return  # pipeline running — the in-page bar shows progress
            self._mw.open_in_new_tab(
                QUrl(
                    "https://translate.google.com/translate?sl=auto&tl=en&u="
                    + quote(page_url, safe="")
                )
            )

        with contextlib.suppress(Exception):
            self.page().runJavaScript(
                "(typeof window.__luckydTranslateNow === 'function'"
                " ? String(window.__luckydTranslateNow()) : '')",
                _on_result,
            )

    def contextMenuEvent(self, event):  # noqa: N802
        page = self.page()
        if page.url().path() == "/terminal":
            # The terminal tab renders its own in-page Copy/Paste menu — its
            # selection lives in xterm.js, which Qt's selectedText can't see.
            return
        request = self.lastContextMenuRequest()
        menu = QMenu(self)

        link_url = request.linkUrl() if request else QUrl()
        selected = (request.selectedText() or "").strip() if request else ""
        media_url = request.mediaUrl() if request else QUrl()

        # Spell-check suggestions sit on top, like every pro browser.
        if request is not None:
            with contextlib.suppress(Exception):
                if request.misspelledWord():
                    for suggestion in request.spellCheckerSuggestions()[:4]:
                        menu.addAction(
                            f"✓ {suggestion}",
                            lambda s=suggestion: page.replaceMisspelledWord(s),
                        )
                    menu.addSeparator()

        if link_url.isValid() and not link_url.isEmpty():
            menu.addAction(
                "Open Link in New Tab",
                lambda: self._mw.open_in_new_tab(link_url),
            )
            menu.addAction(
                "Open Link in Side Pane",
                lambda: self._mw.open_in_side_pane(link_url),
            )
            menu.addAction(
                "Open Link in New Window",
                lambda: self._mw._app.new_window(url=link_url),
            )
            menu.addAction(
                "Copy Link Address",
                lambda: QGuiApplication.clipboard().setText(link_url.toString()),
            )
            menu.addAction(
                "Copy Link as Markdown",
                lambda: QGuiApplication.clipboard().setText(
                    f"[{page.title()}]({link_url.toString()})"
                ),
            )
            menu.addAction(
                "Save Link As…",
                lambda: page.triggerAction(QWebEnginePage.WebAction.DownloadLinkToDisk),
            )
            menu.addSeparator()

        back = menu.addAction("Back", self.back)
        back.setEnabled(self.history().canGoBack())
        fwd = menu.addAction("Forward", self.forward)
        fwd.setEnabled(self.history().canGoForward())
        menu.addAction("Reload", self.reload)
        menu.addSeparator()

        if selected:
            menu.addAction("Copy", lambda: page.triggerAction(QWebEnginePage.WebAction.Copy))
            label = selected if len(selected) <= 24 else selected[:24] + "…"
            menu.addAction(f'Search for "{label}"', lambda: self._mw.search_for(selected))
            menu.addAction(
                "Copy Link to Highlighted Text",
                lambda: QGuiApplication.clipboard().setText(
                    page.url().toString() + "#:~:text=" + quote(selected[:300], safe="")
                ),
            )
            ai_menu = menu.addMenu("AI Assistant")
            for action_label, instruction in (
                ("💡 Explain this clearly", "Explain this clearly with intuitive context:"),
                ("📝 Summarize into bullets", "Summarize this into concise key bullet points:"),
                ("🔍 Fact-check & verify", "Verify and fact-check the following statement:"),
                (
                    "💻 Convert to code / implementation",
                    "Convert this description or algorithm into clean code:",
                ),
                ("🌐 Translate to English", "Translate this to English:"),
            ):
                ai_menu.addAction(
                    action_label,
                    lambda i=instruction, s=selected: self._mw.ai_sidebar.ask_about(i, s),
                )
            menu.addAction("Read Aloud Selection", lambda s=selected: self._mw.read_aloud(s))
            menu.addSeparator()

        if media_url.isValid() and not media_url.isEmpty():
            if str(media_url.scheme()) in ("http", "https", "data"):
                # Native pop-out (PiP): only schemes that can be re-embedded
                # get the entry; blob:/MSE media classifies as refuse on the
                # Python side, so the pill (userscript) handles those pages.
                menu.addAction(
                    "Pop Out Video",
                    lambda: self._mw._app.open_pip_url(media_url.toString()),
                )
            menu.addAction(
                "Open Media in New Tab",
                lambda: self._mw.open_in_new_tab(media_url),
            )
            menu.addAction(
                "Save Media As…",
                lambda: page.triggerAction(QWebEnginePage.WebAction.DownloadImageToDisk),
            )
            menu.addSeparator()

        page_url = page.url().toString()
        if page_url.startswith(("http://", "https://")):
            menu.addAction("Translate Page", lambda: self._translate_page(page_url))
            menu.addAction("Read Aloud Page", self._mw.read_aloud_page)
            menu.addAction("Summarize This Page", self._mw.summarize_page)
            menu.addAction("Site Permissions…", self._mw.open_site_permissions)
            menu.addSeparator()

        menu.addAction("Inspect Element", self._mw.open_devtools)
        menu.exec(event.globalPos())
