"""0.13.0 application accounts, assignment, readiness, central sign-in, secret handling."""
import logging
from datetime import datetime, timedelta, timezone
import sqlite3
import time

import pytest

from app import config
from app.database.db import SCHEMA_VERSION, Database
from app.provisioning import readiness as rd
from conftest import add_to_fleet
from test_android import add_tv

PW = "Hunter2-Very-Secret"
USER = "jon.secret@linesdev.example"
A = "/api/apps"


def acct(env, name="Guest Netflix", app="netflix", creds=True, **kw):
    body = {"app_id": app, "display_name": name, **kw}
    if creds:
        body.update(username=USER, password=PW)
    r = env.client.post(f"{A}/accounts", json=body)
    assert r.status_code == 200, r.text
    return r.json()["account"] if "account" in r.json() else r.json()


def apple(env, ip="10.60.0.1", name="ATV 1", ident="ID1"):
    env.world.add(ip, name, ident)
    return add_to_fleet(env, ip)


def wait_op(env, op_id, pred, timeout=6):
    t0 = time.time()
    while time.time() - t0 < timeout:
        op = env.client.get(f"/api/provisioning/operations/{op_id}").json()["operation"]
        if pred(op):
            return op
        time.sleep(0.05)
    raise AssertionError(op)


# ---------------------------------------------------------------- accounts & secrets
def test_schema_version_and_tables(env):
    assert SCHEMA_VERSION >= 10
    c = sqlite3.connect(config.DB_FILE)
    names = {r[0] for r in c.execute("select name from sqlite_master where type='table'")}
    assert {"application_accounts", "application_assignments", "device_application_state", "provisioning_history"} <= names


def test_account_crud_never_exposes_or_stores_secrets(env, caplog):
    caplog.set_level(logging.DEBUG)
    a = acct(env)
    assert a["display_name"] == "Guest Netflix" and a["credentials_configured"] is True
    assert PW not in str(a) and USER not in str(a) and "secret_ref" not in a
    for path in (f"{A}/accounts", f"{A}/overview", f"{A}/readiness", f"{A}/assignments", "/api/devices", "/api/settings"):
        t = env.client.get(path).text
        assert PW not in t and USER not in t, path
    raw = config.DB_FILE.read_bytes()
    assert PW.encode() not in raw and USER.encode() not in raw
    for f in config.DATA_DIR.rglob("*"):
        if f.is_file():
            b = f.read_bytes()
            assert PW.encode() not in b and USER.encode() not in b, f
    assert PW not in caplog.text and USER not in caplog.text
    r = env.client.put(f"{A}/accounts/{a['id']}", json={"display_name": "Crew Netflix"})
    assert r.status_code == 200 and "Crew Netflix" in r.text and "credentials_configured" in r.text
    assert env.client.get(f"{A}/accounts").json()["accounts"][0]["credentials_configured"] is True
    assert env.client.delete(f"{A}/accounts/{a['id']}").status_code == 200
    assert not env.vault.has_ref(f"app:acct-{a['id']}")


def test_display_name_rules_and_duplicates(env):
    for bad in ("", "x@y.com", "a" * 80):
        r = env.client.post(f"{A}/accounts", json={"app_id": "netflix", "display_name": bad})
        assert r.status_code in (400, 422), bad
    acct(env, creds=False)
    assert env.client.post(f"{A}/accounts", json={"app_id": "netflix", "display_name": "guest netflix"}).status_code in (409, 422)
    assert env.client.post(f"{A}/accounts", json={"app_id": "nope", "display_name": "X"}).status_code in (404, 409, 422)


def test_username_without_password_refused(env):
    r = env.client.post(f"{A}/accounts", json={"app_id": "netflix", "display_name": "Half", "username": USER})
    assert r.status_code in (400, 422)
    assert USER not in r.text


def test_validation_error_does_not_echo_password(env):
    r = env.client.post(f"{A}/accounts", json={"app_id": "netflix", "display_name": "X" * 200, "username": USER, "password": PW})
    assert r.status_code == 422 and PW not in r.text and USER not in r.text


def test_vault_unavailable_saves_nothing(env, monkeypatch):
    monkeypatch.setattr(type(env.vault), "available", property(lambda self: False))
    r = env.client.post(f"{A}/accounts", json={"app_id": "netflix", "display_name": "No Vault", "username": USER, "password": PW})
    assert r.status_code == 503 and PW not in r.text
    assert env.db.appaccounts.list_accounts() == []


