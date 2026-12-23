"""0.21.0 Screen Wall: number of screens (1-25), group walls, fill from group, wall remote apps and sign-in."""
import sqlite3
from pathlib import Path

import pytest

from app import config
from app.database import db as dbmod
from app.database.db import Database
from app.database.wall_store import layout

W = "/api/screen-walls"
JS = Path(__file__).resolve().parent.parent / "app" / "static" / "js"


def mk(env, n, name=None):
    ip = f"10.61.0.{n}"
    env.world.add(ip, name or f"Cabin {n}", f"ID21-{n}")
    return env.client.post("/api/devices", json={"ip": ip, "room_name": name or f"Cabin {n}"}).json()["device"]


def main(env):
    return env.client.get(W).json()["walls"][0]


def group(env, name, ids):
    return env.client.post("/api/groups", json={"name": name, "device_ids": ids}).json()["group"]


# ----------------------------------------------------------------------------------- layout ---- #
@pytest.mark.parametrize("n,cols,rows", [(1, 1, 1), (4, 2, 2), (6, 3, 2), (9, 3, 3), (10, 4, 3), (16, 4, 4), (20, 5, 4), (25, 5, 5)])
def test_layout_keeps_tiles_big(n, cols, rows):
    assert layout(n) == (cols, rows)


def test_every_size_fits_and_has_room():
    for n in range(1, 26):
        c, r = layout(n)
        assert c <= 5 and r <= 5 and c * r >= n


# ------------------------------------------------------------------------------- size --------- #
def test_fresh_main_wall_is_automatic_0290(env):
    w = main(env)
    assert w["auto"] and w["size"] == 1 and w["slots"] == 1 and w["group_id"] is None


def test_set_size_changes_shown_slots_and_keeps_hidden_devices(env):
    wid = main(env)["id"]
    a, b = mk(env, 1), mk(env, 2)
    env.client.put(f"{W}/{wid}/slots/3", json={"device_id": a["id"]})
    env.client.put(f"{W}/{wid}/slots/20", json={"device_id": b["id"]})
    w = env.client.patch(f"{W}/{wid}", json={"size": 10}).json()["wall"]
    assert w["size"] == 10 and (w["columns"], w["rows"]) == (4, 3)
    assert len(w["slot_list"]) == 10 and w["assigned"] == 1 and w["hidden_assigned"] == 1
    assert env.client.get(W).json()["walls"][0]["hidden_assigned"] == 1
    # a hidden slot cannot be edited
    r = env.client.put(f"{W}/{wid}/slots/12", json={"device_id": b["id"]})
    assert r.status_code == 422
    # bigger again: it comes back where it was
    w = env.client.patch(f"{W}/{wid}", json={"size": 25}).json()["wall"]
    assert w["slot_list"][19]["device_id"] == b["id"] and w["hidden_assigned"] == 0


@pytest.mark.parametrize("bad", [0, 26, -1, "x"])
def test_size_limits(env, bad):
    wid = main(env)["id"]
    assert env.client.patch(f"{W}/{wid}", json={"size": bad}).status_code == 422


def test_create_wall_with_size_and_rename_still_works(env):
    w = env.client.post(W, json={"name": "Bridge", "size": 6}).json()["wall"]
    assert w["size"] == 6 and len(w["slot_list"]) == 6
    w = env.client.patch(f"{W}/{w['id']}", json={"name": "Bridge Wall"}).json()["wall"]
    assert w["name"] == "Bridge Wall" and w["size"] == 6
    dup = env.client.post(f"{W}/{w['id']}/duplicate", json={}).json()["wall"]
    assert dup["size"] == 6


# ------------------------------------------------------------------------------- groups ------- #
def test_group_wall_only_takes_group_devices(env):
    crew = [mk(env, i) for i in (1, 2, 3)]
    guest = mk(env, 4)
    g = group(env, "Crew ATV", [d["id"] for d in crew])
    w = env.client.post(W, json={"name": "Crew", "size": 4, "group_id": g["id"]}).json()["wall"]
    assert w["group_name"] == "Crew ATV"
    ok = env.client.put(f"{W}/{w['id']}/slots/1", json={"device_id": crew[0]["id"]})
    assert ok.status_code == 200
    bad = env.client.put(f"{W}/{w['id']}/slots/2", json={"device_id": guest["id"]})
    assert bad.status_code == 422 and bad.json()["code"] == "NOT_IN_GROUP"


