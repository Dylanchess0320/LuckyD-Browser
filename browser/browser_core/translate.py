"""In-page translation engine — free endpoint, no keys, honest offline.

Pipeline: the userscript collects the page's visible text nodes and the
declared ``lang`` attribute, the bridge (translate_bridge.py) hands them
here, and this module detects the page language, batches the texts into
URL-sized requests, and translates them through Google's free, keyless
``translate.googleapis.com`` endpoint (``client=gtx`` — the same public
endpoint tools like translate-shell use; no API key, no paid tier).

Batching trick (verified live, see qa-logs/repro_translate_live.py): the
endpoint newline-joins the batch, returns one segment per input line, and
ECHOES THE ORIGINAL in each segment — so mapping translations back to the
exact input lines is a string-reconstruction check, not a guess. When the
reconstruction mismatches (Google merged/split lines), the batch is retried
as one-request-per-text where mapping cannot be wrong.

Offline / endpoint failure is never papered over: every failure path raises
:class:`TranslateError` with a user-facing message, and the in-page bar shows
it verbatim ("couldn't reach the translation service — check your
connection"). Pure stdlib — fully unit-testable without Qt.
"""

from __future__ import annotations

import json
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict

#: The free, keyless endpoint (client=gtx). No secrets, no paid tier.
ENDPOINT = "https://translate.googleapis.com/translate_a/single"
_USER_AGENT = "Mozilla/5.0 (LuckyDBrowser translate)"
#: Per-request source-char budget. URL-encoded CJK inflates ~3x, so 1200
#: source chars stay comfortably under real-world URL length limits.
MAX_BATCH_CHARS = 1200
#: Worker request timeout (seconds).
REQUEST_TIMEOUT = 10.0
#: LRU cache size — generous enough for a long browsing session, bounded so
#: hostile pages can't grow it forever.
CACHE_SIZE = 4096


class TranslateError(Exception):
    """Honest failure: the endpoint could not be reached or understood.

    ``reason`` is a short machine tag ("offline", "http", "parse",
    "rate-limit"); ``message`` is user-facing and lands verbatim in the
    in-page bar.
    """

    def __init__(self, message: str, reason: str = "offline"):
        super().__init__(message)
        self.message = message
        self.reason = reason


# ── language detection ────────────────────────────────────────────────

# (start, end, language) Unicode block ranges. Approximate by design: the
# blocks are unambiguous enough that script dominance = language for the
# non-Latin scripts (CJK split by kana/hangul presence).
_SCRIPT_RANGES: tuple[tuple[int, int, str], ...] = (
    (0x3040, 0x30FF, "ja"),  # Hiragana + Katakana
    (0xAC00, 0xD7AF, "ko"),  # Hangul syllables
    (0x4E00, 0x9FFF, "zh"),  # CJK unified ideographs
    (0x0400, 0x04FF, "ru"),  # Cyrillic
    (0x0600, 0x06FF, "ar"),
    (0x0590, 0x05FF, "he"),
    (0x0370, 0x03FF, "el"),
    (0x0E00, 0x0E7F, "th"),
    (0x0900, 0x097F, "hi"),  # Devanagari
    (0x0530, 0x058F, "hy"),  # Armenian
    (0x10A0, 0x10FF, "ka"),  # Georgian
)

#: Display names for the codes this module can offer/detect.
LANGUAGE_NAMES: dict[str, str] = {
    "ar": "Arabic",
    "hy": "Armenian",
    "zh": "Chinese",
    "en": "English",
    "fr": "French",
    "ka": "Georgian",
    "de": "German",
    "el": "Greek",
    "he": "Hebrew",
    "hi": "Hindi",
    "it": "Italian",
    "ja": "Japanese",
    "ko": "Korean",
    "pt": "Portuguese",
    "ru": "Russian",
    "es": "Spanish",
    "th": "Thai",
    "tr": "Turkish",
    "uk": "Ukrainian",
    "vi": "Vietnamese",
}

_TAG_RE = re.compile(r"^([a-z]{2,3})(?:[-_][A-Za-z0-9]{2,8})?$")


def normalize_lang_tag(tag: str) -> str:
    """``fr-FR`` → ``fr``; invalid/oversized tags → ``""``."""
    raw = str(tag or "").strip().lower()
    if not raw:
        return ""
    match = _TAG_RE.match(raw)
    return match.group(1) if match else ""


