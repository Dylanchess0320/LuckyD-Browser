"""Night-1 browser-core audit: browser/browser_core/ai_bridge.py.

Provider viability, local-AI status diagnoses, vision heuristics, model
catalogs, routing helpers, and the chat() fallback chain.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
_BROWSER_DIR = _REPO_ROOT / "browser"
if str(_BROWSER_DIR) not in sys.path:
    sys.path.append(str(_BROWSER_DIR))
if str(_REPO_ROOT) not in sys.path:
    sys.path.append(str(_REPO_ROOT))

from browser_core import ai_bridge, cline_session
from browser_core.ai_bridge import AIBridge

from core.cline_credit import record_cline_credit_exhausted


@pytest.fixture()
def hermetic(monkeypatch: pytest.MonkeyPatch):
    """AIBridge with no real env, no localhost probes, no Cline session."""

    def _fake_load_env(**env: str) -> dict[str, str]:
        return dict(env)

    monkeypatch.setattr(ai_bridge, "_load_env", staticmethod(lambda: _fake_load_env()))
    monkeypatch.setattr(AIBridge, "_detect_local", staticmethod(lambda env: {}))
    monkeypatch.setattr(cline_session, "has_session", lambda: False)
    return _fake_load_env


def _bridge_with(env: dict, local: dict | None = None, session: bool = False) -> AIBridge:
    """Build a bridge with a fixed env and fixed local-server detections."""
    orig_load, orig_detect, orig_session, orig_stored = (
        ai_bridge._load_env,
        AIBridge._detect_local,
        cline_session.has_session,
        cline_session.stored_token,
    )
    ai_bridge._load_env = staticmethod(lambda: dict(env))  # type: ignore[assignment]
    AIBridge._detect_local = staticmethod(lambda e: dict(local or {}))  # type: ignore[assignment]
    cline_session.has_session = lambda: session  # type: ignore[assignment]
    # Session on disk, access token expired (the 10.8.8 case: the login
    # exists, so the bridge counts Cline as usable until a 402 says no).
    cline_session.stored_token = lambda: (_ for _ in ()).throw(RuntimeError("expired"))  # type: ignore[assignment]
    try:
        return AIBridge()
    finally:
        ai_bridge._load_env = orig_load  # type: ignore[assignment]
        AIBridge._detect_local = orig_detect  # type: ignore[assignment]
        cline_session.has_session = orig_session  # type: ignore[assignment]
        cline_session.stored_token = orig_stored  # type: ignore[assignment]


# ── provider registration & defaults ─────────────────────────────────


def test_default_provider_prefers_local(hermetic) -> None:
    b = _bridge_with({}, local={"ollama": ("qwen3:4b", "http://x/v1", "", "openai")})
    assert b.default_provider() == "ollama"


def test_default_provider_local_order_is_deterministic(hermetic) -> None:
    """Both locals up → Ollama wins, every process (no set-order flakiness)."""
    local = {
        "ollama": ("qwen3:4b", "http://127.0.0.1:11434/v1", "", "openai"),
        "lmstudio": ("m", "http://127.0.0.1:1234/v1", "", "openai"),
    }
    b = _bridge_with({}, local=local)
    assert b._free_unlimited_providers() == ["ollama", "lmstudio"]
    for _ in range(5):
        assert _bridge_with({}, local=local).default_provider() == "ollama"


def test_default_provider_skips_unusable_cline(hermetic) -> None:
    """clinepass/cline-usage register with an empty token for the catalog
    fallback — default_provider must not pick that dead end."""
    b = _bridge_with({})
    assert "cline-usage" in b.providers()
    assert b.default_provider() is None


# ── usable providers: a dead Cline is never offered (10.8.8) ───────────
# Dylan (2026-11-10, live on his PC): the switcher kept treating LuckyD
# Code as cline-usage after Cline credits hit $0. Registration is not
# usability — cline-usage registers with an empty token so fetch_models()
# can fall back to the curated catalog, but the switcher, the Hub status
# and auto routing must only ever see providers that can serve now.

_LOCAL_LUCKYD = {"ollama": ("luckyd:8b", "http://127.0.0.1:11434/v1", "", "openai")}


def test_usable_providers_excludes_cline_without_auth(hermetic) -> None:
    b = _bridge_with({}, local=_LOCAL_LUCKYD)
    assert "cline-usage" in b.providers()  # raw registration intact (catalog)
    assert "clinepass" in b.providers()
    assert b.usable_providers() == ["ollama"]
    assert b.default_provider() == "ollama"


def test_usable_providers_includes_cline_when_usable(hermetic, tmp_path, monkeypatch) -> None:
    """Session on disk, no live 402 marker: Cline stays selectable."""
    # Pin the marker file to a fresh path: a real ~/.luckyd marker on the
    # dev machine must never flip this control case.
    monkeypatch.setenv("LUCKYD_CLINE_CREDIT_STATE", str(tmp_path / "state.json"))
    b = _bridge_with({}, local=_LOCAL_LUCKYD, session=True)
    assert "cline-usage" in b.usable_providers()
    assert "clinepass" in b.usable_providers()
    # 10.8.8: the default is Dylan's own model — local Ollama beats Cline
    # now (Cline is last in the free rotation, credits ending).
    assert b.default_provider() == "ollama"


def test_usable_providers_excludes_cline_with_live_marker(hermetic, tmp_path, monkeypatch) -> None:
    """Session on disk + a live 402 marker: Cline is unusable even though
    the login exists — the luckyd model (Ollama) is the default."""
    monkeypatch.setenv("LUCKYD_CLINE_CREDIT_STATE", str(tmp_path / "state.json"))
    record_cline_credit_exhausted("HTTP 402 from api.cline.bot (test)")
    b = _bridge_with({}, local=_LOCAL_LUCKYD, session=True)
    assert b.providers() == ["ollama", "clinepass", "cline-usage"]
    assert b.usable_providers() == ["ollama"]
    assert b.default_provider() == "ollama"
    assert b._is_viable_provider("cline-usage") is False
    assert b._is_viable_provider("clinepass") is False
    assert b._is_viable_provider("ollama") is True


def test_is_viable_provider_allows_usable_cline(hermetic, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("LUCKYD_CLINE_CREDIT_STATE", str(tmp_path / "state.json"))
    b = _bridge_with({}, session=True)
    assert b._is_viable_provider("cline-usage") is True
    assert b._is_viable_provider("clinepass") is True
    assert b._is_viable_provider("nope") is False


def test_default_provider_never_picks_paid_keyed_clouds(hermetic) -> None:
    """10.8.8: paid models are NEVER auto-picked as default — with only
    paid keys configured, Auto has no default (explicit pick only)."""
    b = _bridge_with({"DEEPSEEK_API_KEY": "k", "OPENAI_API_KEY": "k2"})
    assert b.default_provider() is None


def test_provider_env_overrides(hermetic) -> None:
    b = _bridge_with(
        {
            "DEEPSEEK_API_KEY": "k",
            "DEEPSEEK_MODEL": "deepseek-pro",
            "DEEPSEEK_BASE_URL": "https://x/v1",
        }
    )
    assert b.model_for("deepseek") == "deepseek-pro"
    info = b._configs["deepseek"]
    assert info[1] == "https://x/v1"


def test_opencode_registers_when_keyed_restored_2026_09_21(hermetic) -> None:
    """OpenCode Zen restored to the mesh 2026-09-21 — keyed registration only.

    The $0 keyless tier died 2026-09, so no key means no registration;
    OPENCODE_API_KEY registers the Zen gateway (endpoint-labelled).
    """
    assert "opencode" not in _bridge_with({}).providers()
    b = _bridge_with({"OPENCODE_API_KEY": "zk"})
    assert "opencode" in b.providers()
    assert b.is_opencode_zen("opencode")
    assert b.provider_label("opencode") == "OpenCode Zen"
    # Cline gateways still register alongside, labelled "Cline".
    assert b.is_cline_gateway("clinepass")
    assert b.is_cline_gateway("cline-usage")
    assert b.provider_label("clinepass") == "Cline"
    assert b.provider_label("openai") is None


def test_is_viable_provider(hermetic) -> None:
    b = _bridge_with(
        {"OPENAI_API_KEY": "k"},
        local={"ollama": ("m", "http://x/v1", "", "openai")},
    )
    assert b._is_viable_provider("ollama")
    assert b._is_viable_provider("openai")
    assert not b._is_viable_provider("cline-usage")  # empty token
    assert not b._is_viable_provider("nope")


def test_is_local_excludes_session_placeholder(hermetic) -> None:
    """A session-backed clinepass with an empty placeholder token is not 'local'."""
    b = _bridge_with({})
    assert not b.is_local("clinepass")
    b2 = _bridge_with({}, local={"ollama": ("m", "http://x/v1", "", "openai")})
    assert b2.is_local("ollama")


def test_auto_free_order_honors_rotation_gemini_slot(
    hermetic, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rotation names the Gemini free tier "gemini"; the bridge
    registers the same route as "google" (_PROVIDER_SPECS).

    Without the alias the pairs filter skipped the ("gemini", …) entry:
    "google" re-entered the order dead last via the registration-order
    tail, so Auto mode picked groq — or even cline-usage, the rotation's
    explicitly demoted LAST pick — ahead of the user's Gemini free
    tier, inverting the documented free-rotation priority.
    """
    from core.free_rotation import FREE_MODEL_PRIORITY

    # Pin the rotation to its static pairs: the provider NAMES in that
    # list are the contract under test, independent of the dev machine's
    # live-detection cache. A fresh marker path keeps a real ~/.luckyd
    # 402 marker from flipping Cline viability.
    monkeypatch.setattr(ai_bridge, "_effective_free_priority", lambda: list(FREE_MODEL_PRIORITY))
    monkeypatch.setenv("LUCKYD_CLINE_CREDIT_STATE", str(tmp_path / "state.json"))
    b = _bridge_with({"GOOGLE_API_KEY": "k", "GROQ_API_KEY": "k2"}, session=True)
    assert b._is_viable_provider("google")
    assert b._is_viable_provider("cline-usage")
    # Rotation order among the viable: gemini(→google) → groq → cline-usage LAST.
    assert b._auto_free_order() == ["google", "groq", "cline-usage"]
    assert b.default_provider() == "google"


