"""LuckyD LSP server — a real stdio Language Server Protocol process.

The single-shot diagnostics tool (tools/lsp_diagnostics.py) answers "is
this file correct" per call; this module is the next depth step: an
always-on server an EDITOR can attach to for hover, go-to-definition,
references and LIVE diagnostics with incremental edits:

    python lsp_server.py            # LSP over stdio (Content-Length framing)

Protocol: LSP 3.17 subset — initialize/initialized/shutdown/exit,
textDocument/didOpen/didChange (INCREMENTAL range edits, UTF-16 position
math), didSave/didClose, hover, definition, references,
publishDiagnostics.

Engines, per language:
* hover/definition/references → jedi (same engine as the LspX tools —
  one navigation source of truth across CLI and editor);
* diagnostics → the real compilers via tools.lsp_diagnostics engines
  (pyright → mypy fallback for Python, tsc for TS/JS), debounced on
  change, immediate on save. When no engine is installed the server
  says so in a single warning diagnostic instead of guessing.

Scope note (recorded for the status file): documentSymbol, rename and
completion are the natural next steps; the pieces here are the
hover/diagnostics/definition parity the round asked for.
"""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

#: Debounce between the last edit and the diagnostics run (seconds).
_DIAG_DEBOUNCE = 1.2
_DIAG_THREAD_TIMEOUT = 150.0

SEVERITY_MAP = {"error": 1, "warning": 2, "information": 3, "hint": 4}


# ── base protocol: Content-Length framing over stdio ──────────────────


def _read_message(stream) -> dict | None:
    """Read one ``Content-Length``-framed JSON message. None at EOF."""
    headers: dict[str, str] = {}
    while True:
        line = stream.readline()
        if not line:
            return None
        if line in (b"\r\n", b"\n"):
            break
        name, _, value = line.decode("ascii", errors="replace").partition(":")
        headers[name.strip().lower()] = value.strip()
    try:
        length = int(headers.get("content-length", "0"))
    except ValueError:
        return None
    if length <= 0:
        return None
    body = stream.read(length)
    if len(body) < length:
        return None
    try:
        return json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None


class Outbound:
    """Thread-safe writer: requests/notifications from any thread."""

    def __init__(self, stream):
        self._stream = stream
        self._lock = threading.Lock()

    def send(self, payload: dict) -> None:
        try:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        except (TypeError, ValueError):
            return
        with self._lock:
            self._stream.write(f"Content-Length: {len(body)}\r\n\r\n".encode("ascii"))
            self._stream.write(body)
            self._stream.flush()

    def respond(self, request_id, result) -> None:
        self.send({"jsonrpc": "2.0", "id": request_id, "result": result})

    def notify(self, method: str, params: dict) -> None:
        self.send({"jsonrpc": "2.0", "method": method, "params": params})


# ── position math (LSP: UTF-16 code units, 0-based line/character) ──────


def _utf16_units_to_index(text: str, units: int) -> int:
    """UTF-16 code units → Python char index within one line.

    Positions landing inside a surrogate pair clamp to the character's
    start (editors never split pairs; a mid-pair index is malformed).
    """
    encoded = text.encode("utf-16-le", errors="replace")
    cut = max(0, min(units * 2, len(encoded)))
    if cut >= 2 and cut < len(encoded):
        unit = int.from_bytes(encoded[cut - 2 : cut], "little")
        if 0xD800 <= unit <= 0xDBFF:  # boundary sits inside an astral char
            cut -= 2
    return len(encoded[:cut].decode("utf-16-le", errors="ignore"))


def offset_of(text: str, line: int, character: int) -> int:
    """UTF-16-aware LSP position → Python str offset."""
    lines = text.split("\n")
    if line < 0:
        return 0
    if line >= len(lines):
        return len(text)
    before = sum(len(part) + 1 for part in lines[:line])
    return min(before + _utf16_units_to_index(lines[line], character), len(text))


