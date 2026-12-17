"""0.9.0 application provisioning: state machine, engine (concurrency, cancellation, retry), account API and secrecy,
status, device-code model, manual activation code, capability matrix, profile mappings, text tests, reports, migration."""
import asyncio
import json
import sqlite3

import pytest

from app import config
from app.database import db as dbmod
from app.database.db import Database
from app.provisioning.base import AppInfo
from app.provisioning.capabilities import DEFAULTS, matrix
from app.provisioning.engine import MAX_CONCURRENCY, ProvisioningEngine, clamp_concurrency
from app.provisioning.model import (AuthMethod, DeviceCodeChallenge, InvalidTransition, MethodState, ProvState)
from app.provisioning.netflix import NetflixProvisioner, clean_code
from app.provisioning.statemachine import DeviceRun
from conftest import add_to_fleet
from test_android import add_tv, tv

S = ProvState
SECRET_PW = "Zx9-Very-Secret-pw"


# ------------------------------------------------------------------ state machine
def run():
    return DeviceRun(1, "Cabin", "APPLE_TV", "netflix")


def test_state_machine_happy_path_and_history():
    r = run()
    for s in (S.LAUNCHING_APP, S.WAITING_FOR_APP, S.DETECTING_AUTH_STATE, S.ALREADY_AUTHENTICATED, S.VERIFYING, S.SUCCESS):
        r.transition(s)
    assert r.terminal and [h.state for h in r.history][0] == "QUEUED" and r.history[-1].state == "SUCCESS"


def test_state_machine_refuses_to_skip_to_success():
    r = run()
    with pytest.raises(InvalidTransition):
        r.transition(S.SUCCESS)
    r.transition(S.LAUNCHING_APP)
    with pytest.raises(InvalidTransition):
        r.transition(S.SUCCESS)                      # a launch command that did not throw is not a success
    with pytest.raises(InvalidTransition):
        r.transition(S.ENTERING_PASSWORD)


def test_state_machine_terminal_states_only_leave_via_retry():
    r = run()
    r.transition(S.FAILED, "x", error_code="X")
    assert r.error_code == "X"
    with pytest.raises(InvalidTransition):
        r.transition(S.SUCCESS)
    r.transition(S.QUEUED)
    assert r.error_code is None
    ok = run()
    for s in (S.LAUNCHING_APP, S.WAITING_FOR_APP, S.DETECTING_AUTH_STATE, S.ALREADY_AUTHENTICATED, S.SUCCESS):
        ok.transition(s)
    with pytest.raises(InvalidTransition):
        ok.transition(S.QUEUED)                      # a success is never re-queued by retry


def test_all_required_states_exist():
    need = "QUEUED LAUNCHING_APP WAITING_FOR_APP DETECTING_AUTH_STATE ALREADY_AUTHENTICATED LOGIN_REQUIRED DETECTING_LOGIN_METHOD " \
           "WAITING_FOR_TEXT_FIELD ENTERING_USERNAME ENTERING_PASSWORD WAITING_FOR_DEVICE_CODE DEVICE_CODE_AVAILABLE " \
           "WAITING_FOR_AUTHORIZATION AUTHORIZING WAITING_FOR_PROFILE SELECTING_PROFILE VERIFYING SUCCESS REQUIRES_USER_ACTION " \
           "FAILED CANCELLED".split()
    assert set(need) == {s.value for s in S}


# ------------------------------------------------------------------ engine with a scripted executor
class Script:
    """Executor double: records calls, tracks peak concurrency, can fail or block per device."""

    def __init__(self):
        self.calls, self.now, self.peak = [], 0, 0
        self.fail = {}            # device_id -> code
        self.hold = None          # asyncio.Event: launch blocks until set
        self.data = {}

    async def __call__(self, device_id, command, params):
        self.calls.append((device_id, command, dict(params)))
        self.now += 1
        self.peak = max(self.peak, self.now)
        try:
            if command == "launch_app" and self.hold is not None:
                await self.hold.wait()
            await asyncio.sleep(0.01)
            if command == "launch_app" and device_id in self.fail:
                return {"ok": False, "code": self.fail[device_id], "message": "no", "data": {}}
            return {"ok": True, "code": "OK", "message": "SUCCESS", "data": self.data.get(command, {})}
        finally:
            self.now -= 1


