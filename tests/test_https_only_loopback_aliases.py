"""HTTPS-Only must leave Chromium's alternate loopback spellings alone.

Chromium (QtWebEngine's URL parser) canonicalizes "127.0.0.1.",
"localhost.", "0x7f.1", "0177.0.0.1", "127.1" and the bare dword
"2130706433" to loopback before the request is issued. The old
_is_private_host only understood ip_address()/hostname forms, so those
spellings of a local server were rewritten to https:// — a scheme local
dev servers, routers and the Control API never speak, so the load died.

The exemption must stay narrow: public destinations in the same exotic
forms (8.8.8.8 by hex/dword, a trailing-dot public hostname) are still
upgraded, and forms Chromium itself rejects as an IP keep today's
hostname behavior.
"""

from __future__ import annotations

from browser.browser_core.https_only import is_upgradable, upgrade_url


def test_https_only_skips_loopback_alias_spellings() -> None:
    for url in (
        "http://127.0.0.1.:8080/admin",
        "http://localhost.:8000/",
        "http://0x7f.1:8000/",
        "http://0177.0.0.1/",
        "http://127.1/",
        "http://2130706433:9777/",
    ):
        assert not is_upgradable(url), url
        assert upgrade_url(url) is None, url


def test_https_only_skips_private_lan_dword_forms() -> None:
    assert not is_upgradable("http://3232235521/")  # 192.168.0.1
    assert not is_upgradable("http://167772161/")  # 10.0.0.1


def test_https_only_still_upgrades_public_alias_spellings() -> None:
    # The alias parser must not become an upgrade dodge: public
    # destinations in the same exotic forms are still rewritten.
    for url in (
        "http://8.8.8.8/",
        "http://0x8.8.8.8/",  # 8.8.8.8 in hex parts
        "http://134744072/",  # 8.8.8.8 as a dword
        "http://example.com./",  # trailing-dot public hostname
    ):
        assert is_upgradable(url), url
        assert upgrade_url(url) is not None, url


def test_signed_and_underscored_ipv4_forms_keep_hostname_behavior() -> None:
    # int() accepts "-1"/"+1"/"1_0" but Chromium does not parse them as
    # IPv4: "-1" used to raise AddressValueError out of upgrade_url()
    # (crashing the navigation slot), and "+2130706433" / "1_0.0.0.1"
    # were wrongly exempted as loopback/private aliases.
    for url in (
        "http://-1/",
        "http://-1.0.0.0/",
        "http://+2130706433/",
        "http://1_0.0.0.1/",
        "http://0x-1/",
    ):
        assert is_upgradable(url), url
        assert upgrade_url(url) is not None, url


def test_invalid_ipv4_forms_keep_hostname_behavior() -> None:
    # Chromium refuses these as IPs (5 parts, first part > 255, bad
    # octal) and treats them as hostnames — HTTPS-Only keeps upgrading.
    for url in (
        "http://1.2.3.4.5/",
        "http://999.1/",
        "http://0177.08/",
    ):
        assert is_upgradable(url), url
