"""Send text to ONE selected device - typed, pasted, or from the text box (0.10.4).

Design rules (all enforced here, not only in the browser):
* the clipboard is never read by the server and never polled: the browser sends text only after an explicit operator action;
* single device only - the body takes one `device_id` and rejects anything else;
* the browser states which device (`expected_ip`) the operator was looking at; a mismatch sends nothing;
* the text is used for the send and dropped: it is never logged, stored, put in the audit trail, metrics, diagnostics or
  the support bundle, and never echoed in a response. Only character counts leave this module;
* the same provider text command as normal keyboard input is used (Apple TV: Companion text_append; Google TV: Remote v2 IME)."""
from __future__ import annotations

import asyncio
import time
from typing import Literal, Optional

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import ApiError, db_of, device_or_404, manager_of
from app.providers.base import ANDROID_TV
from app.services.events import console
from app.services import google_adb
from app.services.fleet import apply_results
from app.services.textinput import TextRejected, prepare

router = APIRouter(prefix="/api/text")


class TextSendRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")          # `device_ids`, `ids`, `all`... are refused outright
    device_id: int
    expected_ip: str = Field(min_length=3, max_length=64)
    text: str = Field(max_length=20000)
    source: Literal["paste", "direct_paste", "textbox", "typed"] = "paste"
    sensitive: bool = False


class TextClearRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_id: int
    expected_ip: str = Field(min_length=3, max_length=64)


def _target(row, device) -> dict:
    return {"id": row["id"], "name": row["room_name"], "ip": row["ip"], "provider": device.provider,
            "model": row.get("model") or ("Google TV / Android TV" if device.provider == ANDROID_TV else "Apple TV")}


def _check_target(row, expected_ip: str) -> None:
    if row["ip"] != expected_ip.strip():
        raise ApiError(409, "TARGET_CHANGED", "THE SELECTED DEVICE CHANGED - NOTHING WAS SENT")


def _log(sensitive: bool, source: str, name: str, n: int, ok: bool, code: str) -> None:
    what = "Sensitive text sent" if sensitive else ("Text typed" if source == "typed" else "Text pasted")
    console.add(f"{what} - {n} characters - {'SUCCESS' if ok else 'FAILED (' + code + ')'}", "ok" if ok else "warn", name)


def _adb_typing(row, text: Optional[str] = None) -> bool:
    """Type over ADB? Only for a Google TV whose screen view is set up, and only text `input text` can type."""
    try:
        d = dict(row)
        return google_adb.can_type(d) and (text is None or google_adb.adb_typeable(text))
    except Exception:  # noqa: BLE001
        return False


