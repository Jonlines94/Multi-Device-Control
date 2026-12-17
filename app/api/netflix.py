"""Netflix provisioning FEASIBILITY test (GUI version of `atv_test.py netflix-test`).

Same staged, human-confirmed behaviour as the CLI and the same JSON result file:
  1 select Apple TVs -> 2 CHECK NETFLIX -> 3 LAUNCH (accepted != opened; person confirms)
  -> 4 CHECK TEXT INPUT (keyboard focus) -> 5 SEND TEST TEXT ("DESTINY TEST" only; person confirms)

NO usernames or passwords are accepted anywhere. The only text this module can
send is the fixed NETFLIX_TEST_TEXT, and only to a device whose keyboard was
just reported FOCUSED.
"""
from __future__ import annotations

from typing import Any, Dict, Tuple

from fastapi import APIRouter, Request

from app.api.deps import ApiError, db_of, devices_for_ids, manager_of, not_found_result
from app.models.schemas import DeviceIdsRequest, NetflixConfirmRequest, NetflixSendTextRequest
from app.services import netflix_test as nt
from app.services.apple_tv import environment_info
from app.services.errors import NetflixNotFoundError, translate_error, technical
from app.services.events import console
from app.services.fleet import apply_results

router = APIRouter(prefix="/api/netflix")

# device id -> (record, path); newest test per device
_tests: Dict[int, Tuple[Dict[str, Any], Any]] = {}


def _save(device_id: int) -> str:
    rec, path = _tests[device_id]
    nt.save_record(rec, path)
    return str(path)


def _public(device_id: int) -> Dict[str, Any]:
    rec, path = _tests.get(device_id, (None, None))
    if rec is None:
        return {}
    keys = ("netflix_bundle_found", "launch_command_returned_successfully",
            "user_confirmed_netflix_launch", "keyboard_focus_state", "keyboard_focus_detected",
            "text_set_returned_successfully", "user_confirmed_text_appeared",
            "text_get_after_set_matches", "launch_app_feature_state", "app_list_feature_state")
    out = {k: rec.get(k) for k in keys}
    out["result_file"] = str(path)
    return out


def _require_record(device_id: int) -> Tuple[Dict[str, Any], Any]:
    if device_id not in _tests:
        raise ApiError(409, "CHECK_FIRST", "RUN CHECK NETFLIX FIRST")
    return _tests[device_id]


@router.get("/state")
async def state():
    return {"tests": {str(i): _public(i) for i in _tests}, "test_text": nt.NETFLIX_TEST_TEXT}


@router.post("/check")
async def check(body: DeviceIdsRequest, request: Request):
    """STEP 2: Netflix installed? bundle id, LaunchApp / AppList support (per device)."""
    manager, db = manager_of(request), db_of(request)
    rows, devices, missing = devices_for_ids(request, body.device_ids)

    async def one(row, device):
        rec = nt.new_record(row["ip"], environment_info())
        _tests[row["id"]] = (rec, nt.record_path(row["ip"], rec))
        base = {"device_id": row["id"], "name": row["room_name"]}
        try:
            summary = await manager.dispatcher.run_isolated(device, "netflix_check",
                                                            lambda: nt.run_check(device, rec))
        except Exception as exc:  # noqa: BLE001
            code, message = translate_error(exc, "app_list")
            rec["errors"].append({"stage": "check", "error": technical(exc)})
            rec["stopped_at"] = f"check: {code}"
            _save(row["id"])
            return {**base, "ok": False, "code": code, "message": message}
        if not summary["installed"]:
            code, message = "NETFLIX_NOT_FOUND", "NETFLIX NOT FOUND"
            rec["stopped_at"] = "check: netflix not found"
            _save(row["id"])
            return {**base, "ok": False, "code": code, "message": message, **summary,
                    "result_file": str(_tests[row["id"]][1])}
        _save(row["id"])
        return {**base, "ok": True, "code": "OK", "message": "NETFLIX INSTALLED", **summary,
                "result_file": str(_tests[row["id"]][1])}

    import asyncio

    results = list(await asyncio.gather(*(one(r, d) for r, d in zip(rows, devices))))
    results += [{"device_id": i, "name": f"#{i}", "ok": False, "code": "NOT_FOUND",
                 "message": "DEVICE NOT FOUND"} for i in missing]
    console.add(f"Netflix check on {len(devices)} device(s)")
    return {"results": results}


