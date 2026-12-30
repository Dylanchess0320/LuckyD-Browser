#!/usr/bin/env python3
"""
LuckyD Code — AI coding agent with streaming and rich terminal UI.

Usage:
  lucky-code                        Interactive REPL
  lucky-code "fix the bug"          One-shot
  lucky-code --model auto --thinking
"""

from __future__ import annotations

import asyncio
import contextlib
import getpass
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

# Ensure the coding-agent dir is on the path
AGENT_DIR = Path(__file__).parent
sys.path.insert(0, str(AGENT_DIR))

if sys.platform == "win32":
    with contextlib.suppress(Exception):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# Load .env FIRST -- it sets CODING_AGENT_PROVIDER / *_API_KEY that
# core/providers.py reads from os.environ. Importing config before any
# other module that pulls in providers guarantees the .env provider/key win.
import importlib as _importlib

import config as _config  # noqa: F401  (runs load_env() on import)
from config import PROJECT_DIR, get_config

# ── Lazy heavy imports (beast pass) ─────────────────────────────────────
# `agent` (httpx), `ui` (rich), `tools.registry`, etc. cost ~1.8s to import.
# Fast paths (--help, --version) must not pay that. Heavy modules are
# imported on first need and bound as module globals by _ensure_ui() /
# _ensure_all_heavy(). (PEP 562 module __getattr__ was tried first, but
# CPython's LOAD_GLOBAL never consults it for names used inside the
# module's own functions, so explicit ensure-calls are required.)
_HEAVY_SPECS = {
    "CodingAgent": ("agent", "CodingAgent"),
    "ApprovalHook": ("core.approval_hook", "ApprovalHook"),
    "AuditHook": ("core.audit_hook", "AuditHook"),
    "get_hooks": ("core.hooks", "get_hooks"),
    "register_plugin": ("core.hooks", "register_plugin"),
    "MCPManager": ("core.mcp_client", "MCPManager"),
    "run_exclusive": ("core.run_lock", "run_exclusive"),
    "get_session_store": ("core.session_store", "get_session_store"),
    "invalidate_cache": ("model_resolver", "invalidate_cache"),
    "resolve_model": ("model_resolver", "resolve_model"),
    "registry": ("tools.registry", "registry"),
    "ui": ("ui", "ui"),
}


def _ensure_heavy(*names: str) -> None:
    """Import heavy modules on first need; bind them as main globals.

    Membership in globals() is the cache check (not a separate set) so a
    name deleted by mock.patch's __exit__ is re-imported on next access.
    """
    for name in names:
        if name not in globals():
            module_name, attr_name = _HEAVY_SPECS[name]
            globals()[name] = getattr(_importlib.import_module(module_name), attr_name)


def _ensure_ui() -> None:
    """Ensure the rich UI is imported (providers/model commands need it)."""
    _ensure_heavy("ui")


def _ensure_all_heavy() -> None:
    """Ensure every heavy module is imported (agent/REPL path)."""
    _ensure_heavy(*_HEAVY_SPECS)


def __getattr__(name: str):
    """PEP 562: external attribute access (``main.ui``, ``from main import
    X``, ``mock.patch("main.X")``). Internal function bodies can't use
    this (CPython's LOAD_GLOBAL skips it) — they call _ensure_*() instead.
    """
    if name in _HEAVY_SPECS:
        _ensure_heavy(name)
        try:
            return globals()[name]
        except KeyError:
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from None
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


if TYPE_CHECKING:
    # Static-analysis mirror of _HEAVY_SPECS above. Never executed at
    # runtime (annotations are strings via __future__), so the fast paths
    # stay fast while ruff/mypy still resolve every name.
    from agent import CodingAgent
    from core.approval_hook import ApprovalHook
    from core.audit_hook import AuditHook
    from core.hooks import get_hooks, register_plugin
    from core.mcp_client import MCPManager
    from core.run_lock import run_exclusive
    from core.session_store import get_session_store
    from model_resolver import invalidate_cache, resolve_model
    from tools.registry import registry
    from ui import ui

_PROVIDER_DISPLAY_NAMES = {
    "deepseek": "DeepSeek",
    "openai": "OpenAI",
    "anthropic": "Anthropic",
    "google": "Google",
    "gemini": "Google Gemini",
    "ollama": "Ollama",
    "zai": "Z.ai",
    "groq": "Groq",
    "openrouter": "OpenRouter",
    "opencode": "OpenCode Zen",
    "opencode-go": "OpenCode Go",
    "clinepass": "ClinePass",
    "cline-usage": "Cline (usage)",
    "cline": "Cline (usage)",
    "xai": "xAI (Grok)",
    "moonshot": "Moonshot (Kimi)",
    "meta": "Meta (Muse)",
    "mistral": "Mistral AI",
}

# ── Cline model catalogs ───────────────────────────────────────────────
# Mirror of browser/browser_core/ai_bridge.py — keep the two in sync.
# The gateway HAS a public model list (GET https://api.cline.bot/api/v1/models,
# verified 2026-11-10: 448 models); the ClinePass table is the subscription
# docs table (updated 2026-10-30).

# ClinePass flat-subscription models — these work with a $0 (even negative)
# credit balance; usage counts against the subscription quota.
# Source: https://docs.cline.bot/getting-started/clinepass (2026-10-30 table).
_CLINEPASS_CATALOG = [
    "cline-pass/deepseek-v4.1-flash-1017",
    "cline-pass/deepseek-v4.1-flash",
    "cline-pass/mimo-v2.6-flash",
    "cline-pass/glm-5.3-flash",
    "cline-pass/minimax-m3.1-flash",
    "cline-pass/muse-spark-1.3-contributor",
    "cline-pass/minimax-m3",
    "cline-pass/mimo-v2.6-pro",
    "cline-pass/qwen3.7-plus",
    "cline-pass/deepseek-v4-pro",
    "cline-pass/glm-5.3",
    "cline-pass/kimi-k3.1-pro",
    "cline-pass/qwen3.8-max",
    "cline-pass/qwen3.7-max",
    "cline-pass/kimi-k3",
    # Legacy ids from the Sept 2026 catalog, KEPT 2026-11-10: the Oct 30
    # ClinePass docs table is a pricing reference, not a serving list, and
    # cline-pass/* ids cannot be verified against the gateway listing
    # (client-side namespace), so none is proven dead — Dylan's rule keeps
    # them offered. Keep in sync with browser_core/ai_bridge.py.
    "cline-pass/kimi-k2.7-code",
    "cline-pass/kimi-k2.6",
    "cline-pass/deepseek-v4-flash",
    "cline-pass/mimo-v2.5",
    "cline-pass/mimo-v2.5-pro",
    "cline-pass/glm-5.2",
]

# Cline Usage (credit-billed / free tier) — same gateway, usage-based billing.
# Free-tier models work at $0.00 but are rate-limited; credit models deduct
# from your Cline Credits balance.
# Sources: live GET https://api.cline.bot/api/v1/models (448 models,
# 2026-11-10) + ClinePass docs reference pricing (2026-10-30).
# 2026-10-22: live-probe audit pruned the free tier — see _CLINE_USAGE_FREE_TIER.
# 10.8.8 (2026-11-10): the 10.7.5 paid-removal is REVERSED — Dylan: paid
# models go back in WITH their cost visible. Prices live in
# browser/browser_core/ai_bridge.py _MODEL_PRICES; the sidebar shows them.
_CLINE_USAGE_CATALOG = [
    # ── Free tier (rate-limited, $0.00 — needs non-negative credit balance)
    "minimax/minimax-m2.5",
    "deepseek/deepseek-r1",
    "google/gemini-2.5-flash",
    "z-ai/glm-5",
    "z-ai/glm-5.3-flash",
    "poolside/laguna-s-2.1:free",
    # ── Paid — Pareto frontier, cheapest first (verified live 2026-11-10)
    "meta/muse-ember",  # $0.10/$0.50 per 1M — AA 36, ~$0.14/task
    "deepseek/deepseek-v4.1-flash-1017",  # $0.15/$0.60 off-peak
    "deepseek/deepseek-v4.1-flash",  # $0.30/$1.20 peak
    "z-ai/glm-5.3",  # $1.40/$4.40
    "moonshotai/kimi-k3.1-pro",  # $2/$10 — AA 46
    "anthropic/claude-sonnet-5.5",  # $2/$10 — AA 56
    "openai/gpt-6.1-sol",  # $2/$10
    "google/gemini-4-argon",  # $2/$10
    "anthropic/claude-opus-5.5",  # $4/$20 — AA 58
    "meta/muse-wonder",  # $4/$20
    "openai/gpt-6-astra",  # $10/$50 — AA 57
]

# 10.8.3 audit (2026-10-22, live gateway probes with a real Cline session):
# deepseek/deepseek-chat, meta-llama/llama-3.2-3b-instruct, qwen/qwen3-8b and
# kwaipilot/kat-coder-pro were removed from the free tier — the gateway maps
# each to an upstream id that 404s ("model not found"; qwen3-8b was
# deprecated upstream 2026-10-09), so they could never work at $0. The six
# survivors all streamed real chunks in the same probe round. The free tier
# is an EXPLICIT set, never a positional slice of the catalog: slicing is
# what would silently promote credit-billed ids into "free" the next time
# an entry is removed.
_CLINE_USAGE_FREE_TIER = frozenset(
    {
        "minimax/minimax-m2.5",
        "deepseek/deepseek-r1",
        "google/gemini-2.5-flash",
        "z-ai/glm-5",
        "z-ai/glm-5.3-flash",
        "poolside/laguna-s-2.1:free",
    }
)

# ClinePass has no free-tier model — every ClinePass model counts against the
# flat-subscription quota.
_CLINEPASS_FREE_TIER: frozenset[str] = frozenset()

# OpenCode Go ($10/mo subscription at opencode.ai/inference/go) — curated
# coding models, cheapest/fastest first. Shares OPENCODE_API_KEY with Zen but
# has its own gateway + catalog. Keep in sync with
# browser/browser_core/ai_bridge.py (_OPENCODE_GO_CATALOG).
_OPENCODE_GO_CATALOG = [
    "deepseek-v4.1-flash",
    "deepseek-v4-pro",
    "glm-5.4",
    "glm-5.3",
    "glm-5.3-flash",
    "kimi-k3.1-pro",
    "kimi-k3",
    "minimax-m4",
    "minimax-m3",
    "qwen4-max",
    "qwen3.8-max",
    "qwen3.8-flash",
    "gpt-6-luna",
    "claude-haiku-5-5",
    "grok-4.7",
    "gemini-4-argon",
]

# Curated OpenRouter fallback used only when the live catalog has never been
# fetched (offline first run). The picker normally uses the full live roster
# from core.openrouter_catalog, which matches the browser sidebar.
_OPENROUTER_CURATED_MODELS = [
    "openrouter/free",
    "deepseek/deepseek-v4.1-flash-1017",
    "meta/muse-ember",
    "moonshotai/kimi-k3.1-pro",
    "anthropic/claude-sonnet-5.5",
    "openai/gpt-6.1-sol",
    "google/gemini-4-argon",
    "anthropic/claude-opus-5.5",
    "meta/muse-wonder",
]

# OpenCode Zen is keyed-only since 2026-09 (its $0 tier is gone) but back in
# the mesh as a paid provider. 10.8.8 (Dylan 2026-11-10): the FREE default is
# no longer Cline — Cline is stopping free credits. The default is Dylan's
# own model, Ollama luckyd:8b; the free rotation is OpenRouter free / Gemini
# / Groq, Cline last (see core/free_rotation.py + core/free_detection.py).
# Keep the Cline catalogs below in sync with browser/browser_core/ai_bridge.py.

# Aliases accepted in "/model <provider> <name>" on top of canonical names.
_PROVIDER_ALIASES = {
    "cline-pass": "clinepass",
    "cline": "cline-usage",
    "gemini": "google",
    # 10.8.8: the 9.8 "opencode" -> "cline-usage" alias is removed — Zen is
    # its own provider again, so "opencode" resolves to opencode itself.
}

# Provider prefixes for "/model <provider> <name>" direct switches and bare
# "/model <provider>" pickers -- one list for the REPL, the in-picker prompt,
# and the CLI `model` subcommand. They used to be three drifting copies,
# which is why opencode/opencode-go worked in one place and not another.
# Longest first so "opencode-go-glm" wins over "opencode-go" over
# "opencode", and the cline-* ids win over bare "cline".
_MODEL_PROVIDER_PREFIXES = (
    "opencode-go-glm",
    "cline-usage",
    "cline-pass",
    "opencode-go",
    "clinepass",
    "openrouter",
    "anthropic",
    "deepseek",
    "moonshot",
    "opencode",
    "minimax",
    "mistral",
    "google",
    "gemini",
    "ollama",
    "openai",
    "cline",
    "groq",
    "meta",
    "xai",
    "zai",
)


def _bare_provider_query(low: str) -> str | None:
    """Provider key for a bare ``/model <provider>`` query, else None.

    Accepts an optional ``list``/``all`` suffix (``openrouter list``) and
    resolves aliases (``cline`` -> ``cline-usage``, ``gemini`` -> ``google``).
    """
    bare = low.strip()
    for suffix in (" list", " all"):
        if bare.endswith(suffix):
            bare = bare[: -len(suffix)].strip()
            break
    if bare in _MODEL_PROVIDER_PREFIXES:
        return _PROVIDER_ALIASES.get(bare, bare)
    return None


def _provider_sections(sections: list[dict], pkey: str) -> list[dict]:
    """Only one provider's groups (free + paid) from catalog sections."""
    from core.providers import provider_key_from_label

    display = _PROVIDER_DISPLAY_NAMES.get(pkey, pkey)
    out: list[dict] = []
    for section in sections or []:
        groups = []
        for group in section.get("groups", []) or []:
            gkey = str(group.get("provider_key") or "").lower() or provider_key_from_label(
                str(group.get("provider", ""))
            )
            if gkey == pkey:
                groups.append(group)
        if groups:
            out.append(
                {
                    "tier": section.get("tier", "free"),
                    "label": f"{section.get('label', 'Models')} - {display}",
                    "groups": groups,
                }
            )
    return out


def _contributor_on() -> bool:
    """Contributor tier is opt-in only (see core/contributor.py)."""
    try:
        from core.contributor import contributor_enabled

        return contributor_enabled()
    except Exception:
        return (os.environ.get("LUCKYD_CONTRIBUTOR_TIER", "") or "").strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        )


def _is_contributor_model(model: str) -> bool:
    m = (model or "").strip().lower()
    return bool(m) and m.startswith("muse-spark") and "contributor" in m


_CONTRIBUTOR_MODELS = ["muse-spark-1.3-contributor"]


def _load_free_providers() -> dict:
    """Load free model catalog from browser/models/providers_config.json."""
    try:
        path = Path(__file__).parent / "browser" / "models" / "providers_config.json"
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data.get("ai_providers", {})
    except Exception:
        return {}


def _openrouter_live_models(live: bool = False) -> list[str]:
    """OpenRouter's live catalog (cached); empty when it has never loaded."""
    try:
        from core.openrouter_catalog import models as _or_models

        return [str(m) for m in _or_models(live=live) if str(m).strip()]
    except Exception:
        return []


def _openrouter_free_models(live: bool = False) -> list[str]:
    """All $0 OpenRouter models, pinned router first.

    Falls back to the curated providers_config.json free list when the live
    catalog is unavailable, so the free picker never loses OpenRouter.
    """
    ids = _openrouter_live_models(live)
    if ids:
        from core.openrouter_catalog import free_ids

        live_free = free_ids(ids)
        if live_free:
            return live_free
    pinfo = _load_free_providers().get("openrouter", {}) or {}
    models = [str(m) for m in (pinfo.get("free_models") or []) if str(m).strip()]
    if "openrouter/free" in models:
        models.remove("openrouter/free")
    return ["openrouter/free", *models]


