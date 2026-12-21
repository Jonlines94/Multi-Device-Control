"""0.12.0 screen acquisition: NetworkVideoScreenSource (HTTP snapshot, MJPEG, FFmpeg), per-device SCREEN SOURCE mapping,
credentials in the vault, frame delivery into the wall, lifecycle, the Screen Capture Lab, and honesty of the native
sources. The servers below are LOCAL TEST SOURCES: they prove the pipeline, not any physical device."""
import base64
import http.server
import shutil
import sqlite3
import subprocess
import threading
import time
from pathlib import Path

import pytest

from app import config
from app.services import apple_capture, network_video as nv, screen_lab
from app.services import screen_source as ss
from conftest import add_to_fleet
from frames_fixture import BLUE, RED

W = "/api/screen-walls"
S = "/api/screen-sources"


class Server:
    """Local preview source: /snap.jpg, /mjpeg, optional Basic auth, switchable picture."""

    def __init__(self, auth=None):
        outer = self
        self.which, self.auth, self.hits = RED, auth, 0
        self.root = None

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass

            def _ok(self):
                if outer.auth is None:
                    return True
                if self.headers.get("Authorization") == "Basic " + base64.b64encode(outer.auth.encode()).decode():
                    return True
                self.send_response(401); self.send_header("WWW-Authenticate", 'Basic realm="x"'); self.end_headers()
                return False

            def do_GET(self):
                outer.hits += 1
                if self.path.startswith("/snap.jpg"):
                    if not self._ok(): return
                    self.send_response(200); self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Content-Length", str(len(outer.which))); self.end_headers(); self.wfile.write(outer.which)
                elif self.path.startswith("/mjpeg"):
                    if not self._ok(): return
                    self.send_response(200); self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frm"); self.end_headers()
                    try:
                        while True:
                            d = outer.which
                            self.wfile.write(b"--frm\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(d) + d + b"\r\n")
                            self.wfile.flush(); time.sleep(0.05)
                    except OSError:
                        pass
                elif self.path.startswith("/text"):
                    self.send_response(200); self.send_header("Content-Type", "text/html"); self.end_headers(); self.wfile.write(b"<html>")
                else:
                    self.send_response(404); self.end_headers()

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def url(self, path): return f"http://127.0.0.1:{self.port}{path}"
    def close(self): self.httpd.shutdown(); self.httpd.server_close()


@pytest.fixture()
def srv():
    s = Server()
    yield s
    s.close()


def dev(env, n=1):
    env.world.add(f"10.80.0.{n}", f"Lounge {n}", f"SS-{n}")
    return env.client.post("/api/devices", json={"ip": f"10.80.0.{n}", "room_name": f"Lounge {n}"}).json()["device"]


def put(env, d, **kw):
    body = {"mode": "NETWORK_VIDEO", "source_type": "HTTP_SNAPSHOT", "fps": 5, **kw}
    return env.client.put(f"{S}/{d['id']}", json=body)


def wait(fn, secs=6):
    end = time.time() + secs
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.05)
    return None


# ------------------------------------------------------------------------------------ helpers --- #
def test_image_size_and_rejection():
    assert nv.image_size(RED) == (64, 36, "image/jpeg")
    png = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + (320).to_bytes(4, "big") + (180).to_bytes(4, "big") + b"\x00" * 20
    assert nv.image_size(png) == (320, 180, "image/png")
    for bad in (b"<html>", b"", b"GIF89a....."):
        with pytest.raises(nv.SourceError):
            nv.image_size(bad)
    assert nv.likely_blank(nv.make_frame(RED)) is False          # tiny image: heuristic does not apply


def test_address_rules():
    assert nv.validate_address("HTTP_SNAPSHOT", "http://10.0.0.5/snap.jpg")
    assert nv.validate_address("RTSP", "rtsp://10.0.0.5:554/ch1")
    for t, a in (("RTSP", "http://x/y"), ("MJPEG", "rtsp://x/y"), ("SRT", "srt:///x"), ("MJPEG", "http://u:p@h/x"),
                 ("FTP", "ftp://x"), ("MJPEG", ""), ("HLS", "file:///etc/passwd")):
        with pytest.raises(nv.SourceError):
            nv.validate_address(t, a)
    assert nv.safe_label("http://h:8080/p/q.jpg?token=SECRET") == "http://h:8080/p/q.jpg"