def detect_language(sample: str, declared: str = "") -> str:
    """Best-effort page language from a text sample + the declared tag.

    Non-Latin scripts win on dominance (>= 8 letters of that script in the
    sample); kana beats Han (Japanese pages mix both). For Latin-script
    pages the heuristic cannot tell languages apart, so the declared
    ``lang`` attribute is trusted when it is a valid tag — English-only
    samples with no declaration return ``""`` (no offer, the honest answer).
    """
    counts: dict[str, int] = {}
    letters = 0
    for ch in str(sample or "")[:4000]:
        code = ord(ch)
        if not ch.isalpha():
            continue
        letters += 1
        for start, end, lang in _SCRIPT_RANGES:
            if start <= code <= end:
                counts[lang] = counts.get(lang, 0) + 1
                break
    if letters:
        for lang, count in counts.items():
            if count >= 8 and count / letters >= 0.05:
                # Japanese pages mix kana with Han — kana is the tell.
                if lang == "zh" and counts.get("ja", 0) >= 3:
                    return "ja"
                return lang
    tag = normalize_lang_tag(declared)
    return tag if tag else ""


def should_offer(
    sample: str,
    declared: str,
    host: str = "",
    target: str = "en",
    site_exceptions: list[str] | None = None,
) -> dict:
    """Decide whether the in-page translate bar should appear.

    ``site_exceptions`` are HOSTS the user dismissed ("never this site").
    Returns ``{offer, source, source_name, target, reason}`` — the
    userscript renders it as-is. Reasons: "same-language",
    "not-enough-text", "site-exception", "unknown-language" (all honest
    no-offer states).
    """
    target = normalize_lang_tag(target) or "en"
    text = str(sample or "")
    if len(text.strip()) < 120:
        return {"offer": False, "source": "", "target": target, "reason": "not-enough-text"}
    source = detect_language(text, declared)
    if not source:
        return {"offer": False, "source": "", "target": target, "reason": "unknown-language"}
    if source == target:
        return {"offer": False, "source": source, "target": target, "reason": "same-language"}
    if str(host or "").lower() in [str(h or "").lower() for h in (site_exceptions or [])]:
        return {"offer": False, "source": source, "target": target, "reason": "site-exception"}
    return {
        "offer": True,
        "source": source,
        "source_name": LANGUAGE_NAMES.get(source, source),
        "target": target,
        "target_name": LANGUAGE_NAMES.get(target, target),
        "reason": "ok",
    }


# ── batching + response mapping ──────────────────────────────────────


def chunk_texts(texts: list[str], max_chars: int = MAX_BATCH_CHARS) -> list[list[int]]:
    """Group indices into batches whose source chars fit one request."""
    batches: list[list[int]] = []
    current: list[int] = []
    size = 0
    for idx, text in enumerate(texts):
        length = len(text)
        if current and size + length > max_chars:
            batches.append(current)
            current, size = [], 0
        current.append(idx)
        size += length
    if current:
        batches.append(current)
    return batches


def _clean_for_batch(text: str) -> str:
    """Newlines inside one text would break the per-line mapping — flatten."""
    return str(text).replace("\r", " ").replace("\n", " ")


def map_segments(segments: list, texts: list[str]) -> list[str] | None:
    """Map endpoint segments back to the exact input lines, or None.

    The endpoint echoes each line's original (newline attached to the line
    that closes it), so exact reconstruction is checkable: the joined
    originals must equal the newline-joined input. Any drift (merged or
    split lines) returns None and the caller falls back to per-text
    requests where mapping cannot be wrong.
    """
    if not segments or len(segments) < len(texts):
        return None
    joined = "\n".join(texts)
    orig_parts = [str(seg[1]) if len(seg) > 1 else "" for seg in segments]
    trans_parts = [str(seg[0]) if seg else "" for seg in segments]
    if "".join(orig_parts) != joined:
        return None
    translated = "".join(trans_parts)
    lines = translated.split("\n")
    return lines if len(lines) == len(texts) else None


# ── endpoint access ──────────────────────────────────────────────────


def _fetch(url: str, timeout: float) -> list:
    """One GET to the free endpoint; returns the parsed JSON array."""
    request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    # Defense in depth: _request_url only ever builds this fixed HTTPS
    # endpoint, but reject anything else before handing it to urlopen.
    if urllib.parse.urlsplit(url).scheme != "https" or not url.startswith(ENDPOINT + "?"):
        raise TranslateError("Refusing a non-HTTPS translation request.", "offline")
    # Bandit B310 flags urlopen on any dynamic string; the scheme/host check
    # above makes file: and custom schemes impossible.
    with urllib.request.urlopen(request, timeout=timeout) as response:  # nosec B310
        data = json.loads(response.read().decode("utf-8"))
    if not isinstance(data, list) or not data or not isinstance(data[0], list):
        raise TranslateError("Unexpected translation response shape.", "parse")
    return data


