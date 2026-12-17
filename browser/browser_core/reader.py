"""Reader Mode — distill a page to a clean, theme-aware article view.

A readability-lite heuristic scores block elements by text density (lots of
paragraph text, few links), clones the winner, strips interactive junk, and
re-renders it in a serif, max-width layout tinted with the active theme.
Pure strings here — fully unit-testable without Qt.

Extracted HTML is untrusted page content. ``sanitize_html`` rebuilds it from
a strict tag/attribute allowlist (dropping scripts, event handlers, styles,
iframes/forms, and non-http(s)/relative URLs) before it is embedded in the
privileged reader page.
"""

from __future__ import annotations

import html as _html
import re
from html.parser import HTMLParser

# Scores every candidate block; the highest text-density one wins. Returns
# JSON {title, html} or "" when the page has nothing worth distilling.
EXTRACT_JS = r"""
(() => {
  const candidates = [...document.querySelectorAll(
    'article, main, [role="main"], .post, .article, .entry-content, .post-content, section, div')];
  let best = null, bestScore = 0;
  for (const el of candidates) {
    const text = (el.innerText || '').trim();
    if (text.length < 500) continue;
    const linkLen = [...el.querySelectorAll('a')]
      .reduce((n, a) => n + (a.innerText || '').length, 0);
    const density = Math.max(0, (text.length - linkLen) / text.length);
    const paras = el.querySelectorAll('p, li').length;
    const score = text.length * density * Math.min(paras, 12);
    if (score > bestScore) { bestScore = score; best = el; }
  }
  if (!best) return '';
  const clone = best.cloneNode(true);
  clone.querySelectorAll(
    'script,style,iframe,form,button,input,nav,aside,svg,noscript,video,footer,header'
  ).forEach(e => e.remove());
  return JSON.stringify({title: document.title, html: clone.innerHTML.slice(0, 400000)});
})()
"""

# ── Sanitizer ─────────────────────────────────────────────────────────

_ALLOWED_TAGS = frozenset(
    {
        "a",
        "abbr",
        "b",
        "bdi",
        "bdo",
        "blockquote",
        "br",
        "caption",
        "cite",
        "code",
        "col",
        "colgroup",
        "dd",
        "del",
        "details",
        "div",
        "dl",
        "dt",
        "em",
        "figcaption",
        "figure",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "hr",
        "i",
        "img",
        "ins",
        "kbd",
        "li",
        "mark",
        "ol",
        "p",
        "pre",
        "q",
        "rp",
        "rt",
        "ruby",
        "s",
        "samp",
        "small",
        "span",
        "strong",
        "sub",
        "summary",
        "sup",
        "table",
        "tbody",
        "td",
        "tfoot",
        "th",
        "thead",
        "time",
        "tr",
        "u",
        "ul",
        "var",
        "wbr",
    }
)
_VOID_TAGS = frozenset({"br", "col", "hr", "img", "wbr"})
# Tags whose entire contents are discarded (not rendered as text).
_DROP_CONTENT_TAGS = frozenset(
    {
        "applet",
        "audio",
        "canvas",
        "embed",
        "frame",
        "frameset",
        "iframe",
        "math",
        "noembed",
        "noframes",
        "noscript",
        "object",
        "script",
        "select",
        "style",
        "svg",
        "template",
        "textarea",
        "title",
        "video",
        "xmp",
    }
)
_GLOBAL_ATTRS = frozenset({"title", "dir", "lang"})
_ALLOWED_ATTRS: dict[str, frozenset[str]] = {
    "a": frozenset({"href", "rel", "hreflang"}),
    "img": frozenset({"src", "alt", "width", "height", "loading"}),
    "td": frozenset({"colspan", "rowspan"}),
    "th": frozenset({"colspan", "rowspan", "scope"}),
    "ol": frozenset({"start", "reversed", "type"}),
    "blockquote": frozenset({"cite"}),
    "q": frozenset({"cite"}),
    "del": frozenset({"cite", "datetime"}),
    "ins": frozenset({"cite", "datetime"}),
    "time": frozenset({"datetime"}),
}
_URL_ATTRS: dict[str, frozenset[str]] = {
    "href": frozenset({"http", "https", "mailto", "tel"}),
    "src": frozenset({"http", "https"}),
    "cite": frozenset({"http", "https"}),
}

_SCHEME_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.\-]*):")
_URL_STRIP_RE = re.compile(r"[\x00-\x20\x7f]+")


def _safe_url(value: str, allowed_schemes: frozenset[str]) -> str:
    """Return a URL safe to emit, or "" when its scheme is not allowed."""
    raw = (value or "").strip()
    if not raw:
        return ""
    # Browsers ignore control chars/whitespace inside a scheme ("java\nscript:").
    probe = _URL_STRIP_RE.sub("", raw)
    match = _SCHEME_RE.match(probe)
    if match:
        return raw if match.group(1).lower() in allowed_schemes else ""
    # No scheme: relative URL, fragment, or query. A colon before any path
    # delimiter would have matched the scheme regex above already.
    return raw


