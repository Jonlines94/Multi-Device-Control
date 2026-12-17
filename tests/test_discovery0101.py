"""0.10.1 - discovery reliability: the shared identification engine, ping-independence, staged timeouts,
retries, per-address diagnostics ("why was it not shown?"), TEST IP, the known-IP comparison, fleet matching,
CIDR handling, multiple networks, cancellation, bounded concurrency and progressive results.

These tests prove the LOGIC against simulated networks. They do not prove discovery on a real network;
that needs the steps in docs/DISCOVERY_KNOWN_IP_TEST.md."""
import asyncio
import json
import time

import pytest

import fake_pyatv
from app import config
from app.database.db import SCHEMA_VERSION
from app.services import identify, network
from app.services.fleet import match_managed_ex
from app.services.identify import IdentifyEngine, ScanSettings
from conftest import add_to_fleet
from test_android import MAC, tv

NET = "10.48.52.0/24"


# ------------------------------------------------------------------ helpers ---- #
def wait_job(client, job_id, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"/api/scan/{job_id}").json()["job"]
        if j["state"] != "running":
            return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def scan_range(env, target, **body):
    r = env.client.post("/api/scan/range", json={"target": target, **body})
    assert r.status_code == 200, r.text
    jid = r.json()["job"]["id"]
    j = wait_job(env.client, jid)
    j["_id"] = jid
    return j


def diag(env, job, **params):
    q = "&".join(f"{k}={v}" for k, v in params.items())
    r = env.client.get(f"/api/discovery/diagnostics?job={job['_id'] if '_id' in job else job['id']}" + (f"&{q}" if q else ""))
    assert r.status_code == 200, r.text
    return r.json()


def rows_by_ip(d):
    return {r["ip"]: r for r in d["rows"]}


def apple(env, ip="10.48.52.21", name="Cabin Apple", ident="APL1", **kw):
    kw.setdefault("paired", False)
    kw.setdefault("mdns", False)
    kw.setdefault("tcp_open", {7000, 49160})
    kw.setdefault("companion_port", 49160)
    return env.world.add(ip, name, ident, **kw)


def engine(env, **over):
    return IdentifyEngine(env.manager, ScanSettings.from_settings(env.db.get_settings(), **over),
                          matcher=lambda c: match_managed_ex(env.db, c))


def run(env, fn, **over):
    async def go():
        return await fn(engine(env, **over))
    return asyncio.run(go())


# ============================================================ ping is never required ====== #
def test_icmp_failure_apple_protocol_success(env):
    apple(env, icmp=False)
    j = scan_range(env, "10.48.52.15 - 10.48.52.30")
    assert [c["ip"] for c in j["found"]] == ["10.48.52.21"] and j["found"][0]["provider"] == "APPLE_TV"
    rec = rows_by_ip(diag(env, j))["10.48.52.21"]
    assert rec["ping_result"] == "FAIL"                       # ping failed ...
    assert rec["final_classification"] == "APPLE_TV"          # ... and it did not matter


def test_icmp_failure_android_protocol_success(env, monkeypatch):
    tv(env, "10.48.52.22", mac=MAC, name="Cabin Google")
    real = network.ping

    async def no_icmp(ip, timeout=1.5):
        return False if ip == "10.48.52.22" else await real(ip, timeout)
    monkeypatch.setattr(network, "ping", no_icmp)
    j = scan_range(env, "10.48.52.15 - 10.48.52.30")
    assert [(c["ip"], c["provider"]) for c in j["found"]] == [("10.48.52.22", "ANDROID_TV")]
    rec = rows_by_ip(diag(env, j))["10.48.52.22"]
    assert rec["ping_result"] == "FAIL" and rec["final_classification"] == "GOOGLE_TV"


def test_ping_never_decides_anything_even_when_unavailable(env, monkeypatch):
    apple(env)

    async def broken(ip, timeout=1.5):
        raise OSError("ping.exe missing")
    monkeypatch.setattr(network, "ping", broken)
    rec = run(env, lambda e: e.identify_device("10.48.52.21"))
    assert rec.final_classification == "APPLE_TV" and rec.ping_result == "UNAVAILABLE"


def test_ping_only_host_is_not_listed_as_a_candidate(env, monkeypatch):
    """DO NOT make discovery look better by listing everything that answers ping."""
    ghost = apple(env, "10.48.52.40", "Firewalled", "FW1")
    real = network.probe_tcp

    async def filtered(ip, port, timeout=0.8):
        if ip == "10.48.52.40":
            return network.TcpResult(ip, port, "filtered", 1, "no answer")
        return await real(ip, port, timeout)
    monkeypatch.setattr(network, "probe_tcp", filtered)
    j = scan_range(env, "10.48.52.35 - 10.48.52.45")
    assert j["found"] == []
    d = diag(env, j)
    rec = rows_by_ip(d)["10.48.52.40"]
    assert rec["ping_result"] == "PASS" and rec["final_classification"] == "UNKNOWN_HOST"
    assert rec["reason_not_shown"] == "ALL_PROBES_TIMEOUT" and rec["candidate"] is False
    assert "firewalled" in " ".join(rec["why"]).lower()
    assert diag(env, j, view="unknown")["rows_total"] == 0       # it is not an unknown CANDIDATE either
    assert ghost["ip"] == "10.48.52.40"


