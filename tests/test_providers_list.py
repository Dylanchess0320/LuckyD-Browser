"""Tests for the AI provider list (core/providers.list_providers)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from core.providers import (
    FREE_TIER_PROVIDERS,
    PROVIDER_DEFAULTS,
    PROVIDER_NAMES,
    PROVIDER_ORDER,
    VALID_PROVIDERS,
    list_providers,
)

REQUIRED_KEYS = {
    "id",
    "name",
    "base_url",
    "model",
    "env_key",
    "key_present",
    "local",
    "free_tier",
    "configured",
    "current",
}


@pytest.fixture
def clean_env(monkeypatch):
    """Strip provider-related env vars so tests are hermetic."""
    for var in (
        "CODING_AGENT_PROVIDER",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GOOGLE_API_KEY",
        "ZAI_API_KEY",
        "OPENCODE_API_KEY",
        "OPENCODE_GO_MODEL",
        "OPENCODE_GO_BASE_URL",
        "OPENROUTER_API_KEY",
        "GROQ_API_KEY",
        "DEEPSEEK_API_KEY",
        "XAI_API_KEY",
        "MOONSHOT_API_KEY",
        "META_API_KEY",
        "MISTRAL_API_KEY",
        "XAI_MODEL",
        "MOONSHOT_MODEL",
        "META_MODEL",
        "MISTRAL_MODEL",
        "CODING_AGENT_API_KEY",
        "CLINEPASS_API_KEY",
        "CLINE_USAGE_MODEL",
        "CLINEPASS_MODEL",
        "OLLAMA_MODEL",
    ):
        monkeypatch.delenv(var, raising=False)


class TestListProviders:
    def test_covers_all_valid_providers(self, clean_env):
        ids = {p["id"] for p in list_providers()}
        assert ids == set(VALID_PROVIDERS)
        assert set(PROVIDER_ORDER) == set(VALID_PROVIDERS)
        # 2026-09-24 latest-AI refresh: xAI (Grok 4.7) + Moonshot (Kimi K3)
        # join the roster, and flagship defaults move to current models.
        # 2026-11-10 (10.8.8): Moonshot default is now Kimi K3.1 Pro.
        assert "xai" in ids and "moonshot" in ids
        assert PROVIDER_NAMES["xai"] == "xAI (Grok)"
        assert PROVIDER_NAMES["moonshot"] == "Moonshot (Kimi)"
        assert PROVIDER_DEFAULTS["xai"]["default_model"] == "grok-4.7"
        assert PROVIDER_DEFAULTS["xai"]["default_base"] == "https://api.x.ai/v1"
        assert PROVIDER_DEFAULTS["moonshot"]["default_model"] == "kimi-k3.1-pro"
        assert PROVIDER_DEFAULTS["moonshot"]["default_base"] == "https://api.moonshot.ai/v1"
        # 2026-10-12 latest-AI refresh: Meta (Muse Wonder, launched Oct 12) +
        # Mistral (Large 4, public preview Oct 6) join the roster.
        assert "meta" in ids and "mistral" in ids
        assert PROVIDER_NAMES["meta"] == "Meta (Muse)"
        assert PROVIDER_NAMES["mistral"] == "Mistral AI"
        assert PROVIDER_DEFAULTS["meta"]["default_model"] == "muse-wonder-1.0"
        assert PROVIDER_DEFAULTS["meta"]["default_base"] == "https://api.meta.ai/v1"
        assert PROVIDER_DEFAULTS["meta"]["env_key"] == "META_API_KEY"
        assert PROVIDER_DEFAULTS["mistral"]["default_model"] == "mistral-large-4"
        assert PROVIDER_DEFAULTS["mistral"]["default_base"] == "https://api.mistral.ai/v1"
        assert PROVIDER_DEFAULTS["mistral"]["env_key"] == "MISTRAL_API_KEY"
        assert PROVIDER_DEFAULTS["openai"]["default_model"] == "gpt-6-sol"
        assert PROVIDER_DEFAULTS["anthropic"]["default_model"] == "claude-opus-5-5"
        assert PROVIDER_DEFAULTS["google"]["default_model"] == "gemini-3.8-flash"
        assert PROVIDER_DEFAULTS["deepseek"]["default_model"] == "deepseek-v4"
        assert PROVIDER_DEFAULTS["zai"]["default_model"] == "glm-5.3-flash"
        # The free-model catalog JSON carries the same new entries.
        import json

        catalog = json.loads(
            (
                Path(__file__).parent.parent / "browser" / "models" / "providers_config.json"
            ).read_text(encoding="utf-8-sig")
        )["ai_providers"]
        assert catalog["xai"]["env_key"] == "XAI_API_KEY"
        assert catalog["xai"]["recommended"] == "grok-4.7"
        assert catalog["moonshot"]["env_key"] == "MOONSHOT_API_KEY"
        assert catalog["moonshot"]["recommended"] == "kimi-k3.1-pro"
        assert catalog["meta"]["env_key"] == "META_API_KEY"
        assert catalog["meta"]["recommended"] == "muse-wonder-1.0"
        assert catalog["meta"]["base_url"] == "https://api.meta.ai/v1"
        assert catalog["mistral"]["env_key"] == "MISTRAL_API_KEY"
        assert catalog["mistral"]["recommended"] == "mistral-large-4"
        assert catalog["mistral"]["base_url"] == "https://api.mistral.ai/v1"
        assert catalog["anthropic"]["recommended"] == "claude-opus-5-5"
        assert catalog["google"]["recommended"] == "gemini-3.8-flash"

    def test_entry_shape(self, clean_env):
        for entry in list_providers():
            assert set(entry) >= REQUIRED_KEYS, f"missing keys in {entry['id']}"
            assert entry["name"]
            assert entry["base_url"].startswith(("http://", "https://"))
            assert entry["model"]

    def test_ollama_always_configured_keyless(self, clean_env):
        ollama = next(p for p in list_providers() if p["id"] == "ollama")
        assert ollama["local"] is True
        assert ollama["env_key"] is None
        assert ollama["configured"] is True

    def test_key_gates_cloud_providers(self, clean_env, monkeypatch):
        by_id = {p["id"]: p for p in list_providers()}
        assert by_id["openai"]["configured"] is False
        assert by_id["openai"]["key_present"] is False
        # 2026-09-24: the new keyed providers gate the same way.
        assert by_id["xai"]["configured"] is False
        assert by_id["moonshot"]["configured"] is False
        # 2026-10-12: Meta + Mistral gate the same way.
        assert by_id["meta"]["configured"] is False
        assert by_id["meta"]["key_present"] is False
        assert by_id["mistral"]["configured"] is False
        assert by_id["mistral"]["key_present"] is False

        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        by_id = {p["id"]: p for p in list_providers()}
        assert by_id["openai"]["configured"] is True
        assert by_id["openai"]["key_present"] is True

        monkeypatch.setenv("XAI_API_KEY", "xai-test")
        monkeypatch.setenv("MOONSHOT_API_KEY", "ms-test")
        by_id = {p["id"]: p for p in list_providers()}
        assert by_id["xai"]["configured"] is True
        assert by_id["xai"]["key_present"] is True
        assert by_id["xai"]["model"] == "grok-4.7"
        assert by_id["moonshot"]["configured"] is True
        assert by_id["moonshot"]["key_present"] is True
        assert by_id["moonshot"]["model"] == "kimi-k3.1-pro"

        monkeypatch.setenv("META_API_KEY", "meta-test")
        monkeypatch.setenv("MISTRAL_API_KEY", "mistral-test")
        by_id = {p["id"]: p for p in list_providers()}
        assert by_id["meta"]["configured"] is True
        assert by_id["meta"]["key_present"] is True
        assert by_id["meta"]["model"] == "muse-wonder-1.0"
        assert by_id["mistral"]["configured"] is True
        assert by_id["mistral"]["key_present"] is True
        assert by_id["mistral"]["model"] == "mistral-large-4"

    def test_current_follows_explicit_provider(self, clean_env, monkeypatch):
        monkeypatch.setenv("CODING_AGENT_PROVIDER", "groq")
        current = [p["id"] for p in list_providers() if p["current"]]
        assert current == ["groq"]

    def test_free_tier_flags(self, clean_env):
        by_id = {p["id"]: p for p in list_providers()}
        for pid in FREE_TIER_PROVIDERS:
            assert by_id[pid]["free_tier"] is True, pid
        assert by_id["anthropic"]["free_tier"] is False
        assert by_id["deepseek"]["free_tier"] is False
        # 2026-09-24: xAI + Moonshot are keyed pay-per-token, no free tier.
        assert "xai" not in FREE_TIER_PROVIDERS
        assert "moonshot" not in FREE_TIER_PROVIDERS
        assert by_id["xai"]["free_tier"] is False
        assert by_id["moonshot"]["free_tier"] is False
        # 2026-10-12: Meta + Mistral are keyed pay-per-token, no free tier.
        assert "meta" not in FREE_TIER_PROVIDERS
        assert "mistral" not in FREE_TIER_PROVIDERS
        assert by_id["meta"]["free_tier"] is False
        assert by_id["mistral"]["free_tier"] is False

    def test_env_overrides_surface(self, clean_env, monkeypatch):
        monkeypatch.setenv("GROQ_MODEL", "groq/compound-test")
        groq = next(p for p in list_providers() if p["id"] == "groq")
        assert groq["model"] == "groq/compound-test"

    def test_env_key_matches_defaults(self, clean_env):
        for entry in list_providers():
            assert entry["env_key"] == PROVIDER_DEFAULTS[entry["id"]]["env_key"]

    def test_no_network_needed(self, clean_env, monkeypatch):
        # list_providers must never touch the network: block sockets entirely.
        import socket

        def _blocked(*a, **k):
            raise AssertionError("network call during list_providers")

        monkeypatch.setattr(socket, "create_connection", _blocked)
        monkeypatch.setattr("httpx.get", _blocked, raising=False)
        monkeypatch.setattr("httpx.Client", _blocked, raising=False)
        providers = list_providers()
        assert len(providers) == len(VALID_PROVIDERS)
        # os import sanity (keeps linters quiet about unused imports in some envs)
        assert os.environ is not None
