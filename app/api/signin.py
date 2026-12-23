"""Sign-in status API (0.28.0).

    GET  /api/signin/apps              apps that can be checked (the app library; `known` = has its own rules)
    GET  /api/signin/status            the last result for every TV and app checked
    POST /api/signin/check             {device_ids, app_ids, skip_busy?, concurrency?} -> a running check
    GET  /api/signin/jobs/{id}         a check's progress and results
    POST /api/signin/jobs/{id}/cancel
    GET  /api/signin/schedule          the automatic daily check
    PUT  /api/signin/schedule          {enabled, time "HH:MM", device_ids, app_ids, skip_busy, concurrency}
"""
from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.api.deps import ApiError, db_of, manager_of
from app.services import app_library, roles, screen_read, signin

router = APIRouter(prefix="/api/signin")


def _need(action: str) -> None:
    if roles.ENFORCED and not roles.allowed(roles.CURRENT_ROLE, action):
        raise ApiError(403, "FORBIDDEN", "THIS ROLE CANNOT DO THAT")


class CheckBody(BaseModel):
    device_ids: List[int]
    app_ids: List[str]
    skip_busy: bool = True
    concurrency: int = 4


class ScheduleBody(BaseModel):
    enabled: Optional[bool] = None
    time: Optional[str] = None
    device_ids: Optional[List[int]] = None
    app_ids: Optional[List[str]] = None
    skip_busy: Optional[bool] = None
    concurrency: Optional[int] = None


@router.get("/apps")
async def apps(request: Request):
    _need("screenwall.view")
    ok, why = screen_read.available()
    return {"reader": {"available": ok, "reason": why},
            "apps": [{"id": a["id"], "name": a["name"], "category": a["category"], "apple_id": a.get("apple_id"),
                      "android_id": a.get("android_id"), "known": a["id"] in signin.APP_RULES,
                      "activation_url": signin.APP_RULES.get(a["id"], {}).get("url")} for a in app_library.LIBRARY]}


@router.get("/status")
async def status(request: Request):
    _need("screenwall.view")
    return {"results": signin.status(db_of(request)), "states": list(signin.STATES)}


@router.post("/check")
async def check(body: CheckBody, request: Request):
    _need("screenwall.edit")
    if not body.device_ids or not body.app_ids:
        raise ApiError(422, "BAD_REQUEST", "CHOOSE AT LEAST ONE TV AND ONE APP")
    ok, why = screen_read.available()
    if not ok:
        raise ApiError(409, "NO_READER", why)
    job = await signin.run_check(db_of(request), manager_of(request), body.device_ids[:200], body.app_ids[:80],
                                 body.skip_busy, body.concurrency)
    return job.view()


@router.get("/jobs/{job_id}")
async def job(job_id: str, request: Request):
    _need("screenwall.view")
    j = signin.JOBS.get(job_id)
    if j is None:
        raise ApiError(404, "NOT_FOUND", "CHECK NOT FOUND")
    return j.view()


@router.post("/jobs/{job_id}/cancel")
async def cancel(job_id: str, request: Request):
    _need("screenwall.edit")
    j = signin.JOBS.get(job_id)
    if j is None:
        raise ApiError(404, "NOT_FOUND", "CHECK NOT FOUND")
    j.cancelled = True
    return j.view()


@router.get("/schedule")
async def get_schedule(request: Request):
    _need("screenwall.view")
    return signin.get_schedule(db_of(request))


@router.put("/schedule")
async def put_schedule(body: ScheduleBody, request: Request):
    _need("screenwall.edit")
    try:
        return signin.set_schedule(db_of(request), body.model_dump(exclude_none=True))
    except ValueError as exc:
        raise ApiError(422, "BAD_REQUEST", str(exc)) from None


class OpenBody(BaseModel):
    url: str


@router.post("/open")
async def open_page(body: OpenBody, request: Request):
    """Open an activation page in the computer's own browser. Only an address a check found (or an app's known
    activation address) is opened, always as https."""
    _need("screenwall.view")
    import webbrowser
    u = body.url.strip().lower().replace("https://", "").replace("http://", "")
    allowed = {(r.get("url") or "").lower() for r in signin.status(db_of(request))} | \
              {(r.get("url") or "").lower() for r in signin.APP_RULES.values()}
    allowed.discard("")
    if u not in allowed or len(u) > 200 or any(c in u for c in " \"'<>\\@"):
        raise ApiError(422, "BAD_REQUEST", "THAT ADDRESS WAS NOT FOUND BY A CHECK")
    webbrowser.open("https://" + u)
    return {"ok": True, "opened": "https://" + u}