def test_mdns_unavailable_routed_apple_is_still_detected(env):
    env.world.multicast_blocked = True
    env.world.mdns_ok = False
    apple(env)
    j = scan_range(env, "10.48.52.15 - 10.48.52.30")
    c = j["found"][0]
    assert c["ip"] == "10.48.52.21" and c["method"] == "ip-probe"        # identified over AirPlay /info, no mDNS
    assert "service_cache" not in c


# ======================================================= staged timeouts, retry, slow ===== #
def test_slow_provider_response_still_identifies(env, monkeypatch):
    apple(env)
    real = network.airplay_info

    async def slow(ip, port=7000, timeout=3.0):
        await asyncio.sleep(0.4)
        return await real(ip, port, timeout)
    monkeypatch.setattr(network, "airplay_info", slow)
    rec = run(env, lambda e: e.identify_device("10.48.52.21"))
    assert rec.final_classification == "APPLE_TV" and rec.duration_ms >= 400
    assert rec.provider_retried is False


def test_apple_identification_timeout_is_retried_once(env, monkeypatch):
    apple(env)
    real = network.airplay_info
    calls = []

    async def flaky(ip, port=7000, timeout=3.0):
        calls.append(timeout)
        if len(calls) == 1:
            return network.AirPlayInfo(ip=ip, port=port, ok=False, reason="timed out")
        return await real(ip, port, timeout)
    monkeypatch.setattr(network, "airplay_info", flaky)
    rec = run(env, lambda e: e.identify_device("10.48.52.21"), identify_timeout=2.0, identify_retry_timeout=7.0)
    assert rec.final_classification == "APPLE_TV" and rec.provider_retried is True
    assert calls == [2.0, 7.0]                                # a short first attempt, ONE longer retry


def test_identification_retry_is_bounded(env, monkeypatch):
    apple(env)
    calls = []

    async def dead(ip, port=7000, timeout=3.0):
        calls.append(ip)
        return network.AirPlayInfo(ip=ip, port=port, ok=False, reason="timed out")
    monkeypatch.setattr(network, "airplay_info", dead)
    rec = run(env, lambda e: e.identify_device("10.48.52.21", deep=False))
    assert len(calls) == 2                                   # first attempt + exactly one retry, never more
    assert rec.final_classification == "UNKNOWN_HOST" and rec.reason_not_shown == "PROVIDER_IDENTIFICATION_FAILED"
    assert rec.probes["AIRPLAY_INFO"]["outcome"] == "TIMEOUT"
    assert "timed out" in " ".join(rec.why).lower()


def test_android_identification_timeout_is_retried_once(env, monkeypatch):
    tv(env, "10.48.52.22", mac=MAC)
    prov = env.manager.android
    real = prov.identify_assessed
    calls = []

    async def flaky(ip, ports=None, timeout=4.0):
        calls.append(timeout)
        if len(calls) == 1:
            return None, {"outcome": "TIMEOUT", "detail": "no TLS identity", "level": "UNKNOWN_HOST", "reasons": []}
        return await real(ip, ports, timeout)
    monkeypatch.setattr(prov, "identify_assessed", flaky)
    rec = run(env, lambda e: e.identify_device("10.48.52.22"))
    assert rec.final_classification == "GOOGLE_TV" and rec.provider_retried is True and len(calls) == 2


def test_silent_address_gets_one_longer_second_chance(env, monkeypatch):
    """A dropped first SYN must not make a device vanish."""
    apple(env)
    real = network.probe_tcp
    seen = {}

    async def lossy(ip, port, timeout=0.8):
        key = (ip, port)
        seen[key] = seen.get(key, 0) + 1
        if ip == "10.48.52.21" and seen[key] == 1:
            return network.TcpResult(ip, port, "filtered", 1, "no answer")
        return await real(ip, port, timeout)
    monkeypatch.setattr(network, "probe_tcp", lossy)
    j = scan_range(env, "10.48.52.15 - 10.48.52.30")
    assert [c["ip"] for c in j["found"]] == ["10.48.52.21"]
    rec = rows_by_ip(diag(env, j))["10.48.52.21"]
    assert rec["retried"] is True and rec["final_classification"] == "APPLE_TV"
    assert j["scan"]["summary"]["retried_addresses"] >= 1


def test_retry_uses_longer_timeouts_and_can_be_disabled(env):
    s = ScanSettings.from_settings({"scan_concurrency": 64, "scan_timeout_ms": 300})
    assert s.probe_timeout == 1.0 and s.retry_timeout >= 2.0          # never below one second
    assert s.identify_timeout > s.probe_timeout and s.identify_retry_timeout > s.identify_timeout
    apple(env)
    seen = []
    real = network.probe_tcp

    async def spy(ip, port, timeout=0.8):
        seen.append((ip, port, timeout))
        return await real(ip, port, timeout)
    network.probe_tcp = spy
    try:
        rec = run(env, lambda e: e.identify_device("10.48.99.99"), retry_silent=False)
    finally:
        network.probe_tcp = real
    assert rec.final_classification == "NO_RESPONSE" and rec.retried is False
    assert {p for _, p, _ in seen} == set(identify.PROBE_PORTS)


