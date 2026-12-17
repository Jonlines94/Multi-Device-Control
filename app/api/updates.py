"""In-app update endpoints (0.14.0). See app/services/updater.py."""
from __future__ import annotations

from fastapi import APIRouter, Request

from app.api.deps import ApiError
from app.services.updater import UpdateError, Updater

router = APIRouter(prefix="/api/update")


def _updater(request: Request) -> Updater:
    up = getattr(request.app.state, "updater", None)
    if up is None:
        up = request.app.state.updater = Updater()
    return up


@router.get("")
async def update_status(request: Request):
    return {"ok": True, **_updater(request).public()}


@router.post("/check")
async def update_check(request: Request):
    return {"ok": True, **(await _updater(request).check())}


@router.post("/install")
async def update_install(request: Request):
    try:
        return {"ok": True, **(await _updater(request).install())}
    except UpdateError as exc:
        raise ApiError(409, exc.code, exc.message) from exc
