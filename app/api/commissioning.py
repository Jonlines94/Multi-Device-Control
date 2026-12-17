"""Commissioning sessions, the commissioning report and Replace Device (0.10.0)."""
from __future__ import annotations

import asyncio
from typing import List, Optional

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from app.api.deps import ApiError, db_of
from app.services import replacement
from app.services.commissioning import (ACTIVE_TESTS, AUTOMATIC, LABELS, OVERRIDABLE, REQUIRED, STAGES, CommissioningService)

router = APIRouter(prefix="/api")
RUN_CONCURRENCY = 4
REPORT_CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'"


def _svc(request: Request) -> CommissioningService:
    return request.app.state.commissioning


def _session_or_404(request: Request, sid: int):
    s = _svc(request).get(sid)
    if s is None:
        raise ApiError(404, "NOT_FOUND", "COMMISSIONING SESSION NOT FOUND")
    return s


class SessionBody(BaseModel):
    name: str = Field(default="", max_length=80)
    device_ids: List[int] = Field(min_length=1, max_length=500)


class RunBody(BaseModel):
    stages: Optional[List[str]] = None
    app: Optional[str] = Field(default=None, max_length=300)


class OverrideBody(BaseModel):
    stage: str
    note: str = Field(min_length=3, max_length=200)


class NotesBody(BaseModel):
    notes: str = Field(default="", max_length=1000)


class AddBody(BaseModel):
    device_ids: List[int] = Field(min_length=1, max_length=500)


@router.get("/commissioning/meta")
async def meta():
    return {"stages": [{"id": s, "label": LABELS[s], "required": s in REQUIRED, "automatic": s in AUTOMATIC,
                        "active_test": s in ACTIVE_TESTS, "overridable": s in OVERRIDABLE} for s in STAGES]}


@router.get("/commissioning/sessions")
async def sessions(request: Request):
    return {"sessions": db_of(request).fleet.list_sessions()}


@router.post("/commissioning/sessions")
async def create_session(body: SessionBody, request: Request):
    db = db_of(request)
    known = {d["id"] for d in db.list_devices() if d["lifecycle"] == "ACTIVE"}
    ids = [i for i in dict.fromkeys(body.device_ids) if i in known]
    if not ids:
        raise ApiError(422, "NO_TARGETS", "NONE OF THE SELECTED DEVICES CAN BE COMMISSIONED")
    return {"session": _svc(request).create(body.name, ids)}


@router.get("/commissioning/sessions/{sid}")
async def get_session(sid: int, request: Request):
    return {"session": _session_or_404(request, sid)}


@router.delete("/commissioning/sessions/{sid}")
async def delete_session(sid: int, request: Request):
    _session_or_404(request, sid)
    db_of(request).fleet.delete_session(sid)
    return {"deleted": True}


@router.post("/commissioning/sessions/{sid}/devices")
async def add_session_devices(sid: int, body: AddBody, request: Request):
    _session_or_404(request, sid)
    db_of(request).fleet.add_session_devices(sid, body.device_ids)
    s = _svc(request)
    # newly added devices start with DISCOVER/SELECT_NEW recorded
    cur = db_of(request).fleet.get_session(sid)
    from app.services.commissioning import _r, blank, overall
    for d in cur["devices"]:
        if not d["stages"]:
            st = blank()
            st["DISCOVER"] = _r("PASS", "Found by discovery")
            st["SELECT_NEW"] = _r("PASS", "Selected for commissioning")
            db_of(request).fleet.save_session_device(sid, d["device_id"], st, overall(st)["overall"])
    return {"session": s.get(sid)}


@router.post("/commissioning/sessions/{sid}/devices/{device_id}/run")
async def run_device(sid: int, device_id: int, body: RunBody, request: Request):
    _session_or_404(request, sid)
    try:
        return await _svc(request).run(sid, device_id, body.stages, body.app)
    except KeyError:
        raise ApiError(404, "NOT_FOUND", "DEVICE IS NOT IN THIS SESSION") from None


@router.post("/commissioning/sessions/{sid}/run")
async def run_session(sid: int, body: RunBody, request: Request):
    """Run the automatic checks and tests for every device in the session (a few at a time). One device failing
    never stops the others."""
    s = _session_or_404(request, sid)
    sem = asyncio.Semaphore(RUN_CONCURRENCY)

    async def one(did: int):
        async with sem:
            try:
                r = await _svc(request).run(sid, did, body.stages, body.app)
                return {"device_id": did, "overall": r["overall"]}
            except Exception:  # noqa: BLE001
                return {"device_id": did, "overall": "NOT_READY", "error": True}
    results = await asyncio.gather(*(one(d["device_id"]) for d in s["devices"]))
    return {"results": results, "session": _svc(request).get(sid)}


@router.post("/commissioning/sessions/{sid}/devices/{device_id}/confirm")
async def confirm_stage(sid: int, device_id: int, body: OverrideBody, request: Request):
    _session_or_404(request, sid)
    try:
        return _svc(request).override(sid, device_id, body.stage, body.note)
    except ValueError as exc:
        raise ApiError(422, "BAD_REQUEST", str(exc)) from exc
    except KeyError:
        raise ApiError(404, "NOT_FOUND", "DEVICE IS NOT IN THIS SESSION") from None


@router.put("/commissioning/sessions/{sid}/devices/{device_id}/notes")
async def set_notes(sid: int, device_id: int, body: NotesBody, request: Request):
    _session_or_404(request, sid)
    try:
        _svc(request).set_notes(sid, device_id, body.notes)
    except KeyError:
        raise ApiError(404, "NOT_FOUND", "DEVICE IS NOT IN THIS SESSION") from None
    return {"saved": True}


@router.post("/commissioning/sessions/{sid}/devices/{device_id}/complete")
async def complete_device(sid: int, device_id: int, request: Request):
    """COMPLETE COMMISSIONING. Never automatic, and refused while a required stage has not passed."""
    _session_or_404(request, sid)
    try:
        return _svc(request).complete(sid, device_id)
    except PermissionError as exc:
        raise ApiError(409, "REQUIRED_STAGES_NOT_PASSED", "REQUIRED STAGES HAVE NOT PASSED",
                       {"blockers": exc.args[0]}) from None
    except KeyError:
        raise ApiError(404, "NOT_FOUND", "DEVICE IS NOT IN THIS SESSION") from None


@router.get("/commissioning/sessions/{sid}/devices/{device_id}/report", response_class=HTMLResponse)
async def report(sid: int, device_id: int, request: Request, download: bool = False):
    _session_or_404(request, sid)
    try:
        html = _svc(request).report_html(sid, device_id)
    except KeyError:
        raise ApiError(404, "NOT_FOUND", "DEVICE IS NOT IN THIS SESSION") from None
    headers = {"Content-Security-Policy": REPORT_CSP}
    if download:
        headers["Content-Disposition"] = f'attachment; filename="commissioning-report-{device_id}.html"'
    return HTMLResponse(html, headers=headers)


# --------------------------------------------------------------- replace device
class ReplaceBody(BaseModel):
    old_id: int
    new_id: int
    confirm: bool = False


@router.post("/replace/preview")
async def replace_preview(body: ReplaceBody, request: Request):
    return replacement.preview(db_of(request), body.old_id, body.new_id)


@router.post("/replace")
async def replace_apply(body: ReplaceBody, request: Request):
    if not body.confirm:
        raise ApiError(422, "CONFIRM_REQUIRED", "REVIEW THE TRANSFER PREVIEW AND CONFIRM")
    return await replacement.apply(request.app, body.old_id, body.new_id)
