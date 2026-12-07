"""Multi-LLM provider system — core types, cost tracking, and provider factory."""

from __future__ import annotations

import os
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field

# ── Configuration ────────────────────────────────────────────────────


def _env_float(name: str, default: float) -> float:
    """Parse a float env var, falling back to the default on bad values.

    A typo like CODING_AGENT_TEMP=high must not crash startup with a
    ValueError; the documented default is the honest fallback.
    """
    try:
        return float(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default


def _env_int(name: str, default: int) -> int:
    """Parse an int env var, falling back to the default on bad values."""
    try:
        return int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default


@dataclass
class LLMConfig:
    api_key: str = ""
    base_url: str = ""
    model: str = ""
    temperature: float = 0.0
    max_tokens: int = 8192
    thinking: bool = False
    provider: str = "deepseek"

    @classmethod
    def from_env(cls) -> LLMConfig:
        """Auto-detect provider and config from environment variables."""
        # Check for explicit provider override
        explicit = os.environ.get("CODING_AGENT_PROVIDER", "").lower()

        if explicit == "openai" or (not explicit and os.environ.get("OPENAI_API_KEY")):
            return cls(
                api_key=os.environ.get("OPENAI_API_KEY", ""),
                base_url=os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1"),
                model=os.environ.get("OPENAI_MODEL", "gpt-4o"),
                provider="openai",
                temperature=_env_float("CODING_AGENT_TEMP", 0.0),
                max_tokens=_env_int("CODING_AGENT_MAX_TOKENS", 8192),
            )
        if explicit == "anthropic" or (not explicit and os.environ.get("ANTHROPIC_API_KEY")):
            return cls(
                api_key=os.environ.get("ANTHROPIC_API_KEY", ""),
                base_url=os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com/v1"),
                model=os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-20250514"),
                provider="anthropic",
                temperature=_env_float("CODING_AGENT_TEMP", 0.0),
                max_tokens=_env_int("CODING_AGENT_MAX_TOKENS", 8192),
            )
        if (
            explicit == "google"
            or explicit == "gemini"
            or (not explicit and os.environ.get("GOOGLE_API_KEY"))
        ):
            return cls(
                api_key=os.environ.get("GOOGLE_API_KEY", ""),
                base_url=os.environ.get(
                    "GOOGLE_BASE_URL", "https://generativelanguage.googleapis.com/v1beta"
                ),
                model=os.environ.get("GOOGLE_MODEL", "gemini-2.5-flash"),
                provider="google",
                temperature=_env_float("CODING_AGENT_TEMP", 0.0),
                max_tokens=_env_int("CODING_AGENT_MAX_TOKENS", 8192),
            )
        if explicit == "ollama" or (not explicit and os.environ.get("OLLAMA_MODEL")):
            return cls(
                base_url=os.environ.get("OLLAMA_HOST", "http://localhost:11434"),
                model=os.environ.get("OLLAMA_MODEL", "codellama"),
                provider="ollama",
                temperature=_env_float("CODING_AGENT_TEMP", 0.0),
                max_tokens=_env_int("CODING_AGENT_MAX_TOKENS", 8192),
            )
        if explicit == "zai" or (not explicit and os.environ.get("ZAI_API_KEY")):
            return cls(
                api_key=os.environ.get("ZAI_API_KEY", ""),
                base_url=os.environ.get("ZAI_BASE_URL", "https://api.z.ai/api/paas/v4"),
                model=os.environ.get("ZAI_MODEL", "glm-4.5"),
                provider="zai",
                temperature=_env_float("CODING_AGENT_TEMP", 0.0),
                max_tokens=_env_int("CODING_AGENT_MAX_TOKENS", 8192),
            )
        if explicit == "openrouter" or (not explicit and os.environ.get("OPENROUTER_API_KEY")):
            return cls(
                api_key=os.environ.get("OPENROUTER_API_KEY", ""),
                base_url=os.environ.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"),
                model=os.environ.get("OPENROUTER_MODEL", "deepseek/deepseek-chat-v3.1"),
                provider="openrouter",
                temperature=_env_float("CODING_AGENT_TEMP", 0.0),
                max_tokens=_env_int("CODING_AGENT_MAX_TOKENS", 8192),
            )
        if explicit == "clinepass" or (not explicit and os.environ.get("CLINEPASS_API_KEY")):
            from core.providers import resolve_provider_config

            cfg = resolve_provider_config("clinepass")
            return cls(
                api_key=str(cfg["api_key"]),
                base_url=str(cfg["base_url"]),
                model=str(cfg["model"]),
                provider="clinepass",
                temperature=_env_float("CODING_AGENT_TEMP", 0.0),
                max_tokens=_env_int("CODING_AGENT_MAX_TOKENS", 8192),
            )
        if explicit == "cline-usage" or explicit == "cline":
            from core.providers import resolve_provider_config

            cfg = resolve_provider_config("cline-usage")
            return cls(
                api_key=str(cfg["api_key"]),
                base_url=str(cfg["base_url"]),
                model=str(cfg["model"]),
                provider="cline-usage",
                temperature=_env_float("CODING_AGENT_TEMP", 0.0),
                max_tokens=_env_int("CODING_AGENT_MAX_TOKENS", 8192),
            )

        if explicit == "minimax" or (not explicit and os.environ.get("MINIMAX_API_KEY")):
            return cls(
                api_key=os.environ.get("MINIMAX_API_KEY", ""),
                base_url=os.environ.get("MINIMAX_BASE_URL", "https://api.minimax.io/anthropic"),
                model=os.environ.get("MINIMAX_MODEL", "MiniMax-M3"),
                provider="minimax",
                temperature=_env_float("CODING_AGENT_TEMP", 0.0),
                max_tokens=_env_int("CODING_AGENT_MAX_TOKENS", 8192),
            )

        # OpenCode Zen / Go sit last among the keyed branches so adding them
        # does not change the historical precedence when several keys are set.
        # A bare OPENCODE_API_KEY defaults to Zen; OPENCODE_GO_MODEL (or an
        # explicit provider) opts into the Go subscription gateway.
        if explicit in ("opencode", "opencode-go") or (
            not explicit and os.environ.get("OPENCODE_API_KEY")
        ):
            from core.providers import resolve_provider_config

            provider = explicit or (
                "opencode-go"
                if os.environ.get("OPENCODE_GO_MODEL") or os.environ.get("OPENCODE_GO_BASE_URL")
                else "opencode"
            )
            cfg = resolve_provider_config(provider)
            return cls(
                api_key=str(cfg["api_key"]),
                base_url=str(cfg["base_url"]),
                model=str(cfg["model"]),
                provider=str(cfg["provider"]),
                temperature=_env_float("CODING_AGENT_TEMP", 0.0),
                max_tokens=_env_int("CODING_AGENT_MAX_TOKENS", 8192),
            )

        # Fallback: DeepSeek (original default)
        from config import get_config

        cfg = get_config()
        return cls(
            api_key=str(cfg["api_key"]),
            base_url=str(cfg.get("base_url", "https://api.deepseek.com/v1")),
            model=str(cfg.get("model", "deepseek-chat")),
            provider="deepseek",
            temperature=float(str(cfg.get("temperature", 0.0))),
            max_tokens=int(str(cfg.get("max_tokens", 8192))),
        )


# ── Common result types ──────────────────────────────────────────────


@dataclass
class LLMResult:
    content: str = ""
    tool_calls: list[dict] | None = None
    model: str = ""
    usage: dict = field(default_factory=dict)
    finish_reason: str = ""
    thinking: str = ""

    def get(self, key: str, default=None):
        """Dict-like access for compatibility with code expecting dict responses."""
        return getattr(self, key, default)

    def to_dict(self) -> dict:
        """Convert to a dict suitable for message history."""
        msg: dict = {"role": "assistant"}
        if self.content:
            msg["content"] = self.content
        if self.tool_calls:
            msg["tool_calls"] = self.tool_calls
        return msg


# ── Cost tracking ────────────────────────────────────────────────────

MODEL_COSTS: dict[str, dict[str, float]] = {
    # DeepSeek (per 1M tokens, USD)
    "deepseek-chat": {"input": 0.27, "output": 1.10},
    "deepseek-reasoner": {"input": 0.55, "output": 2.19},
    # Current DeepSeek v4 IDs (billed like chat/reasoner; adjust when priced)
    "deepseek-v4": {"input": 0.27, "output": 1.10},
    "deepseek-v4-flash": {"input": 0.27, "output": 1.10},
    "deepseek-v4-pro": {"input": 0.55, "output": 2.19},
    # V4.1 Flash official off-peak rates, verified 2026-12-07: $0.15/1M
    # input, $0.60/1M output, $0.003/1M cache hits (peak hours are 2x).
    "deepseek-v4.1-flash": {"input": 0.15, "output": 0.60, "cached_input": 0.003},
    # OpenRouter free-tier models ($0 marginal cost). (The OpenCode Zen
    # "-free" ids died with the Zen gateway in 9.8.)
    "nvidia/nemotron-3-ultra-550b-a55b:free": {"input": 0.0, "output": 0.0},
    "nvidia/nemotron-3.5-lightning:free": {"input": 0.0, "output": 0.0},
    "x-ai/grok-4.3": {"input": 0.0, "output": 0.0},  # via free-tier key; verify on-platform
    "qwen/qwen3-8b": {"input": 0.0, "output": 0.0},
    "deepseek/deepseek-chat": {"input": 0.0, "output": 0.0},  # Cline usage-billed free tier
    # ClinePass flat-subscription gateway ($0 marginal per request)
    "cline-pass/kimi-k3": {"input": 0.0, "output": 0.0},
    "cline-pass/deepseek-v4-pro": {"input": 0.0, "output": 0.0},
    # Google
    "gemini-2.0-flash": {"input": 0.10, "output": 0.40},
    "gemini-2.0-pro": {"input": 2.00, "output": 8.00},
    "gemini-2.5-flash": {"input": 0.10, "output": 0.40},  # verify on-platform
    "gemini-3-flash-preview": {"input": 0.10, "output": 0.40},  # verify on-platform
    "gemini-3.8-flash": {"input": 0.10, "output": 0.40},
    "gemma-4-26b-a4b-it": {"input": 0.0, "output": 0.0},  # free-tier preview
    # OpenAI
    "gpt-6-sol": {"input": 2.50, "output": 10.00},
    # The 6.1 refresh of the same tier: catalogs list openai/gpt-6.1-sol
    # (the basename fallback prices the full id), the default-model
    # plumbing still uses the bare gpt-6-sol — price both identically so
    # neither id reports free by drift.
    "gpt-6.1-sol": {"input": 2.50, "output": 10.00},
    "gpt-4o": {"input": 2.50, "output": 10.00},
    "gpt-4o-mini": {"input": 0.15, "output": 0.60},
    "gpt-4-turbo": {"input": 10.00, "output": 30.00},
    "o1-mini": {"input": 1.10, "output": 4.40},
    "o1-preview": {"input": 15.00, "output": 60.00},
    # Anthropic
    "claude-opus-5-5": {"input": 15.00, "output": 75.00},
    "claude-sonnet-4-5": {"input": 3.00, "output": 15.00},
    "claude-sonnet-4-20250514": {"input": 3.00, "output": 15.00},
    "claude-3-5-sonnet-20241022": {"input": 3.00, "output": 15.00},
    "claude-3-opus-20240229": {"input": 15.00, "output": 75.00},
    "claude-3-haiku-20240307": {"input": 0.25, "output": 1.25},
    # Z.ai GLM (reference, verify on-platform)
    "glm-5.3-flash": {"input": 0.0, "output": 0.0},
    # GLM 5.3 via the OpenCode Go gateway — the active model. Usage-billed:
    # $1.40/1M input, $4.40/1M output (Go gateway pricing, 2026-12). The
    # bare id prices gateway-qualified ids too ("opencode-go-glm/glm-5.3"
    # and friends) via _lookup_model_costs' basename fallback.
    "glm-5.3": {"input": 1.40, "output": 4.40},
    "glm-4.6": {"input": 0.60, "output": 2.20},
    "glm-4.5": {"input": 0.60, "output": 2.20},
    "glm-4.5-air": {"input": 0.20, "output": 1.10},
    # xAI / Moonshot / Meta / Mistral flagship defaults
    "grok-4.7": {"input": 2.00, "output": 10.00},
    "kimi-k3": {"input": 0.60, "output": 2.50},
    "muse-wonder": {"input": 1.25, "output": 4.25},
    "mistral-large-4": {"input": 2.00, "output": 6.00},
    # Muse Spark 1.3 — Standard tier (was an OpenCode Zen platform model; the
    # Zen gateway's keyless tier died in 2026-09, so Zen is keyed-only now.
    # Kept for legacy cost accounting). The
    # contributor tier is cheaper BECAUSE the provider may train on your
    # prompts, so it is listed here for honest cost accounting but is only
    # ever offered after an explicit opt-in (core/contributor.py).
    "muse-spark-1.3": {"input": 1.25, "output": 4.25, "cached_input": 0.15},
    "muse-spark-1.3-contributor": {"input": 0.10, "output": 0.20, "cached_input": 0.002},
}


def _lookup_model_costs(model: str) -> dict[str, float]:
    """Pricing table entry for a model id, tolerating provider prefixes.

    Exact id first (full ids like "cline-pass/kimi-k3" have their own
    entries), then the bare model name after any "/" — so gateway-
    qualified ids ("opencode-go-glm/glm-5.3", "opencode-go/deepseek-v4")
    price like their bare models instead of reporting $0 / "free".
    """
    costs = MODEL_COSTS.get(model)
    if costs is not None:
        return costs
    if "/" in (model or ""):
        return MODEL_COSTS.get(model.rsplit("/", 1)[-1], {})
    return {}


class CostTracker:
    """Tracks token usage and costs across a session."""

    def __init__(self):
        self.total_input_tokens = 0
        self.total_output_tokens = 0
        self.total_cached_tokens = 0
        self.total_cost = 0.0
        self._model = ""

    def add_usage(self, usage: dict, model: str = ""):
        self._model = model or self._model
        # Some gateways return explicit nulls for token counts; coerce to 0
        # so the running totals never blow up with TypeError.
        inp = usage.get("prompt_tokens", usage.get("input_tokens", 0)) or 0
        out = usage.get("completion_tokens", usage.get("output_tokens", 0)) or 0
        details = usage.get("prompt_tokens_details") or {}
        cached = 0
        if isinstance(details, dict):
            cached = details.get("cached_tokens", 0) or 0
        cached = min(cached, inp)  # never bill more cached than input
        self.total_input_tokens += inp
        self.total_output_tokens += out
        self.total_cached_tokens += cached

        costs = _lookup_model_costs(self._model)
        if costs:
            # Cached prompt tokens bill at the model's cached rate when it
            # publishes one (muse-spark, etc.); otherwise they bill as input.
            cached_rate = costs.get("cached_input")
            if cached_rate is not None:
                self.total_cost += (cached / 1_000_000) * cached_rate
                self.total_cost += ((inp - cached) / 1_000_000) * costs.get("input", 0)
            else:
                self.total_cost += (inp / 1_000_000) * costs.get("input", 0)
            self.total_cost += (out / 1_000_000) * costs.get("output", 0)

    @classmethod
    def estimate_run(
        cls,
        model: str,
        turns: int = 10,
        avg_input_tokens: int = 4000,
        avg_output_tokens: int = 800,
    ) -> dict[str, object]:
        """Estimate token usage and USD cost for an upcoming multi-turn run."""
        turns = max(1, int(turns))
        total_in = turns * max(0, int(avg_input_tokens))
        total_out = turns * max(0, int(avg_output_tokens))
        costs = _lookup_model_costs(model)
        in_rate = float(costs.get("input", 0.0))
        out_rate = float(costs.get("output", 0.0))
        known = bool(costs) or model.endswith(":free") or model.startswith("cline-pass/")
        est_cost = (total_in / 1_000_000) * in_rate + (total_out / 1_000_000) * out_rate
        return {
            "model": model,
            "turns": turns,
            "input_tokens": total_in,
            "output_tokens": total_out,
            "input_rate_per_1m": in_rate,
            "output_rate_per_1m": out_rate,
            "estimated_cost_usd": round(est_cost, 6),
            "pricing_known": known,
            "is_free": known and est_cost == 0.0,
        }

    def estimate_summary(self, model: str = "", turns: int = 10) -> str:
        """Human-readable upfront cost estimate for `turns` turns on `model`."""
        target = model or self._model or "unknown"
        est = self.estimate_run(target, turns=turns)
        if est["is_free"]:
            rate_str = "$0 / free tier"
            est_str = "$0.0000"
        elif est["pricing_known"]:
            rate_str = (
                f"${est['input_rate_per_1m']:.2f}/1M in, ${est['output_rate_per_1m']:.2f}/1M out"
            )
            est_str = f"~${est['estimated_cost_usd']:.4f}"
        else:
            rate_str = "unlisted model rate (local/free or custom)"
            est_str = "$0.0000 (unlisted)"
        return (
            f"Estimate ({est['turns']} turns @ ~{est['input_tokens']:,} in / "
            f"{est['output_tokens']:,} out): {est_str} [{rate_str}]"
        )

    def summary(self) -> str:
        cost_str = f"${self.total_cost:.4f}" if self.total_cost > 0 else "free"
        cached_str = f" ({self.total_cached_tokens:,} cached)" if self.total_cached_tokens else ""
        return f"Model: {self._model} | Tokens: {self.total_input_tokens:,} in / {self.total_output_tokens:,} out{cached_str} | Cost: {cost_str}"

    def reset(self):
        self.total_input_tokens = 0
        self.total_output_tokens = 0
        self.total_cached_tokens = 0
        self.total_cost = 0.0
        self._model = ""

    def to_dict(self) -> dict:
        return {
            "input_tokens": self.total_input_tokens,
            "output_tokens": self.total_output_tokens,
            "cached_tokens": self.total_cached_tokens,
            "cost": round(self.total_cost, 6),
            "model": self._model,
        }


class StreamingToolCallAccumulator:
    """Merge OpenAI-style streaming tool_call deltas into complete calls.

    Streaming chunks carry fragments of tool calls — the name and arguments
    arrive split across chunks, keyed by "index". Appending each chunk's raw
    list nests lists inside the result and leaves fragments unparseable, so
    accumulate by index instead (mirrors core/llm_client.py).
    """

    def __init__(self) -> None:
        self._by_index: dict[int, dict] = {}

    def add(self, deltas: list | None) -> None:
        for tc in deltas or []:
            if not isinstance(tc, dict):
                continue
            idx = tc.get("index", 0)
            entry = self._by_index.setdefault(
                idx,
                {
                    "id": "",
                    "type": "function",
                    "function": {"name": "", "arguments": ""},
                },
            )
            if tc.get("id"):
                entry["id"] = tc["id"]
            if tc.get("type"):
                entry["type"] = tc["type"]
            func = tc.get("function") or {}
            if func.get("name"):
                entry["function"]["name"] += func["name"]
            if func.get("arguments"):
                entry["function"]["arguments"] += func["arguments"]

    def calls(self) -> list[dict]:
        return [self._by_index[i] for i in sorted(self._by_index)]


# ── Base client ──────────────────────────────────────────────────────


class LLMClient(ABC):
    """Abstract base for all LLM providers."""

    def __init__(self, config: LLMConfig):
        self.config = config
        self.cost_tracker = CostTracker()

    @abstractmethod
    async def chat(self, messages: list[dict], tools: list[dict] | None = None) -> LLMResult: ...

    @abstractmethod
    async def chat_stream(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        on_token: Callable[[str], None] | None = None,
        on_think: Callable[[str], None] | None = None,
    ) -> LLMResult: ...

    @staticmethod
    def create(config: LLMConfig | None = None) -> LLMClient:
        """Factory: create the right client for the config."""
        if config is None:
            config = LLMConfig.from_env()

        if config.provider == "openai":
            from .openai_client import OpenAIClient

            return OpenAIClient(config)
        elif config.provider == "anthropic":
            from .anthropic_client import AnthropicClient

            return AnthropicClient(config)
        elif config.provider in ("google", "gemini"):
            from .google_client import GoogleClient

            return GoogleClient(config)
        elif config.provider == "minimax":
            from .minimax_client import MiniMaxClient

            return MiniMaxClient(config)
        elif config.provider == "ollama":
            from .ollama_client import OllamaClient

            return OllamaClient(config)
        elif config.provider in (
            "zai",
            "openrouter",
            "opencode",
            "opencode-go",
            "clinepass",
            "cline-usage",
            "cline",
        ):
            from .openai_client import OpenAIClient

            return OpenAIClient(config)
        else:
            from .deepseek_client import DeepSeekClient

            return DeepSeekClient(config)


# ── Provider Router ──────────────────────────────────────────────────


class ProviderRouter:
    """Routes between providers. Allows mid-session switching."""

    def __init__(self, config: LLMConfig | None = None):
        self.config = config or LLMConfig.from_env()
        self._client: LLMClient | None = None

    @property
    def client(self) -> LLMClient:
        if self._client is None:
            self._client = LLMClient.create(self.config)
        return self._client

    def switch(self, config: LLMConfig):
        self.config = config
        self._client = LLMClient.create(config)

    @property
    def cost_tracker(self) -> CostTracker:
        return self.client.cost_tracker

    async def chat(self, messages, tools=None) -> LLMResult:
        return await self.client.chat(messages, tools)

    async def chat_stream(self, messages, tools=None, on_token=None, on_think=None) -> LLMResult:
        return await self.client.chat_stream(messages, tools, on_token, on_think)
