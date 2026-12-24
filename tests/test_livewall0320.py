"""0.32.0 - a live wall that stays live when the computer cannot keep up.

Measured before the fix (tools/atv_screen_bridge, 4K clip at 60 fps, 6 fps tiles, 2-core test machine): 1 tile 5.7 fps;
4 tiles 0 fps with the delay growing past 6 s; 10 tiles 0 fps, 10 s behind. A decoder that fell behind never emptied
its queue, and only handed a picture over when the queue was empty. After: 4 tiles ~5 fps, 10 tiles ~3.4 fps, delay
bounded (about 2 s at worst)."""
import sys
import time
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools" / "atv_screen_bridge"))
import fastdecode as fd  # noqa: E402

IDR = b"\x00\x00\x00\x01" + bytes([19 << 1, 1]) + b"idr"        # NAL type 19 = IDR_W_RADL
P = b"\x00\x00\x00\x01" + bytes([1 << 1, 1]) + b"p"             # NAL type 1 = TRAIL_R


class SlowDecoder(fd._Base):
    """Takes `cost` seconds per picture - slower than the pictures arrive, like an overloaded computer."""
    name = "slow"

    def __init__(self, cost, fps=6.0):
        self.cost = cost
        self.got = []
        super().__init__(lambda b: self.got.append(time.perf_counter()), None, fps)
        self._start()

    def _decode(self, annexb):
        time.sleep(self.cost)
        return [annexb]

    def _convert(self, picture):
        return picture


def feed_live(d, seconds, rate=60.0, key_every=None):
    t0 = time.perf_counter()
    k = 0
    while time.perf_counter() - t0 < seconds:
        target = t0 + k / rate
        wait = target - time.perf_counter()
        if wait > 0:
            time.sleep(wait)
        d.feed(IDR if (key_every and k % key_every == 0) else P)
        k += 1
    return k


def test_keyframe_detection():
    assert fd.is_keyframe_au(IDR) and not fd.is_keyframe_au(P)
    assert fd.is_keyframe_au(P + IDR)                              # an access unit with an IDR slice in it


def test_still_hands_pictures_over_while_behind(monkeypatch):
    monkeypatch.setattr(fd, "RESET_AFTER_S", 99.0)               # only the hand-over fix, no catching up
    d = SlowDecoder(cost=0.03)                                    # 33 pictures/s possible, 60/s arriving
    feed_live(d, 2.5)
    shown = len([t for t in d.got])
    d.close()
    assert shown >= 8, shown                                      # the old code handed over (almost) nothing


def test_backlog_is_bounded_and_asks_for_a_fresh_start(monkeypatch):
    monkeypatch.setattr(fd, "RESET_AFTER_S", 0.5)
    d = SlowDecoder(cost=0.05)                                    # 20/s possible, 60/s arriving: hopeless
    feed_live(d, 3.0)
    s = d.stats.snapshot()
    assert s["resets"] >= 1 and s["dropped"] > 0
    assert d.needs_restart or d._wait_key_since                   # the bridge restarts the stream for a keyframe
    assert d.backlog_s() < 2.0                                    # never 10 s behind again
    d.close()


def test_waits_for_a_keyframe_after_dropping(monkeypatch):
    d = SlowDecoder(cost=0.0)
    d._wait_key_since = time.perf_counter()
    d.needs_restart = True
    for _ in range(5):
        d.feed(P)
    assert d.stats.dropped == 5 and d._inq.qsize() == 0           # P-frames without their reference: dropped
    d.feed(IDR)
    assert not d._wait_key_since and not d.needs_restart          # decoding starts again at the keyframe
    d.close()


def test_benchmarks_never_drop(monkeypatch):
    monkeypatch.setattr(fd, "RESET_AFTER_S", 0.01)
    d = SlowDecoder(cost=0.002)
    d.catch_up = False                                            # what bench() / the decoder probes set
    for _ in range(200):
        d.feed(P)
    time.sleep(0.8)
    assert d.stats.dropped == 0 and d.stats.resets == 0
    d.close()


def test_lighten_mode_switches(monkeypatch):
    seen = []
    monkeypatch.setattr(fd, "RESET_AFTER_S", 99.0)
    monkeypatch.setattr(fd, "LIGHTEN_AFTER_S", 0.2)

    class Light(SlowDecoder):
        def _set_light(self, on):
            super()._set_light(on)
            seen.append(on)
    d = Light(cost=0.03)
    feed_live(d, 1.5)
    d.close()
    assert True in seen                                           # skipped frames nothing depends on while behind


def test_libav_keep_mode_and_fallback_wiring():
    src = (ROOT / "tools" / "atv_screen_bridge" / "fastdecode.py").read_text(encoding="utf-8")
    assert "is_hw_owned=True" in src and '"hwdownload"' in src and "def _drop_keep" in src
    assert 'self._codec.skip_frame = "NONREF" if on else "DEFAULT"' in src
    br = (ROOT / "tools" / "atv_screen_bridge" / "bridge.py").read_text(encoding="utf-8")
    assert "def av_plan" in br and '"probe-decoder", "av-keep"' in br and "_switch_video" in br
    assert 'snap["incoming_fps"]' in br and 'BRIDGE_VERSION = "1.4.0"' in br


# ------------------------------------------------------------------ the app: still / busy / ok
def make_source():
    from app.services import screen_source as ss
    s = ss.AppleLiveScreenSource({"id": 1, "room_name": "Salon", "provider": "APPLE_TV"})
    s._live = True
    s._target_fps = 6.0
    return s


def stats(s, **kw):
    s._on_info({"event": "stats", "resets": 0, **kw})


def test_still_screen_is_not_slow():
    s = make_source()
    s._frame_times.append(time.monotonic())                       # one picture in 5 s = "0.2 fps"
    stats(s, incoming_fps=0.1)
    assert s.picture_state() == "still"
    info = s.get_stream_info()
    assert info["picture"] == "still" and info["tv_fps"] == 0.1


def test_busy_when_moving_faster_than_shown():
    s = make_source()
    for _ in range(5):
        s._frame_times.append(time.monotonic())                   # 1 fps shown
    stats(s, incoming_fps=30.0)
    assert s.picture_state() == "busy"
    stats(s, incoming_fps=30.0, resets=1)
    assert s.picture_state() == "busy"


def test_ok_when_keeping_up():
    s = make_source()
    for _ in range(30):
        s._frame_times.append(time.monotonic())                   # 6 fps shown
    stats(s, incoming_fps=40.0)
    assert s.picture_state() == "ok"


def test_real_tv_size_kept():
    s = make_source()
    s._on_info({"event": "decoder", "decoder": "libav-d3d11va-keep", "source": "3840x2160", "output": "640x360"})
    assert s.get_stream_info()["tv_size"] == "3840x2160"


def test_labels_tell_the_truth():
    js = (ROOT / "app" / "static" / "js" / "screenwall.js").read_text(encoding="utf-8")
    assert "SCREEN STILL" in js and "PC BUSY" in js and "function appleLiveTag" in js
    api = (ROOT / "app" / "api" / "atvbridge.py").read_text(encoding="utf-8")
    assert 'moving = [t for t in live if t["picture"] != "still"]' in api      # still screens never "OVERLOADED"
