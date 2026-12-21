"""0.10.0 operations: commissioning, device replacement, CSV import/export, backup/restore, snapshots, support
bundle, database recovery, demo mode and simulated-fleet scale."""
import base64
import io
import json
import sqlite3
import time
import zipfile
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from app import config
from app.database.db import SCHEMA_VERSION, Database
from app.main import create_app
from app.services import backup as bk
from app.services import commissioning as cm
from conftest import H, add_to_fleet
from test_fleet0100 import SRC, ago, mk
from test_android import add_tv as add_google_tv


def stage(state, msg=""):
    return {"state": state, "message": msg, "at": "x"}


def passed(**over):
    s = {k: stage("PASS") for k in cm.STAGES}
    s.update(over)
    return s


# ------------------------------------------------------------------ commissioning ---- #
def test_overall_rules_state_machine():
    assert cm.overall(passed())["overall"] == "READY"
    assert cm.overall({k: stage("NOT_RUN") for k in cm.STAGES})["overall"] == "NOT_READY"
    # required stage failures block completion
    for req in cm.REQUIRED:
        for bad in ("FAIL", "REQUIRES_ACTION", "NOT_RUN"):
            ov = cm.overall(passed(**{req: stage(bad)}))
            assert ov["overall"] == "NOT_READY" and ov["blockers"][0]["stage"] == req
    # NOT_SUPPORTED is never a failure
    ov = cm.overall(passed(TEXT_INPUT_TEST=stage("NOT_SUPPORTED"), REMOTE_TEST=stage("NOT_SUPPORTED")))
    assert ov["overall"] == "READY" and not ov["blockers"]
    # warnings and optional failures -> READY WITH WARNINGS, still completable
    assert cm.overall(passed(NAME=stage("WARNING")))["overall"] == "READY_WITH_WARNINGS"
    assert cm.overall(passed(TEXT_INPUT_TEST=stage("FAIL")))["overall"] == "READY_WITH_WARNINGS"
    assert cm.overall(passed(CONNECTION_TEST=stage("WARNING")))["overall"] == "READY_WITH_WARNINGS"
    assert set(cm.STAGES) == {"DISCOVER", "SELECT_NEW", "IDENTIFY", "NAME", "ASSIGN_LOCATION", "GROUPS", "TAGS", "PAIR",
                              "CONNECTION_TEST", "REMOTE_TEST", "APP_LAUNCH_TEST", "TEXT_INPUT_TEST",
                              "PROVISIONING_STATUS", "APPLICATION_READINESS", "HEALTH_CHECK"}


def _session(env, ids, name="Deck 3"):
    r = env.client.post("/api/commissioning/sessions", json={"name": name, "device_ids": ids})
    assert r.status_code == 200, r.text
    return r.json()["session"]


def test_commissioning_end_to_end_apple(env):
    env.world.add("10.48.1.10", "Cabin 1", "AA:01")
    d = add_to_fleet(env, "10.48.1.10", "Cabin 1")
    loc = env.db.fleet.create_location("Floor 1"); env.db.fleet.assign_location([d["id"]], loc["id"])
    s = _session(env, [d["id"]])
    assert s["devices"][0]["stages"]["DISCOVER"]["state"] == "PASS" and s["devices"][0]["overall"] == "NOT_READY"
    # completing before the required stages ran is refused
    r = env.client.post(f"/api/commissioning/sessions/{s['id']}/devices/{d['id']}/complete")
    assert r.status_code == 409 and r.json()["code"] == "REQUIRED_STAGES_NOT_PASSED" and r.json()["blockers"]
    assert env.db.get_device(d["id"])["commission_status"] == "NOT_COMMISSIONED"
    res = env.client.post(f"/api/commissioning/sessions/{s['id']}/devices/{d['id']}/run", json={}).json()
    st = res["stages"]
    for k in ("IDENTIFY", "PAIR", "CONNECTION_TEST", "REMOTE_TEST", "APP_LAUNCH_TEST", "HEALTH_CHECK"):
        assert st[k]["state"] == "PASS", (k, st[k])
    assert "not visually confirmed" in st["APP_LAUNCH_TEST"]["message"]          # accepted != seen
    assert res["overall"] in ("READY", "READY_WITH_WARNINGS")
    r = env.client.post(f"/api/commissioning/sessions/{s['id']}/devices/{d['id']}/complete")
    assert r.status_code == 200 and r.json()["commissioned"]
    row = env.db.get_device(d["id"])
    assert row["commission_status"] == "COMMISSIONED" and row["commission_date"]
    assert "commissioning_completed" in [e["action"] for e in env.db.fleet.list_audit(device_id=d["id"])]
    assert env.client.get(f"/api/commissioning/sessions/{s['id']}").json()["session"]["status"] == "COMPLETE"


def test_commissioning_unpaired_device_requires_action_and_cannot_complete(env):
    env.world.add("10.48.1.11", "Cabin 2", "AA:02", paired=False)
    d = add_to_fleet(env, "10.48.1.11", "Cabin 2")
    s = _session(env, [d["id"]])
    res = env.client.post(f"/api/commissioning/sessions/{s['id']}/devices/{d['id']}/run", json={}).json()
    assert res["stages"]["PAIR"]["state"] == "REQUIRES_ACTION" and res["stages"]["CONNECTION_TEST"]["state"] == "REQUIRES_ACTION"
    assert res["overall"] == "NOT_READY"
    assert env.client.post(f"/api/commissioning/sessions/{s['id']}/devices/{d['id']}/complete").status_code == 409