# ==================================================== unknown hosts / protocol evidence ==== #
def test_unknown_host_with_apple_like_port_is_not_an_apple_tv(env):
    env.world.add("10.48.52.30", "Windows PC", "PC1", mdns=False, tcp_open={49152}, info_ok=False)
    j = scan_range(env, "10.48.52.25 - 10.48.52.35")
    assert j["found"] == []                                              # NOT classified from one open port
    d = diag(env, j)
    rec = rows_by_ip(d)["10.48.52.30"]
    assert rec["final_classification"] == "UNKNOWN_HOST" and rec["candidate"] is True
    assert rec["candidate_strength"] == "weak" and rec["open_ports"] == [49152]
    assert rec["reason_not_shown"] == "PROVIDER_IDENTIFICATION_FAILED"
    assert "PYATV_UNICAST" in rec["provider_probe_attempted"]
    assert j["scan"]["summary"]["unknown_candidates"] == 1
    assert diag(env, j, view="unknown")["rows_total"] == 1


def test_airplay_open_but_info_refused_is_unknown_with_a_reason(env):
    env.world.add("10.48.52.31", "Locked", "LK1", mdns=False, tcp_open={7000}, info_ok=False)
    rec = run(env, lambda e: e.identify_device("10.48.52.31"))
    assert rec.final_classification == "UNKNOWN_HOST" and rec.candidate_strength == "strong"
    assert rec.probes["AIRPLAY_INFO"]["outcome"] == "FAIL" and "HTTP 403" in rec.probes["AIRPLAY_INFO"]["detail"]


def test_airplay_device_that_is_not_an_apple_tv(env):
    env.world.add("10.48.52.32", "Kitchen speaker", "HP1", mdns=False, tcp_open={7000}, model="AudioAccessory5,1")
    rec = run(env, lambda e: e.identify_device("10.48.52.32"))
    assert rec.final_classification == "UNKNOWN_HOST" and rec.reason_not_shown == NO_SUPPORTED


NO_SUPPORTED = "NO_SUPPORTED_PROTOCOL"


def test_unknown_host_with_android_like_port_is_not_a_google_tv(env):
    tv(env, "10.48.52.99", mac="AA:BB:CC:00:00:99", name="Not a TV", tls_identity=False)
    j = scan_range(env, "10.48.52.95 - 10.48.52.105")
    assert j["found"] == []
    rec = rows_by_ip(diag(env, j))["10.48.52.99"]
    assert rec["final_classification"] == "UNKNOWN_HOST" and rec["open_ports"] == [6466, 6467]
    assert rec["provider_probe_result"]["ANDROID_TLS"]["outcome"] == "FAIL"
    assert rec["reason_not_shown"] == "PROVIDER_IDENTIFICATION_FAILED"


def test_responding_host_with_no_streaming_ports(env):
    env.world.add("10.48.52.50", "Printer", "PR1", mdns=False, tcp_open=set(), info_ok=False)
    j = scan_range(env, "10.48.52.45 - 10.48.52.55")
    rec = rows_by_ip(diag(env, j))["10.48.52.50"]
    assert rec["final_classification"] == "UNKNOWN_HOST" and rec["reason_not_shown"] == NO_SUPPORTED
    assert rec["candidate"] is False                                     # it answered, but it is not a candidate


def test_empty_addresses_say_why(env):
    j = scan_range(env, "10.48.52.1 - 10.48.52.4")
    d = diag(env, j)
    assert d["rows_total"] == 4
    for r in d["rows"]:
        assert r["final_classification"] == "NO_RESPONSE" and r["reason_not_shown"] == "ALL_PROBES_TIMEOUT"
        assert r["retried"] is True and r["ports_tested"] == [7000, 49152, 49153, 6466, 6467]
    assert d["summary"]["timeouts"] == 4 and d["summary"]["addresses_checked"] == 4


# =========================================================================== fleet matching ==== #
def test_already_managed_is_hidden_but_explained(env):
    apple(env)
    add_to_fleet(env, "10.48.52.21")
    j = scan_range(env, "10.48.52.15 - 10.48.52.30")
    assert j["counts"] == {"total": 1, "managed": 1, "new": 0}           # default view hides it
    d = diag(env, j)
    rec = rows_by_ip(d)["10.48.52.21"]
    assert rec["reason_not_shown"] == "ALREADY_MANAGED" and rec["managed"] is True and rec["match_method"] == "STABLE_ID"
    assert d["summary"]["already_managed"] == 1 and diag(env, j, view="managed")["rows_total"] == 1


def test_managed_device_that_changed_ip_is_followed_not_duplicated(env):
    apple(env)
    row = add_to_fleet(env, "10.48.52.21")
    dev = env.world.devices.pop("10.48.52.21")
    dev["ip"] = "10.48.52.55"
    env.world.devices["10.48.52.55"] = dev                              # DHCP moved it
    j = scan_range(env, "10.48.52.15 - 10.48.52.60")
    assert j["counts"]["managed"] == 1 and j["counts"]["new"] == 0
    assert env.db.get_device(row["id"])["ip"] == "10.48.52.55"           # the SAME row follows the stable id
    assert len(env.db.list_devices()) == 1
    with env.db._conn() as c:
        acts = [r[0] for r in c.execute("SELECT action FROM audit_log")]
    assert "device_ip_updated" in acts
    rec = rows_by_ip(diag(env, j))["10.48.52.55"]
    assert rec["match_method"] == "STABLE_ID"