def test_ffmpeg_command_never_reads_local_files():
    cmd = nv.ffmpeg_command("ffmpeg", "RTSP", "rtsp://h/x", 3, 320)
    wl = cmd[cmd.index("-protocol_whitelist") + 1].split(",")
    assert "file" not in wl and "rtsp" in wl and "-rtsp_transport" in cmd and "fps=3,scale=320:-2" in cmd[cmd.index("-vf") + 1]
    assert nv.with_credentials("rtsp://h:554/x", ("a b", "p@ss")) == "rtsp://a%20b:p%40ss@h:554/x"


# ------------------------------------------------------------------------------------ mapping ---- #
def test_default_is_auto_and_native_sources_are_honest(env):
    a = dev(env)
    r = env.client.get(f"{S}/{a['id']}").json()
    assert r["source"]["mode"] == "AUTO" and r["capabilities"]["mode"] == "METADATA_ONLY"
    assert "NOT PROVEN" in r["capabilities"]["reason"]
    assert r["modes"] == ["AUTO", "APPLE_LIVE", "APPLE_NATIVE", "MAC_AIRPLAY", "GOOGLE_ADB", "GOOGLE_NATIVE", "NETWORK_VIDEO", "EXTERNAL_AV", "NONE"]
    assert env.client.put(f"{S}/{a['id']}", json={"mode": "NONE"}).status_code == 200
    assert env.client.get(f"{S}/{a['id']}").json()["capabilities"]["reason"] == "SCREEN SOURCE: NONE"
    # Apple native is opt-in and says what it needs; it never claims a picture it cannot deliver
    assert env.client.put(f"{S}/{a['id']}", json={"mode": "APPLE_NATIVE"}).status_code == 200
    c = env.client.get(f"{S}/{a['id']}").json()["capabilities"]
    assert c["source"] == "appletv" and (c["mode"] == "UNAVAILABLE" and "PYMOBILEDEVICE3" in c["reason"] or c["reason"] == "UNVERIFIED ON HARDWARE")
    # 0.17.0 the QuickTime method: Mac app only; elsewhere it says so instead of promising a picture
    assert env.client.put(f"{S}/{a['id']}", json={"mode": "MAC_AIRPLAY"}).status_code == 200
    c = env.client.get(f"{S}/{a['id']}").json()["capabilities"]
    assert c["source"] == "mac_airplay" and (c["mode"] == "LIVE_STREAM" or "MAC" in c["reason"])
    assert env.client.put(f"{S}/{a['id']}", json={"mode": "GOOGLE_NATIVE"}).status_code == 200
    assert env.client.get(f"{S}/{a['id']}").json()["capabilities"]["mode"] == "METADATA_ONLY"   # Apple device: AUTO route
    assert env.client.put(f"{S}/{a['id']}", json={"mode": "BOGUS"}).status_code == 422
    assert env.client.delete(f"{S}/{a['id']}").json()["removed"] is True
    assert env.client.get(f"{S}/{a['id']}").json()["source"]["mode"] == "AUTO"


def test_validation_and_activity_log_never_hold_secrets(env, srv):
    a = dev(env)
    assert put(env, a, address="http://u:p@10.0.0.1/s.jpg").status_code == 422
    assert put(env, a, source_type="RTSP", address=srv.url("/snap.jpg")).status_code == 422
    assert put(env, a, address=srv.url("/snap.jpg"), fps=99).status_code == 422
    assert put(env, a, address=srv.url("/snap.jpg?token=SECRETTOKEN"), username="u", password="hunter2hunter2").status_code == 200
    audit = str(env.db.fleet.list_audit())
    assert "SECRETTOKEN" not in audit and "hunter2" not in audit and "screen_source_configured" in audit
    body = env.client.get(f"{S}/{a['id']}").text + env.client.get(S).text
    assert "hunter2" not in body and "credential_ref" not in body
    assert env.client.get(f"{S}/{a['id']}").json()["source"]["has_credentials"] is True
    raw = Path(config.DATA_DIR / "fleet.db").read_bytes() if (config.DATA_DIR / "fleet.db").exists() else b""
    assert b"hunter2hunter2" not in raw
    with env.db._conn() as c:
        assert "hunter2" not in str(c.execute("SELECT * FROM device_screen_sources").fetchall())


