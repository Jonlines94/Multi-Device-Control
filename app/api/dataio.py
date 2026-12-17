"""CSV import / export (0.10.0)."""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.api.deps import ApiError, db_of
from app.services import csvio

router = APIRouter(prefix="/api")
IMPORT_SNAPSHOT_AT = 20


class ImportBody(BaseModel):
    csv: str = Field(min_length=1, max_length=csvio.MAX_BYTES)


@router.post("/import/preview")
async def import_preview(body: ImportBody, request: Request):
    try:
        return csvio.preview(db_of(request), body.csv)
    except csvio.ImportError_ as exc:
        raise ApiError(422, "BAD_REQUEST", str(exc)) from exc


@router.post("/import/commit")
async def import_commit(body: ImportBody, request: Request):
    try:
        pv = csvio.preview(db_of(request), body.csv)
        if pv["summary"]["OK"] >= IMPORT_SNAPSHOT_AT:
            request.app.state.snapshots.create("import", f"{pv['summary']['OK']} rows")
        return csvio.commit(db_of(request), body.csv)
    except csvio.ImportError_ as exc:
        raise ApiError(422, "BAD_REQUEST", str(exc)) from exc


@router.get("/export/devices.csv")
async def export_csv(request: Request):
    db = db_of(request)
    db.fleet.audit("export_created", detail={"kind": "devices.csv"})
    return Response(csvio.export(db), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="devices.csv"'})
