"""Managed Apple TV sessions: reuse, no discovery in the hot path, serialisation, stale-session
recovery, idle/LRU lifecycle, connection API, press types, timing/log instrumentation."""
import asyncio
import json
import logging
import time

import pytest
from pyatv.const import InputAction

import fake_pyatv
from app import config
from app.services import apple_tv
from app.services.apple_tv import AppleTVManager
from conftest import add_to_fleet


def press(env, dev_id, key, **body):
    r = env.client.post(f"/api/remote/{dev_id}/{key}", json=body or None)
    assert fake_pyatv.SECRET not in r.text
    return r


def fleet_device(env, ip="10.48.1.10", name="Living", ident="AA:01", **kw):
    env.world.add(ip, name, ident, **kw)
    return add_to_fleet(env, ip, name, "GENERAL")


# ------------------------------------------------------------ the success criteria ---- #
def test_ten_right_ten_left_one_session_no_discovery(env):
    d = fleet_device(env)
    first = press(env, d["id"], "right").json()
    assert first["ok"] and first["timing"]["connection"] == "new"
    scans, infos, tcp = env.world.scans, len(env.world.info_calls), len(env.world.tcp_calls)
    for key in ["right"] * 9 + ["left"] * 10:
        r = press(env, d["id"], key).json()
        assert r["ok"], r
        assert r["connection"] == "CONNECTED"
        assert r["timing"]["connection"] == "reused"
        assert "discovery" not in r["timing"] and "connect" not in r["timing"]
        assert r["latency_ms"] is not None and r["timing"]["total"] >= r["latency_ms"]
    assert len(env.world.connects) == 1
    assert (env.world.scans, len(env.world.info_calls), len(env.world.tcp_calls)) == (scans, infos, tcp)
    assert [a[1] for a in env.world.actions] == ["right"] * 10 + ["left"] * 10


def test_home_menu_select_play_repeatedly(env):
    d = fleet_device(env)
    for key in ["home", "menu", "back", "select", "play_pause"] * 4:
        assert press(env, d["id"], key).json()["ok"]
    assert len(env.world.connects) == 1


def test_hot_path_touches_no_database(env, monkeypatch):
    d = fleet_device(env)
    assert press(env, d["id"], "right").json()["ok"]       # first press may record the connection
    calls = []
    for name in ("update_device", "get_device", "get_by_ip", "list_devices"):
        orig = getattr(env.db, name)
        monkeypatch.setattr(env.db, name, lambda *a, _o=orig, _n=name, **k: (calls.append(_n), _o(*a, **k))[1])
    for _ in range(10):
        assert press(env, d["id"], "down").json()["ok"]
    assert calls == []


def test_launch_netflix_uses_the_same_session(env):
    d = fleet_device(env)
    assert press(env, d["id"], "right").json()["ok"]
    for _ in range(3):
        r = env.client.post("/api/command", json={"device_ids": [d["id"]], "command": "launch_app",
                                                  "params": {"bundle_id": "com.netflix.Netflix"}}).json()
        assert r["results"][0]["ok"]
    assert len(env.world.connects) == 1
    assert env.world.devices["10.48.1.10"]["launched"] == "com.netflix.Netflix"


def test_mass_control_reuses_sessions(env):
    ids = [fleet_device(env, f"10.48.2.{i}", f"R{i}", f"ID:{i}")["id"] for i in range(1, 4)]
    for _ in range(3):
        r = env.client.post("/api/command", json={"device_ids": ids, "command": "right"}).json()
        assert r["summary"]["succeeded"] == 3
    assert len(env.world.connects) == 3


# ------------------------------------------------------------ ordering / concurrency --- #
def test_per_device_order_and_cross_device_concurrency():
    world = fake_pyatv.install()
    for ip in ("10.9.0.1", "10.9.0.2", "10.9.0.3"):
        world.add(ip, ip, ip, paired=True)
        world.devices[ip]["delay"] = 0.03

    async def run():
        m = AppleTVManager(strict_pairing=False, scan_timeout=1, connect_timeout=3, op_timeout=3)
        a, b, c = (m.device(ip) for ip in ("10.9.0.1", "10.9.0.2", "10.9.0.3"))
        jobs = [a.remote("right"), a.remote("right"), a.remote("select"), a.remote("down"),
                b.remote("right"), c.remote("right")]
        await asyncio.gather(*jobs)
        await m.close_all()

    asyncio.run(run())
    a_ops = [op for ip, op, _ in world.actions if ip == "10.9.0.1"]
    assert a_ops == ["right", "right", "select", "down"]               # order preserved
    assert world.devices["10.9.0.1"]["max_inflight"] == 1               # never overlapping
    assert world.live_peak >= 2                                         # different TVs in parallel


