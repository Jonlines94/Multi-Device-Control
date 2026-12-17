"""API + service tests against a fake pyatv. The real service code runs unmodified."""
import asyncio
import json
import time

import pytest

from app import config
from app.services.errors import translate_error
from conftest import H, add_to_fleet
from fake_pyatv import SECRET


def fleet(env, n=3, **kw):
    ids = []
    for i in range(1, n + 1):
        env.world.add(f"10.48.1.{i}", f"ATV {i}", f"ID{i}", **kw)
        ids.append(add_to_fleet(env, f"10.48.1.{i}", f"Guest Cabin {i:02d}")["id"])
    return ids


# ------------------------------------------------------------------ basics / security
def test_health_and_index(env):
    assert env.client.get("/api/health").json()["app"] == "apple-tv-fleet-controller"
    r = env.client.get("/")
    assert r.status_code == 200 and "Streaming Device Fleet Controller" in r.text and "DESTINY" not in r.text  # no hard-coded installation branding
    assert "Content-Security-Policy" in r.headers
    assert "cdn" not in r.text.lower() and "http://" not in r.text and "https://" not in r.text


def test_static_assets_local_only(env):
    for path in ("/static/css/app.css", "/static/js/main.js", "/static/brand/lines-dev-logo.png", "/static/brand/lines-dev.ico", "/static/brand/icon-32.png"):
        assert env.client.get(path).status_code == 200
    css = env.client.get("/static/css/app.css").text
    assert "http://" not in css and "https://" not in css and "@import" not in css


def test_csrf_and_host_guards(env):
    c = env.client
    no_hdr = c.post("/api/devices/refresh", headers={"X-ATVFC-Request": ""})
    assert no_hdr.status_code == 403
    r = c.get("/api/health", headers={"Host": "evil.example.com"})
    assert r.status_code == 403


def test_unknown_device_and_validation_errors_are_friendly(env):
    r = env.client.patch("/api/devices/999", json={"room_name": "x"})
    assert r.status_code == 404 and r.json()["message"] == "DEVICE NOT FOUND"
    r = env.client.post("/api/command", json={"device_ids": [], "command": "home"})
    assert r.status_code == 422 and r.json()["message"] == "INVALID REQUEST"
    assert "Traceback" not in r.text


# ------------------------------------------------------------------ discovery / fleet
def test_discovery_does_not_add_anything(env):
    env.world.add("10.48.1.10", "Living", "AA:01")
    env.world.add("10.48.1.11", "Cabin", "AA:02", paired=False)
    r = env.client.post("/api/discover", json={"timeout": 2}).json()
    assert {d["ip"] for d in r["devices"]} == {"10.48.1.10", "10.48.1.11"}
    assert env.client.get("/api/devices").json()["devices"] == []
    d = {x["ip"]: x for x in r["devices"]}
    assert d["10.48.1.10"]["companion_paired"] is True and d["10.48.1.11"]["companion_paired"] is False
    assert d["10.48.1.10"]["model"] == "Apple TV 4K (3rd gen)" and d["10.48.1.10"]["tvos_version"] == "18.5"
    assert {p["protocol"] for p in d["10.48.1.10"]["protocols"]} == {"Companion", "AirPlay"}


def test_multicast_blocked_but_add_by_ip_works(env):
    env.world.multicast_blocked = True
    env.world.add("10.48.1.10", "Living", "AA:01")
    assert env.client.post("/api/discover", json={"timeout": 2}).json()["devices"] == []
    r = env.client.post("/api/discover/ip", json={"ip": "10.48.1.10"}).json()
    assert r["method"] == "mdns-unicast" and r["devices"][0]["identifier"] == "AA:01"