def test_device_answering_at_two_addresses_is_not_moved(env):
    apple(env)
    row = add_to_fleet(env, "10.48.52.21")
    twin = dict(env.world.devices["10.48.52.21"])
    twin["ip"] = "10.48.52.55"
    env.world.devices["10.48.52.55"] = twin                             # same stable id, second address
    j = scan_range(env, "10.48.52.15 - 10.48.52.60")
    assert env.db.get_device(row["id"])["ip"] == "10.48.52.21"           # ambiguous -> nothing is rewritten
    assert len(env.db.list_devices()) == 1


def test_ip_move_never_steals_an_address_another_device_holds(env):
    apple(env, "10.48.52.21", "A", "APL1")
    apple(env, "10.48.52.22", "B", "APL2")
    a = add_to_fleet(env, "10.48.52.21")
    b = add_to_fleet(env, "10.48.52.22")
    env.world.devices["10.48.52.21"]["identifier"] = "APL2"             # A's address now answers as B ...
    env.world.devices.pop("10.48.52.22")                                # ... and B has vanished
    scan_range(env, "10.48.52.15 - 10.48.52.30")
    assert env.db.get_device(b["id"])["ip"] == "10.48.52.22" and env.db.get_device(a["id"])["ip"] == "10.48.52.21"


def test_duplicate_stable_id_in_one_scan(env):
    apple(env, "10.48.52.31", "Eth", "DUP1")
    apple(env, "10.48.52.32", "Wifi", "DUP1")
    j = scan_range(env, "10.48.52.25 - 10.48.52.40")
    assert len(j["found"]) == 1                                          # one device, never two entries
    d = diag(env, j)
    reasons = sorted(r["reason_not_shown"] or "" for r in d["rows"] if r["final_classification"] == "APPLE_TV")
    assert reasons == ["", "DUPLICATE_STABLE_ID"]
    assert d["summary"]["apple_tvs"] == 1 and d["summary"]["duplicates"] == 1


# ================================================================ network sizes / interfaces ==== #
@pytest.mark.parametrize("cidr,hosts", [("10.48.52.0/24", 254), ("192.168.10.0/23", 510), ("10.48.72.0/24", 254),
                                        ("10.0.0.0/30", 2), ("10.0.0.0/31", 2), ("10.0.0.5/32", 1), ("10.0.0.0/22", 1022)])
def test_usable_address_counts(cidr, hosts):
    t = network.parse_targets(cidr)
    assert t.count == hosts and len(set(t.hosts)) == hosts
    if hosts > 2:
        assert cidr.split("/")[0] not in t.hosts or not cidr.endswith(".0/24")   # network address excluded


def test_slash_23_covers_both_halves_and_never_assumes_24(env):
    env.world.add("192.168.10.20", "Low", "LOW1", mdns=False)
    env.world.add("192.168.11.77", "High", "HIGH1", mdns=False)         # only reachable if the mask is honoured
    j = scan_range(env, "192.168.10.0/23")
    assert {c["ip"] for c in j["found"]} == {"192.168.10.20", "192.168.11.77"}
    assert j["scan"]["summary"]["addresses_total"] == 510 and j["scan"]["summary"]["addresses_checked"] == 510


def test_huge_ranges_need_explicit_confirmation(env):
    r = env.client.post("/api/scan/range", json={"target": "10.60.0.0/21"})            # 2,046 addresses
    assert r.status_code == 409 and r.json()["code"] == "CONFIRM_LARGE_SCAN" and r.json()["hosts"] == 2046
    ok = env.client.post("/api/scan/range", json={"target": "10.60.0.0/22"})            # 1,022: fine
    assert ok.status_code == 200
    env.client.post(f"/api/scan/{ok.json()['job']['id']}/cancel")
    big = env.client.post("/api/scan/range", json={"target": "10.60.0.0/21", "confirm_large": True})
    assert big.status_code == 200
    env.client.post(f"/api/scan/{big.json()['job']['id']}/cancel")


def test_find_skips_huge_networks_automatically_but_scans_them_when_asked(env):
    n = env.client.post("/api/networks", json={"name": "Campus", "cidr": "10.64.0.0/20"}).json()
    nid = (n.get("network") or n)["id"]
    r = env.client.post("/api/find", json={})
    j = wait_job(env.client, r.json()["job"]["id"])
    strat = next(s for s in j["strategies"] if s["key"] == "known_networks")
    assert strat["networks"][0]["state"] == "skipped" and "too large" in strat["networks"][0]["note"]
    ask = env.client.post("/api/find", json={"network_ids": [nid]})
    assert ask.status_code == 409 and ask.json()["code"] == "CONFIRM_LARGE_SCAN"