def test_mapping_follows_device_lifecycle(env, srv):
    from test_ops0100 import mk as mk2
    old = mk2(env, name="Cabin 7", ip="10.0.0.7", identifier="OLD-1")
    new = mk2(env, name="Apple TV 192", ip="10.0.0.99", identifier="NEW-1", paired=False)
    assert put(env, old, address=srv.url("/snap.jpg"), expected_label="Cabin 7 monitor").status_code == 200
    r = env.client.post("/api/replace", json={"old_id": old["id"], "new_id": new["id"], "confirm": True})
    assert r.status_code == 200
    assert env.db.screen_sources.get(old["id"]) is None
    assert env.db.screen_sources.get(new["id"])["expected_label"] == "Cabin 7 monitor"     # the preview belongs to the place
    d = dev(env, 5)
    put(env, d, address=srv.url("/snap.jpg"))
    env.client.delete(f"/api/devices/{d['id']}")
    assert env.db.screen_sources.get(d["id"]) is None                                       # cascade


# ------------------------------------------------------------------------------------ real frames - #
def test_http_snapshot_test_endpoint_returns_a_real_frame_and_change_is_seen(env, srv):
    a = dev(env)
    assert put(env, a, address=srv.url("/snap.jpg")).status_code == 200
    res = env.client.post(f"{S}/{a['id']}/test").json()["result"]
    assert res["status"] == "FRAME_RECEIVED" and res["first_frame"] and res["resolution"] == "64x36" and res["fps"] and res["fps"] > 1
    f1 = env.client.get(f"/api/screen-lab/frame/{res['frame_id']}")
    assert f1.status_code == 200 and f1.headers["content-type"] == "image/jpeg" and f1.content == RED
    srv.which = BLUE                                                    # "change something visibly on the device"
    res2 = env.client.post(f"{S}/{a['id']}/test").json()["result"]
    assert env.client.get(f"/api/screen-lab/frame/{res2['frame_id']}").content == BLUE
    # PASS only through the engineer's confirmation
    assert env.client.post("/api/screen-lab/confirm", json={"run_id": res2["run_id"], "passed": True}).json()["result"]["status"] == "PASS"
    rep = env.client.get("/api/screen-lab/report").json()
    assert [r["status"] for r in rep["runs"]] == ["FRAME_RECEIVED", "PASS"] and "ffmpeg" in rep


def test_wall_delivers_frames_and_they_follow_the_source(env, srv):
    a = dev(env)
    wid = env.client.get(W).json()["walls"][0]["id"]
    env.client.put(f"{W}/{wid}/slots/3", json={"device_id": a["id"]})
    put(env, a, source_type="MJPEG", address=srv.url("/mjpeg"))
    tile = env.client.get(f"{W}/{wid}/state").json()["wall"]["slot_list"][2]["device"]
    assert tile["screen"]["mode"] == "LIVE_STREAM" and tile["screen"]["has_picture"] and tile["screen_source"] == "NETWORK_VIDEO"
    assert env.client.get(f"{S}/{a['id']}/frame").status_code == 404                    # nothing runs until the wall is visible
    r = env.client.post(f"{W}/{wid}/view", json={"visible": True}).json()
    assert r["previews"][0]["running"] and r["streams"]["running"] == [a["id"]]
    assert wait(lambda: env.client.get(f"{S}/{a['id']}/frame").status_code == 200)
    f = env.client.get(f"{S}/{a['id']}/frame")
    assert f.content == RED and f.headers["x-frame-size"] == "64x36"
    meta = wait(lambda: env.client.get(f"{S}/frames").json()["frames"].get(str(a["id"])) if env.client.get(f"{S}/frames").json()["frames"].get(str(a["id"]), {}).get("seq", 0) > 2 else None)
    assert meta and meta["state"] == "STREAMING" and meta["width"] == 64 and meta["fps"] > 3
    srv.which = BLUE
    assert wait(lambda: env.client.get(f"{S}/{a['id']}/frame").content == BLUE)           # the picture follows the source
    # leaving the wall releases the source and its worker thread
    thread = ss.manager._sources[a["id"]]._thread
    env.client.post(f"{W}/{wid}/view", json={"visible": False})
    assert env.client.get(f"{S}/frames").json()["streams"]["running"] == []
    assert not thread.is_alive() and env.client.get(f"{S}/{a['id']}/frame").status_code == 404


def test_expanded_view_requests_higher_quality_then_returns_to_tile(env, srv):
    a = dev(env)
    wid = env.client.get(W).json()["walls"][0]["id"]
    env.client.put(f"{W}/{wid}/slots/1", json={"device_id": a["id"]})
    put(env, a, address=srv.url("/snap.jpg"), fps=1)
    env.client.post(f"{W}/{wid}/view", json={"visible": True})
    src = ss.manager._sources[a["id"]]
    assert src._quality is ss.StreamQuality.TILE and src._fps() == 1
    assert env.client.post(f"{S}/{a['id']}/expanded", json={"visible": True}).json()["preview"]["running"]
    assert src._quality is ss.StreamQuality.EXPANDED and src._fps() == 5
    env.client.post(f"{S}/{a['id']}/expanded", json={"visible": False})
    assert src._quality is ss.StreamQuality.TILE and ss.manager.active() == [a["id"]]
    env.client.post(f"{W}/{wid}/view", json={"visible": False})
    assert ss.manager.active() == []


