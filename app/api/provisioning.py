"""Application provisioning API (0.9.0, Phase 1: framework + research).

No endpoint here ever returns a password, and none sends one to a device. The password is accepted ONCE (PUT account),
handed to the encrypted vault and dropped; afterwards the API only says `credentials_configured: true`.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, SecretStr

from app.api.deps import ApiError, db_of, manager_of
from app.provisioning import research
from app.provisioning.base import AppInfo
from app.provisioning.capabilities import matrix
from app.provisioning.engine import MAX_CONCURRENCY, Operation, clamp_concurrency
from app.provisioning.handle import DeviceHandle
from app.provisioning.model import SCREEN_CHOICES, SCREEN_OPTIONS, EvidenceLevel, InvalidTransition, RunStatus
from app.provisioning.netflix import clean_code
from app.provisioning.service import CATALOGUE, ProvisioningService
from app.providers.base import ANDROID_TV, APPLE_TV, PLATFORM_SHORT, capabilities_for
from app.services import redaction
from app.services.secrets import SecretStoreError
from app.services.vault import VaultUnavailable, mask_account

router = APIRouter(prefix="/api/provisioning")
OPERATOR_LEVELS = {"HARDWARE_TESTED", "UNSUPPORTED", "UNKNOWN"}
STATUS_WORDS = {s.value for s in RunStatus}


def svc(request: Request) -> ProvisioningService:
    return request.app.state.provisioning


def _entry(app_id: str) -> Dict[str, Any]:
    for e in CATALOGUE:
        if e["id"] == app_id:
            return e
    raise ApiError(404, "NOT_FOUND", "UNKNOWN APPLICATION")


def _implemented(app_id: str) -> Dict[str, Any]:
    e = _entry(app_id)
    if not e["implemented"]:
        raise ApiError(409, "NOT_IMPLEMENTED", f"{e['name'].upper()} PROVISIONING IS NOT IMPLEMENTED")
    return e


class AccountBody(BaseModel):
    username: str = Field(min_length=1, max_length=254)
    password: SecretStr = Field(min_length=1, max_length=256)


class TargetBody(BaseModel):
    app_id: str
    mode: str = "selected"                       # selected | group | all
    device_ids: List[int] = []
    group_ids: List[int] = []
    concurrency: Optional[int] = None            # None = automatic


class AnswerBody(BaseModel):
    answer: str
    code: Optional[str] = Field(default=None, max_length=32)
    expires_minutes: Optional[int] = Field(default=None, ge=1, le=240)


class ProfileBody(BaseModel):
    profile_name: str = Field(max_length=60)


class EvidenceBody(BaseModel):
    provider: str
    feature: str = Field(max_length=60)
    level: str
    note: str = Field(min_length=3, max_length=300)
    app_id: str = "*"
    device_model: str = Field(default="", max_length=80)


class SettingsBody(BaseModel):
    concurrency: Optional[int] = None


class TextTestBody(BaseModel):
    mode: str = "native"


class ConfirmBody(BaseModel):
    mode: str = "native"
    seen: bool
    note: str = Field(default="", max_length=300)


class ObserveBody(BaseModel):
    screen: str


def _clean_credential(s: str, what: str) -> str:
    if any(ord(c) < 32 for c in s):
        raise ApiError(422, "BAD_REQUEST", f"{what} CONTAINS INVALID CHARACTERS")
    return s


# ------------------------------------------------------------------------ catalogue / accounts
@router.get("/applications")
async def applications(request: Request):
    s, db = svc(request), db_of(request)
    devices = db.list_devices()
    out = []
    for e in CATALOGUE:
        acct = db.get_account(e["id"])
        statuses = {r["device_id"]: r["state"] for r in db.list_prov_status(e["id"])} if e["implemented"] else {}
        out.append({**e, "credentials_configured": bool(acct), "account_hint": acct["account_hint"] if acct else None,
                    "verified_state": acct["verified_state"] if acct else "NOT_CONFIGURED",
                    "provisioned": sum(1 for d in devices if statuses.get(d["id"]) == "PROVISIONED"), "devices": len(devices),
                    "notes": s.provisioners[e["id"]].notes if e["implemented"] else "Not implemented."})
    return {"applications": out,
            "vault": {"available": s.vault.available, "kind": s.vault.kind, "reason": "" if s.vault.available else s.vault.reason},
            "credential_entry_enabled": False,
            "note": "Credentials are CONFIGURED, never VERIFIED, until a supported provisioning workflow succeeds. "
                    "In this build no credential is sent to any device."}


@router.put("/accounts/{app_id}")
async def save_account(app_id: str, body: AccountBody, request: Request):
    _implemented(app_id)
    s, db = svc(request), db_of(request)
    if not s.vault.available:
        raise ApiError(503, "VAULT_UNAVAILABLE", "SECURE CREDENTIAL STORAGE (WINDOWS DPAPI OR MACOS KEYCHAIN) IS NOT AVAILABLE ON THIS COMPUTER. NOTHING WAS SAVED.")
    user = _clean_credential(body.username.strip(), "E-MAIL")
    pw = body.password.get_secret_value()
    _clean_credential(pw, "PASSWORD")
    h1, h2 = redaction.registry.add(user), redaction.registry.add(pw)         # keep both out of any log line while handled
    try:
        ref = s.vault.save(app_id, user, pw)
    except (SecretStoreError, VaultUnavailable) as exc:
        raise ApiError(500, "VAULT_ERROR", "THE CREDENTIAL COULD NOT BE STORED SECURELY. NOTHING WAS SAVED.") from None
    finally:
        pw = ""
        redaction.registry.remove(h1)
        redaction.registry.remove(h2)
    db.save_account(app_id, ref, mask_account(user))
    return {"ok": True, "app_id": app_id, "credentials_configured": True, "account_hint": mask_account(user),
            "verified_state": "CONFIGURED"}


@router.delete("/accounts/{app_id}")
async def delete_account(app_id: str, request: Request):
    _entry(app_id)
    s, db = svc(request), db_of(request)
    s.vault.delete(app_id)
    removed = db.delete_account(app_id)
    return {"ok": True, "removed": removed, "credentials_configured": False}


# ------------------------------------------------------------------------ targets and operations
def _resolve(request: Request, body: TargetBody) -> Dict[str, Any]:
    db = db_of(request)
    _implemented(body.app_id)
    s = svc(request)
    rows = {d["id"]: d for d in db.list_devices()}
    if body.mode == "all":
        ids = list(rows)
    else:
        ids = list(body.device_ids) + db.devices_in_groups(body.group_ids)
        if body.mode == "group" and not body.group_ids:
            raise ApiError(422, "BAD_REQUEST", "CHOOSE A GROUP")
        if body.mode == "selected" and not body.device_ids:
            raise ApiError(422, "BAD_REQUEST", "CHOOSE AT LEAST ONE DEVICE")
    ids = [i for i in dict.fromkeys(ids) if i in rows]
    prov = s.provisioners[body.app_id]
    ok, skipped = [], []
    for i in ids:
        (ok if prov.strategy_for(rows[i]["provider"]) is not None else skipped).append(i)
    by = {APPLE_TV: 0, ANDROID_TV: 0}
    for i in ok:
        by[rows[i]["provider"]] = by.get(rows[i]["provider"], 0) + 1
    return {"device_ids": ok, "skipped": skipped, "total": len(ok),
            "by_platform": [{"provider": p, "label": PLATFORM_SHORT[p], "count": n} for p, n in by.items()]}


@router.post("/targets")
async def preview_targets(body: TargetBody, request: Request):
    t = _resolve(request, body)
    return {"total": t["total"], "by_platform": t["by_platform"], "skipped": len(t["skipped"]),
            "concurrency": "AUTOMATIC", "default_concurrency": svc(request).engine.default_concurrency}


@router.post("/operations")
async def start_operation(body: TargetBody, request: Request):
    t = _resolve(request, body)
    if not t["device_ids"]:
        raise ApiError(422, "NO_TARGETS", "NO COMPATIBLE DEVICES IN THE SELECTION")
    op = svc(request).engine.start(body.app_id, t["device_ids"], body.concurrency)
    return {"ok": True, "operation": op.snapshot()}


def _op(request: Request, op_id: int) -> Operation:
    op = svc(request).engine.get(op_id)
    if op is None:
        raise ApiError(404, "NOT_FOUND", "OPERATION NOT FOUND")
    return op


@router.get("/operations/latest")
async def latest_operation(request: Request, app_id: Optional[str] = None):
    op = svc(request).engine.latest(app_id)
    return {"operation": op.snapshot() if op else None}


@router.get("/operations/{op_id}")
async def get_operation(op_id: int, request: Request):
    return {"operation": _op(request, op_id).snapshot()}


@router.post("/operations/{op_id}/pause")
async def pause(op_id: int, request: Request):
    op = _op(request, op_id)
    svc(request).engine.pause(op)
    return {"ok": True, "operation": op.snapshot()}


@router.post("/operations/{op_id}/resume")
async def resume(op_id: int, request: Request):
    op = _op(request, op_id)
    svc(request).engine.resume(op)
    return {"ok": True, "operation": op.snapshot()}


@router.post("/operations/{op_id}/cancel")
async def cancel(op_id: int, request: Request):
    op = _op(request, op_id)
    await svc(request).engine.cancel(op)
    return {"ok": True, "operation": op.snapshot()}


@router.post("/operations/{op_id}/retry-failed")
async def retry_failed(op_id: int, request: Request):
    op = _op(request, op_id)
    n = svc(request).engine.retry_failed(op)
    return {"ok": True, "requeued": n, "operation": op.snapshot()}


@router.post("/operations/{op_id}/devices/{device_id}/answer")
async def answer(op_id: int, device_id: int, body: AnswerBody, request: Request):
    """The operator's answer to a checkpoint: what the television shows, or the activation code it displays."""
    s, op = svc(request), _op(request, op_id)
    ans = body.answer.strip().upper().replace(" ", "_")
    data: Dict[str, Any] = {}
    if ans == "CODE":
        try:
            data["code"] = clean_code(body.code)
            if body.expires_minutes:
                data["expires_minutes"] = body.expires_minutes
        except ValueError as exc:
            raise ApiError(422, "BAD_REQUEST", str(exc).upper()) from None
    elif ans not in SCREEN_OPTIONS:
        raise ApiError(422, "BAD_REQUEST", "UNKNOWN ANSWER")
    h = redaction.registry.add(data["code"]) if "code" in data else None
    try:
        run = s.engine.answer(op, device_id, ans, data)
    except KeyError:
        raise ApiError(404, "NOT_FOUND", "DEVICE IS NOT PART OF THIS OPERATION") from None
    except InvalidTransition as exc:
        raise ApiError(409, "CONFLICT", str(exc).upper()) from None
    finally:
        if h is not None:
            redaction.registry.remove(h)
    return {"ok": True, "device": run.to_dict()}