def test_local_interface_filtering_for_windows_adapters():
    c = network.classify_interface
    assert c("Ethernet", "10.48.10.5", 24)["suitable"] is True
    assert c("Ethernet", "169.254.12.9", 16)["kind"] == "link-local"          # APIPA
    assert c("Loopback Pseudo-Interface 1", "127.0.0.1", 8)["suitable"] is False
    assert c("vEthernet (Default Switch)", "172.20.0.1", 20)["kind"] == "virtual"      # Hyper-V
    assert c("vEthernet (WSL)", "172.28.0.1", 20)["suitable"] is False
    assert c("Docker Desktop", "192.168.65.1", 24)["kind"] == "virtual"
    assert c("VMware Network Adapter VMnet8", "192.168.150.1", 24)["kind"] == "virtual"
    assert c("Tailscale", "100.101.5.5", 10)["kind"] == "vpn"
    assert c("Cisco AnyConnect", "10.200.0.4", 24)["kind"] == "vpn"
    assert c("Ethernet 2", "10.1.1.2", 30)["suitable"] is False                 # point-to-point
    big = c("Ethernet", "10.0.0.5", 16)
    assert big["suitable"] is True and big["auto"] is False                       # offered, never auto-scanned


# ============================================================================ multiple networks ==== #
def test_multiple_networks_are_scanned_independently(env):
    env.world.add("10.48.10.5", "Mgmt TV", "M1", mdns=False)
    env.world.add("10.48.30.9", "Guest TV", "G1", mdns=False)
    ids = {}
    for name, cidr in (("Management", "10.48.10.0/28"), ("Storage", "10.48.52.0/28"), ("Guest", "10.48.30.0/28")):
        n = env.client.post("/api/networks", json={"name": name, "cidr": cidr}).json()
        ids[name] = (n.get("network") or n)["id"]
    r = env.client.post("/api/scan/networks", json={})
    j = wait_job(env.client, r.json()["job"]["id"])
    per = {n["network_name"]: n for n in j["scan"]["networks"]}
    assert per["Management"]["apple_tvs"] == 1 and per["Guest"]["apple_tvs"] == 1 and per["Storage"]["apple_tvs"] == 0
    assert all(n["addresses_total"] == 14 for n in per.values())                     # nothing merged into one blob
    assert j["scan"]["summary"]["apple_tvs"] == 2
    # SCAN one network only
    one = env.client.post("/api/scan/networks", json={"network_ids": [ids["Guest"]]})
    j2 = wait_job(env.client, one.json()["job"]["id"])
    assert [c["ip"] for c in j2["found"]] == ["10.48.30.9"] and len(j2["scan"]["networks"]) == 1
    nets = {n["name"]: n for n in env.client.get("/api/networks").json()["networks"]}
    assert nets["Guest"]["last_found"] == 1 and nets["Storage"]["last_found"] == 0


def test_find_one_network_returns_only_that_network(env):
    env.world.add("10.48.10.5", "Mgmt TV", "M1", mdns=False)
    env.world.add("10.48.30.9", "Guest TV", "G1", mdns=False)
    a = env.client.post("/api/networks", json={"name": "Management", "cidr": "10.48.10.0/28"}).json()
    env.client.post("/api/networks", json={"name": "Guest", "cidr": "10.48.30.0/28"})
    r = env.client.post("/api/find", json={"network_ids": [(a.get("network") or a)["id"]]})
    j = wait_job(env.client, r.json()["job"]["id"])
    assert [c["ip"] for c in j["found"]] == ["10.48.10.5"]


# ======================================================== the shared engine / manual IP =========== #
def test_manual_add_scanner_and_test_ip_use_the_same_engine(env, monkeypatch):
    apple(env, "10.48.52.21")
    tv(env, "10.48.52.22", mac=MAC, name="Cabin Google")
    ident, stages = [], []
    real_id, real_stage = IdentifyEngine.identify_device, IdentifyEngine._stage_identify

    async def spy_id(self, ip, **kw):
        ident.append(ip)
        return await real_id(self, ip, **kw)

    async def spy_stage(self, rec, deep):
        stages.append(rec.ip)
        return await real_stage(self, rec, deep)
    monkeypatch.setattr(IdentifyEngine, "identify_device", spy_id)
    monkeypatch.setattr(IdentifyEngine, "_stage_identify", spy_stage)

    env.client.post("/api/discover/ip", json={"ip": "10.48.52.21"})                  # ADD BY IP (identify)
    env.client.post("/api/devices", json={"ip": "10.48.52.21"})                      # ADD (create)
    env.client.post("/api/devices", json={"ip": "10.48.52.22"})                      # ADD (Google TV)
    env.client.post("/api/discovery/test-ip", json={"ip": "10.48.52.21"})            # TEST IP
    env.client.post("/api/discovery/test-ips", json={"ips": "10.48.52.21 10.48.52.22"})
    assert ident.count("10.48.52.21") >= 4 and "10.48.52.22" in ident
    before = len(stages)
    scan_range(env, "10.48.52.15 - 10.48.52.30")                                      # the scanner: same stage code
    assert len(stages) > before and {"10.48.52.21", "10.48.52.22"} <= set(stages)


def test_add_by_ip_response_carries_the_identification_report(env):
    apple(env)
    r = env.client.post("/api/discover/ip", json={"ip": "10.48.52.21"}).json()
    assert r["found"] is True and r["identification"]["final_result"] == "APPLE_TV"
    assert r["devices"][0]["sources"] == ["manual"] and r["devices"][0]["provider"] == "APPLE_TV"
    miss = env.client.post("/api/discover/ip", json={"ip": "10.99.99.99"}).json()
    assert miss["found"] is False and miss["identification"]["final_result"] == "NO_RESPONSE"
    assert miss["identification"]["why"] and miss["diagnostics"]["likely_cause"]