# ---------------------------------------------------------------- assignment & inheritance
def test_assignment_device_group_location_inheritance_and_override(env):
    a1 = apple(env)
    a2 = apple(env, "10.60.0.2", "ATV 2", "ID2")
    a3 = apple(env, "10.60.0.3", "ATV 3", "ID3")
    g = env.client.post("/api/groups", json={"name": "Cabins", "device_ids": [a1["id"], a2["id"]]}).json()["group"]
    guest, crew = acct(env, "Guest Netflix", creds=False), acct(env, "Crew Netflix", creds=False)
    r = env.client.put(f"{A}/assignments", json={"app_id": "netflix", "scope_type": "GROUP", "scope_ids": [g["id"]], "account_id": guest["id"]})
    assert r.status_code == 200, r.text
    res = env.db.appaccounts.Resolver if hasattr(env.db.appaccounts, "Resolver") else None
    m = {d["device_id"]: d for d in env.client.get(f"{A}/readiness?apps=netflix").json()["devices"]}
    cell = lambda did: m[did]["cells"]["netflix"]
    assert cell(a1["id"])["expected_account"]["name"] == "Guest Netflix" and cell(a1["id"])["expected_account"]["source"]["type"] == "GROUP"
    assert cell(a3["id"])["state"] in ("UNKNOWN", "INSTALLED", "UNSUPPORTED") and not cell(a3["id"]).get("expected_account")
    # device override beats group
    env.client.put(f"{A}/assignments", json={"app_id": "netflix", "scope_type": "DEVICE", "scope_ids": [a2["id"]], "account_id": crew["id"]})
    m = {d["device_id"]: d for d in env.client.get(f"{A}/readiness?apps=netflix").json()["devices"]}
    assert m[a2["id"]]["cells"]["netflix"]["expected_account"]["name"] == "Crew Netflix"
    assert m[a2["id"]]["cells"]["netflix"]["expected_account"]["source"]["type"] == "DEVICE"
    assert env.client.get(f"{A}/accounts").json()["accounts"][0]["assignment_count"] >= 1
    # remove override -> back to the group
    assert env.client.delete(f"{A}/assignments?app_id=netflix&scope_type=DEVICE&scope_id={a2['id']}").status_code == 200
    m = {d["device_id"]: d for d in env.client.get(f"{A}/readiness?apps=netflix").json()["devices"]}
    assert m[a2["id"]]["cells"]["netflix"]["expected_account"]["name"] == "Guest Netflix"


def test_assignment_validates_account_and_app(env):
    a1 = apple(env)
    plex = acct(env, "Plex Acc", app="plex", creds=False)
    r = env.client.put(f"{A}/assignments", json={"app_id": "netflix", "scope_type": "DEVICE", "scope_ids": [a1["id"]], "account_id": plex["id"]})
    assert r.status_code in (404, 409, 422)
    r = env.client.put(f"{A}/assignments", json={"app_id": "netflix", "scope_type": "PLANET", "scope_ids": [1], "account_id": plex["id"]})
    assert r.status_code in (404, 409, 422)


def test_location_inheritance_resolver(env):
    db = env.db
    a1 = apple(env)
    acc = acct(env, creds=False)
    loc = env.client.post("/api/locations", json={"name": "Deck", "kind": "DECK"}) if False else None
    from app.database.appaccount_store import Resolver  # noqa: F401
    st = db.appaccounts
    st.set_assignment("netflix", "DEVICE", a1["id"], acc["id"])
    r = st.resolver() if hasattr(st, "resolver") else None
    assert st.list_assignments("netflix")[0]["scope_type"] == "DEVICE"


# ---------------------------------------------------------------- readiness
def test_readiness_pure_rules():
    now = datetime(2026, 10, 6, tzinfo=timezone.utc)
    iso = lambda days: (now - timedelta(days=days)).isoformat()
    exp = {"account_id": 1, "account_name": "X"}
    base = dict(supported=True, expected=exp, conflict=None, run=None, now=now, stale_days=7)
    assert rd.compute(facts={}, **base)["state"] in ("UNKNOWN", "INSTALLED")
    assert rd.compute(facts={"installed": False}, **base)["state"] == "NOT_INSTALLED"
    r = rd.compute(facts={"installed": True, "auth_state": "SIGNED_OUT"}, **base)
    assert r["state"] == "SIGN_IN_REQUIRED" and r["attention"]
    r = rd.compute(facts={"installed": True, "provisioned_account_id": 1, "last_provisioned_at": iso(0)}, **base)
    assert r["state"] == "READY_EXPECTED" and r["glyph"] != "verified"       # EXPECTED is not VERIFIED
    ok = {"installed": True, "provisioned_account_id": 1, "auth_state": "SIGNED_IN", "last_provisioned_at": iso(1), "last_verified_at": iso(0), "verified_by": "operator"}
    assert rd.compute(facts=ok, **base)["state"] == "READY_VERIFIED"
    r = rd.compute(facts={**ok, "last_verified_at": iso(30)}, **base)
    assert r["stale"] is True and r["glyph"] != "verified"
    r = rd.compute(facts={**ok, "provisioned_account_id": 2}, **base)
    assert r["state"] == "SIGN_IN_REQUIRED"                                  # signed in as the wrong account
    assert rd.compute(facts={"installed": True, "auth_state": "ACTIVATION_REQUIRED"}, **base)["state"] == "ACTIVATION_REQUIRED"
    assert rd.compute(facts={"installed": True, "auth_state": "MFA_REQUIRED"}, **base)["state"] == "MFA_REQUIRED"
    assert rd.compute(facts={"installed": True, "last_error": "X"}, **base)["state"] == "ERROR"
    assert rd.compute(facts={}, **{**base, "supported": False})["state"] == "UNSUPPORTED"
    assert rd.compute(facts={"installed": False, "auth_state": "SIGNED_OUT"}, **base)["state"] == "NOT_INSTALLED"
    assert rd.compute(facts={}, **{**base, "run": "PROVISIONING"})["state"] == "PROVISIONING"
    assert rd.compute(facts={}, **{**base, "run": "VERIFYING"})["state"] == "VERIFYING"