# ------------------------------------------------------------------------ status, profiles, methods, matrix
@router.get("/status/{app_id}")
async def status(app_id: str, request: Request):
    _entry(app_id)
    db = db_of(request)
    st = {r["device_id"]: r for r in db.list_prov_status(app_id)}
    acct = bool(db.get_account(app_id))
    rows = []
    for d in db.list_devices():
        r = st.get(d["id"])
        rows.append({"device_id": d["id"], "room_name": d["room_name"], "provider": d["provider"],
                     "platform": PLATFORM_SHORT.get(d["provider"], d["provider"]),
                     "state": r["state"] if r else ("UNKNOWN" if acct else "NOT_CONFIGURED"),
                     "last_attempt": r["last_attempt"] if r else None, "last_success": r["last_success"] if r else None,
                     "last_error_code": r["last_error_code"] if r else None, "confirmed_by": r["confirmed_by"] if r else None,
                     "last_known": True})
    return {"app_id": app_id, "live_verification": False, "devices": rows,
            "note": "LAST KNOWN: the controller cannot read whether an application is still signed in."}


@router.get("/profiles/{app_id}")
async def profiles(app_id: str, request: Request):
    _entry(app_id)
    db = db_of(request)
    maps = {m["group_id"]: m for m in db.list_profile_mappings(app_id)}
    return {"app_id": app_id, "applied": False,
            "note": "Profile names are stored only. Selecting a profile on a television is not automated in this build.",
            "groups": [{"group_id": g["id"], "group_name": g["name"], "profile_name": (maps.get(g["id"]) or {}).get("profile_name", "")}
                       for g in db.list_groups()]}


