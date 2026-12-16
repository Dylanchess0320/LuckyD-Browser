"""Adblock Plus filter engine — EasyList/EasyPrivacy-scale network rules.

Parses the Adblock Plus 2.0 filter syntax used by EasyList and
EasyPrivacy and matches requests fast enough to run inside Qt's
``interceptRequest`` (which fires on the IO thread for every request):

* ``||host^`` rules are indexed by host literal: a request walks its own
  host labels (``a.b.c.com`` → 5 lookups), never the rule list.
* other rules are bucketed by their longest literal token; a request
  tokenizes its URL and only tests the handful of rules sharing a token.
* rules with no usable literal (pure wildcards/regex) are rare and kept
  in one small always-tested bucket.
* compiled regexes are created lazily per rule and cached, so only
  rules that actually fire ever pay compilation cost.

Cosmetic rules (``##.selector``) and cosmetic-only options
(``$elemhide``/``$generichide``) are ignored — this engine is the network
layer. ``$document``/``$popup`` rules are skipped entirely: LuckyD never
cancels top-level navigations (Qt WebEngine CHECK crash, see
adblock.py), so there is nothing for them to do.

List CONTENT is never redistributed with LuckyD (EasyList is GPL): the
catalog in filter_lists.py carries upstream URLs and the browser fetches
lists on demand into its user data dir.
"""

from __future__ import annotations

import contextlib
import re
from dataclasses import dataclass, field
from pathlib import Path

# ── Qt WebEngine resource types (QWebEngineUrlRequestInfo.ResourceType) ──
RT_SCRIPT = 3
RT_STYLESHEET = 2
RT_IMAGE = 4
RT_FONT = 5
RT_SUBRESOURCE = 6
RT_OBJECT = 7
RT_MEDIA = 8
RT_WORKER = 9
RT_SHARED_WORKER = 10
RT_PREFETCH = 11
RT_FAVICON = 12
RT_XHR = 13
RT_PING = 14
RT_SERVICE_WORKER = 15
RT_PLUGIN_RESOURCE = 17
RT_SUBFRAME = 1
RT_WEBSOCKET = 254
RT_UNKNOWN = 255

#: ABP option name -> the Qt resource types it covers.
_OPTION_TYPES: dict[str, frozenset[int]] = {
    "script": frozenset({RT_SCRIPT, RT_SERVICE_WORKER, RT_WORKER, RT_SHARED_WORKER}),
    "image": frozenset({RT_IMAGE, RT_FAVICON}),
    "stylesheet": frozenset({RT_STYLESHEET}),
    "subdocument": frozenset({RT_SUBFRAME}),
    "object": frozenset({RT_OBJECT, RT_PLUGIN_RESOURCE}),
    "object-subrequest": frozenset({RT_OBJECT, RT_PLUGIN_RESOURCE}),
    "xmlhttprequest": frozenset({RT_XHR}),
    "ping": frozenset({RT_PING}),
    "media": frozenset({RT_MEDIA}),
    "font": frozenset({RT_FONT}),
    "websocket": frozenset({RT_WEBSOCKET}),
    "other": frozenset({RT_SUBRESOURCE, RT_PREFETCH, RT_UNKNOWN}),
}

#: Options that only affect top-level navigations or cosmetics — a rule
#: carrying ONLY these never blocks a subresource. Dropped from the type
#: set when combined with real types.
_UNSUPPORTED_OPTIONS = frozenset(
    {
        "document",
        "popup",
        "elemhide",
        "generichide",
        "genericblock",
        "csp",
        "rewrite",
        "removeparam",
        "replace",
        "strict1p",
        "strict3p",
        "specifichide",
        "ghide",
        "ehide",
        "shide",
    }
)

_TOKEN_RE = re.compile(r"[a-z0-9]{3,}")
_SEP_CLASS = r"(?:[^a-zA-Z0-9_%.\-]|$)"


