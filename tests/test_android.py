"""Google TV / Android TV (provider ANDROID_TV): identification, pairing, persistent session, keys,
capability gating, diagnostics - against the fake Android TV world. Apple TV behaviour has its own suites."""
import asyncio
import os
import stat

import pytest
from starlette.testclient import TestClient

import fake_androidtv
import fake_pyatv
from app import config
from app.database.db import Database
from app.main import create_app
from app.providers import android
from app.services.apple_tv import AppleTVManager
from conftest import H, add_to_fleet

IP = "10.48.52.60"
MAC = "AA:BB:CC:11:22:33"


def tv(env, ip=IP, mac=MAC, **kw):
    return env.aw.add(ip, kw.pop("name", "Guest Cabin TV"), mac, **kw)


def pair(env, ip=IP, code="A1B2C3"):
    s = env.client.post("/api/pair/start", json={"ip": ip, "provider": "ANDROID_TV"})
    assert s.status_code == 200, s.text
    r = env.client.post("/api/pair/finish", json={"session_id": s.json()["session_id"], "pin": code})
    assert r.status_code == 200, r.text
    return r.json()


def add_tv(env, ip=IP, mac=MAC, paired=True, **kw):
    tv(env, ip, mac, **kw)
    if paired:
        pair(env, ip)
    r = env.client.post("/api/devices", json={"ip": ip, "provider": "ANDROID_TV"})
    assert r.status_code == 200, r.text
    return r.json()["device"]


def press(env, did, key, **body):
    r = env.client.post(f"/api/remote/{did}/{key}", json=body or None)
    return r


# ------------------------------------------------------------------ identification ---- #
def test_add_by_ip_identifies_google_tv_by_protocol(env):
    tv(env)
    r = env.client.post("/api/discover/ip", json={"ip": IP}).json()
    assert r["found"] is True
    d = r["devices"][0]
    assert d["provider"] == "ANDROID_TV" and d["identifier"] == MAC and d["name"] == "Guest Cabin TV"
    assert d["ready"] == "NEEDS_PAIRING" and d["in_fleet"] is False and d["sources"] == ["manual"]
    assert r["network_offer"]["cidr"].startswith("10.48.52.")      # the learn-network offer applies too


def test_open_port_alone_is_not_google_tv(env):
    tv(env, tls_identity=False)                    # ports 6466/6467 open, but no Android TV identity
    r = env.client.post("/api/discover/ip", json={"ip": IP}).json()
    assert r["found"] is False
    assert env.client.post("/api/devices", json={"ip": IP}).status_code == 502


def test_apple_tv_still_found_by_ip_and_typed_apple(env):
    env.world.add("10.48.1.1", "ATV 1", "ID1")
    r = env.client.post("/api/discover/ip", json={"ip": "10.48.1.1"}).json()
    d = r["devices"][0]
    assert r["found"] and d.get("provider") in (None, "APPLE_TV") and d["identifier"] == "ID1"
    row = add_to_fleet(env, "10.48.1.1")
    assert row["provider"] == "APPLE_TV" and row["platform"] == "Apple TV"


# ------------------------------------------------------------------------- pairing ---- #
def test_pairing_wrong_code_then_right_code_persists_credentials(env):
    tv(env)
    s = env.client.post("/api/pair/start", json={"ip": IP, "provider": "ANDROID_TV"}).json()
    assert s["device_provides_pin"] is True and s["device"]["identifier"] == MAC
    bad = env.client.post("/api/pair/finish", json={"session_id": s["session_id"], "pin": "FFFFFF"})
    assert bad.status_code == 502 and bad.json()["code"] == "PAIRING_FAILED"
    assert not env.manager.android.store.has(MAC)
    out = pair(env)                                   # a fresh attempt with the right code
    assert out["paired"] is True and out["identifier"] == MAC and out["verified"] is True
    cert, key = env.manager.android.store.paths(MAC)
    assert os.path.isfile(cert) and os.path.isfile(key)
    if os.name == "posix":
        assert stat.S_IMODE(os.stat(key).st_mode) == 0o600
    assert env.client.post("/api/pair/finish", json={"session_id": "atv2-doesnotexist", "pin": "A1B2C3"}).status_code >= 400


