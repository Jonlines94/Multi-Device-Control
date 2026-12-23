"""0.27.0: Google TV screen view over ADB wireless debugging - pair on Wi-Fi, switch to the fixed port 5555, read
the screen over the cable; opt-in per TV (unpaired Google TVs stay exactly as before)."""
import json
import os
import shutil
import sys
import threading
from pathlib import Path

import pytest

from app import config
from app.services import google_adb as ga
from app.services import network_video as nv
from app.services import screen_source as ss

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the fake adb is a POSIX script")
FAKE = Path(__file__).parent / "fakes" / "fake_adb.py"
ETH, WIFI = "10.20.0.31", "10.30.0.77"


@pytest.fixture()
def adb(tmp_path, monkeypatch):
    state = tmp_path / "adb.json"
    st = {"code": "123456", "tls": {f"{WIFI}:41234": True}, "classic": [], "eth_ip": ETH}
    state.write_text(json.dumps(st))
    png = tmp_path / "s.png"
    ff = nv.find_ffmpeg()
    if not ff:
        pytest.skip("ffmpeg needed")
    import subprocess
    subprocess.run([ff, "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=1280x720", "-frames:v", "1", str(png)], check=True)
    monkeypatch.setenv("ATVFC_ADB", str(FAKE))
    monkeypatch.setenv("FAKE_ADB_STATE", str(state))
    monkeypatch.setenv("FAKE_ADB_PNG", str(png))
    monkeypatch.setenv("FAKE_ADB_FFMPEG", ff)
    monkeypatch.setattr(ga, "scan_ports", lambda host: [41234] if host == WIFI else [])
    monkeypatch.setattr(ga.time, "sleep", lambda s: None)
    (Path(config.DATA_DIR) / ga.SETTINGS_FILE).unlink(missing_ok=True)

    class A:
        def get(self):
            return json.loads(state.read_text())

        def put(self, **kw):
            d = self.get(); d.update(kw); state.write_text(json.dumps(d))
    yield A()
    (Path(config.DATA_DIR) / ga.SETTINGS_FILE).unlink(missing_ok=True)


TV = {"id": 41, "provider": "ANDROID_TV", "ip": ETH, "room_name": "CREW GTV1"}


def test_finds_adb_and_reports_version(adb):
    st = ga.adb_status()
    assert st["available"] and st["version"] == "1.0.41"


def test_pair_on_wifi_then_switches_to_port_5555_on_the_cable(adb):
    res = ga.pair(TV, 37001, "123 456", connect_port=41234, wifi_ip=WIFI)
    assert res["ok"] and res["fixed_port"] and res["serial"] == f"{ETH}:5555"
    log = adb.get()["log"]
    assert f"pair {WIFI}:37001 123456" in log and any(x.endswith("tcpip 5555") for x in log)
    rec = ga.device_pairing(41)
    assert rec["fixed_port"] and rec["wifi_ip"] == WIFI and rec["paired_at"]
    assert ga.ready(TV) == (True, "")


def test_wrong_code_is_explained(adb):
    with pytest.raises(ga.AdbError, match="REFUSED THE CODE"):
        ga.pair(TV, 37001, "999999", wifi_ip=WIFI)
    with pytest.raises(ga.AdbError, match="6 DIGITS"):
        ga.pair(TV, 37001, "12345", wifi_ip=WIFI)
    assert not ga.device_pairing(41)


def test_after_a_restart_the_wireless_port_is_found_and_5555_reopened(adb):
    ga.pair(TV, 37001, "123456", connect_port=41234, wifi_ip=WIFI)
    adb.put(classic=[], connected=[])                    # the TV restarted: 5555 closed again
    serial = ga.connect(TV)                              # scan finds 41234 on the Wi-Fi address, re-runs tcpip
    assert serial == f"{ETH}:5555"


def test_explains_when_nothing_answers(adb):
    ga.pair(TV, 37001, "123456", connect_port=41234, wifi_ip=WIFI)
    adb.put(classic=[], connected=[], tls={})           # restarted and wireless debugging off
    with pytest.raises(ga.AdbError, match="FIXED PORT CLOSES"):
        ga.connect(TV)


def test_still_picture_is_a_jpeg(adb):
    ga.pair(TV, 37001, "123456", connect_port=41234, wifi_ip=WIFI)
    jpg = ga.snap(TV, 320)
    assert jpg[:2] == b"\xff\xd8"
    w, h, mime = nv.image_size(jpg)
    assert (w, mime) == (320, "image/jpeg")


