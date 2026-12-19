"""Application accounts, assignments, readiness and central sign-in (0.13.0).

Nothing here returns a password, a user name or a secret reference: accounts are described by a friendly name, a masked
hint and `credentials_configured`. A credential is accepted once (create / update), handed to the encrypted vault and
dropped. Sign-in operations use the engine in `app/provisioning`, which types credentials only when every gate is open.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, SecretStr

from app.api.deps import ApiError, db_of
from app.provisioning import catalogue as cat
from app.provisioning.readiness_service import PLATFORM_SHORT
from app.provisioning.capabilities import level_of
from app.provisioning.model import AuthMethod
from app.services import redaction, roles
from app.services.secrets import SecretStoreError
from app.services.vault import VaultUnavailable, mask_account

router = APIRouter(prefix="/api/apps")


def _need(action: str) -> None:
    if roles.ENFORCED and not roles.allowed(roles.CURRENT_ROLE, action):
        raise ApiError(403, "FORBIDDEN", "THIS ROLE CANNOT DO THAT")


def svc(request: Request):
    return request.app.state.provisioning


def _clean(value: str, what: str) -> str:
    if any(ord(c) < 32 for c in value):
        raise ApiError(422, "BAD_REQUEST", f"{what} CONTAINS INVALID CHARACTERS")
    return value


def public_account(svc_, a: Dict[str, Any]) -> Dict[str, Any]:
    """The only shape of an account the browser ever receives. No reference, no user name, no password."""
    vault = svc_.vault
    ref = a["secret_ref"]
    if not ref:
        cred = "NONE"
    elif not vault.available:
        cred = "VAULT_UNAVAILABLE"
    elif not vault.has_ref(ref):
        cred = "UNREADABLE_HERE"          # e.g. restored from a backup made on another computer: DPAPI is machine/user bound
    else:
        cred = "OK"
    return {"id": a["id"], "app_id": a["app_id"], "display_name": a["display_name"], "username_hint": a["username_hint"],
            "credentials_configured": bool(ref), "credentials_state": cred, "auth_method": a["auth_method"],
            "profile_name": a["profile_name"], "notes": a["notes"], "assignment_count": a.get("assignment_count", 0)}


class AccountBody(BaseModel):
    app_id: Optional[str] = None
    display_name: Optional[str] = Field(default=None, max_length=80)
    auth_method: Optional[str] = None
    profile_name: Optional[str] = Field(default=None, max_length=60)
    notes: Optional[str] = Field(default=None, max_length=500)
    username: Optional[str] = Field(default=None, max_length=254)
    password: Optional[SecretStr] = Field(default=None, max_length=256)


class AssignBody(BaseModel):
    app_id: str
    scope_type: str
    scope_ids: List[int] = Field(min_length=1, max_length=500)
    account_id: int
    expected_profile: str = Field(default="", max_length=60)


class SignInBody(BaseModel):
    app_id: str
    device_ids: List[int] = []
    mode: str = "devices"                 # devices | missing
    account_id: Optional[int] = None
    concurrency: Optional[int] = None


class SettingsBody(BaseModel):
    credential_entry: Optional[bool] = None
    stale_days: Optional[int] = Field(default=None, ge=1, le=90)


def _store_credentials(request: Request, account_id: int, username: str, password: str) -> None:
    s = svc(request)
    if not s.vault.available:
        raise ApiError(503, "VAULT_UNAVAILABLE", "SECURE CREDENTIAL STORAGE (WINDOWS DPAPI OR MACOS KEYCHAIN) IS NOT AVAILABLE ON THIS COMPUTER. NOTHING WAS SAVED.")
    user = _clean(username.strip(), "USER NAME")
    _clean(password, "PASSWORD")
    h1, h2 = redaction.registry.add(user), redaction.registry.add(password)
    try:
        ref = s.vault.save_ref(s.vault.account_ref(account_id), user, password)
    except (SecretStoreError, VaultUnavailable):
        raise ApiError(500, "VAULT_ERROR", "THE CREDENTIAL COULD NOT BE STORED SECURELY. NOTHING WAS SAVED.") from None
    finally:
        redaction.registry.remove(h1)
        redaction.registry.remove(h2)
    db_of(request).appaccounts.set_secret(account_id, ref, mask_account(user))


def _app(app_id: str) -> Dict[str, Any]:
    e = cat.entry(app_id)
    if e is None:
        raise ApiError(404, "NOT_FOUND", "UNKNOWN APPLICATION")
    return e


# ---------------------------------------------------------------------------------------- overview
@router.get("/overview")
async def overview(request: Request):
    _need("apps.view")
    s, db = svc(request), db_of(request)
    st = db.get_settings()
    return {"applications": s.readiness.applications(),
            "vault": {"available": s.vault.available, "kind": s.vault.kind, "reason": "" if s.vault.available else s.vault.reason},
            "settings": {"credential_entry": st.get("provisioning_credential_entry") == "true", "stale_days": int(st.get("provisioning_stale_days") or 7),
                         "concurrency": s.engine.default_concurrency},
            "credential_gate": {p: _gate(s, p) for p in ("APPLE_TV", "ANDROID_TV")},
            "latest_operation": {a["id"]: (op.snapshot() if (op := s.engine.latest(a["id"])) else None) for a in cat.CATALOGUE}}


def _gate(s, provider: str) -> Dict[str, Any]:
    """Why the controller would or would not type credentials on this platform (independent of any one account)."""
    feature = "text_set" if provider == "APPLE_TV" else "text_append"
    level = level_of(s.db.list_evidence(), provider, feature)
    switch = s.db.get_settings().get("provisioning_credential_entry") == "true"
    return {"text_entry_evidence": level, "switch_on": switch, "vault": s.vault.available,
            "allowed": bool(switch and s.vault.available and level == "HARDWARE_TESTED")}


@router.post("/settings")
async def set_settings(body: SettingsBody, request: Request):
    _need("apps.accounts.manage")
    db = db_of(request)
    if body.credential_entry is not None:
        db.set_setting("provisioning_credential_entry", "true" if body.credential_entry else "false")
        db.fleet.audit("app_credential_entry", detail={"note": f"credential entry switched {'ON' if body.credential_entry else 'OFF'}"})
    if body.stale_days is not None:
        db.set_setting("provisioning_stale_days", str(body.stale_days))
    return await overview(request)


# ---------------------------------------------------------------------------------------- accounts
@router.post("/secret-test")
async def secret_test(request: Request):
    """Round-trip a random throw-away value through the secure store. No real credential is touched or returned."""
    _need("apps.accounts.manage")
    r = svc(request).vault.self_test()
    db_of(request).fleet.audit("secret_storage_test", detail={"note": "passed" if r["ok"] else "failed"})
    return r


@router.get("/accounts")
async def list_accounts(request: Request, app_id: Optional[str] = None):
    _need("apps.view")
    s = svc(request)
    return {"accounts": [public_account(s, a) for a in db_of(request).appaccounts.list_accounts(app_id)],
            "vault": {"available": s.vault.available, "reason": "" if s.vault.available else s.vault.reason},
            "auth_methods": [m.value for m in AuthMethod]}


@router.post("/accounts")
async def create_account(body: AccountBody, request: Request):
    _need("apps.accounts.manage")
    _app(body.app_id or "")
    db = db_of(request)
    if bool(body.username) != bool(body.password):
        raise ApiError(422, "BAD_REQUEST", "ENTER BOTH THE USER NAME AND THE PASSWORD, OR NEITHER")
    if body.username and not svc(request).vault.available:
        raise ApiError(503, "VAULT_UNAVAILABLE", "SECURE CREDENTIAL STORAGE (WINDOWS DPAPI OR MACOS KEYCHAIN) IS NOT AVAILABLE ON THIS COMPUTER. NOTHING WAS SAVED.")
    acc = db.appaccounts.create_account(body.app_id, body.display_name or "", auth_method=body.auth_method or "TEXT_CREDENTIALS",
                                        profile_name=body.profile_name or "", notes=body.notes or "")
    if body.username and body.password:
        try:
            _store_credentials(request, acc["id"], body.username, body.password.get_secret_value())
        except ApiError:
            db.appaccounts.delete_account(acc["id"])          # nothing half-saved
            raise
    db.fleet.audit("app_account_created", detail={"note": f"{body.app_id}: {acc['display_name']}"})
    return {"account": public_account(svc(request), db.appaccounts.get_account(acc["id"]))}


@router.put("/accounts/{account_id}")
async def update_account(account_id: int, body: AccountBody, request: Request):
    _need("apps.accounts.manage")
    db = db_of(request)
    if db.appaccounts.get_account(account_id) is None:
        raise ApiError(404, "NOT_FOUND", "ACCOUNT NOT FOUND")
    if bool(body.username) != bool(body.password):
        raise ApiError(422, "BAD_REQUEST", "ENTER BOTH THE USER NAME AND THE PASSWORD, OR NEITHER")
    db.appaccounts.update_account(account_id, display_name=body.display_name, auth_method=body.auth_method,
                                  profile_name=body.profile_name, notes=body.notes)
    if body.username and body.password:
        _store_credentials(request, account_id, body.username, body.password.get_secret_value())
        db.fleet.audit("app_account_credentials_replaced", detail={"note": f"account {account_id}"})
    return {"account": public_account(svc(request), db.appaccounts.get_account(account_id))}


@router.delete("/accounts/{account_id}")
async def delete_account(account_id: int, request: Request):
    _need("apps.accounts.manage")
    s, db = svc(request), db_of(request)
    gone = db.appaccounts.delete_account(account_id)
    if gone is None:
        raise ApiError(404, "NOT_FOUND", "ACCOUNT NOT FOUND")
    if gone["secret_ref"]:
        s.vault.delete_ref(gone["secret_ref"])
        legacy = db.get_account(gone["app_id"])
        if legacy and legacy["secret_ref"] == gone["secret_ref"]:
            db.delete_account(gone["app_id"])
    db.fleet.audit("app_account_deleted", detail={"note": f"{gone['app_id']}: {gone['display_name']}"})
    return {"ok": True}


# ---------------------------------------------------------------------------------------- assignments
@router.get("/assignments")
async def list_assignments(request: Request, app_id: Optional[str] = None, account_id: Optional[int] = None):
    _need("apps.view")
    return {"assignments": db_of(request).appaccounts.list_assignments(app_id, account_id)}


@router.put("/assignments")
async def assign(body: AssignBody, request: Request):
    _need("apps.assign")
    store = db_of(request).appaccounts
    for sid in dict.fromkeys(body.scope_ids):
        store.set_assignment(body.app_id, body.scope_type.upper(), sid, body.account_id, body.expected_profile)
    db_of(request).fleet.audit("app_assignment", detail={"note": f"{body.app_id} -> account {body.account_id} on {len(set(body.scope_ids))} {body.scope_type.lower()}(s)"})
    return {"assignments": store.list_assignments(body.app_id)}


@router.delete("/assignments")
async def unassign(app_id: str, scope_type: str, scope_id: int, request: Request):
    _need("apps.assign")
    if not db_of(request).appaccounts.remove_assignment(app_id, scope_type.upper(), scope_id):
        raise ApiError(404, "NOT_FOUND", "ASSIGNMENT NOT FOUND")
    return {"ok": True}


# ---------------------------------------------------------------------------------------- readiness
@router.get("/readiness")
async def readiness_matrix(request: Request, apps: Optional[str] = None, account_id: Optional[int] = None, group_id: Optional[int] = None,
                           location_id: Optional[int] = None, platform: Optional[str] = None, states: Optional[str] = None,
                           attention: bool = False, all_apps: bool = False):
    _need("apps.view")
    flt: Dict[str, Any] = {"account_id": account_id, "group_id": group_id, "location_id": location_id, "platform": platform,
                           "attention": attention, "all_apps": all_apps}
    if apps:
        flt["app_ids"] = [a for a in apps.split(",") if cat.entry(a)]
    if states:
        flt["states"] = [x for x in states.upper().split(",") if x]
    return svc(request).readiness.matrix(flt)


@router.get("/devices/{device_id}")
async def device_applications(device_id: int, request: Request):
    _need("apps.view")
    v = svc(request).readiness.device_view(device_id)
    if v is None:
        raise ApiError(404, "NOT_FOUND", "DEVICE NOT FOUND")
    d = db_of(request).get_device(device_id)
    v["paired"] = d.get("paired")
    return v


@router.post("/devices/{device_id}/refresh")
async def refresh_installed(device_id: int, request: Request):
    """Read the installed-application list where the platform offers one (Apple TV). Google TV cannot list apps: its
    cells stay UNKNOWN. An application whose technical id is unverified is recorded as installed when found, but is
    never recorded as NOT installed (a wrong id would read as a missing app)."""
    _need("apps.view")
    s, db = svc(request), db_of(request)
    d = db.get_device(device_id)
    if d is None:
        raise ApiError(404, "NOT_FOUND", "DEVICE NOT FOUND")
    if d["provider"] != "APPLE_TV":
        return {"ok": True, "checked": False, "reason": "GOOGLE TV CANNOT LIST INSTALLED APPLICATIONS", **await device_applications(device_id, request)}
    if d.get("paired") is False:
        raise ApiError(409, "NEEDS_PAIRING", "PAIR THIS DEVICE TO CONTINUE", {"device_id": device_id})
    r = await s.driver(device_id, "app_list", {})
    if not r["ok"]:
        raise ApiError(502, r["code"] or "DEVICE_ERROR", (r["message"] or "COULD NOT READ THE APPLICATION LIST").upper())
    have = {a.get("bundle_id") for a in (r["data"].get("apps") or [])}
    seen = 0
    for e in cat.CATALOGUE:
        bid = s.app_info(e["id"]).apple_id
        if not bid:
            continue
        if bid in have:
            s.readiness.record_installed(device_id, e["id"], True); seen += 1
        elif e["ids_verified"]:
            s.readiness.record_installed(device_id, e["id"], False)
    return {"ok": True, "checked": True, "applications_seen": seen, **await device_applications(device_id, request)}


def _check(key: str, label: str, state: str, note: str = "", value: str = "") -> Dict[str, Any]:
    return {"key": key, "label": label, "state": state, "note": note, "value": value}


@router.get("/devices/{device_id}/{app_id}/diagnostics")
async def app_diagnostics(device_id: int, app_id: str, request: Request):
    """Part 14: what this device can and cannot do for one application. Read-only; UNKNOWN is never reported as FAILED."""
    _need("apps.view")
    e = _app(app_id)
    s, db = svc(request), db_of(request)
    d = db.get_device(device_id)
    if d is None:
        raise ApiError(404, "NOT_FOUND", "DEVICE NOT FOUND")
    p = d["provider"]
    ev = db.list_evidence()
    lv = lambda f: level_of(ev, p, f)                                  # noqa: E731
    text_f = "text_set" if p == "APPLE_TV" else "text_append"
    acct = s.account_for(device_id, app_id)
    ok, why = s.credential_gate(p, acct)
    cell = [c for c in s.readiness.device_view(device_id)["applications"] if c["app_id"] == app_id]
    cell = cell[0] if cell else {}
    pair = d.get("paired")
    online = d.get("status") == "online"
    method = (acct or {}).get("auth_method") or "NOT ASSIGNED"
    src = (d.get("screen_config") or {}).get("mode") or "NONE"
    rows = [
        _check("connected", "Device connected", "PASS" if online else "UNKNOWN" if d.get("status") in (None, "unknown") else "FAIL", d.get("status") or ""),
        _check("paired", "Device paired", "PASS" if pair is not False else "FAIL", "" if pair is not False else "PAIR DEVICE TO CONTINUE"),
        _check("installed", "Application installed", {True: "PASS", False: "FAIL", None: "UNKNOWN"}[cell.get("installed")],
               "Google TV cannot list installed applications" if p == "ANDROID_TV" else ""),
        _check("launch", "Application launch", "AVAILABLE" if lv("launch_app") != "UNSUPPORTED" else "UNAVAILABLE", lv("launch_app")),
        _check("keyboard", "Keyboard service (same as the Keyboard page)", "AVAILABLE" if lv(text_f) not in ("UNSUPPORTED", "UNKNOWN") else "UNKNOWN", lv(text_f),
               "Confirm once with the text test on a real device before credential entry is allowed"),
        _check("text_focus", "Text focus detection", "AVAILABLE" if p == "APPLE_TV" else "UNAVAILABLE",
               "Apple TV reports keyboard focus" if p == "APPLE_TV" else "Google TV does not report focus: the operator confirms the field"),
        _check("auth_method", "Authentication method", "INFO", "", method.replace("_", " ")),
        _check("screen_source", "Screen source", "INFO", "", str(src).replace("_", " ")),
        _check("provisioning", "Provisioning capability", "AVAILABLE" if s.provisioners[app_id].strategy_for(p) else "UNAVAILABLE",
               "Assisted: the controller launches, the operator confirms what is displayed"),
        _check("credential_entry", "Typing credentials", "AVAILABLE" if ok else "BLOCKED", why),
        _check("verification", "Verification", "OPERATOR_ONLY",
               "The controller cannot read the application's sign-in state. A person confirms it, and the record says so."),
    ]
    return {"device": {"id": d["id"], "name": d["room_name"], "platform": PLATFORM_SHORT.get(p, p)},
            "app": {"id": app_id, "name": e["name"], "ids_verified": e["ids_verified"]}, "checks": rows,
            "state": cell.get("state"), "evidence": {"launch": lv("launch_app"), "text": lv(text_f)}}


@router.post("/devices/{device_id}/{app_id}/safe-test")
async def app_safe_test(device_id: int, app_id: str, request: Request):
    """Launch the application and read what the device will say. Uses NO credentials and types NOTHING."""
    _need("apps.signin")
    e = _app(app_id)
    s, db = svc(request), db_of(request)
    d = db.get_device(device_id)
    if d is None:
        raise ApiError(404, "NOT_FOUND", "DEVICE NOT FOUND")
    if d.get("paired") is False:
        raise ApiError(409, "NEEDS_PAIRING", "PAIR THIS DEVICE TO CONTINUE", {"device_id": device_id})
    from app.provisioning.handle import DeviceHandle
    h = DeviceHandle(device_id, d["provider"], s.driver)
    info = s.app_info(app_id)
    target = info.apple_id if d["provider"] == "APPLE_TV" else info.android_id
    stages = []
    state, note = "UNKNOWN", "No technical id for this platform"
    if target:
        try:
            await h.launch_app(target)
            state, note = "PASS", "The device accepted the launch command (it does not prove the application opened)"
        except Exception as exc:  # noqa: BLE001 - reported, never raised
            state, note = "FAIL", redaction.redact(str(exc))[:160]
    stages.append({"name": "Launch", "state": state, "note": note})
    cur, focus = await h.current_app(), await h.get_text_focus()
    stages.append({"name": "Foreground application", "state": "PASS" if cur.available and cur.value == target else "UNKNOWN", "note": cur.note or ""})
    stages.append({"name": "Text field focus", "state": "UNKNOWN" if not focus.available else str(focus.value or "UNKNOWN"), "note": focus.note or ""})
    db.fleet.audit("app_safe_test", detail={"note": f"{app_id} on device {device_id}"})
    return {"ok": True, "app": e["name"], "credentials_used": False, "typed": False, "stages": stages}


@router.post("/devices/{device_id}/{app_id}/observation")
async def record_observation(device_id: int, app_id: str, request: Request, state: str, installed: Optional[bool] = None):
    """The operator records what they SEE (signed out / signed in and usable / needs activation). Never inferred."""
    _need("apps.signin")
    _app(app_id)
    s = svc(request)
    if db_of(request).get_device(device_id) is None:
        raise ApiError(404, "NOT_FOUND", "DEVICE NOT FOUND")
    state = state.upper()
    if state == "VERIFIED":
        s.readiness.record_verified(device_id, app_id, "operator")
    elif state in ("SIGNED_OUT", "ACTIVATION_REQUIRED", "MFA_REQUIRED", "USER_ACTION"):
        s.readiness.record_observation(device_id, app_id, state, "operator")
    elif state != "NONE":
        raise ApiError(422, "BAD_REQUEST", "STATE MUST BE VERIFIED, SIGNED_OUT, ACTIVATION_REQUIRED, MFA_REQUIRED OR USER_ACTION")
    if installed is not None:
        s.readiness.record_installed(device_id, app_id, installed)
    return await device_applications(device_id, request)


# ---------------------------------------------------------------------------------------- sign-in / provision missing
@router.post("/sign-in")
async def sign_in(body: SignInBody, request: Request):
    _need("apps.signin")
    s, db = svc(request), db_of(request)
    _app(body.app_id)
    if body.app_id not in s.provisioners:
        raise ApiError(409, "NOT_IMPLEMENTED", "THIS APPLICATION HAS NO PROVISIONER")
    if body.mode == "missing":
        ids = s.readiness.missing(body.app_id, body.account_id, body.device_ids or None)
    else:
        if not body.device_ids:
            raise ApiError(422, "BAD_REQUEST", "CHOOSE AT LEAST ONE DEVICE")
        ids = list(dict.fromkeys(body.device_ids))
    ok, skipped = [], []
    for did in ids:
        d = db.get_device(did)
        if d is None:
            continue
        if d.get("paired") is False:
            if body.mode != "missing" and len(ids) == 1:
                raise ApiError(409, "NEEDS_PAIRING", "PAIR THIS DEVICE TO CONTINUE", {"device_id": did})
            skipped.append({"device_id": did, "name": d["room_name"], "reason": "NEEDS_PAIRING"})
            continue
        if s.provisioners[body.app_id].strategy_for(d["provider"]) is None:
            skipped.append({"device_id": did, "name": d["room_name"], "reason": "UNSUPPORTED_PLATFORM"})
            continue
        if not s.account_for(did, body.app_id) and body.mode == "missing":
            skipped.append({"device_id": did, "name": d["room_name"], "reason": "NO_ACCOUNT_ASSIGNED"})
            continue
        ok.append(did)
    if not ok:
        raise ApiError(422, "NO_TARGETS", "NO DEVICE NEEDS PROVISIONING" if body.mode == "missing" else "NO COMPATIBLE DEVICES IN THE SELECTION",
                       {"skipped": skipped})
    op = s.engine.start(body.app_id, ok, body.concurrency)
    db.fleet.audit("app_signin_started", detail={"note": f"{body.app_id}: {len(ok)} device(s), operation {op.id}"})
    return {"ok": True, "operation": op.snapshot(), "skipped": skipped}


# ---------------------------------------------------------------------------------------- history / catalogue
@router.get("/history")
async def history(request: Request, device_id: Optional[int] = None, app_id: Optional[str] = None, limit: int = 50):
    _need("apps.view")
    return {"history": db_of(request).appaccounts.list_history(device_id, app_id, limit)}


@router.get("/catalogue")
async def catalogue(request: Request):
    """Application x platform capability matrix. Levels come from recorded evidence; nothing is claimed that was not tested."""
    _need("apps.view")
    s = svc(request)
    ev = s.db.list_evidence()
    out = []
    for e in cat.CATALOGUE:
        prov = s.provisioners.get(e["id"])
        plats = {}
        for p in ("APPLE_TV", "ANDROID_TV"):
            tf = "text_set" if p == "APPLE_TV" else "text_append"
            m = prov.methods(p, s.evidence_level(p)) if prov else {}
            dc = m.get(AuthMethod.DEVICE_CODE)
            plats[p] = {"launch": level_of(ev, p, "launch_app"),
                        "installed_detection": "IMPLEMENTED" if (p == "APPLE_TV" and e["ids_verified"]) else ("UNSUPPORTED" if p == "ANDROID_TV" else "UNVERIFIED_ID"),
                        "text_entry": level_of(ev, p, tf),
                        "device_code": dc.evidence.value if dc else "UNKNOWN",
                        "typed_sign_in": "UNKNOWN",
                        "verification": "OPERATOR_ONLY",
                        "hardware_tested": False}
        out.append({"id": e["id"], "name": e["name"], "ids_verified": e["ids_verified"], "provisioner": getattr(prov, "status", "NONE"),
                    "notes": getattr(prov, "notes", ""), "platforms": plats})
    return {"applications": out}
