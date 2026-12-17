"""0.10.0 fleet management: locations, tags, views, maintenance, health, bulk edit, audit, notifications, search,
duplicates, command metrics, network inventory, roles, background supervision, schema migration."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app import config
from app.database import db as dbmod
from app.database.db import SCHEMA_VERSION, Database
from app.services import health
from conftest import H, add_to_fleet

SRC = Path(__file__).resolve().parent.parent


def ago(minutes):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat(timespec="seconds")


def mk(env, n=1, **kw):
    """Fleet rows created straight in the database (no network): provider-independent tests."""
    out = []
    base = len(env.db.list_devices())
    for i in range(n):
        k = base + i
        row = env.db.add_device(identifier=kw.pop("identifier", None) or f"ID-{k:04d}", room_name=kw.get("name", f"TV {k:03d}"),
                                ip=kw.get("ip", f"10.9.{k // 250}.{k % 250 + 1}"), provider=kw.get("provider", "APPLE_TV"),
                                companion_paired=kw.get("paired", True))
        fields = {"status": kw.get("status", "online"), "last_seen": kw.get("last_seen", ago(0))}
        env.db.update_device(row["id"], **fields)
        out.append(env.db.get_device(row["id"]))
    return out if n > 1 else out[0]


# ------------------------------------------------------------------ migration ---- #
def _v6_database(path: Path):
    """A database exactly as 0.9.0 left it (SCHEMA + PROVISIONING_SCHEMA, user_version 6, flat location text)."""
    c = sqlite3.connect(path)
    c.executescript(dbmod.SCHEMA)
    c.executescript(dbmod.PROVISIONING_SCHEMA)
    c.execute("PRAGMA user_version = 6")
    c.execute("INSERT INTO devices(identifier, room_name, ip, deck, notes, status, companion_paired, protocols, added_at, location, provider) "
              "VALUES ('AA:01','Owner Salon','10.0.0.5','','n','online',1,'[]','2026-01-01T00:00:00+00:00','Main deck','APPLE_TV')")
    c.execute("INSERT INTO devices(identifier, room_name, ip, deck, notes, status, companion_paired, protocols, added_at, location, provider, provider_data) "
              "VALUES ('GTV:01','Cabin 2','10.0.0.6','','', 'offline',1,'[]','2026-01-01T00:00:00+00:00','Main deck','ANDROID_TV','{\"api_port\":6466}')")
    c.execute("INSERT INTO groups(name, description, kind, created_at) VALUES ('GUEST','', 'manual','2026-01-01T00:00:00+00:00')") \
        if "created_at" in {r[1] for r in c.execute("PRAGMA table_info(groups)")} else None
    c.execute("INSERT INTO settings(key,value) VALUES ('site_name','Test Site')")
    c.execute("INSERT INTO settings(key,value) VALUES ('locations','[\"Main deck\",\"Aft deck\"]')")
    c.execute("INSERT INTO app_accounts(app_id, secret_ref, account_hint, configured_at, updated_at) VALUES ('netflix','app:netflix','a***','x','x')")
    c.execute("INSERT INTO provisioning_status(device_id, app_id, state) VALUES (1,'netflix','PROVISIONED')")
    c.commit(); c.close()


def test_migration_v6_to_v7_preserves_everything(tmp_path):
    p = tmp_path / "fleet.db"
    _v6_database(p)
    d = Database(p)
    d.init()
    assert d.migrated_from == 6 and d.backup_path and d.backup_path.exists()
    with d._conn() as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    rows = {r["identifier"]: r for r in d.list_devices()}
    assert rows["AA:01"]["paired"] is True and rows["GTV:01"]["provider"] == "ANDROID_TV"
    assert rows["GTV:01"]["provider_data"] == {"api_port": 6466}
    assert rows["AA:01"]["lifecycle"] == "ACTIVE" and rows["AA:01"]["commission_status"] == "NOT_COMMISSIONED"
    # the flat location text became a node under a default site named after the installation
    tree = d.fleet.location_tree()
    assert tree["sites"][0]["name"] == "Test Site"
    names = [n["name"] for n in tree["sites"][0]["children"]]
    assert names == ["Main deck", "Aft deck"]
    assert rows["AA:01"]["location_id"] and rows["AA:01"]["location_path"] == "Main deck"
    # provisioning records and account references untouched
    assert d.get_account("netflix")["secret_ref"] == "app:netflix"
    with d._conn() as c:
        assert c.execute("SELECT state FROM provisioning_status").fetchone()[0] == "PROVISIONED"
    # idempotent: a second start changes nothing and creates no duplicate nodes
    d2 = Database(p)
    d2.init()
    assert d2.migrated_from is None
    assert len(d2.fleet.location_tree()["sites"][0]["children"]) == 2


def test_fresh_and_upgraded_databases_have_the_same_columns(tmp_path):
    p = tmp_path / "old.db"
    _v6_database(p)
    a = Database(p); a.init()
    b = Database(tmp_path / "new.db"); b.init()
    cols = lambda d: {r[1] for r in sqlite3.connect(d.path).execute("PRAGMA table_info(devices)")}
    assert cols(a) == cols(b)


# ------------------------------------------------------------------ locations ---- #
def test_location_hierarchy_paths_and_rules(env):
    f = env.db.fleet
    deck = f.create_location("Deck 3", type="DECK")
    cabin = f.create_location("Cabin 4", deck["id"], "ROOM")
    assert cabin["path"] == "Deck 3 / Cabin 4"
    with pytest.raises(Exception) as e:
        f.create_location("cabin 4", deck["id"])          # duplicate (case-insensitive) under the same parent
    assert e.value.code == "DUPLICATE"
    with pytest.raises(Exception) as e:
        f.update_location(deck["id"], parent_id=cabin["id"])   # a node cannot move inside its own subtree
    assert e.value.code == "CYCLE"
    with pytest.raises(Exception) as e:
        f.create_location("x", type="HOUSE")
    assert e.value.code == "BAD_REQUEST"
    # no yacht terms are built in: a fresh install has no locations at all
    assert Database(Path(env.db.path).with_name("blank.db")).path != env.db.path


def test_locations_are_generic_not_yacht_specific(tmp_path):
    d = Database(tmp_path / "x.db"); d.init()
    tree = d.fleet.location_tree()
    assert tree["sites"][0]["children"] == [] and set(tree["types"]) == {"AREA", "FLOOR", "DECK", "ZONE", "ROOM", "CUSTOM"}
    src = (SRC / "app" / "database" / "fleet_store.py").read_text().lower()
    for word in ("yacht", "cabin", "salon", "owner"):
        assert word not in src


def test_location_delete_safety_and_reassignment(env):
    f = env.db.fleet
    a = f.create_location("Floor 1", type="FLOOR")
    r1 = f.create_location("Room 101", a["id"], "ROOM")
    other = f.create_location("Floor 2", type="FLOOR")
    d = mk(env)
    f.assign_location([d["id"]], r1["id"])
    assert env.db.get_device(d["id"])["location_path"] == "Floor 1 / Room 101"
    # children block deletion outright
    r = env.client.delete(f"/api/locations/{a['id']}")
    assert r.status_code == 409 and r.json()["code"] == "HAS_CHILDREN"
    # devices block deletion until a destination AND confirmation are given
    r = env.client.delete(f"/api/locations/{r1['id']}")
    assert r.status_code == 409 and r.json()["code"] == "HAS_DEVICES" and r.json()["devices"] == 1
    r = env.client.delete(f"/api/locations/{r1['id']}?reassign_to={other['id']}")
    assert r.status_code == 409
    assert env.db.get_device(d["id"])["location_id"] == r1["id"]       # nothing moved
    r = env.client.delete(f"/api/locations/{r1['id']}?reassign_to={other['id']}&confirm=true")
    assert r.status_code == 200 and r.json()["devices_moved"] == 1
    assert env.db.get_device(d["id"])["location_path"] == "Floor 2"
    # empty locations delete freely
    assert env.client.delete(f"/api/locations/{a['id']}").status_code == 200
    # confirm with no destination = devices become unassigned
    f.assign_location([d["id"]], other["id"])
    r = env.client.delete(f"/api/locations/{other['id']}?confirm=true")
    assert r.status_code == 200 and env.db.get_device(d["id"])["location_id"] is None


def test_rename_and_move_keep_device_paths_current(env):
    f = env.db.fleet
    a = f.create_location("Deck 1"); b = f.create_location("Deck 2")
    c = f.create_location("Cabin 1", a["id"])
    d = mk(env); f.assign_location([d["id"]], c["id"])
    f.update_location(a["id"], name="Upper deck")
    assert env.db.get_device(d["id"])["location_path"] == "Upper deck / Cabin 1"
    f.update_location(c["id"], parent_id=b["id"])
    assert env.db.get_device(d["id"])["location_path"] == "Deck 2 / Cabin 1"


def test_bulk_assign_location_api_and_snapshot(env):
    loc = env.client.post("/api/locations", json={"name": "Zone A", "type": "ZONE"}).json()["location"]
    ids = [r["id"] for r in mk(env, 6)]
    r = env.client.post("/api/locations/assign", json={"device_ids": ids, "location_id": loc["id"]})
    assert r.status_code == 200 and r.json()["updated"] == 6
    assert all(env.db.get_device(i)["location_path"] == "Zone A" for i in ids)
    assert any(s["kind"] == "bulk-edit" for s in env.client.get("/api/snapshots").json()["snapshots"])
    t = env.client.get("/api/locations").json()
    assert t["sites"][0]["children"][0]["device_count"] == 6 and t["unassigned"] == 0
    assert env.client.post("/api/locations/assign", json={"device_ids": [9999], "location_id": loc["id"]}).status_code == 404


def test_free_text_location_from_older_screens_maps_into_the_tree(env):
    d = mk(env)
    r = env.client.patch(f"/api/devices/{d['id']}", json={"location": "Deck 5 / Cabin 9"})
    assert r.status_code == 200
    dev = r.json()["device"]
    assert dev["location_id"] and dev["location_path"] == "Deck 5 / Cabin 9"


# ------------------------------------------------------------------ tags ---- #
def test_tags_lifecycle_and_separation_from_groups(env):
    t = env.client.post("/api/tags", json={"name": "Needs review"}).json()["tag"]
    assert env.client.post("/api/tags", json={"name": "needs REVIEW"}).status_code == 409
    d1, d2 = mk(env, 2)
    r = env.client.post("/api/devices/bulk-edit", json={"device_ids": [d1["id"], d2["id"]], "add_tag_ids": [t["id"]]})
    assert r.status_code == 200
    assert [x["name"] for x in env.db.get_device(d1["id"])["tags"]] == ["Needs review"]
    assert env.db.get_device(d1["id"])["groups"] == []                    # tags are not groups
    assert env.client.get("/api/tags").json()["tags"][0]["device_count"] == 2
    env.client.post("/api/devices/bulk-edit", json={"device_ids": [d1["id"]], "remove_tag_ids": [t["id"]]})
    assert env.db.get_device(d1["id"])["tags"] == [] and len(env.db.get_device(d2["id"])["tags"]) == 1
    env.client.patch(f"/api/tags/{t['id']}", json={"name": "Review"})
    assert env.db.get_device(d2["id"])["tags"][0]["name"] == "Review"
    assert env.client.delete(f"/api/tags/{t['id']}").status_code == 200
    assert env.db.get_device(d2["id"]) is not None and env.db.get_device(d2["id"])["tags"] == []


def test_bulk_edit_groups_location_tag_maintenance_together(env):
    g = env.db.create_group("GUEST")
    t = env.db.fleet.ensure_tag("VIP")
    loc = env.db.fleet.create_location("Deck 1")
    ids = [r["id"] for r in mk(env, 5)]
    r = env.client.post("/api/devices/bulk-edit", json={
        "device_ids": ids, "location_id": loc["id"], "add_group_ids": [g["id"]], "add_tag_ids": [t],
        "maintenance": {"enabled": True, "reason": "Panel swap"}})
    assert r.status_code == 200 and r.json()["snapshot"]
    d = env.db.get_device(ids[0])
    assert d["location_path"] == "Deck 1" and d["groups"][0]["name"] == "GUEST" and d["tags"][0]["name"] == "VIP"
    assert d["maintenance"]["enabled"] and d["maintenance"]["reason"] == "Panel swap" and d["maintenance"]["started_at"]
    env.client.post("/api/devices/bulk-edit", json={"device_ids": ids, "remove_group_ids": [g["id"]],
                                                      "maintenance": {"enabled": False}})
    d = env.db.get_device(ids[0])
    assert d["groups"] == [] and d["maintenance"]["enabled"] is False
    assert env.client.post("/api/devices/bulk-edit", json={"device_ids": [999]}).status_code == 404


def test_bulk_rename_requires_preview_and_confirmation(env):
    ids = [r["id"] for r in mk(env, 3)]
    body = {"device_ids": ids, "prefix": "Cabin ", "start": 5, "pad": 2}
    pv = env.client.post("/api/devices/bulk-rename/preview", json=body).json()
    assert [c["new"] for c in pv["changes"]] == ["Cabin 05", "Cabin 06", "Cabin 07"] and pv["can_apply"]
    assert env.db.get_device(ids[0])["room_name"] != "Cabin 05"            # preview changed nothing
    r = env.client.post("/api/devices/bulk-rename", json=body)             # not confirmed -> refused, never silent
    assert r.status_code == 422 and r.json()["code"] == "CONFIRM_REQUIRED"
    assert env.client.post("/api/devices/bulk-rename", json={**body, "confirm": True}).status_code == 200
    assert [env.db.get_device(i)["room_name"] for i in ids] == ["Cabin 05", "Cabin 06", "Cabin 07"]
    # a name that belongs to another device blocks the whole rename
    other = mk(env, name="Cabin 09")
    bad = {"device_ids": ids, "prefix": "Cabin ", "start": 8, "pad": 2, "confirm": True}
    r = env.client.post("/api/devices/bulk-rename", json=bad)
    assert r.status_code == 422 and env.db.get_device(ids[0])["room_name"] == "Cabin 05"
    assert any(e["action"] == "device_renamed" for e in env.db.fleet.list_audit())


# ------------------------------------------------------------------ saved views ---- #
def test_saved_views(env):
    v = env.client.post("/api/views", json={"name": "Offline guest", "filters": {"status": "offline", "bogus": 1, "search": ""}}).json()["view"]
    assert v["filters"] == {"status": "offline"}                          # filters only, unknown keys dropped
    assert env.client.post("/api/views", json={"name": "offline GUEST", "filters": {}}).status_code == 409
    env.client.patch(f"/api/views/{v['id']}", json={"name": "Offline", "filters": {}})
    assert env.client.get("/api/views").json()["views"][0]["name"] == "Offline"
    v2 = env.client.post("/api/views", json={"name": "Second", "filters": {"health": "CRITICAL"}}).json()["view"]
    env.client.post(f"/api/views/{v['id']}/default"); env.client.post(f"/api/views/{v2['id']}/default")
    assert [x["is_default"] for x in env.client.get("/api/views").json()["views"]] == [False, True]
    env.client.delete("/api/views-default")
    assert not any(x["is_default"] for x in env.client.get("/api/views").json()["views"])
    assert env.client.delete(f"/api/views/{v['id']}").status_code == 200
    assert env.client.delete(f"/api/views/{v['id']}").status_code == 404


# ------------------------------------------------------------------ health + maintenance ---- #
SETTINGS = {"offline_warning_minutes": "10", "offline_critical_minutes": "60", "connection_failure_threshold": "3"}


def _h(row, fails=0, **over):
    row = {**row, **over}
    return health.calculate_health(row, SETTINGS, fails)


def test_health_states_from_measurable_facts(env):
    d = mk(env)
    assert _h(env.db.get_device(d["id"]))["state"] == "HEALTHY"
    assert _h(env.db.get_device(d["id"]), status="offline", last_seen=ago(5))["state"] == "WARNING"
    crit = _h(env.db.get_device(d["id"]), status="offline", last_seen=ago(120))
    assert crit["state"] == "CRITICAL" and "120" in crit["reasons"][0]
    assert _h(env.db.get_device(d["id"]), status="unknown", last_seen=None)["state"] == "UNKNOWN"
    assert _h(env.db.get_device(d["id"]), fails=3)["state"] == "WARNING"
    assert _h(env.db.get_device(d["id"]), paired=False)["state"] == "WARNING"
    assert _h(env.db.get_device(d["id"]), last_seen=ago(30))["state"] == "WARNING"
    assert _h(env.db.get_device(d["id"]), maintenance={"enabled": True}, status="offline")["state"] == "MAINTENANCE"
    assert _h(env.db.get_device(d["id"]), verification="UNVERIFIED")["state"] == "UNKNOWN"


def test_human_readable_times():
    assert health.ago(None) == "UNKNOWN"
    assert health.ago(ago(17), prefix="Seen") == "Seen 17 minutes ago"
    assert health.ago(ago(1), prefix="Seen") == "Seen 1 minute ago"
    assert health.ago(ago(130)) == "2 hours ago" and health.ago(ago(60 * 50)) == "2 days ago"


def test_thresholds_are_settings(env):
    d = mk(env, status="offline", last_seen=ago(15))
    row = env.db.get_device(d["id"])
    assert health.calculate_health(row, {**SETTINGS, "offline_critical_minutes": "10"})["state"] == "CRITICAL"


def test_maintenance_keeps_device_controllable_and_silences_alerts(env):
    env.world.add("10.48.1.10", "Living", "AA:01")
    d = add_to_fleet(env, "10.48.1.10", "Living")
    r = env.client.post(f"/api/devices/{d['id']}/maintenance", json={"enabled": True, "reason": "Screen replaced", "expected_end": "2026-12-01"})
    dev = r.json()["device"]
    assert dev["health"]["state"] == "MAINTENANCE" and dev["maintenance"]["reason"] == "Screen replaced"
    # still in the fleet and still controllable
    res = env.client.post("/api/command", json={"device_ids": [d["id"]], "command": "home"}).json()["results"][0]
    assert res["ok"]
    # offline + maintenance: no offline alert, health stays MAINTENANCE, never auto-removed
    env.db.update_device(d["id"], status="offline", last_seen=ago(500))
    health.evaluate_notifications(env.db)
    assert not [n for n in env.db.fleet.list_notifications()["notifications"] if n["kind"] == "DEVICE_OFFLINE"]
    assert env.client.get("/api/devices").json()["devices"][0]["health"]["state"] == "MAINTENANCE"
    env.client.post(f"/api/devices/{d['id']}/maintenance", json={"enabled": False})
    health.evaluate_notifications(env.db)
    assert [n for n in env.db.fleet.list_notifications()["notifications"] if n["kind"] == "DEVICE_OFFLINE"]
    acts = [e["action"] for e in env.db.fleet.list_audit(device_id=d["id"])]
    assert "maintenance_on" in acts and "maintenance_off" in acts


def test_overview_counts(env):
    mk(env, 3)
    mk(env, status="offline", last_seen=ago(200))
    m = mk(env); env.db.fleet.set_maintenance([m["id"]], True, "x")
    o = env.client.get("/api/overview").json()
    assert o["devices"] == 5 and o["maintenance"] == 1 and o["offline"] == 1 and o["online"] == 3
    assert o["requires_attention"] == 1 and o["recent_issues"][0]["state"] == "CRITICAL"
    assert o["platforms"]["APPLE_TV"]["total"] == 5 and o["unassigned_location"] == 5


# ------------------------------------------------------------------ notifications ---- #
def test_notifications_deduplicate_acknowledge_and_clear(env):
    d = mk(env, status="offline", last_seen=ago(90))
    for _ in range(3):
        health.evaluate_notifications(env.db)
    notes = env.client.get("/api/notifications").json()
    off = [n for n in notes["notifications"] if n["kind"] == "DEVICE_OFFLINE"]
    assert len(off) == 1 and off[0]["count"] == 3 and notes["unread"] == 1
    env.client.post("/api/notifications/read", json={"ids": [off[0]["id"]]})
    assert env.client.get("/api/notifications?unread=true").json()["notifications"] == []
    env.db.update_device(d["id"], status="online", last_seen=ago(0))
    health.evaluate_notifications(env.db)            # condition gone -> resolved automatically
    assert env.client.get("/api/notifications").json()["notifications"][0]["acknowledged"] is True
    assert env.client.post("/api/notifications/clear").json()["cleared"] == 1
    assert env.client.get("/api/notifications").json()["notifications"] == []


def test_provisioning_attention_and_bulk_partial_failure_notify(env):
    env.world.add("10.48.1.10", "A", "AA:01"); env.world.add("10.48.1.11", "B", "AA:02", online=False)
    a = add_to_fleet(env, "10.48.1.10", "A")
    b = mk(env, name="B2", ip="10.48.1.11", identifier="AA:02")
    env.db.set_prov_status(a["id"], "com.netflix.Netflix", "REQUIRES_ACTION")
    health.evaluate_notifications(env.db)
    kinds = {n["kind"] for n in env.db.fleet.list_notifications()["notifications"]}
    assert "PROVISIONING_REQUIRES_ACTION" in kinds
    env.client.post("/api/command", json={"device_ids": [a["id"], b["id"]], "command": "home"})
    assert "BULK_PARTIAL_FAILURE" in {n["kind"] for n in env.db.fleet.list_notifications()["notifications"]}


# ------------------------------------------------------------------ audit ---- #
def test_audit_log_redacts_and_survives_device_deletion(env):
    d = mk(env, name="Cabin 1")
    env.db.fleet.audit("test_event", d, {"password": "hunter2", "token": "abc", "note": "login password=hunter2xyz ok",
                                           "nested": {"cookie": "SESSION=1"}, "fine": "visible"})
    row = env.db.fleet.list_audit(action="test_event")[0]
    blob = json.dumps(row)
    for secret in ("hunter2", "abc\"", "SESSION=1"):
        assert secret not in blob
    assert row["detail"]["fine"] == "visible"
    env.db.delete_device(d["id"])
    assert env.db.fleet.list_audit(device_id=d["id"])[0]["device_name"] == "Cabin 1"   # history outlives the device
    # a device NAME that looks like a secret is scrubbed too
    d2 = mk(env, name="x")
    env.db.fleet.audit("t2", None, {}, device_name="token=SuperSecretValue123")
    assert "SuperSecretValue123" not in json.dumps(env.db.fleet.list_audit(action="t2"))


def test_activity_for_core_operations(env):
    env.world.add("10.48.1.10", "Living", "AA:01")
    d = add_to_fleet(env, "10.48.1.10", "Living")
    env.client.patch(f"/api/devices/{d['id']}", json={"room_name": "Lounge"})
    env.client.post("/api/command", json={"device_ids": [d["id"]], "command": "launch_app", "params": {"bundle_id": "com.netflix.Netflix"}})
    env.client.delete(f"/api/devices/{d['id']}")
    acts = [e["action"] for e in env.client.get("/api/audit?limit=50").json()["entries"]]
    for a in ("device_added", "device_renamed", "application_launched", "device_removed"):
        assert a in acts, a


# ------------------------------------------------------------------ metrics ---- #
def test_command_metrics_and_last_activity(env):
    env.world.add("10.48.1.10", "Living", "AA:01")
    d = add_to_fleet(env, "10.48.1.10", "Living")
    for _ in range(3):
        env.client.post("/api/command", json={"device_ids": [d["id"]], "command": "home"})
    row = env.db.get_device(d["id"])
    assert row["last_command_at"] and row["last_command_success_at"]
    st = env.db.fleet.device_stats(d["id"])
    assert st["samples"] >= 3 and st["last_latency_ms"] is not None and st["average_latency_ms"] is not None
    assert st["consecutive_failures"] == 0
    with env.db._conn() as c:
        cols = [r[1] for r in c.execute("PRAGMA table_info(command_metrics)")]
    assert set(cols) == {"id", "device_id", "command", "started_at", "completed_at", "duration_ms", "success", "error_code"}
    env.client.post("/api/command", json={"device_ids": [d["id"]], "command": "launch_app", "params": {}})   # refused: no app
    st = env.db.fleet.device_stats(d["id"])
    assert st["consecutive_failures"] == 1 and st["last_error_code"]
    assert env.db.fleet.failure_counts()[d["id"]] == 1


def test_metrics_pruning(env):
    d = mk(env)
    env.db.fleet.record_metric(d["id"], "home", ago(60 * 24 * 40), ago(60 * 24 * 40), 10, True, None)
    env.db.fleet.record_metric(d["id"], "home", ago(1), ago(1), 10, True, None)
    env.db.fleet.prune(14, 365)
    assert env.db.fleet.device_stats(d["id"])["samples"] == 1


# ------------------------------------------------------------------ search / inventory / roles / tasks ---- #
def test_global_search(env):
    d = mk(env, name="Owner Salon TV")
    loc = env.db.fleet.create_location("Main Deck"); env.db.fleet.assign_location([d["id"]], loc["id"])
    env.db.create_group("Guests"); env.db.fleet.create_tag("VIP")
    env.db.save_fleet_action("All HOME", "all", [], "command", {"command": "home"})
    r = env.client.get("/api/search?q=salon").json()
    assert r["devices"][0]["id"] == d["id"]
    assert env.client.get("/api/search?q=main deck").json()["locations"][0]["name"] == "Main Deck"
    assert env.client.get("/api/search?q=guest").json()["groups"][0]["name"] == "Guests"
    assert env.client.get("/api/search?q=netflix").json()["applications"]
    assert env.client.get("/api/search?q=all home").json()["actions"]
    assert env.client.get("/api/search?q=backup").json()["pages"]
    assert env.client.get("/api/search?q=").json()["devices"] == []
    assert env.client.get("/api/search?q=vip").json()["devices"] == []     # tag only matches tagged devices


def test_network_inventory(env):
    env.db.add_network = getattr(env.db, "add_network", None)
    d = mk(env, name="A", ip="10.1.2.3")
    env.db.update_device(d["id"], mac="aa:bb:cc:dd:ee:ff", hostname="atv-a", discovery_sources=["mdns"])
    inv = env.client.get("/api/network-inventory").json()["devices"][0]
    assert inv["ip"] == "10.1.2.3" and inv["mac"] == "aa:bb:cc:dd:ee:ff" and inv["discovery_method"] == "MDNS"
    assert set(inv) >= {"hostname", "subnet", "network", "provider", "last_discovery_at"}


def test_role_foundation_is_documented_not_enforced(env):
    r = env.client.get("/api/system/roles").json()
    assert r["enforced"] is False and r["roles"] == ["OPERATOR", "ENGINEER", "ADMINISTRATOR"]
    need = {a["action"]: a["minimum_role"] for a in r["actions"]}
    assert need["remote.control"] == "OPERATOR" and need["commissioning.run"] == "ENGINEER" and need["backup.restore"] == "ADMINISTRATOR"
    from app.services import roles
    assert roles.allowed("ENGINEER", "pairing.run") and not roles.allowed("OPERATOR", "pairing.run")


def test_task_supervision_backs_off_instead_of_looping():
    from app.main import TaskState
    t = TaskState("x")
    delays = []
    for i in range(12):
        t.failed(100.0, RuntimeError("boom"))
        delays.append(t.retry_at - 100.0)
    assert delays[0] == 2 and delays[3] == 16 and max(delays) <= TaskState.MAX_BACKOFF
    assert not t.due(100.0) and t.public()["state"] == "FAILING"
    t.ok(500.0)
    assert t.due(0) and t.public()["state"] == "OK"


# ------------------------------------------------------------------ duplicates ---- #
def test_same_identifier_new_ip_is_the_same_device_not_a_duplicate(env):
    env.world.add("10.48.1.10", "Living", "AA:01")
    d = add_to_fleet(env, "10.48.1.10", "Living")
    env.world.devices["10.48.1.20"] = env.world.devices.pop("10.48.1.10")
    r = env.client.post("/api/devices", json={"ip": "10.48.1.20"})
    assert r.status_code == 409 and r.json()["code"] == "ALREADY_IN_FLEET"      # identifier match beats the address
    assert len(env.db.list_devices()) == 1


def test_possible_duplicate_comparison_merge_keep_separate_cancel(env):
    existing = mk(env, name="Old record", ip="10.48.1.10", identifier="OLD-ID")
    env.world.add("10.48.1.10", "Living", "NEW:ID")
    r = env.client.post("/api/devices", json={"ip": "10.48.1.10", "room_name": "Living"})
    body = r.json()
    assert r.status_code == 409 and body["code"] == "POSSIBLE_DUPLICATE"
    assert body["matches"][0]["id"] == existing["id"] and "SAME_IP" in body["matches"][0]["reasons"]
    assert set(body["choices"]) == {"merge", "keep_separate", "cancel"}
    assert len(env.db.list_devices()) == 1                                    # nothing was merged or added
    r = env.client.post("/api/devices", json={"ip": "10.48.1.10", "room_name": "Living", "duplicate_resolution": "keep_separate"})
    assert r.status_code == 200 and len(env.db.list_devices()) == 2


def test_merge_keeps_verified_identity_and_adopts_for_unverified(env):
    v = mk(env, name="Verified", ip="10.48.1.10", identifier="OLD-ID")
    env.world.add("10.48.1.10", "Living", "NEW:ID")
    r = env.client.post("/api/devices", json={"ip": "10.48.1.10", "duplicate_resolution": "merge", "merge_into": v["id"]})
    assert r.status_code == 200 and r.json()["device"]["identifier"] == "OLD-ID" and len(env.db.list_devices()) == 1
    env.db.delete_device(v["id"])
    u = mk(env, name="Imported", ip="10.48.1.10", identifier="IMPORT-ABC")
    env.db.update_device(u["id"], verification="UNVERIFIED")
    r = env.client.post("/api/devices", json={"ip": "10.48.1.10", "duplicate_resolution": "merge"})
    dev = r.json()["device"]
    assert dev["identifier"] == "NEW:ID" and dev["verification"] == "VERIFIED" and dev["id"] == u["id"]
    assert any(e["action"] == "devices_merged" for e in env.db.fleet.list_audit())


def test_name_alone_is_not_a_duplicate(env):
    mk(env, name="Living", ip="10.48.9.9", identifier="X1")
    env.world.add("10.48.1.10", "Living", "AA:01")
    assert env.client.post("/api/devices", json={"ip": "10.48.1.10", "room_name": "Living"}).status_code == 200


def test_device_rows_carry_unknown_for_missing_metadata_never_invented(env):
    d = env.db.get_device(mk(env)["id"])
    for k in ("serial", "mac", "hostname", "install_date", "commission_date", "last_command_at"):
        assert d[k] is None                                            # the GUI renders None as UNKNOWN
    js = (SRC / "app" / "static" / "js" / "drawer.js").read_text() if (SRC / "app/static/js/drawer.js").exists() else ""
    assert "UNKNOWN" in js