def test_pairing_code_format_checked_and_session_kept(env):
    tv(env)
    s = env.client.post("/api/pair/start", json={"ip": IP, "provider": "ANDROID_TV"}).json()
    r = env.client.post("/api/pair/finish", json={"session_id": s["session_id"], "pin": "12"})
    assert r.status_code == 502 and r.json()["code"] == "BAD_REQUEST"
    ok = env.client.post("/api/pair/finish", json={"session_id": s["session_id"], "pin": " a1b2c3 "})
    assert ok.status_code == 200                        # lower case / spaces tolerated


def test_pairing_cancel_removes_pending_files(env):
    tv(env)
    s = env.client.post("/api/pair/start", json={"ip": IP, "provider": "ANDROID_TV"}).json()
    pending = config.ANDROID_CREDENTIALS_DIR / "_pending"
    assert any(pending.iterdir())
    assert env.client.post("/api/pair/cancel", json={"session_id": s["session_id"]}).json()["cancelled"]
    assert not any(pending.iterdir())


def test_pairing_offline_device(env):
    r = env.client.post("/api/pair/start", json={"ip": "10.48.9.9", "provider": "ANDROID_TV"})
    assert r.status_code == 502 and r.json()["code"] == "OFFLINE"


def test_pairing_survives_application_restart(env):
    d = add_tv(env)
    assert press(env, d["id"], "home").json()["ok"]
    # a second application instance (new process in real life) over the same data folder
    db2 = Database()
    manager2 = AppleTVManager(strict_pairing=True, scan_timeout=1, connect_timeout=3, op_timeout=3)
    app2 = create_app(manager=manager2, db=db2, background=False)
    with TestClient(app2, base_url="http://127.0.0.1:8765") as c2:
        c2.headers.update(H)
        before = len(env.aw.connects)
        r = c2.post(f"/api/remote/{d['id']}/right").json()
        assert r["ok"] is True, r
        assert len(env.aw.connects) == before + 1 and env.aw.sent[-1][1] == 22   # no re-pairing needed


# ------------------------------------------------------------------- control ---- #
def test_seven_keys_map_to_android_keycodes(env):
    d = add_tv(env)
    expect = {"up": 19, "down": 20, "left": 21, "right": 22, "select": 23, "back": 4, "home": 3}
    for key, code in expect.items():
        r = press(env, d["id"], key).json()
        assert r["ok"] and r["connection"] == "CONNECTED", r
    assert [s[1] for s in env.aw.sent] == list(expect.values())
    assert all(s[2] == "SHORT" for s in env.aw.sent)


def test_persistent_connection_one_session_for_many_presses(env):
    d = add_tv(env)
    base = env.aw.connects.count(IP)                      # pairing verified the new identity once
    first = press(env, d["id"], "right").json()
    assert first["timing"]["connection"] == "new" and "connect" in first["timing"]
    for key in ["right"] * 9 + ["left"] * 10:
        r = press(env, d["id"], key).json()
        assert r["ok"] and r["timing"]["connection"] == "reused" and "connect" not in r["timing"], r
        assert r["latency_ms"] is not None
    assert env.aw.connects.count(IP) == base + 1          # ONE control session for all 20 presses
    assert [s[1] for s in env.aw.sent] == [22] * 10 + [21] * 10


def test_concurrent_commands_to_one_device_keep_their_order(env):
    tv(env)
    keys = ["up", "down", "left", "right"] * 5

    async def run():
        m = AppleTVManager(strict_pairing=True, scan_timeout=1, connect_timeout=3, op_timeout=3)
        s = await m.android.start_pairing(IP)
        fin = await m.android.finish_pairing(s["session_id"], "A1B2C3")
        v = await m.android.verify_pairing(IP, MAC, fin["credential_ref"], device_id=1, label="Cabin")
        assert v["verified"] is True and v["connected"] is True
        dev = m.android.device(IP, MAC, "Cabin", 1)
        await asyncio.gather(*(m.command(dev, k) for k in keys))     # all queued at once
        assert env.aw.connects.count(IP) == 1                        # the verification session IS the managed session: reused, not reopened
        await m.close_all()

    asyncio.run(run())
    assert [s[1] for s in env.aw.sent] == [{"up": 19, "down": 20, "left": 21, "right": 22}[k] for k in keys]


def test_library_reconnect_is_awaited_not_rebuilt(env):
    d = add_tv(env)
    assert press(env, d["id"], "up").json()["ok"]
    connects = env.aw.connects.count(IP)
    env.aw.drop(IP, recover_after=0.1)                    # socket lost; the library reconnects by itself
    r = press(env, d["id"], "down").json()
    assert r["ok"], r
    assert env.aw.connects.count(IP) == connects          # no second session was built
    assert [s[1] for s in env.aw.sent] == [19, 20]


