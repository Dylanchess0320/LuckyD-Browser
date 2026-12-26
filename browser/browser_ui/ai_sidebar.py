"""AI sidebar: chat with page context, quick actions, autonomous agent."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import html
import json
import re
import threading
import time

from browser_core.agent import (
    ActionUndoStack,
    AgentSession,
    JsBridge,
    resolve_agent_view,
)
from browser_core.ai_bridge import _CLINE_USAGE_FREE_TIER, _MODEL_PRICES, AIBridge
from browser_core.brand import tokens as _brand_tokens
from browser_core.lucky import system_prompt as _lucky_system_prompt
from browser_core.skills import (
    Skill,
    list_skills,
    match_skill,
    skill_chip_label,
    skill_system_prompt,
)
from PySide6.QtCore import QBuffer, QIODevice, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDockWidget,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QTextBrowser,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

# Lucky's voice, single-sourced from browser_core.lucky (VOICE). The literal
# copy used to live here; using system_prompt() keeps the sidebar's system
# prompt identical to the tested persona — no drift, no duplication.
_SYSTEM = _lucky_system_prompt()

# ── markdown-lite → HTML (chat bubbles) ──────────────────────────────────
# Deliberately small: fenced code, inline code, bold, headings, bullet and
# numbered lists, paragraphs. Everything is HTML-escaped FIRST so model
# output can never inject markup into the chat view.

# The active theme's design tokens, set by AiSidebar.__init__ so chat bubbles,
# code blocks and status lines match the rest of the product (not hard-coded
# neon). Re-applied when the theme changes via AiSidebar._apply_theme().
_P: dict = {}

# Neutral stand-in, used only if a style helper ever ran before
# AiSidebar._apply_theme() populated _P. The app always applies the theme
# first in __init__, so this is unreachable in practice — it exists so no
# hardcoded neon value can flash through on a light theme.
_NEUTRAL = "#808080"


def _tok(key: str) -> str:
    """Read a design token — _P is the single source of truth."""
    return _P.get(key, _NEUTRAL)


def _code_style() -> str:
    return (
        f"background:{_tok('window')};"
        f"border:1px solid {_tok('border')};border-radius:10px;"
        "padding:9px 11px;margin:6px 0;font-family:'Cascadia Code',Consolas,"
        "monospace;font-size:12px;white-space:pre-wrap;"
    )


def _inline_code_style() -> str:
    return (
        f"background:{_tok('window')};border-radius:5px;"
        "padding:1px 6px;font-family:'Cascadia Code',Consolas,monospace;"
        "font-size:12px;"
    )


def _md_inline(text: str) -> str:
    """Inline markdown for one non-code segment (already plain text)."""
    h = html.escape(text)
    h = re.sub(r"`([^`\n]+)`", rf"<code style='{_inline_code_style()}'>\1</code>", h)
    h = re.sub(r"\*\*([^*\n]+)\*\*", r"<b>\1</b>", h)
    h = re.sub(r"^#{1,6}\s+(.+?)\s*$", r"<b>\1</b>", h, flags=re.M)
    paragraphs = re.split(r"\n{2,}", h)
    out = []
    for para in paragraphs:
        lines = [ln for ln in para.split("\n") if ln.strip()]
        if len(lines) > 1 and all(re.match(r"^\s*(?:[-*•]|\d+[.)])\s+", ln) for ln in lines):
            items = "".join(
                "<li>" + re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", ln) + "</li>" for ln in lines
            )
            out.append(f"<ul style='margin:4px 0 4px 16px'>{items}</ul>")
        else:
            out.append("<p style='margin:4px 0'>" + "<br>".join(lines) + "</p>")
    return "".join(out)


def _md_lite(text: str) -> str:
    """Render a small, safe Markdown subset to HTML for the chat bubbles."""
    out = []
    for i, part in enumerate(str(text).split("```")):
        if i % 2 == 1:
            code = part
            newline = code.find("\n")
            if newline != -1 and re.fullmatch(r"[A-Za-z0-9_+.#-]{1,20}", code[:newline].strip()):
                code = code[newline + 1 :]
            out.append(f"<pre style='{_code_style()}'>{html.escape(code.strip())}</pre>")
        else:
            out.append(_md_inline(part))
    return "".join(out)


def _bubble(role: str, content_html: str) -> str:
    """One chat bubble with a colored edge per role."""
    edges = {
        "user": _tok("accent"),
        "assistant": _tok("accent2"),
        "error": _tok("danger"),
    }
    labels = {"user": "You", "assistant": "Assistant", "error": "Error"}
    color = edges.get(role, _tok("muted"))
    label = labels.get(role, role.title())
    return (
        f"<div style='margin:8px 0;padding:7px 11px;background:rgba(255,255,255,.04);"
        f"border-left:3px solid {color};border-radius:8px'>"
        f"<div style='color:{color};font-weight:600;font-size:11px;margin-bottom:2px'>"
        f"{label}</div>{content_html}</div>"
    )


# Harness result prefixes that mean "the coding-agent backend never
# accepted the task" (see _HarnessWorker._flow) — safe to re-run the task
# on the built-in tab agent; anything else means the task may have run.
_HARNESS_DEAD_ENDS = (
    "Coding-agent server isn't responding",
    "Coding-agent backend not found",
)


class _ChatWorker(QThread):
    token = Signal(str)
    finished = Signal(str, str)
    failed = Signal(str)

    def __init__(self, bridge, messages, provider, parent=None):
        super().__init__(parent)
        self._bridge = bridge
        self._messages = messages
        self._provider = provider

    def run(self):
        try:
            text, used = asyncio.run(
                self._bridge.chat(
                    self._messages,
                    provider=self._provider,
                    on_token=lambda t: self.token.emit(t),
                )
            )
            self.finished.emit(text, used)
        except Exception as exc:
            self.failed.emit(str(exc))


class _AgentWorker(QThread):
    step = Signal(str)
    finished = Signal(str)

    def __init__(self, session, task, provider, parent=None):
        super().__init__(parent)
        self._session = session
        self._task = task
        self._provider = provider

    def run(self):
        try:
            result = asyncio.run(
                self._session.run(
                    self._task,
                    provider=self._provider,
                    on_step=lambda m: self.step.emit(m),
                )
            )
            self.finished.emit(result)
        except Exception as exc:
            self.finished.emit(f"Agent error: {exc}")


class _ModelWorker(QThread):
    ready = Signal(list)

    def __init__(self, bridge, provider, parent=None):
        super().__init__(parent)
        self._bridge = bridge
        self._provider = provider

    def run(self):
        self.ready.emit(self._bridge.fetch_models(self._provider))


class _ShotWorker(QThread):
    done = Signal(str)
    failed = Signal(str)

    def __init__(self, url, parent=None):
        super().__init__(parent)
        self._url = url

    def run(self):
        try:
            from browser_core.screenshot import capture_b64

            self.done.emit(asyncio.run(capture_b64(self._url)))
        except Exception as exc:
            self.failed.emit(str(exc))


class _KeyDialog(QDialog):
    """Provider + API-key entry (masked input) for the /key command.

    Saving goes through ``core.credentials`` so the key lands in the same
    per-user .env LuckyD Code reads — one paste connects both surfaces.
    """

    def __init__(self, parent=None, provider: str = "") -> None:
        super().__init__(parent)
        self.setWindowTitle("Add an API key")
        self.setMinimumWidth(460)
        from core import credentials

        form = QFormLayout(self)
        self.provider_box = QComboBox(self)
        for pid in credentials.key_providers():
            self.provider_box.addItem(f"{credentials.provider_display(pid)} ({pid})", pid)
            if pid == "opencode-go":
                self.provider_box.setItemData(
                    self.provider_box.count() - 1,
                    "Uses the same OPENCODE_API_KEY as OpenCode Zen.",
                    Qt.ItemDataRole.ToolTipRole,
                )
        if provider:
            idx = self.provider_box.findData(provider)
            if idx >= 0:
                self.provider_box.setCurrentIndex(idx)
        self.key_edit = QLineEdit(self)
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit.setPlaceholderText("Paste the key — it is never shown or logged")
        form.addRow("Provider:", self.provider_box)
        form.addRow("API key:", self.key_edit)
        hint = QLabel(
            "Saved to %LOCALAPPDATA%\\LuckyDBrowser\\.env — LuckyD Code and "
            "this browser both read it, so no manual .env editing.",
            self,
        )
        hint.setWordWrap(True)
        form.addRow(hint)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self.key_edit.returnPressed.connect(self.accept)

    def values(self) -> tuple[str, str]:
        """(provider id, key) from the dialog's current state."""
        return str(self.provider_box.currentData() or ""), self.key_edit.text().strip()