def _openrouter_all_models(live: bool = False) -> list[str]:
    """Every OpenRouter model id, pinned router first, for the full picker."""
    ids = _openrouter_live_models(live)
    if not ids:
        return list(_OPENROUTER_CURATED_MODELS)
    from core.openrouter_catalog import paid_ids

    free = [m for m in ids if m == "openrouter/free" or m.lower().endswith(":free")]
    # Free ids first (router pinned), then the rest of the paid catalog.
    free_sorted = [m for m in ids if m == "openrouter/free"]
    free_sorted += sorted({m for m in free if m != "openrouter/free"}, key=str.lower)
    return free_sorted + paid_ids(ids)


def _is_free_provider_available(pid: str, pinfo: dict) -> bool:
    """Check if a provider's free models would actually work (key present or local)."""
    if pinfo.get("local"):
        # Ollama is always considered available — runs locally, no key needed
        return True
    env_key = pinfo.get("env_key")
    if not env_key:
        return False
    # For OpenRouter/Cline/etc, check if API key is set in current env
    # or if .env has it (via config.load_env which already ran)
    return bool(os.environ.get(env_key, "").strip())


def _build_free_groups(free_only: bool, cline_free: list[str], live: bool = False) -> list[dict]:
    # Build free groups from providers_config.json (single source of truth for $0 models)
    free_providers = _load_free_providers()
    # Providers with no $0 tier (e.g. keyed OpenCode Zen — restored to the
    # mesh 2026-09-21 but its keyless tier is gone) are excluded by the
    # free_tier flag check below, not by name.
    free_groups: list[dict] = []
    if free_providers:
        # Sort: available providers first, then alphabetically
        def _sort_key(item: tuple[str, dict]) -> tuple[int, str]:
            pid, pinfo = item
            available = _is_free_provider_available(pid, pinfo)
            return (0 if available else 1, pid)

        seen_models: set[str] = set()
        for pid, pinfo in sorted(free_providers.items(), key=_sort_key):
            models = pinfo.get("free_models", [])
            if pid == "openrouter":
                # The browser picker already uses OpenRouter's live roster;
                # Code now offers the same $0 models instead of a stale
                # hardcoded slice.
                models = _openrouter_free_models(live)
            if not models:
                continue
            # Only include free tier that is marked free_tier=true
            if not pinfo.get("free_tier"):
                continue
            # Deduplicate across providers — the Cline aliases (clinepass /
            # cline-usage) share one gateway, so the same model id must not be
            # listed twice.
            deduped = [m for m in models if m.lower() not in seen_models]
            # If >80% would be duplicates, this provider is an alias — skip it
            if pid == "openai" and len(deduped) < len(models) * 0.2:
                continue
            if not deduped:
                continue
            for m in deduped:
                seen_models.add(m.lower())
            # Contributor-tier models (prompts may be used for training) are
            # only listed after an explicit opt-in — never a silent default.
            if not _contributor_on():
                deduped = [m for m in deduped if not _is_contributor_model(m)]
                if not deduped:
                    continue
            # Also include Cline free tier inline if this is cline-usage alias (handled below)
            name = pinfo.get("name", pid)
            # Mark availability in provider label for UI: "✓" if key present
            available = _is_free_provider_available(pid, pinfo)
            label = f"{name} ✓" if available else f"{name} (needs {pinfo.get('env_key', 'key')})"
            # For free_only, skip providers where we'd need a missing key (except local)
            if free_only and not available:
                # still keep models in seen_models so they don't reappear elsewhere
                continue
            free_groups.append(
                {
                    "provider": label,
                    "models": deduped,
                    "provider_key": pid,
                }
            )
        # Fallback to hardcoded if config gave no groups (should not happen)
        if not free_groups:
            free_groups = [
                {
                    "provider": "Ollama ✓",
                    "models": ["luckyd:4b", "luckyd:8b", "luckyd:latest"],
                },
                {"provider": "Cline Usage (free tier) ✓", "models": cline_free},
            ]
    else:
        free_groups = [
            {"provider": "Ollama", "models": ["luckyd:4b", "luckyd:8b", "luckyd:latest"]},
            {"provider": "Cline Usage (free tier)", "models": cline_free},
        ]
    return free_groups


def _build_paid_groups(
    cline_paid: list[str], clinepass_paid: list[str], live: bool = False
) -> list[dict]:
    # 10.8.8 Pareto refresh (verified live 2026-11-10): GPT-6.1 Sol replaces
    # GPT-6 Sol, Sonnet 5.5 + Gemini 4 Argon join the $2/$10 tier, DeepSeek
    # V4.1 Flash replaces V4/V4-flash, OpenRouter lists the verified Pareto
    # ids. Superseded ids stay reachable by exact-id override.
    return [
        {
            "provider": "OpenAI",
            "models": ["gpt-6.1-sol", "gpt-6-astra"],
        },
        {
            "provider": "Anthropic",
            "models": [
                "claude-opus-5-5",
                "claude-sonnet-5.5",
                "claude-fable-5-1",
                "claude-sonnet-5",
            ],
        },
        {
            "provider": "Google Gemini",
            "models": [
                "gemini-4-argon",
                "gemini-3.8-flash",
                "gemini-3.5-flash",
                "gemini-3.5-flash-lite",
                "gemini-2.5-flash",
                "gemini-2.5-flash-lite",
            ],
        },
        {
            "provider": "DeepSeek",
            "models": ["deepseek-v4.1-flash-1017", "deepseek-v4.1-flash", "deepseek-v4-pro"],
        },
        {"provider": "Z.ai", "models": ["glm-5.3", "glm-5.3-flash"]},
        {
            # OpenCode Go subscription gateway (shares OPENCODE_API_KEY with
            # Zen). Paid only — never in the free rotation.
            "provider": "OpenCode Go (subscription)",
            "models": _OPENCODE_GO_CATALOG,
            "provider_key": "opencode-go",
        },
        {
            # Full live roster (free + paid), matching the browser picker.
            # Falls back to the curated Pareto list on a cold offline start.
            "provider": "OpenRouter (live catalog)",
            "models": _openrouter_all_models(live),
            "provider_key": "openrouter",
        },
        {
            "provider": "Cline Usage (Muse Spark)",
            "models": (["muse-spark-1.3"] + (_CONTRIBUTOR_MODELS if _contributor_on() else [])),
            "provider_key": "cline-usage",
        },
        {"provider": "ClinePass (subscription)", "models": clinepass_paid},
        {"provider": "Cline Usage (credit-billed)", "models": cline_paid},
    ]


def model_catalog(free_only: bool = False, live: bool = False) -> list[dict]:
    """Tiered model catalog for ui.show_models() and the web /api/models panel.

    Returns a list of sections, each with a cost ``tier`` ("free" | "paid"),
    a human ``label``, and ``groups`` of {provider, models}. Free covers local
    Ollama + all $0 models from browser/models/providers_config.json, and
    OpenRouter's live catalog (cached for 24 hours).

    ``live=True`` refreshes the OpenRouter catalog before building the list;
    the default never touches the network so tests and cold starts stay fast.

    When ``free_only`` is True, returns only the free tier — filtered to
    providers where the free models would actually work (API key present or
    local). This powers ``/model free`` for v9.7.
    """
    cline_free = [m for m in _CLINE_USAGE_CATALOG if m in _CLINE_USAGE_FREE_TIER]
    cline_paid = [m for m in _CLINE_USAGE_CATALOG if m not in _CLINE_USAGE_FREE_TIER]
    clinepass_paid = list(_CLINEPASS_CATALOG)

    free_groups = _build_free_groups(free_only, cline_free, live=live)

    free_section = {
        "tier": "free",
        "label": "Free — $0 ✓ = ready to use",
        "groups": free_groups,
    }
    if free_only:
        return [free_section]

    paid_groups = _build_paid_groups(cline_paid, clinepass_paid, live=live)

    return [
        free_section,
        {
            "tier": "paid",
            "label": "Paid — costs money",
            "groups": paid_groups,
        },
    ]


def _cline_model_entries() -> list[tuple[str, str]]:
    """(provider, full model id) for every curated Cline gateway model."""
    return [("clinepass", m) for m in _CLINEPASS_CATALOG] + [
        ("cline-usage", m) for m in _CLINE_USAGE_CATALOG
    ]


def _match_cline_model(desired: str) -> tuple[str, str] | None:
    """Resolve a partial model name against the Cline catalogs.

    Returns (provider, full_model_id) on a confident match. On ambiguity or
    no match, prints the reason and returns None — never guesses a provider.
    """
    _ensure_ui()
    desired = desired.strip().lower()
    entries = _cline_model_entries()

    exact = [e for e in entries if e[1].lower() == desired]
    if exact:
        return exact[0]

    suffix = [e for e in entries if e[1].lower().endswith("/" + desired)]
    if len(suffix) == 1:
        return suffix[0]
    candidates = suffix

    if not candidates:
        candidates = [e for e in entries if desired in e[1].lower()]

    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) > 1:
        ui.warn(f"Ambiguous model: {desired}  ->  matches:")
        for _p, m in candidates:
            print(f"  {m}")
        print("  Re-run with the full id, e.g. /model " + candidates[0][1])
        return None

    ui.warn(f"Unknown model: {desired}")
    print("  Pick from /model (no args), or force any model with:")
    print("    /model <provider> <name>   e.g. /model cline-usage openai/gpt-4o")
    print("  Providers: openai, anthropic, google, ollama, deepseek, zai,")
    print("             openrouter, opencode / opencode-go (OpenCode subscriptions),")
    print("             clinepass (subscription), cline-usage (free/credits)")
    return None


# ── Free-model fuzzy matching (Cline-style picker) ─────────────────────


def _free_entries(live: bool = False) -> list[tuple[str, str]]:
    """Every free model that actually works: (provider, model_id).

    Aggregates browser/models/providers_config.json + Cline free tier.
    Deduplicated by model id (first provider wins). This is the single
    source of truth for ``/model <fuzzy>``. ``live=True`` refreshes the
    OpenRouter free roster first (same catalog the browser picker shows).
    """
    seen: set[str] = set()
    entries: list[tuple[str, str]] = []
    # 1) providers_config.json (clinepass, cline-usage, openrouter, groq, zai,
    #    ollama… — OpenCode Zen is keyed-only since 2026-09 so the free_tier
    #    flag below filters it out here too)
    try:
        free_providers = _load_free_providers()
        for pid, pinfo in free_providers.items():
            if not pinfo.get("free_tier"):
                continue
            models = pinfo.get("free_models", [])
            if pid == "openrouter":
                models = _openrouter_free_models(live)
            for mid in models:
                key = mid.lower()
                if key in seen:
                    continue
                seen.add(key)
                entries.append((pid, str(mid)))
    except Exception:
        pass
    # 2) Cline Usage free tier (same gateway as ClinePass but $0) — also the
    #    fallback catalog when providers_config.json is missing/corrupt.
    for mid in _CLINE_USAGE_CATALOG:
        if mid in _CLINE_USAGE_FREE_TIER and mid.lower() not in seen:
            seen.add(mid.lower())
            entries.append(("cline-usage", mid))
    return entries


# Fuzzy scoring extracted to core.fuzzy_match (pure stdlib); only the
# entries matcher is used here (via _fuzzy_match_free below).
from core.fuzzy_match import fuzzy_match_entries as _fuzzy_match_entries


def _fuzzy_match_free(
    query: str, limit: int = 8, live: bool = False
) -> list[tuple[str, str, float]]:
    """Ranked free-model matches for query. Returns [(provider, model, score)...] sorted desc."""
    return _fuzzy_match_entries(query, _free_entries(live=live), limit=limit)


def _handle_no_free_candidates(query: str) -> None:
    _ensure_ui()
    ui.warn(f"No free model matches '{query}'")
    # Suggest closest 3
    all_free = _free_entries()
    import difflib as _dif

    names = [mid for _, mid in all_free]
    close = _dif.get_close_matches(query, names, n=3, cutoff=0.45)
    if close:
        print("  Did you mean:")
        for c in close:
            print(f"    {c}  →  /model {c}")
    print("  Run /model to browse all free models.")


def _get_high_confidence_free_match(
    candidates: list[tuple[str, str, float]],
) -> tuple[str, str] | None:
    # Exact match (100.0) always wins immediately.
    top_score = candidates[0][2]
    if top_score >= 99.0:
        return candidates[0][0], candidates[0][1]
    # High-confidence single winner: score gap + absolute threshold
    second_score = candidates[1][2] if len(candidates) > 1 else 0.0
    if top_score >= 84.0 and (top_score - second_score) >= 12.0:
        return candidates[0][0], candidates[0][1]
    # Exact substring uniqueness at top
    if top_score >= 76.0 and len([c for c in candidates if c[2] >= 70.0]) == 1:
        return candidates[0][0], candidates[0][1]
    return None


def _show_ambiguous_free_matches(query: str, candidates: list[tuple[str, str, float]]) -> None:
    _ensure_ui()
    # Ambiguous — show top 5 in a compact table
    top = candidates[:5]
    ui.warn(f"Multiple matches for '{query}':")
    try:
        from rich import box as _box
        from rich.table import Table as _Table

        if ui.rich:
            t = _Table(
                box=_box.ROUNDED,
                show_header=True,
                header_style="dim",
                border_style="dim",
                padding=(0, 1),
            )
            t.add_column("#", justify="right", style="dim", width=3)
            t.add_column("Model", style="cyan")
            t.add_column("Provider", style="white")
            t.add_column("Score", justify="right", style="dim", width=6)
            for i, (prov, mid, sc) in enumerate(top, 1):
                t.add_row(str(i), mid, prov, f"{sc:.0f}")
            if ui._console is not None:
                ui._console.print(t)
        else:
            raise ImportError
    except Exception:
        for i, (prov, mid, sc) in enumerate(top, 1):
            print(f"  {i}. {mid:<36} {prov}  ({sc:.0f})")
    print(f"  Pick one: /model {top[0][1]}  or  /model 1  (number from list above)")


def _resolve_free_query(
    query: str, live: bool = False, warn_missing: bool = True
) -> tuple[str, str] | None:
    """Fuzzy-resolve query to a single free model. On ambiguity shows a picker.

    Returns (provider, model) on a confident match, otherwise None after
    printing disambiguation. Never guesses. ``warn_missing=False`` keeps a
    caller that falls through to the paid OpenRouter catalog quiet.
    """
    candidates = _fuzzy_match_free(query, limit=8, live=live)
    if not candidates:
        if warn_missing:
            _handle_no_free_candidates(query)
        return None

    match = _get_high_confidence_free_match(candidates)
    if match:
        return match

    if len(candidates) == 1:
        return candidates[0][0], candidates[0][1]

    _show_ambiguous_free_matches(query, candidates)
    # If exactly 2-3 and scores close, don't auto-pick — let user choose
    return None


def _openrouter_entries(live: bool = False) -> list[tuple[str, str]]:
    """(openrouter, model_id) for every model in the live catalog."""
    return [("openrouter", m) for m in _openrouter_all_models(live)]


def _resolve_openrouter_query(query: str, live: bool = True) -> tuple[str, str] | None:
    """Fuzzy-resolve a query against the full live OpenRouter catalog."""
    candidates = _fuzzy_match_entries(query, _openrouter_entries(live), limit=8)
    if not candidates:
        return None
    match = _get_high_confidence_free_match(candidates)
    if match:
        return match
    if len(candidates) == 1:
        return candidates[0][0], candidates[0][1]
    _show_ambiguous_free_matches(query, candidates)
    return None


