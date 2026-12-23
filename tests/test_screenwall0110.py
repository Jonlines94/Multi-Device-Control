"""0.11.0 SCREEN WALL: storage, API, migration, backup, replacement, ScreenSource honesty, stream lifecycle."""
import base64
import sqlite3
import zipfile
from pathlib import Path

import pytest

from app import config
from app.database import db as dbmod
from app.database.db import Database
from app.services import roles
from app.services import screen_source as ss
from conftest import add_to_fleet

W = "/api/screen-walls"


def mk(env, n, name=None, android=False):
    ip = f"10.60.0.{n}"
    if android:
        env.aw.add(ip, name or f"Cabin {n}", f"AND-{n}") if hasattr(env.aw, "add") else None
    else:
        env.world.add(ip, name or f"Cabin {n}", f"ID-{n}")
    return env.client.post("/api/devices", json={"ip": ip, "room_name": name or f"Cabin {n}"}).json()["device"]


def main_wall(env, fixed=True):
    """The Main Wall. A fresh install's wall is automatic since 0.29.0; these tests use the classic fixed 5 x 5."""
    w = env.client.get(W).json()["walls"][0]
    if fixed and w.get("auto"):
        env.client.patch(f"{W}/{w['id']}", json={"size": 25})
        w = env.client.get(W).json()["walls"][0]
    return w


def wall(env, wid):
    return env.client.get(f"{W}/{wid}").json()["wall"]


def pos(w, p):
    return w["slot_list"][p - 1]


# --------------------------------------------------------------------------- defaults / schema ----- #
def test_fresh_install_has_only_main_wall_with_25_empty_slots(env):
    walls = env.client.get(W).json()
    assert [w["name"] for w in walls["walls"]] == ["Main Wall"] and walls["walls"][0]["is_default"]
    assert walls["walls"][0]["auto"]            # 0.29.0: starts with one screen and grows
    main_wall(env)                                         # make it the classic 5 x 5 for the rest of this test
    w = wall(env, walls["walls"][0]["id"])
    assert [s["position"] for s in w["slot_list"]] == list(range(1, 26))
    assert all(s["device_id"] is None and s["display_options"] == {} for s in w["slot_list"]) and w["assigned"] == 0
    assert {"slot_id", "wall_id", "position", "device_id", "display_options", "created_at", "updated_at"} <= set(w["slot_list"][0])


def test_schema_constraints(env):
    wid = main_wall(env)["id"]
    d = mk(env, 1)
    with env.db._conn() as c:
        with pytest.raises(sqlite3.IntegrityError):
            c.execute("INSERT INTO screen_wall_slots(wall_id,position,created_at,updated_at) VALUES (?,26,'x','x')", (wid,))
        with pytest.raises(sqlite3.IntegrityError):
            c.execute("INSERT INTO screen_wall_slots(wall_id,position,created_at,updated_at) VALUES (?,0,'x','x')", (wid,))
        with pytest.raises(sqlite3.IntegrityError):                                    # UNIQUE(wall_id, position)
            c.execute("INSERT INTO screen_wall_slots(wall_id,position,created_at,updated_at) VALUES (?,3,'x','x')", (wid,))
        c.execute("UPDATE screen_wall_slots SET device_id=? WHERE wall_id=? AND position=1", (d["id"], wid))
        with pytest.raises(sqlite3.IntegrityError):                                    # UNIQUE(wall_id, device_id)
            c.execute("UPDATE screen_wall_slots SET device_id=? WHERE wall_id=? AND position=2", (d["id"], wid))


def _v7_database(path):
    from test_fleet0100 import _v6_database
    _v6_database(path)
    c = sqlite3.connect(path)
    c.executescript(dbmod.FLEET_SCHEMA)
    c.execute("PRAGMA user_version = 7"); c.commit(); c.close()


def test_migration_v7_to_v8_is_additive_and_creates_main_wall(tmp_path, monkeypatch):
    p = tmp_path / "data"; p.mkdir()
    _v7_database(p / "fleet.db")
    monkeypatch.setattr(config, "DB_PATH", p / "fleet.db", raising=False)
    before = sqlite3.connect(p / "fleet.db").execute("SELECT COUNT(*) FROM devices").fetchone()[0]
    db = Database(p / "fleet.db") if "path" in Database.__init__.__code__.co_varnames else Database()
    db.init()
    assert db.migrated_from == 7
    with db._conn() as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == dbmod.SCHEMA_VERSION
        assert c.execute("SELECT COUNT(*) FROM devices").fetchone()[0] == before
        assert c.execute("SELECT COUNT(*) FROM screen_walls").fetchone()[0] == 1
        assert c.execute("SELECT COUNT(*) FROM screen_wall_slots").fetchone()[0] == 25
    db.init()                                                                             # idempotent
    assert len(db.walls.list_walls()) == 1


