"""Backup & recovery, support bundle, database health and demo mode (0.10.0)."""
from __future__ import annotations

import base64
from typing import List, Optional

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from app import config
from app.api.deps import ApiError, db_of
from app.services import backup as backup_svc, demo as demo_svc, supportbundle

router = APIRouter(prefix="/api")


def _leave_recovery(request: Request) -> None:
    """A restore / recovery succeeded: if the database was 'attention' only now finish the start-up work."""
    if getattr(request.app.state, "recovery", None):
        request.app.state.recovery = None
        from app.main import finish_startup
        finish_startup(request.app)


# --------------------------------------------------------------- database health
@router.get("/database/health")
async def database_health(request: Request):
    db = db_of(request)
    return {"health": db.check_health(), "recovery_mode": bool(getattr(request.app.state, "recovery", None)),
            "recovery": getattr(request.app.state, "recovery", None)}


# --------------------------------------------------------------- snapshots
class SnapshotBody(BaseModel):
    note: str = Field(default="", max_length=200)


class NameBody(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    confirm: bool = False


@router.get("/snapshots")
async def snapshots(request: Request):
    return {"snapshots": request.app.state.snapshots.list()}


@router.post("/snapshots")
async def create_snapshot(body: SnapshotBody, request: Request):
    snap = request.app.state.snapshots.create("manual", body.note)
    db_of(request).fleet.audit("backup_created", detail={"kind": "snapshot", "name": snap["name"]})
    return {"snapshot": snap, "snapshots": request.app.state.snapshots.list()}


@router.post("/snapshots/restore")
async def restore_snapshot(body: NameBody, request: Request):
    if not body.confirm:
        raise ApiError(422, "CONFIRM_REQUIRED", "CONFIRM THE RESTORE")
    path = request.app.state.snapshots.path_for(body.name)
    if path is None:
        raise ApiError(404, "NOT_FOUND", "SNAPSHOT NOT FOUND")
    res = await backup_svc.restore_database(request.app, path, kind="restore", note=f"snapshot {body.name}")
    _leave_recovery(request)
    return res


@router.delete("/snapshots/{name}")
async def delete_snapshot(name: str, request: Request):
    if not request.app.state.snapshots.delete(name):
        raise ApiError(404, "NOT_FOUND", "SNAPSHOT NOT FOUND")
    return {"snapshots": request.app.state.snapshots.list()}


# --------------------------------------------------------------- backup packages
class BackupBody(BaseModel):
    include_credentials: bool = False
    note: str = Field(default="", max_length=200)


class RestoreBackupBody(BaseModel):
    name: Optional[str] = None            # a package already stored in the backups folder
    data_base64: Optional[str] = Field(default=None, max_length=900_000_000)   # or an uploaded package
    restore_credentials: bool = False
    validate_only: bool = False
    confirm: bool = False


@router.get("/backups")
async def backups(request: Request):
    return {"backups": backup_svc.list_backups(db_of(request)), "machine_id": backup_svc.machine_id()}


@router.post("/backups")
async def create_backup(body: BackupBody, request: Request):
    db = db_of(request)
    try:
        res = backup_svc.create_backup(db, body.include_credentials, body.note)
    except Exception as exc:  # noqa: BLE001
        raise ApiError(500, "BACKUP_FAILED", f"BACKUP FAILED: {type(exc).__name__}") from exc
    db.fleet.audit("backup_created", detail={"kind": "package", "name": res["name"],
                                             "includes_credentials": body.include_credentials})
    db.fleet.notify(f"backup:{res['name']}", "BACKUP_COMPLETED", "Backup completed", res["name"], "info")
    return {**res, "backups": backup_svc.list_backups(db)}


@router.get("/backups/{name}/download")
async def download_backup(name: str, request: Request):
    p = backup_svc.backup_path(db_of(request), name)
    if p is None:
        raise ApiError(404, "NOT_FOUND", "BACKUP NOT FOUND")
    return FileResponse(p, media_type="application/zip", filename=p.name)


@router.post("/backups/inspect")
async def inspect_backup(body: RestoreBackupBody, request: Request):
    path, cleanup = _package(request, body)
    try:
        return backup_svc.inspect_package(path)
    finally:
        cleanup()


@router.post("/backups/restore")
async def restore_backup(body: RestoreBackupBody, request: Request):
    if not body.confirm and not body.validate_only:
        raise ApiError(422, "CONFIRM_REQUIRED", "CONFIRM THE RESTORE")
    path, cleanup = _package(request, body)
    try:
        if body.validate_only:
            return backup_svc.inspect_package(path)
        res = await backup_svc.restore_backup(request.app, path, body.restore_credentials)
        _leave_recovery(request)
        return res
    finally:
        cleanup()


def _package(request: Request, body: RestoreBackupBody):
    """-> (path, cleanup). Either a stored package (by name) or an uploaded one (base64)."""
    db = db_of(request)
    if body.name:
        p = backup_svc.backup_path(db, body.name)
        if p is None:
            raise ApiError(404, "NOT_FOUND", "BACKUP NOT FOUND")
        return p, lambda: None
    if body.data_base64:
        try:
            raw = base64.b64decode(body.data_base64, validate=True)
        except Exception:  # noqa: BLE001
            raise ApiError(422, "BAD_REQUEST", "THE UPLOADED FILE COULD NOT BE READ") from None
        tmp = db.path.parent / ".upload.linesdevbackup"
        tmp.write_bytes(raw)
        return tmp, lambda: tmp.unlink(missing_ok=True)
    raise ApiError(422, "BAD_REQUEST", "CHOOSE A BACKUP PACKAGE")


# --------------------------------------------------------------- support bundle
class BundleBody(BaseModel):
    categories: Optional[List[str]] = None


@router.get("/support-bundle/preview")
async def bundle_preview(request: Request):
    return supportbundle.preview(request.app)


@router.post("/support-bundle")
async def bundle_build(body: BundleBody, request: Request):
    try:
        res = supportbundle.build(request.app, body.categories)
    except ValueError as exc:
        raise ApiError(422, "BAD_REQUEST", str(exc).upper()) from exc
    except RuntimeError as exc:
        raise ApiError(500, "REDACTION_FAILED", str(exc)) from exc
    db_of(request).fleet.audit("support_bundle_created", detail={"categories": res["manifest"]["categories"]})
    return Response(res["data"], media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{res["filename"]}"'})


@router.post("/support-bundle/manifest")
async def bundle_manifest(body: BundleBody, request: Request):
    """Inspect the manifest of the bundle that WOULD be generated, without downloading it."""
    try:
        res = supportbundle.build(request.app, body.categories)
    except (ValueError, RuntimeError) as exc:
        raise ApiError(422, "BAD_REQUEST", str(exc).upper()) from exc
    return {"manifest": res["manifest"], "size": len(res["data"])}


# --------------------------------------------------------------- database recovery
class RecoveryBody(BaseModel):
    action: str = Field(pattern="^(quarantine_and_new)$")
    confirm: bool = False


@router.post("/database/recover")
async def database_recover(body: RecoveryBody, request: Request):
    """EXPLICIT operator action only - never automatic. Moves the damaged file aside (it is kept) and starts an
    empty database; the operator can still restore a snapshot or backup afterwards."""
    if not body.confirm:
        raise ApiError(422, "CONFIRM_REQUIRED", "CONFIRM - THE DAMAGED DATABASE WILL BE KEPT BESIDE THE NEW ONE")
    import shutil
    from datetime import datetime, timezone
    db = db_of(request)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    kept = db.path.with_name(f"{db.path.name}.damaged-{stamp}")
    with db._lock:
        for suf in ("-wal", "-shm"):
            from pathlib import Path
            Path(str(db.path) + suf).unlink(missing_ok=True)
        if db.path.exists():
            shutil.move(str(db.path), str(kept))
    db.init()
    _leave_recovery(request)
    db.fleet.audit("database_quarantined", detail={"kept_as": kept.name})
    return {"recovered": True, "damaged_copy": kept.name}


# --------------------------------------------------------------- demo mode
class DemoBody(BaseModel):
    count: int = Field(default=30, ge=1, le=1000)
    mix: Optional[dict] = None


@router.get("/demo/status")
async def demo_status(request: Request):
    return {"demo": config.DEMO_MODE, "simulated_devices": sum(1 for d in db_of(request).list_devices() if d["simulated"])}


@router.post("/demo/populate")
async def demo_populate(body: DemoBody, request: Request):
    try:
        return demo_svc.populate(db_of(request), body.count, body.mix)
    except demo_svc.DemoRefused as exc:
        raise ApiError(403, "DEMO_MODE_OFF", str(exc)) from exc


@router.post("/demo/clear")
async def demo_clear(request: Request):
    try:
        return {"removed": demo_svc.clear(db_of(request))}
    except demo_svc.DemoRefused as exc:
        raise ApiError(403, "DEMO_MODE_OFF", str(exc)) from exc
