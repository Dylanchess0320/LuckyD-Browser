import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "browser"))

from browser_core.agent import approval_request_for

from core.approval_hook import is_consequential_tool_call

SNAP = {"url": "https://shop.example/", "elements": "[1] <input>[text] Search"}


def test_typing_asks_even_when_text_is_in_the_task():
    action = {"action": "type", "index": 1, "text": "shoes"}
    assert approval_request_for(action, SNAP, task="search for shoes") is not None


@pytest.mark.parametrize("key", ["Enter", "enter", "Return", "NumpadEnter", " ", "x", ""])
def test_any_key_that_may_act_as_enter_asks(key):
    assert approval_request_for({"action": "press", "text": key}, SNAP) is not None


@pytest.mark.parametrize("key", ["Tab", "Escape"])
def test_tab_and_escape_stay_free(key):
    assert approval_request_for({"action": "press", "text": key}, SNAP) is None


def test_harness_typing_is_consequential():
    args = {"selector": "#search", "text": "shoes"}
    assert is_consequential_tool_call("BrowserType", args, origin="browser")
