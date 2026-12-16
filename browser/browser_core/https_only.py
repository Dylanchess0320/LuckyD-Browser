"""HTTPS-Only Mode — upgrade main-frame http:// navigations to https://.

Localhost, private LAN addresses, and non-http schemes are left alone so
printers, routers, and the Control API keep working. The loopback/LAN
check follows Chromium's host semantics: a trailing dot is ignored
("localhost.", "127.0.0.1."), and the IPv4 shorthands Chromium
canonicalizes ("0x7f.1", "0177.0.0.1", "127.1", the dword "2130706433")
are parsed before the range check — alias-spelled local servers are
never rewritten. Pure logic: no Qt.
"""

from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit, urlunsplit


def _parse_ipv4_part(part: str) -> int:
    """One Chromium-style IPv4 component: 0x hex, leading-0 octal, decimal.

    Raises ValueError for anything Chromium would reject as a component
    ("" or "0x" with no digits, "08" — 8 is not an octal digit, "abc").
    """
    # Digit checks first: bare int() also accepts "-1", "+1" and "1_0",
    # none of which Chromium parses as IPv4. A signed part reached
    # IPAddress(-1) and raised out of the navigation slot; signed/
    # underscored spellings were exempted from HTTPS-Only as loopback/
    # private aliases Chromium itself would treat as hostnames.
    if part[:2].lower() == "0x":
        digits = part[2:]
        if not digits or any(c not in "0123456789abcdefABCDEF" for c in digits):
            raise ValueError(part)
        return int(digits, 16)
    if len(part) > 1 and part[0] == "0":
        if any(c not in "01234567" for c in part):
            raise ValueError(part)
        return int(part, 8)
    if not part or any(not "0" <= c <= "9" for c in part):
        raise ValueError(part)
    return int(part, 10)


def _chromium_ipv4(name: str) -> ipaddress.IPv4Address | None:
    """Parse the IPv4 shorthands Chromium accepts but ip_address() rejects.

    Chromium's URL canonicalizer turns "0x7f.1", "0177.0.0.1", "127.1"
    and the bare dword "2130706433" into dotted quads — every one of them
    reaches 127.0.0.1 in the real engine. Python's ip_address() raises
    on all of them, so without this parser HTTPS-Only rewrote those
    loopback spellings to https:// (a scheme local servers never speak)
    and the load died. Public shorthands keep the upgrade: only parsed
    private/loopback addresses are exempt. None when not such a form.
    """
    parts = name.split(".")
    if not 1 <= len(parts) <= 4:
        return None
    try:
        nums = [_parse_ipv4_part(p) for p in parts]
    except ValueError:
        return None
    if any(v > 255 for v in nums[:-1]):
        return None
    # The last part covers the remaining low bytes: d, c (16-bit),
    # b (24-bit), a (whole 32-bit value).
    if nums[-1] >= 1 << (8 * (5 - len(nums))):
        return None
    value = nums[-1]
    for i, v in enumerate(nums[:-1]):
        value |= v << (8 * (3 - i))
    return ipaddress.IPv4Address(value)


def _is_private_host(host: str) -> bool:
    name = (host or "").strip("[]").lower()
    if name.endswith("."):
        name = name[:-1]  # "localhost." / "127.0.0.1." == their dotless form
    if not name:
        return True
    if name in ("localhost", "localhost.localdomain"):
        return True
    if name.endswith(".local") or name.endswith(".localhost"):
        return True
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None
    try:
        ip = ipaddress.ip_address(name)
    except ValueError:
        ip = _chromium_ipv4(name)
    if ip is None:
        return False
    return bool(
        ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast
    )


def is_upgradable(url: str) -> bool:
    """True when HTTPS-Only should rewrite this URL."""
    try:
        parts = urlsplit(url or "")
    except Exception:
        return False
    if parts.scheme.lower() != "http":
        return False
    host = parts.hostname or ""
    return not _is_private_host(host)


def upgrade_url(url: str) -> str | None:
    """Return the https:// equivalent, or None when no rewrite is needed."""
    if not is_upgradable(url):
        return None
    try:
        parts = urlsplit(url)
    except Exception:
        return None
    netloc = parts.netloc
    # Drop explicit :80 so https://host:80 does not leak through.
    if netloc.endswith(":80"):
        netloc = netloc[:-3]
    return urlunsplit(("https", netloc, parts.path, parts.query, parts.fragment))