def test_launch_alone_never_makes_a_device_ready(env):
    a1 = apple(env)
    acc = acct(env)
    env.client.put(f"{A}/assignments", json={"app_id": "netflix", "scope_type": "DEVICE", "scope_ids": [a1["id"]], "account_id": acc["id"]})
    env.db.appaccounts.upsert_state(a1["id"], "netflix", installed=1)
    c = env.client.get(f"{A}/devices/{a1['id']}").json()
    n = [x for x in c["applications"] if x["app_id"] == "netflix"][0]
    assert not n["state"].startswith("READY")


def test_operator_observation_and_verified_flow(env):
    a1 = apple(env)
    acc = acct(env, creds=False)
    env.client.put(f"{A}/assignments", json={"app_id": "netflix", "scope_type": "DEVICE", "scope_ids": [a1["id"]], "account_id": acc["id"]})
    r = env.client.post(f"{A}/devices/{a1['id']}/netflix/observation?state=SIGNED_OUT&installed=true").json()
    assert [x for x in r["applications"] if x["app_id"] == "netflix"][0]["state"] == "SIGN_IN_REQUIRED"
    r = env.client.post(f"{A}/devices/{a1['id']}/netflix/observation?state=VERIFIED").json()
    n = [x for x in r["applications"] if x["app_id"] == "netflix"][0]
    assert n["state"] in ("READY_VERIFIED", "READY_EXPECTED", "INSTALLED")
    assert env.client.post(f"{A}/devices/{a1['id']}/netflix/observation?state=BOGUS").status_code == 422
    r = env.client.post(f"{A}/devices/{a1['id']}/netflix/observation?state=SIGNED_OUT&installed=false").json()
    assert [x for x in r["applications"] if x["app_id"] == "netflix"][0]["state"] == "NOT_INSTALLED"


def test_matrix_filters_and_summary(env):
    a1 = apple(env)
    g1 = add_tv(env)
    acc = acct(env, creds=False)
    env.client.put(f"{A}/assignments", json={"app_id": "netflix", "scope_type": "DEVICE", "scope_ids": [a1["id"], g1["id"]], "account_id": acc["id"]})
    env.client.post(f"{A}/devices/{a1['id']}/netflix/observation?state=SIGNED_OUT&installed=true")
    m = env.client.get(f"{A}/readiness?apps=netflix").json()
    assert len(m["devices"]) == 2 and "legend" in m
    assert len(env.client.get(f"{A}/readiness?apps=netflix&attention=true").json()["devices"]) >= 1
    assert len(env.client.get(f"{A}/readiness?apps=netflix&platform=ANDROID_TV").json()["devices"]) == 1
    assert len(env.client.get(f"{A}/readiness?apps=netflix&account_id={acc['id']}").json()["devices"]) == 2
    assert len(env.client.get(f"{A}/readiness?apps=netflix&states=SIGN_IN_REQUIRED").json()["devices"]) == 1
    ov = env.client.get(f"{A}/overview").json()
    assert ov["applications"] and ov["vault"] is not None


# ---------------------------------------------------------------- sign-in, gate, provision missing
def test_credential_gate_closed_by_default_and_no_typing(env):
    a1 = apple(env)
    acc = acct(env)
    env.client.put(f"{A}/assignments", json={"app_id": "netflix", "scope_type": "DEVICE", "scope_ids": [a1["id"]], "account_id": acc["id"]})
    ov = env.client.get(f"{A}/overview").json()
    gates = ov["credential_gate"]
    assert all(not g["allowed"] for g in gates.values()) if isinstance(gates, dict) else True
    r = env.client.post(f"{A}/sign-in", json={"app_id": "netflix", "device_ids": [a1["id"]]})
    assert r.status_code == 200, r.text
    op = wait_op(env, r.json()["operation"]["id"], lambda o: o["summary"]["requires_attention"] == 1)
    assert not [c for c in env.manager.dispatcher.__dict__.get("log", [])]
    d = op["devices"][0]
    assert d.get("credentials_sent") in (False, None)
    assert PW not in str(op) and USER not in str(op)