def mk_engine(tmp_path, n, providers=None, **kw):
    db = Database(tmp_path / "e.db")
    db.init()
    ids = []
    for i in range(n):
        p = (providers or ["APPLE_TV"] * n)[i]
        ids.append(db.add_device(identifier=f"ID{i}", room_name=f"Room {i:02d}", ip=f"10.0.0.{i + 1}", provider=p)["id"])
    ex = Script()
    eng = ProvisioningEngine(db=db, provisioners={"netflix": NetflixProvisioner()}, executor=ex,
                             app_info=lambda a: AppInfo("netflix", "Netflix", "com.netflix.Netflix", "com.netflix.ninja"),
                             device_info=db.get_device, **kw)
    return db, ids, ex, eng


async def settle(op, eng, timeout=5.0):
    async def w():
        while op.state == "running":
            await asyncio.sleep(0.02)
    await asyncio.wait_for(w(), timeout)


def test_clamp_concurrency():
    assert clamp_concurrency(None) == 4 and clamp_concurrency(0) == 1 and clamp_concurrency(99) == MAX_CONCURRENCY
    assert clamp_concurrency("x") == 4 and clamp_concurrency(3) == 3


def test_engine_respects_concurrency_limit(tmp_path):
    async def go():
        db, ids, ex, eng = mk_engine(tmp_path, 12)
        op = eng.start("netflix", ids, 3)
        await settle(op, eng)
        assert op.concurrency == 3 and op.peak_running <= 3 and ex.peak <= 3
        assert op.state == "needs_attention"            # every device waits for the operator: nothing is faked as success
        assert all(r.state == S.REQUIRES_USER_ACTION for r in op.runs.values())
        assert op.snapshot()["summary"]["successful"] == 0
    asyncio.run(go())


def test_parked_devices_do_not_hold_worker_slots(tmp_path):
    async def go():
        db, ids, ex, eng = mk_engine(tmp_path, 9)
        op = eng.start("netflix", ids, 2)
        await settle(op, eng)
        assert len(op.runs) == 9 and all(r.parked for r in op.runs.values())      # all 9 got through a pool of 2
    asyncio.run(go())


def test_default_and_internal_concurrency_independent_of_command_limit(tmp_path):
    async def go():
        db, ids, ex, eng = mk_engine(tmp_path, 2, default_concurrency=5)
        assert eng.default_concurrency == 5 and eng.start("netflix", ids).concurrency == 5
    asyncio.run(go())


def test_launch_is_not_success_and_operator_checkpoint_completes(tmp_path):
    async def go():
        db, ids, ex, eng = mk_engine(tmp_path, 1)
        op = eng.start("netflix", ids)
        await settle(op, eng)
        r = op.runs[ids[0]]
        assert r.state == S.REQUIRES_USER_ACTION and r.checkpoint.kind == "SCREEN"
        assert ("launch_app" in [c[1] for c in ex.calls]) and ex.calls[0][2] == {"bundle_id": "com.netflix.Netflix"}
        assert db.get_prov_status(ids[0], "netflix")["state"] != "PROVISIONED"
        eng.answer(op, ids[0], "HOME")
        await asyncio.sleep(0.2)
        assert r.state == S.SUCCESS and r.verified_by == "operator"
        st = db.get_prov_status(ids[0], "netflix")
        assert st["state"] == "PROVISIONED" and st["confirmed_by"] == "operator" and st["last_success"]
    asyncio.run(go())


def test_answer_paths_sign_in_profile_error_and_code(tmp_path):
    async def go():
        db, ids, ex, eng = mk_engine(tmp_path, 4)
        op = eng.start("netflix", ids)
        await settle(op, eng)
        a, b, c, d = ids
        eng.answer(op, a, "PROFILE_PICKER"); eng.answer(op, b, "SIGN_IN"); eng.answer(op, c, "ERROR"); eng.answer(op, d, "ACTIVATION_CODE")
        await asyncio.sleep(0.3)
        assert op.runs[a].state == S.REQUIRES_USER_ACTION and db.get_prov_status(a, "netflix")["state"] == "PROFILE_REQUIRED"
        assert op.runs[b].state == S.REQUIRES_USER_ACTION and db.get_prov_status(b, "netflix")["state"] == "LOGIN_REQUIRED"
        assert op.runs[c].state == S.FAILED and op.runs[c].error_code == "OPERATOR_REPORTED_ERROR"
        assert op.runs[d].checkpoint.kind == "ACTIVATION_CODE"
        eng.answer(op, d, "CODE", {"code": "ab-12cd"})
        await asyncio.sleep(0.3)
        assert op.runs[d].state == S.REQUIRES_USER_ACTION and op.runs[d].state != S.SUCCESS
        codes = db.list_device_codes("netflix", d)
        assert len(codes) == 1 and codes[0]["user_code"] == "AB-12CD" and codes[0]["retrieval_method"] == "MANUAL_ENTRY"
        assert codes[0]["verification_uri"] is None and codes[0]["expires_at"] is None        # nothing is invented
        with pytest.raises(InvalidTransition):
            eng.answer(op, c, "HOME")                       # a failed device is not waiting for an answer
    asyncio.run(go())