# --------------------------------------------------------------------------- assign / clear ------ #
def test_assign_persists_immediately_and_survives_restart(env):
    wid = main_wall(env)["id"]
    d = mk(env, 1)
    w = env.client.put(f"{W}/{wid}/slots/7", json={"device_id": d["id"]}).json()["wall"]
    assert pos(w, 7)["device_id"] == d["id"] and w["assigned"] == 1
    db2 = Database(); db2.init()                                                          # "restart"
    assert db2.walls.get_wall(wid)["slot_list"][6]["device_id"] == d["id"]
    assert any(e["action"] == "screenwall_device_assigned" for e in env.db.fleet.list_audit())


def test_clear_slot(env):
    wid = main_wall(env)["id"]
    d = mk(env, 1)
    env.client.put(f"{W}/{wid}/slots/3", json={"device_id": d["id"]})
    w = env.client.delete(f"{W}/{wid}/slots/3").json()["wall"]
    assert pos(w, 3)["device_id"] is None and w["assigned"] == 0
    assert any(e["action"] == "screenwall_slot_cleared" for e in env.db.fleet.list_audit())


def test_duplicate_device_on_same_wall_is_refused_with_the_slot(env):
    wid = main_wall(env)["id"]
    d = mk(env, 1)
    env.client.put(f"{W}/{wid}/slots/7", json={"device_id": d["id"]})
    r = env.client.put(f"{W}/{wid}/slots/9", json={"device_id": d["id"]})
    assert r.status_code == 409 and r.json()["code"] == "DUPLICATE" and r.json()["position"] == 7
    assert "SLOT 7" in r.json()["message"]
    assert pos(wall(env, wid), 9)["device_id"] is None
    # CHANGE DEVICE on the same slot with the same device is fine; the same device on ANOTHER wall is fine
    assert env.client.put(f"{W}/{wid}/slots/7", json={"device_id": d["id"]}).status_code == 200
    other = env.client.post(W, json={"name": "Bridge"}).json()["wall"]["id"]
    assert env.client.put(f"{W}/{other}/slots/1", json={"device_id": d["id"]}).status_code == 200


def test_position_outside_1_25_and_unknown_things_rejected(env):
    wid = main_wall(env)["id"]
    d = mk(env, 1)
    for p in (0, 26, -1, 999):
        r = env.client.put(f"{W}/{wid}/slots/{p}", json={"device_id": d["id"]})
        assert r.status_code == 422 and r.json()["code"] == "BAD_POSITION"
        assert env.client.delete(f"{W}/{wid}/slots/{p}").status_code == 422
    assert env.client.put(f"{W}/{wid}/slots/1", json={"device_id": 9999}).status_code == 404
    assert env.client.put(f"{W}/9999/slots/1", json={"device_id": d["id"]}).status_code == 404
    assert env.client.put(f"{W}/{wid}/slots/1", json={"device_id": "x"}).status_code == 422
    assert env.client.put(f"{W}/{wid}/slots/1", json={"device_id": d["id"], "display_options": "no"}).status_code == 422
    r = env.client.post(f"{W}/{wid}/slots/1/move", json={"to_position": 26})
    assert r.status_code == 422 and r.json()["code"] == "BAD_POSITION"


def test_more_than_25_devices_fleet_and_wall_stay_25(env):
    wid = main_wall(env)["id"]
    ds = [mk(env, i) for i in range(1, 31)]
    for i, d in enumerate(ds[:25], 1):
        assert env.client.put(f"{W}/{wid}/slots/{i}", json={"device_id": d["id"]}).status_code == 200
    w = wall(env, wid)
    assert w["assigned"] == 25 and len(w["slot_list"]) == 25
    state = env.client.get(f"{W}/{wid}/state").json()["wall"]
    assert [s["device"]["name"] for s in state["slot_list"]] == [d["room_name"] for d in ds[:25]]
    assert all(s["device"]["screen"]["mode"] == "METADATA_ONLY" for s in state["slot_list"])
    assert len(env.client.get("/api/devices").json()["devices"]) == 30


