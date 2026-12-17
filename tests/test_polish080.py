"""0.8.0: branding assets, logical applications, saved fleet actions, schema v5 migration."""
import sqlite3
import struct
from pathlib import Path

from app import config
from app.database import db as dbmod

BRAND = Path(__file__).resolve().parents[1] / "app" / "static" / "brand"


def _png_size(p: Path):
    b = p.read_bytes()
    assert b[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", b[16:24])


def test_brand_assets_ship_with_the_product():
    for name in ("lines-dev-logo-master.png", "lines-dev-logo.png", "lines-dev-mark.png", "lines-dev.ico",
                 "icon-16.png", "icon-32.png", "icon-48.png", "icon-64.png", "icon-180.png", "icon-192.png", "icon-512.png"):
        assert (BRAND / name).is_file(), name
    assert _png_size(BRAND / "lines-dev-logo-master.png") == (1024, 1024)
    w, h = _png_size(BRAND / "lines-dev-logo.png")
    assert w >= 320 and abs(w / h - 480 / 333) < 0.01          # full lock-up keeps its aspect (no stretch)
    w, h = _png_size(BRAND / "lines-dev-mark.png")
    assert abs(w / h - 192 / 120) < 0.01


def test_placeholder_is_gone_and_real_logo_is_used(env):
    html = env.client.get("/").text
    assert "/static/brand/lines-dev-logo.png" in html and "rail-mark" in html
    assert "&copy; 2026 Lines Dev Ltd." in html and "All rights reserved." in html
    assert env.client.get("/static/favicon.svg").status_code == 404
    js = "".join(env.client.get(f"/static/js/{n}.js").text for n in ("icons", "main", "about"))
    assert "placeholderMark" not in js and "Developed by Lines Dev Ltd" in js


def test_status_reports_python_version(env):
    s = env.client.get("/api/status").json()
    assert s["app_version"] == config.PROJECT_VERSION and s["python_version"]


def test_favourites_are_logical_apps_with_an_android_mapping(env):
    favs = env.client.get("/api/favourites").json()["favourites"]
    nf = next(f for f in favs if f["name"] == "Netflix")
    assert nf["apple_id"] == nf["bundle_id"] == config.NETFLIX_BUNDLE_ID and nf["android_id"] == config.NETFLIX_ANDROID_PACKAGE
    r = env.client.post("/api/favourites", json={"bundle_id": "com.plexapp.plex", "name": "Plex", "android_id": "com.plexapp.android"})
    plex = next(f for f in r.json()["favourites"] if f["name"] == "Plex")
    assert plex["android_id"] == "com.plexapp.android"
    # re-saving without a mapping keeps the stored one
    r = env.client.post("/api/favourites", json={"bundle_id": "com.plexapp.plex", "name": "Plex"})
    assert next(f for f in r.json()["favourites"] if f["name"] == "Plex")["android_id"] == "com.plexapp.android"


def test_fleet_actions_crud_and_validation(env):
    c = env.client
    g = c.post("/api/groups", json={"name": "Guest"}).json()
    gid = (g.get("group") or g)["id"]
    ok = c.post("/api/fleet-actions", json={"name": "Guest Netflix", "target_type": "group", "target_ids": [gid],
                                            "action": "launch_app", "params": {"app": config.NETFLIX_BUNDLE_ID}})
    assert ok.status_code == 200, ok.text
    aid = ok.json()["action"]["id"]
    assert c.post("/api/fleet-actions", json={"name": "All Home", "target_type": "all", "action": "command",
                                              "params": {"command": "home"}}).status_code == 200
    assert len(c.get("/api/fleet-actions").json()["actions"]) == 2
    assert c.post("/api/fleet-actions", json={"name": "x", "target_type": "group", "target_ids": [999], "action": "command", "params": {"command": "home"}}).status_code == 422
    assert c.post("/api/fleet-actions", json={"name": "x", "target_type": "all", "action": "command", "params": {"command": "format_disk"}}).status_code == 422
    assert c.post("/api/fleet-actions", json={"name": "x", "target_type": "all", "action": "launch_app", "params": {}}).status_code == 422
    assert c.post("/api/fleet-actions", json={"name": "x", "target_type": "bogus", "action": "command", "params": {"command": "home"}}).status_code == 422
    up = c.put(f"/api/fleet-actions/{aid}", json={"name": "Guest Netflix 2", "target_type": "all", "action": "launch_app", "params": {"app": config.NETFLIX_BUNDLE_ID}})
    assert up.json()["action"]["name"] == "Guest Netflix 2" and up.json()["action"]["target_ids"] == []
    assert c.delete(f"/api/fleet-actions/{aid}").status_code == 200 and c.delete(f"/api/fleet-actions/{aid}").status_code == 404
    assert c.put("/api/fleet-actions/12345", json={"name": "x", "target_type": "all", "action": "command", "params": {"command": "home"}}).status_code == 404


def test_fleet_action_mutations_need_the_csrf_header(env):
    r = env.client.post("/api/fleet-actions", headers={"X-ATVFC-Request": ""}, json={"name": "x", "target_type": "all", "action": "command", "params": {"command": "home"}})
    assert r.status_code == 403


def test_migration_v4_to_v5_keeps_favourites(env):
    c = sqlite3.connect(config.DB_FILE)
    c.execute("DROP TABLE fleet_actions"); c.execute("ALTER TABLE favourites DROP COLUMN android_id")
    c.execute("PRAGMA user_version = 4"); c.commit(); c.close()
    d = dbmod.Database(); d.init()
    assert d.migrated_from == 4 and d.backup_path.exists()
    nf = [f for f in d.list_favourites() if f["name"] == "Netflix"][0]
    assert nf["android_id"] == config.NETFLIX_ANDROID_PACKAGE and d.list_fleet_actions() == []