# ── vision heuristics ────────────────────────────────────────────────


def test_supports_vision(hermetic) -> None:
    b = _bridge_with({"GOOGLE_API_KEY": "k", "DEEPSEEK_API_KEY": "k"})
    assert b.supports_vision("google")  # gemini-2.0-flash
    assert not b.supports_vision("deepseek")  # deepseek-v4-flash
    assert not b.supports_vision("missing")
    b.set_model_override("deepseek", "gpt-4o-mini")
    assert b.supports_vision("deepseek")
    # Text-only variant vetoed even though the family hint matches.
    b2 = _bridge_with({})
    b2._configs["tiny"] = ("gemma3:1b", "http://x/v1", "", "openai")
    assert not b2.supports_vision("tiny")


def test_set_model_override(hermetic) -> None:
    b = _bridge_with({"OPENAI_API_KEY": "k"})
    before = b.model_for("openai")
    b.set_model_override("openai", "gpt-4o-mini")
    assert b.model_for("openai") == "gpt-4o-mini"
    b.set_model_override("openai", "   ")  # blank ignored
    assert b.model_for("openai") == "gpt-4o-mini"
    b.set_model_override("missing", "x")  # unknown provider ignored
    assert b.model_for("openai") == "gpt-4o-mini"
    assert before == "gpt-6-sol"


