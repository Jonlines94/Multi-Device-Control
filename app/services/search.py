"""Global search for the CTRL+K command palette (0.10.0): plain substring matching over what the operator
already manages. It is a finder, not an assistant."""
from __future__ import annotations

from typing import Any, Dict, List

SETTINGS_PAGES = [
    ("Settings", "settings"), ("Backup and recovery", "settings#backup"), ("Networks", "networks"),
    ("Application accounts", "accounts"), ("Diagnostics", "diagnostics"), ("Support bundle", "settings#support"),
    ("Import and export", "settings#data"), ("About", "about"),
]


def _hit(q: str, *parts: Any) -> bool:
    hay = " ".join(str(p) for p in parts if p).lower()
    return all(tok in hay for tok in q.lower().split())


def search(db, q: str, limit: int = 8) -> Dict[str, List[Dict[str, Any]]]:
    q = (q or "").strip()
    out: Dict[str, List[Dict[str, Any]]] = {"devices": [], "locations": [], "groups": [], "applications": [],
                                           "actions": [], "pages": []}
    if not q:
        return out
    for d in db.list_devices():
        if d["lifecycle"] != "ACTIVE":
            continue
        if _hit(q, d["room_name"], d["ip"], d["model"], d.get("serial"), d.get("mac"), d["location_path"],
                d["platform"], " ".join(t["name"] for t in d["tags"]), d["name"]):
            out["devices"].append({"id": d["id"], "name": d["room_name"], "detail": " - ".join(
                x for x in (d["platform"], d["ip"], d["location_path"]) if x)})
            if len(out["devices"]) >= limit:
                break
    tree = db.fleet.location_tree()

    def walk(nodes):
        for n in nodes:
            if _hit(q, n["name"], n["path"]):
                out["locations"].append({"id": n["id"], "name": n["path"], "detail": f"{n['total_devices']} devices"})
            walk(n["children"])
    for s in tree["sites"]:
        walk(s["children"])
    out["locations"] = out["locations"][:limit]
    out["groups"] = [{"id": g["id"], "name": g["name"], "detail": f"{g['member_count']} devices"}
                     for g in db.list_groups() if _hit(q, g["name"], g.get("description"))][:limit]
    out["applications"] = [{"id": a["bundle_id"], "name": a["name"], "detail": "Application"}
                           for a in db.list_favourites() if _hit(q, a["name"], a["bundle_id"])][:limit]
    out["actions"] = [{"id": a["id"], "name": a["name"], "detail": a["action"].replace("_", " ")}
                      for a in db.list_fleet_actions() if _hit(q, a["name"])][:limit]
    out["pages"] = [{"id": p, "name": n, "detail": "Page"} for n, p in SETTINGS_PAGES if _hit(q, n)][:limit]
    return out