def test_google_tv_text_input_is_not_supported_never_fail(env):
    d = add_google_tv(env)
    s = _session(env, [d["id"]])
    res = env.client.post(f"/api/commissioning/sessions/{s['id']}/devices/{d['id']}/run", json={}).json()
    t = res["stages"]["TEXT_INPUT_TEST"]
    assert t["state"] != "NOT_SUPPORTED"                      # 0.10.6: Google TV text input exists (Remote v2 IME); the operator confirms it on screen
    assert res["stages"]["REMOTE_TEST"]["state"] == "PASS"
    assert res["overall"] in ("READY", "READY_WITH_WARNINGS")


def test_manual_confirmation_needs_a_note_and_only_for_screen_tests(env):
    d = mk(env, name="Cabin 3")
    s = _session(env, [d["id"]])
    url = f"/api/commissioning/sessions/{s['id']}/devices/{d['id']}/confirm"
    assert env.client.post(url, json={"stage": "REMOTE_TEST", "note": ""}).status_code == 422
    assert env.client.post(url, json={"stage": "PAIR", "note": "trust me"}).status_code == 422
    r = env.client.post(url, json={"stage": "APP_LAUNCH_TEST", "note": "Saw Netflix open"}).json()
    assert r["stages"]["APP_LAUNCH_TEST"]["state"] == "PASS" and r["stages"]["APP_LAUNCH_TEST"]["override_note"] == "Saw Netflix open"


def test_commissioning_session_survives_restart(env):
    env.world.add("10.48.1.10", "Cabin 1", "AA:01")
    a = add_to_fleet(env, "10.48.1.10", "Cabin 1")
    b = mk(env, name="Cabin 2")
    s = _session(env, [a["id"], b["id"]])
    env.client.post(f"/api/commissioning/sessions/{s['id']}/devices/{a['id']}/run", json={"stages": ["CONNECTION_TEST"]})
    env.client.put(f"/api/commissioning/sessions/{s['id']}/devices/{a['id']}/notes", json={"notes": "mount is loose"})
    reopened = Database(env.db.path)          # a new process opening the same file
    reopened.init()
    got = reopened.fleet.get_session(s["id"])
    assert len(got["devices"]) == 2
    da = next(x for x in got["devices"] if x["device_id"] == a["id"])
    assert da["stages"]["CONNECTION_TEST"]["state"] == "PASS" and da["notes"] == "mount is loose"
    assert env.client.get("/api/commissioning/sessions").json()["sessions"][0]["device_count"] == 2


def test_run_all_isolates_failures_across_devices(env):
    env.world.add("10.48.1.10", "A", "AA:01"); env.world.add("10.48.1.11", "B", "AA:02", paired=False)
    a = add_to_fleet(env, "10.48.1.10", "A"); b = add_to_fleet(env, "10.48.1.11", "B")
    s = _session(env, [a["id"], b["id"]])
    r = env.client.post(f"/api/commissioning/sessions/{s['id']}/run", json={}).json()
    by = {x["device_id"]: x["overall"] for x in r["results"]}
    assert by[a["id"]] != "NOT_READY" and by[b["id"]] == "NOT_READY"


def test_commissioning_report_branding_and_no_secrets(env):
    env.world.add("10.48.1.10", "Cabin <1>", "AA:01")
    d = add_to_fleet(env, "10.48.1.10", "Cabin <1>")
    env.db.set_setting("site_name", "Test Marina")
    env.db.update_device(d["id"], serial="C02XYZ", mac="aa:bb:cc:00:11:22")
    s = _session(env, [d["id"]])
    env.client.post(f"/api/commissioning/sessions/{s['id']}/devices/{d['id']}/run", json={})
    env.client.post(f"/api/commissioning/sessions/{s['id']}/devices/{d['id']}/complete")
    r = env.client.get(f"/api/commissioning/sessions/{s['id']}/devices/{d['id']}/report")
    html = r.text
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert "© 2026 Lines Dev Ltd. All rights reserved." in html or "&copy; 2026 Lines Dev Ltd. All rights reserved." in html
    assert "data:image/png;base64," in html                            # the actual Lines Dev logo is embedded
    for want in ("Test Marina", "C02XYZ", "aa:bb:cc:00:11:22", "10.48.1.10", "Cabin &lt;1&gt;"):   # escaped, not injected
        assert want in html
    assert "<1>" not in html
    low = html.lower()
    for bad in ("password", "private key", "dpapi", "activation token", "secret"):
        assert bad not in low
    assert "script-src" not in r.headers["content-security-policy"] and "default-src 'none'" in r.headers["content-security-policy"]
    assert "UNKNOWN" in html                                          # hostname/install date unknown -> never invented


# ------------------------------------------------------------------ replacement ---- #
def _group_loc_tag(env, d):
    g = env.db.create_group("GUEST"); env.db.add_to_group(g["id"], [d["id"]])
    loc = env.db.fleet.create_location("Floor 2"); env.db.fleet.assign_location([d["id"]], loc["id"])
    t = env.db.fleet.ensure_tag("VIP"); env.db.fleet.tag_devices([t], [d["id"]])
    env.db.update_device(d["id"], notes="Behind the bed", mac="AA:AA:AA:AA:AA:01", serial="OLDSERIAL")
    env.db.set_prov_status(d["id"], "com.netflix.Netflix", "PROVISIONED")
    return g, loc, t


