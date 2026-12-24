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
    if body.max_live_tiles is not None and not 0 <= body.max_live_tiles <= ab.MAX_LIVE_TILES:
        raise ApiError(422, "BAD_REQUEST", f"LIVE TILES MUST BE 0 TO {ab.MAX_LIVE_TILES}")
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


@router.get("/load")
async def load(request: Request):
    """LOAD READOUT (0.23.0) for testing how many live tiles this computer carries: every live Apple TV tile's
    measured frame rate and decode time against the target, plus this computer's CPU / memory and the helpers'."""
    _need("screenwall.view")
    w = ab.wall_settings()
    db = db_of(request)
    tiles = []
    for did, src in ss.manager.sources().items():
        if not isinstance(src, ss.AppleLiveScreenSource):
            continue
        info = src.get_stream_info() or {}
        dec = info.get("decode") or {}
        row = db.get_device(did) or {}
        tiles.append({"device_id": did, "name": row.get("room_name") or str(did), "live": bool(info.get("live")),
                      "tile": bool(info.get("tile_live")), "fps": info.get("fps_measured"),
                      "decode_ms": dec.get("decode_ms"), "convert_ms": dec.get("convert_ms"),
                      "backlog_max": dec.get("backlog_max"), "errors": dec.get("errors"),
                      "decoder": info.get("decoder"), "gpu": info.get("gpu"), "state": info.get("state"),
                      # 0.32.0: what the Apple TV sends vs what is shown, and why a tile is slow (if it is)
                      "tv_fps": info.get("tv_fps"), "picture": info.get("picture"), "tv_size": info.get("tv_size"),
                      "backlog_s": dec.get("backlog_s"), "resets": dec.get("resets"), "dropped": dec.get("dropped")})
    live = [t for t in tiles if t["tile"] and t["fps"] is not None]
    moving = [t for t in live if t["picture"] != "still"]          # a still screen sends nothing: not slow
    fps = [t["fps"] for t in moving]
    target = float(w["tile_fps"])
    verdict = "IDLE"
    if moving:
        slow = sum(1 for t in moving if t["picture"] == "busy")
        verdict = "OK" if slow == 0 else ("STRUGGLING" if slow <= len(moving) // 3 else "OVERLOADED")
    elif live:
        verdict = "OK"
    comp = await asyncio.to_thread(ab.computer_load)
    if comp.get("cpu_percent") is not None and comp["cpu_percent"] >= 95 and verdict == "OK":
        verdict = "AT LIMIT"
    return {"wall": w, "max_allowed": ab.MAX_LIVE_TILES, "live_now": len(ab.live_tiles()), "target_fps": target,
            "average_fps": round(sum(fps) / len(fps), 1) if fps else None, "slowest_fps": min(fps) if fps else None,
            "verdict": verdict, "still_now": sum(1 for t in live if t["picture"] == "still"),
            "tiles": sorted(tiles, key=lambda t: (not t["tile"], t["name"])), "computer": comp}


@router.get("/devices")
async def devices(request: Request):
    """SCREEN VIEW OVERVIEW (0.26.0): every Apple TV with whether it can show its screen yet, and why not, so they can
    be paired one after another from one page instead of one by one in the Screen Capture Lab."""
    _need("screenwall.view")
    ok, why = ab.available()
    ddi = ab.current_ddi()
    out = []
    for d in db_of(request).list_devices():
        if (d.get("provider") or "APPLE_TV") != "APPLE_TV" or (d.get("lifecycle") or "ACTIVE") != "ACTIVE":
            continue
        p = ab.device_pairing(int(d["id"]))
        replaced = ab.pairing_replaced(int(d["id"]))
        ready, reason = ab.ready(d)
        state = "READY" if ready else ("PAIR_AGAIN" if replaced else ("NOT_PAIRED" if not p else "NOT_READY"))
        out.append({"id": d["id"], "name": d.get("room_name"), "ip": d.get("ip"), "status": d.get("status"),
                    "location": d.get("location_path"), "state": state, "reason": reason,
                    "paired_at": (p or {}).get("paired_at"), "on_wall_live": d["id"] in ab.live_tiles()})
    out.sort(key=lambda x: (x["state"] == "READY", str(x["name"] or "").lower()))
    return {"available": ok, "reason": why, "ddi": ddi, "devices": out,
            "counts": {k: sum(1 for x in out if x["state"] == k) for k in ("READY", "NOT_PAIRED", "PAIR_AGAIN", "NOT_READY")}}
