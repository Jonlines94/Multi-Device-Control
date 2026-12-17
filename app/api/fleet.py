"""Fleet records: list / add / bulk add / edit / remove / refresh."""
from __future__ import annotations

import asyncio
from typing import Any, Dict, Tuple

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.api.deps import ApiError, api_error_from, db_of, device_or_404, discovery_of, group_api_error, manager_of
from app.database.db import GroupError, now_iso
from app.models.schemas import AddDeviceRequest, BulkAddRequest, UpdateDeviceRequest
from app.providers import android as android_provider
from app.providers.base import ANDROID_TV
from app.services import network
from app.services.errors import translate_error
from app.services.events import console
from app.services.identify import APPLE, GOOGLE
from app.services.duplicates import find_possible_duplicates
from app.services.health import annotate_health
from app.services.fleet import (
    apply_conf,
    apply_results,
    device_for_row,
    find_row_by_any_identifier,
    friendly_model,
    info_fields,
    protocol_summary,
    refresh_status,
    state_for,
)

router = APIRouter(prefix="/api")

BULK_CONCURRENCY = 6


SOURCES = {"mdns", "network_scan", "manual", "cached"}


def _group_ids_for(db, body: AddDeviceRequest) -> list:
    """Group ids for a new device: explicit ids and/or a group name (created when new).
    No group at all is perfectly valid - an Apple TV does not have to be in any group."""
    ids = [g for g in body.group_ids if db.get_group(g) is not None]
    if body.group and body.group.strip():
        try:
            ids.append(db.ensure_group(body.group)["id"])
        except GroupError as exc:
            raise group_api_error(exc) from exc
    return list(dict.fromkeys(ids))


def _finish_new_device(db, row: Dict[str, Any], body: AddDeviceRequest, location_text: str) -> Dict[str, Any]:
    """0.10.0 extras for a freshly added device: hierarchical location, tags, serial/MAC, audit entry."""
    fields: Dict[str, Any] = {"verification": "VERIFIED"}
    loc = body.location_id or (db.fleet.ensure_location_path(location_text) if location_text else None)
    if loc:
        fields["location_id"] = loc
    if body.serial:
        fields["serial"] = body.serial.strip()
    if body.mac:
        fields["mac"] = body.mac.strip()
    row = db.update_device(row["id"], **fields) or row
    if loc:
        db.fleet.assign_location([row["id"]], loc)
    if body.tag_ids:
        db.fleet.tag_devices(body.tag_ids, [row["id"]])
    db.fleet.audit("device_added", row, {"provider": row["provider"], "via": row.get("discovery_method")})
    return db.get_device(row["id"]) or row


def _duplicate_check(db, body: AddDeviceRequest, ip: str, name: str, provider: str):
    """POSSIBLE EXISTING DEVICE: same IP / MAC / serial / name as a fleet device with a DIFFERENT identity.
    Returns (existing_row_to_merge_into | None, ApiError | None). Nothing is ever merged without the operator."""
    dups = find_possible_duplicates(db, ip=ip, name=name, mac=body.mac, serial=body.serial, provider=provider)
    if not dups or body.duplicate_resolution == "keep_separate":
        return None, None
    if body.duplicate_resolution == "merge":
        target = next((d for d in dups if d["id"] == body.merge_into), None) if body.merge_into else dups[0]
        if target is None:
            return None, ApiError(422, "BAD_REQUEST", "CHOOSE WHICH DEVICE TO MERGE INTO")
        return db.get_device(target["id"]), None
    return None, ApiError(409, "POSSIBLE_DUPLICATE", "POSSIBLE EXISTING DEVICE", {"matches": dups, "choices": ["merge", "keep_separate", "cancel"]})


def _merge_into(db, existing: Dict[str, Any], desc_ip: str, new_identifier: str, info: Dict[str, Any]) -> Dict[str, Any]:
    """MERGE (explicit): the existing record IS this device. An UNVERIFIED (imported) record adopts the real
    identifier; a verified one keeps its identifier (and so its pairing) and only learns the new address."""
    fields: Dict[str, Any] = {"ip": desc_ip, "last_discovery_at": now_iso(), **info}
    if existing["verification"] == "UNVERIFIED" and str(existing["identifier"]).startswith("IMPORT-") \
            and db.get_by_identifier(new_identifier) is None:
        fields.update(identifier=new_identifier, verification="VERIFIED")
    row = db.update_device(existing["id"], **fields) or existing
    db.fleet.audit("devices_merged", row, {"identifier_adopted": "identifier" in fields})
    return row


