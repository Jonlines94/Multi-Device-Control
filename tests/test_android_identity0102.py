"""0.10.2 - Android TV / Google TV identification must be decided by PROTOCOL EVIDENCE, not by whether the
certificate carries a MAC- or IP-shaped identity.

Real-hardware finding (v0.10.1): 10.48.52.40 - ping PASS, TCP 6466/6467 OPEN, Apple ports TIMEOUT - was reported
UNKNOWN HOST with "the certificate carried no usable device address", because OUR code insisted that the last
certificate-CN segment (which androidtvremote2 returns as `mac` without checking it) look like a MAC address.

These tests prove the LOGIC against a simulated device whose certificate has no MAC and no IP SAN. They do not
prove behaviour on real Google TV hardware."""
import asyncio

import pytest

from app.providers import android
from app.providers.base import DeviceUnreachable
from app.services.fleet import match_managed_ex
from app.services.identify import IdentifyEngine, ScanSettings
from conftest import add_to_fleet
from test_android import MAC, pair, tv

IP = "10.48.52.40"          # the real device from the hardware report
NO_MAC_TOKEN = "Streamer-01"


def engine(env):
    return IdentifyEngine(env.manager, ScanSettings.from_settings(env.db.get_settings()),
                          matcher=lambda c: match_managed_ex(env.db, c))


def ident(env, ip=IP):
    return asyncio.run(engine(env).identify_device(ip))


def hardware_fixture(env, **kw):
    """10.48.52.40: ping PASS, 6466 + 6467 OPEN, Apple ports TIMEOUT, valid TLS cert with NO MAC and NO IP SAN."""
    kw.setdefault("filtered", (7000, 49152, 49153))
    return tv(env, IP, NO_MAC_TOKEN, name="Google TV Streamer", **kw)


# ================================================================ the real-world regression ====== #
def test_real_hardware_fixture_is_not_unknown_host(env):
    hardware_fixture(env)
    rec = ident(env)
    assert rec.ping_result == "PASS"
    assert rec.port_states[6466] == rec.port_states[6467] == "OPEN"
    assert all(rec.port_states[p] == "TIMEOUT" for p in (7000, 49152, 49153))
    assert rec.final_classification == "GOOGLE_TV" and rec.provider == "ANDROID_TV"
    assert rec.android["confidence"] == android.HIGH
    assert rec.cand["identifier"] is None                        # nothing invented
    assert rec.cand["identity_pending"] is True and rec.cand["ready"] == "NEEDS_PAIRING"
    assert rec.cand["paired"] is False


def test_test_ip_report_shows_the_evidence(env):
    hardware_fixture(env)
    r = env.client.post("/api/discovery/test-ip", json={"ip": IP}).json()["report"]
    a = r["android_tv"]
    assert r["final_result"] == "GOOGLE_TV"
    assert a["remote_v2_candidate"] == "YES"
    assert a["tls_handshake_6467"] == "PASS" and a["tls_handshake_6466"] == "PASS"
    assert a["certificate"] == "PRESENT"
    assert a["certificate_ip_identity"] == "NOT PRESENT" and "Not required" in a["certificate_ip_identity_note"]
    assert a["protocol_identification"] == "PASS" and a["confidence"] == android.HIGH
    assert a["pairing_state"] == "UNPAIRED" and a["identity"].startswith("PENDING")
    assert a["stable_identifier"] is None
    assert any("no MAC-style identity" in t for t in r["why"] + a["evidence"])


def test_discovery_is_read_only_it_never_starts_pairing(env):
    hardware_fixture(env)
    ident(env)
    env.client.post("/api/discovery/test-ip", json={"ip": IP})
    env.client.post("/api/scan/range", json={"target": "10.48.52.40"})
    assert env.aw.pair_attempts == [] and env.aw.connects == []


def test_certificate_ip_san_is_irrelevant_either_way(env):
    tv(env, "10.48.52.41", NO_MAC_TOKEN, san_ips=("203.0.113.9",))     # SAN holds a DIFFERENT address
    tv(env, "10.48.52.42", NO_MAC_TOKEN)                               # no SAN at all
    a, b = ident(env, "10.48.52.41"), ident(env, "10.48.52.42")
    assert a.final_classification == b.final_classification == "GOOGLE_TV"
    assert a.android["cert_ip_identity"] == "NOT PRESENT" or a.android["cert_san_ips"] == ["203.0.113.9"]


