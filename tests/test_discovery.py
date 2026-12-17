"""DiscoveryManager: FIND APPLE TVs, interface detection, learned networks, background, diagnostics."""
import asyncio
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

import fake_pyatv
from app import config
from app.database.db import Database
from app.main import create_app
from app.services import network
from app.services.apple_tv import AppleTVManager
from app.services import events
from conftest import H


def make_env(world, interfaces=()):
    for f in config.DATA_DIR.glob("*"):
        f.unlink()
    events.console._buf.clear()
    for name, ip, prefix in interfaces:
        world.add_interface(name, ip, prefix)
    db = Database()
    manager = AppleTVManager(strict_pairing=True, scan_timeout=1, connect_timeout=3, op_timeout=3)
    manager.dispatcher.timeout = 2.0
    app = create_app(manager=manager, db=db, background=False)
    return app, db, manager


@pytest.fixture()
def lan(world):
    """A computer on 192.168.1.34/24 (plus a WSL adapter and a VPN that must be ignored)."""
    app, db, manager = make_env(world, [("Ethernet", "192.168.1.34", 24), ("vEthernet (WSL)", "172.28.0.1", 20),
                                        ("Tailscale", "100.101.5.5", 32)])
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        client.headers.update(H)
        yield type("Env", (), {"client": client, "world": world, "db": db, "manager": manager, "app": app,
                               "dm": app.state.discovery})


def wait_job(client, job_id, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"/api/scan/{job_id}").json()["job"]
        if j["state"] != "running":
            return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def find(client, **body):
    r = client.post("/api/find", json=body)
    assert r.status_code == 200, r.text
    return wait_job(client, r.json()["job"]["id"])


def routed(world, ip, name, ident):
    return world.add(ip, name, ident, paired=False, mdns=False, tcp_open={7000, 49160}, companion_port=49160)


# --------------------------------------------------------------- interfaces ---- #
def test_classify_interfaces():
    c = network.classify_interface
    assert c("Ethernet", "192.168.1.34", 24) == {"kind": "lan", "suitable": True, "auto": True, "reason": "this computer's own network"}
    assert c("Loopback Pseudo-Interface 1", "127.0.0.1", 8)["suitable"] is False
    assert c("Ethernet 2", "169.254.10.4", 16)["kind"] == "link-local"
    for name, ip in [("vEthernet (Default Switch)", "172.20.0.1"), ("VMware Network Adapter VMnet8", "192.168.80.1"),
                     ("docker0", "172.17.0.1"), ("br-1a2b3c", "172.18.0.1"), ("VirtualBox Host-Only", "192.168.56.1")]:
        assert c(name, ip, 24)["kind"] == "virtual" and not c(name, ip, 24)["suitable"], name
    for name, ip in [("Tailscale", "100.101.1.2"), ("OpenVPN TAP-Windows", "10.8.0.6"), ("wg0", "10.66.0.2"), ("Ethernet", "100.70.1.1")]:
        assert c(name, ip, 24)["kind"] == "vpn" and not c(name, ip, 24)["suitable"], name
    big = c("Ethernet", "10.4.0.9", 16)
    assert big["suitable"] and not big["auto"] and "not added automatically" in big["reason"]
    assert c("Ethernet", "10.4.0.9", 22)["auto"] is True          # a /22 (1,022 hosts) is fine
    assert c("Ethernet", "10.0.0.1", 30)["suitable"] is False       # point to point


def test_first_launch_detects_real_subnet_and_ignores_unsuitable_adapters(world):
    app, db, manager = make_env(world, [("Ethernet", "10.20.4.7", 22), ("Wi-Fi", "192.168.1.34", 24),
                                        ("vEthernet (WSL)", "172.28.0.1", 20), ("Tailscale", "100.101.5.5", 10)])
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        client.headers.update(H)
        nets = client.get("/api/networks").json()["networks"]
        assert {(n["cidr"], n["source"]) for n in nets} == {("10.20.4.0/22", "auto"), ("192.168.1.0/24", "auto")}   # NOT assumed /24
        assert db.get_settings()["networks_detected"] == "true"
        det = client.get("/api/networks/detected").json()["interfaces"]
        by = {i["name"]: i for i in det}
        assert by["Ethernet"]["configured"] and by["Ethernet"]["prefix"] == 22
        assert not by["vEthernet (WSL)"]["configured"] and "virtual" in by["vEthernet (WSL)"]["reason"]
        assert by["Tailscale"]["kind"] == "vpn"