def test_fill_from_group_places_in_natural_order_and_reports_overflow(env):
    ds = [mk(env, i, f"Cabin {n}") for i, n in ((1, 10), (2, 2), (3, 1))]
    g = group(env, "Guest ATV", [d["id"] for d in ds])
    w = env.client.post(W, json={"name": "Guests", "size": 2, "group_id": g["id"], "fill": True}).json()["wall"]
    names = {d["id"]: d["room_name"] for d in ds}
    assert [names[s["device_id"]] for s in w["slot_list"]] == ["Cabin 1", "Cabin 2"]
    assert w["group_missing"] == [ds[0]["id"]]
    env.client.patch(f"{W}/{w['id']}", json={"size": 4})
    r = env.client.post(f"{W}/{w['id']}/fill", json={}).json()
    assert r["placed"] == 1 and r["did_not_fit"] == 0 and r["wall"]["group_missing"] == []


def test_fill_replace_takes_everything_else_off(env):
    a, b, c = mk(env, 1), mk(env, 2), mk(env, 3)
    wid = main(env)["id"]
    env.client.put(f"{W}/{wid}/slots/1", json={"device_id": c["id"]})
    g = group(env, "Owner ATV", [a["id"], b["id"]])
    env.client.patch(f"{W}/{wid}", json={"size": 4, "group_id": g["id"]})
    w = env.client.post(f"{W}/{wid}/fill", json={"replace": True}).json()["wall"]
    assert [s["device_id"] for s in w["slot_list"]] == [a["id"], b["id"], None, None]


def test_device_leaving_group_is_flagged_and_not_controlled(env):
    a, b = mk(env, 1), mk(env, 2)
    g = group(env, "Crew ATV", [a["id"], b["id"]])
    w = env.client.post(W, json={"name": "Crew", "size": 2, "group_id": g["id"], "fill": True}).json()["wall"]
    env.client.post(f"/api/groups/{g['id']}/devices/remove", json={"device_ids": [b["id"]]})
    w = env.client.get(f"{W}/{w['id']}").json()["wall"]
    flags = {s["device_id"]: s["in_group"] for s in w["slot_list"]}
    assert flags == {a["id"]: True, b["id"]: False}
    assert env.db.walls.wall_device_ids(w["id"]) == [a["id"]]


def test_clear_group_and_deleted_group(env):
    a = mk(env, 1)
    g = group(env, "Temp", [a["id"]])
    wid = main(env)["id"]
    assert env.client.patch(f"{W}/{wid}", json={"group_id": g["id"]}).json()["wall"]["group_id"] == g["id"]
    assert env.client.patch(f"{W}/{wid}", json={"clear_group": True}).json()["wall"]["group_id"] is None
    env.client.patch(f"{W}/{wid}", json={"group_id": g["id"]})
    env.client.delete(f"/api/groups/{g['id']}")
    w = env.client.get(f"{W}/{wid}").json()["wall"]
    assert w["group_id"] is None and all(s["in_group"] for s in w["slot_list"])
    assert env.client.patch(f"{W}/{wid}", json={"group_id": 999}).status_code == 404


def test_fill_needs_a_group(env):
    wid = main(env)["id"]
    assert env.client.post(f"{W}/{wid}/fill", json={}).status_code == 422


# ---------------------------------------------------------------------------- migration ------- #
def test_v10_database_gets_size_and_group_columns(tmp_path, monkeypatch):
    p = tmp_path / "fleet.db"
    monkeypatch.setattr(config, "DB_PATH", p, raising=False)
    db = Database(p) if "path" in Database.__init__.__code__.co_varnames else Database()
    db.init()
    with db._conn() as c:   # make it look like a 0.20.x (v10) database: walls without the new columns
        c.execute("PRAGMA foreign_keys=OFF")
        c.executescript("""
            CREATE TABLE sw_old AS SELECT id, name, is_default, created_at, updated_at FROM screen_walls;
            DROP TABLE screen_walls;
            CREATE TABLE screen_walls (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
                is_default INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
            INSERT INTO screen_walls SELECT * FROM sw_old; DROP TABLE sw_old;
            PRAGMA user_version = 10;""")
    db2 = Database(p) if "path" in Database.__init__.__code__.co_varnames else Database()
    db2.init()
    assert db2.migrated_from == 10
    with db2._conn() as c:
        cols = {r[1] for r in c.execute("PRAGMA table_info(screen_walls)")}
        assert {"size", "group_id"} <= cols
        assert c.execute("PRAGMA user_version").fetchone()[0] == dbmod.SCHEMA_VERSION == 11
    w = db2.walls.list_walls()[0]
    assert w["size"] == 25 and len(db2.walls.get_wall(w["id"])["slot_list"]) == 25


