"""Diagnostics page actions (replaces most CLI uses)."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app import config
from app.api.deps import ApiError, api_error_from, db_of, device_for_row_of, device_or_404, manager_of
from app.models.schemas import CheckIpRequest
from app.providers import android as android_provider
from app.providers.base import ANDROID_TV
from app.services import network
from app.services import netflix_test as nt
from app.services.errors import translate_error
from app.services.events import console
from app.services.fleet import apply_conf, apply_results, info_fields, protocol_summary, record_android
from app.services.onboarding import run_network_check

router = APIRouter(prefix="/api/diagnostics")

ACTIONS = {"ping", "refresh", "apps", "home", "netflix-launch", "keyboard-focus",
           "network", "network-connect"}


def _record_check(db, row, result) -> None:
    """A real network check updates what we show for that fleet device."""
    state = result["state"]
    fields = {"net_state": state, "status": "offline" if state == "unreachable" else "online"}
    if state == "controllable":
        fields["companion_paired"] = True
    db.update_device(row["id"], **fields)


@router.post("/ip")
async def check_ip(body: CheckIpRequest, request: Request):
    """NETWORK CHECK for any address (in the fleet or not)."""
    db, manager = db_of(request), manager_of(request)
    try:
        ip = network.parse_single(body.ip)
    except network.TargetError as exc:
        raise ApiError(422, "BAD_REQUEST", str(exc).upper()) from exc
    row = db.get_by_ip(ip)
    device = device_for_row_of(request, row) if row else None
    result = await run_network_check(manager, ip, device=device, multicast=body.multicast,
                                     connect_test=body.connect)
    if row:
        _record_check(db, row, result)
    return {"diagnostics": result}


def _unsupported(what: str, device) -> dict:
    return {"ok": False, "code": "UNSUPPORTED",
            "message": f"{what} IS NOT AVAILABLE FOR {device.provider.replace('_', ' ')} IN THIS BUILD"}


async def _android_action(request: Request, row, device, action: str) -> dict:
    """Diagnostics for a Google TV / Android TV. Apps, Netflix and keyboard tests are not part of this
    phase and answer UNSUPPORTED instead of pretending."""
    db, manager = db_of(request), manager_of(request)
    if action in ("network", "network-connect"):
        console.add("NETWORK CHECK started", "info", row["room_name"])
        result = await android_provider.network_check(manager.android, row["ip"], device=device,
                                                      connect_test=(action == "network-connect"))
        _record_check(db, row, result)
        console.add(f"Network check: {result['state_label']}",
                    "ok" if result["state"] in ("paired", "controllable") else "warn", row["room_name"])
        return {"ok": True, "code": "OK", "message": result["state_label"], "diagnostics": result}
    if action == "ping":
        console.add("PING/CONNECT TEST started", "info", row["room_name"])
        try:
            res = await manager.dispatcher.run_isolated(device, "ping", device.connection_test)
        except Exception as exc:  # noqa: BLE001
            code, message = translate_error(exc, "ping")
            console.add(f"Connect test FAILED ({message})", "error", row["room_name"])
            db.update_device(row["id"], status="offline" if code == "OFFLINE" else row["status"])
            return {"ok": False, "code": code, "message": message}
        record_android(db, device)
        console.add(f"Connect test OK (TCP {res['scan_ms']} ms, connect {res['connect_ms']} ms)", "ok", row["room_name"])
        return {"ok": True, "code": "OK", "message": "CONNECTED", "scan_ms": res["scan_ms"],
                "connect_ms": res["connect_ms"], "method": res.get("method")}
    if action == "refresh":
        info = await manager.command(device, "info")
        apply_results(db, [info])
        if not info.ok:
            return {"ok": False, "code": info.code, "message": info.message}
        snap = info.data["snapshot"]
        fields = info_fields(snap["device"])
        fields["protocols"] = protocol_summary({"services": snap["protocols"]})
        db.update_device(row["id"], **fields)
        return {"ok": True, "code": "OK", "message": "INFO REFRESHED", "snapshot": snap,
                "device": db.get_device(row["id"])}
    if action == "home":
        r = await manager.command(device, "home")
        apply_results(db, [r])
        return {"ok": r.ok, "code": r.code, "message": r.message if not r.ok else "HOME SENT",
                "protocol": r.protocol}
    if action == "keyboard-focus":
        info = device.ime_info()
        return {"ok": True, "code": "OK", "focus": info["focus"], "ime_negotiated": info["ime_negotiated"],
                "message": {"ACTIVE": "TEXT FIELD ACTIVE", "INACTIVE": "TEXT FIELD INACTIVE"}.get(info["focus"], "TEXT FIELD STATUS UNKNOWN")}
    return _unsupported({"apps": "APP LIST", "netflix-launch": "APP LAUNCH"}.get(action, action.upper()), device)


IME_TEST_TEXT = "GOOGLE TV TEST"          # the only text the IME test ever sends


from app.providers import android_ime


def _ime_report(request: Request, row, device, since: int = 0, extra: dict | None = None) -> dict:
    from app.providers import android_ime
    from app.services.fleet import android_pairing
    pairing = (android_pairing(manager_of(request), row) or {}).get("state")
    info = device.ime_info()
    if pairing != "PAIRED":
        state = "NOT PAIRED"
    elif not info["remote_connected"]:
        state = "DISCONNECTED"
    elif info["ime_negotiated"] == "NO":
        state = "IME NOT NEGOTIATED"
    else:
        state = "READY"
    lt = info.get("last_text_send") or {}
    sent = lt.get("result") == "SUCCESS"
    causes = android_ime.classify(info, pairing_state=pairing, exception=lt.get("exception"), sent=sent,
                                  responded=bool(lt.get("tv_responded")), device_version=info.get("device_version"))
    out = {"ok": True, "text_input": "SUPPORTED", "detail": "Android TV Remote v2 IME", "state": state, "pairing_state": pairing,
           **info, "causes": causes, "timeline": device.ime_log.since(since), "timeline_seq": device.ime_log.seq,
           "levels": ["TEXT COMMAND SENT", "TV RESPONDED WITH IME TRAFFIC (not proof)", "TEXT VISUALLY VERIFIED (operator)"]}
    return {**out, **(extra or {})}


@router.get("/{device_id}/ime")
async def ime_diagnostics(device_id: int, request: Request, since: int = 0):
    """Google TV keyboard channel (Android TV Remote v2 IME). Local read of the live session: yes/no flags, counters, event TYPES.
    Never the text of any field and never anything that was typed."""
    row, device = device_or_404(request, device_id)
    if device.provider != ANDROID_TV:
        return {"ok": False, "code": "UNSUPPORTED", "message": "THIS DIAGNOSTIC IS FOR GOOGLE TV"}
    if not hasattr(device, "ime_log"):      # a simulated Google TV has no real keyboard channel to report on
        return {"ok": False, "code": "UNSUPPORTED", "message": "THIS DIAGNOSTIC NEEDS A REAL GOOGLE TV"}
    return _ime_report(request, row, device, since)


@router.post("/{device_id}/ime/listen")
async def ime_listen(device_id: int, request: Request):
    """Open (or keep) the authenticated Remote v2 session so the TV's IME messages are received while the engineer opens a text field."""
    row, device = device_or_404(request, device_id)
    if device.provider != ANDROID_TV:
        return {"ok": False, "code": "UNSUPPORTED", "message": "THIS DIAGNOSTIC IS FOR GOOGLE TV"}
    manager = manager_of(request)
    try:
        await manager.dispatcher.run_isolated(device, "ime_listen", device.ensure_connected)
    except Exception as exc:  # noqa: BLE001
        code, message = translate_error(exc, "ime_listen")
        device.ime_log.add("CONNECTION FAILED", f"{type(exc).__name__}")
        return _ime_report(request, row, device, 0) | {"ok": False, "code": code, "message": message}
    return _ime_report(request, row, device, 0) | {"message": "LISTENING"}


