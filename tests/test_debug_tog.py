"""B2: CDP remote debugging is a real setting (default OFF since 2026-12-15).

The agent's CDP driver + GPU-safe screenshots need
QTWEBENGINE_REMOTE_DEBUGGING at engine startup, and it only ever binds
loopback (same trust domain as the control server). The default is now
OFF: an always-open CDP port is an automation tell that YouTube's
pre-play attestation keys on - fresh-context testing with the port open
got the stream cut ~30-60s in on Qt 6.11.3 AND on real Chromium 159,
while manual no-CDP sessions with a consistent identity do not. Flip
Settings > Advanced (or LUCKYD_CDP_DEBUG=1) to enable when you use the
AI sidebar's page vision / tab-driving; /status reports the effective
endpoint instead of a constant.
"""

from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_BROWSER_DIR = _REPO_ROOT / "browser"
if str(_BROWSER_DIR) not in sys.path:
    sys.path.append(str(_BROWSER_DIR))
if str(_REPO_ROOT) not in sys.path:
    sys.path.append(str(_REPO_ROOT))

from browser_core.settings import (
    CDP_DEBUG_ENDPOINT,
    DEFAULTS,
    cdp_debugging_endpoint,
)


class TestCdpToggle:
    def test_default_is_off(self):
        assert DEFAULTS["cdp_debugging"] is False
        # No settings store, no env opt-in: fail closed - no port.
        assert cdp_debugging_endpoint() is None
        assert CDP_DEBUG_ENDPOINT == "127.0.0.1:9222"

    def test_setting_enables(self):
        assert cdp_debugging_endpoint({"cdp_debugging": True}) == CDP_DEBUG_ENDPOINT
        assert cdp_debugging_endpoint({"cdp_debugging": False}) is None

    def test_env_override_wins_both_ways(self):
        assert cdp_debugging_endpoint({"cdp_debugging": True}, {"LUCKYD_CDP_DEBUG": "0"}) is None
        assert (
            cdp_debugging_endpoint({"cdp_debugging": False}, {"LUCKYD_CDP_DEBUG": "1"})
            == CDP_DEBUG_ENDPOINT
        )
        # Env opt-in works even with no settings store at all.
        assert cdp_debugging_endpoint(None, {"LUCKYD_CDP_DEBUG": "1"}) == CDP_DEBUG_ENDPOINT

    def test_settings_store_object(self, tmp_path):
        from browser_core.settings import SettingsStore

        store = SettingsStore(tmp_path / "settings.json")
        # Fresh store inherits the OFF default.
        assert cdp_debugging_endpoint(store) is None
        store.set("cdp_debugging", True)
        assert cdp_debugging_endpoint(store) == CDP_DEBUG_ENDPOINT

    def test_old_persisted_true_is_migrated_off_once(self, tmp_path):
        """Upgraded installs had the old default materialised as true;
        the one-time migration clears it, but a later explicit opt-in
        must survive reloads."""
        import json

        from browser_core.settings import SettingsStore

        p = tmp_path / "settings.json"
        p.write_text(json.dumps({"cdp_debugging": True}), encoding="utf-8")
        store = SettingsStore(p)
        assert store.get("cdp_debugging") is False
        assert cdp_debugging_endpoint(store) is None

        store.set("cdp_debugging", True)
        again = SettingsStore(p)
        assert again.get("cdp_debugging") is True
        assert cdp_debugging_endpoint(again) == CDP_DEBUG_ENDPOINT

    def test_fresh_install_opt_in_survives_reload(self, tmp_path):
        """The first CDP opt-in on a FRESH install must survive the next
        launch.

        A fresh settings.json carried no ``cdp_default_off_migrated``
        marker (the marker was only stamped by load() when a file already
        existed), so the user's first explicit opt-in looked exactly like
        the old pre-2026-12-15 persisted default: the next store
        constructed anywhere — the next launch's startup store, or any
        in-session construction — "migrated" it back off and saved. The
        user had to toggle Settings > Advanced twice before it stuck.
        """
        import json

        from browser_core.settings import SettingsStore

        p = tmp_path / "settings.json"
        store = SettingsStore(p)  # fresh install: file created here
        # The first save must already record the one-time migration.
        assert json.loads(p.read_text(encoding="utf-8"))["cdp_default_off_migrated"] is True

        store.set("cdp_debugging", True)  # the user opts in, once
        again = SettingsStore(p)  # next launch / any other store
        assert again.get("cdp_debugging") is True
        assert cdp_debugging_endpoint(again) == CDP_DEBUG_ENDPOINT
        assert SettingsStore(p).get("cdp_debugging") is True  # stable across reloads