class AiSidebar(QDockWidget):
    # Consequential-action approvals requested from worker threads
    # (built-in agent / control backend): payload {"request", "box", "done"}.
    _approval_requested = Signal(object)

    def __init__(self, main_window):
        super().__init__("AI Assistant", main_window)
        self.setObjectName("ai_sidebar")
        self.setAllowedAreas(
            Qt.DockWidgetArea.LeftDockWidgetArea | Qt.DockWidgetArea.RightDockWidgetArea
        )
        # Stable dock width: without an explicit floor the dock takes its
        # width from the contents' sizeHint, which changes as the provider
        # / model combos populate, the agent Stop/Undo buttons appear, and
        # the layout polishes — the main window visibly "stretches" and the
        # page reflows while the assistant is processing. A constant
        # minimum (plus combo minimum-contents lengths below) keeps the
        # dock from auto-growing; the user can still drag it wider.
        self.setMinimumWidth(320)
        self._mw = main_window
        self.bridge = AIBridge()
        self._model_worker = None
        # Adopt the active theme's tokens so bubbles/code match the product.
        self._apply_theme()
        # Restore per-provider model picks from previous sessions before any
        # labels are built with model_for().
        saved = self._mw.settings.get("ai_model_overrides", {}) or {}
        if isinstance(saved, dict):
            for pname, pmodel in saved.items():
                self.bridge.set_model_override(str(pname), str(pmodel))
        self.js_bridge = JsBridge(self._bridge_target_view, self)
        self._approval_requested.connect(self._show_approval_dialog)
        self.harness_bridge = None
        self._chat_worker = None
        self._agent_worker = None
        self._agent_session = None
        # The tab the current agent run is pinned to (None when idle).
        self._agent_view = None
        self._undo_stack = ActionUndoStack()
        self._harness_worker = None
        self._shot_worker = None
        self._shot_prompt = ""
        self._history: list[dict] = []
        self._stream_count = 0
        # Skill picked from a suggestion chip, consumed by the next _start_chat
        # as a system message — the normal chat path, permissions/audit unchanged.
        self._pending_skill: Skill | None = None
        # Bundled skills, loaded once (registry.json is a ~2KB local file).
        self._skills: list[Skill] = list_skills()
        # Chat is a list of blocks (role + payload) re-rendered as bubbles;
        # streaming updates the last assistant block with throttled renders.
        self._blocks: list[dict] = []
        self._render_pending = False

        body = QWidget(self)
        body.setMinimumWidth(320)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(8, 8, 8, 8)

        top = QHBoxLayout()
        self.provider_box = QComboBox(body)
        # Constant minimum-contents width: combo minimumSizeHint otherwise
        # grows with the longest item, which resized the whole dock (and
        # squeezed the page) whenever models finished loading.
        self.provider_box.setMinimumContentsLength(12)
        self.provider_box.addItem("✨ Auto (recommended)", None)
        # Only providers that can serve right now are offered — a dead
        # Cline gateway (no auth / live 402 marker) is not listed at all,
        # so the switcher can never show it as the current pick. (The raw
        # providers() list still registers it for the model-catalog
        # fallback; offering is what changes here.)
        _usable = getattr(self.bridge, "usable_providers", None)
        ordered = list(_usable()) if callable(_usable) else list(self.bridge.providers())
        default = self.bridge.default_provider()
        if default in ordered:
            ordered.remove(default)
            ordered.insert(0, default)
        for name in ordered:
            display = self._provider_label(name)
            label = f"{display} — {self.bridge.model_for(name)}"
            self.provider_box.addItem(label, name)
        # Page context is always included (2026-10-22: the checkbox is
        # gone — capabilities stay, clutter goes).
        top.addWidget(self.provider_box, 1)
        layout.addLayout(top)

        model_row = QHBoxLayout()
        model_row.addWidget(QLabel("Model:", body))
        self.model_box = QComboBox(body)
        self.model_box.setMinimumContentsLength(12)
        self.model_box.setEnabled(False)
        self.model_box.currentTextChanged.connect(self._model_changed)
        model_row.addWidget(self.model_box, 1)
        layout.addLayout(model_row)
        self.provider_box.currentIndexChanged.connect(self._provider_changed)

        self._setup_hint = None
        if not self.bridge.providers():
            warn = QLabel(self._setup_hint_html(), body)
            self._setup_hint = warn
            warn.setTextFormat(Qt.TextFormat.RichText)
            warn.setWordWrap(True)
            # Setup links open as browser tabs — same as chat links.
            warn.linkActivated.connect(lambda href: self._open_link(QUrl(href)))
            layout.addWidget(warn)

        # Assistant actions (2026-10-22, Dylan): NO dropdown-arrow
        # clutter. "Actions" is a plain button opening the quick-actions
        # menu; agent runs start from the Ask/Agent mode toggle beside the
        # input (not a menu item); Stop and Undo are plain contextual
        # buttons that appear only when they apply.
        self._agent_running = False
        actions_menu = QMenu(body)
        for label, tip, slot in (
            ("Summarize", "Summarize this page in 5 bullet points", self._summarize),
            ("📷 Look at page", "Ask about a screenshot of this page", self._visual_qa),
            (
                "📊 Extract",
                "Pull tables, prices, and contact info into Markdown",
                self._extract_data,
            ),
            ("🛡️ Audit", "Security and privacy review of this page", self._security_audit),
            ("📋 Copy chat", "Copy this conversation as Markdown", self._copy_chat),
            (
                "🔑 Add API key…",
                "Paste a provider key (e.g. OpenRouter) — saved to the shared .env",
                lambda: self._key_dialog(),
            ),
        ):
            act = actions_menu.addAction(label)
            if act is not None:
                act.setToolTip(tip)
                act.triggered.connect(slot)
        actions_menu.addSeparator()
        clear_act = actions_menu.addAction("Clear conversation")
        if clear_act is not None:
            clear_act.setToolTip("Clear this conversation")
            clear_act.triggered.connect(self._clear_chat)
        self._actions_menu = actions_menu
        self.actions_btn = QPushButton("Actions", body)
        self.actions_btn.setToolTip("Assistant actions")
        self.actions_btn.clicked.connect(self._show_actions_menu)
        self.stop_btn = QPushButton("⏹ Stop", body)
        self.stop_btn.setToolTip("Stop the running agent task")
        self.stop_btn.clicked.connect(self._stop_agent)
        self.undo_btn = QPushButton("↩ Undo", body)
        self.undo_btn.setToolTip("Undo the last reversible browser action taken by the agent")
        self.undo_btn.clicked.connect(self._undo_agent_step)
        actions_row = QHBoxLayout()
        actions_row.addWidget(self.actions_btn)
        actions_row.addWidget(self.stop_btn)
        actions_row.addWidget(self.undo_btn)
        actions_row.addStretch(1)
        layout.addLayout(actions_row)
        self._sync_agent_actions()

        self.chat = QTextBrowser(body)
        # Links in chat open as browser tabs — never in an external
        # browser. The user never leaves this one window.
        self.chat.setOpenExternalLinks(False)
        self.chat.setOpenLinks(False)
        self.chat.anchorClicked.connect(self._open_link)
        layout.addWidget(self.chat)

        # ── contextual skill chips (appear when the input matches a skill) ──
        self._skill_row = QHBoxLayout()
        self._skill_row.setContentsMargins(0, 2, 0, 2)
        self._skill_hint = QLabel("Skill:", body)
        self._skill_hint.setStyleSheet(f"color: {_tok('muted')}; font-size: 12px;")
        self._skill_row.addWidget(self._skill_hint)
        self._skill_row.addStretch(1)
        self._skill_chip_buttons: list[QPushButton] = []
        self._set_skill_chips_visible(False)
        layout.addLayout(self._skill_row)

        # ONE input bar with an Ask/Agent mode toggle (2026-10-22,
        # Dylan): Enter submits in whichever mode is active — Ask sends a
        # chat question (page context always included); Agent runs the
        # text as an autonomous task. Vision steps are always on for
        # vision-capable models — no checkboxes anywhere in this panel.
        # Status/attribution render INSIDE the transcript (see
        # _set_status/_chat_done) — nothing renders below the input bar.
        self._mode = "ask"
        self._status_block: dict | None = None
        row = QHBoxLayout()
        self.ask_btn = QToolButton(body)
        self.ask_btn.setText("Ask")
        self.ask_btn.setCheckable(True)
        self.ask_btn.setToolTip("Ask mode — Enter asks a question about this page or anything")
        self.ask_btn.clicked.connect(lambda: self._set_mode("ask"))
        self.agent_btn = QToolButton(body)
        self.agent_btn.setText("Agent")
        self.agent_btn.setCheckable(True)
        self.agent_btn.setToolTip(
            "Agent mode — review your task before letting the agent interact with the browser"
        )
        self.agent_btn.clicked.connect(lambda: self._set_mode("agent"))
        row.addWidget(self.ask_btn)
        row.addWidget(self.agent_btn)
        self.input = QLineEdit(body)
        self.input.textChanged.connect(self._update_skill_chips)
        self.input.returnPressed.connect(self._submit)
        self.send_btn = QPushButton("Send", body)
        self.send_btn.setToolTip("Send (Enter)")
        self.send_btn.clicked.connect(self._submit)
        row.addWidget(self.input, 1)
        row.addWidget(self.send_btn)
        layout.addLayout(row)
        self._sync_mode()

        self.setWidget(body)
        self._restore_provider()
        self._greet()
        # Auto mode shows what it will actually use — the LuckyD default,
        # or the fallback when LuckyD is offline (10.8.8 live free rotation).
        if self._selected_provider() is None:
            self._set_status(self._auto_status_note())

    def _auto_status_note(self) -> str:
        """Status line for Auto mode: the default, or the fallback when
        LuckyD (local Ollama) is offline. Never blank — the user should
        always see what Auto will use before sending."""
        note = ""
        with contextlib.suppress(Exception):
            note = str(self.bridge.free_fallback_note() or "")
        if note:
            return note
        default = None
        with contextlib.suppress(Exception):
            default = self.bridge.default_provider()
        if default:
            return f"Auto — {self._provider_label(default)} · {self.bridge.model_for(default)}"
        return "Auto — no free provider available"

    def _apply_theme(self) -> None:
        """Adopt the active theme's tokens and re-render the chat with them."""
        global _P
        _P = dict(_brand_tokens(getattr(self._mw, "settings", None)))
        if hasattr(self, "ask_btn"):
            self._sync_mode()
        if hasattr(self, "_blocks") and self._blocks:
            self._render()

    # ── mode toggle + submit ─────────────────────────────────────────

    def _set_mode(self, mode: str) -> None:
        """Switch the input between Ask and Agent mode (session-scoped)."""
        self._mode = "agent" if mode == "agent" else "ask"
        self._sync_mode()

    def _sync_mode(self) -> None:
        """Render the toggle's selected state + the input's mode hints."""
        agent = getattr(self, "_mode", "ask") == "agent"
        for btn, active in ((self.ask_btn, not agent), (self.agent_btn, agent)):
            btn.setChecked(active)
            btn.setStyleSheet(
                f"background:{_tok('accent')};color:#ffffff;font-weight:700;" if active else ""
            )
        if agent:
            self.send_btn.setText("Review task")
            self.send_btn.setToolTip("Review task before starting (Enter)")
            self.input.setPlaceholderText("")  # blank: long hints overflow the narrow sidebar
            self.input.setToolTip("Agent mode: Enter opens a review before starting the task.")
        else:
            self.send_btn.setText("Ask")
            self.send_btn.setToolTip("Send question (Enter)")
            self.input.setPlaceholderText("")  # blank: long hints overflow the narrow sidebar
            self.input.setToolTip(
                "Ask mode: Enter to ask (the current page is always included "
                "as context). Switch to Agent for an autonomous task."
            )

    def _submit(self) -> None:
        """Enter / Send: dispatch to chat or the agent by the active mode."""
        text = self.input.text().strip()
        if text.startswith("/") and self._handle_slash(text):
            self.input.clear()
            return
        if getattr(self, "_mode", "ask") == "agent":
            self._start_agent()
        else:
            self._send()

    def _show_actions_menu(self) -> None:
        """Open the quick-actions menu from the plain Actions button."""
        self._actions_menu.exec(self.actions_btn.mapToGlobal(self.actions_btn.rect().bottomLeft()))

    # ── transcript status (Bug: status used to hide below the input) ──

    def _set_status(self, text: str) -> None:
        """Show a transient status line INSIDE the transcript.

        One mutable status block lives in the conversation flow (attached
        to the current turn); updates rewrite it in place."""
        if self._status_block is not None and self._status_block in self._blocks:
            self._status_block["text"] = text
        else:
            self._status_block = {"role": "status", "text": text}
            self._blocks.append(self._status_block)
        self._render()

    def _clear_status(self) -> None:
        if self._status_block is not None and self._status_block in self._blocks:
            self._blocks.remove(self._status_block)
        self._status_block = None
        self._render()

    def _last_assistant_block(self) -> dict | None:
        for block in reversed(self._blocks):
            if block.get("role") == "assistant":
                return block
        return None

    def _setup_hint_html(self) -> str:
        """Actionable next step when no AI backend is configured.

        Tells the user exactly what's wrong — local server not running, local
        server up but model-less, or nothing detected at all — with one
        concrete action for each, instead of a dead "not set up"."""
        muted = _tok("muted")
        accent = _tok("accent")
        text_c = _tok("text")
        head = f"<b style='color:{text_c}'>⚠️ No AI backend set up yet.</b><br>"
        try:
            local = self.bridge.local_status()
        except Exception:
            local = {}
        steps = []
        for name, pretty, pull_cmd, start_hint in (
            (
                "ollama",
                "Ollama",
                "ollama pull llama3.2:3b",
                "launch the Ollama app (or run <code>ollama serve</code>)",
            ),
            ("lmstudio", "LM Studio", None, "launch LM Studio and start its local server"),
        ):
            state = local.get(name)
            if state == "not_running":
                steps.append(
                    f"• <b>{pretty} isn't running</b> — {start_hint}, then restart LuckyD."
                )
            elif state == "no_models":
                pull = f" — run <code>{pull_cmd}</code>" if pull_cmd else ""
                if name == "ollama":
                    pull += (
                        f" (<a href='luckyd://ollama-pull' style='color:{accent}'>"
                        "click to pull llama3.2:3b now</a>)"
                    )
                steps.append(
                    f"• <b>{pretty} is up but has no models</b>{pull}, then restart LuckyD."
                )
        if not steps:
            steps.append(
                "• <b>Free, no key needed:</b> install "
                "<a href='https://ollama.com' style='color:" + accent + "'>Ollama</a>, "
                "run <code>ollama pull llama3.2:3b</code>, then restart LuckyD."
            )
            steps.append(
                "• <b>Prefer cloud?</b> Type <code>/key</code> below "
                f"(or <a href='luckyd://add-key' style='color:{accent}'>paste a key now</a>) "
                "— e.g. OpenRouter. It is saved to the shared .env, no manual editing."
            )
        return (
            f"<div style='color:{muted};padding:8px 10px;line-height:1.55'>"
            + head
            + "<br>".join(steps)
            + "</div>"
        )

    def _restore_provider(self) -> None:
        """Re-select the provider the user picked last session."""
        saved = self._mw.settings.get("ai_provider")
        if not saved:
            return
        for i in range(self.provider_box.count()):
            if self.provider_box.itemData(i) == saved:
                self.provider_box.blockSignals(True)
                self.provider_box.setCurrentIndex(i)
                self.provider_box.blockSignals(False)
                self._provider_changed(i)
                break

    # ── rendering ────────────────────────────────────────────────────

    def _greet(self) -> None:
        # Empty means empty (Dylan 2026-10-22): no greeting/onboarding text
        # is seeded into the chat — a fresh or cleared conversation shows a
        # blank output area. (The no-provider setup hint above the chat is a
        # separate widget and stays: it's a genuine setup blocker.)
        self._blocks = []
        self._status_block = None
        self._render()

    def _render_block(self, block: dict) -> str:
        role = block.get("role", "raw")
        text = block.get("text", "")
        if role == "raw":
            return text
        if role == "status":
            # Transient in-transcript status line ("Thinking…", progress).
            return (
                f"<div style='color:{_tok('muted')};font-size:11px;"
                f"margin:2px 0 2px 2px'><i>{html.escape(text)}</i></div>"
            )
        if role == "user":
            return _bubble("user", html.escape(text))
        if role == "assistant":
            content = _md_lite(text)
            meta = str(block.get("meta") or "")
            if meta:
                # Provider attribution rides ON the message, in the flow.
                content += (
                    f"<div style='color:{_tok('muted')};font-size:11px;"
                    f"margin-top:3px'>{html.escape(meta)}</div>"
                )
            return _bubble("assistant", content)
        if role == "error":
            return _bubble("error", html.escape(text))
        return html.escape(text)

    def _render(self) -> None:
        parts = ["<div style='font-size:13px'>"]
        parts.extend(self._render_block(b) for b in self._blocks[-300:])
        parts.append("</div>")
        self.chat.setHtml("".join(parts))
        bar = self.chat.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _schedule_render(self) -> None:
        """Throttle re-renders during token streaming (~12 fps)."""
        if self._render_pending:
            return
        self._render_pending = True
        QTimer.singleShot(80, self._flush_render)

    def _flush_render(self) -> None:
        self._render_pending = False
        self._render()

    def _append(self, html_chunk: str) -> None:
        """Append a raw-HTML block (steps, notes, results)."""
        self._blocks.append({"role": "raw", "text": html_chunk})
        self._render()

    def _user(self, text: str) -> None:
        self._blocks.append({"role": "user", "text": text})
        self._render()

    def _begin_assistant(self) -> None:
        self._blocks.append({"role": "assistant", "text": ""})
        self._stream_count = 0
        self._render()

    def _on_token(self, token: str) -> None:
        self._stream_count += 1
        # Tokens belong to the in-flight assistant block — which may no
        # longer be the last block once a status line sits under it.
        block = self._last_assistant_block()
        if block is None:
            block = {"role": "assistant", "text": ""}
            self._blocks.append(block)
        block["text"] += token
        self._schedule_render()

    def _open_link(self, url) -> None:
        """Chat links open as browser tabs — the user never leaves the app."""
        if getattr(url, "scheme", lambda: "")() == "luckyd":
            host = getattr(url, "host", lambda: "")()
            if host == "ollama-pull":
                self._pull_default_ollama_model()
                return
            if host == "add-key":
                self._key_dialog()
                return
        self._mw.open_in_new_tab(url)

    # ── API keys (10.9.2) ────────────────────────────────────────────

    def _handle_slash(self, text: str) -> bool:
        """Handle a ``/command`` typed into the chat input.

        Returns True when the line was a local command (never sent to the
        model). Unknown ``/`` lines fall through to normal chat.
        """
        body = text.strip()[1:]
        parts = body.split(None, 1)
        command = parts[0].lower() if parts else ""
        args = parts[1].strip() if len(parts) > 1 else ""

        if command in ("key", "keys"):
            if command == "keys" or args.lower() in ("list", "ls"):
                self._list_keys()
                return True
            pair = args.split(None, 1)
            if len(pair) < 2:
                self._key_dialog(pair[0] if pair else "")
                return True
            self._save_key(pair[0], pair[1])
            return True
        if command in ("clear", "new", "reset"):
            self._clear_chat()
            return True
        if command in ("help", "commands"):
            self._set_status(
                "Commands: /key — add an API key · /keys — list saved keys · /clear — new chat"
            )
            return True
        return False

    def _key_dialog(self, provider: str = "") -> None:
        """Open the paste-a-key dialog (Actions menu, /key, or setup hint)."""
        dialog = _KeyDialog(self, provider)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        provider_id, key = dialog.values()
        self._save_key(provider_id, key)

    def _save_key(self, provider: str, key: str) -> None:
        """Persist a key to the shared .env, then make it usable immediately."""
        from core import credentials

        if not key:
            self._set_status("No key entered — nothing saved.")
            return
        result = credentials.set_api_key(provider, key)
        if not result.get("ok"):
            self._set_status(str(result.get("message", "Could not save the key.")))
            return
        label = html.escape(credentials.provider_display(provider))
        message = html.escape(str(result.get("message", "Key saved.")))
        self._append(f"<b>🔑 {label}</b> — {message}")
        self._reload_bridge()

    def _list_keys(self) -> None:
        """Show which providers already have a saved key (masked)."""
        from core import credentials

        rows = credentials.configured()
        if not rows:
            self._set_status("No API keys saved yet. Type /key to add one.")
            return
        lines = ["<b>Saved API keys</b>"]
        for row in rows:
            note = (
                f" <span style='color:{_tok('muted')}'>({html.escape(row['shared_label'])})</span>"
                if row.get("shared_label")
                else ""
            )
            lines.append(
                f"<code>{html.escape(row['provider'])}</code> — {html.escape(row['masked'])}{note}"
            )
        path = html.escape(str(credentials.user_env_path()))
        lines.append(f"<span style='color:{_tok('muted')}'>{path}</span>")
        self._append("<br>".join(lines))

    def _reload_bridge(self) -> None:
        """Rebuild AIBridge so a newly pasted key appears without a restart."""
        saved_models = self._mw.settings.get("ai_model_overrides", {}) or {}
        self.bridge = AIBridge()
        if isinstance(saved_models, dict):
            for pname, pmodel in saved_models.items():
                self.bridge.set_model_override(str(pname), str(pmodel))

        self.provider_box.blockSignals(True)
        current = self.provider_box.currentData()
        self.provider_box.clear()
        self.provider_box.addItem("✨ Auto (recommended)", None)
        usable = getattr(self.bridge, "usable_providers", None)
        ordered = list(usable()) if callable(usable) else list(self.bridge.providers())
        default = self.bridge.default_provider()
        if default in ordered:
            ordered.remove(default)
            ordered.insert(0, default)
        for name in ordered:
            self.provider_box.addItem(
                f"{self._provider_label(name)} — {self.bridge.model_for(name)}", name
            )
        idx = self.provider_box.findData(current)
        if idx >= 0:
            self.provider_box.setCurrentIndex(idx)
        self.provider_box.blockSignals(False)
        if self._setup_hint is not None and self.bridge.providers():
            self._setup_hint.setVisible(False)
        self._set_status(
            self._auto_status_note()
            if self._selected_provider() is None
            else "Key saved — provider is ready."
        )

    def _pull_default_ollama_model(self, model: str = "llama3.2:3b") -> None:
        """Trigger a background `ollama pull` from the setup hint."""
        res = self.bridge.start_ollama_pull(model)
        if res.get("started"):
            self._set_status(f"Pulling {model} via Ollama (PID {res.get('pid')})…")
            self._append(
                f"<i style='color:{_tok('accent')}'>Started <code>{html.escape(res.get('command', ''))}</code> "
                "in the background. Re-select Ollama once the download completes.</i>"
            )
        else:
            err = html.escape(str(res.get("error", "could not start ollama pull")))
            self._set_status(f"Ollama pull failed: {err}")

    def _vision_capable(self) -> bool:
        """Vision steps are always on when the selected model accepts
        images (the old checkbox's auto behavior, minus the checkbox)."""
        provider = self._selected_provider() or self.bridge.default_provider()
        return bool(provider) and self.bridge.supports_vision(provider)

    def _sync_agent_actions(self) -> None:
        """Show the contextual agent buttons only when they apply:
        Stop while a run is live, Undo once the agent has acted."""
        running = bool(getattr(self, "_agent_running", False))
        if hasattr(self, "stop_btn"):
            self.stop_btn.setVisible(running)
        if hasattr(self, "undo_btn"):
            self.undo_btn.setVisible(not running and len(self._undo_stack) > 0)

    # ── chat ─────────────────────────────────────────────────────────

    def _selected_provider(self):
        return self.provider_box.currentData()

    # ── model picker ─────────────────────────────────────────────────

    def _provider_changed(self, _index: int) -> None:
        provider = self._selected_provider()
        # Remember the pick so it survives restarts (set to "" for auto).
        self._mw.settings.set("ai_provider", provider or "")
        self.model_box.clear()
        self.model_box.setEnabled(False)
        if provider is None:
            # Back to Auto: show what Auto will use (default or fallback).
            self._set_status(self._auto_status_note())
            return
        self.model_box.addItem("loading models…")
        self._model_worker = _ModelWorker(self.bridge, provider, self)
        self._model_worker.ready.connect(lambda models, p=provider: self._models_ready(p, models))
        self._model_worker.start()

    def _models_ready(self, provider: str, models: list) -> None:
        if provider != self._selected_provider():
            return
        current = self.bridge.model_for(provider)
        self.model_box.blockSignals(True)
        self.model_box.clear()
        if not models:
            # Empty catalog is a state, not a silent disabled box: say why
            # and what fixes it.
            self.model_box.addItem("No models found", None)
            self.model_box.blockSignals(False)
            self.model_box.setEnabled(False)
            self._set_status(
                f"No models on {self._provider_label(provider)} — "
                "install one, then reselect the provider"
            )
            return
        for model in models:
            self.model_box.addItem(self._model_label(provider, model), model)
        index = self.model_box.findData(current)
        if index >= 0:
            self.model_box.setCurrentIndex(index)
        self.model_box.blockSignals(False)
        self.model_box.setEnabled(True)

    def _provider_label(self, provider: str) -> str:
        """Human-friendly provider name shown in the dropdown."""
        endpoint_label = self.bridge.provider_label(provider)
        if endpoint_label:
            return endpoint_label
        labels = {
            "clinepass": "Cline Pass",
            "cline-usage": "Cline Credits",
            "opencode": "OpenCode Zen",
            "opencode-go": "OpenCode Go",
            "ollama": "Ollama",
            "lmstudio": "LM Studio",
            "google": "Google Gemini",
            "groq": "Groq",
            "zai": "Z.ai",
            "openrouter": "OpenRouter",
            "deepseek": "DeepSeek",
            "openai": "OpenAI",
            "anthropic": "Anthropic",
            "meta": "Meta (Muse)",
            "mistral": "Mistral",
        }
        return labels.get(provider, provider)

    @staticmethod
    def _model_label(provider: str, model: str) -> str:
        """Show the billing group — and the price — right in the picker.

        Paid Cline models carry their $/1M in/out price from the bridge's
        _MODEL_PRICES (2026-11-10: Dylan reversed the 10.7.5 paid-removal —
        paid models are back in the picker WITH their cost visible, so a
        credit-billed pick is never a silent billing surprise)."""
        price = _MODEL_PRICES.get(model)

        def _priced(model: str, price: tuple[float, float] | None, suffix: str) -> str:
            if price is None:
                return f"{model}   · {suffix}"
            return f"{model}   · ${price[0]:g}/${price[1]:g} per 1M"

        if provider == "clinepass":
            if model.startswith("cline-pass/"):
                return _priced(model, price, "flat subscription")
            return _priced(model, price, "credit-billed ⚠")
        if provider == "cline-usage":
            # Free-tier models are billed at $0.00; credit models deduct
            # balance. Single source of truth: the bridge's audited free
            # tier (10.8.3 live-probe audit — the old hardcoded tuple here
            # had drifted to dead ids and a model that was never offered).
            if model in _CLINE_USAGE_FREE_TIER:
                return f"{model}   · free tier"
            return _priced(model, price, "credit-billed")
        return model

    def _model_changed(self, _text: str) -> None:
        provider = self._selected_provider()
        model = self.model_box.currentData()
        if provider is None or not model:
            return
        if model == self.bridge.model_for(provider):
            return
        self.bridge.set_model_override(provider, model)
        saved = self._mw.settings.get("ai_model_overrides", {}) or {}
        if not isinstance(saved, dict):
            saved = {}
        saved[provider] = model
        self._mw.settings.set("ai_model_overrides", saved)
        self._set_status(f"{self._provider_label(provider)} model → {model}")

    def _send(self) -> None:
        text = self.input.text().strip()
        if not text or self._chat_worker is not None:
            return
        self.input.clear()
        if text.lower() in ("/clear", "/new", "/reset"):
            self._clear_chat()
            return
        self._user(text)
        self._history.append({"role": "user", "content": text})
        # Page context is always included (no checkbox anymore).
        view = self._mw.tabs.current_view()
        if view is not None and view.url().scheme() in ("http", "https"):
            view.page().toPlainText(lambda t: self._start_chat(t))
            return
        self._start_chat("")

    def _start_chat(self, page_text: str) -> None:
        messages = [{"role": "system", "content": _SYSTEM}]
        # A skill chip was picked: attach its instructions as a system message.
        # This flows through the identical chat path (same worker, same
        # permissions, same audit) as any other message — no new pipeline.
        skill, self._pending_skill = self._pending_skill, None
        if skill is not None:
            messages.append({"role": "system", "content": skill_system_prompt(skill)})
        if page_text:
            # Local CPU models ingest prompts slowly — send a smaller excerpt.
            provider = self._selected_provider() or self.bridge.default_provider()
            local = provider is not None and self.bridge.is_local(provider)
            budget = 4000 if local else 12000
            messages.append(
                {
                    "role": "system",
                    "content": "Current page content for context:\n" + page_text[:budget],
                }
            )
        messages.extend(self._history[-8:])
        self._begin_assistant()
        self._set_status("Thinking…")
        self._chat_worker = _ChatWorker(self.bridge, messages, self._selected_provider(), self)
        self._chat_worker.token.connect(self._on_token)
        self._chat_worker.finished.connect(self._chat_done)
        self._chat_worker.failed.connect(self._chat_failed)
        self._chat_worker.start()

    def _chat_done(self, text: str, provider: str) -> None:
        if self._stream_count == 0 and text:
            self._on_token(text)
        block = self._last_assistant_block()
        if block is not None:
            block["text"] = text or block["text"]
            # Attribution rides on the completed message itself — the
            # real provider (and model, when known) that answered.
            label = self._provider_label(provider)
            model = ""
            with contextlib.suppress(Exception):
                model = str(self.bridge.model_for(provider) or "")
            block["meta"] = f"Answered by {label}" + (f" · {model}" if model else "")
        self._clear_status()
        self._render()  # final, unthrottled render
        self._history.append({"role": "assistant", "content": text})
        self._chat_worker = None

    def _friendly_chat_error(self, error: str) -> str:
        """Turn a raw provider exception into something the user can act on.

        A bare "Connection refused" reads as a dead end; the mapping below
        names the likely cause and the fix. Anything unrecognized passes
        through untouched so no diagnostic detail is ever hidden."""
        low = error.lower()
        if any(
            k in low
            for k in (
                "connection refused",
                "failed to connect",
                "max retries exceeded",
                "name or service not known",
                "temporary failure in name resolution",
                "nodename nor servname",
            )
        ):
            return (
                "Couldn't reach the AI server — it may have stopped. "
                "If you use Ollama or LM Studio, start it and try again."
            )
        if any(
            k in low
            for k in (
                "401",
                "unauthorized",
                "invalid api key",
                "incorrect api key",
                "invalid_api_key",
                "authentication",
            )
        ):
            return (
                "The AI provider rejected the request — the API key is missing "
                "or wrong. Check the key in the app's .env file, restart, and "
                "try again."
            )
        if "model" in low and any(k in low for k in ("404", "not found", "does not exist")):
            return (
                "That model wasn't found on the AI server. Pick a different "
                "model above — or install it first (e.g. `ollama pull "
                "llama3.2:3b`)."
            )
        return error

    def _chat_failed(self, error: str) -> None:
        # Drop the empty assistant placeholder left by _begin_assistant.
        block = self._last_assistant_block()
        if block is not None and not block.get("text"):
            self._blocks.remove(block)
        self._clear_status()
        self._blocks.append({"role": "error", "text": self._friendly_chat_error(error)})
        self._render()
        self._chat_worker = None

    # ── contextual skill chips ─────────────────────────────────────────

    def _set_skill_chips_visible(self, visible: bool) -> None:
        self._skill_hint.setVisible(visible)
        for btn in self._skill_chip_buttons:
            btn.setVisible(visible)

    def _update_skill_chips(self, text: str) -> None:
        """Show suggestion chips when the input matches a bundled skill."""
        for btn in self._skill_chip_buttons:
            self._skill_row.removeWidget(btn)
            btn.deleteLater()
        self._skill_chip_buttons = []
        if self._chat_worker is not None:
            self._set_skill_chips_visible(False)
            return
        matches = match_skill(text or "", self._skills)
        if not matches:
            self._set_skill_chips_visible(False)
            return
        for skill in matches:
            btn = QPushButton(skill_chip_label(skill), self)
            btn.setToolTip(skill.description or skill.name)
            btn.clicked.connect(lambda _checked=False, s=skill: self._use_skill(s))
            self._skill_row.addWidget(btn)
            self._skill_chip_buttons.append(btn)
        self._set_skill_chips_visible(True)

    def _use_skill(self, skill: Skill) -> None:
        """Chip click → normal chat flow with the skill's context attached."""
        if self._chat_worker is not None:
            self._set_status("Busy — wait for the current response")
            return
        if not self.input.text().strip():
            return
        self._pending_skill = skill
        self._set_skill_chips_visible(False)
        self._send()

    # ── quick actions ────────────────────────────────────────────────

    def _quick(self, prompt: str) -> None:
        """Send a preset prompt about the current page."""
        if self._chat_worker is not None:
            self._set_status("Busy — wait for the current response")
            return
        self._user(prompt)
        self._history.append({"role": "user", "content": prompt})
        view = self._mw.tabs.current_view()
        if view is None or view.url().scheme() not in ("http", "https"):
            # No page context — send the prompt as-is
            self._start_chat("")
            return
        view.page().toPlainText(lambda t: self._start_chat(t))

    def _summarize(self) -> None:
        self._quick("Summarize this page in 5 concise bullet points.")

    def _clear_chat(self) -> None:
        self._history = []
        self._pending_skill = None
        self._set_status("Conversation cleared")
        self._greet()

    def _extract_data(self) -> None:
        self._quick(
            "Extract all structured data from this page (tables, key metrics, pricing, "
            "contact information, lists) into clean Markdown tables and bullet points."
        )

    def _security_audit(self) -> None:
        self._quick(
            "Perform a security & privacy review of this page: identify visible input forms, "
            "auth mechanisms, external resources, tracker hints, and potential phishing or security concerns."
        )

    def _copy_chat(self) -> None:
        lines = []
        for b in self._blocks:
            role = str(b.get("role", "info")).upper()
            text = str(b.get("text", "")).strip()
            if text:
                lines.append(f"### {role}\n{text}\n")
        content = "\n".join(lines)
        if content:
            from PySide6.QtGui import QGuiApplication

            QGuiApplication.clipboard().setText(content)
            self._set_status("Chat copied to clipboard")
        else:
            self._set_status("Nothing to copy yet")

    def ask(self, question: str) -> None:
        """Programmatic question (e.g. omnibox "?…" prefix) — into the chat."""
        self.show()
        self.input.setText(question)
        self._send()

    def ask_about(self, instruction: str, selected_text: str) -> None:
        """Context-menu entry: run an instruction over the selected text."""
        if self._chat_worker is not None:
            self._set_status("Busy — try again in a moment")
            return
        self.show()
        snippet = selected_text[:80] + ("…" if len(selected_text) > 80 else "")
        label = f"{instruction} “{snippet}”"
        self._user(label)
        self._history.append({"role": "user", "content": label})
        messages = [
            {"role": "system", "content": _SYSTEM},
            {
                "role": "system",
                "content": "Selected text from the page:\n" + selected_text[:6000],
            },
        ]
        messages.extend(self._history[-8:])
        self._begin_assistant()
        self._set_status("Thinking…")
        self._chat_worker = _ChatWorker(self.bridge, messages, self._selected_provider(), self)
        self._chat_worker.token.connect(self._on_token)
        self._chat_worker.finished.connect(self._chat_done)
        self._chat_worker.failed.connect(self._chat_failed)
        self._chat_worker.start()

    def _visual_qa(self) -> None:
        """Screenshot the current tab and ask a vision model about it."""
        if self._chat_worker is not None or self._shot_worker is not None:
            return
        view = self._mw.tabs.current_view()
        if view is None or view.url().scheme() not in ("http", "https"):
            self._append("<i>Open a web page first, then try again.</i>")
            return
        self._shot_prompt = self.input.text().strip() or (
            "Describe this page: what is it, what stands out, anything actionable?"
        )
        self.input.clear()
        self._set_status("Capturing screenshot…")
        self._shot_worker = _ShotWorker(view.url().toString(), self)
        self._shot_worker.done.connect(self._shot_ready)
        self._shot_worker.failed.connect(self._shot_failed)
        self._shot_worker.start()

    def _shot_ready(self, b64: str, mime: str = "image/jpeg") -> None:
        self._shot_worker = None
        prompt = self._shot_prompt
        self._user("📷 " + prompt)
        self._set_status("Asking vision model…")
        content = [
            {"type": "text", "text": prompt},
            {
                "type": "image_url",
                "image_url": {"url": f"data:{mime};base64,{b64}"},
            },
        ]
        messages = [{"role": "system", "content": _SYSTEM}]
        messages.extend(self._history[-8:])
        messages.append({"role": "user", "content": content})
        self._begin_assistant()
        self._chat_worker = _ChatWorker(self.bridge, messages, self._selected_provider(), self)
        self._chat_worker.token.connect(self._on_token)
        self._chat_worker.finished.connect(self._chat_done)
        self._chat_worker.failed.connect(self._chat_failed)
        self._chat_worker.start()

    def _shot_failed(self, error: str) -> None:
        self._shot_worker = None
        # Fallback: QWidget.grab() works when WebEngine renders in software.
        view = self._mw.tabs.current_view()
        if view is not None:
            pixmap = view.grab()
            if not pixmap.isNull():
                image = pixmap.toImage()
                if image.width() > 1024:
                    image = image.scaledToWidth(1024, Qt.TransformationMode.SmoothTransformation)
                buffer = QBuffer(self)
                buffer.open(QIODevice.OpenModeFlag.ReadWrite)
                image.save(buffer, "PNG")
                b64 = base64.b64encode(bytes(buffer.data())).decode()
                self._shot_ready(b64, mime="image/png")
                return
        self._append(f"<i>Couldn't take a screenshot — {html.escape(error)}</i>")

    # ── autonomous agent ─────────────────────────────────────────────

    @staticmethod
    def _live_view(tabs, view):
        """view if it is still an open tab, else None.

        A closed tab leaves a dead C++ wrapper that raises on touch, so
        liveness is probed with indexOf before anything reads the view."""
        if view is None:
            return None
        try:
            return view if tabs.indexOf(view) >= 0 else None
        except RuntimeError:
            return None

    def _bridge_target_view(self):
        """The one tab the agent run is allowed to drive.

        PINNED at run start: a mid-run tab switch must never retarget the
        run at the newly visible tab — the agent used to follow the live
        current tab and started scrolling the page / flashing highlight
        badges in whatever tab the user switched to, which is exactly what
        glitched the screen. If the pinned tab is closed mid-run the run
        stops quietly instead of hijacking another tab."""
        current = self._mw.tabs.current_view()
        if not self._agent_running or self._agent_view is None:
            return current
        view = self._live_view(self._mw.tabs, self._agent_view)
        if view is None and self._agent_session is not None:
            self._agent_session.stop()  # pinned tab closed mid-run — end quietly
        return resolve_agent_view(running=True, pinned=view, current=current)

    def _release_agent_tab(self) -> None:
        """Drop the memory-saver hold on the agent's tab once the run ends."""
        view = self._live_view(self._mw.tabs, self._agent_view)
        if view is not None:
            view._ld_agent_busy = False

    def _start_agent(self) -> None:
        """Run the single input's text as an autonomous agent task.

        The full coding agent (harness) is tried first; the built-in tab
        agent is the fallback so a task NEVER dead-ends: if the harness
        worker can't be constructed, or the run ends in a backend
        dead-end (server not running / backend missing — the task was
        never accepted), the same task runs on the built-in agent, which
        needs only the AI provider that already powers chat."""
        task = self.input.text().strip()
        if not task or self._agent_worker is not None or self._harness_worker is not None:
            return
        self.input.clear()
        self._agent_task_text = task
        self._agent_fell_back = False
        # Pin the run to the tab the task was started in — mid-run tab
        # switches must never retarget it (see _bridge_target_view), and
        # the memory saver must not freeze/discard the work tab mid-run.
        self._agent_view = self._mw.tabs.current_view()
        if self._agent_view is not None:
            self._agent_view._ld_agent_busy = True
        try:
            self._start_harness_agent(task)
            return
        except Exception:
            pass
        self._start_builtin_agent(task)

    def _fallback_to_builtin(self, reason: str) -> bool:
        """Take over a harness dead-end with the built-in tab agent.

        Only fires once per user task, and only when the task never ran
        on the backend — so nothing can execute twice."""
        if getattr(self, "_agent_fell_back", False):
            return False
        task = getattr(self, "_agent_task_text", "")
        if not task:
            return False
        self._agent_fell_back = True
        self._harness_worker = None
        self._append(
            f"<i style='color:{_tok('muted')}'>The coding-agent backend "
            f"is unavailable ({html.escape(reason)}) — running the "
            "built-in tab agent instead.</i>"
        )
        self._start_builtin_agent(task)
        return True

    # ── consequential-action approval (Task 2) ────────────────────────
    # The built-in agent and the Control API backend call ask_agent_approval
    # before consequential actions. Callable from any thread: worker-thread
    # callers are marshaled to the GUI thread via _approval_requested and
    # block until the user answers (or the run is stopped / 3 min pass —
    # both deny). GUI-thread callers (control backend inside GuiInvoker)
    # get the dialog inline. Buttons are Allow-once / Deny only: there is
    # intentionally no "always allow" for these actions.

    def ask_agent_approval(self, request: dict) -> bool:
        payload: dict = {"request": request, "box": {}, "done": threading.Event()}
        if QThread.currentThread() is self.thread():
            self._show_approval_dialog(payload)
            return bool(payload["box"].get("approved"))
        self._approval_requested.emit(payload)
        session = self._agent_session
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            if payload["done"].wait(0.25):
                return bool(payload["box"].get("approved"))
            if session is not None and getattr(session, "stop_requested", False):
                return False
        return False

    def _show_approval_dialog(self, payload: dict) -> None:
        request = payload.get("request") or {}
        text = (
            "The agent wants to do a consequential action.\n\n"
            f"Site: {request.get('site') or '(unknown)'}\n"
            f"Action: {request.get('detail') or request.get('kind') or '?'}"
        )
        if request.get("text") and request.get("kind") == "type":
            text += f"\nText: {request['text']}"
        if request.get("reason"):
            text += f"\nAgent's reason: {request['reason']} (from the model — treat with caution)"
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Approve agent action?")
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(text)
        allow_btn = box.addButton("Allow once", QMessageBox.ButtonRole.AcceptRole)
        deny_btn = box.addButton("Deny", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(deny_btn)
        box.exec()
        payload["box"]["approved"] = box.clickedButton() is allow_btn
        payload["done"].set()

    def _show_harness_approval(self, pending: dict) -> None:
        """Answer an exe-side pending approval (Bash/Write/browser tools).

        GUI-thread slot: shows the exact pending action, then resolves it
        on a daemon thread (the bridge call is async HTTP)."""
        summary = str(pending.get("summary") or pending.get("tool") or "?")
        tool = str(pending.get("tool") or "")
        text = (
            "The coding agent (harness) wants approval before running a "
            "consequential action.\n\n"
            f"Tool: {tool}\nAction: {summary}"
        )
        args = pending.get("args")
        if isinstance(args, dict) and args:
            masked = {
                k: (
                    "********"
                    if any(s in k.lower() for s in ("pass", "token", "secret", "key"))
                    else v
                )
                for k, v in args.items()
            }
            text += f"\nArguments: {json.dumps(masked, default=str)[:600]}"
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Approve harness action?")
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(text)
        allow_btn = box.addButton("Allow once", QMessageBox.ButtonRole.AcceptRole)
        deny_btn = box.addButton("Deny", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(deny_btn)
        box.exec()
        approved = box.clickedButton() is allow_btn
        call_id = str(pending.get("call_id") or "")
        if not call_id:
            return
        bridge = self._ensure_harness_bridge()

        def _resolve():
            with contextlib.suppress(Exception):
                asyncio.run(bridge.resolve_approval(call_id, approved, remember="once"))

        threading.Thread(target=_resolve, name="harness-approval-resolve", daemon=True).start()

    def _start_builtin_agent(self, task: str) -> None:
        # The run drives the tab pinned at _start_agent time — even when the
        # user has switched tabs since (the harness fallback can arrive
        # seconds later). No pinned tab (edge): use the visible one.
        view = self._live_view(self._mw.tabs, self._agent_view) or self._mw.tabs.current_view()
        url = view.url().toString() if view else ""

        def _pinned_url() -> str:
            # CDP attach resolves the page target by URL — always the
            # pinned tab's URL, never whatever tab is visible by then.
            target = self._live_view(self._mw.tabs, self._agent_view)
            return target.url().toString() if target is not None else url

        self._append(f"<b style='color:{_tok('accent')}'>Agent task:</b> {html.escape(task)}")
        use_cdp = bool(url) and url.startswith(
            ("http://", "https://", "file://localhost", "file://", "about:")
        )
        session = AgentSession(
            self.bridge,
            self.js_bridge,
            use_cdp=use_cdp,
            get_url=_pinned_url,
            vision=self._vision_capable(),
            undo_stack=self._undo_stack,
            approve_action=self.ask_agent_approval,
        )
        self._agent_session = session
        self._agent_worker = _AgentWorker(
            self._agent_session, task, self._selected_provider(), self
        )
        self._agent_worker.step.connect(self._on_agent_step)
        self._agent_worker.finished.connect(self._agent_done)
        self._agent_running = True
        self._sync_agent_actions()
        self._set_status("Agent running…")
        self._agent_worker.start()

    def _on_agent_step(self, message: str) -> None:
        self._append(f"<span style='color:{_tok('muted')}'>{html.escape(message)}</span>")
        self._sync_agent_actions()

    def _stop_agent(self) -> None:
        if self._harness_worker is not None:
            self._harness_worker.stop()
            self._set_status("Stopping…")
            return
        if self._agent_session is not None:
            self._agent_session.stop()
            self._set_status("Stopping…")

    def _agent_done(self, result: str) -> None:
        self._append(f"<b style='color:{_tok('accent')}'>Done:</b> {html.escape(result)}")
        self._agent_running = False
        self._release_agent_tab()
        self._sync_agent_actions()
        self._clear_status()
        self._agent_worker = None
        self._agent_session = None

    def _undo_agent_step(self) -> None:
        """Revert the most recent reversible browser action recorded in self._undo_stack."""
        entry = self._undo_stack.pop()
        if entry is None:
            self._sync_agent_actions()
            self._set_status("Nothing to undo")
            return
        js = ActionUndoStack.undo_js_for(entry)
        # Undo lands on the pinned agent tab (where the action happened),
        # not on whatever tab the user has switched to since.
        view = self._live_view(self._mw.tabs, self._agent_view) or self._mw.tabs.current_view()
        if js and view is not None:
            view.page().runJavaScript(js)
        summary = str(entry.get("summary") or entry.get("kind") or "action")
        self._append(
            f"<span style='color:{_tok('accent2')}'>↩ Undid: {html.escape(summary)}</span>"
        )
        self._sync_agent_actions()
        self._set_status(f"Undid {summary}")

    # ── harness-mode agent ──────────────────────────────────────────────

    def _ensure_harness_bridge(self):
        """The app-shared harness bridge (one connection for the whole app)."""
        sup = getattr(self._mw._app, "harness", None)
        if sup is not None:
            return sup.bridge
        if self.harness_bridge is None:
            from browser_core.harness_bridge import HarnessBridge

            self.harness_bridge = HarnessBridge()
        return self.harness_bridge

    def _control_api_hint(self) -> str:
        """Instructions letting the harness agent drive THIS live browser.

        The raw bearer token is never embedded in the task prompt (prompts go
        to LLM providers, logs, and saved transcripts). The token is written
        to a user-private file and the prompt only references its path.
        """
        server = getattr(self._mw._app, "control_server", None)
        if server is None or not server.running:
            return ""
        from pathlib import Path

        from browser_core.loopback_auth import build_control_api_hint

        settings = self._mw.settings
        data_dir = None
        settings_path = getattr(settings, "_path", None)
        if settings_path is not None:
            try:
                data_dir = Path(settings_path).parent
            except Exception:
                data_dir = None
        return build_control_api_hint(
            str(server.base_url),
            str(settings.get("browser_api_token", "") or ""),
            data_dir=data_dir,
        )

    def _start_harness_agent(self, task: str) -> None:
        self._append(f"<b style='color:{_tok('accent2')}'>Task:</b> {html.escape(task)}")
        # Every run must end with findings (Dylan 2026-10-22) — ask for
        # them in the task itself; _harness_done also guards empty results.
        full_task = (
            task
            + self._control_api_hint()
            + "\n\nIMPORTANT: when you finish, end your reply with a short "
            "findings summary — the pages/sources you visited and what you "
            "found on each. Never finish without reporting what you found."
        )
        worker = _HarnessWorker(
            self._ensure_harness_bridge(),
            full_task,
            self,
            supervisor=getattr(self._mw._app, "harness", None),
        )
        worker.progress.connect(self._set_status)
        worker.approval_requested.connect(self._show_harness_approval)
        worker.note.connect(
            lambda m: self._append(f"<span style='color:{_tok('muted')}'>{html.escape(m)}</span>")
        )
        worker.finished.connect(self._harness_done)
        worker.failed.connect(self._harness_failed)
        self._harness_worker = worker
        self._agent_running = True
        self._sync_agent_actions()
        self._set_status("Task started…")
        worker.start()

    def _harness_done(self, result: str) -> None:
        # Backend dead-ends arrive as ordinary results ("server isn't
        # responding", "backend not found") — the task never ran, so hand
        # it to the built-in agent instead of reporting a dead end.
        if any(str(result or "").startswith(p) for p in _HARNESS_DEAD_ENDS) and (
            self._fallback_to_builtin("not running")
        ):
            return
        if not str(result or "").strip():
            # A silent ending reads as a hang — say plainly that the run
            # finished without reporting findings (Dylan 2026-10-22).
            result = (
                "The agent finished but didn't report any findings. Try again, or narrow the task."
            )
        self._append(
            f"<b style='color:{_tok('accent2')}'>Done:</b> "
            "<pre style='white-space:pre-wrap;margin:4px 0'>"
            f"{html.escape(result)}</pre>"
        )
        # Surface the harness sub-agent's turn cap as an actionable hint so a
        # "no response after 25 turns" result doesn't look like a dead end.
        if "turn limit" in result.lower() or "no response after" in result.lower():
            self._append(
                "<i style='color:#fbbf24'>The agent hit its turn limit "
                "before finishing. Re-run with a narrower task, or type "
                "“continue” to let it keep going.</i>"
            )
        self._agent_running = False
        self._release_agent_tab()
        self._sync_agent_actions()
        self._clear_status()
        self._harness_worker = None

    def _harness_failed(self, message: str) -> None:
        # A worker-level failure means the task never reached the backend
        # (connect/start/orchestrate raised) — fall back like a dead-end.
        if self._fallback_to_builtin(message):
            return
        self._append(f"<i>That run failed — {html.escape(message)}</i>")
        self._agent_running = False
        self._release_agent_tab()
        self._sync_agent_actions()
        self._clear_status()
        self._harness_worker = None


class _HarnessWorker(QThread):
    """Runs a harness task (exe backend) with live progress + cooperative stop.

    The old implementation emitted None on a str signal, dropped the result,
    and stopped via terminate() — this one cancels the asyncio task cleanly.
    """

    progress = Signal(str)  # one-liner for the status bar
    note = Signal(str)  # chat-worthy progress note
    finished = Signal(str)  # final rendered result
    failed = Signal(str)
    approval_requested = Signal(object)  # exe-side pending approval dict

    def __init__(self, bridge, task: str, parent=None, supervisor=None):
        super().__init__(parent)
        self._bridge = bridge
        self._task_text = task
        self._supervisor = supervisor
        self._seen_approvals: set[str] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task[str] | None = None

    def run(self):
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        task = loop.create_task(self._flow())
        self._task = task
        try:
            result = loop.run_until_complete(task)
        except asyncio.CancelledError:
            self.finished.emit("Stopped.")
            return
        except Exception as exc:
            self.failed.emit(str(exc))
            return
        finally:
            loop.close()
        self.finished.emit(result or "(empty reply — try again)")

    def stop(self):
        if self._loop is not None and self._task is not None and not self._task.done():
            self._loop.call_soon_threadsafe(self._task.cancel)

    async def _flow(self) -> str:
        bridge = self._bridge
        self.progress.emit("Connecting to coding agent…")
        ok = False
        try:
            ok = await bridge.connect(timeout=4.0)
        except Exception:
            ok = False
        if ok and getattr(bridge, "stale", False):
            # A mismatched-version harness answered — don't adopt it; fall
            # through to start(), which replaces it with this build's backend.
            ok = False
        if not ok:
            self.progress.emit("Starting coding-agent backend…")
            try:
                ok = await bridge.start(timeout=25.0)
            except FileNotFoundError as exc:
                return f"Coding-agent backend not found: {exc}"
            except Exception:
                ok = False
        if not ok:
            return (
                f"Coding-agent server isn't responding at {bridge.base} — start it with "
                "`luckyd-code.exe --web` or `python start_platform.py`, then retry."
            )
        tools = []
        with contextlib.suppress(Exception):
            tools = await bridge.list_tools()
        # Keep the app-wide supervisor cache truthful for the status line
        # and the dashboard (this worker used the shared bridge directly).
        if self._supervisor is not None:
            self._supervisor.last["up"] = True
            self._supervisor.last["error"] = None
            self._supervisor.last["tools"] = len(tools) or None
        self.note.emit(f"Harness connected — {len(tools) or '98'} tools available.")
        self.progress.emit("harness: task queued…")
        try:
            task_id = await bridge.start_background(self._task_text)
        except Exception:
            task_id = None
        if task_id:
            return await self._poll(task_id)
        # Fallback: blocking orchestrate pipeline
        self.note.emit("Background tasks unavailable — using orchestrate pipeline…")
        data = await bridge.orchestrate(self._task_text)
        return _render_harness_result(data)

    async def _poll(self, task_id: str) -> str:
        bridge = self._bridge
        polls = 0
        missed = 0  # consecutive status lookups that came back empty/404

        async def _fetch_result() -> str | None:
            """Pull the finished payload straight from /result — used both when
            status says done AND as a last resort when status lookups go quiet."""
            try:
                data = await bridge.background_result(task_id)
            except Exception:
                return None
            if isinstance(data, dict):
                text = str(data.get("result") or data.get("output") or "").strip()
                return text or None
            text = str(data).strip()
            return text or None

        while True:
            await asyncio.sleep(2.0)
            polls += 1
            task: dict = {}
            try:
                info = await bridge.background_status(task_id)
                task = info.get("task", info) if isinstance(info, dict) else {}
            except Exception:
                # The direct /status route can transiently 404 (server busy,
                # mid-write as a task flips running→done, or a registry reload).
                # Recover from the registry list instead of giving up.
                task = {}
            if not isinstance(task, dict):
                task = {}
            if not task.get("status"):
                found = None
                with contextlib.suppress(Exception):
                    found = await bridge.find_background_task(task_id)
                if found:
                    task = found
                else:
                    missed += 1
                    # The registry doesn't have it either — before assuming the
                    # task vanished, ask the result endpoint directly. If the
                    # task already finished, that succeeds and we never warn.
                    direct = await _fetch_result()
                    if direct is not None:
                        return direct
                    # Stay patient: a healthy fast task can sit in this window
                    # for a while. Only declare it lost after ~60s of nothing.
                    if missed >= 30:
                        return (
                            f"Lost track of harness task {task_id} — the backend "
                            "isn't reporting it in status, registry, or result. "
                            "It may still have finished; please retry."
                        )
            else:
                missed = 0
            # Surface exe-side pending approvals in the sidebar (previously
            # invisible here: the task just sat in "running" until the
            # hook's 300s timeout denied it). Each new pending approval is
            # shown once via AiSidebar._show_harness_approval.
            _fetch_pending = getattr(bridge, "pending_approvals", None)
            if _fetch_pending is not None:
                with contextlib.suppress(Exception):
                    for _pend in await _fetch_pending() or []:
                        _cid = str(_pend.get("call_id") or "") if isinstance(_pend, dict) else ""
                        if _cid and _cid not in self._seen_approvals:
                            self._seen_approvals.add(_cid)
                            self.approval_requested.emit(_pend)
                            self.note.emit(
                                f"⏸ Approval needed: {_pend.get('summary') or _pend.get('tool') or '?'}"
                            )
            status = str(task.get("status", "")).lower()
            if status in ("done", "completed", "success"):
                result = await _fetch_result()
                if result is not None:
                    return result
                return str(task.get("result_preview") or "(finished — no result payload)")
            if status in ("failed", "error"):
                return f"Harness task failed: {task.get('error') or 'unknown error'}"
            preview = str(task.get("result_preview") or "").strip()
            elapsed = polls * 2
            self.progress.emit(
                f"harness: {status or 'running'} {elapsed}s"
                + (f" — {preview[:100]}" if preview else "")
            )
            if polls >= 150:  # 5 minutes
                return (
                    f"Timed out waiting for harness task {task_id} (5 min) — "
                    "it may still finish in the background."
                )


def _render_harness_result(data) -> str:
    """Readable text from an orchestrate/parallel response payload."""
    if isinstance(data, dict):
        for key in ("result", "output", "answer", "summary", "final"):
            if data.get(key):
                return str(data[key])
        return json.dumps(data, indent=2, ensure_ascii=False, default=str)[:6000]
    return str(data)