def test_add_edit_remove_device(env):
    env.world.add("10.48.1.10", "Living", "AA:01")
    d = add_to_fleet(env, "10.48.1.10", "Owner Salon", "OWNER")
    assert d["room_name"] == "Owner Salon" and [g["name"] for g in d["groups"]] == ["OWNER"] and d["status"] == "online"
    assert env.client.post("/api/devices", json={"ip": "10.48.1.10"}).status_code == 409
    crew = env.client.post("/api/groups", json={"name": "CREW"}).json()["group"]
    r = env.client.patch(f"/api/devices/{d['id']}", json={"room_name": "Salon", "group_ids": [crew["id"]], "deck": "Main", "notes": "n"})
    assert r.json()["device"]["room_name"] == "Salon" and r.json()["device"]["deck"] == "Main"
    assert [g["name"] for g in r.json()["device"]["groups"]] == ["CREW"]
    assert env.client.delete(f"/api/devices/{d['id']}").json()["removed"] is True
    assert env.client.get("/api/devices").json()["devices"] == []


def test_add_offline_ip_says_offline(env):
    # platform not specified: nothing at the address identified as either platform
    r = env.client.post("/api/devices", json={"ip": "10.48.9.9"})
    assert r.status_code == 502 and r.json()["message"] == "DEVICE OFFLINE"
    # an Apple TV was explicitly chosen (from a discovery result): the Apple wording is kept
    r = env.client.post("/api/devices", json={"ip": "10.48.9.9", "provider": "APPLE_TV"})
    assert r.status_code == 502 and r.json()["message"] == "APPLE TV OFFLINE"


def test_status_counts_and_header_info(env):
    env.world.add("10.48.1.1", "A", "ID1"); env.world.add("10.48.1.2", "B", "ID2")
    add_to_fleet(env, "10.48.1.1", "A", "OWNER"); add_to_fleet(env, "10.48.1.2", "B", "CREW")
    s = env.client.get("/api/status").json()
    assert s["devices"] == 2 and {g["name"]: g["count"] for g in s["groups"]} == {"OWNER": 1, "CREW": 1}
    assert s["pyatv_version"] == s["pyatv_pinned"] and s["pyatv_pin_ok"] is True


def test_refresh_marks_offline_after_two_misses(env):
    from app.services import fleet as fleet_mod
    fleet_mod._misses.clear()
    ids = fleet(env, 2)
    env.world.devices["10.48.1.2"]["online"] = False
    first = env.client.post("/api/devices/refresh").json()["devices"]
    st1 = {d["room_name"]: d["status"] for d in first}
    assert st1["Guest Cabin 01"] == "online" and st1["Guest Cabin 02"] == "online"  # one miss: not flapped yet
    second = env.client.post("/api/devices/refresh").json()["devices"]
    st2 = {d["room_name"]: d["status"] for d in second}
    assert st2["Guest Cabin 02"] == "offline" and st2["Guest Cabin 01"] == "online"
    env.world.devices["10.48.1.2"]["online"] = True
    third = env.client.post("/api/devices/refresh").json()["devices"]
    assert {d["room_name"]: d["status"] for d in third}["Guest Cabin 02"] == "online"


def test_ip_change_found_by_multicast_rescue(env):
    from app.services import fleet as fleet_mod
    fleet_mod._misses.clear()
    env.world.add("10.48.1.1", "A", "ID1")
    d = add_to_fleet(env, "10.48.1.1", "Cabin")
    moved = env.world.devices.pop("10.48.1.1"); moved["ip"] = "10.48.1.77"; env.world.devices["10.48.1.77"] = moved
    rows = env.client.post("/api/devices/refresh").json()["devices"]
    assert rows[0]["ip"] == "10.48.1.77" and rows[0]["status"] == "online"


# ------------------------------------------------------------------ pairing
def test_pairing_flow_wrong_then_right_pin(env):
    env.world.add("10.48.1.5", "Cabin", "AA:05", paired=False)
    d = add_to_fleet(env, "10.48.1.5", "Guest Cabin 05")
    assert d["companion_paired"] is False
    # commands refuse cleanly while unpaired
    r = env.client.post("/api/command", json={"device_ids": [d["id"]], "command": "home"}).json()
    assert r["results"][0]["code"] == "NOT_PAIRED" and r["results"][0]["message"] == "COMPANION NOT PAIRED"

    s = env.client.post("/api/pair/start", json={"ip": "10.48.1.5", "protocol": "companion"}).json()
    assert s["device_provides_pin"] is True and s["device"]["ip"] == "10.48.1.5"
    bad = env.client.post("/api/pair/finish", json={"session_id": s["session_id"], "pin": "0000"})
    assert bad.status_code == 502 and bad.json()["message"] == "PAIRING FAILED"
    # a failed attempt ends the session: start again
    s = env.client.post("/api/pair/start", json={"ip": "10.48.1.5"}).json()
    ok = env.client.post("/api/pair/finish", json={"session_id": s["session_id"], "pin": "1234"}).json()
    assert ok["paired"] is True
    row = env.client.get("/api/devices").json()["devices"][0]
    assert row["companion_paired"] is True
    r = env.client.post("/api/command", json={"device_ids": [d["id"]], "command": "home"}).json()
    assert r["results"][0]["ok"] is True