# ── local status diagnoses ───────────────────────────────────────────


class _FakeResp:
    def __init__(self, payload=None, exc: Exception | None = None):
        self._payload = payload
        self._exc = exc

    def raise_for_status(self):
        if self._exc:
            raise self._exc

    def json(self):
        return self._payload


def test_detect_local_status_ok(monkeypatch) -> None:
    monkeypatch.setattr(
        ai_bridge.httpx,
        "get",
        lambda *a, **k: _FakeResp({"data": [{"id": "qwen3:4b"}, {"id": "nomic-embed-text"}]}),
    )
    found = AIBridge._detect_local({"OLLAMA_MODEL": "qwen3:4b"})
    assert found["ollama"][0] == "qwen3:4b"  # env pick honored
    assert AIBridge._local_status["ollama"] == "ok"


def test_detect_local_status_not_running(monkeypatch) -> None:
    monkeypatch.setattr(
        ai_bridge.httpx, "get", lambda *a, **k: (_ for _ in ()).throw(ConnectionError("down"))
    )
    found = AIBridge._detect_local({})
    assert found == {}
    assert AIBridge._local_status["ollama"] == "not_running"


def test_detect_local_status_no_models(monkeypatch) -> None:
    monkeypatch.setattr(ai_bridge.httpx, "get", lambda *a, **k: _FakeResp({"data": []}))
    assert AIBridge._detect_local({}) == {}
    assert AIBridge._local_status["ollama"] == "no_models"


