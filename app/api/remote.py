"""FAST remote-control path and per-device connection control.

POST /api/remote/{id}/{key} is the button-press hot path. It goes
    API -> the device's live pyatv session -> pyatv remote_control.<key>()
with NO database read (the device object is already in memory), NO database write, no
discovery, no metadata or app queries. If there is no live session (first press, idle
timeout, dropped connection) the session is re-established first - using the saved
configuration, not discovery - and the response says so (`connection: "new"`).
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Request

from app import config
from app.api.deps import ApiError, db_of, device_or_404, manager_of
from app.models.schemas import RemoteKeyRequest
from app.services.connection import ConnState
from app.services.dispatcher import REMOTE_KEYS
from app.services.errors import translate_error
from app.services.events import console
from app.services.fleet import apply_results, device_for_row

router = APIRouter(prefix="/api")

# Failures worth recording on the fleet record (a plain failed key press is not).
RECORD_CODES = {"OFFLINE", "NOT_PAIRED", "AUTH_FAILED", "CREDENTIAL_MISSING", "CREDENTIAL_INVALID", "AUTH_CONNECTION_FAILED", "REMOTE_TIMEOUT"}


def _resolve(request: Request, device_id: int):
    """In-memory device if known, else one database lookup (first press only)."""
    manager = manager_of(request)
    dev = manager.device_by_id(device_id)
    if dev is not None:
        return dev
    return device_or_404(request, device_id)[1]


@router.post("/remote/{device_id}/{key}")
async def press(device_id: int, key: str, request: Request, body: Optional[RemoteKeyRequest] = None):
    t0 = time.monotonic()
    key = key.strip().lower()
    if key not in REMOTE_KEYS:
        raise ApiError(422, "BAD_REQUEST", "UNKNOWN REMOTE KEY")
    manager = manager_of(request)
    dev = _resolve(request, device_id)
    lookup_ms = (time.monotonic() - t0) * 1000
    action = body.action if body else None
    # shielded: if the browser drops the request mid-press, the press still completes cleanly
    task = asyncio.ensure_future(manager.dispatcher.dispatch_one(
        dev, key, {"action": action, "_timing": True}, fast=True))
    res = await asyncio.shield(task)
    if not res.ok and res.code in RECORD_CODES:
        apply_results(db_of(request), [res])
    timing: Dict[str, Any] = dict(res.data.get("timing") or {})
    timing["lookup"] = round(lookup_ms)
    timing["total"] = round((time.monotonic() - t0) * 1000)
    return {
        "ok": res.ok, "code": res.code, "message": res.message, "key": key,
        "action": action or "single_tap", "device_id": device_id,
        "connection": getattr(dev.state, "value", dev.state),
        "latency_ms": timing.get("command"),
        "timing": timing,
    }


# ------------------------------------------------------------------ connections ---- #
@router.get("/connections")
async def connections(request: Request, ids: str = ""):
    """Lifecycle state of several devices at once (the remote's CONNECTED indicator)."""
    manager = manager_of(request)
    out: Dict[str, Any] = {}
    for raw in [p for p in ids.split(",") if p.strip()][:200]:
        try:
            i = int(raw)
        except ValueError:
            continue
        dev = manager.device_by_id(i)
        out[str(i)] = manager.connection_view(dev) if dev else {
            "state": ConnState.DISCONNECTED.value, "device_id": i}
    return {"connections": out, "dev_mode": config.DEV_MODE}


@router.get("/devices/{device_id}/connection")
async def connection(device_id: int, request: Request):
    _, dev = device_or_404(request, device_id)
    return {"connection": manager_of(request).connection_view(dev)}


@router.post("/devices/{device_id}/connection/{action}")
async def connection_action(device_id: int, action: str, request: Request):
    """CONNECT / DISCONNECT / RECONNECT for one device (the page open and troubleshooting)."""
    if action not in ("connect", "disconnect", "reconnect"):
        raise ApiError(404, "NOT_FOUND", "UNKNOWN CONNECTION ACTION")
    row, dev = device_or_404(request, device_id)
    manager = manager_of(request)
    t0 = time.monotonic()
    try:
        if action == "disconnect":
            async with dev._lock:
                await dev.close()
            console.add("Disconnected (requested)", "info", row["room_name"])
        else:
            await asyncio.wait_for(dev.ensure_connected(force=(action == "reconnect")),
                                   manager.dispatcher.timeout)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        code, message = translate_error(exc, action)
        if code in RECORD_CODES:
            db_of(request).update_device(device_id, status="offline" if code == "OFFLINE" else "online")
        return {"ok": False, "code": code, "message": message,
                "connection": manager.connection_view(dev)}
    return {"ok": True, "code": "OK", "message": getattr(dev.state, "value", dev.state),
            "elapsed_ms": round((time.monotonic() - t0) * 1000),
            "connection": manager.connection_view(dev)}
