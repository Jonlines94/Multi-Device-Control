"""The latest iPadOS Apple has released, per iPad model (0.34.0).

We read Apple's own public version feed (gdmf.apple.com) - the same list Apple's software-update
servers use - and work out, for a given iPad model identifier (e.g. ``iPad13,4``), the newest
iPadOS release that model is allowed to run. No Apple account or token is needed; the feed is public.

Nothing here talks to a device. The caller passes an iPad's reported ProductType and ProductVersion
(read over the bridge) and we say whether it is up to date, behind, or unknown.

iPad OS updates are reported by Apple under the "iOS" asset sets in this feed (iPadOS shares the
train), so we scan every asset-set family rather than guessing the key name.
"""
from __future__ import annotations

import json
import logging
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app import config

log = logging.getLogger(__name__)

FEED_URL = "https://gdmf.apple.com/v2/pmv"
_CACHE = config.DATA_DIR / "ipad_versions_feed.json"
_MAX_AGE_S = 12 * 3600        # refresh at most twice a day
_TIMEOUT_S = 20

# Friendly names for the iPad model identifiers people actually have on a yacht. Anything not listed
# falls back to a tidy "iPad (<identifier>)" so an unknown model still reads sensibly.
MODEL_NAMES: Dict[str, str] = {
    "iPad13,1": "iPad Air (4th gen)", "iPad13,2": "iPad Air (4th gen)",
    "iPad13,4": "iPad Pro 11-inch (3rd gen)", "iPad13,5": "iPad Pro 11-inch (3rd gen)",
    "iPad13,6": "iPad Pro 11-inch (3rd gen)", "iPad13,7": "iPad Pro 11-inch (3rd gen)",
    "iPad13,8": "iPad Pro 12.9-inch (5th gen)", "iPad13,9": "iPad Pro 12.9-inch (5th gen)",
    "iPad13,10": "iPad Pro 12.9-inch (5th gen)", "iPad13,11": "iPad Pro 12.9-inch (5th gen)",
    "iPad13,16": "iPad Air (5th gen)", "iPad13,17": "iPad Air (5th gen)",
    "iPad13,18": "iPad (10th gen)", "iPad13,19": "iPad (10th gen)",
    "iPad14,1": "iPad mini (6th gen)", "iPad14,2": "iPad mini (6th gen)",
    "iPad14,3": "iPad Pro 11-inch (4th gen)", "iPad14,4": "iPad Pro 11-inch (4th gen)",
    "iPad14,5": "iPad Pro 12.9-inch (6th gen)", "iPad14,6": "iPad Pro 12.9-inch (6th gen)",
    "iPad14,8": "iPad Air 11-inch (M2)", "iPad14,9": "iPad Air 11-inch (M2)",
    "iPad14,10": "iPad Air 13-inch (M2)", "iPad14,11": "iPad Air 13-inch (M2)",
    "iPad15,3": "iPad Air 11-inch (M3)", "iPad15,4": "iPad Air 11-inch (M3)",
    "iPad15,5": "iPad Air 13-inch (M3)", "iPad15,6": "iPad Air 13-inch (M3)",
    "iPad15,7": "iPad (A16)", "iPad15,8": "iPad (A16)",
    "iPad16,1": "iPad mini (A17 Pro)", "iPad16,2": "iPad mini (A17 Pro)",
    "iPad16,3": "iPad Pro 11-inch (M4)", "iPad16,4": "iPad Pro 11-inch (M4)",
    "iPad16,5": "iPad Pro 13-inch (M4)", "iPad16,6": "iPad Pro 13-inch (M4)",
}


def model_name(product_type: str) -> str:
    product_type = (product_type or "").strip()
    if not product_type:
        return "iPad"
    if product_type in MODEL_NAMES:
        return MODEL_NAMES[product_type]
    if product_type.lower().startswith("ipad"):
        return f"iPad ({product_type})"
    return product_type


