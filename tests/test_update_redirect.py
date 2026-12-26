"""Update flow tests: in-app updater is active again on top of updater.py.

The original updater was retired after GitHub API rate-limit / proxy failures;
updater.py later gained a rate-limit-free Atom fallback, pinned asset
selection, SHA-256 verification, and retrying renames. These source-level
tests pin the restored integration: startup auto-check (setting-controlled),
manual check -> UpdateChecker, and a safe releases-page fallback.
"""

from __future__ import annotations

from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_BROWSER_DIR = _REPO_ROOT / "browser"

RELEASES_PAGE_URL = "https://github.com/Dylanchess0320/LuckyD-Browser/releases"
MW_SRC = (_BROWSER_DIR / "browser_ui" / "main_window.py").read_text(encoding="utf-8")
DIALOGS_SRC = (_BROWSER_DIR / "browser_ui" / "dialogs.py").read_text(encoding="utf-8")


def test_releases_url_constant_points_at_github_releases():
    assert f'RELEASES_PAGE_URL = "{RELEASES_PAGE_URL}"' in MW_SRC


def test_help_menu_check_for_updates_uses_the_live_checker():
    assert '"Check for Updates…", self.check_for_updates' in MW_SRC
    assert "checker = UpdateChecker(parent=self)" in MW_SRC
    assert "self._update_checker = checker" in MW_SRC


def test_startup_check_is_setting_controlled_and_skips_incognito():
    assert "update_auto_check" in MW_SRC
    assert "QTimer.singleShot(8000, lambda: self.check_for_updates(silent=True))" in MW_SRC
    assert "self.incognito and self.settings.get" in MW_SRC


def test_download_install_flow_is_present_and_verified():
    assert "dl = ReleaseDownloader(" in MW_SRC
    assert "installer_sha256" in MW_SRC
    assert "_apply_update" in MW_SRC
    assert "/VERYSILENT /NORESTART" in MW_SRC
    # No old toolbar badge resurrection.
    assert "self._update_act" not in MW_SRC


def test_releases_page_remains_the_fallback():
    assert "self.open_in_new_tab(QUrl(self._release_page()))" in MW_SRC
    assert "def _open_releases_page" in MW_SRC


def test_settings_exposes_auto_check_and_routes_to_the_live_check():
    assert '"update_auto_check", self.update_auto.isChecked()' in DIALOGS_SRC
    assert "def _check_updates(self)" in DIALOGS_SRC
    assert 'getattr(self.parent(), "check_for_updates", None)' in DIALOGS_SRC