# ------------------------------------------------------------ stale sessions ---------- #
@pytest.mark.parametrize("mode", ["reset", "notconnected"])
def test_dead_session_is_replaced_once_without_discovery(env, monkeypatch, mode):
    monkeypatch.setattr(apple_tv, "CLOSE_TIMEOUT", 0.1)
    d = fleet_device(env)
    assert press(env, d["id"], "right").json()["ok"]
    scans = env.world.scans
    assert env.world.kill_sessions("10.48.1.10", mode) == 1
    r = press(env, d["id"], "right").json()
    assert r["ok"] and r["timing"]["retried"] is True and r["timing"]["connection"] == "new"
    assert "discovery" not in r["timing"]               # reconnected from the saved configuration
    assert len(env.world.connects) == 2 and env.world.scans == scans
    for _ in range(5):                                   # and it STAYS working (the old bug)
        r = press(env, d["id"], "right").json()
        assert r["ok"] and r["timing"]["connection"] == "reused"
    assert len(env.world.connects) == 2
    assert env.client.get(f"/api/devices/{d['id']}/connection").json()["connection"]["reconnects"] == 1


def test_silent_half_open_session_is_detected_by_timeout_and_recovers(env, monkeypatch):
    monkeypatch.setattr(apple_tv, "CLOSE_TIMEOUT", 0.1)
    env.manager.key_timeout = 0.3
    d = fleet_device(env)
    assert press(env, d["id"], "right").json()["ok"]
    env.world.kill_sessions("10.48.1.10", "silent")
    t = time.monotonic()
    r = press(env, d["id"], "right").json()
    assert r["ok"], r
    assert time.monotonic() - t < 2.0
    assert r["timing"]["retried"] is True
    for _ in range(5):
        assert press(env, d["id"], "left").json()["timing"]["connection"] == "reused"
    assert len(env.world.connects) == 2


def test_closing_a_dead_session_never_blocks_for_long(env, monkeypatch):
    """pyatv's close() on a dead socket can take tens of seconds; commands must not wait for it."""
    monkeypatch.setattr(apple_tv, "CLOSE_TIMEOUT", 0.2)
    env.manager.key_timeout = 0.3
    d = fleet_device(env)
    assert press(env, d["id"], "right").json()["ok"]
    env.world.kill_sessions("10.48.1.10", "silent")      # its goodbye tasks take 30 s
    t = time.monotonic()
    assert press(env, d["id"], "right").json()["ok"]
    assert time.monotonic() - t < 3.0


def test_retry_is_once_not_a_loop(env, monkeypatch):
    monkeypatch.setattr(apple_tv, "CLOSE_TIMEOUT", 0.1)
    d = fleet_device(env)
    assert press(env, d["id"], "right").json()["ok"]
    env.world.kill_sessions("10.48.1.10", "reset")
    env.world.devices["10.48.1.10"]["online"] = False
    r = press(env, d["id"], "right").json()
    assert r["ok"] is False and r["connection"] == "FAILED"
    n = len(env.world.connects)
    env.world.devices["10.48.1.10"]["online"] = True      # it comes back: next press just works
    r = press(env, d["id"], "right").json()
    assert r["ok"] and len(env.world.connects) == n + 1


def test_late_callback_from_a_replaced_session_does_not_kill_the_new_one(env, monkeypatch):
    monkeypatch.setattr(apple_tv, "CLOSE_TIMEOUT", 0.1)
    d = fleet_device(env)
    env.world.devices["10.48.1.10"]["notify_on_close"] = True   # pyatv calls back AFTER close()
    assert press(env, d["id"], "right").json()["ok"]
    env.world.kill_sessions("10.48.1.10", "reset")
    assert press(env, d["id"], "right").json()["ok"]            # replaced
    time.sleep(0.3)                                             # the old session's callback fires now
    r = press(env, d["id"], "right").json()
    assert r["ok"] and r["timing"]["connection"] == "reused"
    assert len(env.world.connects) == 2