class ImeSendBody(BaseModel):
    experiment_seed_field_counter: bool = False      # ENGINEERING EXPERIMENT only: copy the show request's counter into the library first


class ImeObserveBody(BaseModel):
    item: str
    value: bool


IME_OBSERVATIONS = {
    "virtual_keyboard_message": "TV SHOWS 'USE KEYBOARD ON MOBILE DEVICE SCREEN'",
    "onscreen_keyboard_remains": "NORMAL ON-TV KEYBOARD STILL SHOWN",
}


@router.post("/{device_id}/ime/send-test")
async def ime_send_test(device_id: int, request: Request, body: ImeSendBody = ImeSendBody()):
    """SEND TEST TEXT: exactly 'GOOGLE TV TEST', through the provider's native androidtvremote2 send_text. Reports what was sent and which
    counters the library used, whether the TV produced IME traffic afterwards, and the A-J classification. 'OK' means the command was
    handed to the library - the operator confirms the television."""
    row, device = device_or_404(request, device_id)
    if device.provider != ANDROID_TV:
        return {"ok": False, "code": "UNSUPPORTED", "message": "THIS DIAGNOSTIC IS FOR GOOGLE TV"}
    manager = manager_of(request)
    try:
        res = await asyncio.wait_for(device.ime_test_send(IME_TEST_TEXT, seed_field_counter=body.experiment_seed_field_counter), 25)    # its own limit: it waits for IME state and watches for replies
    except Exception as exc:  # noqa: BLE001
        code, message = translate_error(exc, "ime_test")
        return _ime_report(request, row, device, 0) | {"ok": False, "code": code, "message": message, "sent": False,
                                                       "exception": type(exc).__name__}
    if res["sent"]:
        st = (res["after"].get("last_text_send") or {}).get("state")
        code, message = ("OK", "TEXT COMMAND SENT - THE PROTOCOL CANNOT CONFIRM IT. CHECK THE TELEVISION" if st != "PROTOCOL_ERROR"
                         else "TEXT COMMAND SENT BUT THE TV REPORTED AN ERROR OR CLOSED THE CONNECTION")
    elif res.get("reason"):
        code, message = "IME_NOT_READY", "IME SESSION NOT READY - " + android_ime.READY_TEXT.get(res["reason"], res["reason"]).upper() + ". NOTHING WAS SENT"
    else:
        code, message = "FAILED", "TEXT COMMAND NOT SENT"
    return _ime_report(request, row, device, 0) | {"ok": res["sent"], "code": code, "message": message, "sent": res["sent"],
                                                   "exception": res["exception"], "test_text": IME_TEST_TEXT, "send_state": (res["after"].get("last_text_send") or {}).get("state"),
                                                   "visual_confirmation_required": bool(res["sent"]),
                                                   "before": {k: res["before"].get(k) for k in ("ime_ready", "ime_ready_reason", "show_request_received", "text_field_status_received",
                                                                                "batch_edit_received", "library_counters", "focus")}}