def test_add_by_ip_still_works_for_a_unicast_mdns_only_device(env):
    """The old ADD BY IP accepted a device that only answered unicast Bonjour; it still must."""
    env.world.add("10.48.52.70", "Bonjour only", "BJ1", tcp_open=set(), mdns=True)
    r = env.client.post("/api/discover/ip", json={"ip": "10.48.52.70"}).json()
    assert r["found"] is True and r["devices"][0]["method"] == "mdns-unicast"


def test_add_google_tv_by_ip_uses_the_engine_and_pairs_as_before(env):
    tv(env, "10.48.52.22", mac=MAC)
    r = env.client.post("/api/devices", json={"ip": "10.48.52.22"})
    assert r.status_code == 200 and r.json()["device"]["provider"] == "ANDROID_TV"
    miss = env.client.post("/api/devices", json={"ip": "10.48.52.77"})
    assert miss.status_code == 502 and miss.json()["code"] == "OFFLINE" and miss.json()["why"]


# ================================================================================ TEST IP =========== #
def test_test_ip_shows_every_stage_for_an_apple_tv(env):
    apple(env, "10.48.52.21", paired=False)
    rep = env.client.post("/api/discovery/test-ip", json={"ip": "10.48.52.21"}).json()["report"]
    assert rep["ip"] == "10.48.52.21" and rep["final_result"] == "APPLE_TV"
    ports = {p["port"]: p["state"] for p in rep["network"]["ports"]}
    assert ports == {7000: "OPEN", 49152: "CLOSED", 49153: "CLOSED", 6466: "CLOSED", 6467: "CLOSED"}
    assert rep["network"]["ping"] == "PASS"
    a = rep["apple_tv"]
    assert a["airplay_info"] == "PASS" and a["pyatv_identification"] in ("PASS", "FAIL")
    assert a["airplay_detected"] == "YES" and a["stable_identifier"] == "APL1" and a["name"] == "Cabin Apple"
    assert rep["android_tv"]["remote_v2_candidate"] == "NO"
    assert rep["fleet"] == {"already_managed": "NO", "matched_device": None, "match_method": "None",
                            "managed_ip": None, "ip_changed": False}
    assert rep["timeline"] and rep["duration_ms"] >= 0


def test_test_ip_reports_pyatv_services_when_bonjour_answers(env):
    env.world.add("10.48.52.23", "Salon", "APL3", mdns=True, paired=True)
    rep = env.client.post("/api/discovery/test-ip", json={"ip": "10.48.52.23"}).json()["report"]
    a = rep["apple_tv"]
    assert a["pyatv_identification"] == "PASS" and a["companion_detected"] == "YES" and a["airplay_detected"] == "YES"
    assert a["mrp_detected"] == "NO"


def test_test_ip_google_tv_and_fleet_match(env):
    tv(env, "10.48.52.22", mac=MAC, name="Cabin Google")
    d = env.client.post("/api/devices", json={"ip": "10.48.52.22"}).json()["device"]
    rep = env.client.post("/api/discovery/test-ip", json={"ip": "10.48.52.22"}).json()["report"]
    assert rep["final_result"] == "GOOGLE_TV" and rep["android_tv"]["protocol_identification"] == "PASS"
    assert rep["android_tv"]["remote_v2_candidate"] == "YES"
    assert rep["fleet"]["already_managed"] == "YES" and rep["fleet"]["match_method"] == "Stable ID"
    assert rep["fleet"]["matched_device"] == d["room_name"]
    assert rep["reason_not_shown"] == "ALREADY_MANAGED"


def test_test_ip_explains_failure(env):
    env.world.add("10.48.52.31", "Locked", "LK1", mdns=False, tcp_open={7000}, info_ok=False)
    rep = env.client.post("/api/discovery/test-ip", json={"ip": "10.48.52.31"}).json()["report"]
    assert rep["final_result"] == "UNKNOWN_HOST" and rep["apple_tv"]["airplay_info"] == "FAIL"
    assert "HTTP 403" in rep["apple_tv"]["airplay_info_detail"] and rep["apple_tv"]["pyatv_identification"] == "FAIL"
    assert any("not an identity" in w for w in rep["why"])
    none = env.client.post("/api/discovery/test-ip", json={"ip": "10.48.52.200"}).json()["report"]
    assert none["final_result"] == "NO_RESPONSE" and none["reason_not_shown"] == "ALL_PROBES_TIMEOUT"
    assert {p["state"] for p in none["network"]["ports"]} == {"TIMEOUT"} and none["network"]["retried"] is True
    assert none["why"]


def test_test_ip_rejects_bad_input_and_never_writes(env):
    apple(env)
    assert env.client.post("/api/discovery/test-ip", json={"ip": "not-an-ip"}).status_code == 422
    env.client.post("/api/discovery/test-ip", json={"ip": "10.48.52.21"})
    assert env.db.list_devices() == []                                                 # read-only