def test_detect_local_model_preference(monkeypatch) -> None:
    monkeypatch.setattr(
        ai_bridge.httpx,
        "get",
        lambda *a, **k: _FakeResp({"data": [{"id": "mistral:7b"}, {"id": "qwen3:8b"}]}),
    )
    found = AIBridge._detect_local({})
    # "qwen3" ranks above "mistral" in _LOCAL_MODEL_PREF
    assert found["ollama"][0] == "qwen3:8b"


def test_detect_local_bypasses_proxy(monkeypatch) -> None:
    """The localhost probe must use trust_env=False (the proxy ghost)."""
    seen: dict = {}

    def _get(url, **kwargs):
        seen.update(kwargs)
        return _FakeResp({"data": [{"id": "qwen3:4b"}]})

    monkeypatch.setattr(ai_bridge.httpx, "get", _get)
    AIBridge._detect_local({})
    assert seen.get("trust_env") is False


def test_local_status_snapshot(hermetic) -> None:
    b = _bridge_with({})
    assert b.local_status() == dict(AIBridge._local_status)


# ── model catalogs ───────────────────────────────────────────────────


def _raise_httpx(*a, **k):
    raise RuntimeError("offline")


def test_fetch_models_clinepass_curated_fallback(monkeypatch, hermetic) -> None:
    monkeypatch.setattr(ai_bridge.httpx, "get", _raise_httpx)
    b = _bridge_with({})
    models = b.fetch_models("clinepass")
    assert "cline-pass/kimi-k3" in models
    # Fallback is the full gateway catalog, top-sorted: Cline top models lead.
    assert set(models) == set(ai_bridge._CLINE_GATEWAY_CATALOG)
    lead = [m for m in ai_bridge._CLINE_GATEWAY_TOP_MODELS if m in ai_bridge._CLINE_GATEWAY_CATALOG]
    assert models[: len(lead)] == lead


def test_fetch_models_cline_usage_catalog(monkeypatch, hermetic) -> None:
    monkeypatch.setattr(ai_bridge.httpx, "get", _raise_httpx)
    b = _bridge_with({})
    models = b.fetch_models("cline-usage")
    assert "minimax/minimax-m2.5" in models
    # 10.8.3 audit: the gateway-dead ids are out of the fallback catalog.
    for dead in (
        "deepseek/deepseek-chat",
        "meta-llama/llama-3.2-3b-instruct",
        "qwen/qwen3-8b",
        "kwaipilot/kat-coder-pro",
    ):
        assert dead not in models