def position_of(text: str, offset: int) -> dict:
    """Python str offset → UTF-16 LSP position."""
    offset = max(0, min(offset, len(text)))
    head = text[:offset]
    line = head.count("\n")
    line_start = head.rfind("\n") + 1
    tail = text[line_start:offset]
    character = len(tail.encode("utf-16-le", errors="replace")) // 2
    return {"line": line, "character": character}


def apply_changes(text: str, changes: list[dict]) -> str:
    """Apply one didChange batch: full replacement or incremental ranges."""
    for change in changes or []:
        new_text = str(change.get("text", ""))
        rng = change.get("range")
        if not rng:
            text = new_text
            continue
        start = rng.get("start", {}) or {}
        end = rng.get("end", {}) or {}
        start_off = offset_of(text, int(start.get("line", 0)), int(start.get("character", 0)))
        end_off = offset_of(text, int(end.get("line", 0)), int(end.get("character", 0)))
        if end_off < start_off:
            start_off, end_off = end_off, start_off
        text = text[:start_off] + new_text + text[end_off:]
    return text


_WORD_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")


def _word_at(text: str, line: int, character: int) -> str:
    """Identifier under an LSP position ("" when the cursor sits on
    whitespace or an empty line). A cursor just AFTER a word still
    resolves to that word, the way editors treat hover clicks."""
    lines = text.split("\n")
    if line < 0 or line >= len(lines):
        return ""
    source_line = lines[line]
    idx = _utf16_units_to_index(source_line, character)
    if idx >= len(source_line) or source_line[idx] not in _WORD_CHARS:
        if idx > 0 and source_line[idx - 1] in _WORD_CHARS:
            idx -= 1
        else:
            return ""
    start = end = idx
    while start > 0 and source_line[start - 1] in _WORD_CHARS:
        start -= 1
    while end < len(source_line) and source_line[end] in _WORD_CHARS:
        end += 1
    return source_line[start:end]


# ── jedi-backed navigation (same engine as tools/lsp_tools.py) ────────


def _jedi():
    try:
        import jedi

        return jedi
    except ImportError:
        return None


def _uri_to_path(uri: str) -> Path:
    from urllib.parse import unquote, urlparse
    from urllib.request import url2pathname

    raw = str(uri or "")
    parsed = urlparse(raw)
    if parsed.scheme == "file":
        # url2pathname handles both POSIX (/home/...) and Windows (/C:/...) paths.
        # Keep compatibility with malformed 4-slash URIs like file:////home/...
        path_str = url2pathname(unquote(parsed.path))
        if parsed.netloc and parsed.netloc.lower() != "localhost":
            path_str = f"//{parsed.netloc}{path_str}"
        if path_str.startswith(("//", "\\\\")) and not (
            parsed.netloc and parsed.netloc.lower() != "localhost"
        ):
            path_str = "/" + path_str.lstrip("/\\")
        return Path(path_str)
    return Path(unquote(raw))


def _path_to_uri(path: Path) -> str:
    try:
        return path.resolve().as_uri()
    except (OSError, ValueError):
        from urllib.parse import quote

        s = str(path).replace("\\", "/")
        if not s.startswith("/"):
            s = "/" + s
        return "file://" + quote(s, safe="/:")


def _hover_payload(name: str, best) -> dict:
    """Markdown hover for a resolved jedi name: qualified name, call
    signature, docstring."""
    doc = best.docstring(raw=True) or ""
    value = name
    rendered = best.docstring(raw=False) or ""
    for sig_line in rendered.splitlines()[:6]:
        stripped = sig_line.strip()
        if "(" in stripped and stripped not in value:
            value += f"\n\n{stripped}"
            break
    if doc and doc not in value:
        value += f"\n\n{doc}"
    return {"contents": {"kind": "markdown", "value": value}}


