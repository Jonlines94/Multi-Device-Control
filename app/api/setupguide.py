"""SETUP GUIDE (0.29.0): what is set up and what is left, for the Overview's "Get set up" card.

Everything is worked out from what the app already knows (no network traffic, so it is quick to ask often):
    tvs       TVs in the fleet (not retired)
    control   TVs paired for control (remote, apps, volume)
    groups    groups that have TVs in them
    screen    TVs whose screen can be seen: Apple TV paired for screen view / Google TV with USB debugging paired
    wall      a Screen Wall with at least one TV on it
    apps      apps chosen in the app library
    signin    a sign-in check has been run
"""
from __future__ import annotations

from typing import Any, Dict, List

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.api.deps import db_of
from app.services import health

router = APIRouter(prefix="/api/setup-guide")
HIDE_KEY = "setup_guide_hidden"


def _screen_ready(row: Dict[str, Any]) -> bool:
    try:
        if row.get("provider") == "ANDROID_TV":
            from app.services import google_adb
            return bool((google_adb.device_pairing(int(row["id"])) or {}).get("paired_at"))
        from app.services import atv_bridge
        return bool((atv_bridge.device_pairing(int(row["id"])) or {}).get("record"))
    except Exception:  # noqa: BLE001
        return False


def progress(db) -> Dict[str, Any]:
    rows = [r for r in db.list_devices() if (r.get("lifecycle") or "").lower() not in ("retired", "replaced")]
    health.apply_pairing(rows)
    tvs = len(rows)
    paired = [r for r in rows if r.get("paired") or r.get("companion_paired")]
    screen = [r for r in rows if _screen_ready(r)]
    google = [r for r in rows if r.get("provider") == "ANDROID_TV"]
    groups = [g for g in db.list_groups() if (g.get("member_count") or len(g.get("device_ids") or [])) > 0]
    walls = db.walls.list_walls()
    on_wall = max([int(w.get("assigned") or 0) for w in walls] or [0])
    apps = len(db.list_favourites())
    try:
        with db._conn() as c:
            checked = c.execute("SELECT COUNT(*) FROM signin_status").fetchone()[0]
    except Exception:  # noqa: BLE001 - table appears with the first check
        checked = 0
    adb = False
    if google:
        try:
            from app.services import google_adb
            adb = bool(google_adb.find_adb())
        except Exception:  # noqa: BLE001
            adb = False

    def step(key: str, title: str, why: str, done: bool, detail: str, go: str, button: str, optional: bool = False):
        return {"key": key, "title": title, "why": why, "done": done, "detail": detail, "go": go, "button": button, "optional": optional}

    unpaired = tvs - len(paired)
    steps: List[Dict[str, Any]] = [
        step("tvs", "Add your TVs", "Find the Apple TVs and Google TVs on your network.",
             tvs > 0, f"{tvs} TV{'s' if tvs != 1 else ''} added" if tvs else "No TVs yet", "#/setup", "Find TVs"),
        step("control", "Pair them for control", "Lets the app press buttons, open apps and change volume. Each TV shows a code once.",
             tvs > 0 and unpaired == 0, (f"{len(paired)} of {tvs} paired" if tvs else "Add TVs first"), "#/devices?pairing=unpaired", "Pair TVs"),
        step("groups", "Put them in groups", "For example Crew, Guest, Owner. Control and walls can then work on a whole group.",
             bool(groups), f"{len(groups)} group{'s' if len(groups) != 1 else ''} in use" if groups else "No groups yet", "#/groups", "Make groups",
             optional=True),
        step("screen", "Turn on screen view", "See what each TV is showing. Apple TV: pair in Screen setup. Google TV: turn on USB debugging, then pair.",
             tvs > 0 and len(screen) == tvs,
             (f"{len(screen)} of {tvs} ready" + ("" if not google or adb else " · Google TV tools not found")) if tvs else "Add TVs first",
             "#/screenlab", "Set up screen view"),
        step("wall", "Build a Screen Wall", "Watch many TVs at once and control them together.",
             on_wall > 0, f"{on_wall} TV{'s' if on_wall != 1 else ''} on a wall" if on_wall else "Wall is empty", "#/screenwall", "Open Screen Wall"),
        step("apps", "Choose your apps", "Tick the streaming apps you use; they get buttons on the remotes.",
             apps > 0, f"{apps} app{'s' if apps != 1 else ''} chosen" if apps else "None chosen", "#/applications", "Choose apps"),
        step("signin", "Check app sign-in", "See which apps are signed in on each TV, and get the codes for the ones that are not.",
             checked > 0, "Checked" if checked else "Not checked yet", "#/signin", "Check sign-in", optional=True),
    ]
    need = [s for s in steps if not s["optional"]]
    # screen view counts towards "all set up" once any TV shows its screen (some TVs cannot, e.g. older Apple TVs);
    # the step itself only ticks when every TV is ready
    enough = {"screen": bool(screen)}
    try:
        hidden = db.get_settings().get(HIDE_KEY) == "true"
    except Exception:  # noqa: BLE001
        hidden = False
    return {"steps": steps, "done": sum(1 for s in steps if s["done"]), "total": len(steps),
            "complete": all(s["done"] or enough.get(s["key"], False) for s in need), "hidden": hidden,
            "next": next((s["key"] for s in steps if not s["done"]), None)}


class HideBody(BaseModel):
    hidden: bool


@router.get("")
async def get_progress(request: Request):
    return progress(db_of(request))


@router.put("/hidden")
async def set_hidden(body: HideBody, request: Request):
    db_of(request).set_setting(HIDE_KEY, "true" if body.hidden else "false")
    return progress(db_of(request))
