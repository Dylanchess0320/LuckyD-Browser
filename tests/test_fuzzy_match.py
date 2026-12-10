"""core/fuzzy_match: pure /model fuzzy scoring (extracted from main.py)."""

from __future__ import annotations

from core.fuzzy_match import fuzzy_match_entries, fuzzy_score, norm_model


def test_norm_model_separators():
    assert norm_model("Cline/Kimi-K2.5:Free") == "cline kimi k2 5 free"
    assert norm_model("  DeepSeek_V3 ") == "deepseek v3"


def test_exact_and_suffix_scores():
    assert fuzzy_score("kimi-k2", "openrouter/moonshotai/kimi-k2", "openrouter") == 96.0
    assert fuzzy_score("moonshotai/kimi-k2", "moonshotai/kimi-k2", "openrouter") == 100.0


def test_provider_qualified_boost():
    assert fuzzy_score("cline kimi", "kimi-k2", "cline") == 92.0


def test_prefix_substring_beats_suffix():
    assert fuzzy_score("deepseek", "deepseek-chat", "deepseek") == 90.0
    assert fuzzy_score("chat", "deepseek-chat", "deepseek") == 86.0


def test_empty_query_scores_zero():
    assert fuzzy_score("", "anything", "any") == 0.0
    assert fuzzy_score("   ", "anything", "any") == 0.0


def test_match_entries_ranks_and_limits():
    entries = [
        ("openrouter", "moonshotai/kimi-k2"),
        ("deepseek", "deepseek-chat"),
        ("cline", "kimi-k2"),
    ]
    ranked = fuzzy_match_entries("kimi", entries, limit=2)
    assert len(ranked) == 2
    assert ranked[0][2] >= ranked[1][2]
    assert all(score >= 28.0 for _, _, score in ranked)


def test_match_entries_no_match_returns_empty():
    assert fuzzy_match_entries("zzzzqqqq", [("a", "bbb")]) == []
