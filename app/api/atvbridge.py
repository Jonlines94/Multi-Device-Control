"""Apple TV Screen Bridge API (0.18.0): pairing for screen view and Apple's tvOS developer image folder.

    GET    /api/atv-bridge/status?device_id=N   helper present? image folder ok? this device paired?
    POST   /api/atv-bridge/ddi                  {path, import}: choose the tvOS_DDI folder (copied into the data folder)
    POST   /api/atv-bridge/{id}/pair            start pairing (open Remote App and Devices on the Apple TV first)
    GET    /api/atv-bridge/pair/{session}       pairing progress: SEARCHING / NEED_PIN / PAIRING / PAIRED / ERROR
    POST   /api/atv-bridge/pair/{session}/pin   {pin}
    DELETE /api/atv-bridge/pair/{session}       cancel
    DELETE /api/atv-bridge/{id}/pair            forget this device's screen-view pairing
    POST   /api/atv-bridge/wall                 live Screen Wall: {wall_live, max_live_tiles, tile_fps, request_small}
    POST   /api/atv-bridge/bench                decoding speed test on this computer + suggested live tiles
"""
from __future__ import annotations

import asyncio

from typing import Optional

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.api.deps import ApiError, db_of
from app.services import atv_bridge as ab
from app.services import roles
from app.services import screen_source as ss

router = APIRouter(prefix="/api/atv-bridge")


def _need(action: str) -> None:
    if roles.ENFORCED and not roles.allowed(roles.CURRENT_ROLE, action):
        raise ApiError(403, "FORBIDDEN", "THIS ROLE CANNOT DO THAT")


def _device(request: Request, device_id: int):
    d = db_of(request).get_device(device_id)
    if d is None:
        raise ApiError(404, "NOT_FOUND", "DEVICE NOT FOUND")
    return d


class DdiBody(BaseModel):
    path: str
    import_copy: bool = True


class PinBody(BaseModel):
    pin: str


class WallBody(BaseModel):
    wall_live: Optional[bool] = None
    max_live_tiles: Optional[int] = None
    tile_fps: Optional[float] = None
    request_small: Optional[bool] = None


@router.get("/status")
async def status(request: Request, device_id: int = 0):
    _need("screenwall.view")
    ok, why = ab.available()
    out = {"available": ok, "reason": why, "ddi": ab.current_ddi(), "candidates": ab.ddi_candidates(),
           "min_ddi_major": ab.MIN_DDI_MAJOR, "still_every_s": ab.SNAP_INTERVAL_S, "wall": ab.wall_settings(),
           "live_tiles": ab.live_tiles()}
    if device_id:
        d = _device(request, device_id)
        p = ab.device_pairing(device_id)
        out["device"] = {"id": device_id, "ip": d.get("ip"), "paired": bool(p) and not ab.pairing_replaced(device_id),
                         "pairing": p, "replaced": ab.pairing_replaced(device_id)}
    return out


@router.post("/ddi")
async def set_ddi(body: DdiBody):
    _need("screenwall.edit")
    try:
        info = await asyncio.to_thread(ab.set_ddi, body.path.strip().strip('"'), body.import_copy)
    except ab.BridgeError as exc:
        raise ApiError(422, "BAD_DDI", str(exc)) from None
    except OSError as exc:
        raise ApiError(500, "COPY_FAILED", f"THE FOLDER COULD NOT BE COPIED ({exc.__class__.__name__})") from None
    return {"ddi": info}


@router.post("/{device_id}/pair")
async def pair(device_id: int, request: Request):
    _need("screenwall.edit")
    d = _device(request, device_id)
    try:
        s = await asyncio.to_thread(ab.start_pairing, d)
    except ab.BridgeError as exc:
        raise ApiError(409, "BRIDGE", str(exc)) from None
    return s.public()


@router.delete("/{device_id}/pair")
async def forget(device_id: int, request: Request):
    _need("screenwall.edit")
    _device(request, device_id)
    gone = ab.forget_pairing(device_id)
    ss.manager.invalidate(device_id)
    return {"removed": gone}


def _session(session_id: str) -> ab.PairSession:
    s = ab.pairing_session(session_id)
    if s is None:
        raise ApiError(404, "NOT_FOUND", "PAIRING SESSION NOT FOUND")
    return s


@router.get("/pair/{session_id}")
async def pair_state(session_id: str):
    _need("screenwall.view")
    s = _session(session_id)
    if s.state == "PAIRED":
        ss.manager.invalidate(s.device_id)       # a running source restarts with the new pairing
    return s.public()


@router.post("/pair/{session_id}/pin")
async def pair_pin(session_id: str, body: PinBody):
    _need("screenwall.edit")
    s = _session(session_id)
    try:
        s.send_pin(body.pin)
    except ab.BridgeError as exc:
        raise ApiError(409, "BRIDGE", str(exc)) from None
    return s.public()


@router.delete("/pair/{session_id}")
async def pair_cancel(session_id: str):
    _need("screenwall.edit")
    s = _session(session_id)
    s.cancel()
    return s.public()


@router.post("/wall")
async def wall(body: WallBody):
    _need("screenwall.edit")
    if body.max_live_tiles is not None and not 0 <= body.max_live_tiles <= 40:
        raise ApiError(422, "BAD_REQUEST", "LIVE TILES MUST BE 0 TO 40")
    if body.tile_fps is not None and not 1 <= body.tile_fps <= 15:
        raise ApiError(422, "BAD_REQUEST", "TILE FRAME RATE MUST BE 1 TO 15")
    w = ab.set_wall_settings(**body.model_dump())
    return {"wall": w}


@router.post("/bench")
async def bench():
    _need("screenwall.view")
    try:
        return await asyncio.to_thread(ab.bench, ab.TILE_WIDTH, ab.wall_settings()["tile_fps"])
    except ab.BridgeError as exc:
        raise ApiError(409, "BRIDGE", str(exc)) from None