def test_replace_device_transfer_and_history(env):
    old = mk(env, name="Cabin 7", ip="10.0.0.7", identifier="OLD-1")
    g, loc, t = _group_loc_tag(env, old)
    aid = env.db.save_fleet_action("Cabin 7 HOME", "devices", [old["id"]], "command", {"command": "home"})
    env.db.fleet.audit("device_changed", env.db.get_device(old["id"]), {"x": 1})
    new = mk(env, name="Apple TV 192", ip="10.0.0.99", identifier="NEW-1", paired=False)
    pv = env.client.post("/api/replace/preview", json={"old_id": old["id"], "new_id": new["id"]}).json()
    assert pv["can_apply"] and pv["transfer"]["groups"] == ["GUEST"] and pv["transfer"]["tags"] == ["VIP"]
    assert pv["transfer"]["location"] == "Floor 2" and pv["transfer"]["applications"] == ["com.netflix.Netflix"]
    assert "Pairing credentials and certificates" in pv["not_transferred"] and pv["after"]["provisioning"] == "RE-PROVISION REQUIRED"
    assert env.db.get_device(new["id"])["room_name"] == "Apple TV 192"                    # preview changed nothing
    r = env.client.post("/api/replace", json={"old_id": old["id"], "new_id": new["id"]})
    assert r.status_code == 422 and r.json()["code"] == "CONFIRM_REQUIRED"
    r = env.client.post("/api/replace", json={"old_id": old["id"], "new_id": new["id"], "confirm": True})
    assert r.status_code == 200 and r.json()["snapshot"]
    o, n = env.db.get_device(old["id"]), env.db.get_device(new["id"])
    # organisation moved to the new device
    assert n["room_name"] == "Cabin 7" and n["location_path"] == "Floor 2" and n["notes"] == "Behind the bed"
    assert [x["name"] for x in n["groups"]] == ["GUEST"] and [x["name"] for x in n["tags"]] == ["VIP"]
    assert env.db.get_fleet_action(aid)["target_ids"] == [new["id"]]
    # identity and credentials did NOT move
    assert n["identifier"] == "NEW-1" and n["ip"] == "10.0.0.99" and n["mac"] is None and n["serial"] is None
    assert n["paired"] is False and n["commission_status"] == "NOT_COMMISSIONED"
    with env.db._conn() as c:
        st = c.execute("SELECT state FROM provisioning_status WHERE device_id=? AND app_id='com.netflix.Netflix'", (new["id"],)).fetchone()
    assert st["state"] == "RE_PROVISION_REQUIRED"                               # never a carried-over PROVISIONED
    # old device kept, marked, and linked both ways; its history stays with it
    assert o["lifecycle"] == "REPLACED" and o["replaced_by_device_id"] == new["id"] and o["replacement_date"]
    assert o["room_name"] == "Cabin 7 (replaced)" and o["mac"] == "AA:AA:AA:AA:AA:01" and o["identifier"] == "OLD-1"
    assert n["replacement_of_device_id"] == old["id"]
    assert any(e["action"] == "device_changed" for e in env.db.fleet.list_audit(device_id=old["id"]))
    assert any(e["action"] == "device_replaced" for e in env.db.fleet.list_audit(device_id=new["id"]))
    # default view hides replaced devices; the toggle shows them
    assert [d["id"] for d in env.client.get("/api/devices").json()["devices"]] == [new["id"]]
    both = env.client.get("/api/devices?include_retired=true").json()
    assert len(both["devices"]) == 2 and both["retired"] == 1
    assert env.client.get("/api/overview").json()["devices"] == 1
    # cannot replace again
    again = mk(env, name="Third", identifier="T3")
    assert not env.client.post("/api/replace/preview", json={"old_id": old["id"], "new_id": again["id"]}).json()["can_apply"]


def test_replacement_is_one_transaction(env):
    old = mk(env, name="Cabin 7", identifier="OLD-1"); _group_loc_tag(env, old)
    new = mk(env, name="Apple TV 192", identifier="NEW-1")
    with env.db._conn() as c:      # make the LAST step of the transaction blow up
        c.execute("CREATE TRIGGER boom BEFORE INSERT ON provisioning_status BEGIN SELECT RAISE(ABORT, 'boom'); END")
    with pytest.raises(sqlite3.IntegrityError):
        env.client.post("/api/replace", json={"old_id": old["id"], "new_id": new["id"], "confirm": True})
    o, n = env.db.get_device(old["id"]), env.db.get_device(new["id"])
    assert o["lifecycle"] == "ACTIVE" and o["room_name"] == "Cabin 7" and o["replaced_by_device_id"] is None
    assert n["room_name"] == "Apple TV 192" and n["groups"] == [] and n["replacement_of_device_id"] is None


def test_replace_across_platforms_is_flagged(env):
    old = mk(env, name="Cabin 7", identifier="OLD-1")
    new = mk(env, name="G", identifier="NEW-1", provider="ANDROID_TV")
    assert env.client.post("/api/replace/preview", json={"old_id": old["id"], "new_id": new["id"]}).json()["cross_platform"] is True


# ------------------------------------------------------------------ CSV ---- #
CSV = """name,ip,provider,location,groups,tags,notes
Cabin 1,10.5.0.1,Apple TV,Floor 1 / Room 1,GUEST;CREW,VIP,first
Cabin 2,10.5.0.2,google tv,Floor 1 / Room 2,GUEST,,
Bad ip,10.5.0.999,APPLE_TV,,,,
Bad provider,10.5.0.3,roku,,,,
Dupe in file,10.5.0.1,APPLE_TV,,,,
Existing,10.9.0.1,APPLE_TV,,,,
"""


