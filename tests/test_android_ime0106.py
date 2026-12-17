"""0.10.6 - Google TV text input without any opt-in: Remote v2 IME is requested automatically, focus is ACTIVE/UNKNOWN, Cast is not involved.
Fake worlds + the REAL androidtvremote2 protobuf messages. NOT hardware proof."""
import asyncio
import re
from pathlib import Path

import pytest

from app import config
from app.providers import android as android_provider
from app.providers import android_ime
from test_android import add_tv
from test_pairing_ux0105 import status
from test_textinput0104 import google, send

ROOT = Path(config.STATIC_DIR).parent.parent
SECRET = "Zq9#FieldText-5521"


def _msg(**kw):
    from androidtvremote2.remotemessage_pb2 import RemoteMessage
    m = RemoteMessage()
    if "show" in kw:
        m.remote_ime_show_request.remote_text_field_status.counter_field = kw["show"]
        m.remote_ime_show_request.remote_text_field_status.value = SECRET        # the field's current text: must never be kept
        m.remote_ime_show_request.remote_text_field_status.label = SECRET
    if "pkg" in kw:
        m.remote_ime_key_inject.app_info.app_package = kw["pkg"]
    if "batch" in kw:
        m.remote_ime_batch_edit.ime_counter = kw["batch"][0]
        m.remote_ime_batch_edit.field_counter = kw["batch"][1]
    return m.SerializeToString()


_LOOP = asyncio.new_event_loop()          # kept open: the library's handlers schedule work on it


def _real_protocol():
    from androidtvremote2.remote import RemoteProtocol

    async def make():
        return RemoteProtocol(_LOOP.create_future(), _LOOP.create_future(), lambda *_: None, lambda *_: None, lambda *_: None, _LOOP, True, False)
    return _LOOP.run_until_complete(make())


# ---------------------------------------------------------------- the observer on the REAL library classes ---- #
def test_observer_wraps_the_real_handler_and_still_calls_it():
    assert android_ime.install_observer() and android_ime.install_observer()          # idempotent
    from androidtvremote2.remote import RemoteProtocol
    p = _real_protocol()
    assert RemoteProtocol._atvfc_observed is True
    p._handle_message(_msg(batch=(7, 3)))
    st = p._atvfc_ime
    assert (st.ime_counter, st.field_counter, st.batch_edits) == (7, 3, 1)
    assert (p.ime_counter, p.ime_field_counter) == (7, 3)                               # the library's own handler still ran


def test_show_request_means_active_and_unknown_is_the_default():
    android_ime.install_observer()
    p = _real_protocol()
    assert android_ime.state_of(type("R", (), {"_remote_message_protocol": p})()) is None      # nothing seen yet
    p._handle_message(_msg(show=4))
    st = p._atvfc_ime
    assert st.focus == android_ime.ACTIVE and st.field_status_received and st.field_counter == 4 and st.show_requests == 1


def test_app_change_downgrades_active_to_unknown_never_to_inactive():
    android_ime.install_observer()
    p = _real_protocol()
    p._handle_message(_msg(pkg="com.google.android.apps.tv.launcherx"))
    p._handle_message(_msg(show=1))
    assert p._atvfc_ime.focus == "ACTIVE"
    p._handle_message(_msg(pkg="com.google.android.apps.tv.launcherx"))
    assert p._atvfc_ime.focus == "ACTIVE"
    p._handle_message(_msg(pkg="com.netflix.ninja"))
    assert p._atvfc_ime.focus == "UNKNOWN" != android_ime.INACTIVE


def test_no_field_text_or_label_is_ever_kept():
    android_ime.install_observer()
    p = _real_protocol()
    p._handle_message(_msg(show=2))
    r = type("R", (), {"_remote_message_protocol": p})()
    blob = repr(vars(p._atvfc_ime)) + repr(android_ime.snapshot(r, True))
    assert SECRET not in blob


def test_an_observer_failure_never_affects_the_library_handler(monkeypatch):
    android_ime.install_observer()
    p = _real_protocol()

    def boom(*_a):
        raise RuntimeError("observer bug")
    monkeypatch.setattr(android_ime, "observe", boom)
    p._handle_message(_msg(batch=(9, 2)))
    assert (p.ime_counter, p.ime_field_counter) == (9, 2)


# ---------------------------------------------------------------- the provider ---- #
def test_remote_is_always_created_with_ime_requested(env):
    seen = {}
    real = android_provider.AndroidTVRemote

    class Spy(real):
        def __init__(self, *a, **kw):
            seen.update(kw)
            super().__init__(*a, **kw)
    android_provider.AndroidTVRemote = Spy
    try:
        d = google(env)
        assert send(env, d, "GOOGLE TV TEST").json()["ok"] is True
    finally:
        android_provider.AndroidTVRemote = real
    assert seen.get("enable_ime") is True


def test_no_setting_exists_for_text_input(env):
    assert "android_ime" not in env.client.get("/api/provisioning/settings").json()
    r = env.client.post("/api/provisioning/settings", json={"android_ime": True})
    assert "android_ime" not in r.json()
    from app.providers.base import capabilities_for, ANDROID_TV
    c = capabilities_for(ANDROID_TV)
    assert c["TEXT_INPUT"]["supported"] and c["TEXT_INPUT"]["note"] == "Android TV Remote v2 IME"


