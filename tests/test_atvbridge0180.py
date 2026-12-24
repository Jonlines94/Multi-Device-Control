"""0.18.0 Apple TV live through the Apple TV Screen Bridge. A fake helper speaks the bridge's JSON-lines protocol."""
import base64
import plistlib
import stat
import sys
import textwrap
import threading
import time

import pytest

from app import config
from app.services import atv_bridge as ab
from app.services import screen_source as ss
from tests.test_mac_airplay0170 import JPEG

FAKE = textwrap.dedent(f'''\
    #!{sys.executable}
    import base64, json, os, sys, time
    def emit(**k):
        sys.stdout.write(json.dumps(k) + "\\n"); sys.stdout.flush()
    args = sys.argv[1:]
    cmd = args[0]
    mode = os.environ.get("FAKE_MODE", "ok")
    if cmd == "pair":
        emit(event="status", text="Searching 10.48.52.156 for its pairing ports")
        emit(event="need_pin")
        pin = sys.stdin.readline().strip()
        if pin == "1234":
            emit(event="paired", record="REC-1", name="CREW ATV1")
        else:
            emit(event="error", message="PAIRING DID NOT COMPLETE - CHECK THE PIN AND TRY AGAIN")
    elif cmd == "snap":
        if mode == "fail":
            emit(event="error", message="THE APPLE TV DID NOT ANSWER"); sys.exit(2)
        emit(event="connected", tvos="27.2.1", model="AppleTV14,1", name="CREW ATV1")
        j = base64.b64encode(bytes.fromhex("{JPEG.hex()}")).decode()
        for _ in range(3):
            emit(event="frame", jpeg=j, width=640, height=360, ms=2954); time.sleep(0.05)
        sys.stdin.read()          # stop when the controller closes stdin
    elif cmd == "video":
        if mode in ("novideo", "fail"):
            emit(event="error", message="NO DECODER"); sys.exit(1)
        j = base64.b64encode(bytes.fromhex("{JPEG.hex()}")).decode()
        req = args[args.index("--request-size") + 1] if "--request-size" in args else ""
        emit(event="decoder", decoder="videotoolbox-640x360", source="1280x720" if req else "3840x2160", output="640x360")
        emit(event="live", url="", started_s=0.4, source_width=1280 if req else 3840, source_height=720 if req else 2160)
        emit(event="stats", decoder="videotoolbox-640x360", decoded=10, emitted=3, errors=0, decode_ms=2.1, convert_ms=0.4, backlog_max=0)
        for _ in range(4):
            emit(event="frame", jpeg=j, width=640, height=360, live=True); time.sleep(0.05)
        sys.stdin.read()
    elif cmd == "bench":
        emit(event="bench_start", cpus=8, platform="win32", hw=["d3d11va"])
        emit(event="bench", decoder="hevc_av-fullsize", frames=121, fps_achieved=17.0, pictures=120)
        emit(event="bench", decoder="libav-software", frames=121, fps_achieved=75.0, decoded=120, decode_ms=10.0, convert_ms=4.0)
        emit(event="bench", decoder="libav-d3d11va", frames=121, fps_achieved=200.0, decoded=120, decode_ms=3.0, convert_ms=4.0)
    elif cmd == "live":
        port = args[args.index("--port") + 1]
        emit(event="live", url="http://127.0.0.1:" + port + "/", started_s=0.5)
        sys.stdin.read()
''')


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    if sys.platform == "win32":
        pytest.skip("POSIX fake helper")
    exe = tmp_path / "atv-screen-bridge"
    exe.write_text(FAKE)
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("ATVFC_BRIDGE", str(exe))
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "LOG_DIR", tmp_path / "logs")
    return exe


def _ddi(tmp_path, build="27B52", tv=True):
    restore = tmp_path / "dl" / "tvOS_DDI" / "Restore"
    restore.mkdir(parents=True)
    ids = [{"Info": {"DeviceClass": "j255ap", "Variant": "Customer tvOS Developer PDI"}},
           {"Info": {"DeviceClass": "tvoscryptexap", "Variant": "tvOS Customer Developer Disk Image Cryptex"}}] if tv else \
          [{"Info": {"DeviceClass": "d16ap", "Variant": "Customer iOS Developer PDI"}}]
    (restore / "BuildManifest.plist").write_bytes(plistlib.dumps({"ProductBuildVersion": build, "BuildIdentities": ids}))
    (restore / "Image.dmg").write_bytes(b"x" * 10)
    return restore.parent