def test_fetch_models_openrouter_free_first(monkeypatch, hermetic) -> None:
    monkeypatch.setattr(ai_bridge.httpx, "get", _raise_httpx)
    b = _bridge_with({"OPENROUTER_API_KEY": "k"})
    models = b.fetch_models("openrouter")
    assert models[0] == "openrouter/free"


def test_fetch_models_live_filters_embeds_and_caches(monkeypatch, hermetic) -> None:
    calls = []

    def _get(url, **kwargs):
        calls.append(url)
        return _FakeResp({"data": [{"id": "qwen3:4b"}, {"id": "nomic-embed-text"}]})

    monkeypatch.setattr(ai_bridge.httpx, "get", _get)
    b = _bridge_with({}, local={"ollama": ("qwen3:4b", "http://x/v1", "", "openai")})
    models = b.fetch_models("ollama")
    assert models == ["qwen3:4b"]
    assert b.fetch_models("ollama") == ["qwen3:4b"]
    assert len(calls) == 1  # cached


def test_fetch_models_unknown_provider(hermetic) -> None:
    assert _bridge_with({}).fetch_models("nope") == []


# ── routing helpers ──────────────────────────────────────────────────


def test_routing_text_picks_latest_user(hermetic) -> None:
    msgs = [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "reply"},
        {"role": "user", "content": [{"type": "text", "text": "second"}]},
    ]
    assert AIBridge._routing_text(msgs) == "second"
    assert AIBridge._routing_text([]) == ""
    assert AIBridge._routing_text([{"role": "user", "content": [{"type": "image_url"}]}]) == ""


def test_routing_context_size(hermetic) -> None:
    msgs = [{"role": "user", "content": "x" * 400}]
    assert AIBridge._routing_context_size(msgs) == 100
    assert AIBridge._routing_context_size(None) == 0


# ── message bodies & delta extraction ────────────────────────────────


def test_body_gemini_multimodal(hermetic) -> None:
    msgs = [
        {"role": "system", "content": "sys"},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "hi"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}},
            ],
        },
    ]
    body = AIBridge._body_gemini(msgs)
    assert body["systemInstruction"]["parts"][0]["text"] == "sys"
    parts = body["contents"][0]["parts"]
    assert parts[0] == {"text": "hi"}
    assert parts[1] == {"inlineData": {"mimeType": "image/png", "data": "QUJD"}}
    assert body["contents"][0]["role"] == "user"


def test_body_anthropic_tool_role_maps_to_assistant(hermetic) -> None:
    # NOTE: _body_anthropic folds "tool" into "assistant" while _body_gemini
    # folds it into "user" — inconsistent; flagged in the night-1 report for
    # review rather than changed blind (live Anthropic payload shape).
    body = AIBridge._body_anthropic(
        [{"role": "tool", "content": "out"}, {"role": "assistant", "content": "ack"}]
    )
    assert [m["role"] for m in body["messages"]] == ["assistant", "assistant"]
    assert body["max_tokens"] == 4096


def test_body_openai_preserves_roles(hermetic) -> None:
    body = AIBridge._body_openai([{"role": "system", "content": "s"}])
    assert body["messages"][0]["role"] == "system"
    assert body["stream"] is True


def test_extract_delta_kinds(hermetic) -> None:
    assert (
        AIBridge._extract_delta(
            {"candidates": [{"content": {"parts": [{"text": "ab"}]}}]}, "gemini"
        )
        == "ab"
    )
    assert AIBridge._extract_delta({"delta": {"text": "cd"}}, "anthropic") == "cd"
    assert AIBridge._extract_delta({"choices": [{"delta": {"content": "ef"}}]}, "openai") == "ef"
    assert AIBridge._extract_delta({"choices": []}, "openai") == ""
    assert AIBridge._extract_delta({}, "openai") == ""


# ── chat() fallback chain ────────────────────────────────────────────