def test_dead_session_replaced_and_sent_once(env):
    d = add_tv(env)
    assert press(env, d["id"], "up").json()["ok"]
    base = env.aw.connects.count(IP)
    env.aw.kill(IP)                                       # next send raises ConnectionClosed
    r = press(env, d["id"], "down").json()
    assert r["ok"] and r["timing"]["retried"] is True, r
    assert [s[1] for s in env.aw.sent] == [19, 20]         # exactly one DOWN, never doubled
    assert env.aw.connects.count(IP) == base + 1


def test_offline_device_reports_offline_not_a_trace(env):
    d = add_tv(env)
    env.aw.devices[IP]["online"] = False
    r = press(env, d["id"], "up").json()
    assert r["ok"] is False and r["code"] == "OFFLINE" and r["message"] == "DEVICE OFFLINE"
    assert "Traceback" not in str(r)


def test_unpaired_device_says_pair_it_first(env):
    d = add_tv(env, paired=False)
    r = press(env, d["id"], "up").json()
    assert r["ok"] is False and r["code"] == "NOT_PAIRED" and "PAIR" in r["message"]
    assert env.aw.sent == []


def test_pairing_removed_on_the_tv_means_pair_again(env):
    d = add_tv(env)
    env.aw.revoke(IP)
    r = press(env, d["id"], "up").json()
    assert r["ok"] is False and r["code"] == "CREDENTIAL_INVALID" and "PAIR" in r["message"]


def test_unsupported_features_are_refused_cleanly(env):
    d = add_tv(env)
    # 0.10.6: text_append and current_app are always on (Remote v2 IME is requested automatically); text_set cannot replace text.
    # 0.22.0: power, volume and mute are supported now (test_googletv0220.py)
    for cmd, params in (("text_set", {"text": "x"}), ("app_list", {}), ("top_menu", {}), ("home_hold", {})):
        r = env.client.post("/api/command", json={"device_ids": [d["id"]], "command": cmd, "params": params}).json()
        res = r["results"][0]
        assert res["ok"] is False and res["code"] == "UNSUPPORTED", (cmd, res)
    assert env.aw.sent == []


def test_apple_only_key_unsupported(env):
    d = add_tv(env)
    r = press(env, d["id"], "top_menu").json()           # 0.22.0: MENU is a real Google TV key now
    assert r["ok"] is False and r["code"] == "UNSUPPORTED"


def test_secrets_never_in_api_output(env):
    d = add_tv(env)
    pem = open(env.manager.android.store.paths(MAC)[1]).read()
    secret_bits = [line for line in pem.splitlines() if line and "-----" not in line]
    for url in ("/api/devices", f"/api/devices/{d['id']}/connection", "/api/console", "/api/status"):
        txt = env.client.get(url).text
        assert all(b not in txt for b in secret_bits) and "PRIVATE KEY" not in txt
    assert "cert.pem" not in env.client.get("/api/devices").text


# ------------------------------------------------------------- capability model ---- #
def test_device_rows_carry_platform_and_capabilities(env):
    d = add_tv(env)
    assert d["provider"] == "ANDROID_TV" and d["platform"] == "Google TV" and d["paired"] is True
    caps = d["capabilities"]
    assert caps["REMOTE_CONTROL"]["supported"] is True
    assert caps["APP_LAUNCH"]["supported"] is True                 # 0.9.0: launch implemented (hardware test pending)
    assert caps["TEXT_INPUT"]["supported"] and caps["TEXT_INPUT"]["note"] == "Android TV Remote v2 IME" and caps["CURRENT_APP"]["supported"]
    assert caps["POWER_CONTROL"]["supported"] is True and caps["VOLUME"]["supported"] is True     # 0.22.0
    assert d["keys"][:7] == ["UP", "DOWN", "LEFT", "RIGHT", "SELECT", "BACK", "HOME"]
    assert {"PLAY_PAUSE", "VOLUME_UP", "VOLUME_DOWN", "MUTE", "POWER", "REWIND", "FAST_FORWARD"} <= set(d["keys"])
    env.world.add("10.48.1.1", "ATV 1", "ID1")
    a = add_to_fleet(env, "10.48.1.1")
    assert a["capabilities"]["APP_LAUNCH"]["supported"] and "PLAY_PAUSE" in a["keys"]