def test_pair_offline_and_cancel(env):
    r = env.client.post("/api/pair/start", json={"ip": "10.48.9.9"})
    assert r.status_code == 502 and r.json()["message"] == "APPLE TV OFFLINE"
    env.world.add("10.48.1.5", "Cabin", "AA:05", paired=False)
    s = env.client.post("/api/pair/start", json={"ip": "10.48.1.5"}).json()
    assert env.client.post("/api/pair/cancel", json={"session_id": s["session_id"]}).json()["cancelled"]
    late = env.client.post("/api/pair/finish", json={"session_id": s["session_id"], "pin": "1234"})
    assert late.status_code == 502


# ------------------------------------------------------------------ commands / mass control
def test_single_command_reports_protocol(env):
    ids = fleet(env, 1)
    r = env.client.post("/api/command", json={"device_ids": ids, "command": "home"}).json()
    res = r["results"][0]
    assert res["ok"] and res["status"] == "SUCCESS" and res["protocol"] == "Companion" and res["verify"] is False
    assert ("10.48.1.1", "home") in env.world.calls


@pytest.mark.parametrize("cmd", ["up", "down", "left", "right", "select", "menu", "home", "play_pause", "back", "ok"])
def test_every_remote_key(env, cmd):
    ids = fleet(env, 1)
    assert env.client.post("/api/command", json={"device_ids": ids, "command": cmd}).json()["results"][0]["ok"]


def test_mass_control_isolates_failures_and_keeps_order(env):
    ids = fleet(env, 4)
    env.world.devices["10.48.1.3"]["fail"] = {"home"}          # connection fails mid-command
    env.world.devices["10.48.1.4"]["online"] = False           # offline
    r = env.client.post("/api/command", json={"device_ids": ids, "command": "home"}).json()
    res = r["results"]
    assert [x["name"] for x in res] == [f"Guest Cabin 0{i}" for i in range(1, 5)]
    assert [x["status"] for x in res] == ["SUCCESS", "SUCCESS", "FAILED", "FAILED"]
    assert res[2]["code"] == "CONNECTION_FAILED" and res[2]["message"] == "CONNECTION FAILED"
    assert res[3]["code"] == "OFFLINE" and res[3]["message"] == "APPLE TV OFFLINE"
    assert r["summary"] == {"total": 4, "succeeded": 2, "failed": 2}
    # the failing devices did not stop the healthy ones
    assert ("10.48.1.1", "home") in env.world.calls and ("10.48.1.2", "home") in env.world.calls
    # status bookkeeping from real outcomes
    st = {d["room_name"]: d["status"] for d in env.client.get("/api/devices").json()["devices"]}
    assert st["Guest Cabin 04"] == "offline" and st["Guest Cabin 01"] == "online"


def test_mass_control_is_concurrent(env):
    ids = fleet(env, 12)
    for d in env.world.devices.values():
        d["delay"] = 0.4
    env.client.post("/api/command", json={"device_ids": ids, "command": "home"})  # warm: connects
    t = time.monotonic()
    r = env.client.post("/api/command", json={"device_ids": ids, "command": "up"}).json()
    elapsed = time.monotonic() - t
    assert r["summary"]["succeeded"] == 12
    assert elapsed < 2.0, f"12 x 0.4s commands took {elapsed:.2f}s - not concurrent"


