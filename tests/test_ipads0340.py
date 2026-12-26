"""0.34.0 - iPad version dashboard: the latest-iPadOS verdict, the store, the API and the check."""
import time

import pytest

from app.services import atv_bridge, ipad_versions, ipads


FEED = {"PublicAssetSets": {"iOS": [
    {"ProductVersion": "18.2", "Build": "22C150", "PostingDate": "2025-12-11",
     "SupportedDevices": ["iPad13,4", "iPad14,3"]},
    {"ProductVersion": "17.7.2", "Build": "21H221", "PostingDate": "2025-11-01",
     "SupportedDevices": ["iPad13,4"]},
]}, "AssetSets": {"iOS": [
    {"ProductVersion": "18.3", "Build": "22D5027", "PostingDate": "2025-12-20",
     "SupportedDevices": ["iPad16,3"]},        # a beta-only train for a different model
]}}


# ------------------------------------------------------------------------------------ the verdict ------
def test_latest_picks_the_newest_supported_release():
    assert ipad_versions.latest_for("iPad13,4", FEED)["version"] == "18.2"
    assert ipad_versions.latest_for("iPad14,3", FEED)["version"] == "18.2"
    assert ipad_versions.latest_for("iPad99,9", FEED) is None   # model not in the feed


@pytest.mark.parametrize("cur,status", [("17.6.1", "behind"), ("18.2", "up_to_date"), ("18.3", "up_to_date"), ("", "unknown")])
def test_assess(cur, status):
    assert ipad_versions.assess("iPad13,4", cur, FEED)["status"] == status


def test_assess_unknown_when_model_absent_or_offline():
    assert ipad_versions.assess("iPad99,9", "18.0", FEED)["status"] == "unknown"
    assert ipad_versions.assess("iPad13,4", "18.0", None)["status"] == "unknown"   # no feed at all


def test_version_tuple_ignores_build_junk():
    assert ipad_versions.version_tuple("17.7.2") == (17, 7, 2)
    assert ipad_versions.version_tuple("18.0 (22A)") == (18, 0)
    assert ipad_versions.version_tuple("") == (0,)


def test_model_name_falls_back_cleanly():
    assert ipad_versions.model_name("iPad13,4").startswith("iPad Pro 11")
    assert ipad_versions.model_name("iPad77,7") == "iPad (iPad77,7)"
    assert ipad_versions.model_name("") == "iPad"


# ------------------------------------------------------------------------------------ the store --------
def test_store_add_rename_remove(env, monkeypatch):
    monkeypatch.setattr(ipad_versions, "load_feed", lambda force=False: (FEED, True))
    db = env.db
    ip = ipads.add_ipad(db, "10.0.40.21", "Saloon iPad")
    assert ip["ip"] == "10.0.40.21" and ip["paired"] is False and ip["status"] == "unknown"
    with pytest.raises(ValueError):
        ipads.add_ipad(db, "10.0.40.21")            # duplicate IP refused
    with pytest.raises(ValueError):
        ipads.add_ipad(db, "")                       # no IP refused
    ipads.rename_ipad(db, ip["id"], "Bridge iPad")
    assert ipads.list_ipads(db)["ipads"][0]["name"] == "Bridge iPad"
    ipads.remove_ipad(db, ip["id"])
    assert ipads.list_ipads(db)["counts"]["total"] == 0


def test_save_check_sets_version_and_status(env, monkeypatch):
    monkeypatch.setattr(ipad_versions, "load_feed", lambda force=False: (FEED, True))
    db = env.db
    ip = ipads.add_ipad(db, "10.0.40.22", "Test")
    ipads._save_check(db, ip["id"], {"ok": True, "version": "17.6.1", "model": "iPad13,4", "name": "Jon's iPad"})
    row = ipads.list_ipads(db)["ipads"][0]
    assert row["product_version"] == "17.6.1" and row["status"] == "behind" and row["last_ok"] is True
    ipads._save_check(db, ip["id"], {"ok": False, "error": "THE APPLE TV DID NOT ANSWER"})
    row = ipads.list_ipads(db)["ipads"][0]
    assert row["last_ok"] is False and "IPAD" in row["last_error"]   # wording switched from APPLE TV