async def add_one(request: Request, body: AddDeviceRequest) -> Tuple[Dict[str, Any], None] | Tuple[None, ApiError]:
    """Add ONE chosen Apple TV. Returns (device_row, None) or (None, ApiError)."""
    db = db_of(request)
    try:
        ip = network.parse_single(body.ip)
    except network.TargetError as exc:
        return None, ApiError(422, "BAD_REQUEST", str(exc).upper())
    if ":" in ip:
        return None, ApiError(422, "IPV6_UNSUPPORTED",
                              "IPV6 ADDRESSES CANNOT BE CONTROLLED (PYATV IS IPV4-ONLY) - USE THE IPV4 ADDRESS")
    if body.provider == ANDROID_TV:
        return await _add_android(request, body, ip)
    # 0.10.1: the SAME identification engine as the network scanner and TEST IP decides what is at this address.
    try:
        rec = await discovery_of(request).engine().identify_device(ip, trace=False, ping_always=False)
    except Exception as exc:  # noqa: BLE001
        return None, api_error_from(exc, "probe")
    if rec.final_classification == GOOGLE and body.provider is None:
        return await _add_android(request, body, ip, quiet=True, rec=rec)
    if rec.final_classification != APPLE or rec.desc is None:
        why = {"final_result": rec.final_classification, "reason": rec.reason_not_shown, "why": rec.why}
        msg = "APPLE TV OFFLINE" if body.provider else "DEVICE OFFLINE"
        return None, ApiError(502, "OFFLINE", msg, extra=why)
    desc = rec.desc
    if body.identifier and body.identifier.upper() not in {i.upper() for i in desc["all_identifiers"]}:
        return None, ApiError(409, "IDENTIFIER_MISMATCH", "THE DEVICE AT THAT IP IS NOT THE ONE SELECTED")
    if find_row_by_any_identifier(db, desc["all_identifiers"]):
        return None, ApiError(409, "ALREADY_IN_FLEET", "ALREADY IN FLEET")
    fields = info_fields(desc)
    room = (body.room_name or desc["name"] or ip).strip()
    existing, derr = _duplicate_check(db, body, desc["address"], room, "APPLE_TV")
    if derr:
        return None, derr
    if existing is not None:
        return _merge_into(db, existing, desc["address"], desc["identifier"],
                           {k: v for k, v in fields.items() if k in ("model", "tvos_version", "build", "atv_name")}), None
    try:
        group_ids = _group_ids_for(db, body)
    except ApiError as exc:
        return None, exc
    sources = sorted({x for x in body.sources if x in SOURCES}) or ["manual"]
    location = db.ensure_in_list("locations", body.location) if body.location.strip() else ""
    paired = fields.get("companion_paired")
    row = db.add_device(
        identifier=desc["identifier"], room_name=room, ip=desc["address"], atv_name=desc["name"],
        model=friendly_model(desc.get("model")) or desc.get("raw_model"),
        tvos_version=desc.get("version"), build=desc.get("build"), group_ids=group_ids,
        deck=body.deck.strip(), notes=body.notes.strip(), location=location,
        companion_paired=paired, protocols=protocol_summary(desc),
        services=desc.get("service_cache"), discovery_method=desc.get("method"),
        discovery_sources=sources,
        net_state=state_for(True, paired, None),
    )
    row = apply_conf(db, row, desc, desc.get("method"))
    row = _finish_new_device(db, row, body, body.location.strip())
    console.add(f"Added to fleet via {desc.get('method')}", "ok", room)
    return row, None