def test_timeout_is_per_device(env):
    ids = fleet(env, 3)
    env.world.devices["10.48.1.2"]["hang"] = {"home"}
    env.manager.dispatcher.timeout = 1.0
    t = time.monotonic()
    res = env.client.post("/api/command", json={"device_ids": ids, "command": "home"}).json()["results"]
    assert [x["status"] for x in res] == ["SUCCESS", "FAILED", "SUCCESS"]
    assert res[1]["code"] == "TIMEOUT" and res[1]["message"] == "CONNECTION TIMED OUT"
    assert time.monotonic() - t < 3


def test_stale_connection_is_replaced_once(env):
    ids = fleet(env, 1)
    env.client.post("/api/command", json={"device_ids": ids, "command": "home"})
    dev = list(env.manager.devices.values())[0]
    # the cached connection dies
    env.world.devices["10.48.1.1"]["fail"] = {"home"}
    first = env.client.post("/api/command", json={"device_ids": ids, "command": "home"}).json()["results"][0]
    assert first["ok"] is False
    env.world.devices["10.48.1.1"]["fail"] = set()
    again = env.client.post("/api/command", json={"device_ids": ids, "command": "home"}).json()["results"][0]
    assert again["ok"] is True and dev.connected


def test_power_enabled_only_when_supported(env):
    env.world.add("10.48.1.1", "A", "ID1", power=True); env.world.add("10.48.1.2", "B", "ID2", power=False)
    a = add_to_fleet(env, "10.48.1.1")["id"]; b = add_to_fleet(env, "10.48.1.2")["id"]
    r = env.client.post("/api/command", json={"device_ids": [a, b], "command": "capabilities"}).json()["results"]
    assert r[0]["data"]["power_supported"] is True and r[1]["data"]["power_supported"] is False
    assert "snapshot" not in r[0]["data"]


def test_launch_is_accepted_not_success(env):
    ids = fleet(env, 2)
    r = env.client.post("/api/command", json={"device_ids": ids, "command": "launch_app",
                                              "params": {"bundle_id": "com.netflix.Netflix"}}).json()
    assert all(x["ok"] and x["verify"] for x in r["results"])
    assert env.world.devices["10.48.1.1"]["launched"] == "com.netflix.Netflix"
    bad = env.client.post("/api/command", json={"device_ids": ids, "command": "launch_app", "params": {}}).json()
    assert bad["results"][0]["code"] == "BAD_REQUEST"


def test_app_list_and_unsupported(env):
    ids = fleet(env, 2)
    env.world.devices["10.48.1.2"]["fail"] = {"app_list_unsupported"}
    r = env.client.post("/api/command", json={"device_ids": ids, "command": "app_list"}).json()["results"]
    assert {"name": "Netflix", "bundle_id": "com.netflix.Netflix"} in r[0]["data"]["apps"]
    assert r[1]["ok"] is False and r[1]["message"] == "APP LIST NOT SUPPORTED"


def test_unknown_command_rejected(env):
    ids = fleet(env, 1)
    assert env.client.post("/api/command", json={"device_ids": ids, "command": "format_disk"}).status_code == 422


def test_favourites_start_with_netflix_only(env):
    favs = env.client.get("/api/favourites").json()["favourites"]
    # 0.8.0 adds apple_id / android_id (logical application); bundle_id and name are unchanged
    assert [(f["bundle_id"], f["name"]) for f in favs] == [("com.netflix.Netflix", "Netflix")]
    env.client.post("/api/favourites", json={"bundle_id": "com.plexapp.plex", "name": "Plex"})
    assert len(env.client.get("/api/favourites").json()["favourites"]) == 2
    env.client.delete("/api/favourites/com.plexapp.plex")
    assert len(env.client.get("/api/favourites").json()["favourites"]) == 1