class ImeConfirmBody(BaseModel):
    seen: bool


@router.post("/{device_id}/ime/observe")
async def ime_observe(device_id: int, body: ImeObserveBody, request: Request):
    """What the engineer sees on the TV about the keyboard mode (recorded in the timeline only)."""
    row, device = device_or_404(request, device_id)
    if device.provider != ANDROID_TV:
        return {"ok": False, "code": "UNSUPPORTED", "message": "THIS DIAGNOSTIC IS FOR GOOGLE TV"}
    label = IME_OBSERVATIONS.get(body.item)
    if label is None:
        raise ApiError(422, "BAD_REQUEST", "UNKNOWN OBSERVATION")
    device.ime_log.add("OPERATOR: " + label + (" - YES" if body.value else " - NO"), "operator observation of the television")
    return _ime_report(request, row, device, 0) | {"message": "RECORDED"}


@router.post("/{device_id}/ime/confirm")
async def ime_confirm(device_id: int, body: ImeConfirmBody, request: Request):
    """The engineer's own observation of the television: the only thing that makes it TEXT VISUALLY VERIFIED."""
    row, device = device_or_404(request, device_id)
    if device.provider != ANDROID_TV:
        return {"ok": False, "code": "UNSUPPORTED", "message": "THIS DIAGNOSTIC IS FOR GOOGLE TV"}
    device.ime_log.add("OPERATOR: TEXT VISUALLY VERIFIED" if body.seen else "OPERATOR: TEXT NOT VISIBLE ON THE TELEVISION",
                       "operator observation of the television")
    if device.last_text:
        device.last_text["visual"] = "VERIFIED" if body.seen else "NOT VISIBLE"
    return _ime_report(request, row, device, 0) | {"message": "RECORDED"}