def test_live_picture_restarts_when_screenrecord_ends(adb, monkeypatch):
    ga.pair(TV, 37001, "123456", connect_port=41234, wifi_ip=WIFI)
    monkeypatch.setenv("FAKE_ADB_SECONDS", "1")
    stop, restarts, frames = threading.Event(), [], []
    for f in ga.iter_live(TV, 5.0, 320, stop, on_restart=restarts.append):
        frames.append(f)
        if restarts and len(frames) > 8:
            break
    assert frames[0][:2] == b"\xff\xd8" and restarts, "screenrecord's end must start a new run"


def test_live_commands_ask_for_h264_on_stdout_and_hide_windows():
    rec, dec = ga.live_commands("adb", "ffmpeg", "1.2.3.4:5555", 6, 640, (1280, 720), 2_000_000)
    assert rec[3:5] == ["exec-out", "screenrecord"] and "--output-format=h264" in rec and rec[-1] == "-"
    assert "--time-limit=180" in rec and dec[dec.index("-f") + 1] == "h264"


def test_auto_uses_screen_view_only_for_paired_google_tvs(adb):
    assert type(ss.source_for_device(dict(TV))).__name__ != "GoogleAdbScreenSource"
    ga.pair(TV, 37001, "123456", connect_port=41234, wifi_ip=WIFI)
    src = ss.source_for_device(dict(TV))
    assert isinstance(src, ss.GoogleAdbScreenSource)
    assert src.get_capabilities().live_stream
    apple = {"id": 9, "provider": "APPLE_TV", "ip": "10.0.0.9", "screen_config": {"mode": "GOOGLE_ADB"}}
    assert "GOOGLE TV DEVICES ONLY" in ss.source_for_device(apple).get_capabilities().reason


def test_without_adb_the_tv_is_told_how_to_fix_it(monkeypatch):
    monkeypatch.setattr(ga, "find_adb", lambda: None)
    ok, why = ga.ready(TV)
    assert not ok and "INSTALL ADB" in why


def test_api_lists_google_tvs_and_pairs(env, adb, monkeypatch):
    from test_android import add_tv
    d = add_tv(env, ip=ETH)
    r = env.client.get("/api/google-adb/devices").json()
    row = next(x for x in r["devices"] if x["id"] == d["id"])
    assert r["adb"] and row["state"] == "NOT_PAIRED"
    r = env.client.post(f"/api/google-adb/{d['id']}/pair", json={"pair_port": 37001, "code": "123456", "wifi_ip": WIFI})
    assert r.status_code == 200, r.text and r.json()["fixed_port"]
    row = next(x for x in env.client.get("/api/google-adb/devices").json()["devices"] if x["id"] == d["id"])
    assert row["state"] == "READY" and row["fixed_port"]
    img = env.client.post(f"/api/google-adb/{d['id']}/test").json()["image"]
    assert img.startswith("data:image/jpeg;base64,")
    bad = env.client.post(f"/api/google-adb/{d['id']}/pair", json={"pair_port": 1, "code": "000000"})
    assert bad.status_code == 409
    assert env.client.delete(f"/api/google-adb/{d['id']}/pair").json()["removed"]


def test_usb_debugging_route_connects_on_5555_with_no_pairing(adb):
    adb.put(paired=True, classic=[ETH])                  # USB debugging on: adbd already listens on the cable
    assert ga.connect(TV) == f"{ETH}:5555"
    assert ga.device_pairing(41)["fixed_port"] and ga.ready(TV)[0]


def test_usb_debugging_asks_for_approval_first(adb, monkeypatch):
    adb.put(classic=[ETH])                               # not yet allowed on the TV
    monkeypatch.setattr(ga, "_try_connect", lambda h, p: (_ for _ in ()).throw(ga.NeedsApproval(ga.APPROVE)) if p == 5555 else False)
    with pytest.raises(ga.NeedsApproval, match="ALLOW USB DEBUGGING"):
        ga.connect(TV)


def test_unpaired_tv_without_usb_debugging_does_not_scan(adb, monkeypatch):
    monkeypatch.setattr(ga, "scan_ports", lambda h: pytest.fail("must not scan an unpaired TV"))
    with pytest.raises(ga.AdbError, match="TURN ON USB DEBUGGING"):
        ga.connect(TV)


