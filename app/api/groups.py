"""GROUPS: fully user defined; a device can belong to any number of them.

A group is a name + description; membership is many-to-many (devices / groups / device_groups).
Deleting a group never touches the Apple TVs in it.
"""
from __future__ import annotations

from fastapi import APIRouter, Request

from app.api.deps import ApiError, db_of, group_api_error
from app.database.db import GroupError
from app.models.schemas import GroupCreateRequest, GroupDevicesRequest, GroupUpdateRequest
from app.services.events import console

router = APIRouter(prefix="/api/groups")


def _group_or_404(request: Request, group_id: int) -> dict:
    g = db_of(request).get_group(group_id)
    if g is None:
        raise ApiError(404, "NOT_FOUND", "GROUP NOT FOUND")
    return g


@router.get("")
async def list_groups(request: Request):
    return {"groups": db_of(request).list_groups()}


@router.post("")
async def create_group(body: GroupCreateRequest, request: Request):
    db = db_of(request)
    try:
        g = db.create_group(body.name, body.description)
    except GroupError as exc:
        raise group_api_error(exc) from exc
    if body.device_ids:
        db.add_to_group(g["id"], body.device_ids)
        g = db.get_group(g["id"])
    console.add(f"Group created: {g['name']}", "ok")
    return {"group": g}


@router.get("/{group_id}")
async def get_group(group_id: int, request: Request):
    return {"group": _group_or_404(request, group_id)}


@router.patch("/{group_id}")
async def update_group(group_id: int, body: GroupUpdateRequest, request: Request):
    _group_or_404(request, group_id)
    try:
        g = db_of(request).update_group(group_id, body.name, body.description)
    except GroupError as exc:
        raise group_api_error(exc) from exc
    return {"group": g}


@router.delete("/{group_id}")
async def delete_group(group_id: int, request: Request):
    """Deletes the GROUP only; its Apple TVs stay in the fleet (and in their other groups)."""
    g = _group_or_404(request, group_id)
    db_of(request).delete_group(group_id)
    console.add(f"Group deleted: {g['name']} ({g['member_count']} Apple TV(s) kept)", "info")
    return {"removed": True, "devices_affected": g["member_count"]}


@router.get("/{group_id}/devices")
async def group_devices(group_id: int, request: Request):
    db = db_of(request)
    g = _group_or_404(request, group_id)
    members = set(g["device_ids"])
    return {"group": g, "devices": [d for d in db.list_devices() if d["id"] in members]}


@router.post("/{group_id}/devices")
async def add_devices(group_id: int, body: GroupDevicesRequest, request: Request):
    _group_or_404(request, group_id)
    db = db_of(request)
    added = db.add_to_group(group_id, body.device_ids)
    return {"group": db.get_group(group_id), "added": added}


@router.post("/{group_id}/devices/remove")
async def remove_devices(group_id: int, body: GroupDevicesRequest, request: Request):
    _group_or_404(request, group_id)
    db = db_of(request)
    removed = db.remove_from_group(group_id, body.device_ids)
    return {"group": db.get_group(group_id), "removed": removed}