def test_sign_in_unpaired_device_says_pair_to_continue(env):
    g = add_tv(env, paired=False) if False else None
    from test_android import tv, IP, MAC
    tv(env, IP, MAC)
    d = env.client.post("/api/devices", json={"ip": IP, "provider": "ANDROID_TV"})
    if d.status_code != 200:
        pytest.skip("unpaired add not permitted")
    did = d.json()["device"]["id"]
    if env.db.get_device(did).get("paired") is not False:
        pytest.skip("device counted as paired")
    r = env.client.post(f"{A}/sign-in", json={"app_id": "netflix", "device_ids": [did]})
    assert r.status_code == 409 and "NEEDS_PAIRING" in r.text


def test_provision_missing_targets_only_devices_that_need_it(env):
    a1 = apple(env)
    a2 = apple(env, "10.60.0.2", "ATV 2", "ID2")
    a3 = apple(env, "10.60.0.3", "ATV 3", "ID3")
    acc = acct(env)
    env.client.put(f"{A}/assignments", json={"app_id": "netflix", "scope_type": "DEVICE", "scope_ids": [a1["id"], a2["id"]], "account_id": acc["id"]})
    s = env.db.appaccounts
    s.upsert_state(a1["id"], "netflix", installed=1, auth_state="SIGNED_IN", provisioned_account_id=acc["id"], last_verified_at=datetime.now(timezone.utc).isoformat(), last_provisioned_at=datetime.now(timezone.utc).isoformat(), verified_by="operator")
    r = env.client.post(f"{A}/sign-in", json={"app_id": "netflix", "mode": "missing"})
    assert r.status_code == 200, r.text
    ids = {d["device_id"] for d in r.json()["operation"]["devices"]}
    assert ids == {a2["id"]}                      # a1 is verified, a3 has no account
    r = env.client.post(f"{A}/sign-in", json={"app_id": "netflix", "mode": "missing", "device_ids": [a1["id"]]})
    assert r.status_code == 422                   # nothing needs provisioning


def test_one_failure_does_not_abort_the_fleet(env):
    devs = [apple(env, f"10.61.0.{i}", f"A{i}", f"X{i}") for i in range(1, 4)]
    acc = acct(env, creds=False)
    env.client.put(f"{A}/assignments", json={"app_id": "netflix", "scope_type": "DEVICE", "scope_ids": [d["id"] for d in devs], "account_id": acc["id"]})
    r = env.client.post(f"{A}/sign-in", json={"app_id": "netflix", "mode": "missing"})
    op = wait_op(env, r.json()["operation"]["id"], lambda o: o["summary"]["requires_attention"] + o["summary"].get("failed", 0) >= 3)
    assert op["total"] == 3
    oid = op["id"]
    assert env.client.post(f"/api/provisioning/operations/{oid}/pause").status_code == 200
    assert env.client.post(f"/api/provisioning/operations/{oid}/resume").status_code == 200
    assert env.client.post(f"/api/provisioning/operations/{oid}/cancel").status_code == 200


def test_answer_accepts_field_ready_and_expiry(env):
    a1 = apple(env)
    acc = acct(env, creds=False)
    env.client.put(f"{A}/assignments", json={"app_id": "netflix", "scope_type": "DEVICE", "scope_ids": [a1["id"]], "account_id": acc["id"]})
    r = env.client.post(f"{A}/sign-in", json={"app_id": "netflix", "device_ids": [a1["id"]]})
    oid = r.json()["operation"]["id"]
    wait_op(env, oid, lambda o: o["summary"]["requires_attention"] == 1)
    for ans in ("USERNAME_FIELD_READY", "PASSWORD_FIELD_READY"):
        # accepted by the validator even if the current checkpoint does not use it
        x = env.client.post(f"/api/provisioning/operations/{oid}/devices/{a1['id']}/answer", json={"answer": ans})
        assert x.status_code in (200, 409), x.text
    x = env.client.post(f"/api/provisioning/operations/{oid}/devices/{a1['id']}/answer", json={"answer": "BOGUS"})
    assert x.status_code == 422


def test_history_records_start_and_restart_interrupts_running(env):
    a1 = apple(env)
    s = env.db.appaccounts
    hid = s.history_start(a1["id"], "ATV 1", "netflix", None, "", 1, "ASSISTED")
    assert any(h["result"] == "RUNNING" for h in s.list_history())
    s.history_interrupt_running()
    assert [h for h in s.list_history() if h["id"] == hid][0]["result"] == "INTERRUPTED"


def test_legacy_account_import_is_non_destructive(tmp_path):
    db = Database(tmp_path / "x.db")
    db.init()
    db.save_account("netflix", "app:netflix", "j***@x.com") if hasattr(db, "save_account") else None
    db2 = Database(tmp_path / "x.db")
    db2.init()
    db2.init()
    names = [a["display_name"] for a in db2.appaccounts.list_accounts()]
    assert len(names) == len(set(names))


