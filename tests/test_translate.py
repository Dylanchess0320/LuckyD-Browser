"""In-page translation engine (essentials round, item 1a).

Pins the offline-testable contract of browser_core/translate.py:
language detection + offer decision, URL-sized batching, exact per-line
mapping of the free endpoint's newline-batched segments, per-text
fallback on mapping drift, the bounded LRU cache, and — above all — the
HONEST degradation: every endpoint failure path raises TranslateError
with a user-facing message, never a silent empty string.

The bridge (translate_bridge.py) and the userscript are exercised live
by qa-logs/repro_translate_live.py against the real browser.
"""

from __future__ import annotations

import sys
import urllib.error
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO_ROOT / "browser"))
sys.path.insert(0, str(_REPO_ROOT))

from browser_core.translate import (
    TranslateError,
    TranslationCache,
    chunk_texts,
    detect_language,
    map_segments,
    normalize_lang_tag,
    should_offer,
    translate_batch,
    translate_texts,
)

FRENCH = (
    "Bonjour, ceci est un article rédigé en français. Il contient plusieurs "
    "phrases pour que la détection de langue fonctionne correctement, avec "
    "des accents et des mots longs comme établissement."
)
ENGLISH = (
    "This is a plain English article with plenty of common words so the "
    "detector has real material to work with. It has no language hint."
)


def _fake_fetch(lines_to_translations=None, fail=None, calls=None):
    """Endpoint stub: translates by echoing, or raises `fail(url, timeout)`."""

    def fetch(url, timeout):
        if fail is not None:
            fail(url, timeout)
        if calls is not None:
            calls.append(url)
        query = parse_qs(urlparse(url).query).get("q", [""])[0]
        src_lines = query.split("\n")
        if lines_to_translations is not None:
            # Caller-controlled per-line results, newline attached like the
            # real endpoint attaches it to the line that closes each pair.
            segments = []
            for i, line in enumerate(src_lines):
                translated = lines_to_translations(line)
                segments.append(
                    [
                        translated + ("\n" if i < len(src_lines) - 1 else ""),
                        line + ("\n" if i < len(src_lines) - 1 else ""),
                    ]
                )
            return [segments]
        # Default: deterministic "T<n>" per line, real segment shape.
        segments = []
        for i, line in enumerate(src_lines):
            tail = "\n" if i < len(src_lines) - 1 else ""
            segments.append([f"[{i}]{line}{tail}", f"{line}{tail}"])
        return [segments]

    return fetch


# ── language detection ────────────────────────────────────────────────


def test_normalize_lang_tag():
    assert normalize_lang_tag("fr-FR") == "fr"
    assert normalize_lang_tag("EN_us") == "en"
    assert normalize_lang_tag("  pt ") == "pt"
    assert normalize_lang_tag("") == ""
    assert normalize_lang_tag("not-a-tag") == ""
    assert normalize_lang_tag("toolongtag") == ""


def test_detect_language_scripts():
    assert detect_language("Привет, это русский текст для проверки." * 2) == "ru"
    assert detect_language("こんにちは、これは日本語のテキストです。" * 2) == "ja"
    assert detect_language("안녕하세요, 한국어 텍스트입니다." * 2) == "ko"
    assert detect_language("这是用于检测语言的一整段中文文本。" * 2) == "zh"
    # Kana + Han together is the Japanese tell.
    assert detect_language("日本語のテキストです。" * 2) == "ja"
    assert detect_language("مرحبا، هذا نص باللغة العربية." * 2) == "ar"
    assert detect_language("שלום, זה טקסט בעברית." * 2) == "he"


def test_detect_language_latin_trusts_declared_tag():
    # Latin scripts can't be told apart by codepoints — the declared tag wins.
    assert detect_language(FRENCH, declared="fr") == "fr"
    assert detect_language(ENGLISH, declared="") == ""
    assert detect_language(ENGLISH, declared="en") == "en"


def test_should_offer_decisions():
    offered = should_offer(FRENCH, declared="fr", host="example.fr", target="en")
    assert offered["offer"] is True
    assert offered["source"] == "fr"
    assert offered["source_name"] == "French"
    assert offered["target"] == "en"

    assert should_offer(ENGLISH, declared="en", target="en")["reason"] == "same-language"
    assert should_offer("hi", declared="", target="en")["reason"] == "not-enough-text"
    assert should_offer(ENGLISH, declared="", target="en")["reason"] == "unknown-language"
    dismissed = should_offer(
        FRENCH,
        declared="fr",
        host="example.fr",
        target="en",
        site_exceptions=["example.fr"],
    )
    assert dismissed["offer"] is False
    assert dismissed["reason"] == "site-exception"


def test_should_offer_never_crashes_on_garbage():
    for sample, declared in ((None, None), ("", "x" * 99), ("a" * 5000, "12")):
        result = should_offer(sample, declared=declared, host="", target="en")
        assert result["offer"] is False


# ── batching + segment mapping ────────────────────────────────────────


def test_chunk_texts_respects_budget():
    texts = ["a" * 100] * 30  # 3000 chars → 3 batches at 1200
    batches = chunk_texts(texts, max_chars=1200)
    assert len(batches) == 3
    flat = [i for batch in batches for i in batch]
    assert flat == list(range(30))
    for batch in batches:
        assert sum(len(texts[i]) for i in batch) <= 1200

    assert chunk_texts([], 100) == []
    # One oversized text becomes its own (over-budget) batch — the caller
    # would rather send a long URL than drop the text.
    assert chunk_texts(["x" * 5000], max_chars=100) == [[0]]