@dataclass(slots=True)
class _Rule:
    """One parsed network filter (block or exception)."""

    raw: str
    pattern: str  # URL pattern, options stripped
    is_exception: bool = False
    types: frozenset[int] | None = None  # None = applies to every type
    third_party: bool | None = None  # None = no third-party constraint
    match_case: bool = False
    domain_include: frozenset[str] = frozenset()
    domain_exclude: frozenset[str] = frozenset()
    # Host anchoring (``||``): exact host literal (no regex needed when
    # the pattern is exactly ``||host^``).
    host: str | None = None
    _rx: re.Pattern | None = field(default=None, repr=False, compare=False)

    # ── compilation ──────────────────────────────────────────────────
    def _regex(self) -> re.Pattern:
        if self._rx is not None:
            return self._rx
        text = self.pattern
        # ABP regex rule: wrapped in slashes, e.g. /ad\d+/$script.
        if len(text) > 2 and text.startswith("/") and text.endswith("/"):
            body = text[1:-1]
            try:
                if self.match_case:
                    self._rx = re.compile(body)
                else:
                    self._rx = re.compile(body, re.IGNORECASE)
            except re.error:
                # A malformed regex in the wild must never take the
                # interceptor down: this rule simply never fires.
                self._rx = re.compile(r"(?!)x")  # unmatchable
            return self._rx
        if text.startswith("||"):
            # Domain anchor: scheme, optional subdomains, then the literal.
            body = self._regex_body(text[2:])
            rx = "^https?://(?:[^/?#]*\\.)?" + body
        elif text.startswith("|"):
            rx = "^" + self._regex_body(text[1:])
        else:
            rx = self._regex_body(text)
        if text.endswith("|"):
            # _regex_body escaped the trailing pipe as "\|" (two chars):
            # strip BOTH or the leftover backslash turns the end anchor
            # into a literal "$" and the rule silently never matches.
            rx = rx[:-2] + "$"
        if not self.match_case:
            self._rx = re.compile(rx, re.IGNORECASE)
        else:
            self._rx = re.compile(rx)
        return self._rx

    @staticmethod
    def _regex_body(body: str) -> str:
        out: list[str] = []
        for ch in body:
            if ch == "^":
                out.append(_SEP_CLASS)
            elif ch == "*":
                out.append(".*")
            else:
                out.append(re.escape(ch))
        return "".join(out)

    # ── matching ──────────────────────────────────────────────────────
    def host_matches(self, host: str) -> bool:
        """Host-anchor check for ``||host`` patterns (no regex needed)."""
        if self.host is None:
            return False
        return host == self.host or host.endswith("." + self.host)

    def url_matches(self, url: str) -> bool:
        return self._regex().search(url) is not None

    def type_matches(self, resource_type: int) -> bool:
        if self.types is None:
            return True
        return resource_type in self.types

    def party_matches(self, first_party_host: str, request_host: str) -> bool:
        if self.third_party is None:
            return True
        third = _base_domain(first_party_host) != _base_domain(request_host)
        return third == self.third_party

    def domain_option_matches(self, first_party_host: str) -> bool:
        if self.domain_exclude and _host_in_list(first_party_host, self.domain_exclude):
            return False
        if self.domain_include:
            return _host_in_list(first_party_host, self.domain_include)
        return True


def _run_keys(run: str) -> list[str]:
    """Lookup keys for one alphanumeric URL run: the whole run plus its
    substrings of length >= 3 (rule tokens may sit inside longer runs).

    Enumeration is O(len^2) but URL runs are short in practice; runs
    longer than 32 characters (rare) only probe prefix/suffix windows
    to bound the cost.
    """
    n = len(run)
    if n < 4:
        return [run]
    keys: list[str] = [run]
    if n > 32:
        for length in range(3, 33):
            keys.append(run[:length])
            keys.append(run[-length:])
        return keys
    for length in range(3, n):
        for start in range(0, n - length + 1):
            keys.append(run[start : start + length])
    return keys


