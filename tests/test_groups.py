"""GROUPS: user defined, many-to-many, usable for selection and for group-wide commands."""
import sqlite3

from conftest import add_to_fleet
from app import config
from app.database import db as dbmod


def mk(env, ip, name, ident, **kw):
    env.world.add(ip, name, ident, **kw)
    return env.client.post("/api/devices", json={"ip": ip, "room_name": name}).json()["device"]


def group(env, name, description="", device_ids=()):
    r = env.client.post("/api/groups", json={"name": name, "description": description, "device_ids": list(device_ids)})
    assert r.status_code == 200, r.text
    return r.json()["group"]


def test_fresh_install_has_no_fixed_groups(env):
    assert env.client.get("/api/groups").json()["groups"] == []
    d = mk(env, "10.48.1.1", "Cabin 1", "ID1")
    assert d["groups"] == [] and d["group_ids"] == []      # a device need not be in any group


def test_create_rename_delete_unlimited_names(env):
    names = ["OWNER", "BEDROOMS", "PUBLIC AREAS", "MEETING ROOMS", "HOTEL ROOMS", "SUITES", "OFFICES"] + [f"G{i}" for i in range(40)]
    for n in names:
        group(env, n)
    assert len(env.client.get("/api/groups").json()["groups"]) == len(names)
    g = env.client.get("/api/groups").json()["groups"][0]
    # names are unique ignoring case and spacing
    assert env.client.post("/api/groups", json={"name": "  owner "}).status_code == 409
    gid = next(x["id"] for x in env.client.get("/api/groups").json()["groups"] if x["name"] == "OWNER")
    assert env.client.patch(f"/api/groups/{gid}", json={"name": "Principals", "description": "Owner side"}).json()["group"]["name"] == "Principals"
    other = next(x["id"] for x in env.client.get("/api/groups").json()["groups"] if x["name"] == "SUITES")
    assert env.client.patch(f"/api/groups/{other}", json={"name": "principals"}).status_code == 409
    assert env.client.post("/api/groups", json={"name": "   "}).status_code in (409, 422)
    assert env.client.delete(f"/api/groups/{gid}").json()["removed"] is True
    assert env.client.get(f"/api/groups/{gid}").status_code == 404


def test_device_in_many_groups_and_union_selection(env):
    a = mk(env, "10.48.1.1", "Guest Cabin 01", "ID1")
    b = mk(env, "10.48.1.2", "Guest Cabin 02", "ID2")
    c = mk(env, "10.48.1.3", "Crew Mess", "ID3")
    guest = group(env, "GUEST", device_ids=[a["id"], b["id"]])
    lower = group(env, "LOWER DECK", device_ids=[a["id"], c["id"]])
    group(env, "ALL GUEST CABINS", device_ids=[a["id"], b["id"]])
    netflix_a = group(env, "NETFLIX GROUP A", device_ids=[a["id"]])
    row = env.client.get("/api/devices").json()["devices"]
    cabin1 = next(d for d in row if d["id"] == a["id"])
    assert sorted(g["name"] for g in cabin1["groups"]) == ["ALL GUEST CABINS", "GUEST", "LOWER DECK", "NETFLIX GROUP A"]
    # union without duplicates (Cabin 01 is in both groups)
    assert env.db.devices_in_groups([guest["id"], lower["id"]]) == [c["id"], a["id"], b["id"]]   # room-name order
    r = env.client.post("/api/command", json={"group_ids": [guest["id"], lower["id"], netflix_a["id"]], "command": "home"}).json()
    assert r["summary"] == {"total": 3, "succeeded": 3, "failed": 0}
    assert sorted(x["device_id"] for x in r["results"]) == sorted([a["id"], b["id"], c["id"]])
    # a device chosen directly AND through a group is still only addressed once
    r = env.client.post("/api/command", json={"device_ids": [a["id"]], "group_ids": [guest["id"]], "command": "home"}).json()
    assert r["summary"]["total"] == 2


def test_launch_application_on_group_reports_per_device(env):
    a = mk(env, "10.48.1.1", "Guest Cabin 01", "ID1")
    b = mk(env, "10.48.1.2", "Guest Cabin 02", "ID2")
    c = mk(env, "10.48.1.3", "Guest Cabin 03", "ID3")
    d = mk(env, "10.48.1.4", "Guest Cabin 04", "ID4")
    guest = group(env, "GUEST", device_ids=[a["id"], b["id"], c["id"], d["id"]])
    env.world.devices["10.48.1.4"]["online"] = False
    env.world.devices["10.48.1.4"]["tcp_open"] = set()
    r = env.client.post("/api/command", json={"group_ids": [guest["id"]], "command": "launch_app",
                                              "params": {"bundle_id": "com.netflix.Netflix"}}).json()
    by = {x["name"]: x for x in r["results"]}
    assert [by[f"Guest Cabin 0{i}"]["ok"] for i in (1, 2, 3)] == [True, True, True]
    assert by["Guest Cabin 04"]["ok"] is False and by["Guest Cabin 04"]["message"] == "APPLE TV OFFLINE"
    assert r["summary"] == {"total": 4, "succeeded": 3, "failed": 1}


def test_empty_group_command_is_refused_cleanly(env):
    g = group(env, "EMPTY")
    r = env.client.post("/api/command", json={"group_ids": [g["id"]], "command": "home"})
    assert r.status_code == 422 and r.json()["code"] == "NO_TARGETS"
    assert env.client.post("/api/command", json={"command": "home"}).status_code == 422