class TransportRunBody(BaseModel):
    method: str
    text: str


class TransportVisibleBody(BaseModel):
    run: int
    seen: bool


def _transport_device(request: Request, device_id: int):
    row, device = device_or_404(request, device_id)
    if device.provider != ANDROID_TV:
        raise ApiError(422, "UNSUPPORTED", "THIS DIAGNOSTIC IS FOR GOOGLE TV")
    return row, device


@router.get("/{device_id}/ime/transport")
async def ime_transport(device_id: int, request: Request):
    """GOOGLE TV TEXT TRANSPORT TEST matrix (engineering): session / IME state / target / counters and one row per method."""
    from app.providers import android_transport
    row, device = _transport_device(request, device_id)
    if not hasattr(device, "ime_log"):
        return {"ok": False, "code": "UNSUPPORTED", "message": "THIS DIAGNOSTIC NEEDS A REAL GOOGLE TV"}
    return {"ok": True, "code": "OK", **android_transport.matrix(device)}


@router.post("/{device_id}/ime/transport/run")
async def ime_transport_run(device_id: int, body: TransportRunBody, request: Request):
    """Run ONE transport method once with an allow-listed engineering text. 'SENT' is a protocol status only; the visible result is recorded separately."""
    from app.providers import android_transport as tr
    row, device = _transport_device(request, device_id)
    if body.method not in tr.METHODS:
        raise ApiError(422, "BAD_REQUEST", "UNKNOWN METHOD")
    if body.text not in tr.ALLOWED_TEXTS:
        raise ApiError(422, "BAD_REQUEST", "ONLY THE ENGINEERING TEST TEXTS CAN BE SENT HERE")
    try:
        res = await asyncio.wait_for(tr.run(device, body.method, body.text), 40)
    except Exception as exc:  # noqa: BLE001
        code, message = translate_error(exc, "ime_transport")
        return {"ok": False, "code": code, "message": message, **tr.matrix(device)}
    ok = res["protocol"] == "SENT"
    return {"ok": ok, "code": "OK" if ok else (res.get("code") or "FAILED"), "run": res["run"], "result": res,
            "message": ("COMMAND SENT - CHECK THE TELEVISION, THEN RECORD WHAT YOU SAW" if ok else (res.get("detail") or "NOT SENT")),
            "visual_confirmation_required": ok, **tr.matrix(device)}


@router.post("/{device_id}/ime/transport/visible")
async def ime_transport_visible(device_id: int, body: TransportVisibleBody, request: Request):
    """[ TEXT APPEARED ] / [ NO TEXT ] for one run: VISIBLE PASS / VISIBLE FAIL, recorded apart from the protocol status."""
    from app.providers import android_transport as tr
    row, device = _transport_device(request, device_id)
    try:
        r = tr.mark_visible(device, body.run, body.seen)
    except tr.TransportRefused as exc:
        raise ApiError(404, "NOT_FOUND", exc.text)
    return {"ok": True, "code": "OK", "message": "RECORDED", "result": r, **tr.matrix(device)}


class TransportDefaultBody(BaseModel):
    method: str


class TransportProfileBody(BaseModel):
    profile: str


class TransportExternalBody(BaseModel):
    seen: bool


@router.post("/{device_id}/ime/transport/external")
async def ime_transport_external(device_id: int, body: TransportExternalBody, request: Request):
    """Record what the television showed when the independent reference implementation (Node, development tool) sent the test text."""
    from app.providers import android_transport as tr
    row, device = _transport_device(request, device_id)
    r = tr.record_external(device, body.seen)
    return {"ok": True, "code": "OK", "message": "RECORDED", "result": r, **tr.matrix(device)}


