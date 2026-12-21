"""Google TV screen view API (0.27.0) - ADB wireless debugging, opt-in per TV.

    GET    /api/google-adb/status          adb on this computer? (path, version, how it installs)
    POST   /api/google-adb/install         install Google's Platform-Tools (winget on Windows, Homebrew on Mac)
    GET    /api/google-adb/devices         every Google TV: READY / NOT_PAIRED / NOT_CONNECTED
    POST   /api/google-adb/{id}/pair       {pair_port, code, wifi_ip?, connect_port?}: pair, connect, switch to port 5555
    POST   /api/google-adb/{id}/connect    connect again (5555 over the cable, else find the wireless-debugging port)
    POST   /api/google-adb/{id}/test       one still from the TV (proves the whole route)
    POST   /api/google-adb/{id}/live-test  every way of starting the live picture, with a copyable report
    DELETE /api/google-adb/{id}/pair       forget this TV's screen-view pairing
"""
from __future__ import annotations

import asyncio
import base64
from typing import Optional

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.api.deps import ApiError, db_of
from app.services import google_adb as ga
from app.services import roles
from app.services import screen_source as ss

router = APIRouter(prefix="/api/google-adb")


def _need(action: str) -> None:
    if roles.ENFORCED and not roles.allowed(roles.CURRENT_ROLE, action):
        raise ApiError(403, "FORBIDDEN", "THIS ROLE CANNOT DO THAT")


def _device(request: Request, device_id: int):
    d = db_of(request).get_device(device_id)
    if d is None:
        raise ApiError(404, "NOT_FOUND", "DEVICE NOT FOUND")
    if d.get("provider") != "ANDROID_TV":
        raise ApiError(409, "NOT_GOOGLE", "THIS IS NOT A GOOGLE TV")
    return d


class PairBody(BaseModel):
    pair_port: int
    code: str
    wifi_ip: Optional[str] = None
    connect_port: Optional[int] = None


@router.get("/status")
async def status(request: Request):
    _need("screenwall.view")
    return await asyncio.to_thread(ga.adb_status)


@router.post("/install")
async def install(request: Request):
    _need("screenwall.edit")
    res = await asyncio.to_thread(ga.install_adb)
    if not res["ok"]:
        raise ApiError(409, "ADB_INSTALL", res["message"])
    return {**res, **(await asyncio.to_thread(ga.adb_status))}


@router.get("/devices")
async def devices(request: Request):
    _need("screenwall.view")
    have = bool(ga.find_adb())
    out = []
    for d in db_of(request).list_devices():
        if d.get("provider") != "ANDROID_TV" or (d.get("lifecycle") or "ACTIVE") != "ACTIVE":
            continue
        p = ga.device_pairing(int(d["id"])) or {}
        ready, reason = ga.ready(d)
        state = "READY" if ready else ("NOT_PAIRED" if not p.get("paired_at") else "NOT_READY")
        out.append({"id": d["id"], "name": d.get("room_name"), "ip": d.get("ip"), "status": d.get("status"),
                    "location": d.get("location_path"), "state": state, "reason": reason,
                    "paired_at": p.get("paired_at"), "connected_at": p.get("connected_at"),
                    "fixed_port": bool(p.get("fixed_port")), "wifi_ip": p.get("wifi_ip")})
    out.sort(key=lambda x: (x["state"] == "READY", str(x["name"] or "").lower()))
    return {"adb": have, "devices": out,
            "counts": {k: sum(1 for x in out if x["state"] == k) for k in ("READY", "NOT_PAIRED", "NOT_READY")}}


@router.post("/{device_id}/pair")
async def pair(device_id: int, body: PairBody, request: Request):
    _need("screenwall.edit")
    d = _device(request, device_id)
    try:
        res = await asyncio.to_thread(ga.pair, d, body.pair_port, body.code, body.connect_port, body.wifi_ip)
    except ga.AdbError as exc:
        raise ApiError(409, "ADB", str(exc)) from None
    ss.manager.invalidate(device_id)
    return res


@router.post("/{device_id}/connect")
async def connect(device_id: int, request: Request):
    _need("screenwall.edit")
    d = _device(request, device_id)
    try:
        serial = await asyncio.to_thread(ga.connect, d)
    except ga.AdbError as exc:
        raise ApiError(409, "ADB", str(exc)) from None
    ss.manager.invalidate(device_id)
    return {"ok": True, "serial": serial, "fixed_port": serial.endswith(f":{ga.CLASSIC_PORT}")}


@router.post("/{device_id}/test")
async def test(device_id: int, request: Request):
    _need("screenwall.view")
    d = _device(request, device_id)
    try:
        jpg = await asyncio.to_thread(ga.snap, d, 640)
    except ga.AdbError as exc:
        raise ApiError(409, "ADB", str(exc)) from None
    mime = "image/jpeg" if jpg[:2] == b"\xff\xd8" else "image/png"
    return {"ok": True, "image": f"data:{mime};base64," + base64.b64encode(jpg).decode()}


@router.post("/{device_id}/live-test")
async def live_test(device_id: int, request: Request):
    """Try every way of starting the live picture on this TV and report what happened (copyable report)."""
    _need("screenwall.view")
    d = _device(request, device_id)
    try:
        return await asyncio.to_thread(ga.live_test, d)
    except ga.AdbError as exc:
        raise ApiError(409, "ADB", str(exc)) from None


@router.delete("/{device_id}/pair")
async def forget(device_id: int, request: Request):
    _need("screenwall.edit")
    _device(request, device_id)
    await asyncio.to_thread(ga.forget, device_id)
    ss.manager.invalidate(device_id)
    return {"removed": True}
