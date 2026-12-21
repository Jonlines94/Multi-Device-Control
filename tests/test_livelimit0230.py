"""0.23.0: the live tile limit applies at once (raise -> stills turn live, lower -> the newest live tiles step down),
goes to the whole wall and beyond, and the load readout reports measured frame rates and this computer's load."""
from pathlib import Path

from app.services import atv_bridge as ab
from app.services import screen_source as ss
from tests.test_atvbridge0180 import DEVICE, _ready, _wait, bridge  # noqa: F401  (bridge is a fixture)

JS = Path(__file__).resolve().parent.parent / "app" / "static" / "js"


def _two(tmp_path):
    _ready(tmp_path)
    ab._remember_pairing(8, "REC-2", "10.48.52.157", "CREW ATV2")
    return ss.source_for_device(DEVICE), ss.source_for_device({**DEVICE, "id": 8, "ip": "10.48.52.157"})


def test_raising_the_limit_turns_a_still_tile_live_within_seconds(tmp_path, bridge):
    a, b = _two(tmp_path)
    ab.set_wall_settings(wall_live=True, max_live_tiles=1, tile_fps=5)
    a.start(ss.StreamQuality.TILE)
    assert _wait(lambda: a.get_stream_info()["live"])
    b.start(ss.StreamQuality.TILE)
    assert _wait(lambda: b.latest_frame() is not None) and not b.get_stream_info()["live"]
    ab.set_wall_settings(max_live_tiles=2)
    assert _wait(lambda: b.get_stream_info()["live"], 160)          # no 30 s wait any more
    assert ab.live_tiles() == [7, 8]
    a.stop(); b.stop()


def test_lowering_the_limit_steps_the_newest_live_tile_down(tmp_path, bridge):
    a, b = _two(tmp_path)
    ab.set_wall_settings(wall_live=True, max_live_tiles=2, tile_fps=5)
    a.start(ss.StreamQuality.TILE)
    assert _wait(lambda: a.get_stream_info()["live"])
    b.start(ss.StreamQuality.TILE)
    assert _wait(lambda: b.get_stream_info()["live"])
    ab.set_wall_settings(max_live_tiles=1)
    assert _wait(lambda: ab.live_tiles() == [7], 160)
    assert _wait(lambda: not b.get_stream_info()["live"] and b.latest_frame() is not None, 160)
    assert a.get_stream_info()["live"]                              # the first one stayed live
    a.stop(); b.stop()


def test_whole_wall_and_beyond_is_allowed(bridge):
    ab.set_wall_settings(wall_live=True, max_live_tiles=25)
    try:
        assert all(ab.take_live_slot(i) for i in range(1, 26))
        assert not ab.take_live_slot(26)
        ab.set_wall_settings(max_live_tiles=ab.MAX_LIVE_TILES)
        assert ab.take_live_slot(26) and ab.MAX_LIVE_TILES == 40
        ab.set_wall_settings(max_live_tiles=10)
        assert ab.keep_live_slot(10) and not ab.keep_live_slot(11)  # the newest past the new limit step down
    finally:
        for i in range(1, 27):
            ab.free_live_slot(i)


def test_measured_fps_counts_delivered_frames(tmp_path, bridge):
    _ready(tmp_path)
    ab.set_wall_settings(wall_live=True, max_live_tiles=2, tile_fps=5)
    src = ss.source_for_device(DEVICE)
    src.start(ss.StreamQuality.TILE)
    assert _wait(lambda: (src.get_stream_info().get("fps_measured") or 0) > 0)
    src.stop()


def test_computer_load_measures_without_crashing():
    c = ab.computer_load()
    assert set(c) >= {"cpu_percent", "memory_percent", "cpus", "helpers"}
    assert c["helpers"]["count"] >= 0


def test_load_route(env):
    r = env.client.get("/api/atv-bridge/load")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["verdict"] == "IDLE" and d["max_allowed"] == 40 and "computer" in d and d["tiles"] == []


def test_wall_has_live_button_and_load_readout():
    s = (JS / "screenwall.js").read_text(encoding="utf-8")
    assert "wall-live-btn" in s and "/atv-bridge/load" in s and "Most live at once" in s and "All (" in s
    assert "Reopen the Screen Wall" not in (JS / "screenlab.js").read_text(encoding="utf-8")