@router.post("/launch")
async def launch(body: DeviceIdsRequest, request: Request):
    """STEP 3: launch Netflix. 'ok' only means pyatv ACCEPTED the command."""
    manager, db = manager_of(request), db_of(request)
    rows, devices, missing = devices_for_ids(request, body.device_ids)
    results = await manager.broadcast(devices, "launch_app", {"bundle_id": nt.NETFLIX_BUNDLE_ID})
    apply_results(db, results)
    out = []
    for r in results:
        d = r.to_dict()
        if r.device_id in _tests:
            rec, _ = _tests[r.device_id]
            rec["launch_command_returned_successfully"] = r.ok
            rec["launch_serviced_by"] = r.protocol
            rec["user_confirmed_netflix_launch"] = None  # must be confirmed by a person
            if not r.ok:
                rec["errors"].append({"stage": "launch_app", "error": r.code})
            _save(r.device_id)
        out.append(d)
    out += [not_found_result(i, "launch_app").to_dict() for i in missing]
    return {
        "results": out,
        "notice": "Launch command accepted. Please visually confirm Netflix opened.",
    }


@router.post("/confirm-launch")
async def confirm_launch(body: NetflixConfirmRequest, request: Request):
    rec, _ = _require_record(body.device_id)
    rec["user_confirmed_netflix_launch"] = bool(body.confirmed)
    if not body.confirmed:
        rec["stopped_at"] = "netflix launch not confirmed by user"
    path = _save(body.device_id)
    return {"device_id": body.device_id, "recorded": True, "result_file": path}


@router.post("/keyboard-check")
async def keyboard_check(body: DeviceIdsRequest, request: Request):
    """STEP 4: report keyboard focus: FOCUSED / NOT FOCUSED / UNKNOWN."""
    manager, db = manager_of(request), db_of(request)
    rows, devices, missing = devices_for_ids(request, body.device_ids)
    results = await manager.broadcast(devices, "focus_state")
    apply_results(db, results)
    out = []
    for r in results:
        d = r.to_dict()
        raw = (r.data or {}).get("focus")
        label = {"Focused": "FOCUSED", "Unfocused": "NOT FOCUSED"}.get(raw or "", "UNKNOWN")
        d["focus"] = label if r.ok else "UNKNOWN"
        if r.device_id in _tests:
            rec, _ = _tests[r.device_id]
            rec["keyboard_focus_state"] = raw if r.ok else "unavailable"
            rec["keyboard_focus_detected"] = bool(r.ok and raw == "Focused")
            if not r.ok:
                rec["errors"].append({"stage": "keyboard focus", "error": r.code})
            _save(r.device_id)
        out.append(d)
    out += [not_found_result(i, "focus_state").to_dict() for i in missing]
    return {"results": out}


@router.post("/send-test-text")
async def send_test_text(body: NetflixSendTextRequest, request: Request):
    """STEP 5: keyboard.text_set('DESTINY TEST'). Nothing else can be sent."""
    if body.confirm_text != nt.NETFLIX_TEST_TEXT:
        raise ApiError(422, "BAD_REQUEST", "CONFIRMATION TEXT MISMATCH - NOTHING SENT")
    manager, db = manager_of(request), db_of(request)
    rows, devices, missing = devices_for_ids(request, body.device_ids)
    sendable, blocked = [], []
    for row, dev in zip(rows, devices):
        rec = _tests.get(row["id"], (None, None))[0]
        if rec is not None and rec.get("keyboard_focus_detected") is True:
            sendable.append(dev)
        else:
            blocked.append(row)
    results = await manager.broadcast(sendable, "text_set", {"text": nt.NETFLIX_TEST_TEXT})
    apply_results(db, results)
    out = []
    for r in results:
        d = r.to_dict()
        rec, _ = _tests[r.device_id]
        rec["text_set_returned_successfully"] = r.ok
        rec["text_set_serviced_by"] = r.protocol
        rec["user_confirmed_text_appeared"] = None  # must be confirmed by a person
        if r.ok:  # read-only cross-check of what the device reports
            tg = await manager.command(next(d_ for d_ in sendable if d_.device_id == r.device_id),
                                       "text_get")
            rec["text_get_after_set_matches"] = (tg.data.get("text") == nt.NETFLIX_TEST_TEXT) if tg.ok else None
            d["text_get_matches"] = rec["text_get_after_set_matches"]
        else:
            rec["errors"].append({"stage": "text_set", "error": r.code})
        _save(r.device_id)
        out.append(d)
    for row in blocked:
        out.append({"device_id": row["id"], "name": row["room_name"], "ok": False, "status": "FAILED",
                    "code": "KEYBOARD_NOT_FOCUSED",
                    "message": "NO FOCUSED TEXT FIELD - RUN CHECK TEXT INPUT FIRST", "command": "text_set"})
    out += [not_found_result(i, "text_set").to_dict() for i in missing]
    return {"results": out, "notice": "Command accepted. Please visually confirm on the Apple TV."}


@router.post("/confirm-text")
async def confirm_text(body: NetflixConfirmRequest, request: Request):
    rec, _ = _require_record(body.device_id)
    rec["user_confirmed_text_appeared"] = bool(body.confirmed)
    rec["completed"] = True
    path = _save(body.device_id)
    return {"device_id": body.device_id, "recorded": True, "result_file": path}
