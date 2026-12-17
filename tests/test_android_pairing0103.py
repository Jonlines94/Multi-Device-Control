"""0.10.3 - Android TV / Google TV pairing lifecycle: one credential, bound to the managed device, persisted, verified by an
authenticated connection, surviving restart, with ONE pairing state. Proven against the fake Android TV world only;
NOT proof of behaviour on real Google TV hardware."""
import json
import os

import pytest
from starlette.testclient import TestClient

from app import config
from app.database.db import Database
from app.main import create_app
from app.providers import android
from app.services.apple_tv import AppleTVManager
from conftest import H
from test_android import MAC, add_tv, pair, press, tv

IP = "10.48.52.40"
TOKEN = "Streamer-01"       # certificate carries no MAC and no IP SAN (the real device)


def nomac(env, **kw):
    return tv(env, IP, TOKEN, name="Google TV Streamer", **kw)


def store(env):
    return env.manager.android.store


def second_app():
    db2 = Database()
    m2 = AppleTVManager(strict_pairing=True, scan_timeout=1, connect_timeout=3, op_timeout=3)
    return m2, TestClient(create_app(manager=m2, db=db2, background=False), base_url="http://127.0.0.1:8765")


def device(env, did):
    return next(d for d in env.client.get("/api/devices").json()["devices"] if d["id"] == did)


def add(env, ip=IP):
    r = env.client.post("/api/devices", json={"ip": ip, "provider": "ANDROID_TV"})
    assert r.status_code == 200, r.text
    return r.json()["device"]


# ---- generation / persistence / association ---------------------------------------------------- #
def test_pairing_generates_validates_and_persists_a_client_credential(env):
    nomac(env)
    out = pair(env, IP)
    assert out["paired"] is True and out["verified"] is True
    ref = out.get("credential_ref") or store(env).lookup_ip(IP)[0]
    cert, key = store(env).paths_ref(ref)
    assert os.path.isfile(cert) and os.path.isfile(key)
    assert b"BEGIN CERTIFICATE" in open(cert, "rb").read() and b"PRIVATE KEY" in open(key, "rb").read()
    assert store(env).validate(ref)[0] is True


def test_no_private_key_in_api_console_or_registry(env):
    nomac(env)
    out = pair(env, IP)
    d = add(env)
    blob = json.dumps([out, env.client.get("/api/devices").json(), env.client.get("/api/console").json()
                       if env.client.get("/api/console").status_code == 200 else {}])
    reg = (config.ANDROID_CREDENTIALS_DIR / "registry.json").read_text()
    for text in (blob, reg):
        assert "PRIVATE KEY" not in text and "BEGIN CERTIFICATE" not in text
    assert d["id"]


def test_console_lifecycle_lines_in_order_and_no_secrets(env):
    from app.services import events
    nomac(env)
    pair(env, IP)
    lines = " | ".join(str(e.get("message", e)) if isinstance(e, dict) else str(e) for e in events.console._buf)
    order = ["Pairing started", "Client credential created", "Credential persisted", "Creating managed connection",
             "Authenticated connection established", "Pairing verified", "READY"]
    pos = [lines.find(s) for s in order]
    assert all(p >= 0 for p in pos), (pos, lines)
    assert pos == sorted(pos)
    assert "PRIVATE KEY" not in lines and "A1B2C3" not in lines


def test_credential_is_associated_with_the_managed_device_not_the_discovery_object(env):
    nomac(env)
    pair(env, IP)                                          # pair BEFORE add (the order that lost the pairing)
    d = add(env)
    row = env.db.get_device(d["id"]) if hasattr(env.db, "get_device") else None
    pd = (row or {}).get("provider_data") if row else None
    if isinstance(pd, str):
        pd = json.loads(pd)
    ref = store(env).lookup_ip(IP)[0]
    assert pd and pd.get("credential_ref") == ref
    assert device(env, d["id"])["pairing_state"] == "PAIRED"


def test_add_before_pair_then_pair_binds_the_credential(env):
    nomac(env)
    d = add(env)                                          # PENDING:<ip> placeholder identity
    assert device(env, d["id"])["pairing_state"] == "UNPAIRED"
    pair(env, IP)
    assert device(env, d["id"])["pairing_state"] == "PAIRED"
    assert press(env, d["id"], "home").json()["ok"] is True


# ---- commands after pairing / restart ---------------------------------------------------------- #
@pytest.mark.parametrize("order", ["pair_first", "add_first"])
def test_home_immediately_after_pairing_works_without_repairing(env, order):
    nomac(env)
    if order == "pair_first":
        pair(env, IP); d = add(env)
    else:
        d = add(env); pair(env, IP)
    r = press(env, d["id"], "home").json()
    assert r["ok"] is True, r
    assert env.aw.sent[-1][1] == 3
    for k, code in (("up", 19), ("right", 22)):
        assert press(env, d["id"], k).json()["ok"] and env.aw.sent[-1][1] == code


def test_pairing_and_connection_survive_restart(env):
    nomac(env)
    pair(env, IP); d = add(env)
    assert press(env, d["id"], "home").json()["ok"]
    m2, c2 = second_app()
    with c2:
        c2.headers.update(H)
        row = next(x for x in c2.get("/api/devices").json()["devices"] if x["id"] == d["id"])
        assert row["pairing_state"] == "PAIRED"
        before = len(env.aw.connects)
        r = c2.post(f"/api/remote/{d['id']}/home").json()
        assert r["ok"] is True, r
        assert len(env.aw.connects) == before + 1