# ---------------------------------------------------------------------------- front end ------- #
def src(n):
    return (JS / n).read_text(encoding="utf-8")


def test_wall_settings_dialog_and_grid_follow_the_wall():
    s = src("screenwall.js")
    assert "Screens and group…" in s and "wall-size" in s and "wall-group" in s
    assert "'--cols'" in s and "'--rows'" in s
    css = (JS.parent / "css" / "app.css").read_text(encoding="utf-8")
    assert "repeat(var(--cols), var(--tw))" in css


def test_group_wall_locks_the_device_picker():
    assert "lockGroup" in src("wallselect.js") and "lockGroup: W.wall.group_id" in src("screenwall.js")


def test_remote_apps_use_each_platforms_own_id_and_sign_in_reuses_accounts():
    s = src("screenwall.js")
    assert "launchTask(app)" in s                    # Apple bundle ID / Google TV package per device
    assert "startSignIn(pick, ids)" in s             # the one gated sign-in entry point
    assert "/apps/catalogue" in s


def test_wall_shape_fills_the_window_0279():
    """0.27.9: the wall picks the number of columns that gives the biggest tiles for the window it is in, and
    reflows when the window changes (a wall of 10 was always 4 x 3, often with small tiles and half a row empty)."""
    from pathlib import Path
    js = (Path(__file__).resolve().parent.parent / "app/static/js/screenwall.js").read_text(encoding="utf-8")
    assert "function bestShape(" in js and "new ResizeObserver(() => fitGrid())" in js
    assert "fitGrid();" in js.split("function draw() {")[1].split("function deviceFor")[0]


def test_automatic_wall_starts_with_one_screen_and_grows_0_27_12(env):
    """0.27.11 report: 'it should start with 1 screen and just add another once I have put a device on it - or I
    can set how many I want to give it a clean finish instead of just empty boxes'."""
    w = env.client.post(W, json={"name": "Crew ATV"}).json()["wall"]
    assert w["auto"] is True and w["size"] == 1 and len(w["slot_list"]) == 1
    a, b = mk(env, 1), mk(env, 2)
    w = env.client.put(f"{W}/{w['id']}/slots/1", json={"device_id": a["id"]}).json()["wall"]
    assert w["size"] == 2 and w["slot_list"][1]["device_id"] is None          # one device + one space to add the next
    w = env.client.put(f"{W}/{w['id']}/slots/2", json={"device_id": b["id"]}).json()["wall"]
    assert w["size"] == 3 and (w["columns"], w["rows"]) in ((3, 1), (2, 2))
    w = env.client.patch(f"{W}/{w['id']}", json={"size": 2}).json()["wall"]     # fixed: exactly two, no empty space
    assert w["auto"] is False and w["size"] == 2 and all(s["device_id"] for s in w["slot_list"])
    w = env.client.patch(f"{W}/{w['id']}", json={"size": "auto"}).json()["wall"]
    assert w["auto"] is True and w["size"] == 3
    listed = next(x for x in env.client.get(W).json()["walls"] if x["id"] == w["id"])
    assert listed["auto"] and listed["size"] == 3 and listed["assigned"] == 2


def test_walls_are_tabs_not_a_drop_down_0_27_12():
    js = (JS / "screenwall.js").read_text(encoding="utf-8")
    assert "class: 'seg wall-tabs', role: 'tablist'" in js and "class: 'wall-select'" not in js


def test_wall_can_be_deleted_from_its_tab_and_settings_0281():
    """0.28.1: deleting a wall is findable - × on the selected tab, right-click a tab, Delete in the settings dialog."""
    from pathlib import Path
    js = (Path(__file__).resolve().parent.parent / "app" / "static" / "js" / "screenwall.js").read_text(encoding="utf-8")
    assert "wall-tab-x" in js and "W.walls.length > 1" in js
    assert "oncontextmenu" in js and "wallMenu(" in js
    assert "wall-settings-delete" in js