class _Sanitizer(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._out: list[str] = []
        self._open: list[str] = []
        self._drop_depth = 0

    def _attrs(self, tag: str, attrs) -> str:
        allowed = _GLOBAL_ATTRS | _ALLOWED_ATTRS.get(tag, frozenset())
        seen: set[str] = set()
        parts: list[str] = []
        for name, value in attrs:
            name = (name or "").lower()
            if name in seen or name not in allowed:
                continue
            seen.add(name)
            val = "" if value is None else str(value)
            if name in _URL_ATTRS:
                val = _safe_url(val, _URL_ATTRS[name])
                if not val:
                    continue
            parts.append(f' {name}="{_html.escape(val, quote=True)}"')
        return "".join(parts)

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if self._drop_depth:
            if tag in _DROP_CONTENT_TAGS:
                self._drop_depth += 1
            return
        if tag in _DROP_CONTENT_TAGS:
            self._drop_depth = 1
            return
        if tag not in _ALLOWED_TAGS:
            return  # unknown tag dropped, inner text still rendered safely
        self._out.append(f"<{tag}{self._attrs(tag, attrs)}>")
        if tag not in _VOID_TAGS:
            self._open.append(tag)

    def handle_startendtag(self, tag, attrs):
        tag = tag.lower()
        if self._drop_depth:
            return
        if tag not in _ALLOWED_TAGS:
            return
        self._out.append(f"<{tag}{self._attrs(tag, attrs)}>")
        if tag not in _VOID_TAGS:
            self._out.append(f"</{tag}>")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if self._drop_depth:
            if tag in _DROP_CONTENT_TAGS:
                self._drop_depth = max(0, self._drop_depth - 1)
            return
        if tag not in self._open:
            return
        while self._open:
            open_tag = self._open.pop()
            self._out.append(f"</{open_tag}>")
            if open_tag == tag:
                break

    def handle_data(self, data):
        if self._drop_depth or not data:
            return
        self._out.append(_html.escape(data, quote=False))

    def handle_comment(self, data):
        return None

    def handle_decl(self, decl):
        return None

    def handle_pi(self, data):
        return None

    def unknown_decl(self, data):
        return None

    def result(self) -> str:
        while self._open:
            self._out.append(f"</{self._open.pop()}>")
        return "".join(self._out)


def sanitize_html(fragment: str) -> str:
    """Rebuild untrusted HTML using only a strict allowlist of tags/attrs."""
    if not fragment or not isinstance(fragment, str):
        return ""
    parser = _Sanitizer()
    try:
        parser.feed(fragment)
        parser.close()
    except Exception:
        # Fail closed: escape whatever we cannot parse as plain text.
        return _html.escape(fragment, quote=False)
    return parser.result()


# ── Template ──────────────────────────────────────────────────────────

_TEMPLATE = """<!doctype html><html><head><meta charset="utf-8">
<base href="__BASE__">
<title>__TITLE__</title>
<style>
  body { background: __WINDOW__; color: __TEXT__; margin: 0; padding: 40px 20px 80px;
         font-family: Georgia, 'Times New Roman', serif; font-size: 18px;
         line-height: 1.75; }
  article { max-width: 720px; margin: 0 auto; }
  h1.reader-title { font-family: system-ui, sans-serif; font-size: 26px;
    line-height: 1.3; border-bottom: 1px solid __BORDER__; padding-bottom: 16px; }
  .reader-badge { font: 600 11px system-ui; letter-spacing: 1.5px; color: __ACCENT__;
    text-transform: uppercase; margin-bottom: 10px; }
  a { color: __ACCENT__; }
  img { max-width: 100%; height: auto; border-radius: 10px; }
  pre, code { font-family: 'Cascadia Mono', Consolas, monospace;
    background: __CARD__; border-radius: 6px; }
  pre { padding: 14px; overflow-x: auto; border: 1px solid __BORDER__; }
  blockquote { border-left: 3px solid __ACCENT__; margin-left: 0;
    padding-left: 18px; color: __MUTED__; }
</style></head><body>
<article>
  <div class="reader-badge">◈ Reader Mode</div>
  <h1 class="reader-title">__TITLE__</h1>
  __CONTENT__
</article>
</body></html>"""

_PLACEHOLDER_RE = re.compile(r"__[A-Z]+__")


def reader_html(title: str, content_html: str, base_url: str, colors: dict) -> str:
    """The finished reader page. `colors` is a theme palette dict."""
    c = colors if isinstance(colors, dict) else {}

    def _color(key: str, default: str) -> str:
        return _html.escape(str(c.get(key, default)), quote=True)

    values = {
        "__TITLE__": _html.escape(title or "Untitled", quote=True),
        "__BASE__": _html.escape(base_url or "", quote=True),
        "__CONTENT__": sanitize_html(content_html),
        "__WINDOW__": _color("window", "#0b0f1a"),
        "__CARD__": _color("card", "#1a2132"),
        "__BORDER__": _color("border", "#232c42"),
        "__TEXT__": _color("text", "#e8ecf5"),
        "__MUTED__": _color("muted", "#8b93a7"),
        "__ACCENT__": _color("accent", "#5b9dff"),
    }
    # Single pass: values inserted for one placeholder are never re-scanned,
    # so page content containing "__WINDOW__" cannot inject theme values.
    return _PLACEHOLDER_RE.sub(lambda m: values.get(m.group(0), m.group(0)), _TEMPLATE)