# --------------------------------------------------------------------------- move / swap ---------- #
def test_move_to_empty_and_swap(env):
    wid = main_wall(env)["id"]
    a, b = mk(env, 1), mk(env, 2)
    env.client.put(f"{W}/{wid}/slots/1", json={"device_id": a["id"]})
    env.client.put(f"{W}/{wid}/slots/2", json={"device_id": b["id"]})
    w = env.client.post(f"{W}/{wid}/slots/1/move", json={"to_position": 12}).json()["wall"]
    assert pos(w, 1)["device_id"] is None and pos(w, 12)["device_id"] == a["id"]
    w = env.client.post(f"{W}/{wid}/slots/12/move", json={"to_position": 2}).json()["wall"]     # occupied -> swap
    assert pos(w, 12)["device_id"] == b["id"] and pos(w, 2)["device_id"] == a["id"] and w["assigned"] == 2
    r = env.client.post(f"{W}/{wid}/slots/5/move", json={"to_position": 6})                     # empty source
    assert r.status_code == 422
    assert env.client.post(f"{W}/{wid}/slots/2/move", json={"to_position": 2}).status_code == 200
    moved = [e for e in env.db.fleet.list_audit() if e["action"] == "screenwall_slot_moved"]
    assert len(moved) == 2


# --------------------------------------------------------------------------- walls ---------------- #
def test_create_rename_duplicate_delete_and_default_protection(env):
    main = main_wall(env)["id"]
    d = mk(env, 1)
    env.client.put(f"{W}/{main}/slots/4", json={"device_id": d["id"]})
    w2 = env.client.post(W, json={"name": " Bridge   Wall "}).json()["wall"]
    assert w2["name"] == "Bridge Wall" and len(w2["slot_list"]) == 1 and w2["auto"] and w2["assigned"] == 0 and not w2["is_default"]      # 0.27.12: a new wall starts with one screen and grows
    assert env.client.post(W, json={"name": "bridge wall"}).status_code == 409
    assert env.client.post(W, json={"name": "  "}).status_code == 422
    assert env.client.post(W, json={"name": "x" * 41}).status_code == 422
    r = env.client.patch(f"{W}/{w2['id']}", json={"name": "Salon"}).json()["wall"]
    assert r["name"] == "Salon"
    assert env.client.patch(f"{W}/{w2['id']}", json={"name": "main wall"}).status_code == 409
    dup = env.client.post(f"{W}/{main}/duplicate", json={}).json()["wall"]
    assert dup["name"] == "Main Wall Copy" and pos(dup, 4)["device_id"] == d["id"] and not dup["is_default"]
    assert env.client.post(f"{W}/{main}/duplicate", json={}).json()["wall"]["name"] == "Main Wall Copy 2"
    assert env.client.post(f"{W}/{main}/duplicate", json={"name": "Salon"}).status_code == 409
    # default wall: needs confirmation, then another one becomes default
    r = env.client.delete(f"{W}/{main}")
    assert r.status_code == 409 and r.json()["code"] == "CONFIRM_DEFAULT" and r.json()["needs_confirm"]
    assert env.client.delete(f"{W}/{main}?confirm=true").status_code == 200
    walls = env.client.get(W).json()["walls"]
    assert sum(w["is_default"] for w in walls) == 1 and walls[0]["is_default"]
    assert env.client.get(f"{W}/{main}").status_code == 404
    # the devices were never touched
    assert env.db.get_device(d["id"]) is not None
    events = {e["action"] for e in env.db.fleet.list_audit()}
    assert {"screenwall_created", "screenwall_renamed", "screenwall_deleted"} <= events


def test_last_wall_cannot_be_deleted(env):
    only = main_wall(env)["id"]
    r = env.client.delete(f"{W}/{only}?confirm=true")
    assert r.status_code == 409 and r.json()["code"] == "LAST_WALL"
    assert len(env.client.get(W).json()["walls"]) == 1


def test_viewing_a_wall_writes_no_activity(env):
    wid = main_wall(env)["id"]
    n = len(env.db.fleet.list_audit())
    for _ in range(3):
        env.client.get(f"{W}/{wid}/state"); env.client.post(f"{W}/{wid}/view", json={"visible": True})
        env.client.post(f"{W}/{wid}/view", json={"visible": False})
    assert len(env.db.fleet.list_audit()) == n


