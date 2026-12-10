"""TrustPolicy live-reload: mode changes from another process apply without restart.

Regression: each process cached policy.json at startup, so setting trust
mode=auto (Trust dashboard / by hand) never reached an already-running
CLI — it kept prompting under the stale "ask" policy. The policy now
re-reads the file when its mtime changes.
"""

from __future__ import annotations

import json
import os

from core.trust import TrustPolicy


def _external_write(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))


def test_mode_change_from_other_process_is_picked_up(tmp_path):
    path = tmp_path / "policy.json"
    policy = TrustPolicy(path=path)
    assert policy.mode == "ask"  # no file yet -> default
    _external_write(path, {"version": 1, "mode": "auto", "scopes": {}, "sites": {}})
    assert policy.mode == "auto"


def test_scope_change_from_other_process_is_picked_up(tmp_path):
    path = tmp_path / "policy.json"
    policy = TrustPolicy(path=path)
    assert policy.is_scope_policy_set("files") is False
    _external_write(
        path,
        {"version": 1, "mode": "ask", "scopes": {"files": "allow"}, "sites": {}},
    )
    assert policy.scope_policy("files") == "allow"
    assert policy.is_scope_policy_set("files") is True


def test_own_set_mode_sticks_and_is_not_reverted_by_reload(tmp_path):
    path = tmp_path / "policy.json"
    policy = TrustPolicy(path=path)
    policy.set_mode("auto")
    assert policy.mode == "auto"
    policy.set_mode("ask")
    assert policy.mode == "ask"
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk["mode"] == "ask"