@router.post("/{device_id}/ime/transport/default")
async def ime_transport_default(device_id: int, body: TransportDefaultBody, request: Request):
    """Choose the text transport used by the product. Refused unless that transport has a recorded VISIBLE PASS on this TV in this session
    (native <- A, reference <- B2): protocol success is never enough."""
    from app.providers import android_text, android_transport as tr
    row, device = _transport_device(request, device_id)
    if body.method not in android_text.TRANSPORTS:
        raise ApiError(422, "BAD_REQUEST", "UNKNOWN TRANSPORT")
    need = {"native": "A", "reference": "B2", "session": "B6"}[body.method]
    if not tr.passed(device, need):
        raise ApiError(409, "NO_VISIBLE_PASS", f"TEST {need} HAS NO RECORDED VISIBLE PASS ON THIS TV - NOTHING WAS CHANGED")
    owner = device.owner
    owner.text_method = body.method
    android_text.save_choice(owner.choice_path, owner.text_method, owner.feature_profile)
    return {"ok": True, "code": "OK", "message": "TEXT TRANSPORT SET: " + body.method.upper(), **tr.matrix(device)}


@router.post("/{device_id}/ime/transport/profile")
async def ime_transport_profile(device_id: int, body: TransportProfileBody, request: Request):
    """Engineering: the Remote v2 FEATURE PROFILE offered to the TV (default = androidtvremote2, reference = the reference libraries' set incl. VOICE).
    Takes effect on a new session: the current one is closed and rebuilt."""
    from app.providers import android_text, android_transport as tr
    row, device = _transport_device(request, device_id)
    if body.profile not in android_text.PROFILES:
        raise ApiError(422, "BAD_REQUEST", "UNKNOWN PROFILE")
    owner = device.owner
    owner.feature_profile = body.profile
    android_text.save_choice(owner.choice_path, owner.text_method, owner.feature_profile)
    try:
        await asyncio.wait_for(device.reset_session(), 25)
    except Exception as exc:  # noqa: BLE001
        code, message = translate_error(exc, "ime_profile")
        return {"ok": False, "code": code, "message": message, **tr.matrix(device)}
    return {"ok": True, "code": "OK", "message": "FEATURE PROFILE SET: " + body.profile.upper() + " - SESSION REBUILT. OPEN THE TEXT FIELD AGAIN", **tr.matrix(device)}


@router.get("/{device_id}/keyboard-trace")
async def apple_keyboard_trace(device_id: int, request: Request):
    """APPLE TV KEYBOARD TRACE (pyatv Companion): connected, text focus state, availability of TextGet / TextSet / TextAppend / TextClear."""
    row, device = device_or_404(request, device_id)
    if device.provider == ANDROID_TV:
        return {"ok": False, "code": "UNSUPPORTED", "message": "THIS TRACE IS FOR APPLE TV - USE THE GOOGLE TV IME TRACE"}
    manager = manager_of(request)
    try:
        t = await manager.dispatcher.run_isolated(device, "keyboard_trace", device.keyboard_trace)
    except Exception as exc:  # noqa: BLE001
        code, message = translate_error(exc, "keyboard_trace")
        return {"ok": False, "code": code, "message": message}
    focus = {"Focused": "ACTIVE", "Unfocused": "NOT ACTIVE"}.get(t["text_focus_state"], "UNKNOWN")
    return {"ok": True, "focus": focus, **t,
            "note": "TextFocusState is event-driven and can be stale; text_get is the reliable probe. Nothing here reads the field's text."}


KEYBOARD_TESTS = ("focus", "get", "clear", "append", "set")


def _step(name, r, **extra):
    return {"name": name, "ok": bool(r.ok), "code": r.code, "message": "SUCCESS" if r.ok else r.message,
            "ms": r.duration_ms, "protocol": r.protocol, **extra}