async def _add_android(request: Request, body: AddDeviceRequest, ip: str, quiet: bool = False, rec: Any = None
                       ) -> Tuple[Dict[str, Any], None] | Tuple[None, ApiError]:
    """Add ONE Google TV / Android TV: positively identified (TLS identity) before it is accepted."""
    db = db_of(request)
    try:
        if rec is None:
            rec = await discovery_of(request).engine().identify_device(ip, trace=False, ping_always=False)
    except Exception as exc:  # noqa: BLE001
        return None, api_error_from(exc, "probe")
    cand = rec.cand if rec.final_classification == GOOGLE else None
    if cand is None:
        return None, ApiError(502, "OFFLINE", "DEVICE OFFLINE",
                              extra={"final_result": rec.final_classification, "reason": rec.reason_not_shown, "why": rec.why})
    prov = manager_of(request).android
    if body.identifier and cand["identifier"] and body.identifier.upper() != cand["identifier"]:
        return None, ApiError(409, "IDENTIFIER_MISMATCH", "THE DEVICE AT THAT IP IS NOT THE ONE SELECTED")
    if find_row_by_any_identifier(db, cand["all_identifiers"]):
        return None, ApiError(409, "ALREADY_IN_FLEET", "ALREADY IN FLEET")
    # 0.10.2: no MAC-style identity before pairing -> a clearly marked placeholder, settled when the device is paired
    # a pairing done BEFORE the fleet record existed is kept by address: adopt its identity and credential reference,
    # so the new record is paired from the start (and never gets a placeholder identity next to a saved credential)
    hit = prov.resolve_credentials(ip, cand["identifier"])
    cred_ref = hit[0] if hit else None
    if not cand["identifier"] and cred_ref:
        cand = dict(cand, identifier=prov.store.entry(cred_ref).get("identifier") or None)
    pending = not cand["identifier"]
    if pending:
        at_ip = db.get_by_ip(ip)
        if at_ip is not None and (at_ip.get("provider") or "") == ANDROID_TV:
            return None, ApiError(409, "ALREADY_IN_FLEET", "ALREADY IN FLEET")
    room = (body.room_name or cand["name"] or ip).strip()
    existing, derr = _duplicate_check(db, body, ip, room, ANDROID_TV)
    if derr:
        return None, derr
    if existing is not None:
        return _merge_into(db, existing, ip, cand["identifier"] or existing["identifier"], {"atv_name": cand["name"]}), None
    try:
        group_ids = _group_ids_for(db, body)
    except ApiError as exc:
        return None, exc
    sources = sorted({x for x in body.sources if x in SOURCES}) or ["manual"]
    location = db.ensure_in_list("locations", body.location) if body.location.strip() else ""
    pst = prov.pairing_state(ip, cand["identifier"], cred_ref)
    paired = bool(pst["paired"])
    row = db.add_device(
        identifier=cand["identifier"] or android_provider.pending_identifier(ip), room_name=room, ip=ip, atv_name=cand["name"], group_ids=group_ids,
        deck=body.deck.strip(), notes=body.notes.strip(), location=location, companion_paired=paired,
        protocols=cand["protocols"], discovery_method=cand["method"], discovery_sources=sources,
        net_state="paired" if paired else "identified", provider=ANDROID_TV,
        provider_data={"api_port": 6466, "pair_port": 6467, **({"credential_ref": cred_ref} if cred_ref else {})})
    row = db.update_device(row["id"], status="online", last_seen=now_iso())
    row = _finish_new_device(db, row, body, body.location.strip())
    console.add("Added to fleet (Google TV / Android TV)", "ok", room)
    return row, None


@router.get("/devices")
async def list_devices(request: Request, include_retired: bool = False):
    """Fleet list with the calculated health. Replaced / retired devices are hidden unless asked for."""
    db = db_of(request)
    rows = [r for r in db.list_devices() if include_retired or r["lifecycle"] == "ACTIVE"]
    rows = await asyncio.to_thread(annotate_health, db, rows)
    return {"devices": rows, "retired": sum(1 for r in db.list_devices() if r["lifecycle"] != "ACTIVE")}


@router.post("/devices")
async def add_device(body: AddDeviceRequest, request: Request):
    """Add ONE chosen Apple TV to the fleet (nothing is ever added automatically)."""
    row, err = await add_one(request, body)
    if err:
        raise err
    return {"device": row}


@router.post("/devices/bulk")
async def add_devices_bulk(body: BulkAddRequest, request: Request):
    """ADD SELECTED: add several chosen Apple TVs; every item reports its own result."""
    sem = asyncio.Semaphore(BULK_CONCURRENCY)

    async def one(item: AddDeviceRequest) -> Dict[str, Any]:
        async with sem:
            row, err = await add_one(request, item)
        if err:
            return {"ip": item.ip, "ok": False, "code": err.code, "message": err.message, **err.extra}
        return {"ip": item.ip, "ok": True, "code": "OK", "message": "ADDED", "device": row}

    results = await asyncio.gather(*(one(i) for i in body.items))
    return {"results": results, "added": sum(1 for r in results if r["ok"]),
            "failed": sum(1 for r in results if not r["ok"])}