def test_paired_device_is_ready_with_no_configuration_and_unknown_focus_does_not_block(env):
    d = google(env)
    s = status(env, d)
    assert s["readiness"] == "READY" and s["blocker"] is None and s["capability"] == "SUPPORTED" and s["focus"] == "UNKNOWN"
    r = send(env, d, "GOOGLE TV TEST").json()
    assert r["ok"] and env.aw.texts == [(d["ip"], "GOOGLE TV TEST")]


def test_active_focus_is_reported_once_the_tv_asks_for_text(env):
    d = google(env)
    assert send(env, d, "a").json()["ok"]                                  # connects
    env.aw.tv_says(d["ip"], show=5)
    s = status(env, d)
    assert s["focus"] == "ACTIVE" and s["focus_reporting"] is True and s["readiness"] == "READY"


def test_tv_that_did_not_negotiate_ime_is_blocked_with_a_plain_message(env):
    d = google(env, ime=False)
    r = send(env, d, "hello").json()
    assert r["ok"] is False and r["code"] == "IME_NOT_NEGOTIATED" and env.aw.texts == []
    s = status(env, d)
    assert s["blocker"] == "IME_NOT_NEGOTIATED"
    for word in ("Settings", "IME", "Cast", "Remote v2", "TLS"):
        assert word.lower() not in (s["reason"] or "").lower()


def test_unpaired_device_is_blocked_by_pairing(env):
    u = add_tv(env, ip="10.48.52.61", mac="AA:BB:CC:11:22:44", paired=False)
    s = status(env, u)
    assert s["blocker"] == "PAIRING"


def test_ime_diagnostics_have_flags_and_counters_but_no_text(env):
    d = google(env)
    r0 = env.client.get(f"/api/diagnostics/{d['id']}/ime").json()
    assert r0["text_input"] == "SUPPORTED" and r0["detail"] == "Android TV Remote v2 IME" and r0["state"] == "DISCONNECTED"
    assert r0["ime_requested"] is True and r0["last_text_send"] is None
    assert send(env, d, SECRET).json()["ok"]
    r = env.client.get(f"/api/diagnostics/{d['id']}/ime").json()
    assert r["state"] == "READY" and r["remote_connected"] and r["ime_negotiated"] == "YES" and r["send_text_available"] is True
    assert r["last_text_send"]["result"] == "SUCCESS" and r["focus"] == "UNKNOWN"
    assert SECRET not in env.client.get(f"/api/diagnostics/{d['id']}/ime").text
    for k in ("ime_messages_received", "text_field_status_received", "field_counter"):
        assert k in r


def test_failed_send_is_recorded_as_fail(env):
    d = google(env, ime=False)
    send(env, d, "x")
    r = env.client.get(f"/api/diagnostics/{d['id']}/ime").json()
    assert r["state"] == "IME NOT NEGOTIATED" and r["ime_negotiated"] == "NO" and r["last_text_send"]["result"] == "FAIL"


def test_apple_tv_diagnostic_is_refused_not_faked(env):
    from test_textinput0104 import apple
    a = apple(env)
    assert env.client.get(f"/api/diagnostics/{a['id']}/ime").json()["code"] == "UNSUPPORTED"


# ---------------------------------------------------------------- UI wording and Cast independence ---- #
def test_old_opt_in_wording_is_gone_from_every_script_and_doc_of_the_ui():
    js = Path(config.STATIC_DIR) / "js"
    for f in js.glob("*.js"):
        t = f.read_text(encoding="utf-8")
        assert "Text input is turned off" not in t and "Turn on Google TV text input" not in t and "android_ime" not in t, f.name
        assert "A text field is open on the TV" not in t, f.name


def test_keyboard_ui_target_wording():
    t = (Path(config.STATIC_DIR) / "js" / "textinput.js").read_text(encoding="utf-8")
    assert "Text field ready" in t and "Waiting for text field" in t and "Open a text field on the TV. Typing starts as soon as it appears." in t


def test_there_is_no_cast_dependency_anywhere_in_the_code():
    pat = re.compile(r"google[ _-]?cast|chromecast|googlecast|pychromecast|castv2|\b8009\b", re.I)
    hits = []
    for base in (ROOT / "app",):
        for f in list(base.rglob("*.py")) + list(base.rglob("*.js")):
            for n, line in enumerate(f.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                if pat.search(line) and "Chromecast\" / \"SHIELD" not in line and "has nothing to do with Google Cast" not in line:
                    hits.append(f"{f.relative_to(ROOT)}:{n}")
    assert hits == []
    reqs = (ROOT / "requirements.txt").read_text().lower() if (ROOT / "requirements.txt").exists() else ""
    assert "cast" not in reqs


def test_keyboard_capability_does_not_read_any_cast_state():
    src = (ROOT / "app/providers/android_ime.py").read_text() + (ROOT / "app/api/textinput.py").read_text()
    assert not re.search(r"cast", src.replace("broadcast", ""), re.I)
