"""0.35.0 - rename a tile on the screen wall (a per-slot label, e.g. the channel showing).

The device keeps its real name everywhere else; only the tile on this wall shows the label.
"""
import pytest

from app.database.fleet_store import StoreError

W = "/api/screen-walls"


def mk(env, n, name=None):
    ip = f"10.62.0.{n}"
    env.world.add(ip, name or f"Cabin {n}", f"ID-{n}")
    return env.client.post("/api/devices", json={"ip": ip, "room_name": name or f"Cabin {n}"}).json()["device"]


def main_wall(env):
    w = env.client.get(W).json()["walls"][0]
    if w.get("auto"):
        env.client.patch(f"{W}/{w['id']}", json={"size": 25})
        w = env.client.get(W).json()["walls"][0]
    return w


def slot(env, wid, pos):
    return env.client.get(f"{W}/{wid}").json()["wall"]["slot_list"][pos - 1]


# ------------------------------------------------------------------------------------- the store -------
def test_set_and_clear_label(env):
    wid = main_wall(env)["id"]
    d = mk(env, 1, "Apple TV 12")
    env.db.walls.assign(wid, 3, d["id"])
    env.db.walls.set_slot_options(wid, 3, {"label": "  Sky  Sports  "})
    assert slot(env, wid, 3)["display_options"]["label"] == "Sky Sports"   # whitespace collapsed
    # a blank label removes it -> falls back to the device name
    env.db.walls.set_slot_options(wid, 3, {"label": "   "})
    assert "label" not in slot(env, wid, 3)["display_options"]


def test_label_merges_with_other_options(env):
    wid = main_wall(env)["id"]
    d = mk(env, 2)
    env.db.walls.assign(wid, 1, d["id"], {"show_app": True})
    env.db.walls.set_slot_options(wid, 1, {"label": "BBC One"})
    opts = slot(env, wid, 1)["display_options"]
    assert opts["label"] == "BBC One" and opts["show_app"] is True        # existing option kept


def test_label_too_long_rejected(env):
    wid = main_wall(env)["id"]
    d = mk(env, 3)
    env.db.walls.assign(wid, 1, d["id"])
    with pytest.raises(StoreError):
        env.db.walls.set_slot_options(wid, 1, {"label": "x" * 41})


def test_cannot_label_an_empty_slot(env):
    wid = main_wall(env)["id"]
    with pytest.raises(StoreError):
        env.db.walls.set_slot_options(wid, 5, {"label": "Nothing here"})


def test_label_survives_a_move(env):
    wid = main_wall(env)["id"]
    d = mk(env, 4, "Gym TV")
    env.db.walls.assign(wid, 2, d["id"])
    env.db.walls.set_slot_options(wid, 2, {"label": "Eurosport"})
    env.db.walls.move(wid, 2, 9)
    assert slot(env, wid, 9)["display_options"]["label"] == "Eurosport"   # travels with the device


# ------------------------------------------------------------------------------------- the API --------
def test_api_patch_slot_label(env):
    wid = main_wall(env)["id"]
    d = mk(env, 5, "Apple TV 7")
    env.client.put(f"{W}/{wid}/slots/4", json={"device_id": d["id"]})
    r = env.client.patch(f"{W}/{wid}/slots/4", json={"label": "Formula 1"})
    assert r.status_code == 200
    assert r.json()["wall"]["slot_list"][3]["display_options"]["label"] == "Formula 1"
    # clear it again through the API
    r = env.client.patch(f"{W}/{wid}/slots/4", json={"label": ""})
    assert "label" not in r.json()["wall"]["slot_list"][3]["display_options"]


def test_api_patch_empty_slot_is_422(env):
    wid = main_wall(env)["id"]
    assert env.client.patch(f"{W}/{wid}/slots/6", json={"label": "x"}).status_code == 422