def test_bad_activation_code_is_rejected():
    for bad in ("", "x", "a" * 40, "ab;rm -rf", None):
        with pytest.raises(ValueError):
            clean_code(bad)
    assert clean_code(" abcd-1234 ") == "ABCD-1234"


def test_failure_is_isolated_and_retry_requeues_only_failed(tmp_path):
    async def go():
        db, ids, ex, eng = mk_engine(tmp_path, 3)
        ex.fail[ids[1]] = "OFFLINE"
        op = eng.start("netflix", ids)
        await settle(op, eng)
        assert op.runs[ids[1]].state == S.FAILED and op.runs[ids[1]].error_code == "OFFLINE"
        assert op.runs[ids[0]].parked and op.runs[ids[2]].parked
        assert db.get_prov_status(ids[1], "netflix")["state"] == "FAILED" and db.get_prov_status(ids[1], "netflix")["last_error_code"] == "OFFLINE"
        ex.fail.clear()
        before = len([c for c in ex.calls if c[1] == "launch_app"])
        assert eng.retry_failed(op) == 1
        await settle(op, eng)
        assert len([c for c in ex.calls if c[1] == "launch_app"]) == before + 1       # only the failed device ran again
        assert op.runs[ids[1]].state == S.REQUIRES_USER_ACTION and op.runs[ids[1]].attempts == 2
        assert eng.retry_failed(op) == 0
    asyncio.run(go())


def test_retry_is_bounded(tmp_path):
    async def go():
        db, ids, ex, eng = mk_engine(tmp_path, 1)
        ex.fail[ids[0]] = "OFFLINE"
        op = eng.start("netflix", ids)
        await settle(op, eng)
        for _ in range(10):
            if not eng.retry_failed(op):
                break
            await settle(op, eng)
        assert op.runs[ids[0]].attempts == 5
    asyncio.run(go())


def test_cancel_stops_queued_and_running(tmp_path):
    async def go():
        db, ids, ex, eng = mk_engine(tmp_path, 8)
        ex.hold = asyncio.Event()
        op = eng.start("netflix", ids, 2)
        await asyncio.sleep(0.15)
        assert ex.now == 2
        await eng.cancel(op)
        assert op.state == "cancelled" and all(r.state == S.CANCELLED for r in op.runs.values())
        n = len(ex.calls)
        ex.hold.set()
        await asyncio.sleep(0.2)
        assert len(ex.calls) == n                      # nothing ran after the cancel
        assert db.get_prov_status(ids[0], "netflix")["state"] != "PROVISIONED"
    asyncio.run(go())


def test_pause_and_resume(tmp_path):
    async def go():
        db, ids, ex, eng = mk_engine(tmp_path, 6)
        op = eng.start("netflix", ids, 1)
        await asyncio.sleep(0.05)
        eng.pause(op)
        await asyncio.sleep(0.4)
        done_paused = sum(1 for r in op.runs.values() if r.parked)
        assert op.state == "paused" and done_paused < 6
        eng.resume(op)
        await settle(op, eng)
        assert all(r.parked for r in op.runs.values())
    asyncio.run(go())


def test_unsupported_platform_fails_cleanly(tmp_path):
    async def go():
        db, ids, ex, eng = mk_engine(tmp_path, 1)
        eng.provisioners["netflix"].strategy_for = lambda p: None
        op = eng.start("netflix", ids)
        await settle(op, eng)
        assert op.runs[ids[0]].state == S.FAILED and op.runs[ids[0]].error_code == "UNSUPPORTED_PLATFORM" and ex.calls == []
    asyncio.run(go())


def test_google_tv_without_current_app_asks_the_operator(tmp_path):
    async def go():
        db, ids, ex, eng = mk_engine(tmp_path, 1, providers=["ANDROID_TV"])
        op = eng.start("netflix", ids)
        await settle(op, eng)
        r = op.runs[ids[0]]
        assert r.state == S.REQUIRES_USER_ACTION
        assert ex.calls[0][2] == {"bundle_id": "com.netflix.ninja"}
        assert any(o["kind"] == "foreground_app" and o["value"] in ("NOT_OBSERVABLE", "MATCH", "NO_MATCH", "NOT_REPORTED") for o in db.list_observations(ids[0], "netflix"))
    asyncio.run(go())