def test_editing_the_mapping_restarts_the_source(env, srv):
    a = dev(env)
    wid = env.client.get(W).json()["walls"][0]["id"]
    env.client.put(f"{W}/{wid}/slots/1", json={"device_id": a["id"]})
    put(env, a, address=srv.url("/snap.jpg"))
    env.client.post(f"{W}/{wid}/view", json={"visible": True})
    assert wait(lambda: env.client.get(f"{S}/{a['id']}/frame").status_code == 200)
    env.client.delete(f"{S}/{a['id']}")                                  # back to AUTO: the running source is stopped
    assert env.client.get(f"{S}/{a['id']}/frame").status_code == 404
    env.client.post(f"{W}/{wid}/view", json={"visible": False})


def test_authentication_is_sent_from_the_vault_and_wrong_password_is_reported(env):
    s = Server(auth="cam:letmein12345")
    try:
        a = dev(env)
        assert put(env, a, address=s.url("/snap.jpg")).status_code == 200            # no credentials
        r = env.client.post(f"{S}/{a['id']}/test").json()["result"]
        assert r["status"] == "FAIL" and "USER NAME AND PASSWORD" in r["detail"]
        put(env, a, address=s.url("/snap.jpg"), username="cam", password="wrongwrong1")
        assert "REFUSED" in env.client.post(f"{S}/{a['id']}/test").json()["result"]["detail"]
        put(env, a, address=s.url("/snap.jpg"), username="cam", password="letmein12345")
        assert env.client.post(f"{S}/{a['id']}/test").json()["result"]["status"] == "FRAME_RECEIVED"
        # MJPEG with the same credentials
        put(env, a, source_type="MJPEG", address=s.url("/mjpeg"))                    # password kept
        assert env.client.post(f"{S}/{a['id']}/test").json()["result"]["status"] == "FRAME_RECEIVED"
        put(env, a, address=s.url("/mjpeg"), source_type="MJPEG", clear_credentials=True)
        assert env.client.get(f"{S}/{a['id']}").json()["source"]["has_credentials"] is False
    finally:
        s.close()


def test_non_image_and_unreachable_sources_fail_clearly(env, srv):
    a = dev(env)
    put(env, a, address=srv.url("/text"))
    assert "JPEG OR PNG" in env.client.post(f"{S}/{a['id']}/test").json()["result"]["detail"]
    put(env, a, address="http://127.0.0.1:9/snap.jpg")
    assert "COULD NOT REACH" in env.client.post(f"{S}/{a['id']}/test").json()["result"]["detail"]
    put(env, a, address=srv.url("/nothing"))
    assert "HTTP 404" in env.client.post(f"{S}/{a['id']}/test").json()["result"]["detail"]


def test_ffmpeg_types_report_when_ffmpeg_is_missing(env, monkeypatch):
    a = dev(env)
    monkeypatch.setattr(nv, "find_ffmpeg", lambda: None)
    assert put(env, a, source_type="RTSP", address="rtsp://10.0.0.9/ch1").status_code == 200
    c = env.client.get(f"{S}/{a['id']}").json()
    assert c["capabilities"]["mode"] == "UNAVAILABLE" and "FFMPEG IS NOT INSTALLED" in c["capabilities"]["reason"]
    assert c["ffmpeg"]["available"] is False
    assert "FFMPEG" in env.client.post(f"{S}/{a['id']}/test").json()["result"]["detail"]


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_hls_through_ffmpeg_delivers_a_frame(env, tmp_path):
    out = tmp_path / "hls"; out.mkdir()
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=5", "-t", "4", "-f", "hls",
                    "-hls_time", "1", "-hls_list_size", "0", str(out / "p.m3u8")], check=True, timeout=60)
    import functools
    h = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(out))
    h.log_message = lambda *a: None
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), h)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        a = dev(env)
        assert put(env, a, source_type="HLS", address=f"http://127.0.0.1:{httpd.server_address[1]}/p.m3u8", fps=3).status_code == 200
        r = env.client.post(f"{S}/{a['id']}/test").json()["result"]
        assert r["status"] == "FRAME_RECEIVED" and r["resolution"].startswith("320x")     # scaled to the TILE budget (320 wide)
    finally:
        httpd.shutdown(); httpd.server_close()