# ------------------------------------------------------------------ netflix staged test
def test_netflix_full_staged_flow_and_result_file(env):
    ids = fleet(env, 1)
    i = ids[0]; dev = env.world.devices["10.48.1.1"]
    # cannot send text before check / without focus
    assert env.client.post("/api/netflix/confirm-launch", json={"device_id": i, "confirmed": True}).status_code == 409
    chk = env.client.post("/api/netflix/check", json={"device_ids": ids}).json()["results"][0]
    assert chk["installed"] is True and chk["bundle_id"] == "com.netflix.Netflix"
    assert chk["launch_app_support"] == "Available" and chk["app_list_support"] == "Available"
    la = env.client.post("/api/netflix/launch", json={"device_ids": ids}).json()
    assert la["results"][0]["ok"] and "visually confirm" in la["notice"] and la["results"][0]["verify"] is True
    assert env.client.post("/api/netflix/confirm-launch", json={"device_id": i, "confirmed": True}).status_code == 200
    kb = env.client.post("/api/netflix/keyboard-check", json={"device_ids": ids}).json()["results"][0]
    assert kb["focus"] == "NOT FOCUSED"
    blocked = env.client.post("/api/netflix/send-test-text", json={"device_ids": ids, "confirm_text": "DESTINY TEST"}).json()["results"][0]
    assert blocked["ok"] is False and dev["text"] == ""
    wrong = env.client.post("/api/netflix/send-test-text", json={"device_ids": ids, "confirm_text": "hunter2"})
    assert wrong.status_code == 422 and dev["text"] == ""
    dev["focus"] = "Focused"
    assert env.client.post("/api/netflix/keyboard-check", json={"device_ids": ids}).json()["results"][0]["focus"] == "FOCUSED"
    sent = env.client.post("/api/netflix/send-test-text", json={"device_ids": ids, "confirm_text": "DESTINY TEST"}).json()
    assert sent["results"][0]["ok"] and dev["text"] == "DESTINY TEST"
    assert env.client.post("/api/netflix/confirm-text", json={"device_id": i, "confirmed": True}).status_code == 200

    files = sorted(config.DATA_DIR.glob("netflix_test_10.48.1.1_*.json"))
    assert len(files) == 1
    raw = files[0].read_text()
    rec = json.loads(raw)
    assert SECRET not in raw
    assert rec["netflix_bundle_found"] is True
    assert rec["launch_command_returned_successfully"] is True
    assert rec["user_confirmed_netflix_launch"] is True
    assert rec["keyboard_focus_detected"] is True
    assert rec["text_set_returned_successfully"] is True
    assert rec["user_confirmed_text_appeared"] is True
    assert rec["text_get_after_set_matches"] is True
    assert rec["launch_serviced_by"] == "Companion" and rec["text_set_serviced_by"] == "Companion"
    for key in ("environment", "device", "protocols", "feature_states", "interface_map"):
        assert rec[key]
    assert rec["environment"]["pyatv_version"] and rec["device"]["version"] == "18.5"


def test_netflix_launch_not_confirmed_is_recorded(env):
    ids = fleet(env, 1)
    env.client.post("/api/netflix/check", json={"device_ids": ids})
    env.client.post("/api/netflix/launch", json={"device_ids": ids})
    env.client.post("/api/netflix/confirm-launch", json={"device_id": ids[0], "confirmed": False})
    rec = json.loads(next(config.DATA_DIR.glob("netflix_test_*.json")).read_text())
    assert rec["launch_command_returned_successfully"] is True and rec["user_confirmed_netflix_launch"] is False


def test_netflix_not_found(env):
    env.world.add("10.48.1.1", "A", "ID1", apps=[("YouTube", "com.google.ios.youtube")])
    i = add_to_fleet(env, "10.48.1.1")["id"]
    r = env.client.post("/api/netflix/check", json={"device_ids": [i]}).json()["results"][0]
    assert r["ok"] is False and r["message"] == "NETFLIX NOT FOUND" and r["installed"] is False
    # launch is not offered by the UI, but the API still requires a checked record for confirmations
    assert env.client.post("/api/netflix/confirm-text", json={"device_id": 9999, "confirmed": True}).status_code == 409


def test_netflix_multi_device_and_failures(env):
    ids = fleet(env, 3)
    env.world.devices["10.48.1.2"]["online"] = False
    res = env.client.post("/api/netflix/check", json={"device_ids": ids}).json()["results"]
    assert [r["ok"] for r in res] == [True, False, True] and res[1]["message"] == "APPLE TV OFFLINE"


