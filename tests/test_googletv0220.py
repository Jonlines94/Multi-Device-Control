"""0.22.0 Google TV: the full remote (media, volume, channel, power keys; double and held presses), explicit
wake / sleep power, live power / app / volume from the TV's own session, readable app names."""
from pathlib import Path

from androidtvremote2.remotemessage_pb2 import RemoteKeyCode

from app.providers import android
from app.providers.base import keys_for
from test_android import IP, add_tv, press

JS = Path(__file__).resolve().parent.parent / "app" / "static" / "js"


def code(name):
    return RemoteKeyCode.Value("KEYCODE_" + name)


def sent(env):
    return [(k, d) for (_h, k, d) in env.aw.sent]


# ---------------------------------------------------------------------------- keys ------ #
def test_every_google_tv_key_maps_to_a_real_keycode():
    for k in keys_for("ANDROID_TV"):
        assert k in android.ANDROID_KEYCODES, k
        RemoteKeyCode.Value("KEYCODE_" + android.ANDROID_KEYCODES[k])     # raises if the library does not know it


def test_media_volume_and_channel_keys_reach_the_tv(env):
    d = add_tv(env)
    for key, kc in (("volume_up", "VOLUME_UP"), ("volume_down", "VOLUME_DOWN"), ("mute", "VOLUME_MUTE"),
                    ("play_pause", "MEDIA_PLAY_PAUSE"), ("rewind", "MEDIA_REWIND"), ("fast_forward", "MEDIA_FAST_FORWARD"),
                    ("channel_up", "CHANNEL_UP"), ("tv_info", "INFO"), ("input", "TV_INPUT"), ("menu", "MENU")):
        env.aw.sent.clear()
        r = press(env, d["id"], key).json()
        assert r["ok"], (key, r)
        assert sent(env) == [(code(kc), "SHORT")] or sent(env) == [(code(kc), 0)] or sent(env)[0][0] == code(kc), key


def test_double_and_hold_presses(env):
    d = add_tv(env)
    env.aw.sent.clear()
    assert press(env, d["id"], "right", action="double_tap").json()["ok"]
    assert [k for k, _ in sent(env)] == [code("DPAD_RIGHT")] * 2
    env.aw.sent.clear()
    assert press(env, d["id"], "home", action="hold").json()["ok"]
    assert [str(x) for _, x in sent(env)] == ["START_LONG", "END_LONG"]


def test_apple_only_keys_still_refused(env):
    d = add_tv(env)
    assert press(env, d["id"], "home_hold").json()["code"] == "UNSUPPORTED"


# ---------------------------------------------------------------------------- power ----- #
def test_power_on_and_off_are_explicit_wake_and_sleep(env):
    d = add_tv(env)
    env.aw.sent.clear()
    for cmd in ("power_on", "power_off"):
        r = env.client.post("/api/command", json={"device_ids": [d["id"]], "command": cmd}).json()["results"][0]
        assert r["ok"], r
    assert [k for k, _ in sent(env)] == [code("WAKEUP"), code("SLEEP")]
    caps = env.client.post("/api/command", json={"device_ids": [d["id"]], "command": "capabilities"}).json()["results"][0]
    assert caps["data"]["power_supported"] is True


# ------------------------------------------------------------------------ live state --- #
def test_live_state_reaches_the_device_row(env):
    d = add_tv(env)
    assert press(env, d["id"], "up").json()["ok"]                   # a live session exists
    env.aw.foreground[IP] = "com.netflix.ninja"
    env.aw.power[IP] = True
    env.aw.volume[IP] = {"level": 12, "max": 100, "muted": False}
    env.client.post("/api/devices/refresh")
    row = env.db.get_device(d["id"])
    assert row["current_app"] == "Netflix" and row["power_state"] == "ON"
    assert row["volume"] == {"level": 12, "max": 100, "muted": False}
    env.aw.power[IP] = False
    env.client.post("/api/devices/refresh")
    assert env.db.get_device(d["id"])["power_state"] == "STANDBY"


def test_applications_page_name_wins_and_unknown_package_is_shown_as_is():
    assert android.app_name("com.netflix.ninja") == "Netflix"
    assert android.app_name("com.netflix.ninja", {"com.netflix.ninja": "Netflix (crew)"}) == "Netflix (crew)"
    assert android.app_name("com.example.thing") == "com.example.thing"
    assert android.app_name(None) is None


def test_reachable_paired_tv_gets_a_live_session_without_a_press(env):
    d = add_tv(env)
    assert not env.manager.is_live(d["id"])                          # nothing has been pressed yet
    env.client.post("/api/devices/refresh")
    for _ in range(50):
        if env.manager.is_live(d["id"]):
            break
        env.client.get("/api/status")
    assert env.manager.is_live(d["id"])


def test_keep_live_switch():
    from app.services.apple_tv import AppleTVManager
    m = AppleTVManager(strict_pairing=True, scan_timeout=1, connect_timeout=3, op_timeout=3)
    assert m.android.keep_live is True                 # on by default: sessions are not closed for being idle
    m.google_keep_live = False
    assert m.android.keep_live is False


# ---------------------------------------------------------------------------- front end -- #
def test_remote_has_volume_row_more_keys_and_no_navigation_only_note():
    s = (JS / "remote.js").read_text(encoding="utf-8")
    assert "navigation keys only" not in s
    for k in ("'volume_up'", "'volume_down'", "'mute'", "'rewind'", "'fast_forward'", "'channel_up'", "'tv_info'", "More keys"):
        assert k in s, k
    assert "STANDBY" in (JS / "wallcommon.js").read_text(encoding="utf-8")