def test_no_credential_is_ever_sent_to_a_device(tmp_path):
    async def go():
        db, ids, ex, eng = mk_engine(tmp_path, 3)
        op = eng.start("netflix", ids)
        await settle(op, eng)
        for i in ids:
            eng.answer(op, i, "SIGN_IN")
        await asyncio.sleep(0.3)
        assert {c[1] for c in ex.calls} <= {"launch_app", "current_app"}          # no text_* command, ever
    asyncio.run(go())


# ------------------------------------------------------------------ device-code model, methods, matrix
def test_device_code_model_allows_all_none():
    c = DeviceCodeChallenge(device_id=1, application_id="netflix")
    d = c.to_dict()
    assert d["user_code"] is None and d["verification_uri"] is None and d["verification_uri_complete"] is None
    assert d["expires_at"] is None and d["retrieval_method"] == "UNKNOWN"
    assert DeviceCodeChallenge(1, "netflix", user_code="ABCD").to_dict(include_code=False)["user_code"] is None


def test_methods_come_from_research_not_optimism():
    p = NetflixProvisioner()
    for prov in ("APPLE_TV", "ANDROID_TV"):
        m = p.methods(prov, lambda f: "SIMULATED")
        assert m[AuthMethod.DEVICE_CODE].state == MethodState.UNKNOWN
        assert m[AuthMethod.TEXT_CREDENTIALS].state == MethodState.UNKNOWN
        assert m[AuthMethod.ACCOUNT_LINK].state == MethodState.UNKNOWN
        assert m[AuthMethod.MANUAL_ASSISTED].state == MethodState.AVAILABLE and m[AuthMethod.MANUAL_ASSISTED].evidence.value == "SIMULATED"


def test_matrix_defaults_never_claim_hardware_and_evidence_overrides():
    for prov in DEFAULTS.values():
        assert all(v["level"] != "HARDWARE_TESTED" for v in prov.values())
    m = matrix([], "netflix")
    rows = {r["feature"]: r for r in m["rows"]}
    assert rows["device_code_read"]["APPLE_TV"]["level"] == "UNSUPPORTED" and rows["device_code_read"]["ANDROID_TV"]["level"] == "UNSUPPORTED"
    assert rows["current_app"]["APPLE_TV"]["level"] == "UNSUPPORTED"
    assert rows["netflix_search_text"]["APPLE_TV"]["level"] == "UNKNOWN"
    ev = [{"provider": "APPLE_TV", "app_id": "*", "feature": "text_set", "level": "HARDWARE_TESTED", "note": "n", "source": "operator",
           "device_model": "Apple TV 4K", "updated_at": "t"}]
    assert {r["feature"]: r for r in matrix(ev, "netflix")["rows"]}["text_set"]["APPLE_TV"]["level"] == "HARDWARE_TESTED"
    assert {r["feature"]: r for r in matrix(ev, "netflix")["rows"]}["text_set"]["ANDROID_TV"]["level"] == "UNSUPPORTED"


# ------------------------------------------------------------------ account API
def test_account_save_never_returns_or_stores_the_password(env):
    r = env.client.put("/api/provisioning/accounts/netflix", json={"username": "jon@example.com", "password": SECRET_PW})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["credentials_configured"] is True and body["verified_state"] == "CONFIGURED" and body["account_hint"] == "j***@example.com"
    assert SECRET_PW not in r.text and "jon@example.com" not in r.text
    for path in ("/api/provisioning/applications", "/api/provisioning/status/netflix", "/api/devices", "/api/settings"):
        t = env.client.get(path).text
        assert SECRET_PW not in t and "jon@example.com" not in t, path
    a = [x for x in env.client.get("/api/provisioning/applications").json()["applications"] if x["id"] == "netflix"][0]
    assert a["credentials_configured"] is True and "password" not in a and "secret_ref" not in a
    # nothing in the database file, nor on disk in the clear
    raw = config.DB_FILE.read_bytes()
    assert SECRET_PW.encode() not in raw and b"jon@example.com" not in raw
    assert env.db.get_account("netflix")["secret_ref"] == "app:netflix"
    for f in config.DATA_DIR.rglob("*"):
        if f.is_file():
            assert SECRET_PW.encode() not in f.read_bytes() and b"jon@example.com" not in f.read_bytes(), f
    with env.vault.reveal("netflix") as c:
        assert c.password == SECRET_PW
    assert env.client.delete("/api/provisioning/accounts/netflix").json()["credentials_configured"] is False
    assert env.vault.has("netflix") is False and env.db.get_account("netflix") is None