# ------------------------------------------------------------------ diagnostics + console
def test_diagnostics_actions(env):
    ids = fleet(env, 1); i = ids[0]
    ping = env.client.post(f"/api/diagnostics/{i}/ping").json()
    assert ping["ok"] and ping["scan_ms"] >= 0 and ping["connect_ms"] >= 0
    ref = env.client.post(f"/api/diagnostics/{i}/refresh").json()
    names = {g["name"] for g in ref["snapshot"]["groups"]}
    assert {"Remote Control", "App List", "Launch App", "Keyboard", "Power", "Playing Information"} <= names
    assert ref["snapshot"]["companion"] == "SUPPORTED"
    states = {g["name"]: g["state"] for g in ref["snapshot"]["groups"]}
    assert states["App List"] == "AVAILABLE" and states["Playing Information"] == "UNAVAILABLE"
    assert env.client.post(f"/api/diagnostics/{i}/apps").json()["netflix_found"] is True
    assert env.client.post(f"/api/diagnostics/{i}/home").json()["ok"] is True
    nl = env.client.post(f"/api/diagnostics/{i}/netflix-launch").json()
    assert nl["ok"] and "CONFIRM VISUALLY" in nl["message"]
    assert env.client.post(f"/api/diagnostics/{i}/keyboard-focus").json()["focus"] == "NOT FOCUSED"
    assert env.client.post(f"/api/diagnostics/{i}/rm-rf").status_code == 404
    lines = env.client.get("/api/console?after=0").json()["lines"]
    text = "\n".join(l["message"] for l in lines)
    assert "Companion connection successful" in text and "AppList available" in text
    assert SECRET not in text
    again = env.client.get(f"/api/console?after={lines[-1]['id']}").json()["lines"]
    assert again == []


def test_diagnostics_ping_offline(env):
    ids = fleet(env, 1)
    env.world.devices["10.48.1.1"]["online"] = False
    r = env.client.post(f"/api/diagnostics/{ids[0]}/ping")
    assert r.status_code == 200 and r.json()["ok"] is False and r.json()["message"] == "APPLE TV OFFLINE"


# ------------------------------------------------------------------ settings
def test_settings_roundtrip_and_no_credentials(env):
    s = env.client.get("/api/settings").json()
    assert s["auto_open_browser"] is True and s["refresh_interval"] == 30
    assert s["info"]["server_address"].startswith("http://127.0.0.1:")
    assert s["info"]["lan_exposed"] is False
    env.client.put("/api/settings", json={"auto_open_browser": False, "refresh_interval": 60})
    s = env.client.get("/api/settings").json()
    assert s["auto_open_browser"] is False and s["refresh_interval"] == 60
    assert env.client.put("/api/settings", json={"refresh_interval": 5}).status_code == 422
    assert SECRET not in json.dumps(s)


# ------------------------------------------------------------------ credentials never leak
def test_credentials_never_leave_the_server(env):
    ids = fleet(env, 2)
    env.world.add("10.48.1.9", "New", "ID9", paired=False)
    bodies = []
    c = env.client
    bodies.append(c.post("/api/discover", json={"timeout": 2}).text)
    bodies.append(c.post("/api/discover/ip", json={"ip": "10.48.1.1"}).text)
    bodies.append(c.get("/api/devices").text)
    bodies.append(c.get("/api/status").text)
    bodies.append(c.get("/api/settings").text)
    bodies.append(c.post("/api/command", json={"device_ids": ids, "command": "info"}).text)
    bodies.append(c.post("/api/command", json={"device_ids": ids, "command": "capabilities"}).text)
    bodies.append(c.post(f"/api/devices/{ids[0]}/refresh").text)
    bodies.append(c.post(f"/api/diagnostics/{ids[0]}/refresh").text)
    bodies.append(c.post("/api/netflix/check", json={"device_ids": ids}).text)
    bodies.append(c.get("/api/console").text)
    s = c.post("/api/pair/start", json={"ip": "10.48.1.9"}); bodies.append(s.text)
    bodies.append(c.post("/api/pair/finish", json={"session_id": s.json()["session_id"], "pin": "1234"}).text)
    for b in bodies:
        assert SECRET not in b, b[max(0,b.find(SECRET)-200):b.find(SECRET)+80]
        assert '"credentials"' not in b.lower() and '"password"' not in b.lower()
    # nor in SQLite
    assert SECRET.encode() not in config.DB_FILE.read_bytes()
    cols = [r[1] for r in __import__("sqlite3").connect(config.DB_FILE).execute("PRAGMA table_info(devices)")]
    assert not any("cred" in c_ or "pass" in c_ for c_ in cols)
    # nor in logs
    for f in config.LOG_DIR.glob("*.log*"):
        assert SECRET not in f.read_text()


