"""OpenCode Go provider wiring.

OpenCode Go is the $10/mo subscription gateway at
``https://opencode.ai/inference/go/openai/v1``. It shares
``OPENCODE_API_KEY`` with Zen but is a separate provider entry, catalog, and
endpoint, and it requires a stable ``x-opencode-session`` header plus a real
User-Agent. These tests pin the registration, config resolution, headers, and
the browser bridge's Zen/Go separation. No network.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
_BROWSER_DIR = _REPO_ROOT / "browser"
for _path in (_REPO_ROOT, _BROWSER_DIR):
    if str(_path) not in sys.path:
        sys.path.append(str(_path))

from browser_core import ai_bridge
from browser_core.ai_bridge import AIBridge

from core.llm_client import LLMClient
from core.providers import (
    PROVIDER_DEFAULTS,
    PROVIDER_NAMES,
    PROVIDER_ORDER,
    VALID_PROVIDERS,
    build_llm_config,
    detect_api_format,
    detect_provider,
    provider_id_for_base_url,
    provider_key_from_label,
)
from llm import LLMClient as LLMFactory
from llm import LLMConfig
from llm.openai_client import OpenAIClient

_GO_BASE = "https://opencode.ai/inference/go/openai/v1"
_ZEN_BASE = "https://opencode.ai/zen/v1"


@pytest.fixture()
def clean_env(monkeypatch: pytest.MonkeyPatch):
    for var in (
        "CODING_AGENT_PROVIDER",
        "OPENCODE_API_KEY",
        "OPENCODE_MODEL",
        "OPENCODE_BASE_URL",
        "OPENCODE_GO_MODEL",
        "OPENCODE_GO_BASE_URL",
        "CODING_AGENT_API_KEY",
        "DRS_PROVIDER",
        "DRS_OPENCODE_MODEL",
        "DRS_OPENCODE_GO_MODEL",
        "DRS_MODEL_PLANNER",
        "DRS_MODEL_WORKER",
        "DRS_MODEL_SYNTHESIZER",
        "DRS_MODEL_CRITIC",
    ):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture()
def bridge(monkeypatch: pytest.MonkeyPatch):
    """Hermetic AIBridge with a shared OpenCode key and no local servers."""
    monkeypatch.setattr(ai_bridge, "_load_env", lambda: {"OPENCODE_API_KEY": "oc-key"})
    monkeypatch.setattr(AIBridge, "_detect_local", staticmethod(lambda env: {}))
    monkeypatch.setattr(ai_bridge.cline_session, "has_session", lambda: False)
    monkeypatch.setattr(ai_bridge, "_route_task", None)
    monkeypatch.setattr(ai_bridge, "_ensure_fresh_detection", None)
    return AIBridge()


# ── core provider registry ───────────────────────────────────────────


def test_go_is_a_first_class_provider() -> None:
    assert "opencode-go" in VALID_PROVIDERS
    assert PROVIDER_NAMES["opencode-go"] == "OpenCode Go"
    defaults = PROVIDER_DEFAULTS["opencode-go"]
    assert defaults["env_key"] == "OPENCODE_API_KEY"
    assert defaults["default_base"] == _GO_BASE
    assert defaults["default_model"] == "deepseek-v4.1-flash"
    assert detect_api_format("opencode-go") == "openai"
    assert "opencode-go" in PROVIDER_ORDER
    assert provider_key_from_label("OpenCode Go (subscription)") == "opencode-go"


def test_go_base_url_reverse_lookup_is_not_zen() -> None:
    assert provider_id_for_base_url(_GO_BASE) == "opencode-go"
    assert provider_id_for_base_url(_ZEN_BASE) == "opencode"


def test_build_llm_config_uses_go_endpoint(clean_env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_API_KEY", "go-key")
    cfg = build_llm_config("opencode-go")
    assert cfg.provider == "opencode-go"
    assert cfg.base_url == _GO_BASE
    assert cfg.model == "deepseek-v4.1-flash"
    assert cfg.api_key == "go-key"


def test_explicit_provider_detection(clean_env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CODING_AGENT_PROVIDER", "opencode-go")
    assert detect_provider() == "opencode-go"


def test_llm_config_from_env_explicit_go(clean_env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CODING_AGENT_PROVIDER", "opencode-go")
    monkeypatch.setenv("OPENCODE_API_KEY", "go-key")
    monkeypatch.setenv("OPENCODE_GO_MODEL", "kimi-k3")
    cfg = LLMConfig.from_env()
    assert cfg.provider == "opencode-go"
    assert cfg.base_url == _GO_BASE
    assert cfg.model == "kimi-k3"
    assert cfg.api_key == "go-key"


def test_llm_factory_routes_go_to_openai_client() -> None:
    cfg = LLMConfig(
        api_key="k",
        base_url=_GO_BASE,
        model="deepseek-v4.1-flash",
        provider="opencode-go",
    )
    assert isinstance(LLMFactory.create(cfg), OpenAIClient)


# ── Go request headers ───────────────────────────────────────────────


def test_go_headers_are_stable_and_identify_the_client() -> None:
    client = LLMClient(
        api_key="go-key",
        base_url=_GO_BASE,
        model="deepseek-v4.1-flash",
        provider="opencode-go",
    )
    headers = client._request_headers()
    assert headers["Authorization"] == "Bearer go-key"
    assert headers["Content-Type"] == "application/json"
    assert headers["User-Agent"].startswith("LuckyD-Code/")
    session_id = headers["x-opencode-session"]
    assert len(session_id) == 32
    # Stable per client/conversation, not regenerated per request.
    assert client._request_headers()["x-opencode-session"] == session_id


def test_go_is_detected_from_base_url_alone() -> None:
    client = LLMClient(api_key="k", base_url=_GO_BASE, model="m")
    assert client._is_opencode_go()
    assert "x-opencode-session" in client._request_headers()


def test_zen_headers_do_not_carry_go_session() -> None:
    client = LLMClient(
        api_key="zen-key",
        base_url=_ZEN_BASE,
        model="gemini-3.5-flash-lite",
        provider="opencode",
    )
    headers = client._request_headers()
    assert "x-opencode-session" not in headers
    assert "User-Agent" not in headers


# ── browser bridge ───────────────────────────────────────────────────


def test_bridge_registers_go_separately_from_zen(bridge: AIBridge) -> None:
    assert set(bridge.providers()) >= {"opencode", "opencode-go"}
    assert bridge.is_opencode_go("opencode-go") is True
    # The old is_opencode_zen() matched any opencode.ai URL.
    assert bridge.is_opencode_zen("opencode-go") is False
    assert bridge.is_opencode_zen("opencode") is True
    assert bridge.provider_label("opencode-go") == "OpenCode Go"
    assert bridge.provider_label("opencode") == "OpenCode Zen"
    go = bridge.provider_config("opencode-go")
    assert go is not None
    assert go["base_url"] == _GO_BASE
    assert go["model"] == "deepseek-v4.1-flash"
    assert go["api_key"] == "oc-key"


def test_bridge_go_catalog_fallback(bridge: AIBridge, monkeypatch: pytest.MonkeyPatch) -> None:
    def _offline(*args, **kwargs):
        raise OSError("offline")

    monkeypatch.setattr(ai_bridge.httpx, "get", _offline)
    models = bridge.fetch_models("opencode-go")
    assert models == ai_bridge._OPENCODE_GO_CATALOG
    assert models[0] == "deepseek-v4.1-flash"
    # Zen's fallback must stay Zen's catalog.
    zen_models = bridge.fetch_models("opencode")
    assert "glm-5.4" not in zen_models


def test_bridge_go_sync_call_sends_session_header(
    bridge: AIBridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: dict = {}

    class _Resp:
        status_code = 200
        text = ""

        def json(self):
            return {"choices": [{"message": {"content": "ok"}}]}

    class _Client:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, json=None, headers=None):
            captured["url"] = url
            captured["headers"] = headers
            captured["json"] = json
            return _Resp()

    monkeypatch.setattr(ai_bridge.httpx, "Client", _Client)
    text = bridge.call_sync([{"role": "user", "content": "hi"}], provider="opencode-go")
    assert text == "ok"
    assert captured["url"] == f"{_GO_BASE}/chat/completions"
    assert captured["headers"]["Authorization"] == "Bearer oc-key"
    assert captured["headers"]["User-Agent"] == "LuckyDBrowser/11.0"
    assert captured["headers"]["x-opencode-session"] == bridge._opencode_session_id
    assert captured["json"]["model"] == "deepseek-v4.1-flash"


# ── deep research swarm ────────────────────────────────────────────────


def test_deep_research_router_pins_go_backend() -> None:
    from features.deep_research.models.openai_compat import OpenAICompatProvider
    from features.deep_research.models.router import get_llm

    llm = get_llm(provider="opencode-go")
    assert isinstance(llm, OpenAICompatProvider)
    assert llm.provider_name == "opencode-go"


def test_deep_research_go_backend_defaults(clean_env, monkeypatch: pytest.MonkeyPatch) -> None:
    from features.deep_research.models import openai_compat

    spec = openai_compat._BACKEND_DEFAULTS["opencode-go"]
    assert spec["base_url"] == _GO_BASE
    assert spec["key_env"] == "OPENCODE_API_KEY"
    assert spec["model_env"] == "DRS_OPENCODE_GO_MODEL"
    assert spec["base_env"] == "OPENCODE_GO_BASE_URL"
    assert spec["pool"][0] == "deepseek-v4.1-flash"

    monkeypatch.setenv("OPENCODE_API_KEY", "go-key")
    provider = openai_compat.OpenAICompatProvider(backend="opencode-go")
    cfg = provider._cfg()
    assert cfg["base_url"] == _GO_BASE
    assert cfg["api_key"] == "go-key"
    assert provider.model_name == "deepseek-v4.1-flash"
    # The standard LuckyD override var (not a hyphenated DRS_* name) moves
    # the backend, e.g. to a Go mirror.
    monkeypatch.setenv("OPENCODE_GO_BASE_URL", "https://go-mirror.example/v1")
    provider2 = openai_compat.OpenAICompatProvider(backend="opencode-go")
    assert provider2._cfg()["base_url"] == "https://go-mirror.example/v1"


def test_deep_research_go_chat_sends_session_header(
    clean_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from features.deep_research.models import openai_compat

    monkeypatch.setenv("OPENCODE_API_KEY", "go-key")

    captured: dict = {}

    class _Resp:
        status_code = 200
        text = ""

        def json(self):
            return {"choices": [{"message": {"content": "ok"}}]}

    def _fake_post(url, headers, payload):
        captured["url"] = url
        captured["headers"] = headers
        captured["payload"] = payload
        return _Resp()

    provider = openai_compat.OpenAICompatProvider(backend="opencode-go")
    monkeypatch.setattr(provider, "_post", _fake_post)
    assert provider.text("planner", "sys", "hi") == "ok"
    assert captured["url"] == f"{_GO_BASE}/chat/completions"
    assert captured["headers"]["Authorization"] == "Bearer go-key"
    assert captured["headers"]["User-Agent"] == "LuckyD-Code/11.0"
    session = captured["headers"]["x-opencode-session"]
    assert len(session) == 32
    assert captured["payload"]["model"] == "deepseek-v4.1-flash"
    # Stable session id across calls within the run.
    provider.text("planner", "sys", "again")
    assert captured["headers"]["x-opencode-session"] == session


def test_deep_research_zen_chat_has_no_go_session(
    clean_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from features.deep_research.models import openai_compat

    monkeypatch.setenv("OPENCODE_API_KEY", "zen-key")

    captured: dict = {}

    class _Resp:
        status_code = 200
        text = ""

        def json(self):
            return {"choices": [{"message": {"content": "ok"}}]}

    def _fake_post(url, headers, payload):
        captured["headers"] = headers
        return _Resp()

    provider = openai_compat.OpenAICompatProvider(backend="opencode")
    monkeypatch.setattr(provider, "_post", _fake_post)
    assert provider.text("planner", "sys", "hi") == "ok"
    assert "x-opencode-session" not in captured["headers"]
    assert "User-Agent" not in captured["headers"]
