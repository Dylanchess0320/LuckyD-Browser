"""``/model`` provider prefixes: one list for REPL, picker prompt, and CLI.

Regression coverage for Dylan's report that ``/model`` showed a picker for
OpenRouter but not for OpenCode Go / other providers, and that the CLI
``model`` subcommand could not resolve ``opencode-go`` / ``opencode-go-glm``
direct switches at all.
"""

from __future__ import annotations

import config
import main
from core.custom_providers import CustomProvider


def test_prefixes_longest_first_no_shadowing():
    prefixes = main._MODEL_PROVIDER_PREFIXES
    for i, shorter in enumerate(prefixes):
        for longer in prefixes[i + 1 :]:
            assert not longer.startswith(shorter + "-"), (shorter, longer)


def test_resolve_model_query_opencode_family():
    assert main._resolve_model_query("opencode-go glm-5.3") == (
        "opencode-go",
        "glm-5.3",
    )
    assert main._resolve_model_query("opencode-go-glm glm-5.3") == (
        "opencode-go-glm",
        "glm-5.3",
    )
    assert main._resolve_model_query("opencode some-model") == (
        "opencode",
        "some-model",
    )


def test_resolve_model_query_aliases_still_work():
    assert main._resolve_model_query("cline kimi") == ("cline-usage", "kimi")
    assert main._resolve_model_query("gemini foo") == ("google", "foo")
    assert main._resolve_model_query("openrouter z-ai/glm-5.3") == (
        "openrouter",
        "z-ai/glm-5.3",
    )


def test_bare_provider_query():
    assert main._bare_provider_query("opencode-go") == "opencode-go"
    assert main._bare_provider_query("openrouter list") == "openrouter"
    assert main._bare_provider_query("openrouter all") == "openrouter"
    assert main._bare_provider_query("cline") == "cline-usage"
    assert main._bare_provider_query("gemini") == "google"
    assert main._bare_provider_query("kimi") is None
    assert main._bare_provider_query("all") is None
    assert main._bare_provider_query("free") is None
    assert main._bare_provider_query("free list") is None


def test_provider_sections_filters_by_key_and_label():
    sections = [
        {
            "tier": "paid",
            "label": "Paid",
            "groups": [
                {
                    "provider": "OpenCode Go (subscription)",
                    "provider_key": "opencode-go",
                    "models": ["glm-5.3"],
                },
                {"provider": "OpenAI", "models": ["gpt-6.1-sol"]},
            ],
        },
        {
            "tier": "free",
            "label": "Free",
            "groups": [
                {"provider": "Google Gemini", "models": ["gemini-3.5-flash"]},
            ],
        },
    ]
    go = main._provider_sections(sections, "opencode-go")
    assert len(go) == 1
    assert go[0]["groups"][0]["models"] == ["glm-5.3"]
    assert "OpenCode Go" in go[0]["label"]
    google = main._provider_sections(sections, "google")
    assert len(google) == 1
    assert google[0]["groups"][0]["models"] == ["gemini-3.5-flash"]
    assert main._provider_sections(sections, "opencode-go-glm") == []


def test_resolve_provider_unknown_hint_is_not_deepseek():
    assert main._resolve_provider("nope-provider", "x") is None


def test_resolve_provider_custom(monkeypatch):
    fake = CustomProvider(
        id="opencode-go-glm",
        name="OpenCode Go GLM",
        base_url="https://opencode.ai/zen/go/v1",
        api_format="openai-completions",
        models=["glm-5.3"],
        api_key_env="OPENCODE_API_KEY",
    )
    monkeypatch.setattr("core.custom_providers.get_provider", lambda pid: fake)
    monkeypatch.setenv("OPENCODE_API_KEY", "test-key")
    cfg = main._resolve_provider("opencode-go-glm", "")
    assert cfg is not None
    assert cfg["provider"] == "opencode-go-glm"
    assert cfg["model"] == "glm-5.3"
    assert cfg["base_url"] == "https://opencode.ai/zen/go/v1"
    assert cfg["api_key"] == "test-key"


def test_resolve_provider_opencode_go_builtin(monkeypatch):
    monkeypatch.setenv("OPENCODE_API_KEY", "test-key")
    cfg = main._resolve_provider("opencode-go", "glm-5.3")
    assert cfg is not None
    assert cfg["provider"] == "opencode-go"
    assert cfg["model"] == "glm-5.3"


def test_persist_custom_provider_selection(monkeypatch, tmp_path):
    env = tmp_path / ".env"
    env.write_text("# keep\n", encoding="utf-8")
    monkeypatch.setattr(config, "ENV_FILE", env)
    main._persist_model_selection("opencode-go-glm", "glm-5.3")
    text = env.read_text(encoding="utf-8")
    assert "CODING_AGENT_PROVIDER=opencode-go-glm" in text
    assert "CODING_AGENT_MODEL=glm-5.3" in text
