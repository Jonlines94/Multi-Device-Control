"""STREAMING APP LIBRARY API (0.24.0).

    GET  /api/app-library                       the library, with what was confirmed on this fleet and what is on the remote
    POST /api/app-library/{id}/remote           {on}: tick / untick an app (adds / removes its remote button)
    POST /api/app-library/read-apple            {device_ids}: read the installed apps from Apple TVs; every library app
                                                found there gets the EXACT bundle ID that Apple TV reports
    POST /api/app-library/{id}/test-google      {device_id}: open the app on a Google TV and read back the package the TV
                                                reports as on screen
Nothing here sends a credential or changes a device beyond opening an application.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.api.deps import ApiError, db_of, device_or_404, manager_of
from app.database.db import now_iso
from app.services import app_library as lib
from app.services import roles

router = APIRouter(prefix="/api/app-library")
SETTING = "app_library_confirmed"
LAUNCHERS = {"com.google.android.apps.tv.launcherx", "com.google.android.tvlauncher", "com.google.android.leanbacklauncher"}


def _need(action: str) -> None:
    if roles.ENFORCED and not roles.allowed(roles.CURRENT_ROLE, action):
        raise ApiError(403, "FORBIDDEN", "THIS ROLE CANNOT DO THAT")


def _confirmed(db) -> Dict[str, Dict[str, Any]]:
    try:
        v = json.loads(db.get_settings().get(SETTING) or "{}")
        return v if isinstance(v, dict) else {}
    except ValueError:
        return {}


def _save_confirmed(db, data: Dict[str, Dict[str, Any]]) -> None:
    db.set_setting(SETTING, json.dumps(data))


def _entry(db, app_id: str) -> Dict[str, Any]:
    for e in lib.merged(_confirmed(db), db.list_favourites()):
        if e["id"] == app_id:
            return e
    raise ApiError(404, "NOT_FOUND", "APPLICATION NOT IN THE LIBRARY")


@router.get("")
async def library(request: Request):
    db = db_of(request)
    return {"categories": list(lib.CATEGORIES), "apps": lib.merged(_confirmed(db), db.list_favourites())}


class RemoteBody(BaseModel):
    on: bool


@router.post("/{app_id}/remote")
async def on_remote(app_id: str, body: RemoteBody, request: Request):
    """Tick: the app becomes a remote button (a favourite). Untick: the button goes."""
    _need("apps.library")
    db = db_of(request)
    e = _entry(db, app_id)
    if body.on and not e["on_remote"]:
        f = lib.favourite_for(e)
        if not f["bundle_id"]:
            raise ApiError(422, "BAD_REQUEST", "THIS APPLICATION HAS NO ID FOR EITHER PLATFORM")
        db.add_favourite(f["bundle_id"], f["name"], f["android_id"])
    elif not body.on and e["on_remote"] and e.get("favourite_key"):
        db.remove_favourite(e["favourite_key"])
    db.fleet.audit("app_library_remote", detail={"app": app_id, "on": body.on})
    return {"app": _entry(db, app_id), "favourites": db.list_favourites()}


class ReadBody(BaseModel):
    device_ids: List[int]


@router.post("/read-apple")
async def read_apple(body: ReadBody, request: Request):
    """Ask Apple TVs which apps they have. A library app found by name (or by its id) takes the bundle ID the Apple
    TV reports, which is then CONFIRMED for this fleet. Apps the library does not know are returned too."""
    _need("apps.library")
    db, manager = db_of(request), manager_of(request)
    rows = [db.get_device(i) for i in body.device_ids[:50]]
    rows = [r for r in rows if r and (r.get("provider") or "APPLE_TV") == "APPLE_TV"]
    if not rows:
        raise ApiError(422, "BAD_REQUEST", "CHOOSE AT LEAST ONE APPLE TV")

    async def one(row):
        _r, dev = device_or_404(request, row["id"])
        return row, await manager.command(dev, "app_list")

    results = await asyncio.gather(*(one(r) for r in rows))
    conf = _confirmed(db)
    found: Dict[str, Dict[str, Any]] = {}        # library id -> {bundle_id, devices}
    others: Dict[str, Dict[str, Any]] = {}
    failed = []
    for row, res in results:
        if not res.ok:
            failed.append({"device_id": row["id"], "name": row["room_name"], "message": res.message})
            continue
        for a in (res.data or {}).get("apps") or []:
            bid, name = a.get("bundle_id"), a.get("name")
            if not bid:
                continue
            hit = next((e for e in lib.LIBRARY if lib.match(e, name, bid)), None)
            if hit is None:
                o = others.setdefault(bid, {"name": name, "bundle_id": bid, "count": 0})
                o["count"] += 1
                continue
            f = found.setdefault(hit["id"], {"bundle_id": bid, "count": 0, "device": row["room_name"]})
            f["count"] += 1
    changed = []
    favs = {f["bundle_id"]: f for f in db.list_favourites()}
    for app_id, f in found.items():
        e = lib.BY_ID[app_id]
        old = (conf.get(app_id) or {}).get("apple_id") or e["apple_id"]
        c = conf.setdefault(app_id, {})
        c.update(apple_id=f["bundle_id"], apple_device=f["device"], apple_at=now_iso())
        if old != f["bundle_id"]:
            changed.append({"id": app_id, "name": e["name"], "was": old, "now": f["bundle_id"]})
            if old in favs:        # a remote button using the old id moves to the real one
                fav = favs[old]
                db.remove_favourite(old)
                db.add_favourite(f["bundle_id"], fav["name"], fav.get("android_id"))
    _save_confirmed(db, conf)
    db.fleet.audit("app_library_read_apple", detail={"devices": len(rows), "confirmed": len(found), "changed": len(changed)})
    answered = len(rows) - len(failed)
    return {"asked": len(rows), "answered": answered, "failed": failed,
            "confirmed": sorted(found), "installed": {k: v["count"] for k, v in found.items()}, "changed": changed,
            "others": sorted(others.values(), key=lambda o: (o["name"] or "").lower()),
            "apps": lib.merged(conf, db.list_favourites())}


class TestBody(BaseModel):
    device_id: int
    wait: Optional[float] = None


@router.post("/{app_id}/test-google")
async def test_google(app_id: str, body: TestBody, request: Request):
    """Open the app on one Google TV, then read the package the TV reports as on screen. When something other than
    the home screen comes up, the launch id works on this fleet: it is CONFIRMED, and the reported package is kept
    (it names the app on the wall)."""
    _need("apps.library")
    db, manager = db_of(request), manager_of(request)
    e = _entry(db, app_id)
    if not e.get("android_id"):
        raise ApiError(422, "BAD_REQUEST", "THIS APPLICATION HAS NO GOOGLE TV VERSION")
    row, dev = device_or_404(request, body.device_id)
    if row.get("provider") != "ANDROID_TV":
        raise ApiError(422, "BAD_REQUEST", "CHOOSE A GOOGLE TV")
    first = await manager.command(dev, "current_app")
    before_pkg = (((first.data or {}).get("app") or {}).get("app_id")) if first.ok else None
    res = await manager.command(dev, "launch_app", {"bundle_id": e["android_id"]})
    if not res.ok:
        return {"ok": False, "code": res.code, "message": res.message}
    wait = max(1.0, min(float(body.wait if body.wait is not None else 6.0), 15.0))
    pkg = None
    end = asyncio.get_running_loop().time() + wait
    while asyncio.get_running_loop().time() < end:
        await asyncio.sleep(0.5)
        cur = await manager.command(dev, "current_app")
        app = (cur.data or {}).get("app") if cur.ok else None
        p = (app or {}).get("app_id")
        # the app counts as opened when the TV reports something other than the home screen: the package the id
        # names, or any change from what was on screen before (a launch link names no package)
        if p and p not in LAUNCHERS and (p == e["android_id"] or p != before_pkg):
            pkg = p
            break
    if pkg is None:
        return {"ok": False, "code": "NOT_CONFIRMED",
                "message": "THE TV ACCEPTED THE LAUNCH BUT DID NOT REPORT THE APP ON SCREEN - IS IT INSTALLED ON THIS TV?"}
    conf = _confirmed(db)
    c = conf.setdefault(app_id, {})
    c.update(android_id=e["android_id"], android_package=pkg, android_device=row["room_name"], android_at=now_iso())
    _save_confirmed(db, conf)
    db.fleet.audit("app_library_test_google", detail={"app": app_id, "package": pkg})
    return {"ok": True, "package": pkg, "app": _entry(db, app_id)}