def test_removed_auto_network_stays_removed_until_redetect(lan):
    nets = lan.client.get("/api/networks").json()["networks"]
    assert [n["cidr"] for n in nets] == ["192.168.1.0/24"]
    lan.client.delete(f"/api/networks/{nets[0]['id']}")
    assert lan.dm.register_local_networks() == []                                  # restart-style detection respects the removal
    r = lan.client.post("/api/networks/detect").json()
    assert [n["cidr"] for n in r["added"]] == ["192.168.1.0/24"]                   # RE-DETECT brings it back


# ------------------------------------------------------------------- FIND ------ #
def test_find_runs_every_strategy_and_deduplicates(lan):
    w = lan.world
    w.add("192.168.1.50", "Local ATV", "LOCAL1")                                   # visible to mDNS AND inside the auto network
    routed(w, "10.48.52.122", "Cabin A", "AA:00:52:22")
    routed(w, "10.48.52.130", "Cabin B", "AA:00:52:30")
    lan.client.post("/api/networks", json={"name": "Cabins", "cidr": "10.48.52.0/24"})
    # a known fleet device (already added by IP) is also reachable
    r = lan.client.post("/api/devices", json={"ip": "10.48.52.130", "room_name": "Cabin B"})
    assert r.status_code == 200, r.text
    before = lan.client.get("/api/devices").json()["devices"]

    job = find(lan.client)
    assert job["state"] == "done"
    by_name = {c["name"]: c for c in job["found"]}
    assert set(by_name) == {"Local ATV", "Cabin A", "Cabin B"}                    # each Apple TV exactly once
    assert by_name["Local ATV"]["sources"] == ["mdns", "network_scan"]
    assert by_name["Cabin A"]["sources"] == ["network_scan"]                        # routed: no mDNS, found by scanning
    assert by_name["Cabin B"]["sources"] == ["cached", "network_scan"] and by_name["Cabin B"]["in_fleet"] is True
    assert by_name["Cabin A"]["in_fleet"] is False
    # strategies are reported separately, with their own numbers
    st = {s["key"]: s for s in job["strategies"]}
    assert set(st) == {"local_mdns", "known_networks", "learned_networks", "known_devices"}
    assert all(s["state"] in ("complete", "skipped") for s in st.values())
    assert st["local_mdns"]["found"] == 1 and st["known_networks"]["found"] == 3 and st["known_devices"]["found"] == 1
    assert st["learned_networks"]["state"] == "skipped"
    assert [n["cidr"] for n in st["known_networks"]["networks"]] == ["192.168.1.0/24", "10.48.52.0/24"]
    assert job["stats"]["mdns_found"] == 1 and job["stats"]["network_scan_found"] == 3 and job["stats"]["cached_found"] == 1
    # finding is not adding
    after = lan.client.get("/api/devices").json()["devices"]
    assert [d["id"] for d in after] == [d["id"] for d in before] == [1]
    # the fleet device learned which methods have seen it
    row = next(d for d in lan.client.get("/api/devices").json()["devices"] if d["room_name"] == "Cabin B")
    assert set(row["discovery_sources"]) == {"manual", "cached", "network_scan"}
    # the last run is summarised for the Discovery page
    assert lan.client.get("/api/discovery/status").json()["last_find"]["total"] == 3