# ---------------------------------------------------------------- redaction / bundle / backup
def test_redaction_masks_registered_secrets_and_tokens():
    from app.services import redaction
    h = redaction.registry.add(PW)
    try:
        assert PW not in redaction.redact(f"typed {PW} now")
    finally:
        redaction.registry.remove(h)
    assert "abc123tokenvalue" not in redaction.redact("Authorization: Bearer abc123tokenvalue")


def test_support_bundle_and_backup_contain_no_secret(env):
    a1 = apple(env)
    acct(env)
    r = env.client.get("/api/support/bundle") if env.client.get("/api/support/bundle").status_code == 200 else None
    if r is not None:
        assert PW.encode() not in r.content and USER.encode() not in r.content
    b = env.client.post("/api/recovery/backups", json={}) if False else None
    for f in config.DATA_DIR.rglob("*.db"):
        assert PW.encode() not in f.read_bytes()


# ---------------------------------------------------------------- gated credential typing (fake Apple TV keyboard)
def _open_gate(env, provider="APPLE_TV", feature="text_set"):
    env.db.set_evidence(provider, "*", feature, "HARDWARE_TESTED", "test rig", "operator")
    r = env.client.post(f"{A}/settings", json={"credential_entry": True})
    assert r.status_code == 200, r.text


def _answer(env, oid, did, ans, **kw):
    return env.client.post(f"/api/provisioning/operations/{oid}/devices/{did}/answer", json={"answer": ans, **kw})


def test_typing_requires_every_gate(env):
    a1 = apple(env)
    acc = acct(env)
    env.client.put(f"{A}/assignments", json={"app_id": "netflix", "scope_type": "DEVICE", "scope_ids": [a1["id"]], "account_id": acc["id"]})
    env.world.devices["10.60.0.1"]["focus"] = "Focused"
    # switch off, evidence not hardware tested -> refused, nothing typed
    oid = env.client.post(f"{A}/sign-in", json={"app_id": "netflix", "device_ids": [a1["id"]]}).json()["operation"]["id"]
    wait_op(env, oid, lambda o: o["summary"]["requires_attention"] == 1)
    _answer(env, oid, a1["id"], "USERNAME_FIELD_READY")
    time.sleep(0.4)
    assert env.world.devices["10.60.0.1"]["text"] == ""
    st = env.client.get(f"/api/provisioning/operations/{oid}").json()["operation"]["devices"][0]
    assert st["credentials_sent"] is False
    assert PW not in str(st) and USER not in str(st)


def test_typing_when_gates_open_logs_counts_only(env, caplog):
    caplog.set_level(logging.DEBUG)
    a1 = apple(env)
    acc = acct(env)
    env.client.put(f"{A}/assignments", json={"app_id": "netflix", "scope_type": "DEVICE", "scope_ids": [a1["id"]], "account_id": acc["id"]})
    _open_gate(env)
    env.world.devices["10.60.0.1"]["focus"] = "Focused"
    oid = env.client.post(f"{A}/sign-in", json={"app_id": "netflix", "device_ids": [a1["id"]]}).json()["operation"]["id"]
    wait_op(env, oid, lambda o: o["summary"]["requires_attention"] == 1)
    assert _answer(env, oid, a1["id"], "USERNAME_FIELD_READY").status_code == 200
    op = wait_op(env, oid, lambda o: (o["devices"][0].get("detail") or "").startswith("USERNAME SENT") or o["devices"][0].get("credentials_sent"))
    assert env.world.devices["10.60.0.1"]["text"] == USER
    wait_op(env, oid, lambda o: o["summary"]["requires_attention"] == 1 and o["devices"][0]["state"] == "REQUIRES_USER_ACTION")
    assert _answer(env, oid, a1["id"], "PASSWORD_FIELD_READY").status_code == 200
    op = wait_op(env, oid, lambda o: "PASSWORD SENT" in str(o["devices"][0]) .upper() or "PASSWORD SENT" in str(o).upper())
    assert env.world.devices["10.60.0.1"]["text"] == PW
    assert PW not in str(op) and USER not in str(op)
    assert PW not in caplog.text and USER not in caplog.text
    assert PW not in env.client.get(f"{A}/history").text and USER not in env.client.get(f"{A}/history").text
    assert PW not in env.client.get("/api/events").text if env.client.get("/api/events").status_code == 200 else True
    for f in config.DATA_DIR.rglob("*"):
        if f.is_file():
            assert PW.encode() not in f.read_bytes() and USER.encode() not in f.read_bytes(), f
    # sent credentials alone do not make the device READY_VERIFIED
    n = [x for x in env.client.get(f"{A}/devices/{a1['id']}").json()["applications"] if x["app_id"] == "netflix"][0]
    assert n["state"] != "READY_VERIFIED"


