"""Research tooling for Phase 1: the text-input test, the Netflix provisioning test and the diagnostic report.

Everything here is a MEASUREMENT. A step reports what was observed, UNKNOWN when it could not be observed, and never
promotes a capability: only an operator's visual confirmation (recorded as evidence) can raise a feature to
HARDWARE_TESTED. No e-mail, password or activation code is sent, read or stored by any function in this module.
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from app import config
from app.providers.base import ANDROID_TV, APPLE_TV
from app.services.redaction import redact_obj

from .base import AppInfo
from .capabilities import DEFAULTS, matrix
from .handle import DeviceHandle, ObservationUnavailable, PrimitiveFailed

APPLE_TEXT = "APPLE TV TEST"
GOOGLE_TEXT = "GOOGLE TV TEST"
NETFLIX_TEXT = "NETFLIX TEST"
# Keys that must never appear anywhere in a report, whatever a future change puts in it.
REPORT_DROP = ("password", "passwd", "username", "user", "email", "token", "cookie", "secret", "credentials",
               "ip", "identifier", "user_code", "verification_uri", "verification_uri_complete", "pairing")


def _step(name: str, state: str, detail: str = "", ms: Optional[int] = None, **extra: Any) -> Dict[str, Any]:
    """state: PASS | FAIL | UNKNOWN | UNAVAILABLE | SKIPPED | OPERATOR. UNKNOWN is never FAIL."""
    return {"name": name, "state": state, "detail": detail, "ms": ms, **extra}


def text_feature(provider: str) -> str:
    return "text_set" if provider == APPLE_TV else "text_append"


async def text_test(handle: DeviceHandle, provider: str, mode: str) -> Dict[str, Any]:
    """Native tvOS / Google TV search-field test (mode 'native') or the Netflix search test (mode 'netflix').
    The operator has opened a search field first. Test strings only; credentials are never involved."""
    text = NETFLIX_TEXT if mode == "netflix" else (APPLE_TEXT if provider == APPLE_TV else GOOGLE_TEXT)
    steps: List[Dict[str, Any]] = []
    verified = False

    async def step(name, fn, ok_detail=""):
        t0 = time.monotonic()
        try:
            r = await fn()
        except ObservationUnavailable as exc:
            steps.append(_step(name, "UNAVAILABLE", str(exc), int((time.monotonic() - t0) * 1000)))
            return None, False
        except PrimitiveFailed as exc:
            steps.append(_step(name, "FAIL", f"{exc.code}: {exc.message}", int((time.monotonic() - t0) * 1000)))
            return None, False
        return r, True

    if provider == APPLE_TV:
        r, ok = await step("Text focus", handle.get_text_focus)
        if ok:
            focused = r.available and r.value == "FOCUSED"
            steps.append(_step("Text focus", "PASS" if focused else ("UNKNOWN" if not r.available else "FAIL"),
                               "A text field has keyboard focus" if focused else
                               (r.note or "No text field has focus: open the search field on the television first")))
            if not focused:
                return _result(provider, mode, text, steps, False, "Open a search field on the television, then run the test again.")
        else:
            return _result(provider, mode, text, steps, False, "")
        before, ok = await step("Read text (before)", handle.get_text)
        if ok:
            steps.append(_step("Read text (before)", "PASS" if before.available else "UNAVAILABLE", f"{len(before.value or '')} characters"))
        _, ok = await step("Clear text", handle.clear_text)
        if ok:
            steps.append(_step("Clear text", "PASS", "Command accepted"))
        _, ok = await step("Set text", lambda: handle.set_text(text))
        if ok:
            steps.append(_step("Set text", "PASS", "Command accepted (not yet verified)"))
        got, ok = await step("Read text (after)", handle.get_text)
        if ok:
            match = got.available and got.value == text
            verified = bool(match)
            steps.append(_step("Verify by reading back", "PASS" if match else "FAIL",
                               "The device reports the field holds the test string" if match else "The field does not hold the test string"))
    else:
        cur, ok = await step("Current application", handle.current_app)
        if ok:
            steps.append(_step("Current application", "PASS" if cur.available and cur.value else "UNKNOWN",
                               f"Reported foreground application: {cur.value}" if cur.value else (cur.note or "not reported")))
        steps.append(_step("Text focus", "UNKNOWN", "Google TV reports no text-focus state; the operator confirms a field is open"))
        _, ok = await step("Append text", lambda: handle.append_text(text))
        if ok:
            steps.append(_step("Append text", "PASS", "Command accepted by the library (delivery cannot be read back)"))
        steps.append(_step("Verify by reading back", "UNAVAILABLE", "androidtvremote2 cannot read the field's text"))
    note = "Look at the television: does the field show exactly the test text?" if any(s["name"] in ("Set text", "Append text") and s["state"] == "PASS" for s in steps) else ""
    return _result(provider, mode, text, steps, verified, note)


def _result(provider: str, mode: str, text: str, steps: list, verified: bool, note: str) -> Dict[str, Any]:
    ran = any(s["name"] in ("Set text", "Append text") and s["state"] == "PASS" for s in steps)
    return {"provider": provider, "mode": mode, "test_text": text, "steps": steps, "read_back_verified": verified,
            "awaiting_operator": ran, "operator_question": note, "evidence_feature": text_feature(provider),
            "note": "This test never changes a capability by itself: the operator's confirmation does."}


async def netflix_test(handle: DeviceHandle, provider: str, app: AppInfo, evidence_rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The eight-stage NETFLIX PROVISIONING TEST. No e-mail or password is transmitted at any stage."""
    stages: List[Dict[str, Any]] = []
    target = app.target_for(provider)

    async def run(name, fn):
        t0 = time.monotonic()
        try:
            r = await fn()
            return r, int((time.monotonic() - t0) * 1000), None
        except ObservationUnavailable as exc:
            return None, int((time.monotonic() - t0) * 1000), ("UNAVAILABLE", str(exc))
        except PrimitiveFailed as exc:
            return None, int((time.monotonic() - t0) * 1000), ("FAIL", f"{exc.code}: {exc.message}")

    # 1 connect (a harmless read that opens the session)
    _, ms, err = await run("connect", lambda: handle._ok("info"))
    stages.append(_step("1. Connect", err[0] if err else "PASS", err[1] if err else "Session open", ms))
    if err and err[0] == "FAIL":
        return _report(provider, app, stages, handle, evidence_rows, finished=False)
    # 2 launch
    if not target:
        stages.append(_step("2. Launch Netflix", "FAIL", "No application mapping for this platform"))
        return _report(provider, app, stages, handle, evidence_rows, finished=False)
    _, ms, err = await run("launch", lambda: handle.launch_app(target))
    stages.append(_step("2. Launch Netflix", err[0] if err else "PASS", err[1] if err else "Launch command handed to the device", ms))
    if err:
        return _report(provider, app, stages, handle, evidence_rows, finished=False)
    # 3 confirm that the launch command was accepted (acceptance is NOT proof of display)
    stages.append(_step("3. Launch command confirmed", "PASS", "The device accepted the command. This does not prove Netflix is on screen."))
    # 4 observable state
    cur, ms, err = await run("current_app", handle.current_app)
    if err or cur is None or not cur.available:
        stages.append(_step("4. Observable state", "UNAVAILABLE", (err[1] if err else (cur.note if cur else "")) or "This device cannot report the foreground application", ms))
    elif cur.value and cur.value == target:
        stages.append(_step("4. Observable state", "PASS", "The device reports Netflix in the foreground", ms))
    else:
        stages.append(_step("4. Observable state", "UNKNOWN", "The device reports a different or no foreground application: confirm on screen", ms))
    # 5 text-input capability (read from the matrix; focus observed where the platform allows)
    m = matrix(evidence_rows, "netflix")
    feat = {r["feature"]: r[provider] for r in m["rows"]}
    ti = feat[text_feature(provider)]
    focus = await handle.get_text_focus()
    stages.append(_step("5. Text-input capability", "PASS" if ti["level"] == "HARDWARE_TESTED" else ("UNAVAILABLE" if ti["level"] == "UNSUPPORTED" else "UNKNOWN"),
                        f"API level: {ti['level']}. Field focus now: {focus.value if focus.available else 'not observable'}. Netflix's own fields are not tested."))
    # 6 device-code exposure (static research finding, stated as such)
    dc = feat["device_code_read"]
    stages.append(_step("6. Device-code information", "UNAVAILABLE" if dc["level"] == "UNSUPPORTED" else "UNKNOWN",
                        "No supported interface exposes text shown by another application. The operator can enter the code manually.", source="research"))
    # 7 operator interaction
    stages.append(_step("7. Operator interaction", "OPERATOR", "Required: the operator confirms which Netflix screen is showing (checkpoint) and types any activation code."))
    # 8 report
    stages.append(_step("8. Diagnostic report", "PASS", "Generated; no e-mail, password or code is included."))
    return _report(provider, app, stages, handle, evidence_rows, finished=True)