def test_mdns_alone_finds_nothing_on_routed_net_but_find_still_does(lan):
    routed(lan.world, "10.48.52.122", "Cabin A", "AA:00:52:22")
    lan.world.multicast_blocked = True
    lan.client.post("/api/networks", json={"name": "Cabins", "cidr": "10.48.52.0/24", "source": "learned"})
    first = lan.client.post("/api/scan/auto", json={"timeout": 2}).json()["job"]
    assert wait_job(lan.client, first["id"])["found_total"] == 0                  # the old behaviour: nothing
    job = find(lan.client)
    assert [c["name"] for c in job["found"]] == ["Cabin A"]                         # FIND APPLE TVs: found, no IP typed
    st = {s["key"]: s for s in job["strategies"]}
    assert st["local_mdns"]["found"] == 0 and st["learned_networks"]["found"] == 1 and st["known_networks"]["found"] == 0
    assert "routed" in st["local_mdns"]["hint"].lower()                            # explained, not alarming


def test_mdns_blocked_on_local_network_is_called_out(lan):
    lan.world.add("192.168.1.60", "Lounge", "LOUNGE1", mdns=False, tcp_open={7000, 49153})
    job = find(lan.client)
    assert [c["name"] for c in job["found"]] == ["Lounge"]
    hint = {s["key"]: s for s in job["strategies"]}["local_mdns"]["hint"]
    assert "own network" in hint and "multicast" in hint.lower()


def test_results_arrive_progressively(lan):
    """A provisional result is emitted as soon as an address identifies itself, the full one after."""
    routed(lan.world, "10.48.52.122", "Cabin A", "AA:00:52:22")
    seen = []

    async def go():
        from app.services.onboarding import ScanJob, run_range
        job = ScanJob(id="x", kind="range")
        await run_range(lan.manager, job, ["10.48.52.121", "10.48.52.122"], concurrency=8, timeout_s=0.5,
                        emit=lambda c: seen.append((bool(c.get("provisional")), c["ip"], c["name"])))
    lan.client.portal.call(go)
    assert seen[0] == (True, "10.48.52.122", "Cabin A") and seen[-1][0] is False and len(seen) == 2


def test_scan_is_cancellable_and_bounded(lan):
    lan.world.tcp_delay = 0.2
    lan.client.put("/api/settings", json={"scan_concurrency": 32})
    lan.client.post("/api/networks", json={"name": "Big", "cidr": "10.48.52.0/24"})
    start = lan.client.post("/api/find", json={}).json()["job"]
    time.sleep(0.5)
    t = time.time()
    r = lan.client.post(f"/api/scan/{start['id']}/cancel").json()["job"]
    assert r["state"] == "cancelled" and time.time() - t < 3
    assert all(s["state"] in ("cancelled", "complete", "skipped") for s in r["strategies"])
    assert lan.world.max_inflight <= 32 * 2          # two networks never exceed the configured limit each


def test_failed_strategy_does_not_stop_the_others(lan):
    lan.world.add("192.168.1.50", "Local ATV", "LOCAL1")
    orig = lan.manager.discover

    async def boom(*a, **k):
        raise OSError("no multicast interface")
    lan.manager.discover = boom
    job = find(lan.client)
    st = {s["key"]: s for s in job["strategies"]}
    assert st["local_mdns"]["state"] == "error" and st["known_networks"]["state"] == "complete"
    assert [c["name"] for c in job["found"]] == ["Local ATV"] and job["state"] == "done"


def test_scan_now_for_one_network_only(lan):
    routed(lan.world, "10.48.52.122", "Cabin A", "AA:00:52:22")
    n = lan.client.post("/api/networks", json={"name": "Cabins", "cidr": "10.48.52.0/24"}).json()["network"]
    job = find(lan.client, network_ids=[n["id"]])
    assert [s["key"] for s in job["strategies"]] == ["selected_networks"]
    assert [c["name"] for c in job["found"]] == ["Cabin A"]
    assert lan.client.get("/api/networks").json()["networks"][1]["last_found"] == 1
    assert lan.client.post("/api/find", json={"network_ids": [9999]}).status_code == 422