def test_bundled_adb_is_found_next_to_the_exe_and_inside_the_mac_app(tmp_path, monkeypatch):
    monkeypatch.delenv("ATVFC_ADB", raising=False)
    exe = "adb.exe" if os.name == "nt" else "adb"
    win = tmp_path / "win"; (win / "platform-tools").mkdir(parents=True)
    (win / "platform-tools" / exe).write_text("x")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(win / "StreamingDeviceFleetController.exe"))
    assert ga.find_adb() == str(win / "platform-tools" / exe) and ga.bundled()
    app = tmp_path / "X.app" / "Contents"; (app / "MacOS").mkdir(parents=True); (app / "Resources" / "platform-tools").mkdir(parents=True)
    (app / "Resources" / "platform-tools" / exe).write_text("x")
    monkeypatch.setattr(sys, "executable", str(app / "MacOS" / "StreamingDeviceFleetController"))
    assert ga.find_adb() == str(app / "Resources" / "platform-tools" / exe)


def test_our_adb_uses_its_own_server_port():
    assert ga.adb_env()["ANDROID_ADB_SERVER_PORT"] == ga.ADB_SERVER_PORT != "5037"


def test_release_builds_bundle_googles_adb():
    wf = (Path(__file__).resolve().parent.parent / ".github/workflows/release.yml").read_text(encoding="utf-8")
    assert "platform-tools-latest-windows.zip" in wf and "platform-tools-latest-darwin.zip" in wf
    assert wf.index("Bundle Google's adb (Android SDK Platform-Tools) inside the app") < wf.index("put it inside the app")


def test_low_latency_decode_never_waits_for_the_next_frame():
    rec, dec = ga.live_commands("adb", "ffmpeg", "1.2.3.4:5555", 6, 640, (1280, 720), 2_000_000)
    vf = dec[dec.index("-vf") + 1]
    assert "fps=" not in vf and dec[dec.index("-threads") + 1] == "1" and "-flush_packets" in dec


def test_latest_frame_caps_the_rate_but_always_ends_on_the_newest_picture():
    g = ga.LatestFrame(5)                        # one picture per 0.2 s
    assert g.feed(b"a", 0.0) == b"a"
    assert g.feed(b"b", 0.05) is None and g.feed(b"c", 0.1) is None
    assert g.due(0.15) is None
    assert g.due(0.2) == b"c"                    # the held frame is the newest one, shown on time
    assert g.due(0.5) is None                    # nothing more to show


@pytest.fixture()
def scrcpy(adb, tmp_path, monkeypatch):
    jar = tmp_path / "scrcpy-server"; jar.write_bytes(b"jar")
    monkeypatch.setenv("ATVFC_SCRCPY_SERVER", str(jar))
    monkeypatch.setenv("ATVFC_SCRCPY_VERSION", "3.3.4")
    ga._pushed.clear()
    return adb


def test_scrcpy_server_streams_live_with_steady_frames(scrcpy, monkeypatch):
    ga.pair(TV, 37001, "123456", connect_port=41234, wifi_ip=WIFI)
    monkeypatch.setenv("FAKE_ADB_SECONDS", "3")
    stop, frames, methods = threading.Event(), [], []
    import time as _t
    t0 = _t.monotonic()
    for f in ga.iter_live_best(TV, 6, 320, stop, on_method=methods.append):
        frames.append(_t.monotonic() - t0)
        if len(frames) >= 20:
            break
    stop.set()
    st = scrcpy.get()
    assert methods[0] == "scrcpy" and st["pushed"] == ga.SCRCPY_REMOTE
    args = st["scrcpy_args"]
    assert "send_frame_meta=true" in args and "tunnel_forward=true" in args and "audio=false" in args and "control=false" in args
    assert "3.3.4" in args and any(x.startswith("max_fps=") for x in args)
    gaps = [b - a for a, b in zip(frames[1:], frames[2:])]
    assert max(gaps) < 0.5, f"frames must keep flowing ({max(gaps):.2f} s gap)"