@router.put("/profiles/{app_id}/{group_id}")
async def set_profile(app_id: str, group_id: int, body: ProfileBody, request: Request):
    _implemented(app_id)
    db = db_of(request)
    if db.get_group(group_id) is None:
        raise ApiError(404, "NOT_FOUND", "GROUP NOT FOUND")
    name = body.profile_name.strip()
    if any(ord(c) < 32 for c in name):
        raise ApiError(422, "BAD_REQUEST", "INVALID PROFILE NAME")
    db.set_profile_mapping(app_id, group_id, name)
    return await profiles(app_id, request)


@router.get("/methods/{app_id}")
async def methods(app_id: str, request: Request):
    _implemented(app_id)
    s = svc(request)
    out = {}
    for prov in (APPLE_TV, ANDROID_TV):
        m = s.provisioners[app_id].methods(prov, s.evidence_level(prov))
        out[prov] = {k.value: {"state": v.state.value, "evidence": v.evidence.value, "note": v.note} for k, v in m.items()}
    return {"app_id": app_id, "methods": out}


@router.get("/matrix/{app_id}")
async def get_matrix(app_id: str, request: Request):
    _entry(app_id)
    return matrix(db_of(request).list_evidence(), app_id)


@router.post("/evidence")
async def record_evidence(body: EvidenceBody, request: Request):
    """Record a REAL-HARDWARE observation. This is the only way a feature becomes HARDWARE_TESTED."""
    if body.provider not in (APPLE_TV, ANDROID_TV):
        raise ApiError(422, "BAD_REQUEST", "UNKNOWN PLATFORM")
    if body.level not in OPERATOR_LEVELS:
        raise ApiError(422, "BAD_REQUEST", "AN OPERATOR CAN RECORD HARDWARE_TESTED, UNSUPPORTED OR UNKNOWN ONLY")
    from app.provisioning.capabilities import APP_FEATURES, LABEL
    known = set(LABEL) | {k for v in APP_FEATURES.values() for k, _ in v}
    if body.feature not in known:
        raise ApiError(422, "BAD_REQUEST", "UNKNOWN FEATURE")
    db_of(request).set_evidence(body.provider, body.app_id, body.feature, body.level, redaction.redact(body.note),
                                device_model=body.device_model)
    return matrix(db_of(request).list_evidence(), "netflix")