def _call_fetch(fetch, url: str, timeout: float) -> list:
    """Run a fetcher with the honest-failure translation applied.

    The wrapping lives HERE (not inside _fetch) so injected fetchers —
    tests, future engines — get the same TranslateError contract.
    """
    try:
        return fetch(url, timeout)
    except TranslateError:
        raise
    except urllib.error.HTTPError as exc:
        if exc.code in (429, 503):
            raise TranslateError(
                "The free translation service is rate-limiting us — try again in a minute.",
                "rate-limit",
            ) from exc
        raise TranslateError(f"The translation service returned HTTP {exc.code}.", "http") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise TranslateError(
            "Couldn't reach the translation service — check your connection.", "offline"
        ) from exc
    except (ValueError, UnicodeDecodeError) as exc:
        raise TranslateError(
            "The translation service returned an unreadable response.", "parse"
        ) from exc


def _request_url(texts: list[str], target: str, source: str) -> str:
    query = "\n".join(_clean_for_batch(t) for t in texts)
    params = urllib.parse.urlencode(
        {"client": "gtx", "sl": source or "auto", "tl": target, "dt": "t", "q": query}
    )
    return f"{ENDPOINT}?{params}"


def translate_batch(
    texts: list[str],
    target: str,
    source: str = "auto",
    timeout: float = REQUEST_TIMEOUT,
    fetch=None,
) -> list[str]:
    """Translate a newline-joined batch; falls back to per-text on mismatch."""
    if not texts:
        return []
    fetch = fetch or _fetch
    data = _call_fetch(fetch, _request_url(texts, target, source), timeout)
    mapped = map_segments(data[0], [_clean_for_batch(t) for t in texts])
    if mapped is not None:
        return mapped
    # Mapping drift (rare): ask per-text so each answer is unambiguous.
    results: list[str] = []
    for text in texts:
        single = _call_fetch(fetch, _request_url([text], target, source), timeout)
        mapped_one = map_segments(single[0], [_clean_for_batch(text)])
        if mapped_one is None:
            raise TranslateError("Unexpected translation response shape.", "parse")
        results.append(mapped_one[0])
    return results


# ── page-level orchestration ──────────────────────────────────────────


class TranslationCache:
    """Thread-safe bounded LRU keyed by (target, source, text)."""

    def __init__(self, maxsize: int = CACHE_SIZE):
        self._data: OrderedDict[tuple[str, str, str], str] = OrderedDict()
        self._maxsize = maxsize
        self._lock = threading.Lock()

    def get(self, key: tuple[str, str, str]) -> str | None:
        with self._lock:
            if key not in self._data:
                return None
            self._data.move_to_end(key)
            return self._data[key]

    def put(self, key: tuple[str, str, str], value: str) -> None:
        with self._lock:
            self._data[key] = value
            self._data.move_to_end(key)
            while len(self._data) > self._maxsize:
                self._data.popitem(last=False)


#: Process-wide cache — the bridge uses this instance.
CACHE = TranslationCache()


def translate_texts(
    texts: list[str],
    target: str,
    source: str = "auto",
    cache: TranslationCache | None = None,
    timeout: float = REQUEST_TIMEOUT,
    fetch=None,
    max_chars: int = MAX_BATCH_CHARS,
) -> list[str]:
    """Translate a page's visible texts; results aligned 1:1 with inputs.

    Cached lines never re-hit the endpoint (retranslating a page after a
    partial failure is cheap). Raises :class:`TranslateError` on the first
    real failure — the bridge shows the message in the page bar verbatim.
    """
    target = normalize_lang_tag(target) or "en"
    cache = cache or CACHE
    clean = [_clean_for_batch(t) for t in texts]
    results: list[str | None] = [None] * len(clean)
    pending: list[int] = []
    for idx, text in enumerate(clean):
        if not text.strip():
            results[idx] = text
            continue
        hit = cache.get((target, source, text))
        if hit is not None:
            results[idx] = hit
        else:
            pending.append(idx)
    for batch in chunk_texts([clean[i] for i in pending], max_chars):
        indices = [pending[i] for i in batch]
        translated = translate_batch(
            [clean[i] for i in indices], target, source, timeout=timeout, fetch=fetch
        )
        if len(translated) != len(indices):
            raise TranslateError("Unexpected translation response shape.", "parse")
        for local_idx, value in enumerate(translated):
            results[indices[local_idx]] = value
            cache.put((target, source, clean[indices[local_idx]]), value)
    return [value if value is not None else clean[i] for i, value in enumerate(results)]
