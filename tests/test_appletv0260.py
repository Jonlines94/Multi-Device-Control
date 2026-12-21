"""0.26.0 Apple TV: Auto uses Apple TV live once paired, one page to pair every Apple TV, volume / skip / channel keys."""
from pathlib import Path

from app.providers.base import keys_for
from app.services import atv_bridge as ab
from app.services import screen_source as ss
from app.services.apple_tv import APPLE_KEY_METHODS
from conftest import add_to_fleet
from tests.test_atvbridge0180 import DEVICE, _ready, bridge  # noqa: F401  (bridge is a fixture)

JS = Path(__file__).resolve().parent.parent / "app" / "static" / "js"


def test_auto_uses_apple_tv_live_once_paired(tmp_path, bridge):
    dev = {**DEVICE, "provider": "APPLE_TV", "screen_config": {"mode": "AUTO"}}
    assert not isinstance(ss.source_for_device(dev), ss.AppleLiveScreenSource)      # not paired yet: name card
    _ready(tmp_path)                                   # DDI set and this Apple TV paired with the bridge
    assert ab.ready(dev)[0]
    assert isinstance(ss.source_for_device(dev), ss.AppleLiveScreenSource)


def test_auto_without_pairing_keeps_the_name_card(bridge):
    dev = {**DEVICE, "id": 99, "provider": "APPLE_TV", "screen_config": {"mode": "AUTO"}}
    assert not isinstance(ss.source_for_device(dev), ss.AppleLiveScreenSource)


def test_every_apple_tv_listed_with_screen_view_state(env):
    env.world.add("10.48.1.1", "Crew 1", "ID1")
    env.world.add("10.48.1.2", "Crew 2", "ID2")
    a, b = add_to_fleet(env, "10.48.1.1"), add_to_fleet(env, "10.48.1.2")
    r = env.client.get("/api/atv-bridge/devices").json()
    ids = {d["id"]: d for d in r["devices"]}
    assert set(ids) >= {a["id"], b["id"]}
    assert all(d["state"] in ("READY", "NOT_PAIRED", "PAIR_AGAIN", "NOT_READY") for d in r["devices"])
    assert set(r["counts"]) == {"READY", "NOT_PAIRED", "PAIR_AGAIN", "NOT_READY"} and "ddi" in r


def test_google_tvs_are_not_in_the_apple_list(env):
    from test_android import add_tv
    g = add_tv(env)
    assert g["id"] not in {d["id"] for d in env.client.get("/api/atv-bridge/devices").json()["devices"]}


def test_apple_tv_volume_skip_and_channel_keys(env):
    for k in ("VOLUME_UP", "VOLUME_DOWN", "NEXT", "PREVIOUS", "REWIND", "FAST_FORWARD", "CHANNEL_UP", "CHANNEL_DOWN"):
        assert k in keys_for("APPLE_TV") and k in APPLE_KEY_METHODS
    assert "MUTE" not in keys_for("APPLE_TV")          # pyatv has no mute
    env.world.add("10.48.1.3", "Crew 3", "ID3")
    d = add_to_fleet(env, "10.48.1.3")
    for key in ("volume_up", "fast_forward", "channel_down"):
        r = env.client.post("/api/command", json={"device_ids": [d["id"]], "command": key}).json()["results"][0]
        assert r["ok"], (key, r)
    assert d["capabilities"]["VOLUME"]["supported"] is True or env.db.get_device(d["id"])["capabilities"]["VOLUME"]["supported"]


def test_pages_have_the_pairing_list_and_tile_setup_links():
    lab = (JS / "screenlab.js").read_text(encoding="utf-8")
    assert "/atv-bridge/devices" in lab and "Pair all unpaired" in lab and "Stop after this one" in lab
    wall = (JS / "screenwall.js").read_text(encoding="utf-8")
    assert "Pair for screen view" in wall and "Add an encoder stream" in wall