def _report(provider: str, app: AppInfo, stages: list, handle: DeviceHandle, evidence_rows: list, *, finished: bool) -> Dict[str, Any]:
    return {"kind": "NETFLIX_PROVISIONING_TEST", "provider": provider, "application": app.name, "stages": stages,
            "finished": finished, "awaiting_operator": finished, "screen_options": ["NETFLIX HOME", "PROFILE PICKER", "SIGN IN", "ACTIVATION CODE", "ERROR", "OTHER"],
            "latencies": [{"command": c, "ms": ms} for c, ms in handle.latencies]}


def build_export(*, db: Any, device: Dict[str, Any], app: AppInfo, test_report: Optional[Dict[str, Any]] = None,
                 transitions: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """The EXPORT DIAGNOSTIC REPORT. Built from non-sensitive facts only, then redacted and stripped of any key that
    could carry a secret. Never contains: password, username, activation code or token, pairing secret, certificate
    key, DPAPI value, cookie, session token (and not the device's address or pairing identifier either)."""
    provider = device["provider"]
    evidence = db.list_evidence()
    m = matrix(evidence, app.app_id)
    caps = [{"feature": r["feature"], "label": r["label"], "level": r[provider]["level"], "note": r[provider]["note"],
             "source": r[provider]["source"], "device_model": r[provider].get("device_model", "")} for r in m["rows"]]
    status = db.get_prov_status(device["id"], app.app_id) or {}
    obs = [{"at": o["at"], "kind": o["kind"], "value": o["value"], "source": o["source"]}
           for o in db.list_observations(device["id"], app.app_id, 100)]
    out = {
        "report": "Streaming Device Fleet Controller - provisioning diagnostic",
        "app_version": config.PROJECT_VERSION, "provider": provider, "device_model": device.get("model"),
        "os_version": device.get("tvos_version"), "application": app.name,
        "generated_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(timespec="seconds"),
        "capabilities": caps,
        "last_known_status": {"state": status.get("state", "UNKNOWN"), "last_attempt": status.get("last_attempt"),
                              "last_success": status.get("last_success"), "last_error_code": status.get("last_error_code"),
                              "confirmed_by": status.get("confirmed_by"), "live_verification": False},
        "operator_observations": obs,
        "state_transitions": transitions or [],
        "test": test_report,
        "excluded": "No credentials, activation codes, tokens, pairing secrets, certificates, cookies or device addresses are included.",
    }
    return redact_obj(out, drop_keys=REPORT_DROP)