@router.patch("/devices/{device_id}")
async def edit_device(device_id: int, body: UpdateDeviceRequest, request: Request):
    db = db_of(request)
    row, _ = device_or_404(request, device_id)
    fields = {}
    changes: Dict[str, Any] = {}
    if body.room_name is not None:
        fields["room_name"] = body.room_name.strip()
        if fields["room_name"] != row["room_name"]:
            changes["renamed"] = {"from": row["room_name"], "to": fields["room_name"]}
    if body.group_ids is not None:
        before = set(row["group_ids"])
        db.set_device_groups(device_id, [g for g in body.group_ids if db.get_group(g) is not None])
        if set(body.group_ids) != before:
            changes["groups_changed"] = True
    if body.location is not None:
        text = db.ensure_in_list("locations", body.location) if body.location.strip() else ""
        fields["location"] = text
        # a free-text location (older screens, API users) becomes / selects a node in the hierarchy
        fields["location_id"] = db.fleet.ensure_location_path(text) if text else None
    if "location_id" in body.model_fields_set and body.location is None:
        if body.location_id and db.fleet.get_location(body.location_id) is None:
            raise ApiError(404, "NOT_FOUND", "LOCATION NOT FOUND")
        fields["location_id"] = body.location_id or None
        if not body.location_id:
            fields["location"] = ""
    if body.deck is not None:
        fields["deck"] = body.deck.strip()
    if body.notes is not None:
        fields["notes"] = body.notes.strip()
    for name in ("serial", "mac", "hostname", "install_date"):
        v = getattr(body, name)
        if v is not None:
            fields[name] = v.strip() or None
    row = db.update_device(device_id, **fields)
    if "location_id" in fields:   # keep the legacy text equal to the full path
        db.fleet.assign_location([device_id], fields["location_id"])
        row = db.get_device(device_id)
        changes["location"] = row["location_path"]
    if body.tag_ids is not None:
        db.fleet.set_device_tags(device_id, body.tag_ids)
        row = db.get_device(device_id)
        changes["tags_changed"] = True
    if changes:
        db.fleet.audit("device_renamed" if "renamed" in changes and len(changes) == 1 else "device_changed", row, changes)
    if body.room_name is not None:  # keep the live device label in step
        device_for_row(manager_of(request), row)
    return {"device": row}


class ForgetPairingBody(BaseModel):
    confirm: bool = False


@router.post("/devices/{device_id}/forget-pairing")
async def forget_pairing(device_id: int, body: ForgetPairingBody, request: Request):
    """FORGET PAIRING: delete the stored credential so the device must be paired again. Needs explicit confirmation."""
    if not body.confirm:
        raise ApiError(422, "CONFIRM_REQUIRED", "CONFIRM TO FORGET THIS PAIRING")
    db, manager = db_of(request), manager_of(request)
    row, device = device_or_404(request, device_id)
    if row["provider"] == ANDROID_TV:
        data = dict(row.get("provider_data") or {})
        ref = data.get("credential_ref")
        live = manager.android.device_by_id(device_id)
        if live is not None:
            await live.close()
        manager.android.store.forget(row.get("identifier"), ref=ref)
        data.pop("credential_ref", None)
        db.update_device(device_id, provider_data=data, companion_paired=False)
    else:
        await manager.forget(row["identifier"], delete_credentials=False)        # closes the live session
        await manager.forget_companion_pairing(row["identifier"])
        db.update_device(device_id, companion_paired=False)
    db.fleet.audit("pairing_forgotten", row, {"provider": row["provider"]})
    console.add("Pairing forgotten - the device must be paired again", "warn", row["room_name"])
    return {"ok": True, "message": "PAIRING FORGOTTEN", "device_id": device_id}


@router.delete("/devices/{device_id}")
async def remove_device(device_id: int, request: Request):
    row, device = device_or_404(request, device_id)
    # Apple credentials stay in pyatv's storage and Android pairing identities stay on disk, so
    # re-adding the same device does not need pairing again.
    await manager_of(request).forget(row["identifier"], delete_credentials=False)
    db_of(request).delete_device(device_id)
    db_of(request).fleet.audit("device_removed", device_id=device_id, device_name=row["room_name"],
                               detail={"provider": row["provider"]})
    console.add("Removed from fleet", "info", row["room_name"])
    return {"removed": True}


@router.post("/devices/refresh")
async def refresh_all(request: Request):
    """REFRESH NOW: targeted scan of every fleet IP, TCP check of saved ports, multicast rescue."""
    rows = await refresh_status(manager_of(request), db_of(request), rescue=True)
    return {"devices": rows}


@router.post("/devices/{device_id}/refresh")
async def refresh_one(device_id: int, request: Request):
    """Connect, read details + feature report, and try to read the current app."""
    db, manager = db_of(request), manager_of(request)
    row, device = device_or_404(request, device_id)
    if row["simulated"]:   # demo mode: nothing to read from a simulated device
        return {"device": row, "result": {"ok": True, "code": "OK", "message": "SIMULATED", "data": {}},
                "snapshot": None}
    info = await manager.command(device, "info")
    apply_results(db, [info])
    snapshot = None
    if info.ok:
        snapshot = info.data["snapshot"]
        fields = info_fields(snapshot["device"])
        fields["protocols"] = protocol_summary({"services": snapshot["protocols"]})
        cur = await manager.command(device, "current_app")
        # Companion cannot report the foreground app (pyatv: Metadata.app is MRP-only)
        app = cur.data.get("app") if cur.ok else None
        fields["current_app"] = app["name"] if app else None
        db.update_device(device_id, **fields)
    return {
        "device": db.get_device(device_id),
        "result": info.to_dict() | {"data": {}},
        "snapshot": snapshot,
    }