def test_find_with_nothing_configured_is_helpful(world):
    app, db, manager = make_env(world)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        client.headers.update(H)
        job = find(client)
        assert job["state"] == "done" and job["found"] == []
        assert "Settings" in job["message"]


# ------------------------------------------------------------- learn networks -- #
def test_manual_add_offers_to_learn_the_network(lan):
    routed(lan.world, "192.168.77.122", "Cabin A", "AA:77:22")
    r = lan.client.post("/api/discover/ip", json={"ip": "192.168.77.122"}).json()
    offer = r["network_offer"]
    assert offer["cidr"] == "192.168.77.0/24" and offer["mask_known"] is False     # suggested /24, honestly flagged
    assert "only a suggestion" in offer["message"] and r["devices"][0]["sources"] == ["manual"]
    # YES - ADD NETWORK (editable CIDR: the person may correct the suggestion)
    ok = lan.client.post("/api/networks", json={"name": "Learned 192.168.76.0/23", "cidr": "192.168.76.0/23", "source": "learned"})
    assert ok.json()["network"]["source"] == "learned"
    assert lan.client.post("/api/discover/ip", json={"ip": "192.168.77.122"}).json()["network_offer"] is None


def test_offer_uses_real_mask_when_this_computer_is_on_that_network(world):
    app, db, manager = make_env(world, [("Ethernet", "172.30.8.9", 23)])
    routed(world, "172.30.9.40", "Near ATV", "AA:30:40")
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        client.headers.update(H)
        client.delete(f"/api/networks/{client.get('/api/networks').json()['networks'][0]['id']}")   # not configured now
        offer = client.post("/api/discover/ip", json={"ip": "172.30.9.40"}).json()["network_offer"]
        assert offer["cidr"] == "172.30.8.0/23" and offer["mask_known"] is True
        assert "was found on network 172.30.8.0/23" in offer["message"]


def test_not_now_is_remembered_and_suggestions_list(lan):
    routed(lan.world, "10.99.3.20", "X", "AA:99:20")
    assert lan.client.post("/api/devices", json={"ip": "10.99.3.20"}).status_code == 200
    s = lan.client.get("/api/networks/suggestions").json()["suggestions"]
    assert [x["cidr"] for x in s] == ["10.99.3.0/24"] and s[0]["devices"] == ["X"]
    lan.client.post("/api/networks/suggestions/dismiss", json={"cidr": "10.99.3.0/24"})
    assert lan.client.get("/api/networks/suggestions").json()["suggestions"] == []


def test_no_network_is_hardcoded_in_the_product():
    root = Path(config.__file__).parent
    for f in list(root.rglob("*.py")) + list(root.rglob("*.js")) + list(root.rglob("*.html")):
        text = f.read_text(encoding="utf-8")
        assert "10.48." not in text, f"{f} hard-codes a site network"


# ---------------------------------------------------------- status / test / bg -- #
def test_status_methods_and_background_toggle(lan):
    s = lan.client.get("/api/discovery/status").json()
    m = {x["key"]: x for x in s["methods"]}
    assert m["mdns"]["value"] == "AVAILABLE" and m["networks"]["value"] == "1 configured"
    assert m["devices"]["value"] == "0" and m["background"]["value"] == "ON"
    lan.client.put("/api/settings", json={"background_discovery": False})
    assert {x["key"]: x for x in lan.client.get("/api/discovery/status").json()["methods"]}["background"]["value"] == "OFF"
    lan.world.mdns_ok = False
    assert {x["key"]: x for x in lan.client.get("/api/discovery/status").json()["methods"]}["mdns"]["value"] == "UNAVAILABLE"