def test_csv_import_preview_validation_and_duplicates(env):
    mk(env, name="Taken", ip="10.9.0.1")
    r = env.client.post("/api/import/preview", json={"csv": CSV}).json()
    st = {x["name"]: x for x in r["rows"]}
    assert st["Cabin 1"]["status"] == "OK" and st["Cabin 2"]["provider"] == "ANDROID_TV"
    assert st["Bad ip"]["status"] == "ERROR" and "IPv4" in st["Bad ip"]["problems"][0]
    assert st["Bad provider"]["status"] == "ERROR"
    assert st["Dupe in file"]["status"] == "DUPLICATE" and "line 2" in st["Dupe in file"]["problems"][0]
    assert st["Existing"]["status"] == "DUPLICATE" and "Taken" in st["Existing"]["problems"][0]
    assert r["summary"] == {"OK": 2, "DUPLICATE": 2, "ERROR": 2, "total": 6} and r["never_pairs"]
    assert len(env.db.list_devices()) == 1                                     # preview wrote nothing
    assert env.client.post("/api/import/preview", json={"csv": "name,notes\nx,y"}).status_code == 422
    assert env.client.post("/api/import/preview", json={"csv": "ip\n" + "10.0.0.1\n" * 10 + "x" * 2_100_000}).status_code in (422,)


def test_csv_import_commit_never_pairs_and_marks_unverified(env):
    r = env.client.post("/api/import/commit", json={"csv": CSV}).json()
    assert r["created"] == 3          # "Existing" is only a duplicate when Taken is already in the fleet
    devs = {d["room_name"]: d for d in env.db.list_devices()}
    c1 = devs["Cabin 1"]
    assert c1["paired"] is False and c1["verification"] == "UNVERIFIED" and c1["identifier"].startswith("IMPORT-")
    assert c1["location_path"] == "Floor 1 / Room 1" and sorted(g["name"] for g in c1["groups"]) == ["CREW", "GUEST"]
    assert [t["name"] for t in c1["tags"]] == ["VIP"] and c1["notes"] == "first"
    assert devs["Cabin 2"]["provider"] == "ANDROID_TV"
    # nothing was probed, connected or paired
    assert not env.world.actions and not getattr(env.aw, "actions", [])
    assert env.client.get("/api/devices").json()["devices"][0]["health"]["state"] == "UNKNOWN"
    # importing again: everything is now a duplicate
    assert env.client.post("/api/import/commit", json={"csv": CSV}).json()["created"] == 0


def test_imported_device_adopts_real_identity_when_discovered_never_pairs(env):
    env.client.post("/api/import/commit", json={"csv": "name,ip,provider\nCabin 9,10.48.1.10,APPLE_TV"})
    env.world.add("10.48.1.10", "Living", "AA:01", paired=False)
    from app.services.fleet import refresh_status
    import asyncio
    asyncio.get_event_loop_policy().new_event_loop().run_until_complete(refresh_status(env.manager, env.db))
    d = env.db.list_devices()[0]
    assert d["identifier"] == "AA:01" and d["verification"] == "VERIFIED" and d["room_name"] == "Cabin 9"
    assert d["paired"] is False                                              # discovery never pairs


def test_csv_export_safe_fields_only_and_formula_guard(env):
    d = mk(env, name="=HYPERLINK(\"x\")", ip="10.5.5.5")
    env.db.update_device(d["id"], serial="S1", mac="aa:bb", provider_data={"api_port": 1, "secret": "TOPSECRET"},
                         services={"credentials": "CRED123"})
    r = env.client.get("/api/export/devices.csv")
    assert r.headers["content-type"].startswith("text/csv") and "attachment" in r.headers["content-disposition"]
    lines = r.text.strip().splitlines()
    assert lines[0] == "name,provider,model,serial,mac,ip,location,groups,tags,os_version,last_seen,health,commission_status"
    assert "'=HYPERLINK" in lines[1] and "S1" in lines[1]
    for bad in ("TOPSECRET", "CRED123", "provider_data", "identifier"):
        assert bad not in r.text


# ------------------------------------------------------------------ snapshots ---- #
def test_snapshots_create_list_restore_retention(env):
    a = mk(env, name="Before")
    s1 = env.client.post("/api/snapshots", json={"note": "first"}).json()["snapshot"]
    env.db.update_device(a["id"], room_name="After")
    mk(env, name="Extra")
    r = env.client.post("/api/snapshots/restore", json={"name": s1["name"]})
    assert r.status_code == 422                                                # needs confirm
    r = env.client.post("/api/snapshots/restore", json={"name": s1["name"], "confirm": True})
    assert r.status_code == 200 and r.json()["restored"] and r.json()["safety_snapshot"]
    assert [d["room_name"] for d in env.db.list_devices()] == ["Before"]
    assert any(s["kind"] == "pre-restore" for s in env.client.get("/api/snapshots").json()["snapshots"])
    assert any(e["action"] == "restore_performed" for e in env.db.fleet.list_audit())
    assert env.client.post("/api/snapshots/restore", json={"name": "../etc/passwd", "confirm": True}).status_code == 404
    env.db.set_setting("snapshot_retention", "3")
    for _ in range(6):
        env.app.state.snapshots.create("manual")
    assert len(env.client.get("/api/snapshots").json()["snapshots"]) <= 4          # newest 3 (+ the protected pre-restore)