def test_falls_back_to_screenrecord_when_scrcpy_cannot_start(scrcpy, monkeypatch):
    ga.pair(TV, 37001, "123456", connect_port=41234, wifi_ip=WIFI)
    scrcpy.put(scrcpy_fail=True)
    stop, methods = threading.Event(), []
    f = next(ga.iter_live_best(TV, 6, 320, stop, on_method=methods.append))
    stop.set()
    assert f[:2] == b"\xff\xd8" and methods[0] == "scrcpy" and methods[1].startswith("screenrecord:")
    assert "SCREEN SERVER DID NOT START" in methods[1] and "LIVE TEST" in methods[1]
    assert scrcpy.get()["variants_tried"] == list(ga.LIVE_VARIANTS)


def test_bundled_scrcpy_server_sits_next_to_adb(tmp_path, monkeypatch):
    monkeypatch.delenv("ATVFC_SCRCPY_SERVER", raising=False)
    d = tmp_path / "platform-tools"; d.mkdir()
    (d / "adb").write_text("x"); (d / "scrcpy-server").write_bytes(b"j"); (d / "scrcpy-server.version").write_text("3.3.4\n")
    monkeypatch.setattr(ga, "find_adb", lambda: str(d / "adb"))
    assert ga.scrcpy_server() == (str(d / "scrcpy-server"), "3.3.4")
    (d / "scrcpy-server.version").write_text("garbage")
    assert ga.scrcpy_server() is None


def test_scrcpy_waits_for_a_slow_encoder_instead_of_hanging_up(scrcpy, monkeypatch):
    """0.27.3 bug: the app hung up when the first picture took over 1.5 s, which killed the server (one video
    connection only) and fell back to screenrecord."""
    ga.pair(TV, 37001, "123456", connect_port=41234, wifi_ip=WIFI)
    monkeypatch.setenv("FAKE_SCRCPY_DELAY", "3.5")
    monkeypatch.setenv("FAKE_ADB_SECONDS", "2")
    stop, methods = threading.Event(), []
    f = next(ga.iter_live_best(TV, 6, 320, stop, on_method=methods.append))
    stop.set()
    assert f[:2] == b"\xff\xd8" and methods == ["scrcpy"]


def test_a_tv_that_aborts_one_start_method_gets_the_next_and_it_is_remembered(scrcpy, monkeypatch):
    """The Google TV Streamer printed 'Aborted' for the first start method (0.27.4): the next one is tried."""
    ga.pair(TV, 37001, "123456", connect_port=41234, wifi_ip=WIFI)
    scrcpy.put(abort_variants=["framed", "args"])
    stop, methods = threading.Event(), []
    f = next(ga.iter_live_best(TV, 6, 320, stop, on_method=methods.append))
    stop.set()
    assert f[:2] == b"\xff\xd8" and "screenrecord" not in " ".join(methods)
    assert scrcpy.get()["variants_tried"][:3] == ["framed", "args", "quoted"]
    assert ga.device_pairing(41)["live_variant"] == "quoted"
    assert ga._variant_order(TV)[0] == "quoted"          # next time it starts with what worked


def test_quoted_start_is_one_shell_line_with_nohup():
    cmd = ga.scrcpy_commands("adb", "s", "5.1", "0abc", 1280, 20, 3000000, "quoted")
    assert len(cmd) == 5 and cmd[4].startswith("CLASSPATH=") and " nohup app_process / com.genymobile.scrcpy.Server 5.1 " in cmd[4]
    m = ga.scrcpy_commands("adb", "s", "5.1", "0abc", 1280, 20, 3000000, "minimal")[4]
    assert "max_fps" not in m and "video_codec" not in m and "raw_stream=true" in m


def test_live_test_reports_each_method_and_the_tv_log_when_all_fail(scrcpy, env):
    ga.pair(TV, 37001, "123456", connect_port=41234, wifi_ip=WIFI)
    scrcpy.put(scrcpy_fail=True)
    r = ga.live_test(TV)
    assert r["result"] == "THE SCREEN SERVER DID NOT START"
    assert [a["method"] for a in r["attempts"]] == list(ga.LIVE_VARIANTS)
    assert all("Aborted" in a["output"] for a in r["attempts"])
    assert "SIGABRT" in r["tv_log"] and "unrelated" not in r["tv_log"]
    assert r["ro.product.model"] == "Google TV Streamer" and r["server"]["version"] == "3.3.4"


