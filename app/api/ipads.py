"""iPad version dashboard API (0.34.0).

    GET    /api/ipads                   every iPad with its iPadOS version and up-to-date verdict
    POST   /api/ipads                   {ip, name?}            add an iPad
    PUT    /api/ipads/{id}              {name}                 rename
    DELETE /api/ipads/{id}                                     remove
    POST   /api/ipads/check             {ids?, concurrency?}   read versions (background)
    GET    /api/ipads/check                                    the running/last check's progress
    POST   /api/ipads/check/cancel
    POST   /api/ipads/{id}/pair                                start pairing (trust/PIN)
    GET    /api/ipads/pair/{session}                           pairing progress
    POST   /api/ipads/pair/{session}/pin   {pin}
    POST   /api/ipads/pair/{session}/cancel
    GET    /api/ipads/schedule
    PUT    /api/ipads/schedule          {enabled?, time?, concurrency?}
"""
from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.api.deps import ApiError, db_of
from app.services import atv_bridge, ipads, roles

router = APIRouter(prefix="/api/ipads")


def _need(action: str) -> None:
    if roles.ENFORCED and not roles.allowed(roles.CURRENT_ROLE, action):
        raise ApiError(403, "FORBIDDEN", "THIS ROLE CANNOT DO THAT")


class AddBody(BaseModel):
    ip: str
    name: str = ""


class RenameBody(BaseModel):
    name: str


class CheckBody(BaseModel):
    ids: Optional[List[int]] = None
    concurrency: int = 4


class PinBody(BaseModel):
    pin: str


class ScheduleBody(BaseModel):
    enabled: Optional[bool] = None
    time: Optional[str] = None
    concurrency: Optional[int] = None


@router.get("")
async def list_all(request: Request):
    _need("ipads.view")
    ok, why = atv_bridge.available()
    return {**ipads.list_ipads(db_of(request)), "helper": {"available": ok, "reason": why}}


@router.post("")
async def add(request: Request, body: AddBody):
    _need("ipads.manage")
    try:
        return {"ipad": ipads.add_ipad(db_of(request), body.ip, body.name)}
    except ValueError as exc:
        raise ApiError(400, "BAD_REQUEST", str(exc))


@router.put("/{ipad_id:int}")
async def rename(request: Request, ipad_id: int, body: RenameBody):
    _need("ipads.manage")
    if not ipads.get(db_of(request), ipad_id):
        raise ApiError(404, "NOT_FOUND", "NO SUCH IPAD")
    ipads.rename_ipad(db_of(request), ipad_id, body.name)
    return {"ok": True}


@router.delete("/{ipad_id:int}")
async def remove(request: Request, ipad_id: int):
    _need("ipads.manage")
    ipads.remove_ipad(db_of(request), ipad_id)
    return {"ok": True}


@router.post("/check")
async def check(request: Request, body: CheckBody):
    _need("ipads.manage")
    return ipads.start_check(db_of(request), body.ids, body.concurrency)


@router.get("/check")
async def check_state(request: Request):
    _need("ipads.view")
    return ipads.check_status()


@router.post("/check/cancel")
async def check_cancel(request: Request):
    _need("ipads.manage")
    ipads.cancel_check()
    return {"ok": True}


@router.post("/{ipad_id:int}/pair")
async def pair(request: Request, ipad_id: int):
    _need("ipads.manage")
    ipad = ipads.get(db_of(request), ipad_id)
    if not ipad:
        raise ApiError(404, "NOT_FOUND", "NO SUCH IPAD")
    ok, why = atv_bridge.available()
    if not ok:
        raise ApiError(409, "HELPER_MISSING", why)
    try:
        return ipads.start_pairing(db_of(request), ipad).public()
    except ValueError as exc:
        raise ApiError(400, "BAD_REQUEST", str(exc))


@router.get("/pair/{session}")
async def pair_state(request: Request, session: str):
    _need("ipads.view")
    s = ipads.pairing_session(session)
    if not s:
        raise ApiError(404, "NOT_FOUND", "NO SUCH PAIRING SESSION")
    return s.public()


@router.post("/pair/{session}/pin")
async def pair_pin(request: Request, session: str, body: PinBody):
    _need("ipads.manage")
    s = ipads.pairing_session(session)
    if not s:
        raise ApiError(404, "NOT_FOUND", "NO SUCH PAIRING SESSION")
    try:
        s.send_pin(body.pin)
    except ValueError as exc:
        raise ApiError(400, "BAD_REQUEST", str(exc))
    return s.public()


@router.post("/pair/{session}/cancel")
async def pair_cancel(request: Request, session: str):
    _need("ipads.manage")
    s = ipads.pairing_session(session)
    if s:
        s.cancel()
    return {"ok": True}


@router.get("/schedule")
async def schedule_get(request: Request):
    _need("ipads.view")
    return ipads.get_schedule(db_of(request))


@router.put("/schedule")
async def schedule_put(request: Request, body: ScheduleBody):
    _need("ipads.manage")
    return ipads.set_schedule(db_of(request), body.model_dump(exclude_none=True))