def _mk_auto_bridge(**env) -> AIBridge:
    return _bridge_with(
        env,
        local={"ollama": ("qwen3:4b", "http://127.0.0.1:11434/v1", "", "openai")},
    )


def test_chat_auto_reports_fast_path_error_not_configured(hermetic, monkeypatch) -> None:
    """Ollama down in the fast path used to be misreported as 'no AI
    providers configured'; the real error must survive."""
    b = _mk_auto_bridge()

    async def _boom(name, info, messages, on_token):
        raise RuntimeError("ollama connection refused")

    monkeypatch.setattr(b, "_call", _boom)
    # clinepass/cline-usage register with empty tokens → skipped in auto mode,
    # so only ollama is tried; nothing else configured.
    with pytest.raises(RuntimeError, match="all free providers failed"):
        asyncio.run(b.chat([{"role": "user", "content": "hi"}]))
    with pytest.raises(RuntimeError) as excinfo:
        asyncio.run(b.chat([{"role": "user", "content": "hi"}]))
    assert "connection refused" in str(excinfo.value)


def test_chat_auto_honest_when_nothing_configured(hermetic) -> None:
    b = _bridge_with({})
    with pytest.raises(RuntimeError, match="no free AI provider available"):
        asyncio.run(b.chat([{"role": "user", "content": "hi"}]))


def test_chat_auto_falls_back_across_chain(hermetic, monkeypatch) -> None:
    """Auto mode: first free provider fails → next free leg is tried.
    10.8.8: the chain is free-only — OpenRouter fails, Gemini answers;
    paid providers are never in the chain."""
    b = _bridge_with({"OPENROUTER_API_KEY": "k", "GOOGLE_API_KEY": "k2"})
    seen = []

    async def _call(name, info, messages, on_token):
        seen.append(name)
        if name == "openrouter":
            raise RuntimeError("openrouter down")
        return "ok-text"

    monkeypatch.setattr(b, "_call", _call)
    text, name = asyncio.run(b.chat([{"role": "user", "content": "hi"}]))
    assert (text, name) == ("ok-text", "google")
    assert seen == ["openrouter", "google"]


def test_chat_explicit_provider_failure_surfaces(hermetic, monkeypatch) -> None:
    b = _bridge_with({"DEEPSEEK_API_KEY": "k"})

    async def _boom(name, info, messages, on_token):
        raise RuntimeError("deepseek down")

    monkeypatch.setattr(b, "_call", _boom)
    with pytest.raises(RuntimeError, match="provider deepseek failed — last error: deepseek down"):
        asyncio.run(b.chat([{"role": "user", "content": "hi"}], provider="deepseek"))


def test_chat_auto_string_sentinel(hermetic, monkeypatch) -> None:
    """The UI's "auto" provider string must behave as auto mode."""
    b = _mk_auto_bridge()
    calls = []

    async def _call(name, info, messages, on_token):
        calls.append(name)
        return "auto-ok"

    monkeypatch.setattr(b, "_call", _call)
    text, name = asyncio.run(b.chat([{"role": "user", "content": "hi"}], provider="auto"))
    assert (text, name) == ("auto-ok", "ollama")
    assert calls == ["ollama"]


def test_chat_cline_explicit_rotates_models(hermetic, monkeypatch) -> None:
    """Explicit Cline provider: per-model rotation on failure, config updated."""
    b = _bridge_with({"CLINEPASS_API_KEY": "zk"})
    tried = []

    async def _call(name, info, messages, on_token):
        tried.append(info[0])
        if info[0] == "minimax/minimax-m2.5":
            raise RuntimeError("404 model not found")
        return "cline-ok"

    monkeypatch.setattr(b, "_call", _call)
    text, name = asyncio.run(b.chat([{"role": "user", "content": "hi"}], provider="cline-usage"))
    assert text == "cline-ok" and name == "cline-usage"
    assert tried[0] == "minimax/minimax-m2.5"
    assert len(tried) >= 2
    assert b.model_for("cline-usage") == tried[-1]
