"""Application object: owns QApplication, shared services, and windows."""

from __future__ import annotations

import contextlib
import threading
from pathlib import Path

from browser_core.adblock import AdBlockInterceptor
from browser_core.autofill import install as autofill_install
from browser_core.harness_bridge import HarnessSupervisor
from browser_core.loopback_auth import LoopbackAuthRegistry
from browser_core.notes import NotesStore
from browser_core.password_manager import PasswordManager
from browser_core.permissions import PermissionStore
from browser_core.profile import default_profile
from browser_core.scripts import ScriptEngine
from browser_core.session import SessionStore
from browser_core.settings import SettingsStore
from browser_core.startup import startup_urls_from_argv
from browser_core.storage import Storage
from browser_core.workspaces import WorkspaceStore
from browser_ui.downloads import shared_download_owner
from browser_ui.main_window import MainWindow
from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

ASSETS_DIR = Path(__file__).resolve().parent / "assets"


class _AppBus(QObject):
    """Thread-safe signal bus — worker threads emit, the GUI thread receives."""

    harness_booted = Signal(bool, str)  # (ok, error_message)


class BrowserApp:
    def __init__(self, argv):
        self.qapp = QApplication(argv)
        self.qapp.setApplicationName("luckyd-browser")
        self.qapp.setApplicationDisplayName("LuckyD")
        self.qapp.setOrganizationName("LuckyD")

        # Use the multi-resolution ICO for title bars, taskbar, Alt+Tab and
        # dialogs.  The old PNG is a mostly-transparent legacy mark and
        # becomes invisible against light Windows title bars.
        icon_path = ASSETS_DIR / "professional_icon.ico"
        if icon_path.exists():
            self.qapp.setWindowIcon(QIcon(str(icon_path)))

        self.settings = SettingsStore()
        self.storage = Storage()
        self.session_store = SessionStore()
        self.permissions = PermissionStore()
        self.workspaces = WorkspaceStore()
        # Session autosave: windows call schedule_session_save() on every tab
        # change; one debounced timer snapshots all windows at once.
        self._session_timer = QTimer(self.qapp)
        self._session_timer.setSingleShot(True)
        self._session_timer.setInterval(1200)
        self._session_timer.timeout.connect(self.save_session)
        self.loopback_auth = LoopbackAuthRegistry()
        self.adblock = AdBlockInterceptor(
            enabled=bool(self.settings.get("adblock_enabled", True)),
            loopback_auth=self.loopback_auth,
        )
        self.adblock.set_site_exceptions(
            list(self.settings.get("adblock_site_exceptions", []) or [])
        )

        self.profile = default_profile()
        self.profile.setUrlRequestInterceptor(self.adblock)
        self.profile.downloadRequested.connect(self._dispatch_download)
        self.scripts = ScriptEngine(self.profile, self.settings)

        # Password manager (list/add/edit/delete/fill) on top of Dylan's
        # DPAPI logins + the in-page autofill prompt bridge.
        self.passwords = PasswordManager(self.storage)
        self._install_autofill()
        # In-page translation bridge rides each page's private QWebChannel.
        self._install_translate()
        # Native pop-out video (PiP) bridge + overlay window owner.
        self.pip_window = None
        self._install_pip()
        # Quick notes (SQLite in the user data dir; no cloud).
        self.notes = NotesStore()
        # Detached agent runs: subprocesses owned by the APP (not tabs),
        # so closing the /runs tab never kills a running job. A poll
        # timer toasts completion.
        from browser_core.detached_runs import get_run_manager

        self.detached = get_run_manager()
        self._detached_timer = QTimer(self.qapp)
        self._detached_timer.setInterval(2500)
        self._detached_timer.timeout.connect(self._poll_detached_runs)
        self._detached_timer.start()

        # One harness backend for the whole app: the sidebar's harness mode,
        # the dashboard all share this supervisor.
        self.harness = HarnessSupervisor()

        self.bus = _AppBus()
        self.bus.harness_booted.connect(self._on_harness_boot)

        # Browser Control API — localhost HTTP control of the live browser
        # (the luckyd-code.exe harness and local scripts drive tabs with it).
        # Started BEFORE the first window so new tabs can use the live
        # dashboard (http://127.0.0.1:9777/dashboard) from the very first tab.
        self.control_server = None
        if bool(self.settings.get("browser_api_enabled", True)):
            self.start_control_server()

        # In-browser terminal — WebSocket↔PTY bridge for the LuckyD Code CLI.
        # Started with the Control API; the /terminal tab connects to it.
        self.terminal_server = None
        self.start_terminal_server()
        # Origin-scoped loopback auth (bearer header injection for the exact
        # control-server origin), replacing port-unscoped session cookies.
        self.install_local_auth_cookies(self.profile)
        # Engine codec capability (H.264/AAC) — detected once, offscreen;
        # powers the one-time "some videos won't play" notice and /status.
        self.codec_support: dict = {"probed": False}
        self._probe_codecs_async()
        self.qapp.aboutToQuit.connect(self.stop_control_server)
        self.qapp.aboutToQuit.connect(self.stop_terminal_server)
        self.qapp.aboutToQuit.connect(self.stop_harness)

        self.windows: list[MainWindow] = []
        first_window = self.new_window()
        self._restore_previous_session(first_window)
        for url in startup_urls_from_argv(argv):
            first_window.open_in_new_tab(url)
        self._announce_whats_new(first_window)

        # Auto-start the coding-agent backend (luckyd-code.exe) in the
        # background — the one-window platform: browser + assistant + agent.
        if bool(self.settings.get("harness_autostart", True)):
            self.boot_harness_async()

        # 10.9.1: new users get the agent tools automatically. The installer
        # leaves an opt-in marker; this launches the bundled idempotent
        # bootstrap once in its own console so downloads stay visible while
        # the browser remains usable. Source checkouts are skipped.
        try:
            from browser_core.first_run_setup import launch_first_run_setup

            launch_first_run_setup(self.settings)
        except Exception as exc:  # setup must never block startup
            print(f"[browser] first-run setup skipped: {exc}")

    def new_window(self, incognito: bool = False, url=None) -> MainWindow:
        win = MainWindow(self, incognito=incognito)
        self.windows.append(win)
        win.destroyed.connect(lambda: self._forget(win))
        if url is not None:
            win.open_in_new_tab(url)
        win.show()
        return win

    def _forget(self, win) -> None:
        if win in self.windows:
            self.windows.remove(win)

    def _dispatch_download(self, download) -> None:
        """Route downloads from the shared profile to a persisting dock.

        The shared profile is the persistent one, so its downloads must be
        owned by a normal window — an incognito window's dock is
        session-only (never records history) and is destroyed with the
        window. See downloads.shared_download_owner.
        """
        target = shared_download_owner(self.qapp.activeWindow(), self.windows)
        if target is not None:
            target.downloads_handle(download)

    def apply_adblock(self, enabled: bool) -> None:
        self.settings.set("adblock_enabled", enabled)
        self.adblock.set_enabled(enabled)

    # ── engine codec capability ─────────────────────────────────────
    def _probe_codecs_async(self) -> None:
        """One-shot offscreen probe of the engine's H.264/AAC support.

        The stock PySide6 wheels build Qt WebEngine without proprietary
        codecs, so H.264-only videos fail with a format error while
        YouTube (VP9/Opus) plays fine. Rather than letting that read as a
        browser bug, record the capability and explain it once. The
        runJavaScript callback only ever fires from the event loop — i.e.
        after __init__ has created the windows — so the toast has a
        window to land on. Detection must never block or crash startup.
        """
        try:
            import json as _json

            from browser_core.codecs import (
                CODEC_PROBE_JS,
                classify_codec_support,
                codec_notice_text,
            )
            from PySide6.QtWebEngineCore import QWebEnginePage

            page = QWebEnginePage(self.profile, None)

            def _done(raw) -> None:
                try:
                    if isinstance(raw, str):
                        with contextlib.suppress(Exception):
                            support = classify_codec_support(_json.loads(raw))
                    else:
                        support = classify_codec_support(None)
                    self.codec_support = support
                    if support.get("probed"):
                        self.settings.set("codec_h264", bool(support.get("h264")))
                        self.settings.set("codec_aac", bool(support.get("aac")))
                    notice = codec_notice_text(support)
                    if notice and not bool(self.settings.get("codec_notice_shown", False)):
                        self.settings.set("codec_notice_shown", True)
                        for win in list(self.windows):
                            with contextlib.suppress(Exception):
                                win.toasts.show(notice, kind="warn")
                except Exception:
                    pass  # capability detection is cosmetic, never fatal
                finally:
                    page.deleteLater()

            page.runJavaScript(CODEC_PROBE_JS, _done)
        except Exception:
            self.codec_support = {"probed": False}

    def _current_page_url(self) -> str:
        """Active-tab URL for startup templates (real pages bind themselves)."""
        target = self.qapp.activeWindow()
        if target not in self.windows and self.windows:
            target = self.windows[-1]
        if target is None:
            return ""
        view = target.tabs.current_view()
        return view.url().toString() if view is not None else ""

    def _install_autofill(self) -> None:
        """Initialize private per-page channels for login prompts.

        Registers the shared JavaScript loader too: qwebchannel.js owns the
        transport's single ``onmessage`` slot, so exactly ONE client may
        call ``new QWebChannel`` per page — the loader publishes it as
        ``window.__ldChannelReady`` for every bridge userscript. The Qt
        channel and every credential-bearing bridge are per-page, not shared.
        """
        try:
            if not autofill_install(self.passwords, self._current_page_url, self.qapp):
                return
            qwebchannel = ASSETS_DIR / "vendor" / "qwebchannel.js"
            self.scripts.add_persistent_script(
                "qwebchannel", qwebchannel.read_text(encoding="utf-8")
            )
            loader = ASSETS_DIR / "vendor" / "ld_channel_loader.js"
            self.scripts.add_persistent_script(
                "ld-channel-loader", loader.read_text(encoding="utf-8")
            )
        except Exception as exc:
            print(f"[browser] autofill bridge not installed: {exc}")

    def _install_translate(self) -> None:
        """Register translate on every page's private QWebChannel.

        Autofill initializes the channel factory first; this adds fresh
        ``ltranslate`` objects per page. Never fatal — the context menu's
        legacy proxy fallback still works without it.
        """
        try:
            from browser_core.autofill import channel as autofill_channel
            from browser_core.translate_bridge import install as translate_install

            chan = autofill_channel()
            if chan is None:
                return
            if not translate_install(self.settings, self._current_page_url, chan):
                print("[browser] translate bridge not installed")
        except Exception as exc:
            print(f"[browser] translate bridge not installed: {exc}")

    def _install_pip(self) -> None:
        """Register the PiP (pop-out video) bridge (never fatal)."""
        try:
            from browser_core.autofill import channel as autofill_channel
            from browser_core.pip_bridge import install as pip_install

            chan = autofill_channel()
            if chan is None:
                return
            if not pip_install(chan, self.open_pip_decision, self._notify_all):
                print("[browser] pip bridge not installed")
        except Exception as exc:
            print(f"[browser] pip bridge not installed: {exc}")

    def _notify_all(self, message: str) -> None:
        """Toast every open window (refusals, open failures)."""
        for win in list(self.windows):
            with contextlib.suppress(Exception):
                win.toasts.show(str(message), kind="warn")

    def _poll_detached_runs(self) -> None:
        """Toast the moment a detached agent run completes (GUI timer)."""
        try:
            for run in self.detached.poll():
                name = str(run.get("name") or run.get("id") or "run")
                status = str(run.get("status") or "finished")
                exit_code = run.get("exit")
                detail = f"exit {exit_code}" if isinstance(exit_code, int) else status
                for win in list(self.windows):
                    with contextlib.suppress(Exception):
                        win.toasts.show(
                            f"Detached run “{name}” finished ({detail}).",
                            kind="ok" if status == "done" else "warn",
                        )
        except Exception:
            pass  # the poll timer must never break the GUI loop

    def open_pip_decision(self, decision: dict) -> bool:
        """Open (or replace) the pop-out overlay for a classify decision."""
        try:
            from browser_ui.pip_window import PipWindow

            if self.pip_window is None:
                self.pip_window = PipWindow(self.profile)
            return bool(self.pip_window.open_media(decision))
        except Exception as exc:
            print(f"[browser] pop-out failed: {exc}")
            return False

    def open_pip_url(self, url: str) -> bool:
        """Context-menu entry: classify a direct media URL and pop it out.

        Refusals toast honestly instead of opening a broken window.
        """
        from browser_core.pip import classify_media

        decision = classify_media(str(url or ""), "")
        if decision.get("kind") == "refuse":
            self._notify_all(str(decision.get("reason") or "This video can't be popped out."))
            return False
        return self.open_pip_decision(decision)

    def pip_state(self) -> dict:
        """State of the pop-out window for GET /pip/state."""
        window = self.pip_window
        if window is None:
            return {"open": False, "kind": "", "url": ""}
        try:
            return window.state()
        except RuntimeError:
            self.pip_window = None
            return {"open": False, "kind": "", "url": ""}

    def open_passwords_dialog(self) -> bool:
        """LuckyD Passwords manager (list/add/edit/delete/fill).

        Called on the GUI thread (Control API marshals via GuiInvoker).
        "Fill current page" runs the fill JS in the active tab.
        """
        try:
            from browser_ui.passwords_dialog import PasswordsDialog

            parent = self.qapp.activeWindow()
            if parent not in self.windows and self.windows:
                parent = self.windows[-1]

            def fill_page(origin, username, password):
                from browser_core.password_manager import fill_js

                view = parent.tabs.current_view() if parent else None
                if view is None:
                    return "no active tab to fill"
                # Fire-and-forget: the result (filled / no password field)
                # shows on the page itself; only hard failures report here.
                view.page().runJavaScript(fill_js(username, password), lambda _res: None)
                return None

            dlg = PasswordsDialog(self.storage, fill_page=fill_page, parent=parent)
            dlg.setModal(False)
            dlg.show()
            return True
        except Exception as exc:
            print(f"[browser] passwords dialog failed: {exc}")
            return False

    def open_notes_dialog(self) -> bool:
        """LuckyD Notes panel (create/edit/delete/search).

        Called on the GUI thread (Control API marshals via GuiInvoker).
        """
        try:
            from browser_ui.notes_dialog import NotesDialog

            parent = self.qapp.activeWindow()
            if parent not in self.windows and self.windows:
                parent = self.windows[-1]
            dlg = NotesDialog(self.notes, parent=parent)
            dlg.setModal(False)
            dlg.show()
            return True
        except Exception as exc:
            print(f"[browser] notes dialog failed: {exc}")
            return False

    def set_adblock_site_exception(self, host: str, blocked: bool) -> dict:
        """Per-site ad-block toggle: 'don't block on this site'.

        ``blocked=False`` adds the site (and its subdomains) to the
        exception list; ``blocked=True`` removes it. Persisted in
        settings and applied to the live interceptor immediately.
        Returns the new state for the API response.
        """
        host = str(host or "").strip().lower()
        if not host:
            return {"state": "error", "error": "host required"}
        current = list(self.settings.get("adblock_site_exceptions", []) or [])
        if blocked:
            current = [h for h in current if h != host]
        elif host not in current:
            current.append(host)
        self.settings.set("adblock_site_exceptions", current)
        self.adblock.set_site_exceptions(current)
        return {"state": "ok", "host": host, "blocked": blocked, "exceptions": sorted(current)}

    # ── Browser Control API ───────────────────────────────────────────

    def _control_approval(self, request: dict) -> bool:
        """Approval callback for consequential Control-API agent actions.

        Resolves the active window's sidebar at call time (the backend is
        app-scoped, windows come and go). No window/sidebar = deny.
        """
        win = None
        with contextlib.suppress(Exception):
            active = self.qapp.activeWindow()
            if active is not None and active in self.windows:
                win = active
        if win is None and self.windows:
            win = self.windows[-1]
        sidebar = getattr(win, "ai_sidebar", None) if win is not None else None
        if sidebar is None:
            return False
        return bool(sidebar.ask_agent_approval(request))

    def start_control_server(self) -> bool:
        """Start the localhost Browser Control API (idempotent)."""
        if self.control_server is not None and self.control_server.running:
            return True
        from browser_core.control_server import (
            BrowserControlServer,
            QtBrowserBackend,
        )

        try:
            # LUCKYD_API_PORT overrides the setting (tests run side-by-side
            # with a real browser instance, which already owns 9777).
            import os

            port = int(
                os.environ.get("LUCKYD_API_PORT")
                or int(self.settings.get("browser_api_port", 9777))
            )
            token = str(self.settings.get("browser_api_token", "") or "")
            self.control_backend = QtBrowserBackend(self, approve_action=self._control_approval)
            server = BrowserControlServer(
                self.control_backend,
                port=port,
                token=token,
                harness=self.harness,
                settings=self.settings,
            )
            server.start()
        except Exception as exc:  # port busy, etc. — browsing must go on
            print(f"[browser] Control API not started: {exc}")
            self.control_server = None
            return False
        self.control_server = server
        self._sync_loopback_auth()
        print(f"[browser] Control API listening on {server.base_url}")
        return True

    def stop_control_server(self) -> None:
        if self.control_server is not None:
            self.control_server.stop()
            self.control_server = None
        self._sync_loopback_auth()

    def _sync_loopback_auth(self) -> None:
        """Register the live control server's exact origin + bearer token."""
        registry = getattr(self, "loopback_auth", None)
        if registry is None:
            return
        from browser_core.loopback_auth import sync_control_server_auth

        sync_control_server_auth(registry, getattr(self, "control_server", None))

    # ── In-browser terminal (WebSocket↔PTY bridge) ──────────────────────

    def start_terminal_server(self) -> bool:
        """Start the terminal WS→PTY bridge (idempotent; never fatal)."""
        if self.terminal_server is not None and self.terminal_server.running:
            return True
        try:
            from browser_core.terminal_server import TerminalServer

            port = int(self.settings.get("terminal_port", 9881))
            cli = str(self.settings.get("terminal_cli", "") or "")
            cli2 = str(self.settings.get("terminal_cli2", "") or "")
            token = str(self.settings.get("terminal_token", "") or "")
            # Hub slice 9: the control server's base URL, so agent CLIs
            # spawned on the PTY know where the shared handoff note
            # lives. Prefer the live server's own URL (it already
            # resolved LUCKYD_API_PORT vs the setting); fall back to the
            # same port expression start_control_server uses.
            # NOTE: the getattr default must NOT sit as the right operand
            # of `and` in the if below — mypy 1.20 infers its type var
            # from the boolean context and demands a bool default.
            control_base_url = (
                getattr(self.control_server, "base_url", "")
                if self.control_server is not None
                else ""
            )
            if control_base_url:
                hub_url = str(control_base_url)
            else:
                import os

                hub_port = int(
                    os.environ.get("LUCKYD_API_PORT")
                    or int(self.settings.get("browser_api_port", 9777))
                )
                hub_url = f"http://127.0.0.1:{hub_port}"
            server = TerminalServer(
                port=port,
                cli_path=cli,
                cli2_path=cli2,
                token=token,
                settings=self.settings,
                hub_url=hub_url,
            )
            if not server.start():
                print(
                    "[browser] terminal bridge not started (PTY backend or websockets unavailable)"
                )
                self.terminal_server = None
                return False
        except Exception as exc:  # port busy, etc. — browsing must go on
            print(f"[browser] terminal bridge not started: {exc}")
            self.terminal_server = None
            return False
        self.terminal_server = server
        print(f"[browser] terminal bridge on ws://{server.host}:{server.port}")
        return True

    def stop_terminal_server(self) -> None:
        if self.terminal_server is not None:
            self.terminal_server.stop()
            self.terminal_server = None

    def install_local_auth_cookies(self, profile) -> None:
        """Install origin-scoped loopback auth on a WebEngine profile.

        Method name kept for compatibility (4.0 seeded HttpOnly domain cookies
        here). Cookies ignore ports, so ``luckyd_ctl``/``luckyd_term`` were
        sent to every local port and readable by arbitrary local web servers.
        Now the adapter registry syncs the control server's exact origin into
        the profile's request interceptor, which injects
        ``Authorization: Bearer`` only for that origin (and only for our own
        pages). Any legacy loopback cookies are removed from the profile.

        Called for every WebEngine profile (the default window and each
        incognito window); safe when the control server is not running.
        """
        self._sync_loopback_auth()
        with contextlib.suppress(Exception):
            profile.setUrlRequestInterceptor(self.adblock)
        # Remove legacy port-unscoped cookies left by older versions.
        with contextlib.suppress(Exception):
            from browser_core.loopback_auth import clear_legacy_loopback_cookies
            from PySide6.QtNetwork import QNetworkCookie

            clear_legacy_loopback_cookies(profile, QNetworkCookie)

    def set_browser_api_enabled(self, enabled: bool) -> None:
        """Tools-menu toggle: persist + start/stop the Control API."""
        self.settings.set("browser_api_enabled", bool(enabled))
        if enabled:
            self.start_control_server()
        else:
            self.stop_control_server()

    # ── Harness (coding-agent backend) ────────────────────────────────

    def stop_harness(self) -> None:
        """Stop the harness this app spawned; never leave an orphan holding port 8000."""
        with contextlib.suppress(Exception):
            self.harness.stop_blocking()

    def boot_harness_async(self) -> None:
        """Start luckyd-code.exe in a daemon thread; toast via the app bus."""

        def _work() -> None:
            ok, err = self.harness.start_blocking(timeout=30.0)
            self.bus.harness_booted.emit(ok, err)

        threading.Thread(target=_work, name="harness-boot", daemon=True).start()

    def _on_harness_boot(self, ok: bool, err: str) -> None:
        """GUI-thread delivery of the boot result: toast + sidebar refresh."""
        if ok:
            tools = self.harness.last.get("tools")
            msg = f"Coding agent ready — {tools or '98'} tools online"
            print(f"[browser] Harness up at {self.harness.url} ({tools} tools)")
            kind = "ok"
        else:
            msg = f"Coding agent backend didn't start{': ' + err if err else ''} — try restarting the browser"
            print(f"[browser] Harness boot failed: {err}")
            kind = "warn"
        for win in list(self.windows):
            with contextlib.suppress(Exception):
                win.toasts.show(msg, kind=kind)

    # ── Session restore ("continue where you left off") ─────────────────

    def schedule_session_save(self) -> None:
        """Debounced autosave — called by windows on every tab/URL change."""
        self._session_timer.start()

    def save_session(self) -> None:
        """Snapshot every normal window and persist them (atomic write)."""
        try:
            windows = []
            for win in list(self.windows):
                try:
                    snapshot = win._session_snapshot()
                except Exception:
                    snapshot = None
                if snapshot:
                    windows.append(snapshot)
            if windows:
                self.session_store.save(windows)
            else:
                # All windows closed (or only incognito left) — next launch
                # starts fresh instead of resurrecting a stale session.
                self.session_store.clear()
        except Exception:
            pass  # session saving must never take the app down

    def _restore_previous_session(self, first_window: MainWindow) -> None:
        """Reopen last session's tabs when startup_mode is 'restore'."""
        try:
            if str(self.settings.get("startup_mode", "restore")) != "restore":
                return
            windows = self.session_store.load().get("windows") or []
            if not windows:
                return
            first_window.restore_session(windows[0])
            for extra in windows[1:]:
                self.new_window().restore_session(extra)
        except Exception as exc:  # a bad session file must never block startup
            print(f"[browser] session restore skipped: {exc}")

    def _announce_whats_new(self, window: MainWindow) -> None:
        """Popup announcements are gone (Dylan 2026-10-22 — no tip popups).

        Kept as a version marker only: record that this build has been
        seen so nothing downstream waits on a first-launch announcement.
        ``window`` is accepted (and unused) for the existing call site.
        """
        del window
        try:
            from browser import __version__

            self.settings.set("last_seen_version", __version__)
        except Exception:
            pass

    def run(self) -> int:
        return self.qapp.exec()