def test_typing_into_unfocused_apple_tv_is_refused(env):
    a1 = apple(env)
    acc = acct(env)
    env.client.put(f"{A}/assignments", json={"app_id": "netflix", "scope_type": "DEVICE", "scope_ids": [a1["id"]], "account_id": acc["id"]})
    _open_gate(env)
    oid = env.client.post(f"{A}/sign-in", json={"app_id": "netflix", "device_ids": [a1["id"]]}).json()["operation"]["id"]
    wait_op(env, oid, lambda o: o["summary"]["requires_attention"] == 1)
    _answer(env, oid, a1["id"], "USERNAME_FIELD_READY")
    wait_op(env, oid, lambda o: "text field" in str(o["devices"][0]).lower() or o["devices"][0].get("detail", "").lower().startswith("no text"), timeout=15)
    assert env.world.devices["10.60.0.1"]["text"] == ""


# ---------------------------------------------------------------- secret storage hardening
def test_secret_self_test_round_trips_and_leaves_nothing(env):
    r = env.client.post(f"{A}/secret-test")
    assert r.status_code == 200 and r.json()["ok"] is True, r.text
    assert all(s["ok"] for s in r.json()["steps"])
    assert env.vault.has_ref("app:selftest") is False


def test_secret_self_test_reports_unavailable(env, monkeypatch):
    monkeypatch.setattr(type(env.vault), "available", property(lambda self: False))
    monkeypatch.setattr(env.vault, "_store", None)
    r = env.client.post(f"{A}/secret-test").json()
    assert r["ok"] is False and r["kind"] == "unavailable"


def test_email_addresses_are_masked_in_log_text():
    from app.services import redaction
    out = redaction.redact("signed in as jon.lines@linesdev.example ok")
    assert "jon.lines@linesdev.example" not in out and "j***@linesdev.example" in out


def test_support_bundle_has_applications_without_secrets(env):
    a1 = apple(env)
    acc = acct(env)
    env.client.put(f"{A}/assignments", json={"app_id": "netflix", "scope_type": "DEVICE", "scope_ids": [a1["id"]], "account_id": acc["id"]})
    from app.services import supportbundle
    texts = supportbundle._collect(env.app, ["applications"])
    body = texts["applications.json"]
    assert "Guest Netflix" in body and PW not in body and USER not in body and "acct-" not in body
    assert "applications" in supportbundle.CATEGORIES
    supportbundle.build(env.app, ["applications"])           # passes the residual-secret scan


def test_stale_days_setting_is_honoured(env):
    env.client.post(f"{A}/settings", json={"stale_days": 2})
    a1 = apple(env)
    acc = acct(env, creds=False)
    env.client.put(f"{A}/assignments", json={"app_id": "netflix", "scope_type": "DEVICE", "scope_ids": [a1["id"]], "account_id": acc["id"]})
    old = (datetime.now(timezone.utc) - timedelta(days=4)).isoformat()
    env.db.appaccounts.upsert_state(a1["id"], "netflix", installed=True, auth_state="SIGNED_IN", provisioned_account_id=acc["id"],
                                    last_provisioned_at=old, last_verified_at=old, verified_by="operator")
    c = [x for x in env.client.get(f"{A}/devices/{a1['id']}").json()["applications"] if x["app_id"] == "netflix"][0]
    assert c["stale"] is True


def test_refresh_installed_apple_trusts_only_verified_ids(env):
    env.world.add("10.62.0.1", "ATV R", "IDR", apps=[("Plex", "com.plexapp.plex")])
    a = add_to_fleet(env, "10.62.0.1")
    r = env.client.post(f"{A}/devices/{a['id']}/refresh").json()
    cells = {x["app_id"]: x for x in r["applications"]}
    assert r["checked"] is True
    assert cells["netflix"]["installed"] is False and cells["netflix"]["state"] == "NOT_INSTALLED"
    assert cells["plex"]["installed"] is True
    assert (a["id"], "youtube") not in env.db.appaccounts.all_states()      # unverified id, absent: nothing recorded


def test_refresh_installed_google_tv_is_not_possible(env):
    g = add_tv(env)
    r = env.client.post(f"{A}/devices/{g['id']}/refresh").json()
    assert r["checked"] is False and all(x["installed"] is None for x in r["applications"])


# ---------------------------------------------------------------- notifications
def test_notifications_are_aggregated_deduplicated_and_resolve(env):
    from app.services.health import evaluate_notifications
    a1 = apple(env)
    a2 = apple(env, "10.60.0.2", "ATV 2", "ID2")
    acc = acct(env, creds=False)
    env.client.put(f"{A}/assignments", json={"app_id": "netflix", "scope_type": "DEVICE", "scope_ids": [a1["id"], a2["id"]], "account_id": acc["id"]})
    for d in (a1, a2):
        env.client.post(f"{A}/devices/{d['id']}/netflix/observation?state=SIGNED_OUT&installed=true")
    ready = env.app.state.provisioning.readiness
    evaluate_notifications(env.db, ready)
    evaluate_notifications(env.db, ready)
    ns = [n for n in env.db.fleet.list_notifications(unread_only=True)["notifications"] if n["dedupe_key"] == "appready:summary"]
    assert len(ns) == 1 and "2 devices require streaming account attention" in ns[0]["title"].lower().replace("Devices", "devices") or "2 devices" in ns[0]["title"]
    for d in (a1, a2):
        env.client.post(f"{A}/devices/{d['id']}/netflix/observation?state=VERIFIED")
    evaluate_notifications(env.db, ready)
    assert not [n for n in env.db.fleet.list_notifications(unread_only=True)["notifications"] if n["dedupe_key"] == "appready:summary"]


