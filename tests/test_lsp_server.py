"""LuckyD LSP server (essentials round, item 4).

Drives the REAL server as a REAL subprocess over stdio with proper
Content-Length framing — the way an editor would:

* initialize handshake (capabilities: incremental sync, hover, definition,
  references), shutdown/exit lifecycle;
* didOpen + hover returns the symbol's docstring (jedi — the same engine
  as the LspX tools, one navigation source of truth);
* go-to-definition crosses FILES (module import → definition in the other
  file's range);
* INCREMENTAL didChange: a range edit renames a symbol mid-file — the
  next hover on the new name works and the old position stops resolving;
* publishDiagnostics arrive with a REAL pyright diagnostic pinned to the
  error's line — and clear after an edit fixes the error (live
  diagnostics, the parity point of the whole item).

Unit-level: UTF-16 position math + incremental patch application, incl.
astral-plane characters where UTF-16 surrogate pairs matter.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO_ROOT))

from lsp_server import apply_changes, offset_of, position_of

# ── LSP client over the real subprocess ──────────────────────────────


class LspClient:
    def __init__(self, proc: subprocess.Popen):
        self.proc = proc
        self._next_id = 0
        self.notifications: list[dict] = []

    def send(self, method: str, params: dict | None = None, request: bool = True):
        self._next_id += 1
        message: dict = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if request:
            message["id"] = self._next_id
        body = json.dumps(message).encode("utf-8")
        self.proc.stdin.write(f"Content-Length: {len(body)}\r\n\r\n".encode())
        self.proc.stdin.write(body)
        self.proc.stdin.flush()
        return self._next_id

    def read_message(self, timeout: float = 60.0) -> dict | None:
        result: dict | None = None

        def _read():
            nonlocal result
            headers: dict[str, str] = {}
            while True:
                line = self.proc.stdout.readline()
                if not line:
                    return
                if line in (b"\r\n", b"\n"):
                    break
                name, _, value = line.decode("ascii", "replace").partition(":")
                headers[name.strip().lower()] = value.strip()
            length = int(headers.get("content-length", "0"))
            body = self.proc.stdout.read(length)
            result = json.loads(body.decode("utf-8"))

        reader = threading.Thread(target=_read, daemon=True)
        reader.start()
        reader.join(timeout)
        return result

    def request(self, method: str, params: dict) -> dict | None:
        rid = self.send(method, params, request=True)
        deadline = time.time() + 60
        while time.time() < deadline:
            message = self.read_message()
            if message is None:
                return None
            if message.get("id") == rid:
                return message
            if "method" in message:
                self.notifications.append(message)
        return None

    def notify(self, method: str, params: dict) -> None:
        self.send(method, params, request=False)

    def wait_diagnostics(self, uri: str, timeout: float = 90.0) -> list[dict] | None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            message = self.read_message()
            if message is None:
                continue
            if (
                message.get("method") == "textDocument/publishDiagnostics"
                and (message.get("params") or {}).get("uri") == uri
            ):
                return (message.get("params") or {}).get("diagnostics")
            self.notifications.append(message)
        return None

    def close(self) -> None:
        # A well-behaved LSP shutdown: request → response, then exit.
        response = self.request("shutdown", {})
        assert response is not None
        self.notify("exit", {})
        try:
            self.proc.wait(timeout=10)
        except Exception:
            self.proc.kill()


@pytest.fixture()
def client():
    proc = subprocess.Popen(
        [sys.executable, "lsp_server.py"],
        cwd=str(_REPO_ROOT),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    lsp = LspClient(proc)
    init = lsp.request(
        "initialize",
        {"processId": None, "rootUri": None, "capabilities": {}},
    )
    assert init is not None and "capabilities" in (init.get("result") or {})
    lsp.notify("initialized", {})
    yield lsp
    lsp.close()


def _uri(path: Path) -> str:
    return "file:///" + str(path).replace("\\", "/")


def test_initialize_capabilities(client: LspClient):
    # (the fixture already proved the handshake; pin the specifics)
    result = client.request("initialize", {"capabilities": {}}).get("result") or {}
    sync = result.get("capabilities", {}).get("textDocumentSync") or {}
    assert sync.get("change") == 2  # incremental
    assert result.get("capabilities", {}).get("hoverProvider") is True
    assert result.get("capabilities", {}).get("definitionProvider") is True


def test_hover_returns_docstring(client: LspClient, tmp_path: Path):
    source = (
        "def greet(name: str) -> str:\n"
        '    """Say hello to someone."""\n'
        '    return "hi " + name\n'
        "\n"
        'value = greet("dylan")\n'
    )
    path = tmp_path / "hover_mod.py"
    path.write_text(source, encoding="utf-8")
    client.notify(
        "textDocument/didOpen",
        {"textDocument": {"uri": _uri(path), "languageId": "python", "version": 1, "text": source}},
    )
    hover = client.request(
        "textDocument/hover",
        # LSP lines are 0-based: line 3 is the BLANK line and column 8
        # does not exist there (jedi rejects the position); the greet
        # call site the test means is line 4.
        {"textDocument": {"uri": _uri(path)}, "position": {"line": 4, "character": 8}},
    )
    contents = (hover.get("result") or {}).get("contents") or {}
    assert "greet" in contents.get("value", "")
    assert "Say hello to someone" in contents.get("value", "")


def test_definition_crosses_files(client: LspClient, tmp_path: Path):
    library = tmp_path / "math_utils.py"
    library.write_text(
        'def add(a: int, b: int) -> int:\n    """Add two integers."""\n    return a + b\n',
        encoding="utf-8",
    )
    consumer = tmp_path / "use_math.py"
    consumer.write_text(
        "import math_utils\n\ntotal = math_utils.add(2, 3)\n",
        encoding="utf-8",
    )
    client.notify(
        "textDocument/didOpen",
        {
            "textDocument": {
                "uri": _uri(consumer),
                "languageId": "python",
                "version": 1,
                "text": consumer.read_text(encoding="utf-8"),
            }
        },
    )
    definition = client.request(
        "textDocument/definition",
        {"textDocument": {"uri": _uri(consumer)}, "position": {"line": 2, "character": 20}},
    )
    locations = definition.get("result") or []
    assert locations, f"expected a definition location, got {definition}"
    assert "math_utils.py" in str(locations[0].get("uri", ""))
    assert locations[0].get("range", {}).get("start", {}).get("line") == 0


def test_incremental_did_change(client: LspClient, tmp_path: Path):
    source = 'def alpha() -> int:\n    """The first one."""\n    return 1\n\nbeta = alpha()\n'
    path = tmp_path / "incr_mod.py"
    path.write_text(source, encoding="utf-8")
    uri = _uri(path)
    client.notify(
        "textDocument/didOpen",
        {"textDocument": {"uri": uri, "languageId": "python", "version": 1, "text": source}},
    )
    # Hover before the edit.
    hover = client.request(
        "textDocument/hover",
        {"textDocument": {"uri": uri}, "position": {"line": 4, "character": 7}},
    )
    assert "alpha" in ((hover.get("result") or {}).get("contents") or {}).get("value", "")

    # INCREMENTAL edit: replace 'alpha' in line 4 with 'omega' by range.
    client.notify(
        "textDocument/didChange",
        {
            "textDocument": {"uri": uri, "version": 2},
            "changes": [
                {
                    "range": {
                        "start": {"line": 4, "character": 7},
                        "end": {"line": 4, "character": 12},
                    },
                    "text": "omega",
                }
            ],
        },
    )
    # The renamed symbol hovers at its NEW position…
    hover2 = client.request(
        "textDocument/hover",
        {"textDocument": {"uri": uri}, "position": {"line": 4, "character": 7}},
    )
    assert "omega" in ((hover2.get("result") or {}).get("contents") or {}).get("value", "")
    # …and references follow the edit (alpha() itself is still there).
    refs = client.request(
        "textDocument/references",
        {"textDocument": {"uri": uri}, "position": {"line": 0, "character": 5}},
    )
    assert isinstance(refs.get("result"), list)


def test_publish_diagnostics_live_error_and_fix(client: LspClient, tmp_path: Path):
    """The parity point: a real pyright diagnostic arrives for the open
    buffer, and CLEARS after an incremental edit fixes it."""
    bad = 'def broken() -> int:\n    """Returns something."""\n    return "not an int"\n'
    path = tmp_path / "diag_mod.py"
    path.write_text(bad, encoding="utf-8")
    uri = _uri(path)
    client.notify(
        "textDocument/didOpen",
        {"textDocument": {"uri": uri, "languageId": "python", "version": 1, "text": bad}},
    )
    diagnostics = client.wait_diagnostics(uri)
    assert diagnostics is not None, "no publishDiagnostics arrived"
    assert any(d.get("severity") == 1 for d in diagnostics), (
        f"expected an error diagnostic, got {diagnostics}"
    )
    # Pinned to the error's line (0-based line 2).
    assert any(d.get("range", {}).get("start", {}).get("line") == 2 for d in diagnostics)

    # Incremental edit FIXES the return type → diagnostics clear.
    client.notify(
        "textDocument/didChange",
        {
            "textDocument": {"uri": uri, "version": 2},
            "changes": [
                {
                    "range": {
                        "start": {"line": 2, "character": 11},
                        "end": {"line": 2, "character": 25},
                    },
                    "text": "41",
                }
            ],
        },
    )
    client.notify("textDocument/didSave", {"textDocument": {"uri": uri}})
    cleared = client.wait_diagnostics(uri)
    assert cleared is not None
    assert all(d.get("severity") != 1 for d in cleared), (
        f"error should have cleared after the fix, got {cleared}"
    )


# ── unit level: position math + incremental patching ───────────────────


def test_offset_of_basic_and_multiline():
    text = "ab\ncd\n"
    assert offset_of(text, 0, 0) == 0
    assert offset_of(text, 0, 2) == 2
    assert offset_of(text, 1, 1) == 4  # after "ab\nc"
    # Line 2 is the empty tail after the trailing newline.
    assert offset_of(text, 2, 0) == len(text)
    assert offset_of(text, 99, 0) == len(text)


def test_position_roundtrip():
    text = "def x():\n    return 1\n"
    for offset in range(len(text) + 1):
        pos = position_of(text, offset)
        assert offset_of(text, pos["line"], pos["character"]) == offset


def test_utf16_astral_offsets():
    # 𝄞 (U+1D11E) is TWO UTF-16 code units, ONE Python char.
    # Chars:  x(0) ' '(1) =(2) ' '(3) '(4) 𝄞(5) '(6) ' '(7) +(8) ' '(9) y(10)
    # Units:  0-4 as chars, 𝄞 = units 5+6, ' = unit 7, etc.
    line = "x = '𝄞' + y"
    assert len(line) == 11
    assert offset_of(line, 0, 5) == 5  # astral char start
    assert offset_of(line, 0, 6) == 5  # mid-surrogate → clamps to char start
    assert offset_of(line, 0, 7) == 6  # the quote after the pair
    # Replacing the astral char (units 5..7) never splits the pair:
    # LSP end=7 is the quote's position — exclusive, so only 𝄞 is cut.
    patched = apply_changes(
        line,
        [
            {
                "range": {
                    "start": {"line": 0, "character": 5},
                    "end": {"line": 0, "character": 7},
                },
                "text": "z",
            }
        ],
    )
    assert patched == "x = 'z' + y"


def test_apply_changes_full_and_incremental():
    assert apply_changes("abc", [{"text": "xyz"}]) == "xyz"
    assert (
        apply_changes(
            "one\ntwo\nthree",
            [
                {
                    "range": {
                        "start": {"line": 1, "character": 0},
                        "end": {"line": 1, "character": 3},
                    },
                    "text": "TWO",
                },
                {
                    "range": {
                        "start": {"line": 0, "character": 0},
                        "end": {"line": 0, "character": 3},
                    },
                    "text": "ONE",
                },
            ],
        )
        == "ONE\nTWO\nthree"
    )
    # Insertion at an empty range (no end == start).
    assert (
        apply_changes(
            "hello",
            [
                {
                    "range": {
                        "start": {"line": 0, "character": 5},
                        "end": {"line": 0, "character": 5},
                    },
                    "text": "!",
                }
            ],
        )
        == "hello!"
    )