@router.post("/send")
async def send_text(body: TextSendRequest, request: Request):
    db, manager = db_of(request), manager_of(request)
    row, device = device_or_404(request, body.device_id)
    _check_target(row, body.expected_ip)
    target = _target(row, device)
    try:
        prepared = prepare(body.text, device.provider, typed=body.source == "typed")
    except TextRejected as exc:
        raise ApiError(422, exc.code, exc.message) from None
    n = prepared.length
    base = {"target": target, "characters": n, "sensitive": body.sensitive, "source": body.source,
            "sanitized": {"line_breaks_replaced": prepared.line_breaks_replaced, "controls_removed": prepared.controls_removed,
                          "edges_trimmed": prepared.edges_trimmed}}
    t0 = time.monotonic()

    def fail(code: str, message: str, focus: str, **extra):
        _log(body.sensitive, body.source, row["room_name"], n, False, code)
        db.fleet.audit("text_send_failed", row, {"characters": n, "sensitive": body.sensitive, "source": body.source, "code": code})
        return {"ok": False, "code": code, "message": message, "focus": focus, "sent": False,
                "duration_ms": int((time.monotonic() - t0) * 1000), **base, **extra}

    before_len: Optional[int] = None
    if device.provider == ANDROID_TV:
        focus = "NOT REPORTED"          # Remote v2 has no focus signal: nothing is invented and nothing is demanded of the operator
    elif body.source == "typed":
        focus = "UNKNOWN"               # per-keystroke sends skip the extra focus read so typing stays immediate; pyatv ignores text without a field
    else:
        probe = await manager.command(device, "text_get")
        apply_results(db, [probe])
        if not probe.ok:
            return fail(probe.code, probe.message, "UNKNOWN")
        current = (probe.data or {}).get("text")
        if current is None:
            return fail("NO_FIELD", f"PASTE FAILED - No text field is currently active on {row['room_name']} {target['model']}. "
                        "Navigate to a text field and try again.", "NOT ACTIVE")
        focus, before_len = "ACTIVE", len(current)
        del current

    # 0.27.10: a Google TV set up for screen view types over its ADB link (Android's own `input text`, like a USB
    # keyboard) - this does not depend on the TV's remote-keyboard link, which stopped delivering text on the Streamer
    if device.provider == ANDROID_TV and _adb_typing(row, prepared.text):
        try:
            await asyncio.to_thread(google_adb.type_text, dict(row), prepared.text)
        except google_adb.AdbError as exc:
            return fail("ADB", f"TYPING FAILED - {exc}", focus)
        ms = int((time.monotonic() - t0) * 1000)
        _log(body.sensitive, body.source, row["room_name"], n, True, "OK")
        db.fleet.audit("text_sent", row, {"characters": n, "sensitive": body.sensitive, "source": body.source, "result": "SUCCESS", "via": "adb"})
        paste = body.source in ("paste", "direct_paste")
        return {"ok": True, "code": "OK", "message": ("PASTE" if paste else "TEXT") + " TYPED (ADB)", "state": "SENT", "via": "adb",
                "visual_confirmation_required": True, "focus": focus, "sent": True, "readback": None, "duration_ms": ms, "verify": True, **base}

    params = {"text": prepared.text}
    if device.provider == ANDROID_TV and body.source == "typed":
        params["wait"] = 0                      # live typing never stalls on a missing text field: the keyboard panel shows WAITING and nothing is queued behind it
    res = await manager.command(device, "text_append", params)
    apply_results(db, [res])
    if not res.ok:
        return fail(res.code, res.message, focus)

    readback = None
    if before_len is not None:                          # Apple TV can read the field back; compare lengths only
        after = await manager.command(device, "text_get")
        now = (after.data or {}).get("text") if after.ok else None
        readback = "UNAVAILABLE" if now is None else ("MATCH" if len(now) == before_len + n else "MISMATCH")
        del now
    ms = int((time.monotonic() - t0) * 1000)
    _log(body.sensitive, body.source, row["room_name"], n, True, "OK")
    db.fleet.audit("text_sent", row, {"characters": n, "sensitive": body.sensitive, "source": body.source, "result": "SUCCESS"})
    paste = body.source in ("paste", "direct_paste")
    if device.provider == ANDROID_TV:       # Remote v2 has no acknowledgement and no read-back: only the television shows whether it worked
        return {"ok": True, "code": "OK", "message": "PASTE COMMAND SENT" if paste else "TEXT COMMAND SENT", "state": "COMMAND_QUEUED",
                "visual_confirmation_required": True, "focus": focus, "sent": True, "readback": None, "duration_ms": ms, "verify": True, **base}
    return {"ok": True, "code": "OK", "message": "PASTE SENT" if paste else "TEXT SENT",   # "sent" - never "appeared on the TV"
            "focus": focus, "sent": True, "readback": readback, "duration_ms": ms, "verify": True, **base}


@router.post("/clear")
async def clear_field(body: TextClearRequest, request: Request):
    """CLEAR TV FIELD. Only where the provider really can: Apple TV (Companion text_clear). Google TV cannot clear or read text."""
    db, manager = db_of(request), manager_of(request)
    row, device = device_or_404(request, body.device_id)
    _check_target(row, body.expected_ip)
    if device.provider == ANDROID_TV and _adb_typing(row):
        try:
            await asyncio.to_thread(google_adb.clear_field, dict(row))
        except google_adb.AdbError as exc:
            return {"ok": False, "code": "ADB", "sent": False, "target": _target(row, device), "message": f"CLEAR FAILED - {exc}"}
        db.fleet.audit("text_cleared", row, {"result": "SUCCESS", "via": "adb"})
        return {"ok": True, "code": "OK", "message": "TV FIELD CLEARED (ADB)", "sent": True, "via": "adb", "target": _target(row, device)}
    if device.provider == ANDROID_TV:
        return {"ok": False, "code": "UNSUPPORTED", "sent": False, "target": _target(row, device),
                "message": "CLEAR IS NOT AVAILABLE FOR GOOGLE TV - the Android TV channel can only append text"}
    probe = await manager.command(device, "text_get")
    apply_results(db, [probe])
    if not probe.ok:
        return {"ok": False, "code": probe.code, "message": probe.message, "sent": False, "target": _target(row, device)}
    if (probe.data or {}).get("text") is None:
        return {"ok": False, "code": "NO_FIELD", "sent": False, "target": _target(row, device),
                "message": f"No text field is currently active on {row['room_name']}. Navigate to a text field and try again."}
    res = await manager.command(device, "text_clear")
    apply_results(db, [res])
    db.fleet.audit("text_cleared", row, {"result": "SUCCESS" if res.ok else res.code})
    return {"ok": res.ok, "code": res.code, "message": "TV FIELD CLEARED" if res.ok else res.message, "sent": res.ok,
            "target": _target(row, device)}


class TextKeyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_id: int
    expected_ip: str = Field(min_length=3, max_length=64)
    key: Literal["backspace"]
    count: int = Field(default=1, ge=1, le=50)


