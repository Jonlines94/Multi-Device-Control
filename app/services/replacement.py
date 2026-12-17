"""Replace Device workflow (0.10.0), provider independent.

The new device must already be IN the fleet (discovered and added, never paired as part of this step). A
replacement transfers ORGANISATION only:

  transferred   friendly name, location, groups, tags, notes, deck, saved-action targeting, and the fact that
                applications were set up (as RE_PROVISION_REQUIRED on the new device, never as a done state)
  never moved   pairing credentials / certificates, identifiers, MAC, serial, IP, provider authentication state

The old device stays in the database as REPLACED (renamed "<name> (replaced)", replaced_by_device_id set) with its
whole audit history; the new one records replacement_of_device_id and the date. The change is one SQLite
transaction (FleetStore.replace_device) preceded by a configuration snapshot.
"""
from __future__ import annotations

from typing import Any, Dict

from app.database.fleet_store import StoreError

NOT_TRANSFERRED = ["Pairing credentials and certificates", "Device identifier", "MAC address and serial number",
                   "IP address", "Provider authentication state", "Audit history (stays with the old device)"]


def preview(db, old_id: int, new_id: int) -> Dict[str, Any]:
    old, new = db.get_device(old_id), db.get_device(new_id)
    if old is None or new is None:
        raise StoreError("NOT_FOUND", "DEVICE NOT FOUND", 404)
    problems = []
    if old_id == new_id:
        problems.append("Choose two different devices")
    if old["lifecycle"] != "ACTIVE":
        problems.append("The old device is already replaced or retired")
    if new["lifecycle"] != "ACTIVE" or new["replacement_of_device_id"]:
        problems.append("The new device is already part of a replacement")
    with db._conn() as c:
        apps = [r["app_id"] for r in c.execute("SELECT app_id FROM provisioning_status WHERE device_id=?", (old_id,))]
        actions = [r["name"] for r in c.execute("SELECT name, target_ids FROM fleet_actions WHERE target_type='devices'")
                   if old_id in __import__("json").loads(r["target_ids"] or "[]")]
    return {
        "old": {"id": old["id"], "name": old["room_name"], "platform": old["platform"], "ip": old["ip"],
                "model": old["model"], "status": old["status"]},
        "new": {"id": new["id"], "name": new["room_name"], "platform": new["platform"], "ip": new["ip"],
                "model": new["model"], "status": new["status"], "paired": new["paired"]},
        "transfer": {
            "friendly_name": {"from": new["room_name"], "to": old["room_name"]},
            "location": old["location_path"] or "(none)",
            "groups": [g["name"] for g in old["groups"]], "tags": [t["name"] for t in old["tags"]],
            "notes": bool(old["notes"]), "applications": apps, "saved_actions": actions,
        },
        "not_transferred": NOT_TRANSFERRED,
        "after": {"old_name": f"{old['room_name']} (replaced)", "provisioning": "RE-PROVISION REQUIRED" if apps else "-",
                  "new_must_be_paired_independently": not new["paired"]},
        "problems": problems, "can_apply": not problems,
        "cross_platform": old["provider"] != new["provider"],
    }


async def apply(app, old_id: int, new_id: int) -> Dict[str, Any]:
    db = app.state.db
    pv = preview(db, old_id, new_id)
    if not pv["can_apply"]:
        raise StoreError("BAD_REQUEST", "; ".join(pv["problems"]).upper(), 422)
    old, new = db.get_device(old_id), db.get_device(new_id)
    snap = app.state.snapshots.create("replace-device", f"{old['room_name']} -> {new['room_name']}")
    transfer = {"friendly_name": old["room_name"], "notes": old["notes"] or new["notes"]}
    result = db.fleet.replace_device(old_id, new_id, transfer)
    try:   # drop any live control session to the retired unit; its stored credentials are NOT deleted
        await app.state.manager.forget(old["identifier"], delete_credentials=False)
    except Exception:  # noqa: BLE001
        pass
    db.fleet.audit("device_replaced", old, {"replaced_by": new_id, "replacement_date": result["replacement_date"]})
    db.fleet.audit("device_replaced", new, {"replacement_of": old_id})
    db.fleet.notify(f"replaced:{new_id}", "DEVICE_REPLACED", f"{result['new_name']} replaced {old['room_name']}",
                    "Pair the new device and re-provision its applications." if pv["after"]["new_must_be_paired_independently"]
                    else "Re-provision its applications.", "info", new_id)
    return {**result, "snapshot": snap["name"]}