def _base_domain(host: str) -> str:
    """Approximate registrable domain (last two labels).

    Not a full Public Suffix List implementation: ``a.co.uk`` and
    ``b.co.uk`` compare as different sites (good), while the rare
    third-level suffixes (``a.example.co.uk`` vs ``b.example.co.uk``)
    compare as equal (slightly over-broad third-party detection).
    """
    host = (host or "").lower().strip(".")
    if not host:
        return ""
    labels = host.split(".")
    if len(labels) >= 2:
        return ".".join(labels[-2:])
    return host


def _host_in_list(host: str, hosts: frozenset[str]) -> bool:
    """ABP ``domain=`` matching: literal hosts or ``prefix.*`` wildcards."""
    host = (host or "").lower()
    for h in hosts:
        if h.endswith(".*"):
            prefix = h[:-2]
            if host == prefix or host.startswith(prefix + "."):
                return True
        elif host == h or host.endswith("." + h):
            return True
    return False


class _Index:
    """Rule index for one polarity (blocks or exceptions)."""

    def __init__(self) -> None:
        # host literal -> rules anchored on that host
        self.by_host: dict[str, list[_Rule]] = {}
        # token -> rules containing that token (non-host-anchored)
        self.by_token: dict[str, list[_Rule]] = {}
        # rules with no usable literal token
        self.tokenless: list[_Rule] = []

    def add(self, rule: _Rule, token: str | None) -> None:
        if rule.host is not None and token is None:
            self.by_host.setdefault(rule.host, []).append(rule)
        elif token:
            self.by_token.setdefault(token, []).append(rule)
        else:
            self.tokenless.append(rule)

    def candidates(self, url: str, host: str) -> list[_Rule]:
        """Rules that could possibly match this request (superset)."""
        found: list[_Rule] = []
        # Walk the request host's labels for host-anchored rules.
        label = host
        while label:
            bucket = self.by_host.get(label)
            if bucket:
                found.extend(bucket)
            _, _, label = label.partition(".")
        # Token buckets: a rule's literal token may sit INSIDE a longer
        # alphanumeric run of the URL (pattern "/adx\d+/" indexes "adx",
        # the URL run is "adx123"), so enumerate substrings of each run,
        # not just the whole run. Exact-run hits dominate in practice.
        lowered = url.lower()
        seen: set[str] = set()
        for match in _TOKEN_RE.finditer(lowered):
            run = match.group(0)
            for key in _run_keys(run):
                if key in seen:
                    continue
                seen.add(key)
                bucket = self.by_token.get(key)
                if bucket:
                    found.extend(bucket)
        found.extend(self.tokenless)
        return found


def _parse_options(rule_text: str) -> dict[str, object] | None:
    """Parse ``$``-options; returns None when the rule should be dropped.

    Returns a dict with keys: types, third_party, match_case,
    domain_include, domain_exclude.
    """
    types: set[int] | None = None
    third_party: bool | None = None
    match_case = False
    domain_include: set[str] = set()
    domain_exclude: set[str] = set()
    unsupported_only = True

    for opt in rule_text.split(","):
        opt = opt.strip().lower()
        if not opt:
            continue
        negated = opt.startswith("~")
        name = opt[1:] if negated else opt
        if name == "third-party":
            third_party = not negated
            unsupported_only = False
        elif name == "match-case":
            match_case = True
            unsupported_only = False
        elif name.startswith("domain="):
            raw = opt.split("=", 1)[1]
            for part in raw.split("|"):
                part = part.strip().lower()
                if not part:
                    continue
                if part.startswith("~"):
                    domain_exclude.add(part[1:])
                else:
                    domain_include.add(part)
            unsupported_only = False
        elif name in _OPTION_TYPES:
            if negated:
                if types is None:
                    types = set(_ALL_RESOURCE_TYPES)
                types -= set(_OPTION_TYPES[name])
            else:
                types = (types or set()) | set(_OPTION_TYPES[name])
            unsupported_only = False
        elif name in _UNSUPPORTED_OPTIONS:
            continue  # dropped; if nothing real remains the rule dies below
        else:
            # Unknown option: EasyList dialects keep evolving; a rule we
            # cannot fully understand must never half-fire. Drop it.
            return None
    if unsupported_only and (types is None):
        # Nothing but document/popup/cosmetic options — nothing this
        # engine can enforce.
        return None
    if types is not None and not types:
        # Every real type was negated away (e.g. $~script,image with a
        # typo) — dead rule.
        return None
    return {
        "types": frozenset(types) if types is not None else None,
        "third_party": third_party,
        "match_case": match_case,
        "domain_include": frozenset(domain_include),
        "domain_exclude": frozenset(domain_exclude),
    }


