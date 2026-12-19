"""0.17.0 Mac AirPlay screen (the QuickTime method). A fake `atv-capture` stands in for the native helper."""
import os
import stat
import struct
import sys
import textwrap
import threading
import time

import pytest

from app.services import mac_airplay as ma
from app.services import network_video as nv

# minimal JPEG with a SOF0 header saying 3840 x 2160 (enough for the controller's size reader)
JPEG = (bytes.fromhex("ffd8") + bytes.fromhex("ffc0") + bytes.fromhex("0011") + b"\x08" + (2160).to_bytes(2, "big")
        + (3840).to_bytes(2, "big") + b"\x03" + b"\x01\x22\x00\x02\x11\x01\x03\x11\x01" + b"\x00" * 4000
        + bytes.fromhex("ffd9"))

FAKE = textwrap.dedent(f'''\
    #!{sys.executable}
    import json, struct, sys, time
    cmd = sys.argv[1]
    mode = __import__("os").environ.get("FAKE_MODE", "ok")
    if cmd == "list":
        devs = [{{"id": "cam-1", "name": "FaceTime HD Camera", "model": "UVC", "apple_tv_like": False}}]
        if mode != "no_atv":
            devs.append({{"id": "atv-77", "name": "Owner Saloon", "model": "AppleTV14,1", "apple_tv_like": True}})
        print(json.dumps({{"ok": True, "screen_capture_switch": True, "devices": devs}}))
    elif cmd == "capture":
        if mode == "denied":
            print(json.dumps({{"ok": False, "error": "PERMISSION_DENIED", "message": "Camera access is off for this app."}}))
            sys.exit(1)
        out = sys.argv[sys.argv.index("--out") + 1]
        open(out, "wb").write(bytes.fromhex("{JPEG.hex()}"))
        print(json.dumps({{"ok": True, "name": "Owner Saloon", "first_frame_ms": 640, "frames": 90, "fps": 30.0,
                          "width": 3840, "height": 2160, "jpeg_bytes": {len(JPEG)}}}))
    elif cmd == "stream":
        j = bytes.fromhex("{JPEG.hex()}")
        for _ in range(5):
            sys.stdout.buffer.write(struct.pack(">I", len(j)) + j); sys.stdout.buffer.flush(); time.sleep(0.05)
        time.sleep(30)
''')


@pytest.fixture
def fake_helper(tmp_path, monkeypatch):
    if sys.platform == "win32":
        pytest.skip("POSIX fake helper")
    exe = tmp_path / "atv-capture"
    exe.write_text(FAKE)
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("ATVFC_ATVCAPTURE", str(exe))
    return exe


DEVICE = {"id": 1, "room_name": "Saloon", "atv_name": "Owner Saloon", "provider": "APPLE_TV", "platform": "tvOS"}


def test_not_available_without_mac_or_helper(monkeypatch):
    monkeypatch.delenv("ATVFC_ATVCAPTURE", raising=False)
    if sys.platform != "darwin":
        ok, why = ma.available()
        assert not ok and "MAC" in why


def test_match_by_name_then_only_apple_tv():
    srcs = [{"id": "a", "name": "FaceTime HD Camera", "apple_tv_like": False},
            {"id": "b", "name": "Owner Saloon", "apple_tv_like": True},
            {"id": "c", "name": "Crew Mess", "apple_tv_like": True}]
    assert ma.match_source(srcs, DEVICE)["id"] == "b"
    assert ma.match_source(srcs, {"atv_name": "crew-mess"})["id"] == "c"          # punctuation/case ignored
    assert ma.match_source(srcs, {"atv_name": "Gym"}) is None                      # two Apple TVs: never guess
    one = [srcs[0], srcs[2]]
    hit = ma.match_source(one, {"atv_name": "Gym"})
    assert hit["id"] == "c" and hit["matched_by"] == "only_apple_tv"


def test_list_and_capture(fake_helper):
    srcs = ma.list_sources(wait=0.1)
    assert [s["id"] for s in srcs] == ["cam-1", "atv-77"]
    stats, jpeg = ma.capture_sample("atv-77", seconds=0.1)
    assert stats["fps"] == 30.0 and stats["width"] == 3840 and jpeg == JPEG


def test_capture_permission_message_is_passed_on(fake_helper, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "denied")
    with pytest.raises(ma.AirPlayError, match="Camera access"):
        ma.capture_sample("atv-77", seconds=0.1)


def test_read_frames_protocol():
    import io
    buf = io.BytesIO(struct.pack(">I", len(JPEG)) + JPEG + struct.pack(">I", 3) + b"abc")
    assert list(ma.read_frames(buf)) == [JPEG, b"abc"]
    with pytest.raises(ma.AirPlayError):
        list(ma.read_frames(io.BytesIO(struct.pack(">I", 0))))


def test_stream_publishes_frames_and_stops(fake_helper):
    got, stop = [], threading.Event()

    def publish(data):
        got.append(data)
        if len(got) >= 3:
            stop.set()
    t0 = time.time()
    ma.stream("atv-77", 10, 640, publish, stop)
    assert len(got) >= 3 and got[0] == JPEG and time.time() - t0 < 10


def test_lab_method_reports_frame_and_fps(fake_helper, monkeypatch):
    from app.services import screen_lab
    lab = screen_lab.Lab()
    res = lab.run(DEVICE, "apple.mac_airplay", {"wait": 0.1, "seconds": 0.1})
    assert res["status"] == "FRAME_RECEIVED", res["detail"]
    assert res["fps"] == 30.0 and res["first_frame_ms"] == 640 and "Owner Saloon" in res["detail"]
    assert res["resolution"] == "3840x2160"


def test_lab_method_explains_missing_apple_tv(fake_helper, monkeypatch):
    from app.services import screen_lab
    monkeypatch.setenv("FAKE_MODE", "no_atv")
    res = screen_lab.Lab().run(DEVICE, "apple.mac_airplay", {"wait": 0.1})
    assert res["status"] == "FAIL" and "NOT LISTED" in res["detail"] and "QuickTime" in res["detail"]


def test_screen_source_mode_selects_mac_airplay(fake_helper):
    from app.services import screen_source as ss
    dev = dict(DEVICE, screen_config={"mode": "MAC_AIRPLAY"})
    src = ss.source_for_device(dev)
    assert isinstance(src, ss.MacAirPlayScreenSource)
    assert src.get_capabilities().mode == ss.SourceMode.LIVE_STREAM
    from app.database import screen_source_store
    assert "MAC_AIRPLAY" in screen_source_store.MODES
