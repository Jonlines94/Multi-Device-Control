"""SCREEN SOURCE mapping, frames and the Screen Capture Lab API.

    GET    /api/screen-sources                 all mappings + FFmpeg / Apple-native availability
    GET    /api/screen-sources/frames          one call: sequence / size / fps / state of every RUNNING source
    GET    /api/screen-sources/{id}            mapping of one device
    PUT    /api/screen-sources/{id}            set mapping (credentials go to the vault, never the database)
    DELETE /api/screen-sources/{id}            back to AUTO
    POST   /api/screen-sources/{id}/test       try the configured source: first frame, size, fps
    GET    /api/screen-sources/{id}/frame      newest frame (image/jpeg or image/png); 404 when there is none
    GET    /api/screen-sources/{id}/mjpeg      the frames as they arrive (multipart MJPEG) - the expanded live view
    POST   /api/screen-sources/{id}/expanded   expanded view opened / closed (EXPANDED quality while open)
    GET    /api/screen-lab/methods?device_id=  POST /api/screen-lab/run  POST /confirm  GET /frame/{id}  GET /report
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, Optional

from fastapi import APIRouter, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel

from app.api.deps import ApiError, db_of
from app.database import screen_source_store as store
from app.services import apple_capture, network_video as nv, roles
from app.services import screen_lab
from app.services import screen_source as ss

router = APIRouter(prefix="/api/screen-sources")
lab_router = APIRouter(prefix="/api/screen-lab")


def _need(action: str) -> None:
    if roles.ENFORCED and not roles.allowed(roles.CURRENT_ROLE, action):
        raise ApiError(403, "FORBIDDEN", "THIS ROLE CANNOT DO THAT")


def _vault(request: Request):
    prov = getattr(request.app.state, "provisioning", None)
    return getattr(prov, "vault", None)


def install_resolver(app) -> None:
    """Sources read credentials through this hook, inside their worker thread, only while they run."""
    def resolve(device_id: int):
        cfg = app.state.db.screen_sources.get(device_id)
        prov = getattr(app.state, "provisioning", None)
        vault = getattr(prov, "vault", None)
        if not cfg or not cfg.get("credential_ref") or vault is None or not vault.available:
            return None
        with vault.reveal(cfg["credential_ref"]) as cred:
            return cred.username, cred.password
    ss.set_credential_resolver(resolve)


class SourceBody(BaseModel):
    mode: str = "AUTO"
    source_type: Optional[str] = None
    address: Optional[str] = None
    username: Optional[str] = None
    password: Optional[str] = None
    clear_credentials: bool = False
    expected_label: str = ""
    fps: Optional[float] = None


class VisibleBody(BaseModel):
    visible: bool


def public(cfg: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not cfg:
        return {"mode": "AUTO", "source_type": None, "address": None, "has_credentials": False, "expected_label": "", "fps": 2.0}
    return {k: v for k, v in cfg.items() if k != "credential_ref"}


def _device(request: Request, device_id: int) -> Dict[str, Any]:
    d = db_of(request).get_device(device_id)
    if d is None:
        raise ApiError(404, "NOT_FOUND", "DEVICE NOT FOUND")
    db_of(request).screen_sources.attach([d])
    return d


def environment() -> Dict[str, Any]:
    ok, why = apple_capture.available()
    return {"ffmpeg": nv.ffmpeg_status(), "apple_native": {"available": ok, "note": why},
            "modes": list(store.MODES), "types": list(nv.SOURCE_TYPES), "ffmpeg_types": list(nv.FFMPEG_TYPES),
            "type_labels": nv.TYPE_LABELS, "interfaces": nv.local_interfaces()}


@router.get("")
async def list_sources(request: Request):
    _need("screenwall.view")
    return {"sources": {str(k): public(v) for k, v in db_of(request).screen_sources.all().items()}, **environment()}


@router.get("/frames")
async def frames_meta():
    _need("screenwall.view")
    return {"frames": ss.manager.meta(), "streams": ss.manager.summary()}


@router.get("/{device_id}")
async def get_source(device_id: int, request: Request):
    _need("screenwall.view")
    d = _device(request, device_id)
    return {"source": public(d["screen_config"]), "capabilities": ss.get_screen_capabilities(d), **environment()}


@router.put("/{device_id}")
async def put_source(device_id: int, body: SourceBody, request: Request):
    _need("screenwall.edit")
    _device(request, device_id)
    db = db_of(request)
    old = db.screen_sources.get(device_id)
    ref: Optional[str] = "keep"
    vault = _vault(request)
    key = store.vault_key(device_id)
    if body.mode not in store.NETWORK_MODES:
        ref = None
    elif body.clear_credentials:
        ref = None
    elif body.password:
        if vault is None or not vault.available:
            raise ApiError(409, "VAULT_UNAVAILABLE", "ENCRYPTED STORAGE IS NOT AVAILABLE ON THIS COMPUTER - THE PASSWORD WAS NOT SAVED")
        ref = key
    cfg = db.screen_sources.put(device_id, body.mode, body.source_type, body.address, body.expected_label, body.fps, ref)
    if ref == key and body.password:
        vault.save(key, body.username or "", body.password)
    elif ref is None and old and old.get("credential_ref") and vault is not None:
        vault.delete(old["credential_ref"])
    ss.manager.invalidate(device_id)
    return {"source": public(cfg)}


@router.delete("/{device_id}")
async def delete_source(device_id: int, request: Request):
    _need("screenwall.edit")
    db = db_of(request)
    old = db.screen_sources.get(device_id)
    removed = db.screen_sources.delete(device_id)
    vault = _vault(request)
    if old and old.get("credential_ref") and vault is not None:
        vault.delete(old["credential_ref"])
    ss.manager.invalidate(device_id)
    return {"removed": removed}


@router.post("/{device_id}/test")
async def test_source(device_id: int, request: Request):
    """Try the configured source for a few seconds: first frame time, resolution, measured fps. The picture is kept
    in memory so the page can show it; it is never written to disk."""
    _need("screenwall.control")
    d = _device(request, device_id)
    res = await asyncio.to_thread(screen_lab.lab.run, d, "network.configured")
    return {"result": res}


@router.get("/{device_id}/frame")
async def frame(device_id: int, request: Request, test: Optional[str] = None):
    _need("screenwall.view")
    f = ss.manager.frame(device_id)
    if f is None:
        raise ApiError(404, "NO_FRAME", "NO PICTURE")
    return Response(f.data, media_type=f.mime, headers={"X-Frame-Seq": str(f.seq), "X-Frame-Time": f"{f.ts:.3f}",
                                                        "X-Frame-Size": f"{f.width}x{f.height}"})


@router.get("/{device_id}/mjpeg")
async def mjpeg(device_id: int, request: Request):
    """Every new frame of a RUNNING source, pushed as multipart MJPEG (0.18.0, the Apple TV live view). Any window
    can show it in an <img>. Ends when the viewer goes away or the source stops; nothing is stored."""
    _need("screenwall.view")
    boundary = "atvfcframe"

    async def frames():
        last, idle = -1, 0.0
        while True:
            if await request.is_disconnected():
                return
            f = ss.manager.frame(device_id)
            if f is not None and f.seq != last:
                last, idle = f.seq, 0.0
                yield (f"--{boundary}\r\nContent-Type: {f.mime}\r\nContent-Length: {len(f.data)}\r\n\r\n"
                       ).encode() + f.data + b"\r\n"
            else:
                idle += 0.03
                if idle > 1.0 and not any(h.startswith("expanded:") for h in ss.manager.held_by(device_id)):
                    return                   # the expanded view closed (a closed connection is not always noticed)
            await asyncio.sleep(0.03)

    return StreamingResponse(frames(), media_type=f"multipart/x-mixed-replace; boundary={boundary}",
                             headers={"Cache-Control": "no-store"})


@router.post("/{device_id}/expanded")
async def expanded(device_id: int, body: VisibleBody, request: Request):
    _need("screenwall.control")
    d = _device(request, device_id)
    holder = f"expanded:{device_id}"
    if body.visible:
        info = await asyncio.to_thread(ss.manager.acquire, holder, d, ss.StreamQuality.EXPANDED)
        return {"preview": info}
    await asyncio.to_thread(ss.manager.release, holder, device_id)
    return {"preview": None}


# ------------------------------------------------------------------------------------- lab ------ #
class RunBody(BaseModel):
    device_id: int
    method: str
    adb_port: Optional[int] = None


class ConfirmBody(BaseModel):
    run_id: str
    passed: bool


@lab_router.get("/methods")
async def lab_methods(device_id: int, request: Request):
    _need("diagnostics.run")
    d = _device(request, device_id)
    return {"device": {"id": d["id"], "name": d["room_name"], "platform": d["platform"], "provider": d["provider"]},
            "methods": screen_lab.methods_for(d["provider"]), "runs": [r for r in screen_lab.lab.runs if r["device_id"] == device_id][-30:],
            **environment()}


@lab_router.post("/run")
async def lab_run(body: RunBody, request: Request):
    _need("diagnostics.run")
    d = _device(request, body.device_id)
    try:
        res = await asyncio.to_thread(screen_lab.lab.run, d, body.method, {"adb_port": body.adb_port})
    except KeyError:
        raise ApiError(404, "NOT_FOUND", "THAT METHOD DOES NOT APPLY TO THIS DEVICE") from None
    return {"result": res}


@lab_router.post("/confirm")
async def lab_confirm(body: ConfirmBody):
    _need("diagnostics.run")
    r = screen_lab.lab.confirm(body.run_id, body.passed)
    if r is None:
        raise ApiError(404, "NOT_FOUND", "RUN NOT FOUND")
    return {"result": r}


@lab_router.get("/frame/{frame_id}")
async def lab_frame(frame_id: str):
    _need("diagnostics.run")
    f = screen_lab.lab.frame(frame_id)
    if f is None:
        raise ApiError(404, "NOT_FOUND", "FRAME NOT FOUND")
    return Response(f.data, media_type=f.mime)


@lab_router.get("/report")
async def lab_report():
    _need("diagnostics.run")
    return screen_lab.lab.report()