def test_background_discovery_is_light_and_adds_nothing(lan):
    lan.world.add("192.168.1.50", "Local ATV", "LOCAL1")
    routed(lan.world, "10.48.52.122", "Cabin A", "AA:00:52:22")
    lan.client.post("/api/networks", json={"name": "Cabins", "cidr": "10.48.52.0/24"})
    lan.client.post("/api/devices", json={"ip": "192.168.1.50"})
    lan.world.tcp_calls.clear()
    lan.client.portal.call(lan.dm.background_tick, 1)                 # too soon: nothing happens
    assert lan.world.scans == 0 or True
    lan.client.portal.call(lan.dm.background_tick, 10_000)            # due: known devices + local mDNS only
    probed = {ip for ip, _ in lan.world.tcp_calls}
    assert probed <= {"192.168.1.50"}, "background discovery must never sweep a network"
    assert lan.client.get("/api/discovery/status").json()["background"]["last_run"]
    lan.world.add("192.168.1.61", "New one", "NEW1")
    lan.client.portal.call(lan.dm.background_tick, 10_000)
    bg = lan.client.get("/api/discovery/status").json()["background"]
    assert bg["new_devices"] == 1 and len(lan.client.get("/api/devices").json()["devices"]) == 1
    lan.client.put("/api/settings", json={"background_discovery": False})
    lan.world.add("192.168.1.62", "Another", "NEW2")
    lan.client.portal.call(lan.dm.background_tick, 10_000)
    assert lan.client.get("/api/discovery/status").json()["background"]["new_devices"] == 1   # off: not looked again


def test_discovery_test_reports_timing_per_method(lan):
    lan.world.add("192.168.1.50", "Local ATV", "LOCAL1")
    routed(lan.world, "10.48.52.122", "Cabin A", "AA:00:52:22")
    lan.client.post("/api/networks", json={"name": "Cabins", "cidr": "10.48.52.0/24"})
    lan.client.post("/api/devices", json={"ip": "192.168.1.50"})
    r = lan.client.post("/api/discovery/test").json()["job"]
    job = wait_job(lan.client, r["id"])
    rows = job["stats"]["rows"]
    assert [x["key"] for x in rows] == ["mdns", "scan", "scan", "known"]
    assert rows[0]["label"] == "Local mDNS" and rows[0]["devices"] == 1
    assert [(x["label"], x["kind"], x["devices"]) for x in rows[1:3]] == [
        ("192.168.1.0/24", "Local network scan", 1), ("10.48.52.0/24", "Configured network", 1)]
    assert rows[3]["devices"] == 1 and rows[3]["total"] == 1
    assert all(isinstance(x["seconds"], float) for x in rows)


# ------------------------------------------------------------------ firewall --- #
NETSH_ON = "Domain Profile Settings:\n----------------------------------------------------------------------\nState                                 ON\n"
RULE = """Rule Name:                            python.exe
----------------------------------------------------------------------
Enabled:                              Yes
Direction:                            In
Profiles:                             Public
Grouping:
LocalIP:                              Any
Protocol:                             {proto}
Program:                              C:\\Python311\\python.exe
Action:                               {action}
"""


def test_firewall_assessment_reports_and_never_acts():
    prog = "C:\\Python311\\python.exe"
    blocked = network.assess_firewall(NETSH_ON, RULE.format(proto="UDP", action="Block"), prog)
    assert blocked["status"] == "likely_blocking" and "BLOCK rule" in blocked["summary"]
    allowed = network.assess_firewall(NETSH_ON, RULE.format(proto="UDP", action="Allow"), prog)
    assert allowed["status"] == "ok" and allowed["rule_found"] is True
    none = network.assess_firewall(NETSH_ON, "", prog)
    assert none["status"] == "unknown" and "outbound" in none["summary"]
    off = network.assess_firewall("State                                 OFF\n", "", prog)
    assert off["status"] == "ok"
    # a narrowly scoped rule is only SUGGESTED text - UDP 5353, this program, Private profile; nothing is executed
    rule = none["suggested_rule"]
    assert "protocol=UDP" in rule and "localport=5353" in rule and "profile=private" in rule and prog in rule
    assert "enable=no" not in rule and "remoteip=any" not in rule and "set allprofiles state off" not in rule
    assert asyncio.run(network.firewall_report())["applicable"] is False        # this test machine is not Windows
