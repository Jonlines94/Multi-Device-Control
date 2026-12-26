"""Streaming Device Fleet Controller - FastAPI application (local-only by default)."""
from __future__ import annotations

import asyncio
import logging
import mimetypes
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app import config
from app.api import (textinput, branding, commissioning as commissioning_api, control, dataio, diagnostics, discovery, finder, fleet,
                     fleetmgmt, groups, netflix, onboarding, appaccounts, provisioning, recovery as recovery_api, remote, screensources, screenwall, system, updates, atvbridge, applibrary, googleadb, signin as signin_api, setupguide, whatsnew, thiscomputer, ipads as ipads_api)
from app.api.deps import ApiError
from app.database.db import Database, now_iso
from app.logging_setup import setup_logging
from app.services.apple_tv import AppleTVManager
from app.services.discovery import DiscoveryManager
from app.database.fleet_store import StoreError
from app.services import backup as backup_svc, demo as demo_svc
from app.services.commissioning import CommissioningService
from app.services.fleet import install_hooks, refresh_status
from app.services.health import evaluate_notifications
from app.services.snapshots import SnapshotService
from app.provisioning.service import ProvisioningService
from app.services.onboarding import ScanJobs
from app.services.vault import SecretVault

# Windows registries sometimes map .js to text/plain, which browsers refuse for ES modules.
for _ext, _mime in ((".js", "text/javascript"), (".css", "text/css"), (".svg", "image/svg+xml")):
    mimetypes.add_type(_mime, _ext)

log = logging.getLogger("atvfc.main")

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}
MUTATING = {"POST", "PUT", "PATCH", "DELETE"}
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; "
       "form-action 'self'; frame-ancestors 'none'; frame-src http://127.0.0.1:*")   # 0.18.0: Screen Bridge viewer (fallback)


# URL prefixes that stay available while the database needs attention (recovery mode)
RECOVERY_ALLOWED = ("/api/health", "/api/app/quit", "/api/database", "/api/snapshots", "/api/backups", "/api/support-bundle",
                    "/api/system", "/api/update")


class TaskState:
    """Health of one background task. A failing task is logged (redacted), reported on /api/system/tasks, retried
    with exponential back-off (max 5 minutes) and never restarted in a tight loop."""
    MAX_BACKOFF = 300.0

    def __init__(self, name: str) -> None:
        self.name, self.failures, self.last_error, self.last_ok, self.retry_at = name, 0, None, None, 0.0

    def due(self, now: float) -> bool:
        return now >= self.retry_at

    def ok(self, now: float) -> None:
        self.failures, self.last_error, self.retry_at = 0, None, 0.0
        self.last_ok = now_iso()

    def failed(self, now: float, exc: BaseException) -> None:
        self.failures += 1
        self.last_error = type(exc).__name__
        self.retry_at = now + min(self.MAX_BACKOFF, 2.0 ** min(self.failures, 8))

    def public(self) -> dict:
        return {"state": "FAILING" if self.failures else "OK", "consecutive_failures": self.failures,
                "last_error": self.last_error, "last_ok": self.last_ok}


async def _background(app: FastAPI) -> None:
    """Fleet status refresher + idle-connection housekeeping. Each duty is supervised on its own: one failing
    duty never stops the others, and a persistently failing one backs off instead of spinning."""
    import time
    waited, pruned_at = 0.0, 0.0
    duties = {n: TaskState(n) for n in ("housekeeping", "discovery", "refresh", "notifications", "maintenance")}
    app.state.task_states = duties
    while True:
        await asyncio.sleep(2)
        waited += 2
        app.state.tasks = {n: t.public() for n, t in duties.items()}
        if getattr(app.state, "recovery", None) or getattr(app.state, "restoring", False):
            continue          # database needs attention / a restore is running: touch nothing
        now = time.monotonic()

        async def duty(name: str, fn) -> None:
            st = duties[name]
            if not st.due(now):
                return
            try:
                await fn()
                st.ok(now)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                st.failed(now, exc)
                log.exception("background duty %s failed (%d in a row)", name, st.failures)
                if st.failures == 3:
                    try:
                        app.state.db.fleet.notify(f"task:{name}", "BACKGROUND_TASK_FAILING",
                                                  f"Background task '{name}' keeps failing",
                                                  "See the local log. It is retried automatically.", "warn")
                    except Exception:  # noqa: BLE001
                        pass
        await duty("housekeeping", app.state.manager.housekeeping)
        if waited % 30 < 2:                                   # 0.28.0: the automatic sign-in check, once a day at its time
            try:
                from app.services import signin as _signin
                await _signin.schedule_tick(app.state.db, app.state.manager)
            except Exception:  # noqa: BLE001
                log.exception("scheduled sign-in check could not start")
            try:                                              # 0.31.0: the nightly backup (catches up after a restart)
                from app.services import autobackup as _ab
                await asyncio.to_thread(_ab.tick, app.state.db)
            except Exception:  # noqa: BLE001
                log.exception("automatic backup check failed")
            try:                                              # 0.34.0: the nightly iPad version check
                from app.services import ipads as _ipads
                await asyncio.to_thread(_ipads.schedule_tick, app.state.db)
            except Exception:  # noqa: BLE001
                log.exception("scheduled iPad version check could not start")
        await duty("discovery", lambda: app.state.discovery.background_tick(2))
        try:
            interval = int(app.state.db.get_settings().get("refresh_interval", "30"))
        except Exception:  # noqa: BLE001
            interval = 30
        if interval > 0 and waited >= interval:
            waited = 0.0

            async def refresh():
                await refresh_status(app.state.manager, app.state.db)
            await duty("refresh", refresh)
            await duty("notifications", lambda: asyncio.to_thread(evaluate_notifications, app.state.db, getattr(app.state, 'provisioning', None) and app.state.provisioning.readiness))
        if now - pruned_at > 3600:
            pruned_at = now

            async def maintenance():
                s = app.state.db.get_settings()
                await asyncio.to_thread(app.state.db.fleet.prune, int(s["metrics_retention_days"]),
                                        int(s["audit_retention_days"]))
            await duty("maintenance", maintenance)


