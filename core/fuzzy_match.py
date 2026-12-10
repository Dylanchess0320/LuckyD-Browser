"""Pure fuzzy model-name scoring (stdlib only).

Extracted from ``main.py`` so the /model fuzzy resolution scoring is
unit-testable without importing the CLI entry point. ``main`` re-exports
these as ``_norm_model`` / ``_fuzzy_score`` / ``_fuzzy_match_entries``
for existing callers.
"""

from __future__ import annotations

import difflib


def norm_model(s: str) -> str:
    """Lowercase + replace separators with spaces for token matching."""
    s = s.lower().strip()
    for ch in "-_/:.":
        s = s.replace(ch, " ")
    return " ".join(s.split())


def fuzzy_score(query: str, model_id: str, provider: str) -> float:
    """Score 0-100 for how well query matches model_id (and provider)."""
    q = norm_model(query)
    raw = model_id.lower()
    norm = norm_model(model_id)
    prov = provider.lower()

    if not q:
        return 0.0
    # Exact / suffix wins
    if q == norm or raw == query.strip().lower():
        return 100.0
    if raw.endswith("/" + query.strip().lower()):
        return 96.0
    if q == norm_model(provider + " " + model_id):
        return 100.0
    # Provider-qualified exact like "cline kimi" -> boost
    if q.startswith(prov + " "):
        rest = q[len(prov) :].strip()
        if rest and rest in norm:
            return 92.0

    # Substring in raw id
    if query.strip().lower() in raw:
        # Prefer short, prefix-ish matches
        if raw.startswith(query.strip().lower()):
            return 90.0
        if raw.endswith(query.strip().lower()):
            return 86.0
        # score penalised slightly by length distance
        return max(78.0, 88.0 - (len(raw) - len(query)) * 0.15)

    # Token containment
    q_tokens = q.split()
    if q_tokens and all(t in norm for t in q_tokens):
        # All tokens present — strong signal (e.g. "nemotron ultra")
        return 80.0 if len(q_tokens) > 1 else 76.0
    if q_tokens:
        matched = sum(1 for t in q_tokens if t in norm)
        if matched:
            base = 55.0 + matched * 9.0
            ratio = difflib.SequenceMatcher(None, q, norm).ratio()
            return base * 0.55 + ratio * 45.0

    # Pure fuzzy fallback
    ratio = difflib.SequenceMatcher(None, q, norm).ratio()
    if ratio > 0.62:
        return ratio * 78.0
    ratio2 = difflib.SequenceMatcher(None, query.strip().lower(), raw).ratio()
    return max(ratio, ratio2) * 52.0


def fuzzy_match_entries(
    query: str, entries: list[tuple[str, str]], limit: int = 8
) -> list[tuple[str, str, float]]:
    """Ranked matches for query across arbitrary (provider, model) entries."""
    scored: list[tuple[str, str, float]] = []
    for prov, mid in entries:
        s = fuzzy_score(query, mid, prov)
        if s >= 28.0:
            scored.append((prov, mid, s))
    scored.sort(key=lambda t: t[2], reverse=True)
    return scored[:limit]


# Back-compat aliases (main.py's historical private names).
_norm_model = norm_model
_fuzzy_score = fuzzy_score
_fuzzy_match_entries = fuzzy_match_entries