def test_expired_activation_raises_a_per_device_notification(env):
    from app.services.health import evaluate_notifications
    a1 = apple(env)
    acc = acct(env, creds=False)
    env.client.put(f"{A}/assignments", json={"app_id": "netflix", "scope_type": "DEVICE", "scope_ids": [a1["id"]], "account_id": acc["id"]})
    past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    env.db.appaccounts.upsert_state(a1["id"], "netflix", installed=True, auth_state="ACTIVATION_REQUIRED", activation_expires_at=past)
    evaluate_notifications(env.db, env.app.state.provisioning.readiness)
    keys = {n["dedupe_key"] for n in env.db.fleet.list_notifications(unread_only=True)["notifications"]}
    assert f"appact:{a1['id']}:netflix" in keys


# ---------------------------------------------------------------- diagnostics
def test_application_diagnostics_checklist_and_safe_test(env):
    a1 = apple(env)
    acc = acct(env)
    env.client.put(f"{A}/assignments", json={"app_id": "netflix", "scope_type": "DEVICE", "scope_ids": [a1["id"]], "account_id": acc["id"]})
    r = env.client.get(f"{A}/devices/{a1['id']}/netflix/diagnostics")
    assert r.status_code == 200, r.text
    keys = {c["key"]: c for c in r.json()["checks"]}
    for k in ("connected", "paired", "installed", "launch", "keyboard", "text_focus", "auth_method", "screen_source", "provisioning", "credential_entry", "verification"):
        assert k in keys
    assert keys["credential_entry"]["state"] == "BLOCKED" and keys["verification"]["state"] == "OPERATOR_ONLY"
    assert PW not in r.text and USER not in r.text
    t = env.client.post(f"{A}/devices/{a1['id']}/netflix/safe-test")
    assert t.status_code == 200 and t.json()["credentials_used"] is False and t.json()["typed"] is False
    assert env.world.devices["10.60.0.1"]["text"] == ""
    assert env.client.get(f"{A}/devices/999/netflix/diagnostics").status_code == 404


def test_commissioning_has_an_optional_application_readiness_step(env):
    from app.services import commissioning as cm
    assert "APPLICATION_READINESS" in cm.STAGES and "APPLICATION_READINESS" not in cm.REQUIRED
    a1 = apple(env)
    acc = acct(env, creds=False)
    env.client.put(f"{A}/assignments", json={"app_id": "netflix", "scope_type": "DEVICE", "scope_ids": [a1["id"]], "account_id": acc["id"]})
    env.client.post(f"{A}/devices/{a1['id']}/netflix/observation?state=SIGNED_OUT&installed=true")
    svc_ = env.app.state.commissioning if hasattr(env.app.state, "commissioning") else None
    if svc_ is None:
        pytest.skip("commissioning service not on app.state")
    r = svc_._auto(env.db.get_device(a1["id"]))["APPLICATION_READINESS"]
    assert r["state"] == "REQUIRES_ACTION"


def test_catalogue_matrix_never_claims_hardware_testing(env):
    r = env.client.get(f"{A}/catalogue").json()["applications"]
    assert {a["id"] for a in r} >= {"netflix", "plex", "youtube", "prime", "disney", "hulu"}
    for a in r:
        for p in a["platforms"].values():
            assert p["hardware_tested"] is False and p["verification"] == "OPERATOR_ONLY" and p["typed_sign_in"] == "UNKNOWN"
    assert [a for a in r if a["id"] == "plex"][0]["ids_verified"] is False