# ------------------------------------------------------------------------------------ the lab ----- #
def test_lab_methods_per_platform_and_honest_probes(env, monkeypatch):
    a = dev(env)
    m = env.client.get(f"/api/screen-lab/methods?device_id={a['id']}").json()
    ids = [x["id"] for x in m["methods"]]
    assert "apple.coredevice" in ids and "apple.dvt" in ids and "network.configured" in ids and not any(i.startswith("google") for i in ids)
    assert next(x for x in m["methods"] if x["id"] == "apple.coredevice")["rank"] == "C"
    monkeypatch.setattr(apple_capture, "available", lambda: (False, apple_capture.INSTALL_HINT))
    r = env.client.post("/api/screen-lab/run", json={"device_id": a["id"], "method": "apple.coredevice"}).json()["result"]
    assert r["status"] == "FAIL" and "PYMOBILEDEVICE3" in r["detail"] and r["first_frame"] is False and r["frame_id"] is None
    assert env.client.post("/api/screen-lab/run", json={"device_id": a["id"], "method": "google.adb"}).status_code == 404
    r = env.client.post("/api/screen-lab/run", json={"device_id": a["id"], "method": "network.configured"}).json()["result"]
    assert r["status"] == "FAIL" and "NO NETWORK VIDEO SOURCE" in r["detail"]
    from test_android import add_tv
    g = add_tv(env, "10.80.9.1", "AA:BB:CC:AD:80:01", name="Lab Google TV")
    gid = g["id"]
    gm = [x["id"] for x in env.client.get(f"/api/screen-lab/methods?device_id={gid}").json()["methods"]]
    assert {"google.remote_v2", "google.ports", "google.adb"} <= set(gm) and not any(i.startswith("apple") for i in gm)
    v2 = env.client.post("/api/screen-lab/run", json={"device_id": gid, "method": "google.remote_v2"}).json()["result"]
    assert v2["status"] == "NOT_SUPPORTED" and not v2["first_frame"]
    ports = env.client.post("/api/screen-lab/run", json={"device_id": gid, "method": "google.ports"}).json()["result"]
    assert ports["status"] == "INFO" and any(p["port"] == 6466 for p in ports["services"])
    from app.services import google_adb
    monkeypatch.setattr(google_adb, "find_adb", lambda: None)
    adb = env.client.post("/api/screen-lab/run", json={"device_id": gid, "method": "google.adb"}).json()["result"]
    assert adb["status"] == "FAIL" and adb["rank"] == "B" and "ADB IS NOT INSTALLED" in adb["detail"]
    # Google native: nothing proven, says so (ADB is only used for a TV paired for screen view)
    env.client.put(f"{S}/{gid}", json={"mode": "GOOGLE_NATIVE"})
    c = env.client.get(f"{S}/{gid}").json()["capabilities"]
    assert c["mode"] == "UNAVAILABLE" and "NO GOOGLE TV NATIVE SOURCE" in c["reason"]
    env.client.put(f"{S}/{gid}", json={"mode": "APPLE_NATIVE"})
    assert "APPLE TV DEVICES ONLY" in env.client.get(f"{S}/{gid}").json()["capabilities"]["reason"]


def test_apple_call_chain_uses_real_pymobiledevice3_names():
    """The Apple route cannot run here (no Apple TV), but every symbol it imports must exist in the pinned research version
    when the package is importable; otherwise this documents that it is not."""
    ok, why = apple_capture.available()
    if not ok:
        assert "PYMOBILEDEVICE3" in why
        return
    import inspect
    from pymobiledevice3.remote.core_device.screen_capture_service import ScreenCaptureService
    from pymobiledevice3.remote.tunnel_service import get_remote_pairing_tunnel_services, start_tunnel
    assert hasattr(ScreenCaptureService, "capture_screenshot") and "protocol" in inspect.signature(start_tunnel).parameters
    assert "udid" in inspect.signature(get_remote_pairing_tunnel_services).parameters


def test_lab_never_presents_metadata_as_a_picture(env):
    a = dev(env)
    ss.set_credential_resolver(None)
    res = screen_lab.lab.run(env.db.screen_sources.attach([env.db.get_device(a["id"])])[0], "apple.bonjour")
    assert res["frame_id"] is None and res["first_frame"] is False and res["status"] in ("INFO", "FAIL")