_ALL_RESOURCE_TYPES = frozenset(
    {
        RT_SCRIPT,
        RT_SERVICE_WORKER,
        RT_WORKER,
        RT_SHARED_WORKER,
        RT_IMAGE,
        RT_FAVICON,
        RT_STYLESHEET,
        RT_SUBFRAME,
        RT_OBJECT,
        RT_PLUGIN_RESOURCE,
        RT_XHR,
        RT_PING,
        RT_MEDIA,
        RT_FONT,
        RT_WEBSOCKET,
        RT_SUBRESOURCE,
        RT_PREFETCH,
        RT_UNKNOWN,
    }
)


def _extract_host_anchor(pattern: str) -> str | None:
    """Exact host literal when the pattern is ``||host`` or ``||host^``."""
    if not pattern.startswith("||"):
        return None
    body = pattern[2:]
    if body.endswith("^"):
        body = body[:-1]
    if not body or "*" in body or "^" in body:
        return None
    if not re.fullmatch(r"[a-z0-9.\-]+", body, re.IGNORECASE):
        return None
    return body.lower()


def _best_token(pattern: str) -> str | None:
    """Longest literal alphanumeric run in the pattern, for bucketing."""
    body = pattern
    if body.startswith("||"):
        body = body[2:]
    elif body.startswith("|"):
        body = body[1:]
    body = body.rstrip("|").rstrip("^")
    tokens = _TOKEN_RE.findall(body.lower())
    return max(tokens, key=len) if tokens else None


def parse_line(line: str) -> _Rule | None:
    """Parse one filter-list line into a rule, or None to skip it."""
    line = line.strip()
    if not line or line.startswith("!") or line.startswith("["):
        return None
    # Cosmetic/element-hiding rules have no network meaning here.
    if "##" in line or "#@#" in line or "#?#" in line or "#$#" in line:
        return None
    is_exception = line.startswith("@@")
    body = line[2:] if is_exception else line

    parsed: dict[str, object] | None = None
    pattern = body
    # A pure regex rule (``/…/``) carries no options: a ``$`` inside the
    # slashes belongs to the regex itself (``…$`` end anchor, ``\$``
    # literal), never to an option list. Splitting on it fed the
    # option parser garbage and silently dropped the rule, while the
    # matcher (``_Rule._regex``) fully supports ``/…/`` bodies — the
    # parser must recognise the same form it can enforce.
    pure_regex = len(body) > 2 and body.startswith("/") and body.endswith("/")
    if "$" in body and not pure_regex:
        # Only the LAST ``$`` separates options; patterns may contain $.
        pattern, _, opt_text = body.rpartition("$")
        if opt_text:
            parsed = _parse_options(opt_text)
            if parsed is None:
                return None
    opts = parsed or {}
    if not pattern:
        return None

    host = _extract_host_anchor(pattern)
    return _Rule(
        raw=line,
        pattern=pattern,
        is_exception=is_exception,
        types=opts.get("types"),  # type: ignore[arg-type]
        third_party=opts.get("third_party"),  # type: ignore[arg-type]
        match_case=bool(opts.get("match_case")),
        domain_include=opts.get("domain_include", frozenset()),  # type: ignore[arg-type]
        domain_exclude=opts.get("domain_exclude", frozenset()),  # type: ignore[arg-type]
        host=host,
    )


