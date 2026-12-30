"""SCREEN WALL API: saved walls (1-25 screens, optionally one group's devices only), slot assignment, move / swap, and the honest per-device screen capability.

Assignments are stored in the database (app/database/wall_store.py). Live device state is NOT polled here: the
browser already receives it from the central fleet refresh, so a wall never adds polling loops. `/state` is the
same data hydrated on the server for API users and tests.
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional, Union

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.api.deps import ApiError, db_of
from app.database.fleet_store import StoreError
from app.database.wall_store import COLUMNS, ROWS, SLOTS
from app.services import roles
from app.services.health import annotate_health
from app.services.screen_source import QUALITY_PROFILES, get_screen_capabilities, manager as stream_manager

router = APIRouter(prefix="/api/screen-walls")


def _need(action: str) -> None:
    """Role foundation: documented in services/roles.py, refused only once ENFORCED is switched on."""
    if roles.ENFORCED and not roles.allowed(roles.CURRENT_ROLE, action):
        raise ApiError(403, "FORBIDDEN", "THIS ROLE CANNOT DO THAT")


class WallName(BaseModel):
    name: str


class WallCreate(BaseModel):
    name: str
    size: Optional[Union[int, str]] = None   # 0.21.0: how many screens (1-25); 0.27.12: "auto" (default) grows with its devices
    group_id: Optional[int] = None        # 0.21.0: a wall for one group
    fill: bool = False                    # put the group's devices on it straight away


class WallUpdate(BaseModel):
    """Every field is optional: send only what changes. group_id null = no group (send `clear_group`)."""
    name: Optional[str] = None
    size: Optional[Union[int, str]] = None
    group_id: Optional[int] = None
    clear_group: bool = False


class FillBody(BaseModel):
    replace: bool = False


class DuplicateBody(BaseModel):
    name: Optional[str] = None


class AssignBody(BaseModel):
    device_id: int
    display_options: Optional[Dict[str, Any]] = None


class SlotOptionsBody(BaseModel):
    """Rename a tile (its channel, say) or toggle what it shows, without moving the device.
    Send only what changes; a blank label clears the custom name."""
    label: Optional[str] = None
    show_location: Optional[bool] = None
    show_app: Optional[bool] = None


class MoveBody(BaseModel):
    to_position: int


class ViewBody(BaseModel):
    visible: bool


def tile_status(d: Dict[str, Any]) -> str:
    """The word the tile shows: ONLINE / OFFLINE / CONNECTING / WARNING / UNKNOWN."""
    st = (d.get("status") or "unknown").lower()
    hs = (d.get("health") or {}).get("state")
    if st == "online":
        return "WARNING" if hs in ("WARNING", "CRITICAL") else "ONLINE"
    if st in ("connecting", "reconnecting"):
        return "CONNECTING"
    if st == "offline":
        return "OFFLINE"
    return "UNKNOWN"


def device_tile(d: Dict[str, Any]) -> Dict[str, Any]:
    """Only what a tile may show. Never IP, MAC, serial, pairing or protocol details."""
    return {"id": d["id"], "name": d["room_name"], "location": d.get("location_path") or "",
            "provider": d["provider"], "platform": d["platform"], "status": tile_status(d),
            "current_app": d.get("current_app") or None, "lifecycle": d.get("lifecycle", "ACTIVE"),
            "group_ids": d.get("group_ids", []), "screen": get_screen_capabilities(d),
            "screen_source": (d.get("screen_config") or {}).get("mode", "AUTO")}


def hydrate(request: Request, wall: Dict[str, Any]) -> Dict[str, Any]:
    db = db_of(request)
    by_id = {r["id"]: r for r in annotate_health(db, db.screen_sources.attach(db.list_devices()))}
    slots: List[Dict[str, Any]] = []
    for s in wall["slot_list"]:
        row = by_id.get(s["device_id"]) if s["device_id"] is not None else None
        if row is not None and row.get("lifecycle", "ACTIVE") != "ACTIVE":
            slots.append({**s, "device": None, "removed": True, "removed_name": row["room_name"]})
        elif row is not None:
            slots.append({**s, "device": device_tile(row), "removed": False})
        else:
            slots.append({**s, "device": None, "removed": bool(s["removed_name"])})
    return {**{k: v for k, v in wall.items() if k != "slot_list"}, "slot_list": slots}


@router.get("")
async def list_walls(request: Request):
    _need("screenwall.view")
    return {"walls": db_of(request).walls.list_walls(), "columns": COLUMNS, "rows": ROWS, "slots": SLOTS}


@router.post("")
async def create_wall(body: WallCreate, request: Request):
    _need("screenwall.manage")
    return {"wall": db_of(request).walls.create_wall(body.name, body.size, body.group_id, body.fill)}


@router.get("/capabilities")
async def screen_capabilities(request: Request, device_id: Optional[int] = None):
    """What the wall may show: per device (honest) plus the stream budgets. No picture source exists today."""
    _need("screenwall.view")
    db = db_of(request)
    rows = [db.get_device(device_id)] if device_id is not None else db.list_devices()
    db.screen_sources.attach([r for r in rows if r])
    if device_id is not None and rows[0] is None:
        raise ApiError(404, "NOT_FOUND", "DEVICE NOT FOUND")
    return {"devices": {str(r["id"]): get_screen_capabilities(r) for r in rows if r},
            "quality_profiles": QUALITY_PROFILES, "streams": stream_manager.summary()}


@router.get("/{wall_id}")
async def get_wall(wall_id: int, request: Request):
    _need("screenwall.view")
    return {"wall": db_of(request).walls.get_wall(wall_id)}


@router.get("/{wall_id}/state")
async def wall_state(wall_id: int, request: Request):
    _need("screenwall.view")
    wall = db_of(request).walls.get_wall(wall_id)
    return {"wall": await asyncio.to_thread(hydrate, request, wall)}


@router.patch("/{wall_id}")
async def update_wall(wall_id: int, body: WallUpdate, request: Request):
    """Rename, change the number of screens, and / or set the wall's group - in one call."""
    _need("screenwall.manage")
    walls = db_of(request).walls
    wall = None
    if body.name is not None:
        wall = walls.rename_wall(wall_id, body.name)
    if body.size is not None or body.group_id is not None or body.clear_group:
        group = None if body.clear_group else (body.group_id if body.group_id is not None else "keep")
        wall = walls.set_layout(wall_id, body.size, group)
        await asyncio.to_thread(stream_manager.close_wall, wall_id)   # the wall's devices may have changed
    return {"wall": wall or walls.get_wall(wall_id)}