# ------------------------------------------------------------------------ settings
@router.get("/settings")
async def get_settings(request: Request):
    s = svc(request)
    return {"concurrency": s.engine.default_concurrency, "max_concurrency": MAX_CONCURRENCY}


@router.post("/settings")
async def set_settings(body: SettingsBody, request: Request):
    s = svc(request)
    if body.concurrency is not None:
        s.engine.default_concurrency = clamp_concurrency(body.concurrency)
        db_of(request).set_setting("provisioning_concurrency", str(s.engine.default_concurrency))
    return await get_settings(request)


# ------------------------------------------------------------------------ diagnostics
def _device(request: Request, device_id: int) -> Dict[str, Any]:
    d = db_of(request).get_device(device_id)
    if d is None:
        raise ApiError(404, "NOT_FOUND", "DEVICE NOT FOUND")
    return d


def _handle(request: Request, device: Dict[str, Any]) -> DeviceHandle:
    return DeviceHandle(device["id"], device["provider"], svc(request).driver)


def _state(level: str) -> str:
    """Matrix level -> the diagnostics vocabulary. UNKNOWN stays UNKNOWN; it is never reported as a failure."""
    return {"UNSUPPORTED": "UNAVAILABLE", "UNKNOWN": "UNKNOWN"}.get(level, "AVAILABLE")


@router.get("/diagnostics/{device_id}")
async def diagnostics(device_id: int, request: Request, app_id: str = "netflix"):
    _implemented(app_id)
    s, db, d = svc(request), db_of(request), _device(request, device_id)
    p = d["provider"]
    m = {r["feature"]: r[p] for r in matrix(db.list_evidence(), app_id)["rows"]}
    caps = capabilities_for(p)

    def row(key, label, feature, extra=""):
        c = m[feature]
        state = _state(c["level"])
        return {"key": key, "label": label, "state": state, "level": c["level"], "note": (extra + " " + c["note"]).strip()}

    launch = row("launch", "Application launch", "launch_app")
    cur = row("current_app", "Current application", "current_app")
    txt = row("text_input", "Text input", text_feature_for(p))
    focus = row("text_focus", "Text focus", "text_focus")
    focus["value"] = "UNKNOWN"
    prov = s.provisioners[app_id].methods(p, s.evidence_level(p))
    link = prov[next(k for k in prov if k.value == "ACCOUNT_LINK")]
    st = db.get_prov_status(device_id, app_id) or {}
    fields = [launch, cur, txt, focus, row("device_code", "Device-code extraction", "device_code_read"),
              row("qr", "QR payload extraction", "qr_payload_read"),
              {"key": "account_link", "label": "Supported account linking", "state": link.state.value, "level": link.evidence.value, "note": link.note},
              {"key": "last_state", "label": "Last provisioning state", "state": "AVAILABLE" if st else "UNKNOWN",
               "level": "LAST_KNOWN", "value": st.get("state", "UNKNOWN"), "note": f"Last attempt: {st.get('last_attempt') or 'never'}. The controller cannot verify the current state."}]
    return {"device": {"id": d["id"], "room_name": d["room_name"], "provider": p, "platform": PLATFORM_SHORT.get(p, p),
                       "model": d.get("model")},
            "app_id": app_id, "fields": fields, "screen_options": SCREEN_CHOICES}


def text_feature_for(provider: str) -> str:
    return research.text_feature(provider)