_API_KEY_PROVIDER_ALIASES = {
    "claude": "anthropic",
    "gpt": "openai",
    "glm": "zai",
    "kimi": "moonshot",
    "grok": "xai",
    "muse": "meta",
}


def _api_key_target(provider: str) -> tuple[str, str, str] | None:
    """Resolve a provider name to (id, env var, display name).

    Built-in providers come from ``core.providers.PROVIDER_DEFAULTS``; custom
    providers use their stored ``api_key_env``.  Returns None when unknown.
    """
    from core.providers import PROVIDER_DEFAULTS, PROVIDER_NAMES, normalize_provider_id

    raw = (provider or "").strip().lower()
    pid = normalize_provider_id(_API_KEY_PROVIDER_ALIASES.get(raw, raw))
    defaults = PROVIDER_DEFAULTS.get(pid)
    if defaults is not None:
        return pid, str(defaults.get("env_key") or ""), PROVIDER_NAMES.get(pid, pid)
    try:
        from core.custom_providers import get_provider

        custom = get_provider(pid)
        if custom is not None:
            return custom.id, (custom.api_key_env or "").strip(), custom.name or custom.id
    except Exception:
        pass
    return None


def _save_env_values(values: dict[str, str]) -> Path:
    """Write values to the active .env atomically, preserving comments.

    A frozen install writes ``%LOCALAPPDATA%/LuckyDBrowser/.env`` (see
    ``config.ENV_FILE``), so keys and model choices survive installer
    upgrades; a source checkout writes its repo ``.env``.  Values also go into
    ``os.environ`` immediately, so the running session can use them without a
    restart.
    """
    from config import ENV_FILE

    lines = ENV_FILE.read_text(encoding="utf-8-sig").splitlines() if ENV_FILE.exists() else []
    for key, value in values.items():
        lines = _set_env_key(lines, key, value)
    ENV_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = ENV_FILE.with_name(ENV_FILE.name + ".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tmp.replace(ENV_FILE)
    for key, value in values.items():
        os.environ[key] = value
    return ENV_FILE


def _remove_env_key(key: str) -> bool:
    """Delete ``key=...`` from the active .env. Returns True when removed."""
    from config import ENV_FILE

    os.environ.pop(key, None)
    if not ENV_FILE.exists():
        return False
    lines = ENV_FILE.read_text(encoding="utf-8-sig").splitlines()
    prefix = key + "="
    kept = [
        line
        for line in lines
        if not (line.strip().startswith(prefix) and not line.lstrip().startswith("#"))
    ]
    if len(kept) == len(lines):
        return False
    tmp = ENV_FILE.with_name(ENV_FILE.name + ".tmp")
    tmp.write_text("\n".join(kept) + "\n", encoding="utf-8")
    tmp.replace(ENV_FILE)
    return True


def _masked_secret_prompt(label: str) -> str:
    """Read a secret without echoing it. Empty string means cancelled."""
    import getpass

    try:
        return getpass.getpass(label).strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return ""
    except Exception:
        # Some embedded consoles do not implement getpass; fall back to a
        # normal read rather than crashing the REPL.
        print(label, end="", flush=True)
        try:
            return sys.stdin.readline().strip()
        except (EOFError, KeyboardInterrupt):
            return ""


def _api_key_rows() -> list[tuple[str, str, str, str]]:
    """(provider id, name, env var, status) for the /apikey table."""
    from core.providers import list_providers

    pairs = _read_env_pairs()
    rows: list[tuple[str, str, str, str]] = []
    for entry in list_providers():
        env_key = str(entry.get("env_key") or "")
        pid = str(entry.get("id") or "")
        name = str(entry.get("name") or pid)
        if not env_key:
            status = "local - no key"
        elif (pairs.get(env_key) or os.environ.get(env_key, "")).strip():
            status = "set"
        elif entry.get("key_present"):
            status = "session"
        else:
            status = "missing"
        rows.append((pid, name, env_key or "-", status))
    return rows


def _show_api_keys() -> None:
    _ensure_ui()
    from config import ENV_FILE

    rows = _api_key_rows()
    try:
        cur_model, cur_provider = _current_model_and_provider()
    except Exception:
        cur_model, cur_provider = "", ""
    lines = [
        f"**API keys** - saved to `{ENV_FILE}`",
        f"Active: `{cur_provider or '?'}` / `{cur_model or '?'}`",
        "",
        "| Provider | Key variable | Status |",
        "| --- | --- | --- |",
    ]
    for pid, _name, env_key, status in rows:
        lines.append(f"| `{pid}` | `{env_key}` | {status} |")
    lines += [
        "",
        "Paste a key (hidden input, saved + enabled): `/apikey <provider>`",
        "One-shot paste: `/apikey <provider> <key>`",
        "Save without switching: `/apikey <provider> --keep`",
        "Remove: `/apikey remove <provider>`",
    ]
    ui.markdown("\n".join(lines))


def _remove_api_key(provider_arg: str) -> None:
    _ensure_ui()
    from config import ENV_FILE

    target = _api_key_target(provider_arg)
    if target is None:
        ui.warn(f"Unknown provider: {provider_arg}. Run /apikey to see providers.")
        return
    pid, env_key, name = target
    if not env_key:
        ui.info(f"{name} does not use an API key.")
        return
    removed = _remove_env_key(env_key)
    if removed:
        ui.success(f"Removed {env_key} from {ENV_FILE}.")
    else:
        ui.warn(f"{env_key} was not saved in {ENV_FILE} - nothing to remove.")
    if env_key == "CLINEPASS_API_KEY":
        ui.info("That key is shared by ClinePass and Cline Usage.")
    try:
        from core.providers import resolve_provider_config

        active = str(resolve_provider_config().get("provider") or "")
    except Exception:
        active = ""
    if active == pid:
        ui.warn(f"{name} is the active provider - pick another with /model or paste a new key.")


def _activate_provider_env(pid: str) -> bool:
    """Persist CODING_AGENT_PROVIDER + its default model (no live agent)."""
    from core.providers import PROVIDER_DEFAULTS

    defaults = PROVIDER_DEFAULTS.get(pid)
    if defaults is None:
        return False
    env_model = str(defaults.get("env_model") or "")
    model = (os.environ.get(env_model, "") if env_model else "").strip()
    model = model or str(defaults.get("default_model") or "")
    values = {"CODING_AGENT_PROVIDER": pid}
    if env_model and model:
        values[env_model] = model
    _save_env_values(values)
    return True


def _handle_apikey_command(agent, raw: str) -> None:
    """``/apikey`` - paste, save and enable provider API keys."""
    _ensure_ui()
    raw_tokens = raw[1:].strip().split()
    cmd_tokens = [
        t for t in raw_tokens[1:] if t.lower() not in ("--keep", "keep", "--no-switch", "no-switch")
    ]
    keep = len(cmd_tokens) < len(raw_tokens[1:])
    if not cmd_tokens or cmd_tokens[0].lower() in ("list", "show", "status"):
        _show_api_keys()
        return
    if cmd_tokens[0].lower() in ("remove", "delete", "unset", "clear"):
        if len(cmd_tokens) < 2:
            ui.warn("Usage: /apikey remove <provider>")
            return
        _remove_api_key(cmd_tokens[1])
        return

    provider_arg = cmd_tokens[0]
    key = cmd_tokens[1].strip().strip('"').strip("'") if len(cmd_tokens) > 1 else ""

    target = _api_key_target(provider_arg)
    if target is None:
        ui.warn(f"Unknown provider: {provider_arg}. Run /apikey to see providers.")
        return
    pid, env_key, name = target
    if not env_key:
        if pid == "ollama":
            ui.info("Ollama runs locally and needs no API key.")
        else:
            ui.warn(f"{name} has no API key variable configured.")
        return

    if not key:
        if not sys.stdin.isatty():
            ui.warn("Paste the key in the same command: /apikey <provider> <key>")
            return
        print()
        ui.info(f"Paste the {name} API key below. Input is hidden; Enter alone cancels.")
        key = _masked_secret_prompt(f"  {env_key}: ")
        if not key:
            ui.info("Cancelled - no key saved.")
            return
    if len(key) < 8 or any(ch.isspace() for ch in key):
        ui.warn("That does not look like an API key (too short or contains spaces). Nothing saved.")
        return

    try:
        path = _save_env_values({env_key: key})
    except OSError as exc:
        ui.error(f"Could not save {env_key}: {exc}")
        return
    ui.success(f"Saved {env_key} to {path}")

    if keep:
        ui.info(f"{name} key saved. Current provider unchanged - /model {pid} to use it.")
        return
    from core.providers import PROVIDER_DEFAULTS

    if pid not in PROVIDER_DEFAULTS:
        ui.info(
            f"{name} key saved. Activate the custom provider with "
            f"`lucky-code custom-provider use {pid}`."
        )
        return
    _switch_model(agent, provider=pid)


def _prompt_and_save_api_key(env_var: str, provider_name: str) -> str:
    """Interactively prompt the user for an API key and persist it to .env."""
    _ensure_ui()
    ui.warn(f"No API key found for {provider_name}.")
    print(f"  Paste your {provider_name} API key below (input hidden, Enter to cancel):")
    key = _masked_secret_prompt(f"  {env_var}: ")
    if not key:
        ui.error("No key provided -- cannot continue without an API key.")
        sys.exit(1)

    try:
        env_path = _save_env_values({env_var: key})
    except OSError as exc:
        ui.error(f"Could not save {env_var}: {exc}")
        sys.exit(1)
    ui.success(f"Saved {env_var} to {env_path}  (available now -- no restart needed)")
    return key


def _resolve_provider(provider_hint: str | None, model_name: str) -> dict | None:
    """Build an LLMConfig for the requested provider+model.

    If a required API key is missing and we are in an interactive terminal,
    the user will be prompted to enter one.
    """
    _ensure_ui()
    cfg = get_config()

    # Single source of truth for provider env vars, base URLs and defaults.
    # The old hand-written map silently left OpenRouter's base URL empty, so
    # "/model openrouter <id>" could never work.
    from core.providers import PROVIDER_DEFAULTS, normalize_provider_id

    provider = normalize_provider_id(provider_hint)
    defaults = PROVIDER_DEFAULTS.get(provider) if provider else None

    if provider and defaults:
        env_key = defaults.get("env_key")
        env_base = str(defaults.get("env_base") or "")
        env_model = str(defaults.get("env_model") or "")
        default_base = str(defaults.get("default_base") or "")
        default_model = str(defaults.get("default_model") or "")
        api_key = os.environ.get(env_key, "") if env_key else ""
        # ClinePass: no key set -> try the logged-in Cline CLI session before
        # ever prompting for a raw API key (mirrors core/providers.py).
        if provider in ("clinepass", "cline-usage") and not api_key:
            try:
                from pathlib import Path as _Path

                try:
                    import cline_session
                except ImportError:
                    bc = str(_Path(__file__).resolve().parent / "browser" / "browser_core")
                    if bc not in sys.path:
                        sys.path.insert(0, bc)
                    import cline_session
                api_key = cline_session.fresh_token()
            except Exception as exc:
                ui.warn(f"ClinePass session unavailable ({exc}).")
        # If a key-required provider is still missing a key, prompt interactively
        if env_key and not api_key and sys.stdin.isatty():
            api_key = _prompt_and_save_api_key(
                env_key,
                _PROVIDER_DISPLAY_NAMES.get(provider, provider),
            )
        base_url = (os.environ.get(env_base, "") or "").strip() or default_base
        resolved_model = (
            model_name or (os.environ.get(env_model, "") or "").strip() or default_model
        )
        if not resolved_model:
            ui.warn(f"{provider} model name required. Try: /model {provider} <name>")
            return None
        return {
            "api_key": api_key,
            "base_url": base_url,
            "model": resolved_model,
            "provider": provider,
            "thinking": False,
        }

    if provider:
        # Custom providers (lucky-code custom-provider add ...) live outside
        # PROVIDER_DEFAULTS. Resolve them explicitly: an explicit provider
        # hint must never silently fall through to the DeepSeek default.
        try:
            from core.custom_providers import get_provider

            custom = get_provider(provider)
        except Exception:
            custom = None
        if custom is not None:
            resolved_model = model_name or (custom.models[0] if custom.models else "")
            if not resolved_model:
                ui.warn(f"{provider} model name required. Try: /model {provider} <name>")
                return None
            return {
                "api_key": (os.environ.get(custom.api_key_env, "") if custom.api_key_env else ""),
                "base_url": custom.base_url,
                "model": resolved_model,
                "provider": custom.id,
                "thinking": False,
            }
        ui.warn(f"Unknown provider: {provider}. Run: lucky-code providers")
        return None

    # No provider hint -- try to detect from model name itself
    model_lower = (model_name or "").lower()
    for p in ("openai", "anthropic", "google", "ollama"):
        if model_lower.startswith(p):
            return _resolve_provider(p, model_name[len(p) + 1 :].strip())

    # Default: DeepSeek current config
    api_key = os.environ.get("DEEPSEEK_API_KEY") or os.environ.get("CODING_AGENT_API_KEY", "")
    if not api_key and sys.stdin.isatty():
        api_key = _prompt_and_save_api_key("DEEPSEEK_API_KEY", "DeepSeek")
    return {
        "api_key": api_key,
        "base_url": cfg.get("base_url", "https://api.deepseek.com/v1"),
        "model": model_name or cfg.get("model", "deepseek-v4"),
        "provider": "deepseek",
        "thinking": cfg.get("thinking", False),
    }


def _apply_model_to_agent(agent, new_cfg: dict, provider: str, model: str) -> None:
    """Update the agent via its public API (no poking at internals)."""
    from llm import LLMConfig

    agent.switch_provider(
        LLMConfig(
            api_key=new_cfg["api_key"],
            base_url=new_cfg["base_url"],
            model=model,
            temperature=agent.temperature,
            max_tokens=agent.max_tokens,
            provider=provider,
            thinking=new_cfg.get("thinking", False),
        )
    )


def _update_ui_for_model(agent, model: str) -> None:
    """Update the UI session info with the new model."""
    _ensure_ui()
    ui.set_session_info(
        project_name=(
            agent._project_info.name
            if agent._project_info and not agent._project_info.is_empty()
            else ""
        ),
        provider=agent.provider_name,
        model=model,
    )


def _switch_model(agent, provider: str | None = None, model_name: str = ""):
    """Switch agent to a new provider and/or model at runtime."""
    _ensure_ui()
    new_cfg = _resolve_provider(provider, model_name)
    if not new_cfg:
        return

    provider = new_cfg["provider"]
    model = new_cfg["model"]

    _apply_model_to_agent(agent, new_cfg, provider, model)
    _update_ui_for_model(agent, model)

    _persist_model_selection(provider, model)
    # 10.5: a /model switch re-points the live answering pair immediately
    # (the REPL prompt reads it — never guess).
    try:
        from core.free_rotation import set_active_pair

        set_active_pair(provider, model)
    except Exception:
        pass
    ui.success(f"Switched to {agent.provider_name} / {model}")


def _persist_model_selection(provider: str, model: str) -> None:
    """Persist an interactive ``/model`` switch for the next agent launch.

    Each terminal agent runs ``main.py`` from its own checkout, so writing
    that checkout's ``.env`` keeps Agent 1 and Agent 2 independent while the
    newly selected model is already active in the current request loop.
    """
    _ensure_ui()
    from config import ENV_FILE

    provider = str(provider or "").strip().lower()
    model = str(model or "").strip()
    env_key = {
        "openai": "OPENAI_MODEL",
        "anthropic": "ANTHROPIC_MODEL",
        "google": "GOOGLE_MODEL",
        "ollama": "OLLAMA_MODEL",
        "deepseek": "CODING_AGENT_MODEL",
        "zai": "ZAI_MODEL",
        "groq": "GROQ_MODEL",
        "openrouter": "OPENROUTER_MODEL",
        "opencode": "OPENCODE_MODEL",
        "opencode-go": "OPENCODE_GO_MODEL",
        "clinepass": "CLINEPASS_MODEL",
        "cline-usage": "CLINE_USAGE_MODEL",
        "minimax": "MINIMAX_MODEL",
        "xai": "XAI_MODEL",
        "moonshot": "MOONSHOT_MODEL",
        "meta": "META_MODEL",
        "mistral": "MISTRAL_MODEL",
    }.get(provider, "CODING_AGENT_MODEL")
    if not model:
        return
    try:
        lines = ENV_FILE.read_text(encoding="utf-8-sig").splitlines() if ENV_FILE.exists() else []
        values = {"CODING_AGENT_PROVIDER": provider, env_key: model}
        pending = set(values)
        rewritten = []
        for line in lines:
            key = (
                line.split("=", 1)[0].strip()
                if "=" in line and not line.lstrip().startswith("#")
                else ""
            )
            if key in values:
                rewritten.append(f"{key}={values[key]}")
                pending.discard(key)
            else:
                rewritten.append(line)
        if pending:
            if rewritten and rewritten[-1].strip():
                rewritten.append("")
            rewritten.extend(f"{key}={values[key]}" for key in sorted(pending))
        ENV_FILE.write_text("\n".join(rewritten) + "\n", encoding="utf-8")
        os.environ.update(values)
    except OSError as exc:
        ui.warn(f"Model switched for this session, but could not save it: {exc}")


# ── Slash commands ────────────────────────────────────────────────────

# ── Approval callback ───────────────────────────────────────────────


# Re-exported from core.approval_box (extracted for testability); kept here
# so existing callers/tests referencing main._render_approval_box still work.
from core.approval_box import render_approval_box as _render_approval_box


def _console_approval(request):
    """Prompt user for tool approval in REPL. Returns ToolApprovalResult.

    Note: When using the interactive REPL, type your response when you see the box below.
    For non-interactive use, approvals follow the trust policy (the legacy
    --auto-approve / CODING_AGENT_AUTO_APPROVE=1 blanket bypass is inert since 6.1).
    """
    _ensure_all_heavy()
    from core.types import ToolApprovalResult, ToolPermissionLevel

    preview = request.tool_args.get("command", request.tool_name)[:120]
    print(_render_approval_box(request.tool_name, preview))
    sys.stdout.flush()
    ans = sys.stdin.readline().strip().lower() or "n"
    if ans == "a":
        for p in get_hooks().before_tool:
            # before_tool holds bound methods, not hook objects: unwrap
            # __self__ or hasattr(p, "set_permission") is always False
            # and "always allow" silently never registered.
            target = getattr(p, "__self__", p)
            if hasattr(target, "set_permission"):
                target.set_permission(request.tool_name, ToolPermissionLevel.ALWAYS_ALLOW)
                break
        print("  > Tool auto-approved for future calls")
        return ToolApprovalResult(approved=True, reason="always allow")
    if ans in ("y", "yes"):
        return ToolApprovalResult(approved=True)
    print("  > Tool execution denied.")
    return ToolApprovalResult(approved=False, reason="denied by user")


async def handle_model_command(agent: CodingAgent, cmd: str) -> bool:
    """Handle the /model slash command."""
    _ensure_all_heavy()
    # ── Professional free-model browser + fuzzy picker (Cline-style) ──
    # "/model"              → browse free catalog with numbers + interactive prompt
    # "/model free" / list  → same (explicit)
    # "/model all"          → full catalog (free + paid)
    # "/model 12"           → pick by number from free catalog
    # "/model <provider>"   -> that provider\'s catalog picker
    # "/model <provider> <name>" → direct provider switch
    # "/model <fuzzy>"      → fuzzy across all free models (e.g. nemotron, kimi, qwen, spark)
    raw = cmd[len("model") :].strip()
    low = raw.lower()

    def _flat_for_catalog(free_only: bool, live: bool = False) -> dict[int, tuple[str, str]]:
        """Build the same number→(provider,model) map that ui.show_models() uses."""
        from core.providers import provider_key_from_label

        sections = model_catalog(free_only=free_only, live=live)
        flat: dict[int, tuple[str, str]] = {}
        idx = 0
        for section in sections or []:
            for group in section.get("groups", []) or []:
                label = str(group.get("provider", ""))
                pkey = provider_key_from_label(label)
                if group.get("provider_key"):
                    pkey = str(group["provider_key"])
                for m in group.get("models", []) or []:
                    idx += 1
                    flat[idx] = (pkey, str(m))
        return flat

    async def _pick_from(sections: list[dict]) -> None:
        """Show a catalog and switch to the numbered/fuzzy pick."""
        flat = ui.show_models(
            sections,
            current_model=getattr(agent, "model", "") or "",
        )
        if not sys.stdin.isatty():
            return
        try:
            choice = await asyncio.to_thread(
                ui.prompt_text, "Select model (number / name, Enter to cancel)"
            )
        except Exception:
            choice = ""
        choice = (choice or "").strip()
        if not choice:
            return
        if choice.isdigit():
            hit = flat.get(int(choice))
            if hit:
                _switch_model(agent, provider=hit[0], model_name=hit[1])
            else:
                ui.warn(f"No model #{choice} — pick 1…{len(flat)}")
            return
        for p in _MODEL_PROVIDER_PREFIXES:
            if choice.lower().startswith(p + " "):
                _switch_model(
                    agent,
                    provider=_PROVIDER_ALIASES.get(p, p),
                    model_name=choice[len(p) + 1 :].strip(),
                )
                return
        hit = _resolve_free_query(choice, live=True, warn_missing=False)
        if hit is None:
            hit = _resolve_openrouter_query(choice, live=True)
        if hit is None:
            # Legacy exact Cline match (covers subscription picks like kimi-k3)
            hit = _match_cline_model(choice)
        if hit:
            _switch_model(agent, provider=hit[0], model_name=hit[1])

    # ── No args → browse free catalog + interactive picker
    if not raw:
        await _pick_from(model_catalog(free_only=True, live=True))
        return False

    # Explicit browse variants
    if low in (
        "free",
        "--free",
        "free --check",
        "--free --check",
        "list",
        "free list",
        "list free",
    ):
        await _pick_from(model_catalog(free_only=True, live=True))
        return False

    # "/model <provider>" -> that provider's catalog picker (free + paid)
    bare_provider = _bare_provider_query(low)
    if bare_provider:
        sections = _provider_sections(
            model_catalog(free_only=False, live=bare_provider == "openrouter"),
            bare_provider,
        )
        if sections:
            await _pick_from(sections)
        else:
            ui.warn(
                f"No catalog models for {bare_provider} -- "
                f"switch directly: /model {bare_provider} <model-name>"
            )
        return False

    if low in ("all", "paid", "free all", "all free", "show all", "full"):
        ui.show_models(
            model_catalog(free_only=False, live=True),
            current_model=getattr(agent, "model", "") or "",
        )
        ui.info(
            "Tip: /model <provider> for one provider's roster · "
            "/model <name> fuzzy-switches · /model free for free-only"
        )
        return False

    # Numeric pick without prior browse: "/model 12"
    if low.isdigit():
        flat = _flat_for_catalog(free_only=True, live=True)
        n = int(low)
        hit = flat.get(n)
        if hit:
            _switch_model(agent, provider=hit[0], model_name=hit[1])
        else:
            ui.warn(f"No model #{n} — run /model to see 1…{len(flat)}")
            # Show catalog to help
            ui.show_models(
                model_catalog(free_only=True, live=True),
                current_model=getattr(agent, "model", "") or "",
            )
        return False

    # Provider-prefixed direct switch: "/model cline kimi"
    provider = None
    desired = raw
    for p in _MODEL_PROVIDER_PREFIXES:
        if low.startswith(p + " "):
            provider = _PROVIDER_ALIASES.get(p, p)
            desired = raw[len(p) + 1 :].strip()
            break
    if provider:
        if provider == "openrouter" and desired:
            # Fuzzy-match the full live roster (paid and free), the same way
            # the browser picker does. Exact ids win immediately.
            hit_or = _resolve_openrouter_query(desired, live=True)
            if hit_or:
                _switch_model(agent, provider=hit_or[0], model_name=hit_or[1])
                return False
            if "/" in desired:
                # Exact id not in the cached roster (or the live fetch failed):
                # let OpenRouter decide rather than blocking a valid override.
                _switch_model(agent, provider="openrouter", model_name=desired)
                return False
            ui.warn(
                f"No OpenRouter model matches '{desired}'. "
                "Run /model openrouter to browse the live catalog."
            )
            return False
        _switch_model(agent, provider=provider, model_name=desired)
        return False

    # ── Fuzzy free-model resolve (the main Cline-style path) ──
    # "/model kimi" / "/model qwen" / "/model spark" etc.
    hit = _resolve_free_query(raw, live=True, warn_missing=False)
    if hit:
        _switch_model(agent, provider=hit[0], model_name=hit[1])
        return False
    # Any live OpenRouter model (paid included), then the legacy Cline catalog.
    hit_or = _resolve_openrouter_query(raw, live=True)
    if hit_or:
        _switch_model(agent, provider=hit_or[0], model_name=hit_or[1])
        return False
    hit2 = _match_cline_model(raw)
    if hit2:
        _switch_model(agent, provider=hit2[0], model_name=hit2[1])

    return False


def _handle_key_command(raw: str) -> None:
    """``/key [provider] [key]`` -- paste a provider key into the shared .env.

    Saves to %LOCALAPPDATA%/LuckyDBrowser/.env, the same file the browser AI
    assistant reads, so one paste connects both LuckyD Code and the browser.
    With no key argument the key is read with hidden input (never echoed or
    stored in shell history). ``/keys`` lists what is already saved.
    """
    _ensure_ui()
    from core import credentials

    body = raw[1:].strip()  # drop the leading '/'
    parts = body.split(None, 1)
    sub = parts[0].lower() if parts else ""
    rest = parts[1].strip() if len(parts) > 1 else ""

    if sub == "keys" or (sub == "key" and rest.lower() in ("list", "ls")):
        rows = credentials.configured()
        if not rows:
            ui.warn("No API keys saved yet. Run /key openrouter and paste one.")
            return
        ui.info("Providers with a saved API key:")
        for row in rows:
            note = f"  ({row['shared_label']})" if row.get("shared_label") else ""
            print(f"  {row['provider']:<12} {row['env_var']:<22} {row['masked']}{note}")
        print(f"  file: {credentials.user_env_path()}")
        return

    provider = ""
    key = ""
    if rest:
        pair = rest.split(None, 1)
        provider = pair[0]
        key = pair[1].strip() if len(pair) > 1 else ""
    else:
        ui.info("Providers that accept a key: " + ", ".join(credentials.key_providers()))
        provider = ui.prompt_text("Provider", default="openrouter")
    provider = (provider or "").strip()
    if not provider:
        ui.warn("Usage: /key <provider> [key]   ·   /keys to list saved keys")
        return
    if not key:
        label = credentials.provider_display(provider)
        print(f"  Paste the {label} API key (input hidden, Enter to cancel):")
        try:
            key = getpass.getpass("  key: ")
        except (KeyboardInterrupt, EOFError):
            ui.warn("Cancelled -- no key saved.")
            return

    result = credentials.set_api_key(provider, key)
    if result.get("ok"):
        ui.success(str(result.get("message", "Key saved.")))
        if result.get("verified") is not False:
            pid = result.get("provider", provider)
            ui.info(f"Use it now with /model {pid} (or restart) -- no .env editing needed.")
    else:
        ui.error(str(result.get("message", "Could not save the key.")))


async def handle_command(agent: CodingAgent, cmd: str) -> bool:
    """
    Handle a slash command. Returns True if the REPL should exit,
    False otherwise.
    """
    _ensure_all_heavy()
    raw = cmd  # original casing — /handoff note text is case-sensitive
    cmd = cmd[1:].strip().lower()  # strip leading '/'

    if cmd in ("q", "quit", "exit"):
        ui.goodbye()
        return True

    elif cmd in ("h", "help"):
        ui.show_help()

    elif cmd == "clear":
        agent.reset()
        # Also clear the terminal screen so you truly start fresh
        # (fixed argv — no shell, no injection surface; B605-safe).
        subprocess.run(["cmd", "/c", "cls"] if os.name == "nt" else ["clear"], check=False)
        project_name = (
            agent._project_info.name
            if agent._project_info and not agent._project_info.is_empty()
            else ""
        )
        ui.set_session_info(
            project_name=project_name,
            provider=agent.provider_name,
            model=getattr(agent, "model", "") or "",
        )
        ui.enhanced_banner()

    elif cmd == "history":
        ui.markdown(
            f"**Conversation:** {agent.conversation_id}\n**Turns:** {agent.turn_count}\n**Messages:** {len(agent.messages)}"
        )

    elif cmd == "tools":
        ui.show_tools(sorted(registry.list_tools()))

    elif cmd == "apikey" or cmd.startswith("apikey "):
        _handle_apikey_command(agent, raw)

    elif cmd == "memory":
        try:
            from memory.store import get_memory

            ui.markdown(get_memory().summarize())
        except Exception as e:
            ui.error(f"Memory error: {e}")

    elif cmd.startswith("model"):
        return await handle_model_command(agent, cmd)

    elif cmd.startswith("contributor"):
        # ── Contributor tier (explicit opt-in; never a silent default) ──
        from core.contributor import (
            CONTRIBUTOR_MODEL,
            CONTRIBUTOR_WARNING,
            contributor_enabled,
            contributor_models_enabled_only,
            set_contributor_enabled,
        )

        arg = cmd[len("contributor") :].strip().lower()
        if arg in ("on", "enable", "yes", "1", "true"):
            set_contributor_enabled(True)
            ui.warn(CONTRIBUTOR_WARNING)
            ui.success(
                f"Contributor tier enabled for this session and saved to .env "
                f"({CONTRIBUTOR_MODEL}: $0.10 in / $0.20 out, $0.002 cached)."
            )
            ui.info(
                "Run /model muse-spark-1.3-contributor to use it. /contributor off disables it."
            )
            return False
        if arg in ("off", "disable", "no", "0", "false"):
            set_contributor_enabled(False)
            ui.success("Contributor tier disabled — training-data models are hidden again.")
            return False
        state = "ON" if contributor_enabled() else "OFF"
        ui.markdown(
            f"**Contributor tier:** {state}\n\n"
            f"- Models: `{CONTRIBUTOR_MODEL}` (standard `muse-spark-1.3` is "
            f"$1.25 in / $4.25 out, $0.15 cached)\n"
            f"- Warning: {CONTRIBUTOR_WARNING}\n\n"
            "Turn it on with `/contributor on` (explicit opt-in only)."
        )
        vis = contributor_models_enabled_only([CONTRIBUTOR_MODEL])
        ui.info(f"Models currently offered: {', '.join(vis) if vis else 'none (hidden)'}")

    elif cmd in ("providers", "provider"):
        # ── Provider list (status, cost tier, current) ──
        from core.providers import list_providers

        ui.show_providers(list_providers())

    elif cmd in ("key", "keys") or cmd.startswith("key "):
        # Paste a provider API key into the shared per-user .env (10.9.2).
        # Parse from `raw`: `cmd` is lowercased, and keys are case-sensitive.
        _handle_key_command(raw)

    elif cmd == "refresh":
        invalidate_cache()
        _switch_model(agent, model_name="auto")
        ui.success(f"Cache cleared. Model: {agent.model}")

    elif cmd == "save":
        save_path = PROJECT_DIR / f"conversation_{agent.conversation_id}.json"
        save_path.write_text(json.dumps(agent.messages, indent=2, default=str))
        ui.success(f"Saved to: {save_path}")

    elif cmd == "cost" or cmd.startswith("cost "):
        parts = cmd.split()
        est_turns = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 10
        cur_model = getattr(agent, "model", "") or ""
        ui.markdown(
            f"{agent.cost_tracker.summary()}\n"
            f"{agent.cost_tracker.estimate_summary(model=cur_model, turns=est_turns)}"
        )

    elif cmd in ("doctor", "mesh-doctor"):
        _cli_doctor([])

    elif (
        cmd == "undo"
        or cmd.startswith("undo ")
        or cmd == "checkpoints"
        or cmd == "checkpoint"
        or cmd.startswith("checkpoint ")
    ):
        # ── Checkpoints / rewind (code-depth round: undo_to, diff and the
        # listing were manager features with NO command to reach them).
        #   /undo            undo the last file change
        #   /undo <id>       rewind everything back to that checkpoint
        #   /checkpoints     list this session's checkpoints
        #   /checkpoint diff [id]  show a checkpoint's unified diff
        from core.checkpoint import get_checkpoint_manager

        cm = get_checkpoint_manager()
        parts = cmd.split()

        if parts[0] == "checkpoints" or (
            parts[0] == "checkpoint" and (len(parts) == 1 or parts[1] == "list")
        ):
            rows = cm.list_checkpoints()
            if not rows:
                ui.info("No checkpoints this session — every agent Write/Edit records one.")
            else:
                lines = ["**Checkpoints** — rewind with `/undo <id>`:"]
                for row in rows:
                    name = Path(row["file"]).name if row.get("file") else "?"
                    lines.append(
                        f"  `{row['id']}`  {name}  "
                        f"({row.get('size_before', 0)}B → {row.get('size_after', 0)}B)"
                    )
                ui.markdown("\n".join(lines))

        elif parts[0] == "checkpoint" and len(parts) > 1 and parts[1] == "diff":
            target_id = parts[2] if len(parts) > 2 else None
            diff = cm.get_diff(target_id)
            if diff is None:
                ui.warn("No matching checkpoint to diff (see /checkpoints)")
            else:
                text = diff.diff_text or "(no textual changes)"
                if len(text) > 4000:
                    text = text[:4000] + "\n… [diff truncated]"
                ui.markdown(
                    f"**{diff.file_path}** ({diff.additions}+ / {diff.deletions}-)\n```diff\n{text}\n```"
                )

        elif len(parts) == 1:
            diff = cm.undo_last()
            if diff:
                adds = diff.additions
                dels = diff.deletions
                ui.success(f"Undid changes to {diff.file_path} ({adds}+ / {dels}-)")
            else:
                ui.warn("Nothing to undo")

        else:
            diffs = cm.undo_to(parts[1])
            if diffs:
                total_adds = sum(d.additions for d in diffs)
                total_dels = sum(d.deletions for d in diffs)
                ui.success(
                    f"Rewound {len(diffs)} later change(s) back to {parts[1]} "
                    f"— its own edit stays ({total_adds}+ / {total_dels}-)"
                )
            else:
                ui.warn(
                    f"No rewind happened — checkpoint '{parts[1]}' not found (see /checkpoints)"
                )

    elif cmd == "sessions":
        sessions = get_session_store().list(limit=10)
        if not sessions:
            ui.info("No saved sessions")
        else:
            parts = []
            for idx, s in enumerate(sessions, 1):
                sid = s.get("conversation_id", "?")
                ts = (s.get("updated_at") or "")[-19:] if s.get("updated_at") else "---"
                prev = (s.get("preview") or "")[:80]
                mod = s.get("model", "?")
                msgs = s.get("message_count", 0)
                parts.append(f"  {idx:>2}. {sid}  {ts}  {mod} ({msgs} msgs)  | {prev}")
            ui.markdown(
                "**Recent Sessions** (resume with `/resume <# | id | keyword>`):\n"
                + "\n".join(parts)
            )

    elif cmd.startswith("resume"):
        parts = cmd.split(maxsplit=1)
        sid = parts[1].strip() if len(parts) > 1 else "latest"
        store = get_session_store()
        if hasattr(store, "resolve"):
            sess, candidates = store.resolve(sid)
        else:
            sess = store.latest() if sid == "latest" else store.load(sid)
            candidates = []
        if sess:
            agent.restore_session(sess)
            prev = (sess.get("preview") or "")[:80]
            cid = sess.get("conversation_id", sid)
            n_msgs = sess.get("message_count", len(sess.get("messages", [])))
            ui.success(f"Resumed [{cid}] ({n_msgs} msgs): {prev}")
        elif candidates:
            lines = [f"Multiple sessions match '{sid}':"]
            for c in candidates[:5]:
                cid = c.get("conversation_id", "?")
                prev = (c.get("preview") or "")[:60]
                lines.append(f"  - `/resume {cid}` — {prev}")
            ui.warn("\n".join(lines))
        else:
            ui.error(f"Session not found: {sid}")

    elif cmd == "mcp":
        mgr = getattr(agent, "_mcp_manager", None)
        if mgr and mgr.is_connected:
            ui.markdown("**MCP Status**\n" + mgr.status_report())
        else:
            ui.warn("MCP not configured or no servers connected")

    elif cmd == "version":
        agent_version = os.environ.get("LUCKYD_AGENT_VERSION", "v11.3.4")
        agent_name = os.environ.get("LUCKYD_AGENT_NAME", "Agent 1")
        ui.info(f"LuckyD Code {agent_version} ({agent_name})")

    elif cmd == "handoff" or cmd.startswith("handoff "):
        # ── Shared Hub handoff note (slice 9) ──
        # /handoff          → show the latest note from any surface
        # /handoff <text>   → append a note (visible in Browser Chat)
        # The note text keeps its original casing: this function
        # lowercases `cmd`, so re-read it from the raw command line.
        from core.hub_handoff import read_latest, write_note

        text = raw[1:].strip()[len("handoff") :].strip()
        if not text:
            latest = read_latest()
            if latest:
                ui.markdown(f"**Handoff** ({latest.get('source', '?')}): {latest.get('text', '')}")
            else:
                ui.info("No handoff note yet — /handoff <text> leaves one for Chat.")
            return False
        ok, reason = write_note(text)
        if ok:
            ui.success("Handoff note saved — it shows in Browser Chat.")
        else:
            ui.warn(f"Could not save the handoff note: {reason}")
        return False

    elif cmd == "":
        pass  # Empty command

    else:
        # Discovered slash commands: slash_commands/*.md + built-ins from
        # core/slash_commands (9.7). Prompt-template commands (/init, /review,
        # discovered files) are fed back through the agent turn; /compact is
        # awaited directly since compaction is async.
        _slash_name = cmd.split()[0] if cmd.split() else ""
        try:
            if _slash_name == "compact":
                from core.compaction import maybe_compact

                try:
                    _compacted = await maybe_compact(agent)
                except Exception as e:
                    ui.error(f"Compaction failed: {e}")
                else:
                    ui.info("Context compacted." if _compacted else "No compaction needed yet.")
            else:
                from core import slash_commands as _slash

                _discovered = _slash.discover_commands()
                _handled, _response = _slash.handle_slash("/" + cmd, agent)
                if _slash_name in ("init", "review") or _slash_name in _discovered:
                    # Template command — run it as an agent turn.
                    agent.stream_callback = ui.stream_token
                    agent.think_callback = ui.stream_think_token
                    ui.start_streaming()
                    ui.start_spinner("working…")
                    try:
                        async with run_exclusive():
                            await agent.run(_response or "")
                    except Exception as e:
                        ui.error(f"Agent error: {e}")
                    finally:
                        ui.stop_spinner()
                        ui.end_streaming()
                elif _response:
                    ui.info(_response)
                else:
                    ui.warn(f"Unknown command: /{cmd}. Try /help")
        except Exception as e:
            ui.warn(f"Unknown command: /{cmd}. Try /help ({e})")

    return False


# ── Main application ──────────────────────────────────────────────────


async def _connect_mcp(agent: CodingAgent, verbose: bool = True) -> None:
    """Connect MCP servers and register their tools (fast no-op if unconfigured)."""
    _ensure_all_heavy()
    try:
        mcp_manager = getattr(agent, "_mcp_manager", None)
        if mcp_manager:
            n_srv = await mcp_manager.connect_all()
            if n_srv:
                from tools.mcp_tools import register_mcp_tools

                n_tools = await register_mcp_tools(mcp_manager)
                if verbose:
                    print(f"  [MCP] {n_srv} server(s), {n_tools} tool(s) registered")
    except Exception as e:
        if verbose:
            print(f"  [MCP] Connection: {e}")


async def run_one_shot(agent: CodingAgent, message: str) -> int:
    """Single query mode with streaming. Returns the process exit code."""
    _ensure_all_heavy()
    await _connect_mcp(agent)
    agent.stream_callback = ui.stream_token
    agent.think_callback = ui.stream_think_token
    ui.start_streaming()
    ui.start_spinner("working…")
    result = ""
    exit_code = 0
    try:
        # Shared run lock: never mutate shared state concurrently with a
        # scheduled run (or another process's interactive run).
        async with run_exclusive():
            result = await agent.run(message)
    except Exception as e:
        ui.error(f"Agent error: {e}")
        result = ""
        exit_code = 1
    finally:
        ui.stop_spinner()
        ui.end_streaming()
    if result and not ui.streamed_chars:
        ui.finish_response(result)
    ui.play_done_sound()
    if getattr(agent, "last_run_failed", False) is True:
        exit_code = 1
    return exit_code


def _emit_agent_event(payload: dict) -> None:
    """Write one JSON-line event and flush so editor clients stream live."""
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()


async def run_one_shot_json(agent: CodingAgent, message: str) -> int:
    """Single query mode -- clean JSON-line output for editor extensions.

    Returns the process exit code (1 when the agent run failed).
    """
    _ensure_all_heavy()
    await _connect_mcp(agent, verbose=False)
    agent.stream_callback = lambda token: _emit_agent_event({"type": "token", "text": token})
    agent.think_callback = lambda token: _emit_agent_event({"type": "thinking", "text": token})
    result = ""
    try:
        # Shared run lock (see run_one_shot): serialize with scheduled runs.
        async with run_exclusive():
            result = await agent.run(message)
    except Exception as e:
        _emit_agent_event({"type": "error", "text": str(e)})
        return 1
    finally:
        sys.stdout.flush()
    failed = getattr(agent, "last_run_failed", False) is True
    if result:
        kind = "error" if failed else "result"
        _emit_agent_event({"type": kind, "text": result[:100000]})
    _emit_agent_event({"type": "done"})
    return 1 if failed else 0


def _post_handoff_receipt(agent: CodingAgent) -> None:
    """Post the session-end receipt to the shared handoff note (slice 9).

    Best-effort and silent: a down Hub (or a session that did nothing)
    posts nothing and prints nothing.
    """
    try:
        from core.hub_handoff import session_end_note, write_note

        note = session_end_note(agent)
        if note:
            write_note(note)
    except Exception:
        pass


async def run_repl(agent: CodingAgent):
    """Interactive REPL with streaming and session info."""
    _ensure_all_heavy()

    # Connect MCP servers lazily in this event loop
    await _connect_mcp(agent)

    # Show enhanced banner with project info
    project_name = (
        agent._project_info.name
        if agent._project_info and not agent._project_info.is_empty()
        else ""
    )
    ui.set_session_info(
        project_name=project_name,
        provider=agent.provider_name,
        model=getattr(agent, "model", "") or "",
    )
    ui.enhanced_banner()
    # 10.5: seed the live answering pair + show the last-known-working pair.
    try:
        from core.free_rotation import set_active_pair

        set_active_pair(
            str(getattr(agent._provider_config, "provider", "") or ""),
            getattr(agent, "model", "") or "",
        )
    except Exception:
        pass
    try:
        from core.last_working import last_working_age_label, read_last_working

        _lw = read_last_working()
        if _lw is not None:
            print(f"  Last worked: {_lw.provider}/{_lw.model} ({last_working_age_label()})")
    except Exception:
        pass
    # 10.8.8: show the live-detected free rotation (one line) so a changed
    # pick is visible at startup, with its benchmark source. Cached only —
    # the background refresh in main() updates it for the next start.
    try:
        from core.free_detection import cached_detection

        _det = cached_detection()
        if _det is not None and _det.pairs:
            _chain = " → ".join(f"{p}/{m}" for p, m in _det.pairs)
            _bench = "live benchmarks" if _det.live_benchmarks else "benchmark snapshot"
            print(f"  Free rotation: {_chain} ({_bench})")
    except Exception:
        pass
    # Hub slice 9: show the latest shared handoff note at session start
    # so a note left in Browser Chat reaches this Code session. Silent
    # when there is no note or the Hub is down.
    try:
        from core.hub_handoff import read_latest

        _latest = read_latest()
        if _latest:
            _text = str(_latest.get("text", ""))
            if len(_text) > 120:
                _text = _text[:117] + "..."
            print(f"  [Hub] Handoff ({_latest.get('source', '?')}): {_text}")
    except Exception:
        pass

    while True:
        try:
            user_input = await asyncio.to_thread(ui.prompt)
        except (KeyboardInterrupt, EOFError):
            cost = agent.cost_tracker.summary() if hasattr(agent, "cost_tracker") else ""
            ui.goodbye(cost_summary=cost)
            _post_handoff_receipt(agent)
            break

        user_input = user_input.strip()
        if not user_input:
            continue

        # Slash commands
        if user_input.startswith("/"):
            should_exit = await handle_command(agent, user_input)
            if should_exit:
                cost = agent.cost_tracker.summary() if hasattr(agent, "cost_tracker") else ""
                ui.goodbye(cost_summary=cost)
                _post_handoff_receipt(agent)
                break
            continue

        # Normal message — stream response
        agent.stream_callback = ui.stream_token
        agent.think_callback = ui.stream_think_token
        ui.start_streaming()
        ui.start_spinner("working…")
        result = ""
        try:
            # Shared run lock (see run_one_shot): serialize with scheduled runs.
            async with run_exclusive():
                result = await agent.run(user_input)
        except Exception as e:
            ui.error(f"Agent error: {e}")
            result = ""
        finally:
            ui.stop_spinner()
            ui.end_streaming()
        if result and not ui.streamed_chars:
            ui.finish_response(result)
        ui.play_done_sound()
        # Live session meter (code-depth round): tokens / context % / cost,
        # printed after every turn — the same numbers /cost reports, but
        # continuously visible without asking.
        try:
            from core.session_meter import meter_line

            _meter = meter_line(agent)
            if _meter:
                ui.info(_meter)
        except Exception:
            pass


# ── "model" CLI subcommand ─────────────────────────────────────────────


def _read_env_pairs() -> dict:
    from config import ENV_FILE

    pairs = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            pairs[key.strip()] = val.strip().strip('"').strip("'")
    return pairs


def _current_model_and_provider() -> tuple[str, str]:
    from core.providers import PROVIDER_DEFAULTS

    pairs = _read_env_pairs()
    prov = pairs.get("CODING_AGENT_PROVIDER", "").lower()
    cur = ""
    if prov == "cline-usage" and pairs.get("CLINE_USAGE_MODEL"):
        cur = pairs["CLINE_USAGE_MODEL"]
    elif prov == "clinepass" and pairs.get("CLINEPASS_MODEL"):
        cur = pairs["CLINEPASS_MODEL"]
    elif prov and pairs.get(PROVIDER_DEFAULTS.get(prov, {}).get("env_model", "")):
        cur = pairs.get(PROVIDER_DEFAULTS[prov]["env_model"], "")
    if not cur:
        try:
            from core.providers import resolve_provider_config

            cfg = resolve_provider_config()
            cur = str(cfg.get("model", "unknown"))
            prov = str(cfg.get("provider", prov))
        except Exception:
            cur = "unknown"
    return cur, prov


def _set_env_key(lines: list[str], key: str, value: str) -> list[str]:
    """Replace (in place) or append `key=value` in a list of .env lines."""
    prefix = key + "="
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith(prefix) and not stripped.startswith("#"):
            lines[idx] = f"{key}={value}"
            return lines
    if lines and lines[-1].strip():
        lines.append("")
    lines.append(f"{key}={value}")
    return lines


def _persist_model_to_env(provider: str, picked: str) -> None:
    from config import ENV_FILE
    from core.providers import PROVIDER_DEFAULTS

    defaults = PROVIDER_DEFAULTS.get(provider, PROVIDER_DEFAULTS.get("cline-usage"))
    env_model = defaults.get("env_model") if defaults else None

    lines = []
    if ENV_FILE.exists():
        lines = ENV_FILE.read_text(encoding="utf-8-sig").splitlines()

    if env_model:
        lines = _set_env_key(lines, env_model, picked)
    lines = _set_env_key(lines, "CODING_AGENT_PROVIDER", provider)

    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8-sig")


def _resolve_model_query(raw_query: str) -> tuple[str, str] | None:
    from core.providers import provider_key_from_label

    # Numeric pick: "12" from free catalog
    if raw_query.strip().isdigit():
        # Build flat index exactly like ui.show_models does
        sections = model_catalog(free_only=True)
        flat: dict[int, tuple[str, str]] = {}
        idx = 0
        for section in sections:
            for group in section.get("groups", []):
                pkey = provider_key_from_label(str(group.get("provider", "")))
                if group.get("provider_key"):
                    pkey = str(group["provider_key"])
                for m in group.get("models", []) or []:
                    idx += 1
                    flat[idx] = (pkey, str(m))
        n = int(raw_query.strip())
        hit = flat.get(n)
        if not hit:
            print(f"No model #{n} — run: lucky-code model list  (1…{len(flat)})")
            return None
        return hit

    # Provider-prefixed direct switch
    provider = None
    picked = ""
    for p in _MODEL_PROVIDER_PREFIXES:
        if raw_query.lower().startswith(p + " "):
            provider = _PROVIDER_ALIASES.get(p, p)
            picked = raw_query[len(p) + 1 :].strip()
            break
    if provider:
        # direct — no fuzzy, use exactly what user typed
        return provider, picked

    # Fuzzy over the free catalog (Cline-style: knows what you want)
    hit = _resolve_free_query(raw_query)
    # Fallback to legacy exact Cline match for subscription models
    if hit is None:
        hit = _match_cline_model(raw_query)
    if not hit:
        print("Run: lucky-code model list  to browse free models")
        return None
    return hit


def _cli_model(args):
    """luckyd-code model [list | <fuzzy-name> | <number>]

    Professional, Cline-style free-model switcher for the CLI.

    - No args:            show current model + hint
    - "list" / "free":    browse free catalog (Panel + Table)
    - "all":              free + paid catalog
    - "<number>":         pick by number from free catalog
    - "<fuzzy>"           fuzzy — e.g. ``nemotron``, ``kimi``, ``qwen``, ``spark``
    - "<provider> <name>" direct — e.g. ``cline-usage kimi``
    """
    _ensure_ui()

    current, cur_prov = _current_model_and_provider()

    # ── Browse modes (no separate bat file — built into the CLI) ─────
    if not args:
        print(f"Current: {cur_prov}/{current}\n")
        try:
            from core.last_working import last_working_summary

            _lw = last_working_summary()
            if _lw:
                print(f"Last known working: {_lw}\n")
        except Exception:
            pass
        print("Usage:")
        print("  lucky-code model list              — browse free catalog (interactive)")
        print("  lucky-code model all               — browse free + paid")
        print("  lucky-code model <n>               — pick by number (e.g. model 12)")
        print(
            "  lucky-code model <name>            — fuzzy (e.g. model nemotron, model kimi, model qwen)"
        )
        print("  lucky-code model <provider> <name> — direct (e.g. model cline-usage kimi)")
        print("\nTip: inside the terminal use /model — same fuzzy picker, no restart needed.")
        return

    low0 = " ".join(args).strip().lower()
    if low0 in ("list", "free", "--free", "free --check", "list free", "free list"):
        ui.show_models(model_catalog(free_only=True), current_model=current)
        print("Switch: lucky-code model <name>  e.g. lucky-code model nemotron")
        return
    if low0 in ("all", "paid", "free all", "all free", "full"):
        ui.show_models(model_catalog(free_only=False), current_model=current)
        return

    # ── Resolve the desired model ────────────────────────────────────
    raw_query = " ".join(args).strip()

    hit = _resolve_model_query(raw_query)
    if not hit:
        return
    provider, picked = hit

    # ── Persist to .env (generic — works for any provider) ──────────
    _persist_model_to_env(provider, picked)

    # ── Hot-reload: make the new pick live in THIS process ──────────
    # Re-read .env into os.environ and re-resolve, so the switch is
    # effective immediately — no terminal restart. If the in-process
    # reload can't apply cleanly, re-exec ourselves so the new .env is
    # picked up from a clean state (still no manual restart for Dylan).
    if not _hot_reload_provider_config() and not os.environ.get("LUCKYD_MODEL_HOTRELOAD_RETRY"):
        ui.warn("In-process reload failed — re-executing to pick up the new .env…")
        env = dict(os.environ, LUCKYD_MODEL_HOTRELOAD_RETRY="1")
        os.execvpe(sys.executable, [sys.executable, sys.argv[0], *sys.argv[1:]], env)

    # Friendly tier label
    if provider == "clinepass":
        tier = "ClinePass subscription"
    elif provider == "openrouter":
        tier = "OpenRouter — free"
    elif provider in ("groq", "zai", "google", "ollama"):
        tier = f"{_PROVIDER_DISPLAY_NAMES.get(provider, provider)} — free"
    elif picked in _CLINE_USAGE_FREE_TIER:
        tier = "Cline Usage — free tier"
    else:
        tier = provider

    print(f"Model set to: {picked}  [{tier} → {provider}]")
    # 10.5 instant apply: hot-reload the provider config in-process instead
    # of telling the user to restart the terminal.
    if _hot_reload_model_switch(provider, picked):
        print("Live now — new runs use it immediately, no restart needed.")
    else:
        _reexec_or_restart_hint()
    _print_model_switch_health(provider, picked)


def _hot_reload_model_switch(provider: str, picked: str) -> bool:
    """Re-read .env/settings in-process after ``lucky-code model`` (10.5).

    Returns True when the freshly written config resolves live; False when
    anything fails (the caller falls back to a self-exec restart).
    """
    try:
        import config as _cfg

        _cfg.load_env()  # re-read .env in-process (no restart)
        os.environ["CODING_AGENT_PROVIDER"] = provider
        from core.providers import resolve_provider_config

        cfg = resolve_provider_config(provider)
        if str(cfg.get("provider", "")).lower() != provider.lower():
            return False
        try:
            from core.free_rotation import set_active_pair

            set_active_pair(provider, picked or str(cfg.get("model", "")))
        except Exception:
            pass
        return True
    except Exception:
        return False


def _hot_reload_provider_config() -> bool:
    """Re-read .env/.luckyd-agent-*.env into os.environ (in-process).

    Returns True when the reload applied cleanly — the process's provider
    config now reflects the persisted .env and no restart is needed. Never
    raises.
    """
    try:
        from config import load_env

        load_env()
        return True
    except Exception:
        return False


def _reexec_or_restart_hint() -> None:
    """Self-exec restart fallback when in-process reload fails (10.5).

    Re-executes this same command once (guarded by LUCKYD_MODEL_REEXEC so it
    can never loop): the fresh process imports config naturally and picks up
    the written .env. Only when even that fails is the legacy restart hint
    printed.
    """
    if os.environ.get("LUCKYD_MODEL_REEXEC") != "1":
        os.environ["LUCKYD_MODEL_REEXEC"] = "1"
        with contextlib.suppress(Exception):
            os.execv(sys.executable, [sys.executable, *sys.argv])
    print("Restart the terminal (or /model inside the REPL) for the change to take effect.")


def _print_model_switch_health(provider: str, picked: str) -> None:
    """Report the effective provider/model + live health after a switch.

    Resolves the config exactly the way the next agent launch would, so
    "it says it switched" always matches "it will actually answer".
    """
    try:
        from core.providers import list_providers, resolve_provider_config

        eff = resolve_provider_config()
        eff_provider = str(eff.get("provider", provider) or provider)
        eff_model = str(eff.get("model", picked) or picked)
        entry = next((p for p in list_providers() if p.get("id") == eff_provider), {})
        status = str(entry.get("status", ""))
        if status == "ready":
            ui.success(f"Now active: {eff_provider}/{eff_model} ✓ ready — no restart needed.")
        elif status == "exhausted":
            ttl_raw = entry.get("credit_ttl_remaining_sec", 0) or 0
            ttl = int(ttl_raw) if isinstance(ttl_raw, (int, float, str)) else 0
            when = f"~{ttl // 3600}h" if ttl >= 3600 else f"~{ttl // 60}m"
            ui.warn(
                f"Now active: {eff_provider}/{eff_model} ✗ credits exhausted "
                f"(retry in {when}) — run /model to pick a working one."
            )
        elif status == "needs_key":
            env_key = str(entry.get("env_key") or "")
            hint = f" — set {env_key} in .env to enable it" if env_key else ""
            ui.warn(f"Now active: {eff_provider}/{eff_model} ⚠ needs key{hint}.")
        else:
            ui.info(f"Now active: {eff_provider}/{eff_model} — no restart needed.")
    except Exception:
        ui.info("Switch saved — no restart needed.")
    print("Tip: a running REPL switches instantly with /model <name> — same picker.")


def _cli_apikey(args: list[str]) -> None:
    """lucky-code apikey - paste, save and enable a provider API key."""
    _ensure_ui()
    raw_args = list(args)
    keep = any(a.lower() in ("--keep", "keep", "--no-switch", "no-switch") for a in raw_args)
    cmd_args = [
        a for a in raw_args if a.lower() not in ("--keep", "keep", "--no-switch", "no-switch")
    ]
    if cmd_args and cmd_args[0] in ("-h", "--help", "help"):
        print(
            """
lucky-code apikey - save and enable a provider API key

Usage:
  lucky-code apikey                     List providers and key status
  lucky-code apikey <provider>          Prompt for a key (input hidden)
  lucky-code apikey <provider> <key>    Save a key non-interactively
  lucky-code apikey <provider> --keep   Save without switching providers
  lucky-code apikey remove <provider>   Remove a saved key

Keys are written to the active .env (installed builds use
%LOCALAPPDATA%\\LuckyDBrowser\\.env) and applied immediately. The key is
never echoed or logged. Inside the REPL use the same command: /apikey.
"""
        )
        return
    if not cmd_args or cmd_args[0].lower() in ("list", "show", "status"):
        _show_api_keys()
        return
    if cmd_args[0].lower() in ("remove", "delete", "unset", "clear"):
        if len(cmd_args) < 2:
            print("Usage: lucky-code apikey remove <provider>")
            return
        _remove_api_key(cmd_args[1])
        return

    provider_arg = cmd_args[0]
    key = cmd_args[1].strip().strip('"').strip("'") if len(cmd_args) > 1 else ""

    target = _api_key_target(provider_arg)
    if target is None:
        print(f"Unknown provider: {provider_arg}. Run: lucky-code apikey")
        return
    pid, env_key, name = target
    if not env_key:
        print(f"{name} does not use an API key.")
        return
    if not key:
        if not sys.stdin.isatty():
            print("Paste the key in the same command: lucky-code apikey <provider> <key>")
            return
        print(f"Paste the {name} API key below. Input is hidden; Enter alone cancels.")
        key = _masked_secret_prompt(f"  {env_key}: ")
        if not key:
            print("Cancelled - no key saved.")
            return
    if len(key) < 8 or any(ch.isspace() for ch in key):
        print("That does not look like an API key (too short or contains spaces). Nothing saved.")
        return

    try:
        path = _save_env_values({env_key: key})
    except OSError as exc:
        print(f"Could not save {env_key}: {exc}")
        return
    print(f"Saved {env_key} to {path}")
    if keep:
        print(f"{name} key saved. Current provider unchanged.")
        return
    if _activate_provider_env(pid):
        from core.providers import PROVIDER_DEFAULTS

        defaults = PROVIDER_DEFAULTS[pid]
        env_model = str(defaults.get("env_model") or "")
        model = (os.environ.get(env_model, "") if env_model else "").strip()
        model = model or str(defaults.get("default_model") or "")
        print(f"Enabled {name} ({model}).")
    else:
        print(f"{name} key saved. Activate it with: lucky-code custom-provider use {pid}")


def _cli_providers(args):
    """lucky-code providers — list every AI provider with live status.

    No API key needed. Availability is derived from env vars only (no network).
    """
    _ensure_ui()
    from core.providers import list_providers

    if args and args[0] in ("-h", "--help", "help"):
        print(
            """
lucky-code providers — list AI providers and their status

Shows every provider (local, free-tier, paid) with its default model,
cost tier, and whether it is usable right now (key present / local /
logged-in session). The active provider is marked ◀.

A Cline row marked "exhausted" means the Cline gateway recently returned
HTTP 402 (credits exhausted): auto-selection skips Cline for 24 hours.
Top up, then clear the marker with:

  lucky-code providers --clear-credit-state

Switch providers with:  lucky-code model <provider> <name>
                        (or /model <provider> <name> inside the REPL)
"""
        )
        return
    if args and "--clear-credit-state" in args:
        from core.cline_credit import clear_cline_credit_state

        if clear_cline_credit_state():
            print("Cleared the Cline credit-exhausted marker.")
        else:
            print("No Cline credit-exhausted marker to clear.")
        return
    ui.show_providers(list_providers())


# ── Entry point ────────────────────────────────────────────────────────


def _schedule_list(store):
    schedules = store.list()
    if not schedules:
        print("No schedules. Create one from the agent (ScheduleCreate) or HQ /schedules.")
        return
    for s in schedules:
        state = "enabled" if s.enabled else "disabled"
        when = (
            s.cron
            if s.kind == "cron"
            else (f"every {s.every_minutes}m" if s.kind == "every" else f"daily {s.daily_at}")
        )
        print(
            f"- {s.name} [{s.id}] ({state}) — {when} — next: {s.next_run_at or '—'}"
            f" — last: {s.last_status or 'never'}"
        )


def _schedule_run_now(store, schedule_id):
    from core.schedule_runner import run_schedule

    record = run_schedule(store, schedule_id, force=True, reason="manual", retry_delay_sec=5)
    print(f"Run {record['run_id']}: {record['status']}")
    if record.get("summary"):
        print(record["summary"][:500])


def _schedule_history(store, schedule_id):
    runs = store.history(schedule_id, 20)
    if not runs:
        print("No runs recorded yet.")
        return
    for r in runs:
        print(
            f"- {r['schedule_name']} [{r['started_at']}] {r['status']} "
            f"({r['duration_sec']:.0f}s): {(r['summary'] or r['error'])[:120]}"
        )


def _cli_schedule(args):
    """luckyd-code schedule [--daemon | --list | --run-now ID | --history [ID]]

    Manage background scheduled agents (LuckyD 6.0 — "works while you rest").
    """
    from core.scheduler import ScheduleStore

    if not args or args[0] in ("--help", "-h"):
        print(
            """Usage: luckyd-code schedule [--daemon | --list | --run-now ID | --history [ID]]

  --daemon        Run the scheduler daemon in the foreground (fires due schedules).
  --list          List all schedules with next run times.
  --run-now ID    Run a schedule immediately (unattended guardrails apply).
  --history [ID]  Show recent run history, optionally for one schedule."""
        )
        return
    store = ScheduleStore()
    if args[0] == "--daemon":
        from core.schedule_daemon import main as daemon_main

        daemon_main()
    elif args[0] == "--list":
        _schedule_list(store)
    elif args[0] == "--run-now" and len(args) > 1:
        _schedule_run_now(store, args[1])
    elif args[0] == "--history":
        sid = args[1] if len(args) > 1 else None
        _schedule_history(store, sid)
    else:
        print(f"Unknown schedule command: {' '.join(args)} (try --help)")
        sys.exit(2)


from collections.abc import Callable


def _plugin_cmd_list(rest: list[str], list_plugins: Callable, path_cls: type) -> None:
    include_available = "--available" in rest
    market = ""
    for i, tok in enumerate(rest):
        if tok == "--marketplace" and i + 1 < len(rest):
            market = rest[i + 1]
    try:
        rows = list_plugins(
            marketplace=market,
            include_available=include_available,
            repo_root=path_cls(__file__).resolve().parent,
        )
    except ValueError as exc:
        print(f"Error: {exc}")
        sys.exit(2)
    if not rows:
        print("No plugins installed. Try: lucky-code plugin list --available")
        return
    for p in rows:
        state = "enabled" if p.enabled else "disabled"
        desc = f" — {p.description}" if p.description else ""
        print(f"  {p.name} [{p.marketplace}/{state}]{desc}")


def _plugin_cmd_marketplace(marketplace_names: Callable) -> None:
    for name in marketplace_names():
        print(f"  {name}")


def _plugin_cmd_add(rest: list[str], add_plugin: Callable, path_cls: type) -> None:
    try:
        info = add_plugin(rest[0], repo_root=path_cls(__file__).resolve().parent)
    except ValueError as exc:
        print(f"Error: {exc}")
        sys.exit(2)
    print(f"Installed plugin '{info.name}' from {info.marketplace}.")


def _plugin_cmd_enable_disable(
    cmd: str, rest: list[str], enable_plugin: Callable, disable_plugin: Callable
) -> None:
    ok = enable_plugin(rest[0]) if cmd == "enable" else disable_plugin(rest[0])
    if not ok:
        print(f"Plugin '{rest[0]}' is not installed.")
        sys.exit(2)
    print(f"Plugin '{rest[0]}' {cmd}d.")


def _plugin_cmd_remove(rest: list[str], remove_plugin: Callable) -> None:
    if remove_plugin(rest[0]):
        print(f"Removed plugin '{rest[0]}'.")
    else:
        print(f"Plugin '{rest[0]}' is not installed.")
        sys.exit(2)


def _cli_plugin(args: list[str]) -> None:
    """lucky-code plugin <list|add|enable|disable|remove|marketplaces> [...] (9.8)."""
    from pathlib import Path

    from core.plugins import (
        add_plugin,
        disable_plugin,
        enable_plugin,
        list_plugins,
        marketplace_names,
        remove_plugin,
    )

    if not args or args[0] in ("-h", "--help", "help"):
        print(
            """
lucky-code plugin — local + official plugin management (9.8)

  plugin list [--available] [--marketplace official|local]
  plugin marketplace list
  plugin add <name[@official]>     — install from the official kit/skills catalog
  plugin enable <name> | disable <name>
  plugin remove <name>
"""
        )
        return
    cmd = args[0].lower()
    rest = args[1:]
    if cmd == "list":
        _plugin_cmd_list(rest, list_plugins, Path)
        return
    if cmd == "marketplace" and rest[:1] == ["list"]:
        _plugin_cmd_marketplace(marketplace_names)
        return
    if cmd == "add" and rest:
        _plugin_cmd_add(rest, add_plugin, Path)
        return
    if cmd in ("enable", "disable") and rest:
        _plugin_cmd_enable_disable(cmd, rest, enable_plugin, disable_plugin)
        return
    if cmd == "remove" and rest:
        _plugin_cmd_remove(rest, remove_plugin)
        return
    print(f"Unknown plugin command: {' '.join(args)} (try: lucky-code plugin --help)")
    sys.exit(2)


def _cmd_custom_provider_list() -> None:
    from core.custom_providers import list_providers as list_custom

    rows = list_custom()
    if not rows:
        print("No custom providers. Add one with: lucky-code custom-provider add --help")
        return
    for p in rows:
        models = ", ".join(p.models)
        print(f"  {p.id} — {p.name} [{p.api_format}] {p.base_url} (models: {models})")


def _cmd_custom_provider_add(rest: list[str]) -> None:
    from core.custom_providers import add_provider

    def _flag(name: str) -> list[str]:
        out: list[str] = []
        i = 0
        while i < len(rest):
            if rest[i] == name and i + 1 < len(rest):
                out.append(rest[i + 1])
                i += 2
            else:
                i += 1
        return out

    def _single(name: str) -> str:
        vals = _flag(name)
        return vals[-1] if vals else ""

    pid = _single("--id")
    base = _single("--base-url")
    fmt = _single("--api-format")
    models = _flag("--model")
    key_env = _single("--api-key-env")
    label = _single("--name")
    overwrite = "--overwrite" in rest
    try:
        info = add_provider(pid, base, fmt, models, key_env, label, overwrite=overwrite)
    except ValueError as exc:
        print(f"Error: {exc}")
        sys.exit(2)
    print(f"Saved custom provider '{info.id}' ({len(info.models)} model(s)).")


def _cmd_custom_provider_remove(rest: list[str]) -> None:
    from core.custom_providers import remove_provider

    if not rest:
        return
    if remove_provider(rest[0]):
        print(f"Removed custom provider '{rest[0]}'.")
    else:
        print(f"Custom provider '{rest[0]}' not found.")
        sys.exit(2)


def _cmd_custom_provider_test(rest: list[str]) -> None:
    from core.custom_providers import get_provider, test_provider

    if not rest:
        return
    provider = get_provider(rest[0])
    if provider is None:
        print(f"Custom provider '{rest[0]}' not found.")
        sys.exit(2)
    model = ""
    if "--model" in rest:
        idx = rest.index("--model")
        if idx + 1 < len(rest):
            model = rest[idx + 1]
    result = test_provider(provider, model=model)
    if result["ok"]:
        found = ", ".join(result["models"][:5])
        print(f"OK (HTTP {result['status']}){': ' + found if found else ''}")
    else:
        print(f"FAILED: {result['error']}")
        sys.exit(1)


def _cmd_custom_provider_use(rest: list[str]) -> None:
    from config import ENV_FILE
    from core.custom_providers import get_provider, use_provider_env

    if not rest:
        return
    provider = get_provider(rest[0])
    if provider is None:
        print(f"Custom provider '{rest[0]}' not found.")
        sys.exit(2)
    model = ""
    if "--model" in rest:
        idx = rest.index("--model")
        if idx + 1 < len(rest):
            model = rest[idx + 1]
    env = use_provider_env(provider, model)
    try:
        lines = ENV_FILE.read_text(encoding="utf-8-sig").splitlines() if ENV_FILE.exists() else []
        pending = dict(env)
        rewritten: list[str] = []
        for line in lines:
            key = (
                line.split("=", 1)[0].strip()
                if "=" in line and not line.lstrip().startswith("#")
                else ""
            )
            if key in pending:
                rewritten.append(f"{key}={pending.pop(key)}")
            else:
                rewritten.append(line)
        if pending:
            if rewritten and rewritten[-1].strip():
                rewritten.append("")
            rewritten.extend(f"{k}={v}" for k, v in sorted(pending.items()))
        ENV_FILE.write_text("\n".join(rewritten) + "\n", encoding="utf-8")
    except OSError as exc:
        print(f"Error saving .env: {exc}")
        sys.exit(1)
    print(f"Now using custom provider '{provider.id}' (saved to .env).")


def _cli_custom_provider(args: list[str]) -> None:
    """lucky-code custom-provider <list|add|remove|test|use> [...] (9.8)."""
    if not args or args[0] in ("-h", "--help", "help"):
        print(
            """
lucky-code custom-provider — user-defined OpenAI-compatible providers (9.8)

  custom-provider list
  custom-provider add --id <id> --base-url <https://...> --api-format <openai-completions|anthropic-messages|openai-responses> --model <id> [--model <id>...] [--api-key-env <VAR>] [--name <label>] [--overwrite]
  custom-provider remove <id>
  custom-provider test <id> [--model <id>]
  custom-provider use <id> [--model <id>]   — persist to .env (CODING_AGENT_PROVIDER/MODEL)
"""
        )
        return
    cmd = args[0].lower()
    rest = args[1:]

    if cmd == "list":
        _cmd_custom_provider_list()
        return
    elif cmd == "add":
        _cmd_custom_provider_add(rest)
        return
    elif cmd == "remove" and rest:
        _cmd_custom_provider_remove(rest)
        return
    elif cmd == "test" and rest:
        _cmd_custom_provider_test(rest)
        return
    elif cmd == "use" and rest:
        _cmd_custom_provider_use(rest)
        return

    print(f"Unknown custom-provider command: {' '.join(args)} (try --help)")
    sys.exit(2)


def _cli_doctor(args: list[str]) -> None:
    """lucky-code doctor [--json] — provider & Multi Agent Terminal per-backend health check."""
    from pathlib import Path as _Path

    from core.providers import (
        detect_provider,
        is_cline_credit_exhausted,
        resolve_provider_config,
    )

    try:
        from browser.browser_core.terminal_server import mesh_doctor
    except ImportError:
        bc = str(_Path(__file__).resolve().parent / "browser" / "browser_core")
        if bc not in sys.path:
            sys.path.insert(0, bc)
        from terminal_server import mesh_doctor  # type: ignore

    cfg = resolve_provider_config()
    mesh_rows = mesh_doctor()
    cline_exhausted = is_cline_credit_exhausted()
    free_fallback = detect_provider() or "ollama"
    # Ollama *configuration* is not server health (Phase 2 honesty fix):
    # probe the server directly so "READY" means models really answer.
    try:
        from core.hardware_detect import ollama_server_status

        ollama_info: dict = ollama_server_status()  # type: ignore[assignment]
    except Exception as _ol_exc:  # doctor must never die on diagnostics
        ollama_info = {
            "reachable": False,
            "models": [],
            "detail": f"ollama probe unavailable: {_ol_exc}",
        }
    ollama_ready = bool(ollama_info.get("reachable") and ollama_info.get("models"))
    # OS-sandbox tier for untrusted-code execution (Phase 1): reported
    # honestly — "restricted-fallback" whenever no OS mechanism is active.
    try:
        from core.code_sandbox import sandbox_status

        _sb = sandbox_status()
        sandbox_info: dict = {**_sb.to_dict(), "status_line": _sb.status_line()}
    except Exception as _sb_exc:  # doctor must never die on diagnostics
        sandbox_info = {
            "tier": "restricted-fallback",
            "backend": "none",
            "detail": f"could not determine sandbox status: {_sb_exc}",
            "status_line": "[sandbox] restricted-fallback (status unavailable)",
        }
    # Hardware-aware local-model advice (Phase 2): detected honestly —
    # unknown GPU/RAM is reported as unknown, never guessed.
    try:
        from core.hardware_detect import hardware_report

        hardware_info: dict = hardware_report()
    except Exception as _hw_exc:  # doctor must never die on diagnostics
        hardware_info = {
            "recommended_model": {"model": "llama3.2:3b"},
            "status_line": f"hardware detection unavailable: {_hw_exc}",
        }

    if "--json" in args:
        payload = {
            "active_provider": cfg.get("provider", ""),
            "active_model": cfg.get("model", ""),
            "cline_credit_exhausted": cline_exhausted,
            "ollama_ready": ollama_ready,
            "ollama_server": ollama_info,
            "recommended_fallback": free_fallback,
            "mesh_backends": mesh_rows,
            "sandbox": sandbox_info,
            "hardware": hardware_info,
        }
        print(json.dumps(payload, indent=2))
        return

    print("\nLuckyD Code & Multi Agent Terminal Doctor")
    print("=" * 68)
    print(f"  Active Provider : {cfg.get('provider', '?')} ({cfg.get('model', '?')})")
    print(
        f"  Cline Credits   : {'EXHAUSTED ($0 — auto-degrades to ' + free_fallback + ')' if cline_exhausted else 'OK / not tripped'}"
    )
    if ollama_ready:
        _models = ", ".join(str(m) for m in ollama_info.get("models", [])[:4])
        _ollama_line = f"READY ({len(ollama_info.get('models', []))} model(s): {_models})"
    elif ollama_info.get("reachable"):
        _rec_model = str(hardware_info.get("recommended_model", {}).get("model") or "llama3.2:3b")
        _ollama_line = f"no models pulled — try: ollama pull {_rec_model}"
    else:
        _ollama_line = str(ollama_info.get("detail") or "offline / no models")
    print(f"  Local Ollama    : {_ollama_line}")
    print(f"  Code Sandbox    : {sandbox_info['status_line']}")
    print(f"  Local Hardware  : {hardware_info['status_line']}")
    print("\nMulti Agent Terminal Backends (free vs keyed vs credit-billed):")
    print(f"  {'Backend':<18} {'Tier':<14} {'Binary':<10} {'Auth/Env':<12} Status")
    print("  " + "-" * 64)
    for r in mesh_rows:
        bin_str = "found" if r["installed"] else "missing"
        auth_str = "ready" if r["auth_ok"] else "missing key"
        status_str = "READY" if r["ready"] else str(r["detail"])
        print(f"  {r['label']!s:<18} {r['tier']!s:<14} {bin_str:<10} {auth_str:<12} {status_str}")
    ready_count = sum(1 for r in mesh_rows if r["ready"])
    print(f"\n  Summary: {ready_count}/{len(mesh_rows)} mesh backends ready.\n")


def _dispatch_early_subcommands(args: list[str]) -> bool:
    """Dispatches early subcommands that don't need a full agent/API key. Returns True if handled."""
    if not args:
        return False
    cmd = args[0]

    if cmd == "model":
        _cli_model(args[1:])
        return True
    if cmd in ("providers", "provider"):
        _cli_providers(args[1:])
        return True
    if cmd in ("apikey", "key"):
        _cli_apikey(args[1:])
        return True
    if cmd in ("doctor", "mesh-doctor"):
        _cli_doctor(args[1:])
        return True
    if cmd == "plugin":
        _cli_plugin(args[1:])
        return True
    if cmd in ("custom-provider", "custom-providers"):
        _cli_custom_provider(args[1:])
        return True
    if cmd == "--acp":
        from acp_server import main as _acp_main

        raise SystemExit(_acp_main())
    if cmd == "schedule":
        _cli_schedule(args[1:])
        return True
    return False


def _print_version() -> None:
    """Print the LuckyD Code version line (fast path: no config needed)."""
    agent_version = os.environ.get("LUCKYD_AGENT_VERSION", "v11.3.4")
    agent_name = os.environ.get("LUCKYD_AGENT_NAME", "")
    label = f"LuckyD Code {agent_version}" + (f" ({agent_name})" if agent_name else "")
    print(label)


def _print_help() -> None:
    """Print the CLI help text (fast path: no config needed)."""
    print(
        """
LuckyD Code — AI Coding Agent

Usage:
  lucky-code                       Interactive REPL (Agent 1 · v11.3.4)
  lucky-code --agent 2             Interactive REPL (Agent 2 · v11.3.4)
  lucky-code providers           List AI providers — status, cost tier, current
  lucky-code doctor [--json]     Check provider & Multi Agent Terminal backend health + tiers
  lucky-code model <name>        Switch model (fuzzy Cline-style picker)
  lucky-code apikey <provider>   Paste & enable a provider API key (saved to .env)
  lucky-code plugin list --available   List/install plugins
  lucky-code custom-provider list      List user-defined providers
  lucky-code --acp               ACP stdio server (for editor extensions)
  lucky-code "your query"          One-shot mode
  lucky-code -p "your query"       Same (--print); exits 1 if the run fails
  lucky-code -c                    Continue last session
  lucky-code --resume <id>         Resume specific session

Options:
  --agent 1|2        Select agent slot (1 = v11.3.4 Nuitka, 2 = v11.3.4)
  --model NAME       Model: auto (default), flash, pro, or specific name
  --provider NAME    Set provider (see: lucky-code providers): ollama, clinepass,
                     cline-usage, openrouter, groq, deepseek,
                     zai, google, gemini, openai, anthropic, minimax,
                     xai, moonshot, meta, mistral
  --permission-mode MODE  Tool permission mode: default, acceptEdits,
                     bypassPermissions, auto (default), off
  --thinking         Use the thinking/reasoning model
  --verify           Reflection-verify final answers (extra LLM calls)
  --temp FLOAT       Temperature (default: 0.0)
  -y, --yes, --yolo  Deprecated since 6.1: warns and approves nothing.
                     For non-interactive runs use --permission-mode bypassPermissions
                     (every skip is still audited)
  --max-turns N      Override max agent turns (default: 30)
  -c, --continue     Resume most recent session
  --resume <id>      Resume a specific session by ID, number, prefix, or keyword
  --acp              ACP stdio server (JSON-RPC for editors)
  --json             Structured JSON-line output (for extensions)
  -v, --version      Show version
  --help             Show this help

REPL slash commands:
  /goal <text> | /goal budget=50K | /goal pause|resume|clear
  /steer <guidance> (guide the current response) | /btw <text> (queue follow-up)
  /undo [id] | /checkpoints | /checkpoint diff [id]
  /diff | /autocommit on|off|status | /sandbox status|<mode>
  /verify on|off|status (post-edit lint/tests/typecheck + independent review)
  /model, /providers, /doctor, /cost [turns], /sessions, /resume,
  /contributor, /compact, /review, /init — run /help for the complete list.

Environment:
  <PROVIDER>_API_KEY   Set in .env for your provider
  CODING_AGENT_PROVIDER Explicit provider override
  CODING_AGENT_AUTO_APPROVE=1   Deprecated (inert since 6.1): approvals follow the trust policy
"""
    )


def _parse_agent_args(args: list[str], cfg: dict) -> tuple[dict, str, float, str, str, str, bool]:
    """Parses the CLI arguments and returns (cfg, model, temperature, one_shot, resume_session_id, permission_mode, json_mode)."""
    _ensure_all_heavy()
    model = cfg["model"]
    temperature = cfg["temperature"]
    one_shot = ""
    resume_session_id = ""
    permission_mode = "auto"

    json_mode = False
    i = 0
    while i < len(args):
        if args[i] == "--model" and i + 1 < len(args):
            model = resolve_model(
                api_key=cfg["api_key"],
                base_url=cfg["base_url"],
                preferred=args[i + 1],
                thinking=cfg.get("thinking", False),
            )
            i += 2
        elif args[i] == "--provider" and i + 1 < len(args):
            os.environ["CODING_AGENT_PROVIDER"] = args[i + 1]
            cfg = get_config()
            i += 2
        elif args[i] == "--thinking":
            os.environ["CODING_AGENT_THINKING"] = "true"
            cfg = get_config()
            model = cfg["model"]
            i += 1
        elif args[i] == "--verify":
            os.environ["CODING_AGENT_VERIFY"] = "true"
            i += 1
        elif args[i] == "--temp" and i + 1 < len(args):
            temperature = float(args[i + 1])
            i += 2
        elif args[i] in ("-y", "--yes", "--auto-approve", "--yolo"):
            print(
                "  [warn] --auto-approve is deprecated and inert since LuckyD 6.1: "
                "blanket auto-approval was removed. Tool approvals now follow "
                "the trust policy (see the /trust dashboard); every skip is "
                "audited.",
                file=sys.stderr,
            )
            i += 1
        elif args[i] == "--max-turns" and i + 1 < len(args):
            os.environ["CODING_AGENT_MAX_TURNS"] = args[i + 1]
            cfg = get_config()
            i += 2
        elif args[i] == "--permission-mode" and i + 1 < len(args):
            mode = args[i + 1].strip()
            if mode not in ("default", "acceptEdits", "bypassPermissions", "auto", "off"):
                print(
                    f"  [warn] Unknown --permission-mode '{mode}'; "
                    "using 'auto'. Valid: default, acceptEdits, "
                    "bypassPermissions, auto, off.",
                    file=sys.stderr,
                )
                mode = "auto"
            permission_mode = mode
            i += 2
        elif args[i] in ("-c", "--continue"):
            resume_session_id = "latest"
            i += 1
        elif args[i] == "--resume" and i + 1 < len(args):
            resume_session_id = args[i + 1]
            i += 2
        elif args[i] == "--agent" and i + 1 < len(args):
            slot = args[i + 1].strip()
            if slot == "2":
                os.environ["LUCKYD_AGENT_SLOT"] = "2"
                os.environ["LUCKYD_AGENT_NAME"] = "Agent 2"
                os.environ["LUCKYD_AGENT_VERSION"] = "v11.3.4"
            else:
                os.environ["LUCKYD_AGENT_SLOT"] = "1"
                os.environ["LUCKYD_AGENT_NAME"] = "Agent 1"
                os.environ["LUCKYD_AGENT_VERSION"] = "v11.3.4"
            i += 2
        elif args[i] in ("-v", "--version"):
            _print_version()
            sys.exit(0)
        elif args[i] == "--help":
            _print_help()
            sys.exit(0)
        elif args[i] == "--json":
            json_mode = True
            i += 1
        elif args[i] in ("-p", "--print"):
            # One-shot is implied by a prompt; consume the flag so it is not
            # sent to the model as part of that prompt.
            i += 1
        else:
            one_shot = " ".join(args[i:])
            break

    return cfg, model, temperature, one_shot, resume_session_id, permission_mode, json_mode


def _resolve_json_stdin_prompt(one_shot: str, json_mode: bool) -> str:
    """JSON-line mode: read the prompt from stdin when none was given on argv.

    Editor extensions spawn ``main.py --json`` and pipe the prompt on stdin.
    Previously that fell through to the interactive REPL (rich-text output)
    because ``one_shot`` was empty, so the extension's JSON parser never saw a
    single event. Only active when stdin is a non-TTY pipe with content.
    """
    if one_shot or not json_mode:
        return one_shot
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return one_shot
        return (sys.stdin.read() or "").strip() or one_shot
    except Exception:
        return one_shot


def _validate_api_key(cfg: dict, one_shot: str, model: str = "") -> tuple[dict, str]:
    """Validates the API key, prompts if needed, and returns updated cfg and model.

    ``model`` is the CLI-parsed ``--model`` selection (empty when absent).
    It wins over cfg["model"]: before, the parsed flag was silently
    replaced by the config default, so ``--model glm-5.3`` never reached
    the agent — the run served cfg["model"] instead. The fallback paths
    below that swap providers (Cline credit exhaustion, the interactive
    key prompt) still re-read the fresh config's model, because a model
    id picked for one provider is invalid on another.
    """
    _ensure_ui()

    from core.providers import (
        PROVIDER_DEFAULTS,
        PROVIDER_NAMES,
        detect_provider,
        is_cline_credit_exhausted,
        resolve_provider_config,
    )

    provider = cfg.get("provider", "deepseek")
    model = (model or "").strip() or cfg["model"]

    # Graceful fallback when Cline credits are exhausted ($0 balance): degrade to
    # best available detected provider or local Ollama instead of failing/prompting.
    if provider in ("clinepass", "cline-usage") and is_cline_credit_exhausted():
        fb = detect_provider() or "ollama"
        if fb in ("clinepass", "cline-usage"):
            fb = "ollama"
        fb_cfg = resolve_provider_config(fb)
        cfg = {**cfg, **fb_cfg}
        model = cfg["model"]
        ui.warn(
            f"Cline credits exhausted ($0 balance) — falling back to {cfg['provider']} ({model})."
        )
        return cfg, model

    if provider != "ollama" and (not cfg["api_key"] or cfg["api_key"] == "sk-your-api-key-here"):
        provider_defaults = PROVIDER_DEFAULTS.get(provider, PROVIDER_DEFAULTS["deepseek"])
        # A stored custom provider carries its own key env var (``env_key``
        # in its config) — name that, not a synthesized "<ID>_API_KEY".
        env_var = (
            cfg.get("env_key")
            or provider_defaults.get("env_key")
            or (provider.upper() + "_API_KEY")
        )
        display_name = PROVIDER_NAMES.get(provider, provider.title())

        if one_shot:
            # One-shot mode -- cannot interact; exit with instructions
            ui.error(f"{env_var} not set.")
            print(f"  Set it in {PROJECT_DIR / '.env'} or as an environment variable.")
            if provider == "deepseek":
                print("  Get a key: https://platform.deepseek.com/api_keys")
            elif provider in ("clinepass", "cline-usage"):
                print("  Run 'cline auth' to log into your Cline account, or")
                print("  set CLINEPASS_API_KEY in .env for a manual API key.")
            sys.exit(1)
        else:
            # REPL mode -- prompt the user interactively
            _prompt_and_save_api_key(env_var, display_name)
            # Re-resolve config with the new key and model
            cfg = get_config()
            model = cfg["model"]

    return cfg, model


def _run_agent(
    cfg: dict,
    model: str,
    temperature: float,
    permission_mode: str,
    json_mode: bool,
    resume_session_id: str,
    one_shot: str,
) -> int:
    """Creates the agent, wires hooks, restores session, and runs the main loop.

    Returns the exit code for one-shot runs (0 for the REPL).
    """
    _ensure_all_heavy()
    # Create agent
    agent = CodingAgent(
        api_key=cfg["api_key"],
        base_url=cfg["base_url"],
        model=model,
        temperature=temperature,
        max_tokens=cfg["max_tokens"],
        permission_mode=permission_mode,
    )

    # Wire approval hook. origin="cli": tasks typed directly into the
    # interactive CLI keep the historical trust-policy behaviour
    # (auto/session/scope approvals apply); browser-originated tasks
    # (web_server) get the default "browser" origin instead.
    hook = ApprovalHook(
        session_id=agent.conversation_id,
        approval_callback=None if json_mode else _console_approval,
        origin="cli",
    )
    # OS sandbox gate (essentials round): refuses calls that violate the
    # sandbox policy BEFORE approval — refusals never prompt the user.
    from core.sandbox_policy import SandboxHook

    register_plugin(SandboxHook())
    register_plugin(hook)
    # Audit every tool execution
    register_plugin(AuditHook(session_id=agent.conversation_id))

    # Connect MCP servers
    mcp_manager = MCPManager()
    agent._mcp_manager = mcp_manager

    # Session resume (supports 'latest', 1-based index, prefix, or preview keyword)
    if resume_session_id:
        store = get_session_store()
        if hasattr(store, "resolve"):
            sess, candidates = store.resolve(resume_session_id)
        else:
            sess = (
                store.latest() if resume_session_id == "latest" else store.load(resume_session_id)
            )
            candidates = []
        if sess:
            agent.restore_session(sess)
            cid = sess.get("conversation_id", resume_session_id)
            if not json_mode:
                print(f"  [Session] Resumed [{cid}]: {(sess.get('preview') or '')[:60]}")
        elif candidates and not json_mode:
            print(f"  [Session] Multiple sessions match '{resume_session_id}':")
            for c in candidates[:5]:
                print(
                    f"    --resume {c.get('conversation_id', '?')}  ({(c.get('preview') or '')[:50]})"
                )
        elif not json_mode:
            print(f"  [Session] Session not found: {resume_session_id}")

    # Upfront cost visibility before a multi-turn one-shot run
    if one_shot and not json_mode and hasattr(agent, "cost_tracker"):
        max_turns = int(os.environ.get("CODING_AGENT_MAX_TURNS", cfg.get("max_turns", 30)) or 30)
        # max_turns is a safety ceiling (10.9.3 default: 10000), not a cost
        # forecast. Estimate a typical task instead of printing a meaningless
        # 10,000-turn price before every one-shot run.
        estimate_turns = min(max_turns, 30)
        if estimate_turns >= 10:
            est_line = agent.cost_tracker.estimate_summary(model=model, turns=estimate_turns)
            print(f"  [Cost] {est_line}")

    exit_code = 0
    try:
        if one_shot:
            if json_mode:
                exit_code = asyncio.run(run_one_shot_json(agent, one_shot))
            else:
                exit_code = asyncio.run(run_one_shot(agent, one_shot))
        else:
            asyncio.run(run_repl(agent))
    finally:
        with contextlib.suppress(Exception):
            agent.save_session()
        try:
            loop = asyncio.new_event_loop()
            if mcp_manager.is_connected:
                loop.run_until_complete(mcp_manager.close_all())
            loop.close()
        except Exception:
            pass
    return exit_code


def main():
    # Parse CLI args
    args = sys.argv[1:]

    # Early dispatch commands that don't need a full agent
    if _dispatch_early_subcommands(args):
        return

    # Fast paths: --help/--version need no config, no API key, no heavy
    # imports. get_config() runs provider detection (imports httpx, ~1.2s
    # on this machine) — skip it entirely here. First flag in arg order
    # wins, mirroring _parse_agent_args.
    for _flag in args:
        if _flag in ("-v", "--version"):
            _print_version()
            return
        if _flag == "--help":
            _print_help()
            return

    # Agent path: everything below may use the heavy modules.
    _ensure_all_heavy()

    # Live free detection (10.8.8): refresh the cached free list in the
    # background (never block startup on the network). The rotation reads
    # the cache only — until the first refresh lands, the static priority
    # in core.free_rotation is the list in force.
    try:
        from core.free_detection import ensure_fresh_detection

        ensure_fresh_detection(background=True)
    except Exception:
        pass

    # Parse arguments for the agent
    cfg = get_config()
    cfg, model, temperature, one_shot, resume_session_id, permission_mode, json_mode = (
        _parse_agent_args(args, cfg)
    )
    one_shot = _resolve_json_stdin_prompt(one_shot, json_mode)

    # Validate API key interactively if missing; pass the CLI-parsed model so
    # an explicit --model selection survives validation.
    cfg, model = _validate_api_key(cfg, one_shot, model)

    # Run the agent session
    exit_code = _run_agent(
        cfg, model, temperature, permission_mode, json_mode, resume_session_id, one_shot
    )
    if one_shot:
        # Print-mode hang protection: background threads (spinner, MCP,
        # free-model detection) can keep the interpreter alive after the
        # answer is printed and cleanup has run. Hard-exit here -- after
        # output and cleanup, with the run's real exit code -- instead of
        # inside end_streaming(), which used to lose unstreamed answers
        # and report success (0) for failed runs.
        with contextlib.suppress(Exception):
            sys.stdout.flush()
        with contextlib.suppress(Exception):
            sys.stderr.flush()
        os._exit(exit_code)
    return exit_code


if __name__ == "__main__":
    main()
