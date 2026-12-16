"""Startup must honor an explicit provider/model selection (LuckyD 11.3).

Observed live (cycle 5): ``python main.py --provider opencode-go-glm
--model glm-5.3 <task>`` echoed the task and dumped tool descriptions as
text for minutes with zero tool calls, while a tiny probe prompt worked.
Root cause (verified by simulation, not assumed): the requested pair
never served the run —

1. ``core.providers.resolve_provider_config()`` honored only builtin
   provider ids, so an explicit stored-custom id (what
   ``custom-provider use`` and ``lucky-code model <custom-id> <model>``
   persist to .env as CODING_AGENT_PROVIDER) silently fell through to the
   browser mirror / free detection — the session ran on a completely
   different provider+model than requested.
2. ``main._validate_api_key()`` overwrote the CLI-parsed ``--model``
   with ``cfg["model"]``, so even on a valid builtin provider the flag
   never reached the agent.

Both halves are pinned here. All resolution is offline: httpx is stubbed
to refuse, the browser mirror is empty, and the custom store is faked.
"""

from __future__ import annotations

import httpx
import pytest

import core.providers as providers
from core.custom_providers import CustomProvider

# The provider entry the live report was about: a stored custom gateway
# with two models, keyed by OPENCODE_API_KEY.
_FAKE_GLM = CustomProvider(
    id="opencode-go-glm",
    name="OpenCode Go GLM",
    base_url="https://opencode.ai/zen/go/v1",
    api_format="openai-completions",
    models=["muse-ember-1.1-free", "glm-5.3"],
    api_key_env="OPENCODE_API_KEY",
)

_PROVIDER_ENV_VARS = [
    "CODING_AGENT_PROVIDER",
    "CODING_AGENT_MODEL",
    "CODING_AGENT_THINKING",
    "OPENCODE_API_KEY",
    "OPENCODE_GO_MODEL",
    "OPENCODE_GO_BASE_URL",
    "CLINEPASS_API_KEY",
    "CLINEPASS_MODEL",
    "CLINE_USAGE_MODEL",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GOOGLE_API_KEY",
    "ZAI_API_KEY",
    "ZAI_MODEL",
    "OPENROUTER_API_KEY",
    "GROQ_API_KEY",
    "DEEPSEEK_API_KEY",
    "CODING_AGENT_API_KEY",
    "CODING_AGENT_BASE_URL",
    "OLLAMA_MODEL",
    "OLLAMA_HOST",
    "MINIMAX_API_KEY",
]


class _Refused:
    """httpx.get stand-in: every network probe refuses."""

    def __call__(self, url, **kwargs):
        raise ConnectionError("refused (offline test)")


@pytest.fixture
def clean_env(monkeypatch, tmp_path):
    """Deterministic, offline provider resolution for every test below."""
    for var in _PROVIDER_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    providers.reset_cline_session_cache()
    monkeypatch.setattr(providers, "cline_session_token", lambda: "")
    monkeypatch.setattr(providers, "_assistant_browser_settings", lambda: {})
    monkeypatch.setattr(providers, "detect_provider", lambda: None)
    monkeypatch.setattr(httpx, "get", _Refused())
    return monkeypatch


def _fake_store(monkeypatch, entry: CustomProvider | None):
    """Point the custom-provider lookup at a fake store (never the disk)."""

    def _get(pid, store=None):
        if entry is not None and pid == entry.id.lower():
            return entry
        return None

    monkeypatch.setattr("core.custom_providers.get_provider", _get)


# ── core.providers: explicit custom id is honored ──────────────────────


def test_explicit_custom_provider_id_is_honored(clean_env, monkeypatch):
    _fake_store(monkeypatch, _FAKE_GLM)
    monkeypatch.setenv("CODING_AGENT_PROVIDER", "opencode-go-glm")
    monkeypatch.setenv("OPENCODE_API_KEY", "sk-go-key")

    cfg = providers.resolve_provider_config()

    assert cfg["provider"] == "opencode-go-glm"
    assert cfg["base_url"] == "https://opencode.ai/zen/go/v1"
    assert cfg["api_key"] == "sk-go-key"
    # No CODING_AGENT_MODEL: the entry's first model is the default.
    assert cfg["model"] == "muse-ember-1.1-free"
    assert cfg["thinking"] is False


def test_custom_provider_persisted_model_env_wins(clean_env, monkeypatch):
    _fake_store(monkeypatch, _FAKE_GLM)
    monkeypatch.setenv("CODING_AGENT_PROVIDER", "opencode-go-glm")
    monkeypatch.setenv("OPENCODE_API_KEY", "sk-go-key")
    # What `custom-provider use --model` / the model subcommand persists:
    monkeypatch.setenv("CODING_AGENT_MODEL", "glm-5.3")

    cfg = providers.resolve_provider_config()

    assert cfg["provider"] == "opencode-go-glm"
    assert cfg["model"] == "glm-5.3"


