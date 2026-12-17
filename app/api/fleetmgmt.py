"""Fleet management (0.10.0): overview, locations, tags, saved views, maintenance, bulk edit / rename, audit,
notifications, search, network inventory, roles. Provider independent: nothing here talks to a device."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app.api.deps import ApiError, db_of, manager_of
from app.database.fleet_store import StoreError
from app.services import health, roles, search as search_svc
from app.services.events import console

router = APIRouter(prefix="/api")
BULK_SNAPSHOT_AT = 5      # a bulk configuration change touching this many devices takes a snapshot first


def _ids(request: Request, ids: List[int]) -> List[int]:
    db = db_of(request)
    known = {d["id"] for d in db.list_devices()}
    missing = [i for i in ids if i not in known]
    if missing:
        raise ApiError(404, "NOT_FOUND", f"{len(missing)} SELECTED DEVICE(S) NO LONGER EXIST")
    return list(dict.fromkeys(ids))


# --------------------------------------------------------------- overview / health
@router.get("/overview")
async def overview(request: Request):
    return health.fleet_overview(db_of(request))


@router.get("/devices/{device_id}/detail")
async def device_detail(device_id: int, request: Request):
    """Everything the device drawer shows beyond the list row: metrics, recent activity, network inventory."""
    db = db_of(request)
    row = db.get_device(device_id)
    if row is None:
        raise ApiError(404, "NOT_FOUND", "DEVICE NOT FOUND")
    row = health.annotate_health(db, [row])[0]
    return {"device": row, "stats": db.fleet.device_stats(device_id),
            "activity": db.fleet.list_audit(device_id=device_id, limit=25),
            "network": _inventory_row(db, row, _networks(db)),
            "replaced_by": (db.get_device(row["replaced_by_device_id"]) or {}).get("room_name") if row["replaced_by_device_id"] else None,
            "replacement_of": (db.get_device(row["replacement_of_device_id"]) or {}).get("room_name") if row["replacement_of_device_id"] else None}


# --------------------------------------------------------------- network inventory
def _networks(db) -> list:
    import ipaddress
    out = []
    for n in db.list_networks():
        try:
            out.append((ipaddress.ip_network(n["cidr"], strict=False), n["name"]))
        except ValueError:
            pass
    return out


def _method(row: Dict[str, Any]) -> str:
    srcs = row.get("discovery_sources") or []
    m = (row.get("discovery_method") or "").lower()
    if "network_scan" in srcs or "scan" in m and "mdns" not in m:
        return "NETWORK_SCAN"
    if "csv" in m or "manual" in srcs or m in ("ip-probe", "manual"):
        return "MANUAL_IP"
    if "mdns" in srcs and "mdns-unicast" not in m:
        return "MDNS"
    if "mdns-unicast" in m or "cached" in m or "cached" in srcs:
        return "KNOWN_DEVICE_REFRESH"
    if "mdns" in m:
        return "MDNS"
    return "UNKNOWN"


def _inventory_row(db, r: Dict[str, Any], nets: list) -> Dict[str, Any]:
    import ipaddress
    subnet, net_name = None, None
    try:
        addr = ipaddress.ip_address(r["ip"])
        for net, name in nets:
            if addr in net:
                subnet, net_name = str(net), name
                break
    except ValueError:
        pass
    return {"id": r["id"], "name": r["room_name"], "ip": r["ip"], "mac": r["mac"], "hostname": r["hostname"],
            "subnet": subnet, "network": net_name, "provider": r["provider"], "platform": r["platform"],
            "discovery_method": _method(r), "last_discovery_at": r["last_discovery_at"] or r["last_seen"]}


@router.get("/network-inventory")
async def network_inventory(request: Request):
    db = db_of(request)
    nets = _networks(db)
    return {"devices": [_inventory_row(db, r, nets) for r in db.list_devices() if r["lifecycle"] == "ACTIVE"]}


# --------------------------------------------------------------- locations
class LocationBody(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    parent_id: Optional[int] = None
    type: str = "AREA"
    site_id: Optional[int] = None
    notes: str = Field(default="", max_length=500)


class LocationPatch(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    type: Optional[str] = None
    notes: Optional[str] = Field(default=None, max_length=500)
    sort_order: Optional[int] = None
    parent_id: Optional[int] = None     # only applied when the key is present (null = move to the top level)


class LocationDelete(BaseModel):
    reassign_to: Optional[int] = None   # location id, or 0 / null = unassigned
    confirm: bool = False


class LocationAssign(BaseModel):
    device_ids: List[int] = Field(min_length=1, max_length=2000)
    location_id: Optional[int] = None


@router.get("/locations")
async def locations(request: Request):
    return db_of(request).fleet.location_tree()


@router.post("/locations")
async def create_location(body: LocationBody, request: Request):
    db = db_of(request)
    loc = db.fleet.create_location(body.name, body.parent_id, body.type, body.site_id, body.notes)
    db.fleet.audit("location_created", detail={"name": loc["path"]})
    return {"location": loc, **db.fleet.location_tree()}


@router.patch("/locations/{loc_id}")
async def patch_location(loc_id: int, body: LocationPatch, request: Request):
    db = db_of(request)
    kw: Dict[str, Any] = {"name": body.name, "type": body.type, "notes": body.notes, "sort_order": body.sort_order}
    if "parent_id" in body.model_fields_set:
        kw["parent_id"] = body.parent_id
    loc = db.fleet.update_location(loc_id, **kw)
    db.fleet.audit("location_changed", detail={"location": loc["path"]})
    return {"location": loc, **db.fleet.location_tree()}


@router.delete("/locations/{loc_id}")
async def delete_location(loc_id: int, request: Request, reassign_to: Optional[int] = None, confirm: bool = False):
    db = db_of(request)
    loc = db.fleet.get_location(loc_id)
    mode: Any = "NONE" if reassign_to is None and not confirm else (reassign_to or 0)
    res = db.fleet.delete_location(loc_id, mode, confirm)
    db.fleet.audit("location_deleted", detail={"name": (loc or {}).get("path"), "devices_moved": res["devices_moved"]})
    return {**res, **db.fleet.location_tree()}


@router.post("/locations/assign")
async def assign_location(body: LocationAssign, request: Request):
    db = db_of(request)
    ids = _ids(request, body.device_ids)
    if len(ids) >= BULK_SNAPSHOT_AT:
        request.app.state.snapshots.create("bulk-edit", "assign location")
    n = db.fleet.assign_location(ids, body.location_id or None)
    loc = db.fleet.get_location(body.location_id) if body.location_id else None
    for i in ids:
        db.fleet.audit("location_changed", db.get_device(i), {"location": loc["path"] if loc else None})
    return {"updated": n}


@router.put("/sites/{site_id}")
async def rename_site(site_id: int, body: LocationPatch, request: Request):
    if not body.name:
        raise ApiError(422, "BAD_REQUEST", "NAME IS REQUIRED")
    return {"site": db_of(request).fleet.rename_site(site_id, body.name)}


# --------------------------------------------------------------- tags
class TagBody(BaseModel):
    name: str = Field(min_length=1, max_length=80)


@router.get("/tags")
async def tags(request: Request):
    return {"tags": db_of(request).fleet.list_tags()}


@router.post("/tags")
async def create_tag(body: TagBody, request: Request):
    db = db_of(request)
    t = db.fleet.create_tag(body.name)
    db.fleet.audit("tag_created", detail={"tag": t["name"]})
    return {"tag": t, "tags": db.fleet.list_tags()}


@router.patch("/tags/{tag_id}")
async def rename_tag(tag_id: int, body: TagBody, request: Request):
    db = db_of(request)
    t = db.fleet.rename_tag(tag_id, body.name)
    db.fleet.audit("tag_changed", detail={"tag": t["name"]})
    return {"tag": t, "tags": db.fleet.list_tags()}


@router.delete("/tags/{tag_id}")
async def delete_tag(tag_id: int, request: Request):
    db = db_of(request)
    if not db.fleet.delete_tag(tag_id):
        raise ApiError(404, "NOT_FOUND", "TAG NOT FOUND")
    db.fleet.audit("tag_deleted", detail={"tag_id": tag_id})
    return {"tags": db.fleet.list_tags()}


# --------------------------------------------------------------- bulk edit
class Maintenance(BaseModel):
    enabled: bool
    reason: str = Field(default="", max_length=200)
    expected_end: Optional[str] = Field(default=None, max_length=40)


class BulkEdit(BaseModel):
    device_ids: List[int] = Field(min_length=1, max_length=2000)
    location_id: Optional[int] = None            # applied only when the key is present (null/0 = unassigned)
    add_group_ids: List[int] = Field(default_factory=list, max_length=200)
    remove_group_ids: List[int] = Field(default_factory=list, max_length=200)
    add_tag_ids: List[int] = Field(default_factory=list, max_length=200)
    remove_tag_ids: List[int] = Field(default_factory=list, max_length=200)
    maintenance: Optional[Maintenance] = None


@router.post("/devices/bulk-edit")
async def bulk_edit(body: BulkEdit, request: Request):
    """Assign location / groups / tags, remove tags, set or clear maintenance on many devices. A snapshot is taken
    first when the change touches BULK_SNAPSHOT_AT or more devices, so it can be undone from Backup and recovery."""
    db = db_of(request)
    ids = _ids(request, body.device_ids)
    snap = None
    if len(ids) >= BULK_SNAPSHOT_AT:
        snap = request.app.state.snapshots.create("bulk-edit", f"{len(ids)} devices").get("name")
    done: Dict[str, Any] = {}
    if "location_id" in body.model_fields_set:
        done["location"] = db.fleet.assign_location(ids, body.location_id or None)
    for g in body.add_group_ids:
        if db.get_group(g) is None:
            raise ApiError(404, "NOT_FOUND", "GROUP NOT FOUND")
        db.add_to_group(g, ids)
    for g in body.remove_group_ids:
        db.remove_from_group(g, ids)
    if body.add_tag_ids:
        db.fleet.tag_devices(body.add_tag_ids, ids)
    if body.remove_tag_ids:
        db.fleet.tag_devices(body.remove_tag_ids, ids, remove=True)
    if body.maintenance is not None:
        m = body.maintenance
        done["maintenance"] = db.fleet.set_maintenance(ids, m.enabled, m.reason, m.expected_end)
    detail = {k: v for k, v in body.model_dump(exclude={"device_ids"}).items() if v not in (None, [], {})}
    db.fleet.audit("bulk_edit", detail={"devices": len(ids), **detail})
    for i in ids:
        row = db.get_device(i)
        if body.maintenance is not None:
            db.fleet.audit("maintenance_on" if body.maintenance.enabled else "maintenance_off", row,
                           {"reason": body.maintenance.reason})
    return {"updated": len(ids), "snapshot": snap, "devices": [db.get_device(i) for i in ids]}


class RenameBody(BaseModel):
    device_ids: List[int] = Field(min_length=1, max_length=2000)
    prefix: str = Field(default="", max_length=60)
    start: int = Field(default=1, ge=0, le=100000)
    pad: int = Field(default=2, ge=0, le=6)
    suffix: str = Field(default="", max_length=40)
    confirm: bool = False


def _rename_plan(request: Request, body: RenameBody) -> Dict[str, Any]:
    db = db_of(request)
    ids = _ids(request, body.device_ids)
    rows = {r["id"]: r for r in db.list_devices()}
    plan, new_names = [], []
    for n, i in enumerate(ids):
        new = f"{body.prefix}{str(body.start + n).zfill(body.pad)}{body.suffix}".strip()
        plan.append({"id": i, "old": rows[i]["room_name"], "new": new})
        new_names.append(new.lower())
    others = {r["room_name"].lower() for r in rows.values() if r["id"] not in set(ids) and r["lifecycle"] == "ACTIVE"}
    problems = []
    if not body.prefix.strip() and not body.suffix.strip():
        problems.append("Enter a prefix or suffix")
    if any(not p["new"] or len(p["new"]) > 80 for p in plan):
        problems.append("A generated name is empty or longer than 80 characters")
    clash = sorted({n for n in new_names if n in others})
    if clash:
        problems.append("These names already belong to other devices: " + ", ".join(clash[:5]))
    return {"changes": plan, "problems": problems, "can_apply": not problems}


@router.post("/devices/bulk-rename/preview")
async def bulk_rename_preview(body: RenameBody, request: Request):
    return _rename_plan(request, body)


@router.post("/devices/bulk-rename")
async def bulk_rename(body: RenameBody, request: Request):
    """Renaming is never silent: the caller must have seen the preview and send confirm=true."""
    if not body.confirm:
        raise ApiError(422, "CONFIRM_REQUIRED", "PREVIEW THE NEW NAMES AND CONFIRM BEFORE RENAMING")
    plan = _rename_plan(request, body)
    if not plan["can_apply"]:
        raise ApiError(422, "BAD_REQUEST", "; ".join(plan["problems"]).upper())
    db = db_of(request)
    if len(plan["changes"]) >= BULK_SNAPSHOT_AT:
        request.app.state.snapshots.create("bulk-edit", "bulk rename")
    for ch in plan["changes"]:
        row = db.update_device(ch["id"], room_name=ch["new"])
        db.fleet.audit("device_renamed", row, {"from": ch["old"], "to": ch["new"]})
    return {"renamed": len(plan["changes"]), "changes": plan["changes"]}


# --------------------------------------------------------------- maintenance (single device)
@router.post("/devices/{device_id}/maintenance")
async def device_maintenance(device_id: int, body: Maintenance, request: Request):
    db = db_of(request)
    if db.get_device(device_id) is None:
        raise ApiError(404, "NOT_FOUND", "DEVICE NOT FOUND")
    db.fleet.set_maintenance([device_id], body.enabled, body.reason, body.expected_end)
    row = db.get_device(device_id)
    db.fleet.audit("maintenance_on" if body.enabled else "maintenance_off", row, {"reason": body.reason})
    if body.enabled:
        db.fleet.resolve_notification(f"offline:{device_id}")
    return {"device": health.annotate_health(db, [row])[0]}


# --------------------------------------------------------------- saved views
class ViewBody(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    filters: Dict[str, Any] = Field(default_factory=dict)


@router.get("/views")
async def views(request: Request):
    return {"views": db_of(request).fleet.list_views()}


@router.post("/views")
async def save_view(body: ViewBody, request: Request):
    f = db_of(request).fleet
    v = f.save_view(body.name, body.filters)
    return {"view": v, "views": f.list_views()}


@router.patch("/views/{view_id}")
async def rename_view(view_id: int, body: ViewBody, request: Request):
    f = db_of(request).fleet
    f.rename_view(view_id, body.name)
    return {"views": f.list_views()}


@router.delete("/views/{view_id}")
async def delete_view(view_id: int, request: Request):
    f = db_of(request).fleet
    if not f.delete_view(view_id):
        raise ApiError(404, "NOT_FOUND", "VIEW NOT FOUND")
    return {"views": f.list_views()}


@router.post("/views/{view_id}/default")
async def default_view(view_id: int, request: Request):
    f = db_of(request).fleet
    f.set_default_view(view_id)
    return {"views": f.list_views()}


@router.delete("/views-default")
async def clear_default_view(request: Request):
    f = db_of(request).fleet
    f.set_default_view(None)
    return {"views": f.list_views()}


# --------------------------------------------------------------- audit / notifications / search / roles
@router.get("/audit")
async def audit(request: Request, device_id: Optional[int] = None, action: Optional[str] = None,
                limit: int = 100, before_id: Optional[int] = None):
    return {"entries": db_of(request).fleet.list_audit(device_id, action, limit, before_id)}


class NotifyBody(BaseModel):
    ids: Optional[List[int]] = None


@router.get("/notifications")
async def notifications(request: Request, unread: bool = False):
    return db_of(request).fleet.list_notifications(unread_only=unread)


@router.post("/notifications/read")
async def notifications_read(body: NotifyBody, request: Request):
    f = db_of(request).fleet
    f.mark_notifications(body.ids)
    return f.list_notifications()


@router.post("/notifications/acknowledge")
async def notifications_ack(body: NotifyBody, request: Request):
    f = db_of(request).fleet
    f.mark_notifications(body.ids, acknowledge=True)
    return f.list_notifications()


@router.post("/notifications/clear")
async def notifications_clear(request: Request):
    f = db_of(request).fleet
    n = f.clear_acknowledged()
    return {"cleared": n, **f.list_notifications()}


@router.get("/search")
async def search(request: Request, q: str = ""):
    return search_svc.search(db_of(request), q[:100])


@router.get("/system/roles")
async def system_roles():
    return roles.describe()


@router.get("/system/tasks")
async def system_tasks(request: Request):
    return {"tasks": getattr(request.app.state, "tasks", {})}
