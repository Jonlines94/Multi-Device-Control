"""Duplicate prevention (0.10.0). An IP address is NOT a device identity: a device whose IP changed is matched by
its identifier (see services.fleet.match_managed / apply_conf) and never becomes a second record. This module
covers the remaining case - a "new" device that LOOKS like one already in the fleet (same IP, same hardware
address/serial, same name) - so the operator can decide. Nothing here ever merges anything by itself."""
from __future__ import annotations

from typing import Any, Dict, List, Optional


def _norm_mac(m: Optional[str]) -> str:
    return "".join(ch for ch in (m or "").lower() if ch.isalnum())


def find_possible_duplicates(db, *, ip: Optional[str] = None, name: Optional[str] = None,
                             mac: Optional[str] = None, serial: Optional[str] = None,
                             provider: Optional[str] = None, exclude_id: Optional[int] = None) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    nmac = _norm_mac(mac)
    for r in db.list_devices():
        if r["lifecycle"] != "ACTIVE" or r["id"] == exclude_id:
            continue
        reasons = []
        if ip and r["ip"] == ip:
            reasons.append("SAME_IP")
        if nmac and _norm_mac(r.get("mac")) == nmac:
            reasons.append("SAME_MAC")
        if serial and r.get("serial") and r["serial"].strip().lower() == serial.strip().lower():
            reasons.append("SAME_SERIAL")
        if name and r["room_name"].strip().lower() == name.strip().lower() and \
                (not provider or r["provider"] == provider):
            reasons.append("SAME_NAME")
        # a name alone is not evidence (two TVs can both be called "Living Room"); it is shown only as an extra
        if any(x != "SAME_NAME" for x in reasons):
            out.append({"id": r["id"], "name": r["room_name"], "ip": r["ip"], "provider": r["provider"],
                        "model": r["model"], "identifier": r["identifier"], "mac": r.get("mac"),
                        "serial": r.get("serial"), "location": r["location_path"], "status": r["status"],
                        "last_seen": r["last_seen"], "reasons": reasons})
    return out