def create_app(manager: Optional[AppleTVManager] = None, db: Optional[Database] = None,
               background: bool = True, vault: Optional[SecretVault] = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        setup_logging("fleet-controller")
        app.state.restoring = False
        app.state.recovery = None
        app.state.tasks = {}
        if config.DEMO_MODE and db is None:
            _fresh_demo_dir()
        app.state.db = db or Database()
        try:
            app.state.db.init()
            health = app.state.db.check_health()
            if not health["ok"]:
                app.state.recovery = {"reason": "DATABASE_HEALTH", "checks": health["checks"]}
        except Exception as exc:  # noqa: BLE001 - never destroy or recreate the database automatically
            log.error("DATABASE REQUIRES ATTENTION: %s", type(exc).__name__)
            app.state.recovery = {"reason": "DATABASE_OPEN_FAILED", "error": type(exc).__name__,
                                  "message": str(exc)[:200] if isinstance(exc, RuntimeError) else "",
                                  "checks": []}
        app.state.manager = manager or AppleTVManager(strict_pairing=True)
        app.state.jobs = ScanJobs()
        app.state.snapshots = SnapshotService(app.state.db)
        app.state.commissioning = CommissioningService(app)
        app.state.discovery = DiscoveryManager(app.state.manager, app.state.db, app.state.jobs)
        install_hooks(app.state.manager, app.state.db)
        app.state.vault_arg = vault
        app.state.provisioning = None
        if app.state.recovery is None:
            finish_startup(app)
        if app.state.db.migrated_from and app.state.db.backup_path and app.state.db.backup_path.exists():
            try:   # list the automatic pre-migration copy under Backup and recovery -> Snapshots
                app.state.snapshots.adopt_file(app.state.db.backup_path, "migration",
                                               f"before upgrade from schema v{app.state.db.migrated_from}")
                app.state.db.fleet.audit("schema_migrated", detail={"from": app.state.db.migrated_from})
            except Exception:  # noqa: BLE001
                log.exception("could not register the migration snapshot")
        if app.state.db.migrated_from:
            log.info("Database upgraded from schema v%s (backup: %s)", app.state.db.migrated_from,
                     app.state.db.backup_path.name if app.state.db.backup_path else "-")
        task = asyncio.create_task(_background(app)) if background else None
        from app.services.updater import Updater
        app.state.updater = Updater()
        if background:
            app.state.updater.start_background()   # checks GitHub Releases shortly after start, then every 6 h
        if background and app.state.recovery is None:  # first status scan right away so the fleet is not "unknown"
            asyncio.create_task(refresh_status(app.state.manager, app.state.db))
        log.info("%s %s started on %s:%s", config.PRODUCT_NAME, config.PROJECT_VERSION,
                 config.HOST, config.PORT)
        try:
            yield
        finally:
            if task:
                task.cancel()
            app.state.updater.stop()
            await app.state.jobs.cancel_all()
            if app.state.provisioning is not None:
                for op in list(app.state.provisioning.engine.ops.values()):
                    await app.state.provisioning.engine.cancel(op)
            await app.state.manager.close_all()
            try:
                from app.services import google_adb
                await asyncio.to_thread(google_adb.stop_server)      # nothing keeps adb.exe locked for the next update
            except Exception:  # noqa: BLE001
                pass
            log.info("%s stopped", config.PRODUCT_NAME)

    app = FastAPI(title=config.PRODUCT_NAME, version=config.PROJECT_VERSION,
                  docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # 1. DNS-rebinding guard: when bound to loopback, only accept loopback Host headers.
        if config.HOST in LOOPBACK_HOSTS:
            host = (request.headers.get("host") or "").rsplit(":", 1)[0] if not (
                request.headers.get("host") or "").startswith("[") else "[::1]"
            if host not in LOOPBACK_HOSTS:
                return JSONResponse({"ok": False, "code": "FORBIDDEN", "message": "HOST NOT ALLOWED"},
                                    status_code=403)
        # 2. CSRF guard: state-changing calls must carry a header a foreign web page cannot add.
        if request.method in MUTATING and request.headers.get("x-atvfc-request") != "1":
            return JSONResponse({"ok": False, "code": "FORBIDDEN", "message": "MISSING REQUEST HEADER"},
                                status_code=403)
        path = request.url.path
        if path.startswith("/api") and getattr(request.app.state, "recovery", None) and \
                not path.startswith(RECOVERY_ALLOWED):
            return JSONResponse({"ok": False, "code": "DB_ATTENTION", "message": "DATABASE REQUIRES ATTENTION",
                                 "recovery": request.app.state.recovery}, status_code=503)
        if request.method in MUTATING and getattr(request.app.state, "restoring", False) and path.startswith("/api"):
            return JSONResponse({"ok": False, "code": "RESTORE_IN_PROGRESS",
                                 "message": "A RESTORE IS RUNNING - TRY AGAIN IN A MOMENT"}, status_code=503)
        response = await call_next(request)
        response.headers.setdefault("Content-Security-Policy", CSP)  # a route may set a stricter one
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store" if request.url.path.startswith("/api") else "no-cache"
        return response

    @app.exception_handler(ApiError)
    async def api_error(_: Request, exc: ApiError):
        return JSONResponse({"ok": False, "code": exc.code, "message": exc.message, **exc.extra},
                            status_code=exc.status)

    @app.exception_handler(StoreError)
    async def store_error(_: Request, exc: StoreError):
        return JSONResponse({"ok": False, "code": exc.code, "message": exc.message, **exc.extra}, status_code=exc.status)

    @app.exception_handler(backup_svc.BackupError)
    async def backup_error(_: Request, exc: backup_svc.BackupError):
        return JSONResponse({"ok": False, "code": exc.code, "message": exc.message}, status_code=exc.status)

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):
        # Full detail only in the local log; the browser never sees a stack trace.
        log.exception("unhandled error on %s %s", request.method, request.url.path)
        return JSONResponse({"ok": False, "code": "INTERNAL_ERROR",
                             "message": "INTERNAL ERROR - SEE LOCAL LOG"}, status_code=500)

    from fastapi.exceptions import RequestValidationError

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, exc: RequestValidationError):
        return JSONResponse({"ok": False, "code": "BAD_REQUEST", "message": "INVALID REQUEST"},
                            status_code=422)

    for module in (system, branding, fleet, groups, discovery, onboarding, finder, control, remote, netflix, diagnostics, textinput, provisioning,
                   fleetmgmt, commissioning_api, dataio, recovery_api, screenwall, screensources, appaccounts, updates, atvbridge, applibrary, googleadb, signin_api, setupguide, whatsnew, thiscomputer, ipads_api):
        app.include_router(module.router)
    app.include_router(screensources.lab_router)

    app.mount("/static", StaticFiles(directory=str(config.STATIC_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    async def index():
        return FileResponse(config.TEMPLATES_DIR / "index.html")

    return app


def finish_startup(app: FastAPI) -> None:
    """Everything that needs a HEALTHY database. Runs at start-up, or - after the operator recovers or restores a
    database that needed attention - without a restart. Idempotent."""
    state = app.state
    if state.db.get_settings().get("networks_detected") != "true":
        try:   # first launch: include this computer's own network(s), using the real subnet mask
            state.discovery.register_local_networks()
        except Exception:  # noqa: BLE001 - never block startup on adapter enumeration
            log.exception("could not detect local networks")
    if state.provisioning is None:
        state.provisioning = ProvisioningService(state.manager, state.db, state.vault_arg)
    screensources.install_resolver(app)
    _install_metrics(app)
    try:
        state.manager.idle_seconds = int(state.db.get_settings()["connection_idle_seconds"])
        state.manager.google_keep_live = state.db.get_settings().get("google_live_status", "true") == "true"
    except (KeyError, ValueError):
        pass


def _fresh_demo_dir() -> None:
    """Demo mode starts from an EMPTY, ephemeral data directory - only ever the system-temp demo folder."""
    import shutil
    root = config.DATA_DIR.parent
    if root.name == config.DEMO_DIR_NAME:
        shutil.rmtree(root, ignore_errors=True)
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        config.LOG_DIR.mkdir(parents=True, exist_ok=True)


def _install_metrics(app: FastAPI) -> None:
    """Record non-sensitive command metrics (type, device, timing, success, safe error code) after every command."""
    db = app.state.db

    def on_result(res, started_iso: str) -> None:
        if res.device_id is None:
            return
        db.fleet.record_metric(res.device_id, res.command, started_iso, now_iso(), res.duration_ms, res.ok,
                               None if res.ok else res.code)
    app.state.manager.dispatcher.on_result = on_result


app = create_app()
