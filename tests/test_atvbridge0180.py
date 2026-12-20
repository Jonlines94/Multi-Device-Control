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


def test_source_switches_between_stills_and_live(tmp_path, bridge):
    _ready(tmp_path)
    src = ss.source_for_device(DEVICE)
    assert isinstance(src, ss.AppleLiveScreenSource)
    assert src.start(ss.StreamQuality.TILE)
    for _ in range(100):
        if src.latest_frame() is not None:
            break
        time.sleep(0.05)
    assert src.latest_frame() is not None and src.get_stream_info()["live_url"] == ""
    src.start(ss.StreamQuality.EXPANDED)            # the expanded view opened: live picture instead of stills
    for _ in range(100):
        if src.get_stream_info()["live_url"]:
            break
        time.sleep(0.05)
    info = src.get_stream_info()
    assert info["live_url"].startswith("http://127.0.0.1:") and info["stale_after_s"] >= 30
    src.stop()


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
    for word in ('"pair"', '"snap"', '"live"', "--host", "--record", "--ddi", "--interval", "--width", "--port", "--log",
                 'emit("need_pin")', 'emit("paired"', 'emit("frame"', 'emit("live"', 'emit("error"'):
        assert word in src, word
