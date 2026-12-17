"""Netflix feasibility test records (shared by the CLI `netflix-test` and the GUI).

The staged, human-confirmed behaviour is preserved: a record only says
"launch_command_returned_successfully" when pyatv accepted the command, and
"user_confirmed_*" only when a person confirmed it on the Apple TV.
No Netflix credentials are ever handled; the only text ever sent is
NETFLIX_TEST_TEXT.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app import config

NETFLIX_BUNDLE_ID = config.NETFLIX_BUNDLE_ID
NETFLIX_TEST_TEXT = config.NETFLIX_TEST_TEXT


def new_record(ip: str, environment: dict) -> Dict[str, Any]:
    return {
        "test": "netflix-test",
        "schema_version": 1,
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "finished_utc": None,
        "completed": False,
        "stopped_at": None,
        "environment": environment,
        "ip": ip,
        "target_bundle_id": NETFLIX_BUNDLE_ID,
        "test_text": NETFLIX_TEST_TEXT,
        "device": None,
        "protocols": None,
        "companion_credentials_loaded": None,
        "interface_map": None,
        "feature_states": None,
        "feature_protocol": None,
        "launch_app_feature_state": None,
        "app_list_feature_state": None,
        "app_list_ok": None,
        "app_count": None,
        "netflix_bundle_found": None,
        "netflix_entry": None,
        "netflix_near_matches": None,
        "launch_command_returned_successfully": None,
        "launch_serviced_by": None,
        "user_confirmed_netflix_launch": None,
        "keyboard_focus_state": None,
        "keyboard_focus_detected": None,
        "text_set_returned_successfully": None,
        "text_set_serviced_by": None,
        "text_get_after_set_matches": None,
        "user_confirmed_text_appeared": None,
        "errors": [],
    }


def record_path(ip: str, record: Dict[str, Any]) -> Path:
    """data/netflix_test_<ip>_<timestamp>.json (never overwrites an existing file)."""
    import re

    started = datetime.fromisoformat(record["started_utc"])
    safe_ip = re.sub(r"[^0-9A-Za-z.\-]", "_", ip)
    base = f"netflix_test_{safe_ip}_{started.strftime('%Y%m%dT%H%M%SZ')}"
    path = config.DATA_DIR / f"{base}.json"
    n = 2
    while path.exists():
        path = config.DATA_DIR / f"{base}_dup{n}.json"
        n += 1
    return path


def save_record(record: Dict[str, Any], path: Path) -> None:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    record["finished_utc"] = datetime.now(timezone.utc).isoformat()
    path.write_text(json.dumps(record, indent=2), encoding="utf-8")


def find_netflix(apps: List[Dict[str, Optional[str]]]) -> Tuple[Optional[dict], List[dict]]:
    """Exact bundle-ID match, plus near matches by name (shown, never assumed)."""
    exact = next((a for a in apps if a["bundle_id"] == NETFLIX_BUNDLE_ID), None)
    if exact:
        return exact, []
    near = [a for a in apps if "netflix" in (a["name"] or "").lower()
            or "netflix" in (a["bundle_id"] or "").lower()]
    return None, near


def apply_snapshot(record: Dict[str, Any], snap: Dict[str, Any]) -> None:
    """Copy device/protocol/feature facts from AppleTVDevice.snapshot() into a record."""
    record["device"] = {k: v for k, v in snap["device"].items() if k != "mac"}
    record["protocols"] = snap["protocols"]
    record["companion_credentials_loaded"] = snap["device"]["companion_paired"]
    record["interface_map"] = snap["interface_map"]
    record["feature_states"] = snap["feature_states"]
    record["feature_protocol"] = snap["feature_protocol"]
    record["launch_app_feature_state"] = snap["feature_states"].get("LaunchApp")
    record["app_list_feature_state"] = snap["feature_states"].get("AppList")


async def run_check(device: Any, record: Dict[str, Any]) -> Dict[str, Any]:
    """GUI step 2 (CHECK NETFLIX): features + app list + exact bundle search."""
    snap = await device.snapshot()
    apply_snapshot(record, snap)
    summary = {
        "launch_app_support": record["launch_app_feature_state"],
        "app_list_support": record["app_list_feature_state"],
        "installed": None,
        "bundle_id": None,
        "name": None,
        "near_matches": [],
        "app_count": None,
    }
    try:
        apps = await device.app_list()
    except Exception as exc:  # noqa: BLE001 - recorded, then re-raised for friendly text
        record["app_list_ok"] = False
        from app.services.errors import technical

        record["errors"].append({"stage": "app_list", "error": technical(exc)})
        raise
    record["app_list_ok"] = True
    record["app_count"] = len(apps)
    summary["app_count"] = len(apps)
    found, near = find_netflix(apps)
    record["netflix_bundle_found"] = found is not None
    record["netflix_entry"] = found
    record["netflix_near_matches"] = near
    summary["installed"] = found is not None
    summary["near_matches"] = near
    if found:
        summary["bundle_id"] = found["bundle_id"]
        summary["name"] = found["name"]
    else:
        summary["error"] = "NETFLIX NOT FOUND"  # exact bundle id not in the app list
    return summary