def test_known_ip_comparison_table(env):
    apple(env, "10.48.52.122", "A1", "ID1")
    apple(env, "10.48.52.123", "A2", "ID2", info_ok=False, tcp_open={7000})              # Apple TV that does not identify
    tv(env, "10.48.52.124", mac=MAC, name="G1")
    r = env.client.post("/api/discovery/test-ips", json={"ips": "10.48.52.122\n10.48.52.123\n10.48.52.124, 10.48.52.125 banana"})
    assert r.status_code == 200
    body = r.json()
    res = {x["ip"]: x for x in body["rows"]}
    assert list(res) == ["10.48.52.122", "10.48.52.123", "10.48.52.124", "10.48.52.125", "banana"]       # input order kept
    assert res["10.48.52.122"]["final_result"] == "APPLE_TV"
    assert res["10.48.52.123"]["final_result"] == "UNKNOWN_HOST" and res["10.48.52.123"]["why"]
    assert res["10.48.52.124"]["final_result"] == "GOOGLE_TV"
    assert res["10.48.52.125"]["final_result"] == "NO_RESPONSE"
    assert res["banana"]["reason_not_shown"] == "INVALID_ADDRESS"
    assert body["tested"] == 4 and body["invalid"] == 1
    assert env.client.post("/api/discovery/test-ips", json={"ips": " ".join(f"10.1.1.{i}" for i in range(1, 70))}).status_code == 422


# ============================================================ concurrency, progress, cancellation ==== #
def test_worker_and_socket_limits_are_bounded():
    assert ScanSettings.from_settings({"scan_concurrency": 128}).workers == 64
    assert ScanSettings.from_settings({"scan_concurrency": 256}).workers == 64                  # never above 64 workers
    assert ScanSettings.from_settings({"scan_concurrency": 64}).workers == 32
    assert ScanSettings.from_settings({"scan_concurrency": 8}).workers == 4
    assert ScanSettings.from_settings({"scan_concurrency": 99999}).socket_cap == 256


def test_scan_never_exceeds_the_connection_limit_and_is_not_serial(env):
    env.world.tcp_delay = 0.01
    env.client.put("/api/settings", json={"scan_concurrency": 32})
    t0 = time.time()
    j = scan_range(env, NET)
    assert j["state"] == "done"
    assert 8 < env.world.max_inflight <= 32                      # parallel, but bounded by the setting
    assert time.time() - t0 < 20                                  # a /24 is not scanned serially


def test_results_appear_while_the_scan_is_still_running(env):
    apple(env, "10.48.52.2")
    env.world.tcp_delay = 0.02
    env.client.put("/api/settings", json={"scan_concurrency": 8})
    r = env.client.post("/api/scan/range", json={"target": NET})
    jid = r.json()["job"]["id"]
    seen_early = None
    end = time.time() + 30
    while time.time() < end:
        j = env.client.get(f"/api/scan/{jid}").json()["job"]
        if j["found_total"] and j["state"] == "running":
            seen_early = j
            break
        if j["state"] != "running":
            break
        time.sleep(0.05)
    assert seen_early is not None, "the device only appeared after the whole subnet finished"
    live = seen_early["scan"]["live"]
    assert live["checked"] < live["total"] == 254 and live["apple"] == 1
    env.client.post(f"/api/scan/{jid}/cancel")


def test_cancellation_leaves_a_record_for_every_unscanned_address(env):
    env.world.tcp_delay = 0.03
    env.client.put("/api/settings", json={"scan_concurrency": 8})
    r = env.client.post("/api/scan/range", json={"target": NET})
    jid = r.json()["job"]["id"]
    time.sleep(0.4)
    env.client.post(f"/api/scan/{jid}/cancel")
    j = wait_job(env.client, jid)
    assert j["state"] == "cancelled"
    d = env.client.get(f"/api/discovery/diagnostics?job={jid}&limit=2000").json()
    assert d["summary"]["cancelled"] is True and d["summary"]["not_checked"] > 100
    cancelled = [x for x in d["rows"] if x["reason_not_shown"] == "SCAN_CANCELLED"]
    assert len(cancelled) == d["summary"]["not_checked"] and cancelled[0]["final_classification"] == "NOT_CHECKED"
    assert d["rows_total"] == 254                                        # nothing silently vanished


def test_user_exclusions_are_recorded(env):
    apple(env)

    async def go(e):
        found = []
        diag_ = await e.scan(["10.48.52.21", "10.48.52.22"], exclude=["10.48.52.21"], found=found)
        return diag_, found
    d, found = run(env, go)
    assert found == [] and d.records["10.48.52.21"].reason_not_shown == "FILTERED_BY_USER"


def test_large_scans_keep_counts_without_unbounded_memory(env, monkeypatch):
    monkeypatch.setattr(identify, "MAX_RECORDS", 50)
    apple(env, "10.48.52.2")
    hosts = [f"10.48.52.{i}" for i in range(1, 101)]

    async def go(e):
        return await e.scan(hosts)
    d = run(env, go)
    s = d.summary()
    assert s["addresses_checked"] == 100 and s["apple_tvs"] == 1
    assert len(d.records) < 100 and d.dropped_silent > 0 and s["timeouts"] == d.dropped_silent
    assert d.to_dict()["truncated"] is True


# ================================================================================== diagnostics ===== #
def test_diagnostic_record_has_the_required_fields(env):
    apple(env)
    j = scan_range(env, "10.48.52.15 - 10.48.52.30")
    rec = rows_by_ip(diag(env, j))["10.48.52.21"]
    for key in ("ip", "scan_started", "ping_result", "ports_tested", "open_ports", "provider_probe_attempted",
                "provider_probe_result", "duration_ms", "final_classification", "reason_not_shown"):
        assert key in rec, key
    assert rec["scan_started"].endswith("+00:00") and rec["duration_ms"] >= 0