# ------------------------------------------------------------------ backup / restore ---- #
def test_backup_package_manifest_and_portability(env):
    mk(env, name="Cabin 1")
    Path(config.DATA_DIR / "pyatv_storage.json").write_text('{"credentials":"PAIRSECRET"}')
    (config.DATA_DIR / "secrets.dpapi.json").write_text('{"app:netflix":"DPAPIBLOB"}')
    b = env.client.post("/api/backups", json={}).json()
    assert b["name"].endswith(".linesdevbackup") and b["manifest"]["includes_credentials"] is False
    z = zipfile.ZipFile(b["path"])
    m = json.loads(z.read("manifest.json"))
    for k in ("product", "app_version", "schema_version", "backup_format_version", "created_at", "machine_id", "files"):
        assert k in m
    assert {f["path"] for f in m["files"]} == {"database/fleet.db"}              # credentials OFF by default
    assert b"PAIRSECRET" not in b"".join(z.read(n) for n in z.namelist()) and b"DPAPIBLOB" not in b"".join(z.read(n) for n in z.namelist())
    b2 = env.client.post("/api/backups", json={"include_credentials": True}).json()
    m2 = json.loads(zipfile.ZipFile(b2["path"]).read("manifest.json"))
    cats = {f["path"]: f for f in m2["files"]}
    assert cats["credentials/pyatv_storage.json"]["portable"] and cats["credentials/pyatv_storage.json"]["sensitive"]
    assert cats["machine/secrets.dpapi.json"]["portable"] is False and cats["machine/secrets.dpapi.json"]["category"] == "dpapi_secrets"
    assert "NOT portable" in json.dumps(m2) or "re-enter" in json.dumps(m2)
    for f in m2["files"]:
        assert len(f["sha256"]) == 64
    assert any(e["action"] == "backup_created" for e in env.db.fleet.list_audit())
    assert "BACKUP_COMPLETED" in {n["kind"] for n in env.db.fleet.list_notifications()["notifications"]}


def _rewrite(src, dst, mutate):
    zin = zipfile.ZipFile(src)
    files = {n: zin.read(n) for n in zin.namelist()}
    mutate(files)
    with zipfile.ZipFile(dst, "w") as z:
        for n, d in files.items():
            z.writestr(n, d)


def test_backup_validation_rejects_bad_packages(env, tmp_path):
    mk(env)
    src = Path(env.client.post("/api/backups", json={}).json()["path"])
    ins = lambda p: bk.inspect_package(p)
    assert ins(src)["manifest"]["schema_version"] == SCHEMA_VERSION
    bad = tmp_path / "bad.zip"; bad.write_bytes(b"not a zip")
    with pytest.raises(bk.BackupError) as e: ins(bad)
    assert e.value.code == "NOT_A_BACKUP"

    def tamper(files): files["database/fleet.db"] += b"x"
    p = tmp_path / "t.linesdevbackup"; _rewrite(src, p, tamper)
    with pytest.raises(bk.BackupError) as e: ins(p)
    assert e.value.code == "CHECKSUM_MISMATCH"

    def newer(files):
        m = json.loads(files["manifest.json"]); m["schema_version"] = 99; files["manifest.json"] = json.dumps(m).encode()
    p = tmp_path / "n.linesdevbackup"; _rewrite(src, p, newer)
    with pytest.raises(bk.BackupError) as e: ins(p)
    assert e.value.code == "SCHEMA_TOO_NEW"

    def traversal(files):
        m = json.loads(files["manifest.json"]); m["files"].append({"path": "database/../../evil", "sha256": "0" * 64, "size": 1, "category": "x", "portable": True})
        files["manifest.json"] = json.dumps(m).encode()
    p = tmp_path / "p.linesdevbackup"; _rewrite(src, p, traversal)
    with pytest.raises(bk.BackupError) as e: ins(p)
    assert e.value.code == "UNSAFE_PATH"

    def nomanifest(files): files.pop("manifest.json")
    p = tmp_path / "m.linesdevbackup"; _rewrite(src, p, nomanifest)
    with pytest.raises(bk.BackupError) as e: ins(p)
    assert e.value.code == "NO_MANIFEST"
    r = env.client.post("/api/backups/inspect", json={"data_base64": base64.b64encode(b"junk").decode()})
    assert r.status_code == 422 and r.json()["code"] == "NOT_A_BACKUP"


def test_backup_restore_round_trip_with_safety_snapshot(env):
    a = mk(env, name="Keep me"); loc = env.db.fleet.create_location("Floor 1"); env.db.fleet.assign_location([a["id"]], loc["id"])
    env.db.fleet.ensure_tag("VIP")
    name = env.client.post("/api/backups", json={}).json()["name"]
    env.db.delete_device(a["id"]); mk(env, name="Newer device")
    r = env.client.post("/api/backups/restore", json={"name": name})
    assert r.status_code == 422 and r.json()["code"] == "CONFIRM_REQUIRED"
    r = env.client.post("/api/backups/restore", json={"name": name, "confirm": True})
    assert r.status_code == 200, r.text
    assert r.json()["restored"] and r.json()["safety_snapshot"]
    devs = env.db.list_devices()
    assert [d["room_name"] for d in devs] == ["Keep me"] and devs[0]["location_path"] == "Floor 1"
    assert env.db.fleet.list_tags()[0]["name"] == "VIP"
    assert env.client.get("/api/devices").status_code == 200                          # reloads cleanly, no restart needed
    assert env.db.check_health()["ok"]
    # an uploaded package works the same way
    raw = Path(bk.backup_path(env.db, name)).read_bytes()
    env.db.delete_device(devs[0]["id"])
    r = env.client.post("/api/backups/restore", json={"data_base64": base64.b64encode(raw).decode(), "confirm": True})
    assert r.status_code == 200 and len(env.db.list_devices()) == 1