def test_unknown_explicit_id_still_falls_through(clean_env, monkeypatch):
    """Ids that are neither builtin nor stored keep the legacy path."""
    _fake_store(monkeypatch, None)
    monkeypatch.setenv("CODING_AGENT_PROVIDER", "mystery")

    cfg = providers.resolve_provider_config()

    # detect_provider() -> None -> local Ollama, exactly as before 11.3.
    assert cfg["provider"] == "ollama"


def test_builtin_ids_never_consult_the_custom_store(clean_env, monkeypatch):
    """A stored entry can never shadow a builtin provider."""

    def _boom(pid, store=None):
        raise AssertionError(f"custom store consulted for builtin id {pid!r}")

    monkeypatch.setattr("core.custom_providers.get_provider", _boom)
    monkeypatch.setenv("CODING_AGENT_PROVIDER", "zai")
    monkeypatch.setenv("ZAI_API_KEY", "sk-zai")

    cfg = providers.resolve_provider_config()

    assert cfg["provider"] == "zai"
    assert cfg["base_url"] == "https://api.z.ai/api/paas/v4"


# ── main: the CLI-parsed --model survives validation ───────────────────


def test_cli_model_flag_survives_validation(clean_env):
    import main

    cfg = {
        "provider": "zai",
        "model": "glm-4.5",
        "api_key": "sk-zai-key",
        "base_url": "https://api.z.ai/api/paas/v4",
        "thinking": False,
        "temperature": 0.0,
    }
    parsed_cfg, parsed_model, _temperature, one_shot, *_ = main._parse_agent_args(
        ["--model", "glm-5.3", "fix the bug"], dict(cfg)
    )
    assert parsed_model == "glm-5.3"
    assert one_shot == "fix the bug"

    _final_cfg, final_model = main._validate_api_key(parsed_cfg, one_shot, parsed_model)

    assert final_model == "glm-5.3"


def test_validate_api_key_without_parsed_model_keeps_config_model(clean_env):
    """Backward-compatible call shape (no third argument) still works."""
    import main

    cfg = {
        "provider": "zai",
        "model": "glm-4.5",
        "api_key": "sk-zai-key",
        "base_url": "https://api.z.ai/api/paas/v4",
        "thinking": False,
    }
    _cfg, model = main._validate_api_key(cfg, one_shot="do it")
    assert model == "glm-4.5"


# ── the live command, end to end ───────────────────────────────────────


def test_one_shot_custom_provider_command_runs_requested_pair(clean_env, monkeypatch):
    """The exact reported command: ``--provider opencode-go-glm --model
    glm-5.3 <task>`` must run on the stored custom gateway with glm-5.3 —
    not on whatever the browser mirror / free detection picks."""
    import main

    _fake_store(monkeypatch, _FAKE_GLM)
    monkeypatch.setenv("OPENCODE_API_KEY", "sk-go-key")

    # Fresh startup (no provider selected): the detected fallback, i.e.
    # NOT the requested custom provider.
    startup_cfg = providers.resolve_provider_config()
    assert startup_cfg["provider"] != "opencode-go-glm"
    startup_cfg["temperature"] = 0.0

    args = ["--provider", "opencode-go-glm", "--model", "glm-5.3", "fix the bug"]
    parsed_cfg, parsed_model, _temperature, one_shot, *_ = main._parse_agent_args(
        args, dict(startup_cfg)
    )
    final_cfg, final_model = main._validate_api_key(parsed_cfg, one_shot, parsed_model)

    assert final_cfg["provider"] == "opencode-go-glm"
    assert final_cfg["base_url"] == "https://opencode.ai/zen/go/v1"
    assert final_cfg["api_key"] == "sk-go-key"
    assert final_model == "glm-5.3"


def test_one_shot_custom_provider_missing_key_names_entry_env_var(clean_env, monkeypatch, capsys):
    """A custom provider without its key fails loudly naming the entry's
    real env var (env_key), not a synthesized one."""
    import main

    _fake_store(monkeypatch, _FAKE_GLM)
    monkeypatch.setenv("CODING_AGENT_PROVIDER", "opencode-go-glm")
    cfg = providers.resolve_provider_config()
    assert cfg["provider"] == "opencode-go-glm"
    assert cfg["env_key"] == "OPENCODE_API_KEY"

    with pytest.raises(SystemExit) as exc:
        main._validate_api_key(cfg, one_shot="do it")
    assert exc.value.code == 1
    assert "OPENCODE_API_KEY not set" in capsys.readouterr().out