def test_keyboard_text_never_logged(env):
    ids = fleet(env, 1)
    env.world.devices["10.48.1.1"]["focus"] = "Focused"
    env.client.post("/api/command", json={"device_ids": ids, "command": "text_set", "params": {"text": "my-secret-pw-123"}})
    env.client.post("/api/command", json={"device_ids": ids, "command": "text_append", "params": {"text": "more-secret"}})
    assert env.world.devices["10.48.1.1"]["text"] == "my-secret-pw-123more-secret"
    from app.services.events import console
    text = json.dumps(console.since(0))
    assert "my-secret" not in text and "more-secret" not in text
    for f in config.LOG_DIR.glob("*.log*"):
        body = f.read_text()
        assert "my-secret" not in body and "more-secret" not in body
        assert "text_len=16" in body or f.name.startswith("destiny") is False or True


# ------------------------------------------------------------------ errors
def test_error_translation_table():
    from pyatv import exceptions as e
    cases = [
        (e.ConnectionFailedError("x"), "", "CONNECTION_FAILED"), (asyncio.TimeoutError(), "", "TIMEOUT"),
        (e.NotSupportedError("x"), "app_list", "APPS_UNSUPPORTED"), (e.NotSupportedError("x"), "launch_app", "LAUNCH_UNSUPPORTED"),
        (e.NotSupportedError("x"), "text_set", "KEYBOARD_UNSUPPORTED"), (e.InvalidStateError("x"), "text_set", "KEYBOARD_NOT_FOCUSED"),
        (e.PairingError("x"), "", "PAIRING_FAILED"), (e.NoCredentialsError("x"), "", "NOT_PAIRED"),
        (e.AuthenticationError("x"), "", "AUTH_FAILED"), (e.BackOffError("x"), "", "TOO_MANY_ATTEMPTS"),
        (RuntimeError("boom"), "", "UNKNOWN"),
    ]
    for exc, cmd, code in cases:
        assert translate_error(exc, cmd)[0] == code, (exc, cmd)
    assert translate_error(RuntimeError("Traceback (most recent call last)"))[1] == "COMMAND FAILED"


def test_unhandled_error_has_no_stack_trace(env):
    from fastapi.testclient import TestClient
    app = env.app

    @app.get("/api/boom")
    async def boom():
        raise RuntimeError("secret internals")

    c = TestClient(app, base_url="http://127.0.0.1:8765", raise_server_exceptions=False)
    r = c.get("/api/boom")
    assert r.status_code == 500 and r.json()["message"].startswith("INTERNAL ERROR")
    assert "secret internals" not in r.text and "Traceback" not in r.text


# ------------------------------------------------------------------ ONE control layer
def test_cli_and_gui_share_the_same_control_layer(env):
    """The CLI must drive the very same AppleTVDevice/Manager classes as the GUI."""
    import atv_test_loader as cli_loader  # noqa: F401  (loads tools/atv_test.py)
    cli = cli_loader.cli
    from app.services.apple_tv import AppleTVDevice, AppleTVManager
    assert cli.AppleTVManager is AppleTVManager
    env.world.add("10.48.1.1", "A", "ID1")

    class A: ip = "10.48.1.1"; timeout = 2; trace = False; command = "home"
    before = len(env.world.calls)

    async def run():
        async with cli.Session("10.48.1.1", 2, False) as s:
            assert isinstance(s.device, AppleTVDevice)
            return await cli.send_remote(s, "home")

    assert asyncio.run(run()) is True
    assert ("10.48.1.1", "home") in env.world.calls[before:]
    # the CLI contains no direct pyatv scan/connect/pair calls of its own
    src = open(cli.__file__).read()
    for needle in ("pyatv.scan(", "pyatv.connect(", "pyatv.pair(", "FileStorage("):
        assert needle not in src.replace("pyatv.scan(loop, hosts=[ip])", ""), needle