def hover_at(text: str, path: Path, line: int, character: int) -> dict | None:
    """LSP (0-based) hover → jedi (1-based line) help/hover.

    Symbols jedi cannot resolve (e.g. renamed a moment ago by an
    incremental edit) fall back to the identifier under the cursor —
    hover in the editor stays alive instead of silently going null.
    """
    jedi = _jedi()
    if jedi is None:
        return None
    try:
        script = jedi.Script(code=text, path=str(path))
        # jedi 0.19+ exposes hover as ``help``; ``hover`` only exists in
        # <=0.18 — use whichever the installed version provides.
        infer = getattr(script, "hover", None) or script.help
        results = infer(line=line + 1, column=character)
    except Exception:
        results = []
    if results:
        best = results[0]
        name = str(getattr(best, "full_name", "") or best.name or "")
        if name:
            return _hover_payload(name, best)
    word = _word_at(text, line, character)
    if word:
        return {
            "contents": {
                "kind": "markdown",
                "value": f"{word}\n\n*unresolved — no definition found*",
            }
        }
    return None


def definition_at(text: str, path: Path, line: int, character: int) -> list[dict]:
    """LSP (0-based) definition → jedi (1-based line) goto."""
    jedi = _jedi()
    if jedi is None:
        return []
    try:
        script = jedi.Script(code=text, path=str(path))
        results = script.goto(line=line + 1, column=character, follow_imports=True)
    except Exception:
        return []
    locations = []
    for r in results:
        try:
            module_path = r.module_path
        except Exception:
            module_path = None
        if module_path is None:
            continue
        target = Path(module_path)
        # jedi lines are 1-based; LSP is 0-based.
        locations.append(
            {
                "uri": _path_to_uri(target),
                "range": {
                    "start": {
                        "line": max(0, int(r.line or 1) - 1),
                        "character": int(r.column or 0),
                    },
                    "end": {
                        "line": max(0, int(r.line or 1) - 1),
                        "character": int(r.column or 0) + 1,
                    },
                },
            }
        )
    return locations


def references_at(text: str, path: Path, line: int, character: int) -> list[dict]:
    """LSP (0-based) references → jedi (1-based line) get_references."""
    jedi = _jedi()
    if jedi is None:
        return []
    try:
        script = jedi.Script(code=text, path=str(path))
        results = script.get_references(line=line + 1, column=character)
    except Exception:
        return []
    locations = []
    for r in results:
        module_path = getattr(r, "module_path", None)
        if module_path is None:
            continue
        locations.append(
            {
                "uri": _path_to_uri(Path(module_path)),
                "range": {
                    "start": {
                        "line": max(0, int(r.line or 1) - 1),
                        "character": int(r.column or 0),
                    },
                    "end": {
                        "line": max(0, int(r.line or 1) - 1),
                        "character": int(r.column or 0) + 1,
                    },
                },
            }
        )
    return locations


class _Suppress:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return True


# ── diagnostics engines (reuse the tools/lsp_diagnostics machinery) ───