class FilterSet:
    """A compiled set of ABP network rules (blocks + exceptions)."""

    def __init__(self) -> None:
        self.blocks = _Index()
        self.exceptions = _Index()
        self.rule_count = 0
        self.exception_count = 0
        self.skipped_count = 0

    # ── loading ───────────────────────────────────────────────────────
    def parse_text(self, text: str) -> None:
        lines = text.splitlines()
        # Pass 1: collect ``$badfilter`` targets — ABP semantics say the
        # exact rule text minus the badfilter option is disabled.
        badfilters: set[str] = set()
        for line in lines:
            body = line.strip()
            if body.startswith("@@"):
                body = body[2:]
            if "$badfilter" not in body.lower():
                continue
            pattern, _, opt_text = body.rpartition("$")
            opts = [o.strip().lower() for o in opt_text.split(",") if o.strip()]
            if "badfilter" in opts and pattern:
                keep = [
                    o for o in opt_text.split(",") if o.strip().lower() != "badfilter" and o.strip()
                ]
                badfilters.add(pattern if not keep else f"{pattern}${','.join(keep)}")
        # Pass 2: parse and index, honouring badfilters.
        for line in lines:
            rule = parse_line(line)
            if rule is None:
                if line.strip() and not line.strip().startswith(("!", "[")):
                    self.skipped_count += 1
                continue
            key = rule.raw[2:] if rule.raw.startswith("@@") else rule.raw
            if key.lower() in badfilters:
                self.skipped_count += 1
                continue
            token = None
            if rule.host is None or rule.pattern != f"||{rule.host}^":
                # Case-sensitive rules cannot use the lowercased token
                # buckets (a differently-cased URL would miss its
                # bucket); they ride the small always-tested list.
                token = None if rule.match_case else _best_token(rule.pattern)
            if rule.is_exception:
                self.exceptions.add(rule, token)
                self.exception_count += 1
            else:
                self.blocks.add(rule, token)
                self.rule_count += 1

    def parse_file(self, path: Path) -> None:
        with contextlib.suppress(Exception):
            self.parse_text(Path(path).read_text(encoding="utf-8", errors="replace"))

    # ── matching ──────────────────────────────────────────────────────
    def _match_index(
        self,
        index: _Index,
        url: str,
        host: str,
        resource_type: int,
        first_party_host: str,
    ) -> _Rule | None:
        lowered = url.lower()
        for rule in index.candidates(lowered, host):
            if rule.host is not None and rule.pattern == f"||{rule.host}^":
                if not rule.host_matches(host):
                    continue
            elif not rule.url_matches(url):
                continue
            if not rule.type_matches(resource_type):
                continue
            if not rule.party_matches(first_party_host, host):
                continue
            if not rule.domain_option_matches(first_party_host):
                continue
            return rule
        return None

    def match(
        self, url: str, host: str, resource_type: int, first_party_host: str = ""
    ) -> _Rule | None:
        """The block rule that fires for this request, or None.

        Exceptions (``@@``) win over blocks, mirroring ABP precedence.
        """
        host = (host or "").lower()
        block = self._match_index(self.blocks, url, host, resource_type, first_party_host)
        if block is None:
            return None
        exc = self._match_index(self.exceptions, url, host, resource_type, first_party_host)
        if exc is not None:
            return None
        return block

    # ── stats ────────────────────────────────────────────────────────
    def stats(self) -> dict[str, int]:
        return {
            "rules": self.rule_count,
            "exceptions": self.exception_count,
            "skipped": self.skipped_count,
            "host_anchored": sum(len(v) for v in self.blocks.by_host.values()),
            "token_buckets": len(self.blocks.by_token),
            "tokenless": len(self.blocks.tokenless),
        }


def load_filter_dir(directory: Path) -> FilterSet:
    """Compile every ``*.txt`` in ``directory`` into one FilterSet."""
    fs = FilterSet()
    directory = Path(directory)
    if directory.is_dir():
        for path in sorted(directory.glob("*.txt")):
            fs.parse_file(path)
    return fs
