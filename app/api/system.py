from __future__ import annotations

import platform

from fastapi import APIRouter, Request

from app import config
from app.api.deps import ApiError, db_of, manager_of
from app.database.db import SCHEMA_VERSION
from app.models.schemas import SettingsRequest, SetupRequest
from app.providers.android import available as android_available
from app.services.apple_tv import pkg_version
from app.services.events import console

router = APIRouter(prefix="/api")


def brand_payload(request: Request, settings: dict | None = None) -> dict:
    s = settings or db_of(request).get_settings()
    return {
        "product_name": config.PRODUCT_NAME,
        "site_name": s["site_name"],
        "system_name": s["system_name"],
        "has_logo": bool(s["logo_file"]),
        "logo_version": s["logo_file"] or None,
    }


@router.get("/health")
async def health():
    return {"ok": True, "app": config.PRODUCT_SLUG, "version": config.PROJECT_VERSION}


@router.post("/app/quit")
async def app_quit():
    """0.17.1: lets a NEWER copy of the program, started on this computer, close an older one that is still running
    (e.g. left behind by an interrupted update) so it can take over. Local only: the engine listens on 127.0.0.1
    and every POST needs the app's request header."""
    import os
    import threading
    console.add("Closing: a newer copy of the program asked to take over.", "info")
    threading.Timer(0.5, lambda: os._exit(0)).start()
    return {"ok": True, "closing": True, "version": config.PROJECT_VERSION}


@router.get("/status")
async def status(request: Request):
    db = db_of(request)
    rows = db.list_devices()
    settings = db.get_settings()
    installed, pinned = pkg_version("pyatv"), config.pinned_pyatv_version()
    groups = db.list_groups()
    return {
        "app_version": config.PROJECT_VERSION,
        "pyatv_version": installed,
        "pyatv_pinned": pinned,
        "pyatv_pin_ok": installed is not None and installed == pinned,
        "androidtv_version": pkg_version("androidtvremote2"),
        "androidtv_available": android_available(),
        "python_version": platform.python_version(),
        "by_platform": {p: {"total": sum(1 for r in rows if r["provider"] == p),
                            "online": sum(1 for r in rows if r["provider"] == p and r["status"] == "online"),
                            "paired": sum(1 for r in rows if r["provider"] == p and r["paired"])}
                        for p in ("APPLE_TV", "ANDROID_TV")},
        "devices": len(rows),
        "online": sum(1 for r in rows if r["status"] == "online"),
        "offline": sum(1 for r in rows if r["status"] == "offline"),
        "unknown": sum(1 for r in rows if r["status"] not in ("online", "offline")),
        "groups": [{"id": g["id"], "name": g["name"], "count": g["member_count"]} for g in groups],
        "setup_complete": settings["setup_complete"] == "true",
        "brand": brand_payload(request, settings),
        "system": "ok",
        "dev_mode": config.DEV_MODE,
        "demo_mode": config.DEMO_MODE,
        "schema_version": SCHEMA_VERSION,
        "unread_notifications": db.fleet.list_notifications(unread_only=True, limit=1)["unread"],
    }


def _settings_payload(request: Request) -> dict:
    s = db_of(request).get_settings()
    return {
        "auto_open_browser": s["auto_open_browser"] == "true",
        "refresh_interval": int(s["refresh_interval"]),
        "scan_concurrency": int(s["scan_concurrency"]),
        "connection_idle_seconds": int(s["connection_idle_seconds"]),
        "google_live_status": s.get("google_live_status", "true") == "true",
        "scan_timeout_ms": int(s["scan_timeout_ms"]),
        "background_discovery": s["background_discovery"] == "true",
        "theme": s.get("theme") or "system",
    }


@router.get("/settings")
async def get_settings(request: Request):
    storage = config.STORAGE_FILE
    return {
        **_settings_payload(request),
        "info": {
            "product_name": config.PRODUCT_NAME,
            "app_version": config.PROJECT_VERSION,
            "python_version": platform.python_version(),
            "pyatv_version": pkg_version("pyatv"),
            "pyatv_pinned": config.pinned_pyatv_version(),
            "androidtv_version": pkg_version("androidtvremote2"),
            "androidtv_available": android_available(),
            "android_credential_path": str(config.ANDROID_CREDENTIALS_DIR),
            "android_credential_exists": config.ANDROID_CREDENTIALS_DIR.exists(),
            "database_path": str(config.DB_FILE),
            "credential_storage_path": str(storage),
            # existence only - the content is never read or exposed
            "credential_storage_exists": storage.exists(),
            "log_directory": str(config.LOG_DIR),
            "server_address": f"http://{config.HOST}:{config.PORT}",
            "bind_host": config.HOST,
            "lan_exposed": config.HOST not in ("127.0.0.1", "localhost", "::1"),
            "os": platform.platform(),
            "packaged": config.FROZEN,
        },
    }


@router.put("/settings")
async def put_settings(body: SettingsRequest, request: Request):
    db = db_of(request)
    if body.auto_open_browser is not None:
        db.set_setting("auto_open_browser", "true" if body.auto_open_browser else "false")
    if body.refresh_interval is not None:
        if 0 < body.refresh_interval < 10:
            raise ApiError(422, "BAD_REQUEST", "REFRESH INTERVAL MUST BE 0 (OFF) OR AT LEAST 10 SECONDS")
        db.set_setting("refresh_interval", str(body.refresh_interval))
    if body.scan_concurrency is not None:
        db.set_setting("scan_concurrency", str(body.scan_concurrency))
    if body.scan_timeout_ms is not None:
        db.set_setting("scan_timeout_ms", str(body.scan_timeout_ms))
    if body.theme is not None:
        db.set_setting("theme", body.theme)
    if body.background_discovery is not None:
        db.set_setting("background_discovery", "true" if body.background_discovery else "false")
    if body.connection_idle_seconds is not None:
        db.set_setting("connection_idle_seconds", str(body.connection_idle_seconds))
        manager_of(request).idle_seconds = body.connection_idle_seconds   # takes effect immediately
    if body.google_live_status is not None:
        db.set_setting("google_live_status", "true" if body.google_live_status else "false")
        manager_of(request).google_keep_live = body.google_live_status   # idle sessions close again when off
    db.fleet.audit("configuration_changed", detail={k: v for k, v in body.model_dump().items() if v is not None})
    return _settings_payload(request)


@router.post("/setup")
async def set_setup(body: SetupRequest, request: Request):
    """Mark the first-run wizard finished (or re-open it)."""
    db = db_of(request)
    if body.site_name is not None:
        db.set_setting("site_name", " ".join(body.site_name.split()))
    db.set_setting("setup_complete", "true" if body.complete else "false")
    return {"setup_complete": body.complete, "brand": brand_payload(request)}


@router.get("/console")
async def get_console(after: int = 0):
    return {"lines": console.since(after)}