@router.post("/{device_id}/keyboard/{test}")
async def keyboard_test(device_id: int, test: str, request: Request):
    """KEYBOARD DIAGNOSTICS: each pyatv text operation on its own, with an exact result.

    pyatv 0.18.0 facts this relies on: text_get returns None when no text field is focused, and
    text_set / text_append / text_clear then silently do nothing (no exception). So every test
    first reads the field; with no focused field it reports NO FOCUSED FIELD instead of a false
    SUCCESS. Writes use only the fixed test string; the field content is never returned or logged -
    only its length and whether it matches."""
    if test not in KEYBOARD_TESTS:
        raise ApiError(404, "NOT_FOUND", "UNKNOWN KEYBOARD TEST")
    db, manager = db_of(request), manager_of(request)
    row, device = device_or_404(request, device_id)
    if device.provider == ANDROID_TV:
        return _unsupported("KEYBOARD INPUT", device) | {"test": test, "steps": [], "focus": "UNKNOWN"}
    name, text = row["room_name"], config.NETFLIX_TEST_TEXT
    out = {"test": test, "steps": [], "test_text": text}

    focus = await manager.command(device, "focus_state")
    raw = (focus.data or {}).get("focus") if focus.ok else None
    out["focus_reported"] = {"Focused": "FOCUSED", "Unfocused": "NOT FOCUSED"}.get(raw or "", "UNKNOWN")
    out["steps"].append(_step("text_focus_state (event-driven, can be stale)", focus, focus=out["focus_reported"]))
    if test == "focus" and not focus.ok:
        out.update(ok=False, code=focus.code, message=focus.message, focus="UNKNOWN")
        return out

    before = await manager.command(device, "text_get")
    apply_results(db, [before])
    if not before.ok:
        out["steps"].append(_step("text_get", before))
        out.update(ok=False, code=before.code, message=before.message, focus="UNKNOWN")
        console.add(f"Keyboard {test}: text_get FAILED ({before.code})", "error", name)
        return out
    current = before.data.get("text")
    field = current is not None
    out["focus"] = "FOCUSED" if field else "NOT FOCUSED"
    out["field_present"], out["length"] = field, (len(current) if field else None)
    out["steps"].append(_step("text_get", before, field_present=field, length=out["length"]))

    if test in ("focus", "get"):
        out.update(ok=True, code="OK" if field else "NO_FIELD",
                   message=("TEXT FIELD FOCUSED - " + (f"{out['length']} CHARACTERS" if test == "get" else "READY") if field
                            else "NO FOCUSED TEXT FIELD ON THE APPLE TV - OPEN ONE (SEARCH BOX) FIRST"))
        console.add(f"Keyboard {test}: {out['message']}", "ok" if field else "warn", name)
        return out
    if not field:
        # sending now would be accepted by pyatv and do nothing: say so instead of a false SUCCESS
        out.update(ok=False, code="NO_FIELD",
                   message="NO FOCUSED TEXT FIELD - NOTHING WAS SENT. OPEN A TEXT FIELD ON THE APPLE TV (SEARCH BOX) AND RETRY")
        console.add(f"Keyboard {test}: no focused field, not sent", "warn", name)
        return out

    cmd = {"clear": ("text_clear", {}), "append": ("text_append", {"text": text}), "set": ("text_set", {"text": text})}[test]
    op = await manager.command(device, cmd[0], cmd[1])
    apply_results(db, [op])
    out["steps"].append(_step(cmd[0], op))
    if not op.ok:
        out.update(ok=False, code=op.code, message=op.message)
        console.add(f"Keyboard {test}: {cmd[0]} FAILED ({op.code})", "error", name)
        return out

    after = await manager.command(device, "text_get")
    now = (after.data or {}).get("text") if after.ok else None
    out["steps"].append(_step("text_get (read-back)", after, length=len(now) if now is not None else None))
    if now is None:
        out.update(ok=False, code="NO_READBACK", message="COMMAND ACCEPTED BUT THE FIELD COULD NOT BE READ BACK - CONFIRM ON SCREEN")
    else:
        expected = {"clear": "", "set": text, "append": current + text}[test]
        match = now == expected
        out.update(verified=True, match=match, length=len(now), expected_length=len(expected))
        out.update(ok=match, code="OK" if match else "MISMATCH",
                   message=(f"{cmd[0].upper()} VERIFIED BY READ-BACK" if match
                            else f"{cmd[0].upper()} ACCEPTED BUT THE FIELD DOES NOT MATCH (EXPECTED {len(expected)} CHARACTERS, FOUND {len(now)})"))
    console.add(f"Keyboard {test}: {out['message']}", "ok" if out["ok"] else "warn", name)
    return out