# ================================================================ confidence levels ====== #
def test_mac_identity_plus_remote_convention_is_confirmed(env):
    tv(env, "10.48.52.43", MAC)
    rec = ident(env, "10.48.52.43")
    assert rec.final_classification == "GOOGLE_TV" and rec.android["confidence"] == android.CONFIRMED
    assert rec.cand["identifier"] == MAC and rec.cand["identity_pending"] is False


def test_both_ports_open_tls_on_both_without_the_convention_is_high(env):
    tv(env, "10.48.52.44", "xyz", cert_cn="Some Vendor Device")
    rec = ident(env, "10.48.52.44")
    assert rec.final_classification == "GOOGLE_TV" and rec.android["confidence"] == android.HIGH


def test_only_6467_open_with_the_convention_is_high(env):
    tv(env, "10.48.52.45", NO_MAC_TOKEN, tcp_open={6467})
    rec = ident(env, "10.48.52.45")
    assert rec.open_ports == [6467]
    assert rec.final_classification == "GOOGLE_TV" and rec.android["confidence"] == android.HIGH


def test_only_6466_open_with_the_convention_is_high(env):
    tv(env, "10.48.52.46", NO_MAC_TOKEN, tcp_open={6466})
    rec = ident(env, "10.48.52.46")
    assert rec.open_ports == [6466]
    assert rec.final_classification == "GOOGLE_TV" and rec.android["confidence"] == android.HIGH
    assert rec.android["tls_6467"] in ("REFUSED", "NOT TESTED")


def test_only_one_tls_port_without_the_convention_stays_a_candidate(env):
    tv(env, "10.48.52.47", "x", cert_cn="Generic TLS Service", tcp_open={6467})
    tv(env, "10.48.52.48", "x", cert_cn="Generic TLS Service", tcp_open={6466})
    for ip in ("10.48.52.47", "10.48.52.48"):
        rec = ident(env, ip)
        assert rec.final_classification == "UNKNOWN_HOST", ip           # NOT ANDROID_TV_CONFIRMED / HIGH
        assert rec.android["confidence"] == android.CANDIDATE
        assert rec.reason_not_shown == "PROVIDER_IDENTIFICATION_FAILED"
        assert any("candidate only" in t.lower() for t in rec.why)


def test_open_ports_with_no_tls_is_not_an_android_tv(env):
    tv(env, "10.48.52.49", "x", tls_identity=False)                    # 6466 + 6467 open, nothing speaks TLS
    rec = ident(env, "10.48.52.49")
    assert rec.final_classification == "UNKNOWN_HOST"
    assert rec.android["confidence"] == android.CANDIDATE
    assert rec.reason_not_shown == "PROVIDER_IDENTIFICATION_FAILED"


def test_port_alone_is_never_identity_unit_level():
    ev = android.classify_evidence([6466, 6467], None, None, None)
    assert ev["level"] == android.CANDIDATE
    assert android.classify_evidence([], None, None, None)["level"] == android.NO_EVIDENCE
    ok = {"handshake": "PASS", "marker": False, "token": "x"}
    assert android.classify_evidence([6467], None, ok, None)["level"] == android.CANDIDATE
    assert android.classify_evidence([6466, 6467], None, ok, {**ok})["level"] == android.HIGH
    assert android.classify_evidence([6467], None, {**ok, "marker": True}, None)["level"] == android.HIGH
    assert android.classify_evidence([6467], None, {**ok, "marker": True, "token": MAC}, None)["level"] == android.CONFIRMED


def test_identification_timeout_is_still_retried_once(env, monkeypatch):
    hardware_fixture(env)
    prov, real, calls = env.manager.android, env.manager.android.identify_assessed, []

    async def flaky(ip, ports=None, timeout=4.0):
        calls.append(timeout)
        if len(calls) == 1:
            return None, {"outcome": "TIMEOUT", "detail": "no TLS identity", "level": "UNKNOWN_HOST", "reasons": []}
        return await real(ip, ports, timeout)
    monkeypatch.setattr(prov, "identify_assessed", flaky)
    rec = ident(env)
    assert len(calls) == 2 and rec.provider_retried and rec.final_classification == "GOOGLE_TV"


