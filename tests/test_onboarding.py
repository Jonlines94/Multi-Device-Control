"""Onboarding: target parsing, scans, routed (no-mDNS) devices, diagnostics, cache, migration, branding."""
import asyncio
import json
import socket
import sqlite3
import time

import pytest

from app import config
from app.services import network
from conftest import add_to_fleet
import fake_pyatv


def wait_job(env, job_id, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        j = env.client.get(f"/api/scan/{job_id}").json()["job"]
        if j["state"] in ("done", "cancelled", "failed"):
            return j
        time.sleep(0.05)
    raise AssertionError("scan did not finish")


# ---------------------------------------------------------------- parsing ---- #
def test_parse_targets_forms():
    assert network.parse_targets("192.168.1.5").hosts == ["192.168.1.5"]
    assert len(network.parse_targets("192.168.1.1 - 192.168.1.254").hosts) == 254
    assert len(network.parse_targets("192.168.1.1-254").hosts) == 254
    assert len(network.parse_targets("192.168.1.0/24").hosts) == 254
    assert network.parse_targets("10.0.0.1, 10.0.0.2\n10.0.0.1").hosts == ["10.0.0.1", "10.0.0.2"]


@pytest.mark.parametrize("bad", ["", "abc", "10.0.0.300", "224.0.0.1", "127.0.0.1", "10.0.0.9-10.0.0.1",
                                 "10.0.0.0/8", "0.0.0.0", "fe80::1-fe80::5"])
def test_parse_targets_rejects(bad):
    with pytest.raises(network.TargetError):
        network.parse_targets(bad)


def test_parse_single_rejects_range():
    with pytest.raises(network.TargetError):
        network.parse_single("10.0.0.1-5")


def test_targets_preview(env):
    r = env.client.post("/api/targets/preview", json={"target": "10.1.0.0/24"}).json()
    assert 254 in r.values() or "254" in json.dumps(r)


# ----------------------------------------------------- real socket probing ---- #
def test_probe_tcp_real_sockets():
    async def go():
        srv = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        free = socket.socket(); free.bind(("127.0.0.1", 0)); closed = free.getsockname()[1]; free.close()
        real_probe = network.probe_tcp
        return srv, port, closed, real_probe
    # the fake layer replaces probe_tcp in-process; grab the real one from the module source
    import importlib
    real = importlib.reload(network)

    async def run():
        srv = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        s = socket.socket(); s.bind(("127.0.0.1", 0)); dead = s.getsockname()[1]; s.close()
        a = await real.probe_tcp("127.0.0.1", port, 1.0)
        b = await real.probe_tcp("127.0.0.1", dead, 1.0)
        srv.close()
        return a, b
    a, b = asyncio.run(run())
    assert a.state == "open" and b.state == "closed" and b.host_alive
    fake_pyatv.install()  # restore patches


# ----------------------------------------------------------------- scans ----- #
def test_range_scan_finds_mdns_invisible_device(env):
    env.world.add("10.48.52.122", "Cabin", "AA:BB:CC:00:00:01", mdns=False, paired=False)
    env.world.add("10.48.52.130", "Salon", "AA:BB:CC:00:00:02")
    r = env.client.post("/api/scan/range", json={"target": "10.48.52.100 - 10.48.52.140"})
    assert r.status_code == 200, r.text
    j = wait_job(env, r.json()["job"]["id"])
    assert j["state"] == "done"
    ips = {c["ip"] for c in j["found"]}
    assert ips == {"10.48.52.122", "10.48.52.130"}
    cabin = next(c for c in j["found"] if c["ip"] == "10.48.52.122")
    assert cabin["ready"] in ("NEEDS_PAIRING",) and cabin["method_label"]
    assert "service_cache" not in cabin
    assert fake_pyatv.SECRET not in json.dumps(j)


def test_range_scan_respects_concurrency_and_cancel(env):
    env.world.tcp_delay = 0.02
    env.client.put("/api/settings", json={"scan_concurrency": 8})
    r = env.client.post("/api/scan/range", json={"target": "10.60.0.0/24"})
    jid = r.json()["job"]["id"]
    time.sleep(0.2)
    env.client.post(f"/api/scan/{jid}/cancel")
    j = wait_job(env, jid)
    assert j["state"] == "cancelled"
    assert env.world.max_inflight <= 8


def test_bad_range_422(env):
    r = env.client.post("/api/scan/range", json={"target": "garbage"})
    assert r.status_code == 422 and "BAD_RANGE" in r.text


def test_networks_crud_and_scan(env):
    env.world.add("10.70.0.20", "Lobby", "AA:BB:CC:00:00:03", mdns=False)
    r = env.client.post("/api/networks", json={"name": "Guest wing", "cidr": "10.70.0.0/28"})
    assert r.status_code == 200, r.text
    assert env.client.post("/api/networks", json={"name": "dup", "cidr": "10.70.0.0/28"}).status_code == 409
    assert env.client.post("/api/networks", json={"name": "v6", "cidr": "fd00::/64"}).status_code == 422
    assert env.client.post("/api/networks", json={"name": "huge", "cidr": "10.0.0.0/8"}).status_code == 422
    env.client.post("/api/networks", json={"name": "Crew", "cidr": "10.70.0.16/28"})
    jid = env.client.post("/api/scan/networks", json={}).json()["job"]["id"]
    j = wait_job(env, jid)
    assert [c["ip"] for c in j["found"]] == ["10.70.0.20"]
    nets = env.client.get("/api/networks").json()["networks"]
    crew = next(n for n in nets if n["name"] == "Crew")
    assert crew["last_found"] == 1
    assert env.client.delete(f"/api/networks/{crew['id']}").status_code == 200


def test_no_networks_422(env):
    assert env.client.post("/api/scan/networks", json={}).status_code == 422


# --------------------------------------------- add by IP / cache / secrets ---- #
def test_add_by_ip_routed_device_and_cache(env):
    env.world.multicast_blocked = True
    env.world.add("10.48.52.122", "Cabin", "AA:BB:CC:00:00:01", mdns=False, paired=False)
    r = env.client.post("/api/discover/ip", json={"ip": "10.48.52.122"}).json()
    assert r["found"] is True and r["devices"][0]["identifier"]
    d = add_to_fleet(env, "10.48.52.122", "Cabin", "GENERAL")
    row = env.db.get_device(d["id"])
    assert row["services"] and row["discovery_method"] in ("ip-probe", "cached-services", "mdns-unicast")
    raw = json.dumps(row["services"])
    assert fake_pyatv.SECRET not in raw
    assert "credential" not in raw.lower()
    # status refresh keeps a no-mDNS device ONLINE via TCP
    rows = asyncio.run(__import__("app.services.fleet", fromlist=["x"]).refresh_status(env.manager, env.db, rescue=False))
    assert next(x for x in rows if x["id"] == d["id"])["status"] == "online"
    # pair, then control works through the cached manual config (no mDNS anywhere)
    sid = env.client.post("/api/pair/start", json={"ip": "10.48.52.122", "protocol": "companion"}).json()["session_id"]
    assert env.client.post("/api/pair/finish", json={"session_id": sid, "pin": "1234"}).status_code == 200
    res = env.client.post("/api/command", json={"device_ids": [d["id"]], "command": "home"}).json()
    assert res["results"][0]["ok"], json.dumps(res["results"][0])


def test_add_by_ip_unreachable_gives_diagnostics(env):
    r = env.client.post("/api/discover/ip", json={"ip": "10.99.99.99"})
    assert r.status_code == 200
    body = r.json()
    assert body["found"] is False and body["diagnostics"]["likely_cause"]
    assert {c["key"] for c in body["diagnostics"]["checks"]}


def test_ipv6_add_rejected(env):
    r = env.client.post("/api/devices", json={"ip": "fe80::1"})
    assert r.status_code in (400, 422)


def test_bulk_add(env):
    for i in range(5):
        env.world.add(f"10.80.0.{i+1}", f"R{i}", f"ID:{i}", mdns=(i % 2 == 0))
    items = [{"ip": f"10.80.0.{i+1}", "room_name": f"Room {i}"} for i in range(5)] + [{"ip": "10.80.0.200"}]
    r = env.client.post("/api/devices/bulk", json={"items": items}).json()
    oks = [x for x in r["results"] if x["ok"]]
    assert len(oks) == 5 and len(r["results"]) == 6


# ------------------------------------------------------------ diagnostics ---- #
def check_states(d):
    return {c["key"]: c["status"] for c in d["checks"]}


def test_diagnostics_routed_scenario(env):
    """The reference scenario: reachable + AirPlay ports open, mDNS invisible."""
    env.world.multicast_blocked = True
    env.world.add("10.48.52.122", "Cabin", "AA:BB:CC:00:00:01", mdns=False)
    d = env.client.post("/api/diagnostics/ip", json={"ip": "10.48.52.122"}).json()["diagnostics"]
    assert d["state"] == "identified"
    assert d["can_add_by_ip"] is True
    text = json.dumps(d).lower()
    assert "bonjour" in text and "49152" not in json.dumps(d["suggestions"])


def test_diagnostics_unreachable(env):
    d = env.client.post("/api/diagnostics/ip", json={"ip": "10.99.1.1"}).json()["diagnostics"]
    assert d["state"] == "unreachable" and d["can_add_by_ip"] is False and d["suggestions"]


def test_diagnostics_not_apple_tv(env):
    env.world.add("10.5.5.5", "Speaker", "XX", mdns=False, info_ok=False, tcp_open={7000})
    d = env.client.post("/api/diagnostics/ip", json={"ip": "10.5.5.5"}).json()["diagnostics"]
    assert d["state"] in ("reachable", "unreachable") and d["likely_cause"]


def test_diagnostics_mdns_visible_is_ready(env):
    env.world.add("10.48.1.50", "Salon", "AA:01", paired=False)
    d = env.client.post("/api/diagnostics/ip", json={"ip": "10.48.1.50"}).json()["diagnostics"]
    assert d["state"] in ("identified", "paired", "controllable")


# ----------------------------------------------------------------- pairing ---- #
def test_pair_routed_device_with_port_search(env):
    env.world.multicast_blocked = True
    env.world.add("10.48.52.122", "Cabin", "AA:BB:CC:00:00:01", mdns=False, paired=False,
                  tcp_open={7000, 49153, 49160}, companion_port=49160)
    start = env.client.post("/api/pair/start", json={"ip": "10.48.52.122", "protocol": "companion"})
    assert start.status_code == 200, start.text
    sid = start.json()["session_id"]
    assert start.json().get("port") == 49160
    fin = env.client.post("/api/pair/finish", json={"session_id": sid, "pin": "1234"})
    assert fin.status_code == 200, fin.text
    assert fake_pyatv.SECRET not in fin.text
    assert fake_pyatv.SECRET not in json.dumps(env.db.list_devices(), default=str)


# ------------------------------------------------------------------- scale ---- #
def test_scale_100_devices(env):
    for i in range(120):
        env.world.add(f"10.90.{i // 250}.{i % 250 + 1}", f"R{i}", f"ID:{i:03}", mdns=(i % 3 != 0))
    items = [{"ip": f"10.90.0.{i + 1}", "room_name": f"Room {i}"} for i in range(120)]
    r = env.client.post("/api/devices/bulk", json={"items": items})
    assert r.status_code == 200
    assert sum(1 for x in r.json()["results"] if x["ok"]) == 120
    rows = asyncio.run(__import__("app.services.fleet", fromlist=["x"]).refresh_status(env.manager, env.db))
    assert len(rows) == 120 and all(x["status"] == "online" for x in rows)


# --------------------------------------------------------------- migration --- #
V1_SCHEMA = """
CREATE TABLE devices (
    id INTEGER PRIMARY KEY AUTOINCREMENT, identifier TEXT NOT NULL UNIQUE, room_name TEXT NOT NULL,
    atv_name TEXT, ip TEXT NOT NULL, model TEXT, tvos_version TEXT, build TEXT,
    grp TEXT NOT NULL DEFAULT 'OTHER', deck TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'unknown', last_seen TEXT, companion_paired INTEGER,
    current_app TEXT, protocols TEXT, added_at TEXT NOT NULL);
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE favourites (bundle_id TEXT PRIMARY KEY, name TEXT NOT NULL, added_at TEXT NOT NULL);
"""


def _make_legacy(path):
    c = sqlite3.connect(path)
    c.executescript(V1_SCHEMA)
    c.execute("INSERT INTO devices(ip,identifier,room_name,grp,added_at) VALUES('10.1.1.1','AA:01','Owner Salon','OWNER','x')")
    c.commit(); c.close()


def test_migration_from_legacy_destiny_db(world):
    import importlib
    from app.database import db as dbmod
    for f in config.DATA_DIR.glob("*"):
        f.unlink() if f.is_file() else None
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    _make_legacy(config.LEGACY_DB_FILE)
    d = dbmod.Database(); d.init()
    assert d.migrated_from is not None and d.backup_path and d.backup_path.exists()
    assert config.DB_FILE.exists()
    rows = d.list_devices()
    assert len(rows) == 1 and rows[0]["room_name"] == "Owner Salon" and [g["name"] for g in rows[0]["groups"]] == ["OWNER"]
    assert d.get_settings()["site_name"] == "DESTINY" and d.get_settings()["setup_complete"] == "true"
    names = {g["name"] for g in d.list_groups()}
    assert {"OWNER", "GUEST", "CREW", "OTHER"} <= names
    d2 = dbmod.Database(); d2.init()  # idempotent
    assert d2.migrated_from is None and len(d2.list_devices()) == 1
    for f in config.DATA_DIR.glob("*"):
        f.unlink()


def test_fresh_install_is_generic(env):
    s = env.client.get("/api/status").json()
    assert s["setup_complete"] is False
    assert s["brand"]["site_name"] != "DESTINY"
    assert s["groups"] == []          # no fixed groups: every installation defines its own


# ---------------------------------------------------------------- branding --- #
PNG = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="


def test_branding_and_locations(env):
    r = env.client.put("/api/branding", json={"site_name": "Villa Rosa", "system_name": "APPLE TV MANAGEMENT",
                                              "locations": ["Pool", "Main house"]})
    assert r.status_code == 200, r.text
    assert r.json()["locations"] == ["Pool", "Main house"] and "groups" not in r.json()
    s = env.client.get("/api/status").json()
    assert s["brand"]["site_name"] == "Villa Rosa"


def test_logo_upload(env):
    assert env.client.post("/api/branding/logo", json={"data_url": PNG}).status_code == 200
    r = env.client.get("/api/branding/logo")
    assert r.status_code == 200 and "sandbox" in r.headers["content-security-policy"]
    bad = env.client.post("/api/branding/logo", json={"data_url": "data:image/png;base64,AAAAAAAAAAAAAAAAAAAAAAAA"})
    assert bad.status_code in (400, 422)
    assert env.client.delete("/api/branding/logo").status_code == 200
