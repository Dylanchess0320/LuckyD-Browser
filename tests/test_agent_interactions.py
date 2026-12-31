"""Phase-3 interaction + approval-gate tests (agent.py / cdp_driver.py).

New action kinds (dblclick, hover, drag, key combos, upload) across the
JS driver, CDP driver, and the shared approval gate — including the
aria-label spoof guard, upload path masking, and the no-clamp-to-Enter
press rule.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

for _mod in (
    "PySide6",
    "PySide6.QtCore",
    "PySide6.QtGui",
    "PySide6.QtWidgets",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
):
    if _mod not in sys.modules:
        sys.modules[_mod] = MagicMock()

_REPO_ROOT = Path(__file__).resolve().parent.parent
_BROWSER_DIR = _REPO_ROOT / "browser"
for _p in (_BROWSER_DIR, _REPO_ROOT):
    if str(_p) not in sys.path:
        sys.path.append(str(_p))

from browser_core.agent import (
    _DBLCLICK_JS,
    _DRAG_JS,
    _HOVER_JS,
    ActionUndoStack,
    JsDriver,
    approval_request_for,
    parse_key_combo,
)

SNAP = {
    "url": "https://shop.example/cart",
    "elements": (
        "[0] <button> Read more\n"
        "[1] <button> Delete account\n"
        "[2] <button>(aria) Read more\n"
        "[3] <a> Continue → https://shop.example/delete-all\n"
        "[4] <input>[file] \n"
        "[5] <input>[text] Search"
    ),
}


# ── parse_key_combo ──────────────────────────────────────────────────────


def test_parse_plain_keys():
    assert parse_key_combo("Enter")["key"] == "Enter"
    assert parse_key_combo("Tab")["key"] == "Tab"
    assert parse_key_combo("Escape")["key"] == "Escape"
    assert parse_key_combo("a")["key"] == "a"
    assert parse_key_combo("5")["code"] == "Digit5"


def test_parse_combos():
    combo = parse_key_combo("Control+A")
    assert combo["ctrl"] is True and combo["key"] == "a" and combo["code"] == "KeyA"
    combo = parse_key_combo("Shift+Tab")
    assert combo["shift"] is True and combo["key"] == "Tab"
    combo = parse_key_combo("Alt+ArrowDown")
    assert combo["alt"] is True and combo["key"] == "ArrowDown"
    combo = parse_key_combo("Meta+Shift+P")
    assert combo["meta"] is True and combo["shift"] is True


def test_parse_rejects_garbage():
    for bad in ("", "  ", "Control+", "++", "Frobnicator", "Ctrl+Alt", "A+B"):
        assert parse_key_combo(bad) is None, bad


# ── approval gate ────────────────────────────────────────────────────────


def test_hover_is_free():
    assert approval_request_for({"action": "hover", "index": 1}, SNAP) is None


def test_dblclick_readonly_free_destructive_gated():
    assert approval_request_for({"action": "dblclick", "index": 0}, SNAP) is None
    req = approval_request_for({"action": "dblclick", "index": 1}, SNAP)
    assert req is not None and "Double-click" in req["detail"]


def test_drag_uses_source_label_gate():
    assert approval_request_for({"action": "drag", "index": 0, "to_index": 5}, SNAP) is None
    req = approval_request_for({"action": "drag", "index": 1, "to_index": 5}, SNAP)
    assert req is not None and "Drag" in req["detail"]


def test_aria_only_label_cannot_earn_readonly_exemption():
    # "(aria) Read more" — invisible attacker text on a real button.
    req = approval_request_for({"action": "click", "index": 2}, SNAP)
    assert req is not None
    assert "non-visible label" in req["detail"]


def test_press_gate():
    assert approval_request_for({"action": "press", "text": "Tab"}, SNAP) is None
    assert approval_request_for({"action": "press", "text": "Escape"}, SNAP) is None
    assert approval_request_for({"action": "press", "text": "Shift+Tab"}, SNAP) is None
    assert approval_request_for({"action": "press", "text": "Enter"}, SNAP) is not None
    assert approval_request_for({"action": "press", "text": "Control+A"}, SNAP) is not None
    assert approval_request_for({"action": "press", "text": "Frobnicator"}, SNAP) is not None


def test_upload_always_gated_and_path_masked():
    req = approval_request_for(
        {"action": "upload", "index": 4, "text": "/home/user/Documents/secret-tail.pdf"},
        SNAP,
    )
    assert req is not None
    assert req["detail"] == "Upload file 'secret-tail.pdf' to https://shop.example/cart"
    assert "/home/user" not in req["detail"]
    assert req["action"]["text"] == "secret-tail.pdf"


def test_open_tab_gated_like_navigate():
    req = approval_request_for({"action": "open_tab", "url": "https://other.example/x"}, SNAP)
    assert req is not None


# ── JsDriver new kinds (fake bridge records scripts) ─────────────────────


class _Bridge:
    def __init__(self):
        self.scripts: list[str] = []

    async def run(self, js: str, timeout: float = 8.0):
        self.scripts.append(js)
        if "dblclicked" in js:
            return "dblclicked <button> Read more"
        if "hovered" in js:
            return "hovered <button>"
        if "dragged" in js:
            return "dragged <button> onto <input>"
        if "pressed " in js:
            return "pressed Control+A on <body>"
        if "highlighted" in js:
            return "highlighted"
        return ""


async def test_jsdriver_dblclick_hover_drag_scripts():
    bridge = _Bridge()
    driver = JsDriver(bridge, undo_stack=ActionUndoStack())
    assert "dblclicked" in await driver.act({"action": "dblclick", "index": 0})
    assert "hovered" in await driver.act({"action": "hover", "index": 0})
    drag = await driver.act({"action": "drag", "index": 0, "to_index": 5})
    assert "dragged" in drag
    joined = "\n".join(bridge.scripts)
    assert "MouseEvent('dblclick'" in joined.replace('"', "'") or "dblclick" in joined
    assert "__ldFind(0)" in joined and "__ldFind(5)" in joined


async def test_jsdriver_drag_needs_target():
    driver = JsDriver(_Bridge(), undo_stack=ActionUndoStack())
    assert "to_index" in await driver.act({"action": "drag", "index": 0})


async def test_jsdriver_press_unknown_key_refused_not_enter():
    bridge = _Bridge()
    driver = JsDriver(bridge, undo_stack=ActionUndoStack())
    result = await driver.act({"action": "press", "text": "Frobnicator"})
    assert result.startswith("unsupported key")
    assert not any("KeyboardEvent" in s for s in bridge.scripts)


async def test_jsdriver_press_combo_dispatches_modifiers():
    bridge = _Bridge()
    driver = JsDriver(bridge, undo_stack=ActionUndoStack())
    result = await driver.act({"action": "press", "text": "Control+A"})
    assert "pressed Control+A" in result
    press_script = next(s for s in bridge.scripts if "KeyboardEvent" in s)
    assert '"ctrl": true' in press_script


async def test_jsdriver_upload_honest_unsupported():
    driver = JsDriver(_Bridge(), undo_stack=ActionUndoStack())
    result = await driver.act({"action": "upload", "index": 4, "text": "/tmp/x.pdf"})
    assert "unsupported on the JS driver" in result
    assert "no file was uploaded" in result


def test_new_templates_use_finder():
    assert "__ldFind({i})" in _DBLCLICK_JS
    assert "__ldFind({i})" in _HOVER_JS
    assert "__ldFind({i})" in _DRAG_JS and "__ldFind({j})" in _DRAG_JS


# ── CdpDriver with a fake page ───────────────────────────────────────────


class _FakePage:
    def __init__(self):
        self.commands: list[tuple[str, dict]] = []
        self.evaluated: list[str] = []

    async def cmd(self, method, params=None):
        self.commands.append((method, params or {}))
        if method == "DOM.requestNode":
            return {"nodeId": 42}
        return {}

    async def evaluate(self, expr):
        self.evaluated.append(expr)
        if "getBoundingClientRect" in expr and "JSON.stringify" in expr:
            return json.dumps({"x": 10.0, "y": 20.0})
        return "highlighted"

    async def evaluate_handle(self, expr):
        self.evaluated.append(expr)
        return "obj-1"

    async def click_at(self, x, y, click_count=1):
        self.commands.append(("click_at", {"x": x, "y": y, "clickCount": click_count}))

    async def drag_at(self, x1, y1, x2, y2):
        self.commands.append(("drag_at", {"x1": x1, "y1": y1, "x2": x2, "y2": y2}))

    async def press_combo(self, combo):
        self.commands.append(("press_combo", combo))

    async def set_file_input(self, index, abspath):
        self.commands.append(("set_file_input", {"index": index, "path": abspath}))
        return True

    async def insert_text(self, text):
        self.commands.append(("insert_text", {"text": text}))


def _cdp_driver(page):
    from browser_core.cdp_driver import CdpDriver

    driver = CdpDriver.__new__(CdpDriver)
    driver._page = page
    driver._vision = False

    async def _wait(**kwargs):
        return None

    driver._wait_loaded = _wait  # type: ignore[method-assign]
    return driver


async def test_cdp_dblclick_uses_click_count_2():
    page = _FakePage()
    driver = _cdp_driver(page)
    result = await driver.act({"action": "dblclick", "index": 0})
    assert "trusted-dblclick" in result
    assert ("click_at", {"x": 10.0, "y": 20.0, "clickCount": 2}) in page.commands


async def test_cdp_drag_press_move_release():
    page = _FakePage()
    driver = _cdp_driver(page)
    result = await driver.act({"action": "drag", "index": 0, "to_index": 1})
    assert "trusted-drag" in result
    assert any(m == "drag_at" for m, _ in page.commands)


async def test_cdp_hover_moves_mouse_only():
    page = _FakePage()
    driver = _cdp_driver(page)
    result = await driver.act({"action": "hover", "index": 0})
    assert "hovered" in result
    assert any(m == "Input.dispatchMouseEvent" for m, _ in page.commands)


async def test_cdp_upload_sets_file_input(tmp_path):
    target = tmp_path / "report.pdf"
    target.write_bytes(b"%PDF-fake")
    page = _FakePage()
    driver = _cdp_driver(page)
    result = await driver.act({"action": "upload", "index": 4, "text": str(target)})
    assert "uploaded report.pdf via CDP" in result
    assert ("set_file_input", {"index": 4, "path": str(target.resolve())}) in page.commands


async def test_cdp_upload_missing_file_refused(tmp_path):
    page = _FakePage()
    driver = _cdp_driver(page)
    result = await driver.act({"action": "upload", "index": 4, "text": str(tmp_path / "nope.pdf")})
    assert "refused" in result
    assert not any(m == "set_file_input" for m, _ in page.commands)


async def test_cdp_press_unknown_refused():
    page = _FakePage()
    driver = _cdp_driver(page)
    result = await driver.act({"action": "press", "text": "Frobnicator"})
    assert result.startswith("unsupported key")
    assert not page.commands


def test_cdp_press_combo_modifiers_bitmask():
    page_commands: list[tuple[str, dict]] = []

    async def fake_cmd(method, params=None):
        page_commands.append((method, params or {}))
        return {}

    from browser_core.cdp_driver import CdpPage

    real = CdpPage.__new__(CdpPage)
    real._ws = None  # unused: cmd is replaced below
    real.cmd = fake_cmd  # type: ignore[method-assign]
    combo = parse_key_combo("Control+A")
    assert combo is not None
    asyncio.run(real.press_combo(combo))
    downs = [p for m, p in page_commands if m == "Input.dispatchKeyEvent"]
    assert len(downs) == 2
    assert downs[0]["modifiers"] == 2  # Ctrl bit
    assert downs[0]["text"] == ""  # combos never type the base char
    assert downs[0]["windowsVirtualKeyCode"] == 65