# ================================================================ scanning, adding, pairing ====== #
def test_subnet_scan_lists_the_no_mac_device_and_keeps_the_candidate_out(env):
    hardware_fixture(env)
    tv(env, "10.48.52.47", "x", cert_cn="Generic TLS Service", tcp_open={6467})
    r = env.client.post("/api/scan/range", json={"target": "10.48.52.0/24"}).json()["job"]["id"]
    import time
    for _ in range(300):
        j = env.client.get(f"/api/scan/{r}").json()["job"]
        if j["state"] != "running":
            break
        time.sleep(0.05)
    ips = {c["ip"]: c for c in j["found"]}
    assert IP in ips and ips[IP]["provider"] == "ANDROID_TV" and ips[IP]["identity_pending"] is True
    assert "10.48.52.47" not in ips                                     # candidate only: engineering view, never listed as a device
    assert j["scan"]["summary"]["google_tvs"] == 1 and j["scan"]["summary"]["unknown_candidates"] == 1


def test_add_before_pairing_uses_a_marked_placeholder_then_pairing_settles_the_identity(env):
    hardware_fixture(env)
    g = env.client.post("/api/groups", json={"name": "Cabins"}).json()
    gid = (g.get("group") or g)["id"]
    r = env.client.post("/api/devices", json={"ip": IP, "room_name": "Crew Mess", "group_ids": [gid]})
    assert r.status_code == 200, r.text
    row = r.json()["device"]
    assert row["identifier"] == "PENDING:" + IP and row["provider"] == "ANDROID_TV"
    # already managed (matched by address because it has no identity yet) - not a discovery failure, not a duplicate
    rec = ident(env)
    assert rec.fleet["managed"] is True and rec.fleet["method"] == "IP" and rec.reason_not_shown == "ALREADY_MANAGED"
    assert env.client.post("/api/devices", json={"ip": IP}).status_code == 409
    # pair: identity is settled in place
    res = pair(env, IP)
    assert res["identifier"].startswith("CERT:") and res["identity_kind"] == "CERT_FINGERPRINT"
    devs = env.client.get("/api/devices").json()["devices"]
    assert len(devs) == 1 and devs[0]["id"] == row["id"]
    assert devs[0]["identifier"] == res["identifier"] and devs[0]["room_name"] == "Crew Mess"
    assert env.client.get(f"/api/groups/{gid}").json()["group"]["device_ids"] == [row["id"]]      # group membership survived
    # afterwards it matches by STABLE ID (the certificate-derived alias), not by address
    rec2 = ident(env)
    assert rec2.fleet["managed"] is True and rec2.fleet["method"] == "STABLE_ID"
    assert rec2.cand["paired"] is True


def test_pairing_a_device_with_a_mac_keeps_the_mac_identity(env):
    tv(env, "10.48.52.43", MAC)
    res = pair(env, "10.48.52.43")
    assert res["identifier"] == MAC and res["identity_kind"] == "MAC"


def test_pairing_is_refused_without_protocol_evidence(env):
    tv(env, "10.48.52.49", "x", tls_identity=False)
    r = env.client.post("/api/pair/start", json={"ip": "10.48.52.49", "provider": "ANDROID_TV"})
    assert r.status_code >= 400
    assert env.aw.pair_attempts == []                                  # no pairing request reached the device


def test_two_no_mac_devices_do_not_collapse_into_one(env):
    tv(env, "10.48.52.50", "same", name="A")
    tv(env, "10.48.52.51", "same", name="B")
    a, b = ident(env, "10.48.52.50"), ident(env, "10.48.52.51")
    assert a.cand["identifier"] is None and b.cand["identifier"] is None
    assert a.reason_not_shown != "DUPLICATE_STABLE_ID" and b.reason_not_shown != "DUPLICATE_STABLE_ID"


def test_known_device_refresh_of_a_pending_device_is_not_a_different_device(env):
    hardware_fixture(env)
    env.client.post("/api/devices", json={"ip": IP})
    r = env.client.post("/api/find", json={})
    assert r.status_code == 200
    d = env.client.get("/api/devices").json()["devices"]
    assert len(d) == 1


def test_apple_tv_identification_is_untouched(env):
    env.world.add("10.48.52.21", "Cabin Apple", "APL1", paired=False, mdns=False, tcp_open={7000, 49160}, companion_port=49160)
    rec = ident(env, "10.48.52.21")
    assert rec.final_classification == "APPLE_TV" and rec.cand["identifier"] == "APL1"