def test_add_remove_devices_and_safe_delete(env):
    a = mk(env, "10.48.1.1", "A", "ID1")
    b = mk(env, "10.48.1.2", "B", "ID2")
    g = group(env, "TEST ATVs")
    r = env.client.post(f"/api/groups/{g['id']}/devices", json={"device_ids": [a["id"], b["id"], a["id"], 9999]}).json()
    assert r["added"] == 2 and r["group"]["member_count"] == 2
    assert [d["room_name"] for d in env.client.get(f"/api/groups/{g['id']}/devices").json()["devices"]] == ["A", "B"]
    assert env.client.post(f"/api/groups/{g['id']}/devices/remove", json={"device_ids": [a["id"]]}).json()["removed"] == 1
    other = group(env, "OTHER", device_ids=[b["id"]])
    res = env.client.delete(f"/api/groups/{g['id']}").json()
    assert res["devices_affected"] == 1
    devices = {d["id"]: d for d in env.client.get("/api/devices").json()["devices"]}
    assert set(devices) == {a["id"], b["id"]}                               # nobody was removed from the fleet
    assert [x["name"] for x in devices[b["id"]]["groups"]] == ["OTHER"]      # other memberships intact
    # removing a device from the fleet clears its memberships (and nothing else)
    env.client.delete(f"/api/devices/{b['id']}")
    assert env.client.get(f"/api/groups/{other['id']}").json()["group"]["member_count"] == 0


def test_add_to_fleet_with_groups_by_id_and_name(env):
    g1 = group(env, "GUEST")
    env.world.add("10.48.1.1", "A", "ID1")
    r = env.client.post("/api/devices", json={"ip": "10.48.1.1", "group_ids": [g1["id"]], "group": "brand new"}).json()["device"]
    assert sorted(g["name"] for g in r["groups"]) == ["GUEST", "brand new"]     # a new name is created on the spot
    assert r["discovery_sources"] == ["manual"]


def test_smart_groups_are_prepared_not_implemented(env):
    a = mk(env, "10.48.1.1", "A", "ID1")
    cols = {r[1] for r in sqlite3.connect(config.DB_FILE).execute("PRAGMA table_info(groups)")}
    assert {"kind", "rule"} <= cols
    c = sqlite3.connect(config.DB_FILE)
    c.execute("INSERT INTO groups(name, kind, rule, created_at) VALUES ('All Offline', 'smart', '{\"status\": \"offline\"}', 'x')")
    c.commit(); c.close()
    smart = env.client.get("/api/groups").json()["groups"][0]
    assert smart["kind"] == "smart" and smart["member_count"] == 0
    assert env.client.post(f"/api/groups/{smart['id']}/devices", json={"device_ids": [a["id"]]}).json()["added"] == 0


V2_SCHEMA = """
CREATE TABLE devices (id INTEGER PRIMARY KEY AUTOINCREMENT, identifier TEXT NOT NULL UNIQUE, room_name TEXT NOT NULL,
  atv_name TEXT, ip TEXT NOT NULL, model TEXT, tvos_version TEXT, build TEXT, grp TEXT NOT NULL DEFAULT 'GENERAL',
  deck TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'unknown', last_seen TEXT,
  companion_paired INTEGER, current_app TEXT, protocols TEXT, added_at TEXT NOT NULL, location TEXT NOT NULL DEFAULT '',
  services TEXT, last_connected TEXT, discovery_method TEXT, net_state TEXT);
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE favourites (bundle_id TEXT PRIMARY KEY, name TEXT NOT NULL, added_at TEXT NOT NULL);
CREATE TABLE networks (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, cidr TEXT NOT NULL UNIQUE,
  enabled INTEGER NOT NULL DEFAULT 1, added_at TEXT NOT NULL, last_scanned TEXT, last_found INTEGER);
"""


def test_migration_v2_single_group_column_to_many_to_many(world):
    for f in config.DATA_DIR.glob("*"):
        f.unlink()
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(config.DB_FILE)
    c.executescript(V2_SCHEMA)
    c.execute("INSERT INTO settings VALUES ('groups', '[\"GUEST\", \"BEDROOMS\"]')")
    c.execute("INSERT INTO devices(ip,identifier,room_name,grp,added_at) VALUES('10.1.1.1','AA:01','Cabin 1','GUEST','x')")
    c.execute("INSERT INTO devices(ip,identifier,room_name,grp,added_at) VALUES('10.1.1.2','AA:02','Cabin 2','Used Only Here','x')")
    c.execute("INSERT INTO networks(name,cidr,added_at) VALUES('Old', '10.9.9.0/24', 'x')")
    c.execute("PRAGMA user_version = 2"); c.commit(); c.close()
    d = dbmod.Database(); d.init()
    assert d.migrated_from == 2 and d.backup_path and d.backup_path.exists()
    names = {g["name"] for g in d.list_groups()}
    assert names == {"GUEST", "BEDROOMS", "Used Only Here"}          # configured AND in-use groups survive
    rows = {r["room_name"]: r for r in d.list_devices()}
    assert [g["name"] for g in rows["Cabin 1"]["groups"]] == ["GUEST"]
    assert [g["name"] for g in rows["Cabin 2"]["groups"]] == ["Used Only Here"]
    assert d.list_networks()[0]["source"] == "manual"                # existing networks keep working
    # the migrated database accepts new devices (old grp column is never written) and is idempotent
    d.add_device(identifier="AA:03", room_name="New", ip="10.1.1.3", group_ids=[d.find_group("GUEST")["id"]])
    assert len(d.find_group("guest")["device_ids"]) == 2
    d2 = dbmod.Database(); d2.init()
    assert d2.migrated_from is None and len(d2.list_devices()) == 3
    for f in config.DATA_DIR.glob("*"):
        f.unlink()