# --------------------------------------------------------------------------- devices ---------------- #
def test_deleted_device_leaves_a_removed_placeholder_and_replacement_slot(env):
    wid = main_wall(env)["id"]
    a, b = mk(env, 1, "Owner Salon"), mk(env, 2, "Cabin 2")
    env.client.put(f"{W}/{wid}/slots/5", json={"device_id": a["id"]})
    assert env.client.delete(f"/api/devices/{a['id']}").status_code == 200
    s = env.client.get(f"{W}/{wid}/state").json()["wall"]["slot_list"][4]
    assert s["removed"] and s["device"] is None and s["removed_name"] == "Owner Salon" and s["position"] == 5
    assert env.client.get(f"{W}/{wid}").status_code == 200                        # wall intact, 25 slots
    # SELECT REPLACEMENT = assign into the same slot
    w = env.client.put(f"{W}/{wid}/slots/5", json={"device_id": b["id"]}).json()["wall"]
    s = pos(w, 5)
    assert s["device_id"] == b["id"] and s["removed_name"] is None
    # a removed placeholder can be moved like any tile, and cleared
    env.client.delete(f"/api/devices/{b['id']}")
    env.client.post(f"{W}/{wid}/slots/5/move", json={"to_position": 6})
    assert pos(wall(env, wid), 6)["removed_name"] == "Cabin 2" and pos(wall(env, wid), 5)["removed_name"] is None
    env.client.delete(f"{W}/{wid}/slots/6")
    assert pos(wall(env, wid), 6)["removed_name"] is None


def test_device_replacement_transfers_wall_assignment(env):
    from test_ops0100 import mk as mk2
    wid = main_wall(env)["id"]
    old = mk2(env, name="Cabin 7", ip="10.0.0.7", identifier="OLD-1")
    new = mk2(env, name="Apple TV 192", ip="10.0.0.99", identifier="NEW-1", paired=False)
    env.client.put(f"{W}/{wid}/slots/11", json={"device_id": old["id"]})
    other = env.client.post(W, json={"name": "Second"}).json()["wall"]["id"]
    env.client.put(f"{W}/{other}/slots/2", json={"device_id": old["id"]})
    r = env.client.post("/api/replace", json={"old_id": old["id"], "new_id": new["id"], "confirm": True})
    assert r.status_code == 200, r.text
    assert pos(wall(env, wid), 11)["device_id"] == new["id"]
    assert pos(wall(env, other), 2)["device_id"] == new["id"]
    assert env.db.walls.device_slots(old["id"]) == []
    # a retired / replaced device cannot be put on a wall
    assert env.client.put(f"{W}/{wid}/slots/1", json={"device_id": old["id"]}).status_code == 422


def test_backup_and_restore_bring_walls_back(env):
    wid = main_wall(env)["id"]
    d = mk(env, 1)
    extra = env.client.post(W, json={"name": "Bridge"}).json()["wall"]["id"]
    env.client.put(f"{W}/{wid}/slots/13", json={"device_id": d["id"]})
    env.client.put(f"{W}/{extra}/slots/25", json={"device_id": d["id"]})
    pkg = Path(env.client.post("/api/backups", json={}).json()["path"])
    with zipfile.ZipFile(pkg) as z:
        assert "database/fleet.db" in z.namelist()
    env.client.delete(f"{W}/{wid}/slots/13"); env.client.delete(f"{W}/{extra}")
    r = env.client.post("/api/backups/restore", json={"data_base64": base64.b64encode(pkg.read_bytes()).decode(), "confirm": True})
    assert r.status_code == 200, r.text
    walls = env.db.walls.list_walls()
    assert {w["name"] for w in walls} == {"Main Wall", "Bridge"}
    assert env.db.walls.get_wall(wid)["slot_list"][12]["device_id"] == d["id"]
    assert env.db.walls.get_wall(extra)["slot_list"][24]["device_id"] == d["id"]