@router.post("/diagnostics/{device_id}/probe")
async def probe(device_id: int, request: Request, app_id: str = "netflix"):
    """Live reads of what the device can report right now. Read-only; unavailable answers are UNKNOWN, not failures."""
    _implemented(app_id)
    d = _device(request, device_id)
    h = _handle(request, d)
    cur, focus = await h.current_app(), await h.get_text_focus()
    return {"current_app": {"available": cur.available, "value": cur.value, "note": cur.note},
            "text_focus": {"available": focus.available, "value": focus.value or "UNKNOWN", "note": focus.note}}


@router.post("/text-test/{device_id}")
async def text_test(device_id: int, body: TextTestBody, request: Request):
    d = _device(request, device_id)
    if body.mode not in ("native", "netflix"):
        raise ApiError(422, "BAD_REQUEST", "MODE MUST BE native OR netflix")
    s = svc(request)
    if body.mode == "netflix":
        ev = {(e["provider"], e["feature"]): e for e in db_of(request).list_evidence() if e["app_id"] in ("*", "")}
        native = ev.get((d["provider"], research.text_feature(d["provider"])))
        if not native or native["level"] != "HARDWARE_TESTED":
            raise ApiError(409, "NATIVE_TEST_FIRST", "RUN AND CONFIRM THE NATIVE SEARCH TEST BEFORE THE NETFLIX TEST")
    h = _handle(request, d)
    result = await research.text_test(h, d["provider"], body.mode)
    result["latencies"] = [{"command": c, "ms": ms} for c, ms in h.latencies]
    return result


@router.post("/text-test/{device_id}/confirm")
async def text_test_confirm(device_id: int, body: ConfirmBody, request: Request):
    """The operator looked at the television. Only this raises (or lowers) the text-entry evidence."""
    d = _device(request, device_id)
    p, db = d["provider"], db_of(request)
    feature = research.text_feature(p)
    app = "netflix" if body.mode == "netflix" else "*"
    feat = "netflix_search_text" if body.mode == "netflix" else feature
    text = research.NETFLIX_TEXT if body.mode == "netflix" else (research.APPLE_TEXT if p == APPLE_TV else research.GOOGLE_TEXT)
    note = f"Operator {'saw' if body.seen else 'did not see'} '{text}' in the field. {redaction.redact(body.note)}".strip()
    db.set_evidence(p, app, feat, "HARDWARE_TESTED" if body.seen else "UNKNOWN", note, device_model=(d.get("model") or ""))
    db.add_observation(device_id, "netflix" if body.mode == "netflix" else "text-test", "text_entry", "SEEN" if body.seen else "NOT_SEEN", "operator")
    return {"ok": True, "feature": feat, "level": "HARDWARE_TESTED" if body.seen else "UNKNOWN"}


@router.post("/netflix-test/{device_id}")
async def netflix_test(device_id: int, request: Request):
    d, s, db = _device(request, device_id), svc(request), db_of(request)
    app = s.app_info("netflix")
    h = _handle(request, d)
    result = await research.netflix_test(h, d["provider"], app, db.list_evidence())
    for st in result["stages"]:
        db.add_observation(device_id, "netflix", "test_stage", f"{st['name'][:2].strip('. ')}:{st['state']}", "automatic")
    return result


@router.post("/netflix-test/{device_id}/observe")
async def netflix_observe(device_id: int, body: ObserveBody, request: Request):
    _device(request, device_id)
    screen = body.screen.strip().upper().replace(" ", "_")
    if screen not in SCREEN_OPTIONS:
        raise ApiError(422, "BAD_REQUEST", "UNKNOWN SCREEN")
    db_of(request).add_observation(device_id, "netflix", "screen", screen, "operator")
    return {"ok": True, "screen": screen}


@router.get("/report/{device_id}")
async def export_report(device_id: int, request: Request, app_id: str = "netflix"):
    _implemented(app_id)
    s, db, d = svc(request), db_of(request), _device(request, device_id)
    rep = research.build_export(db=db, device=d, app=s.app_info(app_id))
    rid = db.add_report(device_id, app_id, "EXPORT", json.dumps(rep))
    return JSONResponse(rep, headers={"Content-Disposition": f'attachment; filename="provisioning-diagnostic-{rid}.json"'})


@router.get("/codes/{app_id}")
async def codes(app_id: str, request: Request):
    """Activation codes the operator entered by hand (never read from a device). Only the association is shown."""
    _entry(app_id)
    rows = db_of(request).list_device_codes(app_id)
    return {"codes": [{"device_id": r["device_id"], "retrieval_method": r["retrieval_method"], "status": r["status"],
                       "created_at": r["created_at"], "has_code": bool(r["user_code"])} for r in rows]}
