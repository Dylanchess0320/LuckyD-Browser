"""Filter-list catalog + updater for the EasyList-scale ad blocker.

LuckyD never redistributes list content (EasyList/EasyPrivacy are GPL):
this module carries the upstream URLs and fetches lists on demand into
the browser's user data dir. Downloads are HTTPS-only, size-capped, and
timeboxed so a hung CDN can never wedge the control API; failures leave
any previously installed list untouched on disk.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
import urllib.request
from pathlib import Path

from browser_core.settings import DATA_DIR

LISTS_DIR = DATA_DIR / "adblock-lists"

#: Ships as URLs only — content is fetched at runtime (licence-clean).
#: ``fallback_url`` is the adblockplus.org mirror, tried when the primary
#: 404s or times out (easylist.to has moved paths historically).
CATALOG: list[dict[str, str]] = [
    {
        "id": "easylist",
        "name": "EasyList",
        "url": "https://easylist.to/easylist/easylist.txt",
        "fallback_url": "https://easylist-downloads.adblockplus.org/easylist.txt",
        "about": "General ads (the standard EasyList)",
    },
    {
        "id": "easyprivacy",
        "name": "EasyPrivacy",
        "url": "https://easylist.to/easylist/easyprivacy.txt",
        "fallback_url": "https://easylist-downloads.adblockplus.org/easyprivacy.txt",
        "about": "Trackers, analytics and telemetry",
    },
]

MAX_LIST_BYTES = 40 * 1024 * 1024  # 40 MB cap (real lists are ~2-4 MB)
DOWNLOAD_TIMEOUT_SEC = 60
#: User-visible staleness: the dashboard/control API surfaces this, and
#: /adblock/update refreshes anything older.
STALE_AFTER_DAYS = 7

_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) LuckyDBrowser/1.0 (adblock filter update)"


def _meta_path(list_id: str) -> Path:
    return LISTS_DIR / f"{list_id}.meta.json"


def _data_path(list_id: str) -> Path:
    return LISTS_DIR / f"{list_id}.txt"


def catalog_entry(list_id: str) -> dict[str, str] | None:
    for entry in CATALOG:
        if entry["id"] == list_id:
            return entry
    return None


def list_state() -> list[dict[str, object]]:
    """Every catalog list with install state, rule counts and age."""
    states: list[dict[str, object]] = []
    for entry in CATALOG:
        item: dict[str, object] = dict(entry)
        data_path = _data_path(entry["id"])
        meta_path = _meta_path(entry["id"])
        item["installed"] = data_path.exists()
        item["size_bytes"] = data_path.stat().st_size if data_path.exists() else 0
        if meta_path.exists():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8-sig"))
                fetched = float(meta.get("fetched_at", 0) or 0)
                item["fetched_at"] = fetched
                item["age_days"] = round(max(0.0, time.time() - fetched) / 86400, 1)
                item["rules"] = int(meta.get("rules", 0) or 0)
                item["exceptions"] = int(meta.get("exceptions", 0) or 0)
                item["skipped"] = int(meta.get("skipped", 0) or 0)
            except Exception:
                item["fetched_at"] = 0
        else:
            item["fetched_at"] = 0
        raw_fetched: object = item.get("fetched_at", 0)
        item["stale"] = bool(
            item.get("installed")
            and isinstance(raw_fetched, (int, float))
            and float(raw_fetched) < time.time() - STALE_AFTER_DAYS * 86400
        )
        states.append(item)
    return states


def remove_list(list_id: str) -> dict[str, object]:
    """Uninstall one downloaded list (the built-in adblock.txt stays)."""
    entry = catalog_entry(list_id)
    if entry is None:
        return {"state": "error", "error": f"unknown list id '{list_id}'"}
    removed = False
    for path in (_data_path(list_id), _meta_path(list_id)):
        try:
            if path.exists():
                path.unlink()
                removed = True
        except Exception as exc:
            return {"state": "error", "error": f"could not remove {path.name}: {exc}"}
    return {"state": "ok", "removed": removed, "lists": list_state()}


def _fetch_url(url: str) -> str:
    if not url.lower().startswith("https://"):
        raise ValueError("filter list URLs must be HTTPS")
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    with urllib.request.urlopen(req, timeout=DOWNLOAD_TIMEOUT_SEC) as resp:  # nosec B310
        data = resp.read(MAX_LIST_BYTES + 1)
    if len(data) > MAX_LIST_BYTES:
        raise ValueError(f"filter list exceeded {MAX_LIST_BYTES} bytes")
    return data.decode("utf-8", errors="replace")


def _download(entry: dict[str, str]) -> str:
    """Primary URL first, then the mirror when one is configured."""
    try:
        return _fetch_url(entry["url"])
    except Exception:
        fallback = entry.get("fallback_url")
        if fallback:
            return _fetch_url(fallback)
        raise


def update_lists(ids: list[str] | None = None) -> dict[str, object]:
    """Fetch (or refresh) catalog lists; returns per-list results.

    A failed download never removes the previously installed file — the
    engine keeps serving the stale list until a refresh succeeds.
    """
    wanted = list(ids) if ids else [e["id"] for e in CATALOG]
    results: list[dict[str, object]] = []
    LISTS_DIR.mkdir(parents=True, exist_ok=True)
    for list_id in wanted:
        entry = catalog_entry(str(list_id))
        if entry is None:
            results.append({"id": list_id, "state": "error", "error": "unknown list id"})
            continue
        try:
            text = _download(entry)
            # Parse BEFORE replacing the installed file: a broken/empty
            # download must never clobber a working list.
            from browser_core.easylist import FilterSet

            probe = FilterSet()
            probe.parse_text(text)
            if probe.rule_count + probe.exception_count == 0:
                raise ValueError("download parsed to zero rules (bad list?)")

            def _atomic_write(target: Path, content: str) -> None:
                target.parent.mkdir(parents=True, exist_ok=True)
                fd, tmp_name = tempfile.mkstemp(
                    prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
                )
                tmp_path = Path(tmp_name)
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as fh:
                        fh.write(content)
                    tmp_path.replace(target)
                except BaseException:
                    tmp_path.unlink(missing_ok=True)
                    raise

            data_path = _data_path(entry["id"])
            _atomic_write(data_path, text)
            meta = {
                "id": entry["id"],
                "fetched_at": time.time(),
                "source_url": entry["url"],
                "rules": probe.rule_count,
                "exceptions": probe.exception_count,
                "skipped": probe.skipped_count,
            }
            _atomic_write(_meta_path(entry["id"]), json.dumps(meta, indent=1))
            results.append({"id": entry["id"], "state": "ok", "rules": probe.rule_count})
        except Exception as exc:
            results.append({"id": entry["id"], "state": "error", "error": str(exc)})
    ok = all(r.get("state") == "ok" for r in results) and results
    return {
        "state": "ok"
        if ok
        else "partial"
        if any(r.get("state") == "ok" for r in results)
        else "error",
        "results": results,
        "lists": list_state(),
    }