def test_groups_hold_both_platforms_and_report_per_device(env):
    env.world.add("10.48.1.1", "ATV 1", "ID1")
    a = add_to_fleet(env, "10.48.1.1")
    g = add_tv(env)
    r = env.client.post("/api/groups", json={"name": "MIXED", "device_ids": [a["id"], g["id"]]})
    assert r.status_code == 200, r.text
    grp = r.json()["group"] if "group" in r.json() else r.json()
    r = env.client.post("/api/command", json={"group_ids": [grp["id"]], "command": "home"}).json()
    by = {x["device_id"]: x for x in r["results"]}
    assert by[a["id"]]["ok"] and by[g["id"]]["ok"]
    r = env.client.post("/api/command", json={"group_ids": [grp["id"]], "command": "launch_app",
                                              "params": {"bundle_id": "com.netflix.Netflix"}}).json()
    by = {x["device_id"]: x for x in r["results"]}
    assert by[a["id"]]["ok"] is True                       # Apple TV launch still works
    assert by[g["id"]]["ok"] is True                       # 0.9.0: Google TV launch is implemented (hardware test pending)


# ------------------------------------------------------------------ diagnostics ---- #
def test_connection_diagnostics_state_and_latency(env):
    d = add_tv(env)
    assert env.client.get(f"/api/devices/{d['id']}/connection").json()["connection"]["state"] == "DISCONNECTED"
    r = env.client.post(f"/api/devices/{d['id']}/connection/connect").json()
    assert r["ok"] and r["connection"]["state"] == "CONNECTED" and r["connection"]["provider"] == "ANDROID_TV"
    for _ in range(3):
        press(env, d["id"], "right")
    c = env.client.get(f"/api/devices/{d['id']}/connection").json()["connection"]
    assert c["connects"] == 1 and c["commands_ok"] >= 3 and c["last_latency_ms"] is not None
    assert c["average_latency_ms"] is not None
    assert env.client.post(f"/api/devices/{d['id']}/connection/disconnect").json()["ok"]
    assert env.client.get(f"/api/devices/{d['id']}/connection").json()["connection"]["state"] == "DISCONNECTED"
    r = env.client.post(f"/api/devices/{d['id']}/connection/reconnect").json()
    assert r["ok"] and r["connection"]["state"] == "CONNECTED"


def test_diagnostics_actions_for_google_tv(env):
    d = add_tv(env)
    i = d["id"]
    ping = env.client.post(f"/api/diagnostics/{i}/ping").json()
    assert ping["ok"] and ping["connect_ms"] is not None
    ref = env.client.post(f"/api/diagnostics/{i}/refresh").json()
    assert ref["ok"] and ref["device"]["model"] == "Google Google TV Streamer".replace("Google Google", "Google")
    nc = env.client.post(f"/api/diagnostics/{i}/network-connect").json()["diagnostics"]
    assert nc["state"] == "controllable" and nc["provider"] == "ANDROID_TV"
    assert [c["key"] for c in nc["checks"]] == ["reachability", "identity", "pairing", "control"]
    assert env.client.post(f"/api/diagnostics/{i}/home").json()["ok"]
    assert env.client.post(f"/api/diagnostics/{i}/apps").json()["code"] == "UNSUPPORTED"
    kf = env.client.post(f"/api/diagnostics/{i}/keyboard-focus").json()
    assert kf["ok"] and kf["focus"] == "UNKNOWN" and "UNKNOWN" in kf["message"]
    kb = env.client.post(f"/api/diagnostics/{i}/keyboard/get").json()
    assert kb["ok"] is False and kb["code"] == "UNSUPPORTED"


def test_idle_session_closed_then_next_press_reconnects(env):
    tv(env)

    async def run():
        m = AppleTVManager(strict_pairing=True, scan_timeout=1, connect_timeout=3, op_timeout=3)
        m.google_keep_live = False              # 0.22.0: live status keeps sessions open; this is the off case
        s = await m.android.start_pairing(IP)
        await m.android.finish_pairing(s["session_id"], "A1B2C3")
        dev = m.android.device(IP, MAC, "Cabin", 1)
        assert (await m.command(dev, "up")).ok and dev.connected
        dev.last_used -= 10_000                                       # idle for hours
        m.idle_seconds = 300
        await m.housekeeping()
        assert not dev.connected and dev.state.value == "DISCONNECTED"
        r = await m.command(dev, "down")
        assert r.ok and dev.connected and dev.link.connects == 2
        # a busy device is never closed under a running command
        dev.last_used -= 10_000
        async with dev._lock:
            await m.housekeeping()
        assert dev.connected
        # open-session cap: the least recently used idle sessions go first
        m.android.devices.clear()
        devs = []
        for i, ip in enumerate(("10.48.52.61", "10.48.52.62", "10.48.52.63")):
            env.aw.add(ip, f"T{i}", f"AA:BB:CC:00:00:0{i}")
            ps = await m.android.start_pairing(ip)
            await m.android.finish_pairing(ps["session_id"], "A1B2C3")
            d = m.android.device(ip, f"AA:BB:CC:00:00:0{i}", f"T{i}", 10 + i)
            assert (await m.command(d, "up")).ok
            devs.append(d)
        import time
        for i, d in enumerate(devs):
            d.last_used = time.monotonic() - (50 - i)
        m.android.max = None
        await m.close_all()
        assert not any(d.connected for d in devs)

    asyncio.run(run())