def test_live_test_says_works_and_stops_at_the_first_good_method(scrcpy, monkeypatch):
    ga.pair(TV, 37001, "123456", connect_port=41234, wifi_ip=WIFI)
    monkeypatch.setattr(ga, "tune_live", lambda d, v: {"timings": [], "chosen": None, "delay_s": None})
    r = ga.live_test(TV)
    assert r["result"].startswith("WORKS (framed") and len(r["attempts"]) == 1 and r["attempts"][0]["pictures"] > 5


def test_second_session_still_starts_with_the_fast_method(scrcpy):
    """0.27.4 'Aborted': the server file was gone after the first session (scrcpy's clean-up) but the app thought
    it was still on the TV. Now: no clean-up, and the file is checked before every start."""
    ga.pair(TV, 37001, "123456", connect_port=41234, wifi_ip=WIFI)
    for _ in range(2):
        stop = threading.Event()
        next(ga.iter_live_scrcpy(TV, 320, stop, variant="args"))
        stop.set()
    assert scrcpy.get()["variants_tried"] == ["args", "args"]
    scrcpy.put(on_tv=False)                               # someone cleared the TV's temp folder
    stop = threading.Event()
    assert next(ga.iter_live_scrcpy(TV, 320, stop, variant="args"))[:2] == b"\xff\xd8"
    stop.set()
    assert "cleanup=false" in scrcpy.get()["scrcpy_args"]


def _nal(t, first_mb_zero=True, body=b"\x11\x22"):
    return b"\x00\x00\x00\x01" + bytes([0x60 | t]) + (b"\x80" if first_mb_zero else b"\x00") + body


def test_annexb_splitter_makes_whole_frames_with_parameter_sets_on_the_idr():
    sp = ga.AnnexBFrames()
    stream = _nal(7) + _nal(8) + _nal(5) + _nal(1) + _nal(1, first_mb_zero=False) + _nal(1) + _nal(7) + _nal(1)
    frames = []
    for i in range(0, len(stream), 3):                  # arrives in tiny pieces
        frames += sp.feed(stream[i:i + 3])
    assert [idr for idr, _ in frames] == [True, False, False]
    assert frames[0][1].count(b"\x00\x00\x00\x01") == 3     # SPS + PPS + IDR slice together
    assert frames[1][1].count(b"\x00\x00\x00\x01") == 2     # a picture of two slices stays one frame


def test_live_queue_jumps_to_the_newest_full_picture_when_behind():
    q = ga.LiveQueue(max_wait=0.35)
    for i, idr in enumerate([True, False, False, True, False, False]):
        q.put(idr, bytes([i]), now=0.0)
    assert q.get(now=0.1) == b"\x00"                    # not behind: in order
    assert q.get(now=1.0) == b"\x03"                    # behind: skip to the newest IDR (frames 1, 2 dropped)
    assert q.skipped == 2 and q.get(now=1.0) == b"\x04"


def test_live_queue_never_breaks_the_picture_when_no_full_picture_is_waiting():
    q = ga.LiveQueue(max_wait=0.35)
    for i in range(3):
        q.put(False, bytes([i]), now=0.0)
    assert [q.get(now=1.0) for _ in range(3)] == [b"\x00", b"\x01", b"\x02"] and q.skipped == 0
    q.put(False, b"\x09", now=1.0)
    q.put(True, b"\x0a", now=1.0)                       # a full picture is waiting: jump to it
    assert q.get(now=2.0) == b"\x0a" and q.skipped == 1


def test_a_slow_computer_never_builds_up_a_delay(scrcpy, monkeypatch, tmp_path):
    """0.27.6 report: about 4 s behind the TV. A computer showing 20 pictures a second of a 30 per second stream
    fell further behind every second (about 2.3 s after 7 s); now it skips ahead and stays live."""
    ga.pair(TV, 37001, "123456", connect_port=41234, wifi_ip=WIFI)
    fb = tmp_path / "first-byte"
    monkeypatch.setenv("FAKE_ADB_SECONDS", "10")
    monkeypatch.setenv("FAKE_FIRST_BYTE_FILE", str(fb))
    stop, stats, n, pause = threading.Event(), {}, 0, threading.Event()
    import time as _t
    t0 = None
    for _f in ga.iter_live_scrcpy(TV, 640, stop, expanded=True, max_fps=30, stats=stats):
        t0 = t0 or _t.monotonic()
        n += 1
        pause.wait(1 / 20)            # (time.sleep is stubbed out by the fixture)
        if _t.monotonic() - t0 > 7:
            break
    now = _t.time()
    stop.set()
    skipped = stats["queue"].skipped + stats.get("skipped_out", 0)
    behind = ((now - float(fb.read_text())) * 30 - (n + skipped)) / 30    # frames the TV sent but we neither showed nor skipped
    assert behind < 1.2, f"{behind:.2f} s behind the TV"


