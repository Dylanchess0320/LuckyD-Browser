"""Reasoning-effort dial shared by the Config tool and LLM payloads.

The Config tool accepts an ``effort`` setting (10/10 round: the key
existed but nothing consumed it — ``reasoning_effort`` was hardcoded to
"high"). Reasoning-capable models map it onto the request's
``reasoning_effort`` (low|medium|high): "low" trades depth for speed on
cheap exploration, "high" (the default) keeps the historical behaviour.

Lives in core/ so the LLM client can read it without importing the
tools layer; the Config tool writes it through :func:`set_effort`.
"""

from __future__ import annotations

# Values the user (or the model, via the Config tool) may choose.
VALID_EFFORTS = ("low", "normal", "high")

# Accepted spellings -> provider payload value.
_ALIASES = {
    "low": "low",
    "minimal": "low",
    "normal": "medium",
    "medium": "medium",
    "high": "high",
    "max": "high",
}

# Unset keeps the pre-dial behaviour (reasoning_effort="high").
_DEFAULT = "high"

_current: str | None = None


def normalize_effort(raw: object) -> str | None:
    """Map any accepted spelling onto a payload effort; None if invalid.

    None is also the correct answer for "not an effort value at all"
    (None, empty, non-string) so callers can reject uniformly.
    """
    if not isinstance(raw, str):
        return None
    return _ALIASES.get(raw.strip().lower())


def set_effort(raw: object) -> str | None:
    """Set the dial; returns the normalized value, None when rejected."""
    global _current
    value = normalize_effort(raw)
    if value is None:
        return None
    _current = value
    return value


def get_effort() -> str:
    """The effective effort for reasoning-capable payloads."""
    return _current or _DEFAULT


def clear_effort() -> None:
    """Reset to the default (used by tests and /clear-style resets)."""
    global _current
    _current = None