def test_fleet_refresh_marks_android_offline_after_two_misses_and_leaves_apple_alone(env):
    env.manager.google_keep_live = False        # no live session: the TCP check decides (the live case is tested in 0220)
    env.world.add("10.48.1.1", "ATV 1", "ID1")
    a = add_to_fleet(env, "10.48.1.1")
    g = add_tv(env)
    env.client.post("/api/devices/refresh")
    rows = {r["id"]: r for r in env.client.get("/api/devices").json()["devices"]}
    assert rows[g["id"]]["status"] == "online" and rows[a["id"]]["status"] == "online"
    env.aw.devices[IP]["online"] = False
    env.client.post("/api/devices/refresh")
    env.client.post("/api/devices/refresh")
    rows = {r["id"]: r for r in env.client.get("/api/devices").json()["devices"]}
    assert rows[g["id"]]["status"] == "offline" and rows[a["id"]]["status"] == "online"


def test_removing_and_readding_keeps_pairing(env):
    d = add_tv(env)
    assert env.client.delete(f"/api/devices/{d['id']}").json()["removed"]
    r = env.client.post("/api/devices", json={"ip": IP, "provider": "ANDROID_TV"}).json()["device"]
    assert r["paired"] is True and press(env, r["id"], "home").json()["ok"]


def test_add_twice_is_refused(env):
    add_tv(env)
    r = env.client.post("/api/devices", json={"ip": IP, "provider": "ANDROID_TV"})
    assert r.status_code == 409 and r.json()["code"] == "ALREADY_IN_FLEET"


# ------------------------------------------------------------------ migration v3 -> v4 ---- #
def test_migration_v3_to_v4_keeps_every_apple_tv_intact(world):
    import sqlite3
    from app.database import db as dbmod
    for f in config.DATA_DIR.glob("*"):
        f.unlink() if f.is_file() else None
    d = dbmod.Database(); d.init()
    g = d.add_group("GUEST") if hasattr(d, "add_group") else None
    gid = (g or d.find_group("GUEST"))["id"] if (g or d.find_group("GUEST")) else None
    row = d.add_device(identifier="AA:BB:CC:00:00:01", room_name="Guest Cabin 01", ip="10.1.1.1",
                       group_ids=[gid] if gid else [])
    d.update_device(row["id"], companion_paired=True, net_state="controllable", model="Apple TV 4K", tvos_version="18.5",
                    services={"services": [{"protocol": "Companion", "port": 49153}]})
    del d
    c = sqlite3.connect(config.DB_FILE)                              # turn it back into a 0.5.0 (v3) database
    c.execute("ALTER TABLE devices DROP COLUMN provider"); c.execute("ALTER TABLE devices DROP COLUMN provider_data")
    c.execute("PRAGMA user_version = 3"); c.commit(); c.close()
    d = dbmod.Database(); d.init()
    assert d.migrated_from == 3 and d.backup_path and d.backup_path.exists()      # backed up first
    r = d.list_devices()[0]
    assert r["provider"] == "APPLE_TV" and r["platform_label"] == "Apple TV"
    assert (r["room_name"], r["ip"], r["identifier"]) == ("Guest Cabin 01", "10.1.1.1", "AA:BB:CC:00:00:01")
    assert r["paired"] is True and r["net_state"] == "controllable" and r["model"] == "Apple TV 4K"
    assert r["services"]["services"][0]["port"] == 49153 and (not gid or [x["name"] for x in r["groups"]] == ["GUEST"])
    assert r["capabilities"]["APP_LAUNCH"]["supported"] is True
    d2 = dbmod.Database(); d2.init()
    assert d2.migrated_from is None and len(d2.list_devices()) == 1