def test_encoder_asks_for_a_full_picture_every_second():
    cmd = ga.scrcpy_commands("adb", "s", "5.1", "0abc", 1280, 30, 6000000, "args")
    assert "video_codec_options=i-frame-interval:int=1,priority:int=0" in cmd


def test_framed_stream_is_the_default_and_frames_are_complete(scrcpy):
    ga.pair(TV, 37001, "123456", connect_port=41234, wifi_ip=WIFI)
    stop, methods = threading.Event(), []
    f = next(ga.iter_live_best(TV, 6, 320, stop, on_method=methods.append))
    stop.set()
    st = scrcpy.get()
    assert f[:2] == b"\xff\xd8" and st["variants_tried"][0] == "framed"
    args = st["scrcpy_args"]
    assert "send_frame_meta=true" in args and "raw_stream=true" not in args and "send_dummy_byte=false" in args


def test_a_server_that_does_not_frame_falls_back_to_the_raw_stream(scrcpy):
    """If this scrcpy version does not frame (unknown option names), the plain stream is used - no slow fallback."""
    ga.pair(TV, 37001, "123456", connect_port=41234, wifi_ip=WIFI)
    scrcpy.put(framed_unsupported=True)           # the server ignores the framing and sends raw H.264
    stop, methods = threading.Event(), []
    f = next(ga.iter_live_best(TV, 6, 320, stop, on_method=methods.append))
    stop.set()
    assert f[:2] == b"\xff\xd8" and "screenrecord" not in " ".join(methods)
    assert scrcpy.get()["variants_tried"][:2] == ["framed", "args"]


def test_framed_packets_join_codec_config_to_the_next_frame():
    fp = ga.FramedPackets()
    pkt = lambda flags, d: flags.to_bytes(8, "big") + len(d).to_bytes(4, "big") + d     # noqa: E731
    data = pkt(1 << 63, b"SPSPPS") + pkt(1 << 62, b"IDR") + pkt(0, b"P1")
    out = []
    for i in range(0, len(data), 5):
        out += fp.feed(data[i:i + 5])
    assert out == [(True, b"SPSPPSIDR"), (False, b"P1")]
    with pytest.raises(ValueError):
        ga.FramedPackets().feed(b"\x00\x00\x00\x01\x67" + b"x" * 20)   # raw H.264 is not framed


def test_delay_is_found_by_matching_a_still_from_the_tv(tmp_path):
    """The still taken on the TV is frame 12 of a moving picture; it arrived 1.4 s after the still was taken."""
    import subprocess
    ff = nv.find_ffmpeg()
    if not ff:
        pytest.skip("ffmpeg needed")
    r = subprocess.run([ff, "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=10", "-frames:v", "30",
                        "-f", "image2pipe", "-c:v", "mjpeg", "-"], capture_output=True, check=True)
    jpgs, buf = [], r.stdout
    while True:
        a = buf.find(nv.SOI); b = buf.find(nv.EOI, a + 2)
        if a < 0 or b < 0:
            break
        jpgs.append(buf[a:b + 2]); buf = buf[b + 2:]
    png = subprocess.run([ff, "-loglevel", "error", "-f", "image2pipe", "-c:v", "mjpeg", "-i", "-", "-f", "image2pipe",
                          "-c:v", "png", "-"], input=jpgs[12], capture_output=True, check=True).stdout
    t_cap = 100.0
    frames = [(t_cap - 0.4 + i * 0.15, j) for i, j in enumerate(jpgs)]       # frame 12 arrives at t_cap + 1.4
    delay, note = ga.match_delay(ff, t_cap, frames, png)
    assert note is None and delay == pytest.approx(1.4, abs=0.01)
    still = [(t_cap + i * 0.1, jpgs[0]) for i in range(10)]                    # nothing moving: cannot be timed
    assert ga.match_delay(ff, t_cap, still, png)[1].startswith("THE SCREEN IS TOO STILL")