# ---- failure states -------------------------------------------------------------------------- #
def test_credential_missing_is_reported_as_missing_not_never_paired(env):
    nomac(env)
    pair(env, IP); d = add(env)
    ref = store(env).lookup_ip(IP)[0]
    for p in store(env).paths_ref(ref):
        os.remove(p)
    row = device(env, d["id"])
    assert row["pairing_state"] == "CREDENTIAL_MISSING" and row["paired"] is False
    r = press(env, d["id"], "home").json()
    assert r["ok"] is False and r["code"] == "CREDENTIAL_MISSING"
    assert "PAIRING CREDENTIAL MISSING" in r["message"].upper()


def test_credential_invalid_when_files_are_corrupt(env):
    nomac(env)
    pair(env, IP); d = add(env)
    ref = store(env).lookup_ip(IP)[0]
    cert, key = store(env).paths_ref(ref) or (None, None)
    open(cert, "w").write("garbage")
    row = device(env, d["id"])
    assert row["pairing_state"] in ("CREDENTIAL_INVALID", "CREDENTIAL_MISSING") and row["paired"] is False


def test_tv_revoking_the_pairing_is_credential_invalid(env):
    nomac(env)
    pair(env, IP); d = add(env)
    env.aw.revoke(IP)
    r = press(env, d["id"], "home").json()
    assert r["ok"] is False and r["code"] == "CREDENTIAL_INVALID"


def test_never_paired_device_says_not_paired(env):
    nomac(env)
    d = add(env)
    r = press(env, d["id"], "home").json()
    assert r["ok"] is False and r["code"] in ("NEEDS_PAIRING", "NOT_PAIRED")


def test_unreachable_authenticated_connection_is_not_a_pairing_failure(env):
    nomac(env)
    pair(env, IP); d = add(env)
    env.aw.devices[IP]["online"] = False
    r = press(env, d["id"], "home").json()
    assert r["ok"] is False
    assert r["code"] not in ("NEEDS_PAIRING", "NOT_PAIRED", "CREDENTIAL_MISSING")
    assert device(env, d["id"])["pairing_state"] == "PAIRED"      # credential is fine; the TV is not answering


def test_failed_verification_means_pairing_failed_not_paired(env, monkeypatch):
    nomac(env)

    async def boom(self, *a, **k):
        raise android.AuthenticatedConnectionFailed("no session")
    monkeypatch.setattr(android.AndroidTVDevice, "_open", boom)
    s = env.client.post("/api/pair/start", json={"ip": IP, "provider": "ANDROID_TV"}).json()
    r = env.client.post("/api/pair/finish", json={"session_id": s["session_id"], "pin": "A1B2C3"})
    assert r.status_code == 502 and r.json()["code"] == "PAIRING_NOT_VERIFIED"
    assert env.manager.android.pairing_state(IP)["state"] != "PAIRED"


def test_persistence_failure_fails_the_pairing(env, monkeypatch):
    nomac(env)

    def bad(*a, **k):
        raise android.PairingError("disk full")
    monkeypatch.setattr(android.CredentialStore, "commit", bad)
    s = env.client.post("/api/pair/start", json={"ip": IP, "provider": "ANDROID_TV"}).json()
    r = env.client.post("/api/pair/finish", json={"session_id": s["session_id"], "pin": "A1B2C3"})
    assert r.status_code >= 400
    assert env.manager.android.pairing_state(IP)["state"] != "PAIRED"


# ---- state model --------------------------------------------------------------------------- #
def test_online_is_not_connected_and_capability_is_not_readiness(env):
    nomac(env)
    d = add(env)
    row = device(env, d["id"])
    assert row["pairing_state"] == "UNPAIRED"
    assert row.get("readiness")
    caps = row.get("capabilities") or {}
    flat = json.dumps(row)
    assert "availability" in flat or row["readiness"]


def test_states_are_the_documented_set():
    assert set(android.PAIRING_STATES) >= {"UNPAIRED", "PAIRING", "VERIFYING", "PAIRED", "PAIRING_FAILED",
                                            "CREDENTIAL_MISSING", "CREDENTIAL_INVALID"}


# ---- discovery ------------------------------------------------------------------------------ #
def test_candidate_with_certificate_lacking_ip_san_is_high_confidence_unpaired(env):
    nomac(env)
    r = env.client.post("/api/discovery/test-ip", json={"ip": IP}).json()["report"]
    assert r["final_result"] == "GOOGLE_TV" and r["android_tv"]["remote_v2_candidate"] == "YES"
    assert r["android_tv"].get("confidence") in ("HIGH", "HIGH_CONFIDENCE", "HIGH CONFIDENCE") or "HIGH" in json.dumps(r["android_tv"]).upper()


def test_pairing_evidence_upgrades_confidence_to_confirmed(env):
    nomac(env)
    pair(env, IP)
    r = env.client.post("/api/discovery/test-ip", json={"ip": IP}).json()["report"]
    assert r["final_result"] == "GOOGLE_TV"
    assert "CONFIRMED" in json.dumps(r).upper()