DEVICE = {"id": 7, "room_name": "Crew 1", "provider": "APPLE_TV", "platform": "tvOS", "ip": "10.48.52.156",
          "screen_config": {"mode": "APPLE_LIVE"}}


def test_missing_helper_is_reported(monkeypatch):
    for k in ("ATVFC_BRIDGE", "ATVFC_BRIDGE_PY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(ab, "helper_command", lambda: None)
    ok, why = ab.available()
    assert not ok and "SCREEN BRIDGE" in why
    caps = ss.source_for_device(DEVICE).get_capabilities()
    assert caps.mode == ss.SourceMode.UNAVAILABLE and "SCREEN BRIDGE" in caps.reason


def test_ddi_checks(tmp_path, bridge):
    good = _ddi(tmp_path)
    assert ab.ddi_info(str(good))["ok"]
    old = ab.ddi_info(str(_ddi(tmp_path / "o", "17C52")))
    assert not old["ok"] and "TOO OLD" in old["reason"]
    ios = ab.ddi_info(str(_ddi(tmp_path / "i", "27B52", tv=False)))
    assert not ios["ok"] and "NOT A TVOS" in ios["reason"]
    assert not ab.ddi_info(str(tmp_path / "nothing"))["ok"]
    info = ab.set_ddi(str(good))                    # copied into the data folder
    assert info["ok"] and str(config.DATA_DIR) in info["path"]
    assert ab.current_ddi()["build"] == "27B52"
    with pytest.raises(ab.BridgeError):
        ab.set_ddi(str(tmp_path / "nothing"))


def test_pairing_with_pin(bridge):
    s = ab.start_pairing(DEVICE)
    for _ in range(100):
        if s.state == "NEED_PIN":
            break
        time.sleep(0.05)
    assert s.state == "NEED_PIN"
    s.send_pin("12-34")                             # digits only are sent
    for _ in range(100):
        if s.state in ("PAIRED", "ERROR"):
            break
        time.sleep(0.05)
    assert s.state == "PAIRED" and s.name == "CREW ATV1"
    assert ab.device_pairing(7)["record"] == "REC-1"
    assert ab.forget_pairing(7) and ab.device_pairing(7) is None


def test_wrong_pin(bridge):
    s = ab.start_pairing(DEVICE)
    for _ in range(100):
        if s.state == "NEED_PIN":
            break
        time.sleep(0.05)
    s.send_pin("9999")
    for _ in range(100):
        if s.state in ("PAIRED", "ERROR"):
            break
        time.sleep(0.05)
    assert s.state == "ERROR" and "PIN" in s.text


def _ready(tmp_path):
    ab.set_ddi(str(_ddi(tmp_path)))
    ab._remember_pairing(7, "REC-1", "10.48.52.156", "CREW ATV1")


def test_capabilities_follow_setup(tmp_path, bridge):
    caps = ss.source_for_device(DEVICE).get_capabilities()
    assert caps.mode == ss.SourceMode.METADATA_ONLY and "PAIR" in caps.reason
    ab._remember_pairing(7, "REC-1", "10.48.52.156", "CREW ATV1")
    monkey_ddi = ss.source_for_device(DEVICE).get_capabilities()
    assert monkey_ddi.mode == ss.SourceMode.UNAVAILABLE and "IMAGE" in monkey_ddi.reason
    ab.set_ddi(str(_ddi(tmp_path)))
    caps = ss.source_for_device(DEVICE).get_capabilities()
    assert caps.has_picture and caps.live_stream and caps.mode == ss.SourceMode.LIVE_STREAM


def test_snap_frames_and_live_url(tmp_path, bridge):
    _ready(tmp_path)
    got, stop = [], threading.Event()
    t = threading.Thread(target=ab.run_snap, args=(DEVICE, got.append, stop, lambda: len(got) < 3), daemon=True)
    t.start(); t.join(10)
    assert len(got) == 3 and got[0][:2] == b"\xff\xd8"
    urls = []
    ab.run_live(DEVICE, urls.append, stop, lambda: not urls)
    assert urls and urls[0].startswith("http://127.0.0.1:")


def test_snap_error_is_raised(tmp_path, bridge, monkeypatch):
    _ready(tmp_path)
    monkeypatch.setenv("FAKE_MODE", "fail")
    with pytest.raises(ab.BridgeError, match="DID NOT ANSWER"):
        ab.run_snap(DEVICE, lambda b: None, threading.Event(), lambda: True)


def _wait(fn, n=200):
    for _ in range(n):
        if fn():
            return True
        time.sleep(0.05)
    return False


def test_source_switches_between_stills_and_live(tmp_path, bridge):
    _ready(tmp_path)
    ab.set_wall_settings(wall_live=False)            # this test is about stills vs the expanded view
    src = ss.source_for_device(DEVICE)
    assert isinstance(src, ss.AppleLiveScreenSource)
    assert src.start(ss.StreamQuality.TILE)
    assert _wait(lambda: src.latest_frame() is not None)
    assert src.get_stream_info()["live"] is False
    src.start(ss.StreamQuality.EXPANDED)            # the expanded view opened: decoded live frames instead of stills
    assert _wait(lambda: src.get_stream_info()["live"])
    info = src.get_stream_info()
    assert info["state"] == "STREAMING" and info["live_url"] == "" and info["stale_after_s"] >= 30
    src.start(ss.StreamQuality.TILE)                # closed again: back to stills
    assert _wait(lambda: not src.get_stream_info()["live"])
    src.stop()


def test_live_falls_back_to_the_viewer_when_decoding_fails(tmp_path, bridge, monkeypatch):
    _ready(tmp_path)
    monkeypatch.setenv("FAKE_MODE", "novideo")
    src = ss.source_for_device(DEVICE)
    src.start(ss.StreamQuality.EXPANDED)
    assert _wait(lambda: src.get_stream_info()["live_url"].startswith("http://127.0.0.1:"))
    src.stop()


def test_mjpeg_pushes_new_frames_and_ends_when_the_view_closes(tmp_path, bridge):
    import asyncio
    from app.api import screensources as api_ss
    _ready(tmp_path)
    dev = dict(DEVICE)
    ss.manager.acquire("expanded:7", dev, ss.StreamQuality.EXPANDED)
    assert _wait(lambda: ss.manager.frame(7) is not None)

    class Req:
        async def is_disconnected(self):
            return False

    async def read_two():
        resp = await api_ss.mjpeg(7, Req())
        it = resp.body_iterator
        first = await it.__anext__()
        ss.manager.release("expanded:7", 7)        # the view closes: the stream must end by itself
        rest = [c async for c in it]
        return first, rest
    first, rest = asyncio.run(asyncio.wait_for(read_two(), 20))
    assert first.startswith(b"--atvfcframe\r\nContent-Type: image/jpeg") and b"\xff\xd8" in first
    assert isinstance(rest, list)
    ss.manager.invalidate(7)


def test_api_status_ddi_and_pairing(env, tmp_path, monkeypatch):
    if sys.platform == "win32":
        pytest.skip("POSIX fake helper")
    from tests.conftest import add_to_fleet
    exe = tmp_path / "atv-screen-bridge"
    exe.write_text(FAKE)
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("ATVFC_BRIDGE", str(exe))
    env.world.add("10.48.52.122", "Cabin", "AA:BB:CC:00:00:01")
    d = add_to_fleet(env, "10.48.52.122", "Cabin", "GENERAL")
    c = env.client
    st = c.get(f"/api/atv-bridge/status?device_id={d['id']}").json()
    assert st["available"] and st["device"]["paired"] is False and not st["ddi"]["ok"]
    r = c.post("/api/atv-bridge/ddi", json={"path": str(tmp_path / "nothing")})
    assert r.status_code == 422
    r = c.post("/api/atv-bridge/ddi", json={"path": str(_ddi(tmp_path))})
    assert r.status_code == 200 and r.json()["ddi"]["build"] == "27B52"
    s = c.post(f"/api/atv-bridge/{d['id']}/pair").json()
    for _ in range(100):
        s = c.get(f"/api/atv-bridge/pair/{s['session']}").json()
        if s["state"] == "NEED_PIN":
            break
        time.sleep(0.05)
    assert s["state"] == "NEED_PIN"
    c.post(f"/api/atv-bridge/pair/{s['session']}/pin", json={"pin": "1234"})
    for _ in range(100):
        s = c.get(f"/api/atv-bridge/pair/{s['session']}").json()
        if s["state"] in ("PAIRED", "ERROR"):
            break
        time.sleep(0.05)
    assert s["state"] == "PAIRED"
    assert c.put(f"/api/screen-sources/{d['id']}", json={"mode": "APPLE_LIVE"}).status_code == 200
    caps = c.get(f"/api/screen-sources/{d['id']}").json()["capabilities"]
    assert caps["has_picture"] and caps["source"] == "apple_live"
    assert c.delete(f"/api/atv-bridge/{d['id']}/pair").json()["removed"] is True


def test_bridge_protocol_matches_helper_source():
    """The controller and the helper agree on the command names, options and events."""
    src = (config.ROOT / "tools" / "atv_screen_bridge" / "bridge.py").read_text(encoding="utf-8")
    for word in ('"pair"', '"snap"', '"video"', '"live"', "--fps", "--host", "--record", "--ddi", "--interval", "--width", "--port", "--log",
                 'emit("need_pin")', 'emit("paired"', 'emit("frame"', 'emit("live"', 'emit("error"'):
        assert word in src, word


def test_live_wall_caps_live_tiles_and_the_rest_are_stills(tmp_path, bridge):
    _ready(tmp_path)
    ab._remember_pairing(8, "REC-2", "10.48.52.157", "CREW ATV2")
    ab.set_wall_settings(wall_live=True, max_live_tiles=1, tile_fps=5, request_small=True)
    a = ss.source_for_device(DEVICE)
    b = ss.source_for_device({**DEVICE, "id": 8, "ip": "10.48.52.157"})
    a.start(ss.StreamQuality.TILE)
    assert _wait(lambda: a.get_stream_info()["live"])
    assert a.get_stream_info()["tile_live"] and a.get_stream_info()["source_size"] == "1280x720"
    b.start(ss.StreamQuality.TILE)
    assert _wait(lambda: b.latest_frame() is not None)
    assert b.get_stream_info()["live"] is False and ab.live_tiles() == [7]
    a.stop()
    assert _wait(lambda: ab.live_tiles() == [])
    b.stop()


def test_wall_settings_are_checked(tmp_path, bridge):
    w = ab.set_wall_settings(max_live_tiles=99, tile_fps=50)
    assert w["max_live_tiles"] == 40 and w["tile_fps"] == 15.0
    assert ab.set_wall_settings(wall_live=False)["wall_live"] is False
    assert not ab.take_live_slot(1)


def test_decoder_is_reported(tmp_path, bridge):
    _ready(tmp_path)
    ab.set_wall_settings(wall_live=True, max_live_tiles=2)
    src = ss.source_for_device(DEVICE)
    src.start(ss.StreamQuality.TILE)
    assert _wait(lambda: src.get_stream_info()["decode"].get("decode_ms") == 2.1)
    info = src.get_stream_info()
    assert info["decoder"].startswith("videotoolbox") and info["gpu"] is True
    src.stop()


def test_speed_test_suggests_live_tiles(bridge):
    r = ab.bench()
    assert r["best"] == "libav-d3d11va" and r["hardware"] is True and r["cpus"] == 8
    assert 12 <= r["suggested_live_tiles"] <= 40
    assert ab.hardware_decoder("libav-software") is False and ab.hardware_decoder("videotoolbox-640x360") is True


def test_shared_pairing_from_before_0192_asks_the_older_device_to_pair_again(tmp_path, bridge):
    """Two Apple TVs were saved under the same record "unknown": the later pairing replaced the earlier one."""
    ab.set_ddi(str(_ddi(tmp_path)))
    data = ab.load_settings()
    data["devices"] = {"44": {"record": "unknown", "host": "10.48.52.156", "paired_at": "2026-12-20T08:42:39"},
                       "36": {"record": "unknown", "host": "10.48.52.121", "paired_at": "2026-12-20T10:06:01"}}
    ab._save_settings(data)
    assert ab.pairing_replaced(44) and not ab.pairing_replaced(36)
    ok, why = ab.ready({**DEVICE, "id": 44, "ip": "10.48.52.156"})
    assert not ok and "AGAIN" in why
    assert ab.ready({**DEVICE, "id": 36, "ip": "10.48.52.121"})[0]
    ab._remember_pairing(44, "atv-1234", "10.48.52.156", "CREW ATV1")      # paired again with its own name
    assert not ab.pairing_replaced(44) and not ab.pairing_replaced(36)


def test_bridge_gives_every_pairing_its_own_name():
    src = (config.ROOT / "tools" / "atv_screen_bridge" / "bridge.py").read_text(encoding="utf-8")
    assert 'or "unknown"' not in src and 'own_id = f"atv-{uuid.uuid4().hex[:16]}"' in src
    assert "REFUSED THIS COMPUTER'S PAIRING" in src