def test_connection_lost_event_drops_session_and_next_press_reconnects_fast(env, monkeypatch):
    monkeypatch.setattr(apple_tv, "CLOSE_TIMEOUT", 0.1)
    d = fleet_device(env)
    assert press(env, d["id"], "right").json()["ok"]
    scans = env.world.scans
    env.world.kill_sessions("10.48.1.10", "notify")
    time.sleep(0.05)
    assert env.client.get(f"/api/devices/{d['id']}/connection").json()["connection"]["state"] == "DISCONNECTED"
    r = press(env, d["id"], "right").json()
    assert r["ok"] and r["timing"]["connection"] == "new" and env.world.scans == scans


# ------------------------------------------------------------ lifecycle -------------- #
def test_idle_close_then_fast_reconnect_and_lru_cap():
    world = fake_pyatv.install()
    for i in range(5):
        world.add(f"10.9.1.{i}", f"R{i}", f"ID{i}", paired=True)

    async def run():
        m = AppleTVManager(strict_pairing=False, scan_timeout=1, connect_timeout=3, op_timeout=3)
        devs = [m.device(f"10.9.1.{i}") for i in range(5)]
        await devs[0].remote("right")
        scans = world.scans
        devs[0].last_used -= 10_000                        # idle for hours
        m.idle_seconds = 300
        await m.housekeeping()
        assert devs[0].atv is None and devs[0].state.value == "DISCONNECTED"
        await devs[0].remote("right")                      # reconnect uses the saved configuration
        assert world.scans == scans and world.connects.count("10.9.1.0") == 2
        # LRU cap: five sessions open, cap 3 -> the two least recently used idle ones are closed
        for i, d in enumerate(devs):
            await d.remote("right")
            d.last_used = time.monotonic() - (50 - i)
        m.max_connections = 3
        await m.housekeeping()
        open_ = [d for d in devs if d.atv is not None]
        assert len(open_) == 3 and devs[0].atv is None and devs[1].atv is None
        await m.close_all()

    asyncio.run(run())


def test_restart_connects_from_saved_services_with_no_discovery(env):
    """Routed Apple TV (no mDNS): after pairing, control needs no scan / identification at all."""
    env.world.multicast_blocked = True
    env.world.add("10.48.52.122", "Cabin", "AA:BB:CC:00:00:01", mdns=False, paired=False)
    d = add_to_fleet(env, "10.48.52.122", "Cabin", "GENERAL")
    sid = env.client.post("/api/pair/start", json={"ip": "10.48.52.122", "protocol": "companion"}).json()["session_id"]
    assert env.client.post("/api/pair/finish", json={"session_id": sid, "pin": "1234"}).status_code == 200
    scans, infos = env.world.scans, len(env.world.info_calls)
    r = press(env, d["id"], "right").json()
    assert r["ok"], r
    assert "discovery" not in r["timing"]
    # "restart": the in-memory devices are gone; only SQLite + pyatv storage remain
    env.manager.devices.clear(); env.manager._by_id.clear()
    r = press(env, d["id"], "right").json()
    assert r["ok"] and r["timing"]["connection"] == "new" and "discovery" not in r["timing"]
    assert env.world.scans == scans and len(env.world.info_calls) == infos


def test_moved_companion_port_falls_back_to_the_search(env):
    """The fast path uses the saved port; when tvOS changed it, the full recovery still works."""
    env.world.multicast_blocked = True
    env.world.add("10.48.52.130", "Cabin", "AA:BB:CC:00:00:02", mdns=False, paired=False,
                  tcp_open={7000, 49153, 49160}, companion_port=49153)
    d = add_to_fleet(env, "10.48.52.130", "Cabin", "GENERAL")
    sid = env.client.post("/api/pair/start", json={"ip": "10.48.52.130", "protocol": "companion"}).json()["session_id"]
    env.client.post("/api/pair/finish", json={"session_id": sid, "pin": "1234"})
    assert press(env, d["id"], "right").json()["ok"]
    dev = env.world.devices["10.48.52.130"]
    dev["companion_port"] = 49160                           # the TV picked a new port
    env.world.kill_sessions("10.48.52.130", "reset")
    r = press(env, d["id"], "right").json()
    assert r["ok"], r
    assert env.world.connects[-1] == "10.48.52.130"


