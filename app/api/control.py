"""Remote control, applications and mass control. One endpoint drives all of it."""
from __future__ import annotations

from urllib.parse import unquote

from fastapi import APIRouter, Request

from app.api.deps import ApiError, db_of, manager_of, not_found_result, targets_for
from app.models.schemas import CommandRequest, FavouriteRequest, FleetActionRequest
from app.services.dispatcher import CommandDispatcher
from app.services.fleet import apply_results

router = APIRouter(prefix="/api")


@router.get("/commands")
async def commands():
    return {"commands": CommandDispatcher.known_commands()}


@router.post("/command")
async def command(body: CommandRequest, request: Request):
    """Send one command to one or many Apple TVs concurrently (asyncio).

    Each device returns its own result; a failure never stops the others.
    """
    cmd = body.command.strip().lower()
    if cmd not in CommandDispatcher.known_commands():
        raise ApiError(422, "BAD_REQUEST", "UNKNOWN COMMAND")
    rows, devices, missing = targets_for(request, body.device_ids, body.group_ids)
    if not devices and not missing:
        raise ApiError(422, "NO_TARGETS", "THE SELECTED GROUPS HAVE NO APPLE TVs")
    results = await manager_of(request).broadcast(devices, cmd, body.params)
    apply_results(db_of(request), results)
    out = [r.to_dict() for r in results] + [not_found_result(i, cmd).to_dict() for i in missing]
    for r in out:
        snap = r.get("data", {}).pop("snapshot", None)
        if snap is not None and cmd == "info":
            r["data"]["snapshot"] = snap  # only the explicit info command returns the full report
    ok = sum(1 for r in out if r["ok"])
    _record_activity(request, cmd, body.params, rows, out, ok)
    return {"command": cmd, "results": out,
            "summary": {"total": len(out), "succeeded": ok, "failed": len(out) - ok}}


def _record_activity(request: Request, cmd: str, params: dict, rows: list, out: list, ok: int) -> None:
    """0.10.0: audit entries for application launches and bulk commands; a notification when a bulk command
    only partly succeeded. Never raises, never records parameters other than the (non-secret) application id."""
    try:
        db = db_of(request)
        by_id = {r["id"]: r for r in rows}
        if cmd == "launch_app":
            for r in out:
                if r.get("device_id") in by_id:
                    db.fleet.audit("application_launched", by_id[r["device_id"]],
                                   {"app": (params or {}).get("bundle_id"), "ok": r["ok"]})
        if len(out) > 1 and cmd not in ("info", "current_app", "capabilities"):
            db.fleet.audit("bulk_command", detail={"command": cmd, "total": len(out), "succeeded": ok})
            if 0 < ok < len(out):
                db.fleet.notify(f"bulk-partial:{cmd}", "BULK_PARTIAL_FAILURE",
                                f"'{cmd}' reached {ok} of {len(out)} devices",
                                "Open Activity to see which devices did not respond.", "warn")
    except Exception:  # noqa: BLE001
        pass


@router.get("/favourites")
async def favourites(request: Request):
    return {"favourites": db_of(request).list_favourites()}


@router.post("/favourites")
async def add_favourite(body: FavouriteRequest, request: Request):
    db_of(request).add_favourite(body.bundle_id.strip(), body.name.strip(),
                                 body.android_id.strip() if body.android_id else None)
    return {"favourites": db_of(request).list_favourites()}


@router.delete("/favourites/{bundle_id:path}")
async def remove_favourite(bundle_id: str, request: Request):
    db_of(request).remove_favourite(unquote(bundle_id))
    return {"favourites": db_of(request).list_favourites()}


# ---- saved fleet actions (0.8.0): quick actions the operator defines. They only STORE a target and an
# action; running one is the client fanning out the ordinary /api/command calls, so no protocol code is involved.
def _validated_action(body: FleetActionRequest, request: Request) -> dict:
    db = db_of(request)
    if body.target_type == "group":
        known = {g["id"] for g in db.list_groups()}
        if not body.target_ids or any(i not in known for i in body.target_ids):
            raise ApiError(422, "BAD_REQUEST", "CHOOSE AT LEAST ONE EXISTING GROUP")
    elif body.target_type == "devices":
        known = {d["id"] for d in db.list_devices()}
        if not body.target_ids or any(i not in known for i in body.target_ids):
            raise ApiError(422, "BAD_REQUEST", "CHOOSE AT LEAST ONE EXISTING DEVICE")
    if body.action == "launch_app":
        if not isinstance(body.params.get("app"), str) or not body.params["app"].strip():
            raise ApiError(422, "BAD_REQUEST", "CHOOSE AN APPLICATION")
    elif body.params.get("command") not in CommandDispatcher.known_commands():
        raise ApiError(422, "BAD_REQUEST", "UNKNOWN COMMAND")
    return {"name": body.name.strip(), "target_type": body.target_type,
            "target_ids": [] if body.target_type == "all" else sorted(set(body.target_ids)),
            "action": body.action, "params": body.params}


@router.get("/fleet-actions")
async def fleet_actions(request: Request):
    return {"actions": db_of(request).list_fleet_actions()}


@router.post("/fleet-actions")
async def add_fleet_action(body: FleetActionRequest, request: Request):
    db = db_of(request)
    v = _validated_action(body, request)
    new_id = db.save_fleet_action(v["name"], v["target_type"], v["target_ids"], v["action"], v["params"])
    return {"action": db.get_fleet_action(new_id), "actions": db.list_fleet_actions()}


@router.put("/fleet-actions/{action_id}")
async def update_fleet_action(action_id: int, body: FleetActionRequest, request: Request):
    db = db_of(request)
    if db.get_fleet_action(action_id) is None:
        raise ApiError(404, "NOT_FOUND", "QUICK ACTION NOT FOUND")
    v = _validated_action(body, request)
    db.save_fleet_action(v["name"], v["target_type"], v["target_ids"], v["action"], v["params"], action_id)
    return {"action": db.get_fleet_action(action_id), "actions": db.list_fleet_actions()}


@router.delete("/fleet-actions/{action_id}")
async def delete_fleet_action(action_id: int, request: Request):
    db = db_of(request)
    if not db.delete_fleet_action(action_id):
        raise ApiError(404, "NOT_FOUND", "QUICK ACTION NOT FOUND")
    return {"actions": db.list_fleet_actions()}