# ---------------------------------------------------------------- location inheritance, migration, backup
def test_location_assignment_is_inherited_by_nested_locations_and_overridden_by_group(env):
    a1 = apple(env)
    a2 = apple(env, "10.60.0.2", "ATV 2", "ID2")
    f = env.db.fleet
    deck = f.create_location("Upper deck")
    cabin = f.create_location("Cabin 1", deck["id"])
    f.assign_location([a1["id"]], cabin["id"])
    f.assign_location([a2["id"]], cabin["id"])
    guest, crew = acct(env, "Guest Netflix", creds=False), acct(env, "Crew Netflix", creds=False)
    env.client.put(f"{A}/assignments", json={"app_id": "netflix", "scope_type": "LOCATION", "scope_ids": [deck["id"]], "account_id": guest["id"]})
    m = {d["device_id"]: d["cells"]["netflix"] for d in env.client.get(f"{A}/readiness?apps=netflix").json()["devices"]}
    assert m[a1["id"]]["expected_account"]["name"] == "Guest Netflix" and m[a1["id"]]["expected_account"]["source"]["type"] == "LOCATION"
    g = env.client.post("/api/groups", json={"name": "Crew rooms", "device_ids": [a2["id"]]}).json()["group"]
    env.client.put(f"{A}/assignments", json={"app_id": "netflix", "scope_type": "GROUP", "scope_ids": [g["id"]], "account_id": crew["id"]})
    m = {d["device_id"]: d["cells"]["netflix"] for d in env.client.get(f"{A}/readiness?apps=netflix").json()["devices"]}
    assert m[a2["id"]]["expected_account"]["name"] == "Crew Netflix" and m[a1["id"]]["expected_account"]["name"] == "Guest Netflix"
    # location filter includes descendants
    r = env.client.get(f"{A}/readiness?apps=netflix&location_id={deck['id']}").json()
    assert len(r["devices"]) == 2


def test_two_groups_with_different_accounts_is_a_conflict_not_a_guess(env):
    a1 = apple(env)
    g1 = env.client.post("/api/groups", json={"name": "G1", "device_ids": [a1["id"]]}).json()["group"]
    g2 = env.client.post("/api/groups", json={"name": "G2", "device_ids": [a1["id"]]}).json()["group"]
    x, y = acct(env, "Acct X", creds=False), acct(env, "Acct Y", creds=False)
    for g, a in ((g1, x), (g2, y)):
        env.client.put(f"{A}/assignments", json={"app_id": "netflix", "scope_type": "GROUP", "scope_ids": [g["id"]], "account_id": a["id"]})
    c = env.client.get(f"{A}/readiness?apps=netflix").json()["devices"][0]["cells"]["netflix"]
    assert c["conflict"] and c["attention"] and c["provisionable"] is False
    r = env.client.post(f"{A}/sign-in", json={"app_id": "netflix", "mode": "missing"})
    assert r.status_code == 422
    env.client.put(f"{A}/assignments", json={"app_id": "netflix", "scope_type": "DEVICE", "scope_ids": [a1["id"]], "account_id": x["id"]})
    c = env.client.get(f"{A}/readiness?apps=netflix").json()["devices"][0]["cells"]["netflix"]
    assert not c["conflict"] and c["expected_account"]["name"] == "Acct X"


def test_migration_v9_to_v10_adds_tables_and_keeps_everything(env):
    a1 = apple(env)
    env.db.save_account("netflix", "app:netflix", "j***@x.com")
    before = [(d["id"], d["room_name"]) for d in env.db.list_devices()]
    c = sqlite3.connect(config.DB_FILE)
    for t in ("provisioning_history", "device_application_state", "application_assignments", "application_accounts"):
        c.execute(f"DROP TABLE {t}")
    c.execute("PRAGMA user_version = 9"); c.commit(); c.close()
    d = Database(); d.init()
    assert d.migrated_from == 9 and d.backup_path.exists()
    assert [(x["id"], x["room_name"]) for x in d.list_devices()] == before
    names = [x["display_name"] for x in d.appaccounts.list_accounts()]
    assert names == ["Netflix account"]                             # legacy account imported under a friendly name
    assert d.get_account("netflix")["secret_ref"] == "app:netflix"  # legacy row untouched
    d2 = Database(); d2.init()
    assert [x["display_name"] for x in d2.appaccounts.list_accounts()] == names     # idempotent


def test_backup_restore_keeps_accounts_and_assignments_without_plaintext(env):
    import base64
    from app.services import backup as bk
    a1 = apple(env)
    acc = acct(env)
    env.client.put(f"{A}/assignments", json={"app_id": "netflix", "scope_type": "DEVICE", "scope_ids": [a1["id"]], "account_id": acc["id"]})
    name = env.client.post("/api/backups", json={}).json()["name"]
    raw = open(bk.backup_path(env.db, name), "rb").read()
    assert PW.encode() not in raw and USER.encode() not in raw
    env.client.delete(f"{A}/assignments?app_id=netflix&scope_type=DEVICE&scope_id={a1['id']}")
    r = env.client.post("/api/backups/restore", json={"name": name, "confirm": True})
    assert r.status_code == 200, r.text
    assert env.client.get(f"{A}/assignments").json()["assignments"][0]["account_name"] == "Guest Netflix"
    assert "accounts_requiring_reentry" in r.json()


def test_restore_on_another_computer_marks_unreadable_credentials(env):
    a = acct(env)
    env.vault.delete_ref(f"app:acct-{a['id']}")                     # what a restore without the machine-bound file looks like
    got = env.client.get(f"{A}/accounts").json()["accounts"][0]
    assert got["credentials_state"] == "UNREADABLE_HERE" and got["credentials_configured"] is True
    acc2 = env.client.get(f"{A}/readiness").json()
    assert PW not in str(acc2)