@router.post("/key")
async def text_key(body: TextKeyRequest, request: Request):
    """Backspace for the Live Keyboard: Apple TV rewrites the field without its last characters (Companion text_set),
    Google TV sends a real Delete key press. Enter and the arrow keys are ordinary remote keys (/api/remote)."""
    db, manager = db_of(request), manager_of(request)
    row, device = device_or_404(request, body.device_id)
    _check_target(row, body.expected_ip)
    t0 = time.monotonic()
    if device.provider == ANDROID_TV and _adb_typing(row):
        try:
            await asyncio.to_thread(google_adb.press_keys, dict(row), google_adb.KEY_DEL, body.count)
            return {"ok": True, "code": "OK", "message": "DELETED", "sent": True, "via": "adb", "target": _target(row, device),
                    "duration_ms": int((time.monotonic() - t0) * 1000)}
        except google_adb.AdbError as exc:
            return {"ok": False, "code": "ADB", "message": f"DELETE FAILED - {exc}", "sent": False, "target": _target(row, device),
                    "duration_ms": int((time.monotonic() - t0) * 1000)}
    res = await manager.command(device, "text_backspace", {"count": body.count})
    apply_results(db, [res])
    return {"ok": res.ok, "code": res.code, "message": "DELETED" if res.ok else res.message, "sent": res.ok,
            "target": _target(row, device), "duration_ms": int((time.monotonic() - t0) * 1000)}


@router.get("/{device_id}/status")
async def text_status(device_id: int, request: Request, probe: bool = True):
    """What the Keyboard panel shows. Capability (what the platform can do) is separate from readiness (what is possible now).
    Apple TV reports focus: ACTIVE / NOT ACTIVE, and UNKNOWN when it could not be read (never treated as NOT ACTIVE).
    Google TV: ACTIVE when the TV sent a text-field request over Remote v2, otherwise UNKNOWN (informational, never a blocker).
    There is no setting to enable: with a paired device the Remote v2 keyboard channel is always requested."""
    manager = manager_of(request)
    row, device = device_or_404(request, device_id)
    droid = device.provider == ANDROID_TV
    out = {"ok": True, "target": _target(row, device), "provider": device.provider,
           "capability": "SUPPORTED", "focus_reporting": not droid}
    ime = None
    blocker = reason = None
    if droid:
        from app.services.fleet import android_pairing
        st = android_pairing(manager, row) or {}
        if st.get("state") != "PAIRED":
            blocker, reason = "PAIRING", "Pair this device to use the keyboard"
        else:
            ime = device.ime_info() if hasattr(device, "ime_info") else None
            if ime and ime.get("remote_connected") and ime.get("ime_negotiated") == "NO":
                blocker, reason = "IME_NOT_NEGOTIATED", "The device did not accept the keyboard channel"
        out["pairing_state"] = st.get("state")
    else:
        if row.get("companion_paired") is False:
            blocker, reason = "PAIRING", "Pair this device to use the keyboard"
    adb = droid and _adb_typing(row)
    if adb:
        out["via"] = "adb"                           # 0.27.10: typed over the screen-view ADB link, not the TV's remote keyboard
        if blocker == "IME_NOT_NEGOTIATED":
            blocker = reason = None
    if blocker is None and (row.get("status") or "").lower() == "offline":
        blocker, reason = "OFFLINE", "The device is offline"
    focus = "UNKNOWN"
    if droid and ime:
        focus = ime.get("focus", "UNKNOWN")
        out["focus_reporting"] = bool(ime.get("text_field_status_received"))
        out["connection"] = "CONNECTED" if ime.get("remote_connected") else "DISCONNECTED"
        out["ime_ready"], out["ime_ready_reason"] = ime.get("ime_ready"), ime.get("ime_ready_reason")
        out["text_state"] = "TEXT FIELD READY" if ime.get("ime_ready") else "WAITING FOR TEXT FIELD"
    if adb:
        out["ime_ready"], out["text_state"] = True, "TYPING OVER ADB"
    if blocker is None and not droid and probe:
        r = await manager.command(device, "text_get")
        if r.ok:
            focus = "NOT ACTIVE" if (r.data or {}).get("text") is None else "ACTIVE"
        elif r.code in ("NEEDS_PAIRING", "NOT_PAIRED", "CREDENTIAL_MISSING", "CREDENTIAL_INVALID"):
            blocker, reason = "PAIRING", "Pair this device to use the keyboard"
        elif r.code == "OFFLINE":
            blocker, reason = "OFFLINE", "The device is offline"
    out.update(focus=focus, readiness="BLOCKED" if blocker else "READY", blocker=blocker, reason=reason,
               label=("READY" if not blocker else "BLOCKED - " + reason.upper()))
    return out