@router.post("/{device_id}/{action}")
async def run_action(device_id: int, action: str, request: Request):
    if action not in ACTIONS:
        raise ApiError(404, "NOT_FOUND", "UNKNOWN DIAGNOSTIC ACTION")
    db, manager = db_of(request), manager_of(request)
    row, device = device_or_404(request, device_id)
    if device.provider == ANDROID_TV:
        return await _android_action(request, row, device, action)

    if action in ("network", "network-connect"):
        console.add("NETWORK CHECK started", "info", row["room_name"])
        result = await run_network_check(manager, row["ip"], device=device, multicast=True,
                                         connect_test=(action == "network-connect"),
                                         on_step=lambda s: console.add(s, "info", row["room_name"]))
        _record_check(db, row, result)
        console.add(f"Network check: {result['state_label']}",
                    "ok" if result["state"] in ("paired", "controllable") else "warn", row["room_name"])
        return {"ok": True, "code": "OK", "message": result["state_label"], "diagnostics": result}

    if action == "ping":
        console.add("PING/CONNECT TEST started", "info", row["room_name"])
        try:
            res = await manager.dispatcher.run_isolated(device, "ping", device.connection_test)
        except Exception as exc:  # noqa: BLE001
            code, message = translate_error(exc, "ping")
            console.add(f"Connect test FAILED ({message})", "error", row["room_name"])
            db.update_device(device_id, status="offline" if code == "OFFLINE" else row["status"])
            return {"ok": False, "code": code, "message": message}
        apply_conf(db, row, res["device"])
        console.add(f"Connect test OK (scan {res['scan_ms']} ms, connect {res['connect_ms']} ms)",
                    "ok", row["room_name"])
        return {"ok": True, "code": "OK", "message": "CONNECTED", "scan_ms": res["scan_ms"],
                "connect_ms": res["connect_ms"], "method": res.get("method")}

    if action == "refresh":
        info = await manager.command(device, "info")
        apply_results(db, [info])
        if not info.ok:
            return {"ok": False, "code": info.code, "message": info.message}
        snap = info.data["snapshot"]
        fields = info_fields(snap["device"])
        fields["protocols"] = protocol_summary({"services": snap["protocols"]})
        db.update_device(device_id, **fields)
        return {"ok": True, "code": "OK", "message": "INFO REFRESHED", "snapshot": snap,
                "device": db.get_device(device_id)}

    if action == "apps":
        r = await manager.command(device, "app_list")
        apply_results(db, [r])
        if not r.ok:
            return {"ok": False, "code": r.code, "message": r.message}
        apps = r.data["apps"]
        found, near = nt.find_netflix(apps)
        console.add(f"{len(apps)} apps; Netflix {'found' if found else 'NOT found'}",
                    "ok" if found else "warn", row["room_name"])
        return {"ok": True, "code": "OK", "message": f"{len(apps)} APPLICATIONS", "apps": apps,
                "netflix_found": found is not None}

    if action == "home":
        r = await manager.command(device, "home")
        apply_results(db, [r])
        return {"ok": r.ok, "code": r.code, "message": r.message if not r.ok else "HOME SENT",
                "protocol": r.protocol}

    if action == "netflix-launch":
        r = await manager.launch_app(device, nt.NETFLIX_BUNDLE_ID)
        apply_results(db, [r])
        return {"ok": r.ok, "code": r.code, "protocol": r.protocol,
                "message": ("LAUNCH COMMAND ACCEPTED - CONFIRM VISUALLY" if r.ok else r.message)}

    # keyboard-focus
    r = await manager.command(device, "focus_state")
    apply_results(db, [r])
    if not r.ok:
        return {"ok": False, "code": r.code, "message": r.message, "focus": "UNKNOWN"}
    raw = r.data.get("focus")
    label = {"Focused": "FOCUSED", "Unfocused": "NOT FOCUSED"}.get(raw or "", "UNKNOWN")
    console.add(f"Keyboard focus: {label}", "ok" if label == "FOCUSED" else "warn", row["room_name"])
    return {"ok": True, "code": "OK", "message": f"KEYBOARD FOCUS: {label}", "focus": label}
