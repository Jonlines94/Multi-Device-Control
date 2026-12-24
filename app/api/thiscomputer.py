"""This computer (0.31.0): start with the computer, and automatic nightly backups.

    GET/PUT /api/autostart            {enabled}
    GET/PUT /api/auto-backup          {enabled, time, folder, keep_days, pairings}
    POST    /api/auto-backup/run      make one now (same settings)
"""
from __future__ import annotations

import asyncio
from typing import Optional

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.api.deps import ApiError, db_of
from app.services import autobackup, autostart, roles

router = APIRouter(prefix="/api")


def _admin() -> None:
    if roles.ENFORCED and not roles.allowed(roles.CURRENT_ROLE, "backup.create"):
        raise ApiError(403, "FORBIDDEN", "THIS ROLE CANNOT DO THAT")


class AutostartBody(BaseModel):
    enabled: bool


class BackupBody(BaseModel):
    enabled: Optional[bool] = None
    time: Optional[str] = None
    folder: Optional[str] = None
    keep_days: Optional[int] = None
    pairings: Optional[bool] = None


@router.get("/autostart")
async def get_autostart():
    return autostart.status()


@router.put("/autostart")
async def put_autostart(body: AutostartBody):
    _admin()
    try:
        return autostart.set_enabled(body.enabled)
    except RuntimeError as exc:
        raise ApiError(409, "NOT_SUPPORTED", str(exc)) from None
    except OSError as exc:
        raise ApiError(500, "AUTOSTART_FAILED", f"COULD NOT CHANGE THE START-UP SETTING ({type(exc).__name__})") from None


@router.get("/auto-backup")
async def get_backup(request: Request):
    return autobackup.get(db_of(request))


@router.put("/auto-backup")
async def put_backup(body: BackupBody, request: Request):
    _admin()
    try:
        return await asyncio.to_thread(autobackup.update, db_of(request), body.model_dump(exclude_none=True))
    except ValueError as exc:
        raise ApiError(422, "BAD_REQUEST", str(exc)) from None


@router.post("/auto-backup/run")
async def run_backup(request: Request):
    _admin()
    try:
        return await asyncio.to_thread(autobackup.run_now, db_of(request), "backup made from Settings")
    except Exception as exc:  # noqa: BLE001
        raise ApiError(500, "BACKUP_FAILED", f"THE BACKUP COULD NOT BE MADE: {str(exc)[:160]}") from None