def version_tuple(v: str) -> Tuple[int, ...]:
    """'17.6.1' -> (17, 6, 1). Non-numbers are ignored so a build suffix never breaks the compare."""
    out: List[int] = []
    for part in str(v or "").split("."):
        lead = ""
        for ch in part.strip():          # leading digit run only: "0 (22A)" -> 0, not 22
            if ch.isdigit():
                lead += ch
            else:
                break
        out.append(int(lead) if lead else 0)
    return tuple(out) or (0,)


def _is_ipad(product_type: str) -> bool:
    return str(product_type or "").lower().startswith("ipad")


# -------------------------------------------------------------------------------- the Apple feed ----
def _download() -> Optional[Dict[str, Any]]:
    try:
        req = urllib.request.Request(FEED_URL, headers={"User-Agent": "FleetController"})
        with urllib.request.urlopen(req, timeout=_TIMEOUT_S) as resp:   # noqa: S310 (fixed https URL)
            data = json.loads(resp.read().decode("utf-8"))
        _CACHE.parent.mkdir(parents=True, exist_ok=True)
        _CACHE.write_text(json.dumps(data), encoding="utf-8")
        return data
    except Exception as exc:  # noqa: BLE001
        log.info("could not fetch the Apple version feed: %s", exc)
        return None


def _cached() -> Optional[Dict[str, Any]]:
    try:
        return json.loads(_CACHE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def load_feed(force: bool = False) -> Tuple[Optional[Dict[str, Any]], bool]:
    """Return (feed, fresh). Uses a <=12h cache; fetches when missing, stale or forced.

    On a failed fetch an older cache is still returned (fresh=False) so the dashboard keeps working
    offline; only when there is no cache at all do we return (None, False)."""
    age = _CACHE.stat().st_mtime if _CACHE.exists() else 0
    if not force and age and (time.time() - age) < _MAX_AGE_S:
        cached = _cached()
        if cached is not None:
            return cached, True
    fresh = _download()
    if fresh is not None:
        return fresh, True
    return _cached(), False


def _asset_families(feed: Dict[str, Any]) -> List[List[Dict[str, Any]]]:
    """Every list of releases in the feed, public sets first (what users should actually be on)."""
    fams: List[List[Dict[str, Any]]] = []
    for group in ("PublicAssetSets", "AssetSets"):
        block = feed.get(group) or {}
        if isinstance(block, dict):
            for entries in block.values():
                if isinstance(entries, list):
                    fams.append(entries)
    return fams


def latest_for(product_type: str, feed: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The newest iPadOS release `product_type` supports: {version, build, posting_date} or None."""
    if not feed or not product_type:
        return None
    best: Optional[Dict[str, Any]] = None
    best_key: Tuple[int, ...] = ()
    for entries in _asset_families(feed):
        for e in entries:
            devices = e.get("SupportedDevices") or []
            ver = e.get("ProductVersion")
            if not ver or product_type not in devices:
                continue
            key = version_tuple(ver)
            if key > best_key:
                best_key, best = key, {"version": str(ver), "build": str(e.get("Build") or ""),
                                       "posting_date": str(e.get("PostingDate") or "")}
    return best


# ------------------------------------------------------------------------------------- the verdict ----
def assess(product_type: str, product_version: str,
           feed: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Compare an iPad's version with the latest Apple offers it.

    status: 'up_to_date' | 'behind' | 'unknown'. 'latest' is the newest version for the model (or
    None when the feed doesn't list it)."""
    latest = latest_for(product_type, feed)
    cur = (product_version or "").strip()
    name = model_name(product_type)
    if not cur:
        return {"status": "unknown", "latest": latest, "model_name": name,
                "why": "no iPadOS version read from this iPad yet"}
    if latest is None:
        why = ("couldn't reach Apple to check the latest iPadOS" if feed is None
               else f"Apple's feed doesn't list this model ({product_type or 'unknown'})")
        return {"status": "unknown", "latest": latest, "model_name": name, "why": why}
    if version_tuple(cur) >= version_tuple(latest["version"]):
        return {"status": "up_to_date", "latest": latest, "model_name": name,
                "why": f"on the latest iPadOS ({latest['version']})"}
    return {"status": "behind", "latest": latest, "model_name": name,
            "why": f"iPadOS {cur} installed - {latest['version']} is available"}