def test_account_save_refused_without_secure_storage(env):
    from app.services.vault import SecretVault
    env.app.state.provisioning.vault = SecretVault(None)
    r = env.client.put("/api/provisioning/accounts/netflix", json={"username": "a@b.co", "password": SECRET_PW})
    assert r.status_code == 503 and r.json()["code"] == "VAULT_UNAVAILABLE" and SECRET_PW not in r.text
    assert env.db.get_account("netflix") is None
    apps = env.client.get("/api/provisioning/applications").json()
    assert apps["vault"]["available"] is False and apps["vault"]["reason"]


def test_account_validation_and_unimplemented_services(env):
    c = env.client
    assert c.put("/api/provisioning/accounts/netflix", json={"username": "", "password": "x"}).status_code == 422
    assert c.put("/api/provisioning/accounts/netflix", json={"username": "a@b.co", "password": "a\nb"}).status_code == 422
    r = c.put("/api/provisioning/accounts/plex", json={"username": "a@b.co", "password": SECRET_PW})
    assert r.status_code == 409 and r.json()["code"] == "NOT_IMPLEMENTED" and env.db.get_account("plex") is None
    assert c.put("/api/provisioning/accounts/nope", json={"username": "a", "password": "b"}).status_code == 404
    names = {a["id"]: a for a in c.get("/api/provisioning/applications").json()["applications"]}
    assert set(names) == {"netflix", "plex", "disney", "prime"} and names["plex"]["implemented"] is False and names["netflix"]["status"] == "RESEARCH"


def test_validation_error_response_does_not_echo_the_password(env):
    r = env.client.put("/api/provisioning/accounts/netflix", json={"username": "x" * 300, "password": SECRET_PW})
    assert r.status_code == 422 and SECRET_PW not in r.text


def test_password_not_logged(env, caplog):
    import logging
    caplog.set_level(logging.DEBUG)
    env.client.put("/api/provisioning/accounts/netflix", json={"username": "jon@example.com", "password": SECRET_PW})
    assert SECRET_PW not in caplog.text


# ------------------------------------------------------------------ operations over HTTP, status, profiles
def two_devices(env):
    env.world.add("10.48.1.1", "ATV 1", "ID1")
    a = add_to_fleet(env, "10.48.1.1")
    g = add_tv(env)
    return a, g


def wait_for(env, op_id, pred, timeout=5):
    import time
    t0 = time.time()
    while time.time() - t0 < timeout:
        op = env.client.get(f"/api/provisioning/operations/{op_id}").json()["operation"]
        if pred(op):
            return op
        time.sleep(0.05)
    raise AssertionError(op)


def test_target_preview_and_operation_over_http(env):
    a, g = two_devices(env)
    c = env.client
    pv = c.post("/api/provisioning/targets", json={"app_id": "netflix", "mode": "all"}).json()
    assert pv["total"] == 2 and {x["provider"]: x["count"] for x in pv["by_platform"]} == {"APPLE_TV": 1, "ANDROID_TV": 1}
    assert pv["concurrency"] == "AUTOMATIC"
    assert c.post("/api/provisioning/targets", json={"app_id": "netflix", "mode": "selected"}).status_code == 422
    assert c.post("/api/provisioning/targets", json={"app_id": "plex", "mode": "all"}).status_code == 409
    r = c.post("/api/provisioning/operations", json={"app_id": "netflix", "mode": "selected", "device_ids": [a["id"], g["id"]]})
    assert r.status_code == 200, r.text
    op = wait_for(env, r.json()["operation"]["id"], lambda o: o["summary"]["requires_attention"] == 2)
    assert op["summary"]["successful"] == 0 and op["total"] == 2 and op["concurrency"] == 4
    assert env.aw.launched and env.aw.launched[0][1] == "com.netflix.ninja"          # Google TV launch reached the (fake) library
    d = [x for x in op["devices"] if x["device_id"] == a["id"]][0]
    ans = c.post(f"/api/provisioning/operations/{op['id']}/devices/{a['id']}/answer", json={"answer": "HOME"})
    assert ans.status_code == 200
    wait_for(env, op["id"], lambda o: o["summary"]["successful"] == 1)
    st = {x["device_id"]: x for x in c.get(f"/api/provisioning/status/{'netflix'}").json()["devices"]}
    assert st[a["id"]]["state"] == "PROVISIONED" and st[a["id"]]["confirmed_by"] == "operator" and st[a["id"]]["last_known"] is True
    assert c.get("/api/provisioning/status/netflix").json()["live_verification"] is False
    assert c.get("/api/provisioning/operations/latest?app_id=netflix").json()["operation"]["id"] == op["id"]
    assert c.post(f"/api/provisioning/operations/{op['id']}/cancel").json()["operation"]["state"] == "cancelled"
    assert c.post("/api/provisioning/operations/999/pause").status_code == 404
    assert c.post(f"/api/provisioning/operations/{op['id']}/devices/{a['id']}/answer", json={"answer": "NOPE"}).status_code == 422