def engine_diagnostics(path: Path) -> list[dict] | None:
    """Structured diagnostics for one file via the real compilers.

    Returns LSP diagnostic dicts — or None when NO engine is installed
    (the caller then publishes a single honest warning instead of lying
    "clean").
    """
    import asyncio

    try:
        from tools.lsp_diagnostics import _mypy, _pyright, _tsc
    except Exception:
        # A broken import must not masquerade as "engine says clean".
        return None
    suffix = path.suffix.lower()

    async def _run():
        if suffix == ".py":
            diags = await _pyright(path)
            if diags is None:
                diags = await _mypy(path)
            return diags
        if suffix in (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"):
            extra = ["--allowJs", "--checkJs"] if suffix in (".js", ".jsx", ".mjs", ".cjs") else []
            return await _tsc(path, extra)
        return []

    try:
        diags = asyncio.run(_run())
    except Exception:
        return []
    if diags is None:
        return None
    out = []
    for d in diags:
        # Diagnostic lines/columns are 1-based (lsp_diagnostics' uniform
        # shape); LSP positions are 0-based — convert, never publish
        # off-by-one positions to the editor.
        line = max(0, int(getattr(d, "line", 0) or 0) - 1)
        column = max(0, int(getattr(d, "column", 0) or 0) - 1)
        out.append(
            {
                "range": {
                    "start": {"line": line, "character": column},
                    "end": {"line": line, "character": column + 1},
                },
                "severity": SEVERITY_MAP.get(str(getattr(d, "severity", "")), 2),
                "source": "luckyd-lsp",
                "message": str(getattr(d, "message", ""))[:400],
                "code": str(getattr(d, "code", "") or ""),
            }
        )
    return out[:80]


# ── the server ─────────────────────────────────────────────────────────


class LuckyDLspServer:
    def __init__(self, inbound, outbound_stream):
        self._in = inbound
        self._out = Outbound(outbound_stream)
        self._docs: dict[str, str] = {}
        self._shutdown = False
        self._diag_timers: dict[str, threading.Timer] = {}
        self._diag_lock = threading.Lock()

    # ── lifecycle ────────────────────────────────────────────────────

    def run(self) -> int:
        while not self._shutdown:
            message = _read_message(self._in)
            if message is None:
                return 0
            self._dispatch(message)
        # Drain until the client's `exit`.
        while True:
            message = _read_message(self._in)
            if message is None:
                return 0
            method = str(message.get("method", "") or "")
            if method == "exit":
                return 0

    def _dispatch(self, message: dict) -> None:
        method = str(message.get("method", "") or "")
        request_id = message.get("id")
        params = message.get("params") or {}

        if method == "initialize":
            self._out.respond(
                request_id,
                {
                    "capabilities": {
                        "textDocumentSync": {
                            "openClose": True,
                            "change": 2,  # incremental
                            "save": {"includeText": False},
                        },
                        "hoverProvider": True,
                        "definitionProvider": True,
                        "referencesProvider": True,
                    },
                    "serverInfo": {"name": "luckyd-lsp", "version": "1.0.0"},
                },
            )
        elif method == "initialized":
            pass
        elif method == "shutdown":
            self._shutdown = True
            with self._diag_lock:
                for pending in self._diag_timers.values():
                    pending.cancel()
            self._out.respond(request_id, None)
        elif method == "exit":
            self._shutdown = True
        elif method == "textDocument/didOpen":
            doc = params.get("textDocument") or {}
            uri = str(doc.get("uri", "") or "")
            self._docs[uri] = str(doc.get("text", "") or "")
            self._schedule_diagnostics(uri, immediate=True)
        elif method == "textDocument/didChange":
            doc = params.get("textDocument") or {}
            uri = str(doc.get("uri", "") or "")
            current = self._docs.get(uri, "")
            self._docs[uri] = apply_changes(current, params.get("changes") or [])
            self._schedule_diagnostics(uri, immediate=False)
        elif method == "textDocument/didSave":
            uri = str((params.get("textDocument") or {}).get("uri", "") or "")
            if uri:
                self._schedule_diagnostics(uri, immediate=True)
        elif method == "textDocument/didClose":
            uri = str((params.get("textDocument") or {}).get("uri", "") or "")
            self._docs.pop(uri, None)
            with self._diag_lock:
                timer = self._diag_timers.get(uri)
                if timer is not None:
                    del self._diag_timers[uri]
            if timer is not None:
                timer.cancel()
            self._out.notify("textDocument/publishDiagnostics", {"uri": uri, "diagnostics": []})
        elif method == "textDocument/hover":
            self._out.respond(request_id, self._handle_hover(params))
        elif method == "textDocument/definition":
            self._out.respond(request_id, self._handle_definition(params))
        elif method == "textDocument/references":
            self._out.respond(request_id, self._handle_references(params))
        elif request_id is not None:
            # Unknown REQUEST gets an honest null; unknown notifications
            # are dropped per the LSP spec.
            self._out.respond(request_id, None)

    # ── handlers ─────────────────────────────────────────────────────

    def _text_and_path(self, params: dict) -> tuple[str, Path, dict]:
        doc = params.get("textDocument") or {}
        uri = str(doc.get("uri", "") or "")
        position = params.get("position") or {}
        text = self._docs.get(uri, "")
        return text, _uri_to_path(uri), position

    def _handle_hover(self, params: dict) -> dict | None:
        text, path, position = self._text_and_path(params)
        if path.suffix.lower() != ".py":
            return None
        return hover_at(text, path, int(position.get("line", 0)), int(position.get("character", 0)))

    def _handle_definition(self, params: dict) -> list[dict]:
        text, path, position = self._text_and_path(params)
        if path.suffix.lower() != ".py":
            return []
        return definition_at(
            text, path, int(position.get("line", 0)), int(position.get("character", 0))
        )

    def _handle_references(self, params: dict) -> list[dict]:
        text, path, position = self._text_and_path(params)
        if path.suffix.lower() != ".py":
            return []
        return references_at(
            text, path, int(position.get("line", 0)), int(position.get("character", 0))
        )

    # ── diagnostics pipeline ──────────────────────────────────────────

    def _schedule_diagnostics(self, uri: str, immediate: bool) -> None:
        """Debounce edits; save/open publish right away."""
        if not uri:
            return
        with self._diag_lock:
            timer = self._diag_timers.get(uri)
            if timer is not None:
                del self._diag_timers[uri]
        if timer is not None:
            timer.cancel()
        if immediate:
            self._publish_for(uri)
            return
        fresh = threading.Timer(_DIAG_DEBOUNCE, self._publish_for, args=(uri,))
        with self._diag_lock:
            self._diag_timers[uri] = fresh
        fresh.start()

    def _publish_for(self, uri: str) -> None:
        """Write the CURRENT doc text to disk, diagnose, publish.

        Engines are CLI tools over files, so the open-buffer is synced to
        a temp sibling (``<name>.luckyd-sync.py``) — the user's real file
        is never touched, and unsaved-editor state still gets real
        diagnostics.
        """

        def _work() -> None:
            text = self._docs.get(uri)
            if text is None:
                return
            path = _uri_to_path(uri)
            if path.suffix.lower() not in (
                ".py",
                ".ts",
                ".tsx",
                ".mts",
                ".cts",
                ".js",
                ".jsx",
                ".mjs",
                ".cjs",
            ):
                return
            synced: Path | None = None
            try:
                if path.exists() and path.read_text(encoding="utf-8", errors="replace") == text:
                    target = path
                else:
                    import os as _os
                    import tempfile as _tempfile

                    fd, tmp_name = _tempfile.mkstemp(
                        prefix=f"{path.stem}.luckyd-sync-",
                        suffix=path.suffix,
                        dir=str(path.parent),
                    )
                    synced = Path(tmp_name)
                    with _os.fdopen(fd, "w", encoding="utf-8", errors="replace") as fh:
                        fh.write(text)
                    target = synced
                diagnostics = engine_diagnostics(target)
            except Exception:
                diagnostics = []
            if synced is not None:
                with _Suppress():
                    synced.unlink(missing_ok=True)
            if diagnostics is None:
                diagnostics = [
                    {
                        "range": {
                            "start": {"line": 0, "character": 0},
                            "end": {"line": 0, "character": 1},
                        },
                        "severity": 3,
                        "source": "luckyd-lsp",
                        "message": "No diagnostics engine installed "
                        "(npm install -g pyright / typescript).",
                    }
                ]
            self._out.notify(
                "textDocument/publishDiagnostics", {"uri": uri, "diagnostics": diagnostics}
            )

        threading.Thread(target=_work, name=f"ld-diag-{uri[-12:]}", daemon=True).start()


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--version" in argv:
        print("luckyd-lsp 1.0.0")
        return 0
    server = LuckyDLspServer(sys.stdin.buffer, sys.stdout.buffer)
    return server.run()


if __name__ == "__main__":
    sys.exit(main())