# --------------------------------------------------------------------------- roles / capability ----- #
def test_role_foundation(env, monkeypatch):
    assert roles.allowed("OPERATOR", "screenwall.view") and roles.allowed("OPERATOR", "screenwall.control")
    assert not roles.allowed("OPERATOR", "screenwall.edit") and roles.allowed("ENGINEER", "screenwall.edit")
    assert not roles.allowed("ENGINEER", "screenwall.manage") and roles.allowed("ADMINISTRATOR", "screenwall.manage")
    wid = main_wall(env)["id"]
    d = mk(env, 1)
    monkeypatch.setattr(roles, "ENFORCED", True)
    monkeypatch.setattr(roles, "CURRENT_ROLE", "OPERATOR")
    assert env.client.get(f"{W}/{wid}/state").status_code == 200
    assert env.client.put(f"{W}/{wid}/slots/1", json={"device_id": d["id"]}).status_code == 403
    assert env.client.post(W, json={"name": "Nope"}).status_code == 403
    monkeypatch.setattr(roles, "CURRENT_ROLE", "ENGINEER")
    assert env.client.put(f"{W}/{wid}/slots/1", json={"device_id": d["id"]}).status_code == 200
    assert env.client.delete(f"{W}/{wid}").status_code == 403
    monkeypatch.setattr(roles, "ENFORCED", False)                                  # documented, not enforced by default
    assert env.client.post(W, json={"name": "Fine"}).status_code == 200


def test_screen_capabilities_are_honest(env):
    a = mk(env, 1)
    caps = env.client.get(f"{W}/capabilities").json()
    c = caps["devices"][str(a["id"])]
    assert c["mode"] == "METADATA_ONLY" and not c["has_picture"] and not c["live_stream"] and not c["snapshot"]
    assert "NOT PROVEN" in c["reason"] and c["protected_content_blocked"] is True
    assert caps["streams"]["running"] == []
    assert env.client.get(f"{W}/capabilities?device_id=999").status_code == 404
    # the tile payload never carries network identifiers
    wid = main_wall(env)["id"]
    env.client.put(f"{W}/{wid}/slots/1", json={"device_id": a["id"]})
    tile = env.client.get(f"{W}/{wid}/state").json()["wall"]["slot_list"][0]["device"]
    assert not ({"ip", "mac", "serial", "identifier", "protocols", "provider_data"} & set(tile))
    assert tile["status"] in ("ONLINE", "OFFLINE", "CONNECTING", "WARNING", "UNKNOWN") and tile["platform"] == "Apple TV"


# --------------------------------------------------------------------------- stream lifecycle ------- #
class _Live(ss.BaseScreenSource):
    name = "fake_live"
    stops = 0

    def get_capabilities(self):
        return ss.ScreenCapabilities(mode=ss.SourceMode.LIVE_STREAM, live_stream=True, source=self.name)

    def stop(self):
        super().stop(); type(self).stops += 1


def test_stream_lifecycle_start_on_open_stop_on_leave_and_quality():
    mgr = ss.ScreenStreamManager()
    devs = [{"id": i, "provider": "APPLE_TV"} for i in range(1, 6)]
    # metadata-only sources: nothing is ever started
    assert all(not r["running"] for r in mgr.open_wall(1, devs)) and mgr.active() == []
    mgr.close_wall(1)
    ss.register_source("APPLE_TV", _Live)
    try:
        assert mgr.active() == []                                  # a wall existing starts nothing
        mgr.open_wall(1, devs)
        assert mgr.active() == [1, 2, 3, 4, 5]
        mgr.open_wall(1, devs[:2])                                 # devices removed from the wall are released
        assert mgr.active() == [1, 2]
        r = mgr.acquire("expanded:1", devs[0], ss.StreamQuality.EXPANDED)
        assert mgr._sources[1]._quality is ss.StreamQuality.EXPANDED and r["running"]
        mgr.release("expanded:1", 1)
        assert mgr._sources[1]._quality is ss.StreamQuality.TILE and mgr.active() == [1, 2]
        mgr.close_wall(1)                                          # leaving the wall releases everything
        assert mgr.active() == [] and mgr.summary()["held"] == {}
    finally:
        ss.unregister_source("APPLE_TV", ss.AppleTVScreenSource)
    assert ss.QUALITY_PROFILES["TILE"]["max_fps"] < ss.QUALITY_PROFILES["EXPANDED"]["max_fps"]


def test_broken_source_never_breaks_the_wall():
    class Boom(ss.BaseScreenSource):
        def get_capabilities(self):
            raise RuntimeError("x")
    ss.register_source("APPLE_TV", Boom)
    try:
        assert ss.get_screen_capabilities({"id": 1, "provider": "APPLE_TV"})["mode"] == "UNAVAILABLE"
    finally:
        ss.unregister_source("APPLE_TV", ss.AppleTVScreenSource)
    base = ss.BaseScreenSource({"id": 1})
    assert base.get_snapshot() is None and base.get_stream_info() is None and base.start() is False
    assert base.get_state()["mode"] == "UNAVAILABLE"