def test_group_target_and_status_before_any_run(env):
    a, g = two_devices(env)
    grp = env.client.post("/api/groups", json={"name": "SUITES", "device_ids": [a["id"]]}).json()
    grp = grp.get("group", grp)
    pv = env.client.post("/api/provisioning/targets", json={"app_id": "netflix", "mode": "group", "group_ids": [grp["id"]]}).json()
    assert pv["total"] == 1
    st = env.client.get("/api/provisioning/status/netflix").json()["devices"]
    assert {x["state"] for x in st} == {"NOT_CONFIGURED"}
    env.client.put("/api/provisioning/accounts/netflix", json={"username": "a@b.co", "password": SECRET_PW})
    assert {x["state"] for x in env.client.get("/api/provisioning/status/netflix").json()["devices"]} == {"UNKNOWN"}


def test_profile_mappings_stored_not_applied(env):
    a, g = two_devices(env)
    grp = env.client.post("/api/groups", json={"name": "SUITES", "device_ids": [a["id"]]}).json()
    gid = grp.get("group", grp)["id"]
    r = env.client.put(f"/api/provisioning/profiles/netflix/{gid}", json={"profile_name": "Guest"}).json()
    assert r["applied"] is False and [x["profile_name"] for x in r["groups"] if x["group_id"] == gid] == ["Guest"]
    r = env.client.put(f"/api/provisioning/profiles/netflix/{gid}", json={"profile_name": ""}).json()
    assert [x["profile_name"] for x in r["groups"] if x["group_id"] == gid] == [""]
    assert env.client.put("/api/provisioning/profiles/netflix/9999", json={"profile_name": "x"}).status_code == 404


def test_evidence_requires_operator_and_a_note(env):
    c = env.client
    base = {"provider": "APPLE_TV", "feature": "text_set", "level": "HARDWARE_TESTED", "note": "Seen on the TV"}
    assert c.post("/api/provisioning/evidence", json={**base, "level": "SIMULATED"}).status_code == 422
    assert c.post("/api/provisioning/evidence", json={**base, "note": ""}).status_code == 422
    assert c.post("/api/provisioning/evidence", json={**base, "feature": "bogus"}).status_code == 422
    r = c.post("/api/provisioning/evidence", json=base).json()
    assert {x["feature"]: x for x in r["rows"]}["text_set"]["APPLE_TV"]["level"] == "HARDWARE_TESTED"


def test_only_the_seeded_apple_launch_is_hardware_tested_out_of_the_box(env):
    m = env.client.get("/api/provisioning/matrix/netflix").json()
    tested = [(r["feature"], p) for r in m["rows"] for p in ("APPLE_TV", "ANDROID_TV") if r[p]["level"] == "HARDWARE_TESTED"]
    assert tested == [("launch_app", "APPLE_TV")]


# ------------------------------------------------------------------ diagnostics / text tests / reports
def test_diagnostics_never_report_unknown_as_failed(env):
    a, g = two_devices(env)
    for dev in (a, g):
        d = env.client.get(f"/api/provisioning/diagnostics/{dev['id']}").json()
        assert {f["key"] for f in d["fields"]} == {"launch", "current_app", "text_input", "text_focus", "device_code", "qr", "account_link", "last_state"}
        assert all(f["state"] in ("AVAILABLE", "UNAVAILABLE", "UNKNOWN") for f in d["fields"])
        assert not any("FAIL" in f["state"] for f in d["fields"])
        by = {f["key"]: f for f in d["fields"]}
        assert by["device_code"]["state"] == "UNAVAILABLE" and by["qr"]["state"] == "UNAVAILABLE" and by["account_link"]["state"] == "UNKNOWN"
        assert by["text_focus"]["value"] == "UNKNOWN" and by["last_state"]["value"] == "UNKNOWN"
    gt = {f["key"]: f for f in env.client.get(f"/api/provisioning/diagnostics/{g['id']}").json()["fields"]}
    assert gt["text_input"]["state"] != "UNAVAILABLE" and gt["current_app"]["state"] != "UNAVAILABLE"      # 0.10.6: no opt-in


def test_probe_reports_unavailable_without_failing(env):
    a, g = two_devices(env)
    p = env.client.post(f"/api/provisioning/diagnostics/{g['id']}/probe").json()
    assert p["text_focus"]["value"] == "UNKNOWN"             # unknown is not a failure