@router.post("/{wall_id}/fill")
async def fill_wall(wall_id: int, request: Request, body: FillBody = FillBody()):
    """Put the wall's group devices on it (empty slots first; `replace` starts from an empty wall)."""
    _need("screenwall.edit")
    out = db_of(request).walls.fill_from_group(wall_id, body.replace)
    return out


@router.post("/{wall_id}/default")
async def make_default(wall_id: int, request: Request):
    _need("screenwall.manage")
    return {"wall": db_of(request).walls.set_default(wall_id)}


@router.post("/{wall_id}/duplicate")
async def duplicate_wall(wall_id: int, request: Request, body: DuplicateBody = DuplicateBody()):
    _need("screenwall.manage")
    return {"wall": db_of(request).walls.duplicate_wall(wall_id, body.name)}


@router.delete("/{wall_id}")
async def delete_wall(wall_id: int, request: Request, confirm: bool = False):
    _need("screenwall.manage")
    await asyncio.to_thread(stream_manager.close_wall, wall_id)
    return db_of(request).walls.delete_wall(wall_id, confirm_default=confirm)


@router.put("/{wall_id}/slots/{position}")
async def assign_slot(wall_id: int, position: int, body: AssignBody, request: Request):
    _need("screenwall.edit")
    return {"wall": db_of(request).walls.assign(wall_id, position, body.device_id, body.display_options)}


@router.patch("/{wall_id}/slots/{position}")
async def set_slot_options(wall_id: int, position: int, body: SlotOptionsBody, request: Request):
    _need("screenwall.edit")
    return {"wall": db_of(request).walls.set_slot_options(
        wall_id, position, body.model_dump(exclude_unset=True))}


@router.delete("/{wall_id}/slots/{position}")
async def clear_slot(wall_id: int, position: int, request: Request):
    _need("screenwall.edit")
    return {"wall": db_of(request).walls.clear(wall_id, position)}


@router.post("/{wall_id}/slots/{position}/move")
async def move_slot(wall_id: int, position: int, body: MoveBody, request: Request):
    _need("screenwall.edit")
    return {"wall": db_of(request).walls.move(wall_id, position, body.to_position)}


@router.post("/{wall_id}/view")
async def wall_view(wall_id: int, body: ViewBody, request: Request):
    """The wall became visible / hidden. Starts the previews it needs (none exist today) or releases them all."""
    _need("screenwall.view")
    walls = db_of(request).walls
    if not body.visible:
        await asyncio.to_thread(stream_manager.close_wall, wall_id)
        return {"streams": stream_manager.summary()}
    db = db_of(request)
    # only what the wall SHOWS: its visible slots, and on a group wall only group members
    devices = [db.get_device(i) for i in walls.wall_device_ids(wall_id)]
    devices = db.screen_sources.attach([d for d in devices if d])
    started = await asyncio.to_thread(stream_manager.open_wall, wall_id, devices)
    return {"previews": started, "streams": stream_manager.summary()}
