"""Installation branding (site name, logo) plus the configurable locations (groups have their own page and API).

The PRODUCT is generic; everything an installation customises is stored in the
database / data directory and shown without any source change.
"""
from __future__ import annotations

import base64
import binascii
import re

from fastapi import APIRouter, Request
from fastapi.responses import Response

from app import config
from app.api.deps import ApiError, db_of
from app.api.system import brand_payload
from app.models.schemas import BrandingRequest, LogoRequest

router = APIRouter(prefix="/api/branding")

MAX_LOGO_BYTES = 1_000_000
_DATA_URL = re.compile(r"^data:(image/[a-z0-9.+-]+);base64,([A-Za-z0-9+/=\s]+)$", re.I)
# content type -> (file extension, magic-byte check)
_TYPES = {
    "image/png": ("png", lambda b: b.startswith(b"\x89PNG\r\n\x1a\n")),
    "image/jpeg": ("jpg", lambda b: b.startswith(b"\xff\xd8\xff")),
    "image/svg+xml": ("svg", lambda b: b.lstrip()[:1] == b"<" and b"<svg" in b[:4096].lower()),
}
_MIME = {"png": "image/png", "jpg": "image/jpeg", "svg": "image/svg+xml"}


def _payload(request: Request) -> dict:
    db = db_of(request)
    return {**brand_payload(request), "locations": db.get_locations()}


def _clean_name(value: str) -> str:
    return " ".join(value.split())


@router.get("")
async def get_branding(request: Request):
    return _payload(request)


@router.put("")
async def put_branding(body: BrandingRequest, request: Request):
    db = db_of(request)
    if body.locations is not None:
        db.set_list("locations", body.locations)
    if body.site_name is not None:
        db.set_setting("site_name", _clean_name(body.site_name))
    if body.system_name is not None:
        db.set_setting("system_name", _clean_name(body.system_name))
    return _payload(request)


@router.post("/logo")
async def upload_logo(body: LogoRequest, request: Request):
    m = _DATA_URL.match(body.data_url.strip())
    if not m:
        raise ApiError(422, "BAD_REQUEST", "LOGO MUST BE A PNG, JPEG OR SVG IMAGE")
    mime = m.group(1).lower()
    if mime not in _TYPES:
        raise ApiError(422, "BAD_REQUEST", "LOGO MUST BE A PNG, JPEG OR SVG IMAGE")
    try:
        raw = base64.b64decode(m.group(2), validate=False)
    except (binascii.Error, ValueError):
        raise ApiError(422, "BAD_REQUEST", "LOGO FILE IS DAMAGED") from None
    if len(raw) > MAX_LOGO_BYTES:
        raise ApiError(413, "TOO_LARGE", "LOGO IS TOO LARGE (LIMIT 1 MB)")
    ext, looks_right = _TYPES[mime]
    if not looks_right(raw):
        raise ApiError(422, "BAD_REQUEST", "THE FILE IS NOT REALLY THAT KIND OF IMAGE")
    config.BRANDING_DIR.mkdir(parents=True, exist_ok=True)
    for old in config.BRANDING_DIR.glob("logo.*"):
        old.unlink(missing_ok=True)
    name = f"logo.{ext}"
    (config.BRANDING_DIR / name).write_bytes(raw)
    # the stored value doubles as a cache-buster in the browser
    db_of(request).set_setting("logo_file", f"{name}?v={len(raw)}-{abs(hash(raw)) % 100000}")
    return _payload(request)


@router.delete("/logo")
async def delete_logo(request: Request):
    for old in config.BRANDING_DIR.glob("logo.*"):
        old.unlink(missing_ok=True)
    db_of(request).set_setting("logo_file", "")
    return _payload(request)


@router.get("/logo")
async def get_logo(request: Request):
    stored = db_of(request).get_settings()["logo_file"].split("?")[0]
    path = config.BRANDING_DIR / stored if stored else None
    if not stored or not path or not path.is_file() or path.suffix.lstrip(".") not in _MIME:
        raise ApiError(404, "NOT_FOUND", "NO LOGO")
    return Response(
        path.read_bytes(),
        media_type=_MIME[path.suffix.lstrip(".")],
        headers={
            # an SVG opened directly must not be able to run anything
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
            "Cache-Control": "no-cache",
        },
    )