# ------------------------------------------------------------ connection API ---------- #
def test_connection_endpoints_and_diagnostics_numbers(env, monkeypatch):
    monkeypatch.setattr(apple_tv, "CLOSE_TIMEOUT", 0.1)
    d = fleet_device(env)
    i = d["id"]
    assert env.client.get(f"/api/connections?ids={i}").json()["connections"][str(i)]["state"] == "DISCONNECTED"
    r = env.client.post(f"/api/devices/{i}/connection/connect").json()
    assert r["ok"] and r["connection"]["state"] == "CONNECTED" and r["connection"]["connects"] == 1
    assert env.client.post(f"/api/devices/{i}/connection/connect").json()["connection"]["connects"] == 1   # idempotent
    for _ in range(5):
        press(env, i, "right")
    c = env.client.get(f"/api/devices/{i}/connection").json()["connection"]
    assert c["samples"] == 5 and c["average_latency_ms"] is not None and c["last_command"] == "remote.right"
    assert c["commands_ok"] == 5 and c["connection_age_s"] is not None and c["last_error"] is None
    assert env.client.post(f"/api/devices/{i}/connection/reconnect").json()["connection"]["reconnects"] == 1
    assert len(env.world.connects) == 2
    r = env.client.post(f"/api/devices/{i}/connection/disconnect").json()
    assert r["connection"]["state"] == "DISCONNECTED"
    assert env.client.post(f"/api/devices/{i}/connection/explode").status_code == 404


def test_connect_failure_is_reported_and_state_failed(env):
    d = fleet_device(env)
    env.world.devices["10.48.1.10"]["online"] = False
    r = env.client.post(f"/api/devices/{d['id']}/connection/connect").json()
    assert r["ok"] is False and r["connection"]["state"] == "FAILED" and r["connection"]["last_error"]


def test_idle_setting_applies_and_is_validated(env):
    assert env.client.put("/api/settings", json={"connection_idle_seconds": 600}).status_code == 200
    assert env.manager.idle_seconds == 600
    assert env.client.get("/api/settings").json()["connection_idle_seconds"] == 600
    assert env.client.put("/api/settings", json={"connection_idle_seconds": 5}).status_code == 422


# ------------------------------------------------------------ press types ------------- #
def test_press_types_use_pyatv_input_actions(env):
    d = fleet_device(env)
    assert press(env, d["id"], "select", action="double_tap").json()["ok"]
    assert press(env, d["id"], "home", action="hold").json()["ok"]
    assert press(env, d["id"], "up").json()["ok"]
    acts = [a for a in env.world.actions]
    assert acts[0][1:] == ("select", InputAction.DoubleTap)
    assert acts[1][1:] == ("home", InputAction.Hold)
    assert acts[2][1:] == ("up", None)                        # default = plain single tap
    bad = press(env, d["id"], "play_pause", action="hold").json()
    assert bad["ok"] is False                                  # pyatv gives play_pause no action
    assert press(env, d["id"], "nonsense").status_code == 422
    assert press(env, d["id"], "right", action="triple").status_code == 422


def test_double_tap_is_not_blindly_retried(env, monkeypatch):
    monkeypatch.setattr(apple_tv, "CLOSE_TIMEOUT", 0.1)
    d = fleet_device(env)
    assert press(env, d["id"], "right").json()["ok"]
    env.world.kill_sessions("10.48.1.10", "reset")
    r = press(env, d["id"], "select", action="double_tap").json()
    assert r["ok"] is False                                    # could have been half-delivered
    assert press(env, d["id"], "select").json()["ok"]          # but the session is healthy again


# ------------------------------------------------------------ instrumentation --------- #
def test_dev_mode_logs_one_line_per_command(env, monkeypatch, caplog):
    monkeypatch.setattr(config, "DEV_MODE", True)
    d = fleet_device(env)
    with caplog.at_level(logging.INFO, logger="atvfc.atv"):
        press(env, d["id"], "right"); press(env, d["id"], "right")
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("COMMAND RIGHT")]
    assert len(lines) == 2
    assert "connection=new" in lines[0] and "connect_latency=" in lines[0]
    assert "connection=reused" in lines[1] and "command_latency=" in lines[1] and "total_latency=" in lines[1]
    assert "connect_latency" not in lines[1] and "discovery_latency" not in lines[1]
    assert fake_pyatv.SECRET not in "".join(lines)


def test_status_reports_dev_mode_and_refresh_skips_live_devices(env):
    d = fleet_device(env)
    assert env.client.get("/api/status").json()["dev_mode"] is False
    press(env, d["id"], "right")
    before = env.world.scans
    import app.services.fleet as fleet
    asyncio.run(fleet.refresh_status(env.manager, env.db))
    assert env.world.scans == before                           # a controlled device is not probed
    assert env.db.get_device(d["id"])["status"] == "online"