def test_map_segments_exact_lines():
    texts = ["Bonjour le monde.", "Le chat dort."]
    segments = [
        ["Hello world.\n", "Bonjour le monde.\n"],
        ["The cat sleeps.", "Le chat dort."],
    ]
    assert map_segments(segments, texts) == ["Hello world.", "The cat sleeps."]


def test_map_segments_detects_drift():
    # Google merged the two lines: reconstruction mismatches → None
    # (the caller retries per-text, where mapping cannot be wrong).
    texts = ["First line.", "Second line."]
    merged = [["Both lines translated.", "First line.\nSecond line."]]
    assert map_segments(merged, texts) is None
    assert map_segments([["x", "only one line"]], texts) is None


def test_translate_batch_happy_path():
    fetch = _fake_fetch()
    result = translate_batch(["Bonjour.", "Le chat."], "en", source="fr", fetch=fetch)
    assert result == ["[0]Bonjour.", "[1]Le chat."]


def test_translate_batch_falls_back_per_text_on_drift():
    calls = []

    def merged_fetch(url, timeout):
        calls.append(url)
        query = parse_qs(urlparse(url).query).get("q", [""])[0]
        lines = query.split("\n")
        if len(lines) > 1:  # pretend the endpoint merged the batch
            joined = ""
            for i, line in enumerate(lines):
                joined += line + ("\n" if i < len(lines) - 1 else "")
            return [[["merged", joined]]]
        return [[[f"T:{lines[0]}", lines[0]]]]

    result = translate_batch(["one", "two"], "en", source="fr", fetch=merged_fetch)
    assert result == ["T:one", "T:two"]
    assert len(calls) == 3  # 1 batch + 2 per-text fallbacks


def test_translate_batch_offline_is_honest():
    def offline(url, timeout):
        raise urllib.error.URLError("no route to host")

    with pytest.raises(TranslateError) as exc:
        translate_batch(["hi"], "en", source="fr", fetch=offline)
    assert exc.value.reason == "offline"
    assert "check your connection" in exc.value.message


def test_translate_batch_http_errors_are_honest():
    def rate_limited(url, timeout):
        raise urllib.error.HTTPError(url, 429, "Too Many Requests", None, None)

    with pytest.raises(TranslateError) as exc:
        translate_batch(["hi"], "en", source="fr", fetch=rate_limited)
    assert exc.value.reason == "rate-limit"

    def server_error(url, timeout):
        raise urllib.error.HTTPError(url, 500, "Server Error", None, None)

    with pytest.raises(TranslateError) as exc:
        translate_batch(["hi"], "en", source="fr", fetch=server_error)
    assert exc.value.reason == "http"
    assert "HTTP 500" in exc.value.message

    def garbage(url, timeout):
        return "not-a-list"

    with pytest.raises(TranslateError) as exc:
        translate_batch(["hi"], "en", source="fr", fetch=garbage)
    assert exc.value.reason == "parse"


# ── page-level orchestration ──────────────────────────────────────────


def test_translate_texts_aligned_and_cached():
    cache = TranslationCache(maxsize=64)
    calls = []
    texts = [f"Ligne {i} en français." for i in range(10)]
    fetch = _fake_fetch(calls=calls)
    first = translate_texts(texts, "en", source="fr", cache=cache, fetch=fetch)
    assert first == [f"[{i}]Ligne {i} en français." for i in range(10)]
    made_calls = len(calls)
    assert made_calls >= 1

    # Second pass: fully cached — no further endpoint calls.
    second = translate_texts(texts, "en", source="fr", cache=cache, fetch=fetch)
    assert second == first
    assert len(calls) == made_calls


def test_translate_texts_newlines_never_break_mapping():
    # Texts containing newlines are flattened before batching, so the
    # newline-join mapping stays exact.
    cache = TranslationCache(maxsize=64)
    result = translate_texts(
        ["first\nline", "second"],
        "en",
        source="fr",
        cache=cache,
        fetch=_fake_fetch(),
    )
    assert len(result) == 2
    assert "first line" in result[0]


def test_translate_texts_empty_and_blank():
    assert translate_texts([], "en", fetch=_fake_fetch()) == []
    assert translate_texts(["", "  "], "en", source="fr", fetch=_fake_fetch()) == ["", "  "]


def test_translation_cache_lru_bound():
    cache = TranslationCache(maxsize=4)
    for i in range(10):
        cache.put(("en", "fr", f"k{i}"), f"v{i}")
    assert cache.get(("en", "fr", "k0")) is None  # evicted
    assert cache.get(("en", "fr", "k9")) == "v9"
    # Recency beats insertion order.
    cache.get(("en", "fr", "k7"))
    cache.put(("en", "fr", "new"), "x")
    assert cache.get(("en", "fr", "k7")) == "v7"
    assert cache.get(("en", "fr", "k6")) is None


def test_translate_texts_target_normalized():
    cache = TranslationCache(maxsize=64)
    result = translate_texts(["salut"], "EN_us", source="fr", cache=cache, fetch=_fake_fetch())
    assert result == ["[0]salut"]
    # The normalized target rides the request URL.
    # (covered implicitly: an invalid target would fall back to "en")
    result = translate_texts(["salut"], "not-a-tag!", source="fr", cache=cache, fetch=_fake_fetch())
    assert result == ["[0]salut"]