# ------------------------------------------------------------------------------------ the check --------
def test_check_reads_versions_through_the_bridge(env, monkeypatch):
    monkeypatch.setattr(ipad_versions, "load_feed", lambda force=False: (FEED, True))
    db = env.db
    a = ipads.add_ipad(db, "10.0.40.31")
    b = ipads.add_ipad(db, "10.0.40.32")
    # pretend both are paired
    ipads._save_record(db, a["id"], "rec-a", "A")
    ipads._save_record(db, b["id"], "rec-b", "B")

    seen = {}
    def fake_info(host, record, timeout=45.0):
        seen[host] = record
        return {"ok": True, "version": "18.2" if host.endswith("31") else "17.6.1",
                "model": "iPad13,4", "name": host}
    monkeypatch.setattr(atv_bridge, "read_info", fake_info)

    ipads.start_check(db, None, concurrency=2)
    for _ in range(100):
        if not ipads.check_status().get("running"):
            break
        time.sleep(0.05)
    assert seen == {"10.0.40.31": "rec-a", "10.0.40.32": "rec-b"}
    counts = ipads.list_ipads(db)["counts"]
    assert counts["up_to_date"] == 1 and counts["behind"] == 1


# ------------------------------------------------------------------------------------ the API ----------
def test_api_crud_and_schedule(env, monkeypatch):
    monkeypatch.setattr(ipad_versions, "load_feed", lambda force=False: (FEED, True))
    c = env.client
    assert c.get("/api/ipads").json()["counts"]["total"] == 0

    added = c.post("/api/ipads", json={"ip": "10.0.40.41", "name": "Owner iPad"})
    assert added.status_code == 200 and added.json()["ipad"]["paired"] is False
    rid = added.json()["ipad"]["id"]

    assert c.post("/api/ipads", json={"ip": "10.0.40.41"}).status_code == 400   # duplicate

    assert c.put(f"/api/ipads/{rid}", json={"name": "Owner suite iPad"}).status_code == 200
    assert c.get("/api/ipads").json()["ipads"][0]["name"] == "Owner suite iPad"

    sc = c.put("/api/ipads/schedule", json={"enabled": True, "time": "02:15"}).json()
    assert sc["enabled"] is True and sc["time"] == "02:15"
    assert c.get("/api/ipads/schedule").json()["enabled"] is True

    assert c.delete(f"/api/ipads/{rid}").status_code == 200
    assert c.get("/api/ipads").json()["counts"]["total"] == 0


def test_api_check_endpoint(env, monkeypatch):
    monkeypatch.setattr(ipad_versions, "load_feed", lambda force=False: (FEED, True))
    monkeypatch.setattr(atv_bridge, "read_info",
                        lambda host, record, timeout=45.0: {"ok": True, "version": "18.2", "model": "iPad13,4", "name": "x"})
    c = env.client
    rid = c.post("/api/ipads", json={"ip": "10.0.40.51"}).json()["ipad"]["id"]
    ipads._save_record(env.db, rid, "rec", "x")
    started = c.post("/api/ipads/check", json={"ids": [rid]})
    assert started.status_code == 200 and "running" in started.json()
    for _ in range(100):
        if not c.get("/api/ipads/check").json().get("running"):
            break
        time.sleep(0.05)
    assert c.get("/api/ipads").json()["ipads"][0]["product_version"] == "18.2"


def test_api_pair_session_missing_is_404(env):
    assert env.client.get("/api/ipads/pair/nope").status_code == 404
    assert env.client.post("/api/ipads/pair/nope/pin", json={"pin": "123456"}).status_code == 404