def test_restore_of_an_older_schema_migrates_and_keeps_data(env, tmp_path):
    from test_fleet0100 import _v6_database
    old = tmp_path / "v6.db"; _v6_database(old)
    # build a package around the v6 database
    import hashlib
    raw = old.read_bytes()
    m = {"product": config.PRODUCT_NAME, "vendor": "Lines Dev Ltd", "app_version": "0.9.0", "schema_version": 6,
         "backup_format_version": 1, "created_at": "x", "machine_id": "m",
         "files": [{"path": "database/fleet.db", "sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw), "category": "database", "portable": True}]}
    pkg = tmp_path / "old.linesdevbackup"
    with zipfile.ZipFile(pkg, "w") as z:
        z.writestr("manifest.json", json.dumps(m)); z.writestr("database/fleet.db", raw)
    info = bk.inspect_package(pkg)
    assert any("UPGRADED" in w for w in info["warnings"])
    r = env.client.post("/api/backups/restore", json={"data_base64": base64.b64encode(pkg.read_bytes()).decode(), "confirm": True})
    assert r.status_code == 200, r.text
    names = {d["room_name"] for d in env.db.list_devices()}
    assert names == {"Owner Salon", "Cabin 2"}
    with env.db._conn() as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION


def test_failed_restore_rolls_back_and_leaves_live_data_untouched(env, tmp_path):
    keep = mk(env, name="Live device")
    good = Path(env.client.post("/api/backups", json={}).json()["path"])
    # a package whose database is garbage but whose checksums are right
    import hashlib
    garbage = b"SQLite format 3\x00" + b"\xff" * 500
    m = json.loads(zipfile.ZipFile(good).read("manifest.json"))
    m["files"] = [{"path": "database/fleet.db", "sha256": hashlib.sha256(garbage).hexdigest(), "size": len(garbage), "category": "database", "portable": True}]
    pkg = tmp_path / "g.linesdevbackup"
    with zipfile.ZipFile(pkg, "w") as z:
        z.writestr("manifest.json", json.dumps(m)); z.writestr("database/fleet.db", garbage)
    r = env.client.post("/api/backups/restore", json={"data_base64": base64.b64encode(pkg.read_bytes()).decode(), "confirm": True})
    assert r.status_code in (422, 500)
    assert [d["room_name"] for d in env.db.list_devices()] == ["Live device"]          # never half-restored
    assert env.db.check_health()["ok"] and not env.app.state.restoring
    assert not list(env.db.path.parent.glob("fleet.db.restore-tmp*"))
    # and a failure AFTER the swap (health check) puts the old file back
    import app.services.backup as b
    orig = b.Database.check_health
    calls = {"n": 0}
    def flaky(self, deep=True):
        calls["n"] += 1
        res = orig(self, deep)
        return {"ok": False, "checks": res["checks"]} if self.path == env.db.path and calls["n"] >= 3 else res
    b.Database.check_health = flaky
    try:
        r = env.client.post("/api/backups/restore", json={"name": good.name, "confirm": True})
    finally:
        b.Database.check_health = orig
    assert r.status_code >= 400
    assert [d["room_name"] for d in env.db.list_devices()] == ["Live device"] and env.db.check_health()["ok"]


def test_writes_are_refused_while_a_restore_runs(env):
    env.app.state.restoring = True
    try:
        r = env.client.post("/api/tags", json={"name": "x"})
        assert r.status_code == 503 and r.json()["code"] == "RESTORE_IN_PROGRESS"
        assert env.client.get("/api/devices").status_code == 200                    # reads stay available
    finally:
        env.app.state.restoring = False


def test_dpapi_secrets_not_restored_on_another_machine(env, tmp_path):
    Path(config.DATA_DIR / "secrets.dpapi.json").write_text('{"app:netflix":"BLOB"}')
    mk(env)
    src = Path(env.client.post("/api/backups", json={"include_credentials": True}).json()["path"])

    def other(files):
        m = json.loads(files["manifest.json"]); m["machine_id"] = "ANOTHER-COMPUTER"; files["manifest.json"] = json.dumps(m).encode()
    p = tmp_path / "o.linesdevbackup"; _rewrite(src, p, other)
    info = bk.inspect_package(p)
    assert info["same_machine"] is False and any("MACHINE-BOUND" in w for w in info["warnings"])
    (config.DATA_DIR / "secrets.dpapi.json").write_text('{"app:netflix":"LOCAL"}')
    r = env.client.post("/api/backups/restore", json={"data_base64": base64.b64encode(p.read_bytes()).decode(),
                                                        "confirm": True, "restore_credentials": True}).json()
    assert any("secrets.dpapi.json" in s for s in r["skipped"])
    assert (config.DATA_DIR / "secrets.dpapi.json").read_text() == '{"app:netflix":"LOCAL"}'      # not overwritten
    # the same package from THIS machine does restore it
    (config.DATA_DIR / "secrets.dpapi.json").write_text('{"app:netflix":"CHANGED"}')
    r = env.client.post("/api/backups/restore", json={"name": src.name, "confirm": True, "restore_credentials": True}).json()
    assert not r["skipped"] and (config.DATA_DIR / "secrets.dpapi.json").read_text() == '{"app:netflix":"BLOB"}'


# ------------------------------------------------------------------ support bundle ---- #
def test_support_bundle_preview_manifest_and_redaction(env):
    d = mk(env, name="Cabin 1", ip="10.5.5.5")
    env.db.update_device(d["id"], serial="S1", provider_data={"token": "PROVTOKEN"}, services={"credentials": "SVCSECRET"})
    env.db.set_setting("site_name", "Marina token=SuperSecretSiteToken12345")
    import logging
    logging.getLogger("atvfc.test").warning("login failed password=hunter2hunter2 for x")
    for p in config.LOG_DIR.glob("*.log"):
        p.write_text(p.read_text() + "\nraw line Authorization: Bearer RAWBEARER9999 and password=PLAINLOGPASS\n")
    env.db.fleet.record_metric(d["id"], "home", ago(1), ago(1), 5, False, "TIMEOUT")
    pv = env.client.get("/api/support-bundle/preview").json()
    assert {c["id"] for c in pv["categories"]} >= {"versions", "config", "inventory", "health", "diagnostics", "command_errors", "networks", "capabilities", "logs"}
    assert "passwords" in pv["never_included"] and "the database file" in pv["never_included"]
    mf = env.client.post("/api/support-bundle/manifest", json={"categories": ["versions", "inventory"]}).json()
    assert [f["path"] for f in mf["manifest"]["files"]] == ["versions.json", "inventory.json"] and mf["manifest"]["redaction_applied"]
    r = env.client.post("/api/support-bundle", json={})
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    z = zipfile.ZipFile(io.BytesIO(r.content))
    blob = "\n".join(z.read(n).decode("utf-8", "replace") for n in z.namelist())
    for secret in ("PROVTOKEN", "SVCSECRET", "SuperSecretSiteToken12345", "hunter2hunter2", "RAWBEARER9999", "PLAINLOGPASS"):
        assert secret not in blob, secret
    assert "10.5.5.5" in blob and "S1" in blob                                      # the useful inventory is there
    assert not any(n.endswith(".db") or "secrets" in n or "credentials" in n for n in z.namelist())
    assert "TIMEOUT" in z.read("command_errors.json").decode()
    assert env.client.post("/api/support-bundle", json={"categories": ["nonsense"]}).status_code == 422
    sub = env.client.post("/api/support-bundle", json={"categories": ["versions"]})
    assert zipfile.ZipFile(io.BytesIO(sub.content)).namelist() == ["manifest.json", "versions.json"]


# ------------------------------------------------------------------ database health / recovery ---- #
def test_startup_health_checks_report_ok(env):
    h = env.client.get("/api/database/health").json()
    assert h["health"]["ok"] and {c["name"] for c in h["health"]["checks"]} == {"READABLE", "SCHEMA VERSION", "FOREIGN KEYS", "INTEGRITY"}
    assert h["recovery_mode"] is False


def test_corrupt_database_is_never_destroyed_and_enters_recovery(tmp_path, world, awworld):
    bad = tmp_path / "fleet.db"
    bad.write_bytes(b"this is not a database " * 100)
    before = bad.read_bytes()
    app = create_app(background=False, db=Database(bad))
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        c.headers.update(H)
        r = c.get("/api/devices")
        assert r.status_code == 503 and r.json()["code"] == "DB_ATTENTION" and r.json()["message"] == "DATABASE REQUIRES ATTENTION"
        assert c.get("/api/health").status_code == 200                              # recovery endpoints stay up
        h = c.get("/api/database/health").json()
        assert h["recovery_mode"] and not h["health"]["ok"]
        assert bad.read_bytes() == before                                           # NOT destroyed or recreated
        assert c.post("/api/database/recover", json={"action": "quarantine_and_new"}).status_code == 422   # needs confirm
        r = c.post("/api/database/recover", json={"action": "quarantine_and_new", "confirm": True})
        assert r.status_code == 200
        kept = tmp_path / r.json()["damaged_copy"]
        assert kept.read_bytes() == before                                          # the damaged file is kept beside the new one
        assert c.get("/api/devices").status_code == 200


def test_database_with_broken_foreign_keys_reports_attention(tmp_path, world, awworld):
    p = tmp_path / "fleet.db"
    d = Database(p); d.init()
    c = sqlite3.connect(p); c.execute("PRAGMA foreign_keys=OFF")
    c.execute("INSERT INTO device_groups(device_id, group_id) VALUES (999, 999)"); c.commit(); c.close()
    app = create_app(background=False, db=Database(p))
    with TestClient(app, base_url="http://127.0.0.1:8765") as cl:
        cl.headers.update(H)
        r = cl.get("/api/devices")
        assert r.status_code == 503 and any(ch["name"] == "FOREIGN KEYS" and not ch["ok"] for ch in r.json()["recovery"]["checks"])
        assert p.exists()


def test_newer_database_is_refused_not_downgraded(tmp_path, world, awworld):
    p = tmp_path / "fleet.db"
    d = Database(p); d.init()
    c = sqlite3.connect(p); c.execute("PRAGMA user_version = 99"); c.commit(); c.close()
    app = create_app(background=False, db=Database(p))
    with TestClient(app, base_url="http://127.0.0.1:8765") as cl:
        cl.headers.update(H)
        assert cl.get("/api/devices").status_code == 503
        assert sqlite3.connect(p).execute("PRAGMA user_version").fetchone()[0] == 99


# ------------------------------------------------------------------ capabilities ---- #
def test_formal_capabilities_per_provider():
    from app.providers.base import APPLE_TV, ANDROID_TV, capabilities_for, Capability
    names = {c.value for c in Capability}
    assert {"REMOTE_CONTROL", "APP_LAUNCH", "TEXT_INPUT", "PAIRING", "RECONNECT", "VOLUME", "DEVICE_CODE_READ", "POWER_CONTROL", "CURRENT_APP"} <= names
    a, g = capabilities_for(APPLE_TV), capabilities_for(ANDROID_TV)
    assert set(a) == names == set(g)
    assert a["TEXT_INPUT"]["supported"] and g["TEXT_INPUT"]["supported"] and a["VOLUME"]["supported"] and g["VOLUME"]["supported"]   # 0.26.0: Apple TV volume keys


def test_unsupported_actions_are_refused_cleanly_not_crashed(env):
    d = add_google_tv(env)
    r = env.client.post("/api/command", json={"device_ids": [d["id"]], "command": "app_list"}).json()["results"][0]
    assert not r["ok"] and r["code"] == "UNSUPPORTED"
    assert d["capabilities"]["APP_LIST"]["supported"] is False and d["capabilities"]["APP_LIST"]["note"]


# ------------------------------------------------------------------ demo mode ---- #
def test_demo_mode_is_refused_unless_started_in_demo_mode(env):
    assert config.DEMO_MODE is False
    r = env.client.post("/api/demo/populate", json={"count": 5})
    assert r.status_code == 403 and r.json()["code"] == "DEMO_MODE_OFF"
    assert env.client.post("/api/demo/clear").status_code == 403
    assert env.db.list_devices() == []
    assert env.client.get("/api/status").json()["demo_mode"] is False


@pytest.fixture()
def demo(env, monkeypatch):
    monkeypatch.setattr(config, "DEMO_MODE", True)
    return env


def test_demo_populates_flagged_simulated_devices_with_all_states(demo):
    r = demo.client.post("/api/demo/populate", json={"count": 30}).json()
    assert r["created"] == 30
    devs = demo.client.get("/api/devices").json()["devices"]
    assert len(devs) == 30 and all(d["simulated"] and d["identifier"].startswith("SIM-") and d["room_name"].startswith("SIMULATED") for d in devs)
    states = {d["health"]["state"] for d in devs}
    assert {"HEALTHY", "MAINTENANCE"} <= states and states & {"WARNING", "CRITICAL"}
    assert demo.client.post("/api/demo/populate", json={"count": 30}).json()["total"] == 60
    assert demo.client.post("/api/demo/clear").json()["removed"] == 60 and demo.db.list_devices() == []


def test_simulated_devices_never_touch_the_network_or_refresh(demo):
    demo.client.post("/api/demo/populate", json={"count": 10, "mix": {"online": 1}})
    ids = [d["id"] for d in demo.db.list_devices()]
    res = demo.client.post("/api/command", json={"device_ids": ids, "command": "home"}).json()
    assert res["summary"]["succeeded"] == 10 and res["results"][0]["protocol"] == "SIMULATED"
    assert not demo.world.actions and not getattr(demo.aw, "actions", [])
    before = {d["id"]: (d["status"], d["last_seen"]) for d in demo.db.list_devices()}
    from app.services.fleet import refresh_status
    import asyncio
    asyncio.get_event_loop_policy().new_event_loop().run_until_complete(refresh_status(demo.manager, demo.db, rescue=True))
    assert {d["id"]: (d["status"], d["last_seen"]) for d in demo.db.list_devices()} == before     # never probed
    r = demo.client.post(f"/api/devices/{ids[0]}/refresh").json()
    assert r["result"]["message"] == "SIMULATED"


def test_simulated_offline_device_fails_like_an_offline_device(demo):
    demo.client.post("/api/demo/populate", json={"count": 40, "mix": {"offline": 1}})
    ids = [d["id"] for d in demo.db.list_devices()][:3]
    res = demo.client.post("/api/command", json={"device_ids": ids, "command": "home"}).json()
    assert res["summary"]["failed"] == 3 and res["results"][0]["code"] == "OFFLINE"


def test_demo_mode_uses_a_separate_ephemeral_data_directory():
    import subprocess, sys, os
    code = "from app import config; print(config.DEMO_MODE, config.DATA_DIR, config.DB_FILE)"
    env = {k: v for k, v in os.environ.items() if k not in ("ATVFC_DATA_DIR", "ATVFC_LOG_DIR")} | {"ATVFC_DEMO": "1"}
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=SRC, env=env).stdout.split()
    assert out[0] == "True" and "ATVFC-demo-data" in out[1] and "ATVFC-demo-data" in out[2]
    assert str(SRC / "data") not in out[1]
    assert "--demo" in (SRC / "app" / "launcher.py").read_text()


# ------------------------------------------------------------------ scale ---- #
@pytest.mark.parametrize("n", [50, 100, 250])
def test_large_simulated_fleet_stays_responsive(demo, n):
    t = time.perf_counter()
    assert demo.client.post("/api/demo/populate", json={"count": n}).json()["created"] == n
    ids = [d["id"] for d in demo.db.list_devices()]
    timings = {}
    for label, fn in {
        "list": lambda: demo.client.get("/api/devices"),
        "overview": lambda: demo.client.get("/api/overview"),
        "search": lambda: demo.client.get("/api/search?q=cabin"),
        "locations": lambda: demo.client.get("/api/locations"),
        "inventory": lambda: demo.client.get("/api/network-inventory"),
        "export": lambda: demo.client.get("/api/export/devices.csv"),
        "bulk_edit": lambda: demo.client.post("/api/devices/bulk-edit", json={"device_ids": ids, "add_tag_ids": [demo.db.fleet.ensure_tag("Scale")]}),
        "bulk_command": lambda: demo.client.post("/api/command", json={"device_ids": ids, "command": "home"}),
    }.items():
        s = time.perf_counter(); r = fn(); timings[label] = time.perf_counter() - s
        assert r.status_code == 200, (label, r.text[:200])
    assert len(demo.client.get("/api/devices").json()["devices"]) == n
    assert timings["list"] < 4 and timings["overview"] < 4 and timings["search"] < 4 and timings["bulk_edit"] < 15
    assert timings["bulk_command"] < 25, timings
    assert demo.client.post("/api/command", json={"device_ids": ids, "command": "home"}).json()["summary"]["total"] == n
    print(f"scale n={n}: " + ", ".join(f"{k}={v * 1000:.0f}ms" for k, v in timings.items()))