def test_android_text_and_current_app_need_no_setting(env):
    a, g = two_devices(env)
    c = env.client
    assert "android_ime" not in c.get("/api/provisioning/settings").json()
    env.aw.foreground[g["ip"]] = "com.netflix.ninja"
    r = c.post("/api/command", json={"device_ids": [g["id"]], "command": "text_append", "params": {"text": "GOOGLE TV TEST"}}).json()["results"][0]
    assert r["ok"] is True and env.aw.texts == [(g["ip"], "GOOGLE TV TEST")]
    cur = c.post("/api/command", json={"device_ids": [g["id"]], "command": "current_app"}).json()["results"][0]
    assert cur["ok"] and cur["data"]["app"]["app_id"] == "com.netflix.ninja"
    for cmd in ("text_set", "text_clear", "text_get"):                         # the protocol cannot do these: stated, not faked
        assert c.post("/api/command", json={"device_ids": [g["id"]], "command": cmd, "params": {"text": "x"}}).json()["results"][0]["code"] == "UNSUPPORTED"
    assert c.post("/api/command", json={"device_ids": [g["id"]], "command": "text_append", "params": {"text": "a\nb"}}).json()["results"][0]["ok"] is False


def test_android_text_test_cannot_verify_and_waits_for_the_operator(env):
    a, g = two_devices(env)
    c = env.client
    t = c.post(f"/api/provisioning/text-test/{g['id']}", json={"mode": "native"}).json()
    names = {s["name"]: s for s in t["steps"]}
    assert names["Append text"]["state"] == "PASS" and names["Verify by reading back"]["state"] == "UNAVAILABLE"
    assert t["read_back_verified"] is False and t["awaiting_operator"] is True and t["test_text"] == "GOOGLE TV TEST"
    m = {r["feature"]: r for r in c.get("/api/provisioning/matrix/netflix").json()["rows"]}
    assert m["text_append"]["ANDROID_TV"]["level"] == "SIMULATED"             # running the test changed nothing
    c.post(f"/api/provisioning/text-test/{g['id']}/confirm", json={"mode": "native", "seen": True, "note": "yes"})
    m = {r["feature"]: r for r in c.get("/api/provisioning/matrix/netflix").json()["rows"]}
    assert m["text_append"]["ANDROID_TV"]["level"] == "HARDWARE_TESTED"


def test_apple_text_test_requires_focus_then_verifies_by_read_back(env):
    env.world.add("10.48.1.1", "ATV 1", "ID1")
    a = add_to_fleet(env, "10.48.1.1")
    c = env.client
    t = c.post(f"/api/provisioning/text-test/{a['id']}", json={"mode": "native"}).json()
    assert t["steps"][0]["name"] == "Text focus" and t["steps"][0]["state"] in ("FAIL", "UNKNOWN") and t["awaiting_operator"] is False
    assert not any(s["name"] == "Set text" for s in t["steps"])               # nothing was typed into an unfocused screen


def test_netflix_text_test_is_gated_behind_the_native_test(env):
    env.world.add("10.48.1.1", "ATV 1", "ID1")
    a = add_to_fleet(env, "10.48.1.1")
    r = env.client.post(f"/api/provisioning/text-test/{a['id']}", json={"mode": "netflix"})
    assert r.status_code == 409 and r.json()["code"] == "NATIVE_TEST_FIRST"
    assert env.client.post(f"/api/provisioning/text-test/{a['id']}", json={"mode": "bad"}).status_code == 422


def test_netflix_provisioning_test_has_eight_stages_and_sends_no_credentials(env):
    a, g = two_devices(env)
    env.client.put("/api/provisioning/accounts/netflix", json={"username": "jon@example.com", "password": SECRET_PW})
    for dev in (a, g):
        t = env.client.post(f"/api/provisioning/netflix-test/{dev['id']}").json()
        assert [s["name"][0] for s in t["stages"]] == list("12345678")
        by = {s["name"][0]: s for s in t["stages"]}
        assert by["2"]["state"] == "PASS" and by["3"]["state"] == "PASS" and by["4"]["state"] in ("UNAVAILABLE", "UNKNOWN", "PASS")
        assert by["6"]["state"] == "UNAVAILABLE" and by["7"]["state"] == "OPERATOR"
        assert t["awaiting_operator"] is True and "NETFLIX HOME" in t["screen_options"]
        assert SECRET_PW not in json.dumps(t)
        obs = env.client.post(f"/api/provisioning/netflix-test/{dev['id']}/observe", json={"screen": "SIGN IN"}).json()
        assert obs["screen"] == "SIGN_IN"
    assert env.client.post(f"/api/provisioning/netflix-test/{a['id']}/observe", json={"screen": "x"}).status_code == 422
    assert env.aw.texts == []
    assert not any(c[1].startswith("text") for c in env.world.__dict__.get("calls", []))