# ----------------------------------------------------------------- 0.27.10: typing over the ADB link -----

def _lines(adb, n, timeout=5.0):
    import time as _t
    end = _t.monotonic() + timeout
    while _t.monotonic() < end:
        got = adb.get().get("shell_lines", [])
        if len(got) >= n:
            return got
        threading.Event().wait(0.05)
    return adb.get().get("shell_lines", [])


def _paired_tv(env, adb):
    from test_android import add_tv
    d = add_tv(env, ip=ETH)
    r = env.client.post(f"/api/google-adb/{d['id']}/pair", json={"pair_port": 37001, "code": "123456", "wifi_ip": WIFI})
    assert r.status_code == 200, r.text
    return d


def test_google_tv_with_screen_view_types_over_adb(env, adb):
    """0.27.9 report: the Streamer took no text by any Remote v2 method. A Google TV set up for screen view types
    with Android's own `input text` over its ADB link instead."""
    d = _paired_tv(env, adb)
    body = {"device_id": d["id"], "expected_ip": d["ip"], "source": "typed"}
    r = env.client.post("/api/text/send", json={**body, "text": "hello world"}).json()
    assert r["ok"] and r["via"] == "adb", r
    r = env.client.post("/api/text/send", json={**body, "text": "it's 100%"}).json()
    assert r["ok"]
    assert _lines(adb, 4)[:4] == ["input text 'hello%sworld'", "input text 'it'", "input keyevent 75", "input text 's%s100%'"]
    st = env.client.get(f"/api/text/{d['id']}/status?probe=false").json()
    assert st["via"] == "adb" and st["ime_ready"] is True and st["readiness"] == "READY"


def test_google_tv_backspace_and_clear_over_adb(env, adb):
    d = _paired_tv(env, adb)
    ids = {"device_id": d["id"], "expected_ip": d["ip"]}
    assert env.client.post("/api/text/key", json={**ids, "key": "backspace", "count": 3}).json()["via"] == "adb"
    assert env.client.post("/api/text/clear", json=ids).json()["ok"]
    got = _lines(adb, 2)[:2]
    assert got[0] == "input keyevent 67 67 67"
    assert got[1].startswith("input keyevent 123 67 ") and got[1].count(" 67") == ga.CLEAR_PRESSES   # end, then Delete enough to empty it


def test_text_adb_cannot_type_goes_the_old_way_and_unpaired_tvs_are_unchanged(env, adb):
    from test_android import add_tv
    d = _paired_tv(env, adb)
    r = env.client.post("/api/text/send", json={"device_id": d["id"], "expected_ip": d["ip"], "text": "café", "source": "typed"}).json()
    assert r.get("via") != "adb"                         # `input text` is ASCII only: the Remote v2 keyboard is used
    other = add_tv(env, ip="10.20.0.99", mac="AA:BB:CC:00:00:99")
    r = env.client.post("/api/text/send", json={"device_id": other["id"], "expected_ip": other["ip"], "text": "hi", "source": "typed"}).json()
    assert r.get("via") != "adb"
    assert not any("café" in x for x in adb.get().get("shell_lines", []))


def test_typed_text_never_reaches_the_log(env, adb, caplog):
    d = _paired_tv(env, adb)
    with caplog.at_level("DEBUG"):
        env.client.post("/api/text/send", json={"device_id": d["id"], "expected_ip": d["ip"], "text": "SECRETWORD", "source": "typed"})
    assert "SECRETWORD" not in caplog.text


def test_quote_marks_are_typed_as_key_presses():
    """0.27.11 report: on the Streamer "it's" never appeared (input text types nothing when one character is missing
    from the TV's key map - the apostrophe and the double quote were)."""
    assert ga.typing_commands("it's \"ok\"") == ["input text 'it'", "input keyevent 75", "input text 's%s'",
                                                  "input keycombination 59 75", "input text 'ok'", "input keycombination 59 75"]
    assert ga.typing_commands("plain") == ["input text 'plain'"]


def test_clear_button_is_not_blocked_for_google_tv_typing_over_adb():
    from pathlib import Path
    js = (Path(__file__).resolve().parent.parent / "app/static/js/textinput.js").read_text(encoding="utf-8")
    body = js.split("async function clearField() {")[1].split("\n  }\n")[0]
    assert "if (!t || droid(t)) return;" not in body and "st.via === 'adb'" in body