def test_diagnostics_views_and_summary_block(env):
    apple(env, "10.48.52.21")
    tv(env, "10.48.52.22", mac=MAC)
    env.world.add("10.48.52.30", "PC", "PC1", mdns=False, tcp_open={49152}, info_ok=False)
    add_to_fleet(env, "10.48.52.21")
    j = scan_range(env, "10.48.52.15 - 10.48.52.40")
    s = diag(env, j)["summary"]
    assert s["addresses_total"] == 26 and s["addresses_checked"] == 26
    assert (s["apple_tvs"], s["google_tvs"], s["already_managed"], s["unknown_candidates"]) == (1, 1, 1, 1)
    assert s["responding_candidate_hosts"] == 3 and s["timeouts"] == 23 and s["duration_seconds"] >= 0
    assert diag(env, j, view="apple")["rows_total"] == 1 and diag(env, j, view="google")["rows_total"] == 1
    assert diag(env, j, view="not_shown")["rows_total"] == 25                       # 1 managed + 1 unknown + 23 silent
    assert diag(env, j, view="silent")["rows_total"] == 23


def test_diagnostics_without_a_scan_is_a_friendly_empty_state(env):
    d = env.client.get("/api/discovery/diagnostics").json()
    assert d["available"] is False and d["rows"] == []


def test_diagnostics_survive_after_the_job_is_gone_and_leak_no_secrets(env):
    env.world.add("10.48.52.23", "Salon", "APL3", mdns=True, paired=True)
    env.client.post("/api/networks", json={"name": "Storage", "cidr": "10.48.52.16/28"})
    r = env.client.post("/api/find", json={})
    jid = r.json()["job"]["id"]
    wait_job(env.client, jid)
    d = env.client.get("/api/discovery/diagnostics").json()          # newest scan, no job id given
    assert d["available"] is True
    blob = json.dumps(d) + json.dumps(env.client.post("/api/discovery/test-ip", json={"ip": "10.48.52.23"}).json())
    assert fake_pyatv.SECRET not in blob and "credential" not in blob.lower()


def test_find_devices_progress_block_and_unknown_candidates(env):
    apple(env, "10.48.52.21")
    tv(env, "10.48.52.22", mac=MAC)
    env.world.add("10.48.52.30", "PC", "PC1", mdns=False, tcp_open={49153}, info_ok=False)
    n = env.client.post("/api/networks", json={"name": "Storage", "cidr": "10.48.52.0/27"}).json()
    r = env.client.post("/api/find", json={"network_ids": [(n.get("network") or n)["id"]]})
    j = wait_job(env.client, r.json()["job"]["id"])
    assert j["scan"]["summary"]["apple_tvs"] == 1 and j["scan"]["summary"]["google_tvs"] == 1
    assert j["scan"]["unknown_total"] == 1 and j["scan"]["networks"][0]["network"] == "10.48.52.0/27"


# =========================================================== known devices do not need discovery ======= #
def test_known_device_refresh_does_not_depend_on_rediscovery(env):
    env.world.multicast_blocked = True
    env.world.mdns_ok = False
    apple(env)
    d = add_to_fleet(env, "10.48.52.21")
    r = env.client.post("/api/find", json={})
    j = wait_job(env.client, r.json()["job"]["id"])
    known = next(s for s in j["strategies"] if s["key"] == "known_devices")
    assert known["state"] == "complete" and "1/1 reachable" in known["detail"]
    assert env.db.get_device(d["id"])["status"] == "online"


def test_known_device_refresh_notices_a_different_device_at_the_saved_address(env):
    apple(env)
    d = add_to_fleet(env, "10.48.52.21")
    env.world.devices["10.48.52.21"]["identifier"] = "SOMEONE-ELSE"
    r = env.client.post("/api/find", json={})
    j = wait_job(env.client, r.json()["job"]["id"])
    known = next(s for s in j["strategies"] if s["key"] == "known_devices")
    assert "different device" in known["detail"] and "0/1" in known["detail"]
    assert d["id"]


def test_known_device_on_a_saved_service_port_is_reachable(env):
    apple(env, tcp_open={49160}, info_ok=False)                      # only its saved Companion port answers
    rec = run(env, lambda e: e.identify_device("10.48.52.21", deep=False, trace=False, extra_ports=[49160]))
    assert 49160 in rec.open_ports and rec.port_states[49160] == "OPEN"
    assert rec.final_classification == "UNKNOWN_HOST"                # not identified - but reachable on a saved port


# ============================================================================== release hygiene ====== #
def test_this_is_a_non_destructive_bug_fix_release(env):
    assert config.PROJECT_VERSION  # not pinned: every release bumps it (0.14.0)
    assert SCHEMA_VERSION >= 7                                       # 0.11.0 raised it to 8 (additive: Screen Wall)
    env.client.post("/api/groups", json={"name": "Keep me"})
    scan_range(env, "10.48.52.1 - 10.48.52.5")
    assert any(g["name"] == "Keep me" for g in env.client.get("/api/groups").json()["groups"])