def test_export_report_excludes_every_secret(env):
    a, g = two_devices(env)
    c = env.client
    c.put("/api/provisioning/accounts/netflix", json={"username": "jon@example.com", "password": SECRET_PW})
    c.post(f"/api/provisioning/netflix-test/{a['id']}")
    op = c.post("/api/provisioning/operations", json={"app_id": "netflix", "mode": "selected", "device_ids": [a["id"]]}).json()["operation"]
    wait_for(env, op["id"], lambda o: o["summary"]["requires_attention"] == 1)
    c.post(f"/api/provisioning/operations/{op['id']}/devices/{a['id']}/answer", json={"answer": "ACTIVATION_CODE"})
    import time; time.sleep(0.2)
    c.post(f"/api/provisioning/operations/{op['id']}/devices/{a['id']}/answer", json={"answer": "CODE", "code": "QWER-1234"})
    time.sleep(0.2)
    r = c.get(f"/api/provisioning/report/{a['id']}")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    t = r.text
    for secret in (SECRET_PW, "jon@example.com", "QWER-1234", "10.48.1.1", "ID1"):
        assert secret not in t, secret
    rep = r.json()
    assert rep["app_version"] == config.PROJECT_VERSION and rep["provider"] == "APPLE_TV" and rep["application"] == "Netflix"
    assert rep["capabilities"] and rep["last_known_status"]["live_verification"] is False
    codes = c.get("/api/provisioning/codes/netflix").json()["codes"]
    assert codes and "user_code" not in json.dumps(codes)


# ------------------------------------------------------------------ database migration
def test_migration_v5_to_v6_preserves_everything(env):
    a, g = two_devices(env)
    env.client.post("/api/groups", json={"name": "SUITES", "device_ids": [a["id"], g["id"]]})
    env.client.post("/api/favourites", json={"bundle_id": "com.x.App", "name": "X", "android_id": "com.x.tv"})
    env.client.post("/api/fleet-actions", json={"name": "Home all", "target_type": "all", "action": "command", "params": {"command": "home"}})
    env.db.set_setting("site_name", "M/Y Destiny")
    before = {"dev": [(d["id"], d["room_name"], d["identifier"], d["provider"]) for d in env.db.list_devices()],
              "groups": [(x["name"], x.get("device_count", x.get("count"))) for x in env.db.list_groups()],
              "fav": env.db.list_favourites(), "acts": env.db.list_fleet_actions(), "site": env.db.get_settings()["site_name"]}
    cred_files = sorted(str(p) for p in config.DATA_DIR.rglob("*") if p.is_file() and "pairing" in str(p).lower() or "credentials" in str(p).lower())
    c = sqlite3.connect(config.DB_FILE)
    for t in ("app_accounts", "provisioning_status", "profile_mappings", "device_code_challenges", "provisioning_observations",
              "capability_evidence", "provisioning_reports"):
        c.execute(f"DROP TABLE {t}")
    c.execute("PRAGMA user_version = 5"); c.commit(); c.close()
    d = Database(); d.init()
    assert d.migrated_from == 5 and d.backup_path.exists()
    assert [(x["id"], x["room_name"], x["identifier"], x["provider"]) for x in d.list_devices()] == before["dev"]
    assert d.list_favourites() == before["fav"] and d.list_fleet_actions() == before["acts"] and d.get_settings()["site_name"] == before["site"]
    assert [(x["name"], x.get("device_count", x.get("count"))) for x in d.list_groups()] == before["groups"]
    assert d.list_accounts() == [] and d.list_prov_status("netflix") == [] and "android_ime" not in d.get_settings()
    assert sorted(str(p) for p in config.DATA_DIR.rglob("*") if p.is_file() and "pairing" in str(p).lower() or "credentials" in str(p).lower()) == cred_files
    d.save_account("netflix", "app:netflix", "j***")
    assert d.get_account("netflix")["verified_state"] == "CONFIGURED"


def test_schema_version_is_at_least_6():
    assert dbmod.SCHEMA_VERSION >= 6   # 0.10.0 raised it to 7 (additive)


def test_provisioning_code_does_not_touch_device_providers():
    """Netflix-specific logic must not live in the device, connection or discovery code."""
    import pathlib
    root = pathlib.Path(config.__file__).parent
    for rel in ("services/apple_tv.py", "services/connection.py", "services/discovery.py", "providers/base.py"):
        text = (root / rel).read_text("utf-8").lower()
        assert "provisioning" not in text, rel
    assert "provisioning" not in (root / "providers/android.py").read_text("utf-8").lower()
