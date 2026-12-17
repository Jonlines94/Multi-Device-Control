"""0.10.8 - Google TV text input is never reported as entered: IME readiness gate, bounded wait, send states, feature negotiation trace,
RemoteError handling, same-session proof, direct tool gate. Fake worlds + real protobuf and the real RemoteProtocol class.
NOT hardware proof: the display of the text on the physical Streamer is the only pass condition."""
import asyncio
import importlib.util
import json
import sys
import threading
import time
import types
from pathlib import Path

import pytest

from app import config
from app.providers import android_ime
from test_android import add_tv
from test_ime_investigation0107 import MARKER, SECRET, ime, kinds, listen
from test_pairing_ux0105 import status
from test_textinput0104 import apple, google, send

ROOT = Path(config.STATIC_DIR).parent.parent


def no_field(env, d, wait=0.3):
    env.aw.devices[d["ip"]]["field"] = False            # this TV sends no IME counters
    env.manager.android.ime_wait = wait


def later(fn, delay):
    t = threading.Timer(delay, fn)
    t.start()
    return t


# ----------------------------------------------------------------------------- readiness gate ---- #
def test_no_ime_state_means_not_sent_and_the_reason_is_plain(env):
    d = google(env)
    no_field(env, d)
    r = send(env, d, "hello").json()
    assert r["ok"] is False and r["sent"] is False and r["code"] == "IME_NOT_READY" and env.aw.texts == []
    assert r["message"] == "KEYBOARD NOT READY - OPEN A TEXT FIELD ON THE TV, THEN TRY AGAIN"
    k = kinds(ime(env, d))
    assert "WAITING FOR IME STATE" in k and "IME STATE NOT RECEIVED" in k and "TEXT NOT SENT - IME SESSION NOT READY" in k
    lt = ime(env, d)["last_text_send"]
    assert lt["state"] == "IME_NOT_READY" and lt["reason"] == "NO_IME_STATE" and lt["result"] == "FAIL"


def test_a_show_request_alone_makes_the_session_ready_from_its_field_status(env):
    d = google(env)
    no_field(env, d)
    listen(env, d)
    env.aw.tv_says(d["ip"], show=7)
    r = ime(env, d)
    assert r["ime_ready"] is True and r["ime_ready_reason"] == "READY" and r["text_field_signal"] == "RECEIVED"
    assert send(env, d, "x").json()["ok"] and env.aw.text_counters[-1] == (d["ip"], 0, 7)       # GoogleTVImeSession: field counter from the show request, ime 0


def test_it_waits_for_the_ime_state_and_then_sends(env):
    d = google(env)
    no_field(env, d, wait=4.0)
    t = later(lambda: env.aw.tv_says(d["ip"], batch=(3, 2)), 0.6)
    t0 = time.monotonic()
    r = send(env, d, "GOOGLE TV TEST").json()
    t.join()
    assert r["ok"] and 0.4 < time.monotonic() - t0 < 4.0 and env.aw.text_counters[-1] == (d["ip"], 3, 2)
    k = kinds(ime(env, d))
    assert "WAITING FOR IME STATE" in k and "IME STATE RECEIVED" in k


def test_no_wait_when_the_state_is_already_there(env):
    d = google(env)
    env.manager.android.ime_wait = 30
    t0 = time.monotonic()
    assert send(env, d, "abc").json()["ok"]
    assert time.monotonic() - t0 < 5


def test_ready_reason_codes_on_the_real_protocol_class():
    from test_android_ime0106 import _msg, _real_protocol
    android_ime.install_observer()
    p = _real_protocol()
    w = types.SimpleNamespace(_remote_message_protocol=p)
    assert android_ime.ready(w) == (False, "NO_IME_STATE")
    p._handle_message(_msg(show=4))
    assert android_ime.ready(w) == (True, "READY")
    p._handle_message(_msg(batch=(2, 4)))
    assert android_ime.ready(w) == (True, "READY")
    assert android_ime.ready(types.SimpleNamespace(_remote_message_protocol=None))[1] == "NO_SESSION"


# ----------------------------------------------------------------------------- send semantics ---- #
def test_google_send_says_command_sent_never_entered(env):
    d = google(env)
    r = send(env, d, "GOOGLE TV TEST", source="typed").json()
    assert r["ok"] and r["message"] == "TEXT COMMAND SENT" and r["state"] == "COMMAND_QUEUED" and r["visual_confirmation_required"] is True
    assert r["readback"] is None
    p = send(env, d, "test@linesdev.com", source="paste").json()
    assert p["message"] == "PASTE COMMAND SENT" and p["state"] == "COMMAND_QUEUED"
    blob = json.dumps(r) + json.dumps(p)
    assert "entered" not in blob.lower() and "successfully" not in blob.lower()


def test_apple_wording_is_untouched(env):
    a = apple(env)
    r = send(env, a, "APPLE TV TEST", source="typed").json()
    assert r["ok"] and r["message"] == "TEXT SENT" and "state" not in r


def test_send_test_states_protocol_sent_then_visual_confirmation_required(env):
    d = google(env)
    r = env.client.post(f"/api/diagnostics/{d['id']}/ime/send-test").json()
    assert r["ok"] and r["send_state"] == "PROTOCOL_SENT" and r["visual_confirmation_required"] is True
    assert r["before"]["ime_ready"] is True and "CANNOT CONFIRM" in r["message"]
    lt = r["last_text_send"]
    assert lt["chars"] == 14 and (lt["ime_counter"], lt["field_counter"]) == (1, 1) and lt["counters_after"] == {"ime_counter": 1, "field_counter": 1}


def test_send_test_refuses_with_ime_session_not_ready(env):
    d = google(env)
    no_field(env, d)
    r = env.client.post(f"/api/diagnostics/{d['id']}/ime/send-test").json()
    assert r["ok"] is False and r["code"] == "IME_NOT_READY" and r["message"].startswith("IME SESSION NOT READY") and env.aw.texts == []
    assert r["before"]["ime_ready"] is False and r["before"]["ime_ready_reason"] == "NO_IME_STATE"


def test_a_remote_error_after_the_send_is_protocol_error_with_a_safe_reason(env):
    d = google(env)
    t = later(lambda: env.aw.tv_says(d["ip"], error=SECRET), 0.7)
    r = env.client.post(f"/api/diagnostics/{d['id']}/ime/send-test").json()
    t.join()
    assert r["ok"] and r["send_state"] == "PROTOCOL_ERROR" and "RemoteError" in r["last_text_send"]["protocol_errors"]
    ev = [e for e in r["timeline"] if e["kind"] == "RemoteError"][0]
    assert "remote_ime_batch_edit" in ev["detail"]
    assert SECRET not in json.dumps(r) and SECRET not in env.client.get(f"/api/diagnostics/{d['id']}/ime").text      # the echoed text never leaks


def test_a_closed_connection_after_the_send_is_protocol_error(env):
    d = google(env)
    t = later(lambda: env.aw.drop(d["ip"], recover_after=None), 0.7)
    r = env.client.post(f"/api/diagnostics/{d['id']}/ime/send-test").json()
    t.join()
    assert r["send_state"] == "PROTOCOL_ERROR" and "CONNECTION CLOSED" in r["last_text_send"]["protocol_errors"]


def test_the_session_uses_the_show_request_counter_without_any_experiment(env):
    d = google(env)
    no_field(env, d)
    listen(env, d)
    env.aw.tv_says(d["ip"], show=6)
    r = env.client.post(f"/api/diagnostics/{d['id']}/ime/send-test").json()
    assert r["ok"] and env.aw.text_counters[-1] == (d["ip"], 0, 6)          # the session takes the show request's counter itself; no experiment needed


# ----------------------------------------------------------------------------- fields change ---- #
def test_counters_follow_the_tv_when_the_field_changes_and_are_never_cached(env):
    d = google(env)
    assert send(env, d, "a").json()["ok"] and env.aw.text_counters[-1] == (d["ip"], 1, 1)
    env.aw.tv_says(d["ip"], show=9)                                  # new field announced, counters not yet re-supplied
    r = ime(env, d)
    assert r["tv_field_counter_differs"] is True and r["focus"] == "ACTIVE" and r["field_counter"] == 9
    env.aw.tv_says(d["ip"], batch=(8, 9))                            # the TV supplies the new field's counters
    r = ime(env, d)
    assert r["library_counters"] == {"ime_counter": 8, "field_counter": 9} and r["tv_field_counter_differs"] is False
    assert send(env, d, "b").json()["ok"] and env.aw.text_counters[-1] == (d["ip"], 8, 9)


def test_a_new_session_starts_without_the_old_ime_state(env):
    d = google(env)
    assert send(env, d, "a").json()["ok"]
    env.aw.devices[d["ip"]]["field"] = False
    env.manager.android.ime_wait = 0.3
    env.aw.drop(d["ip"], recover_after=None)
    time.sleep(0.3)
    r = ime(env, d)
    assert r["ime_ready"] is False                                   # whatever the old session knew is gone


# ----------------------------------------------------------------------------- one persistent session ---- #
def test_status_listen_send_backspace_and_diagnostics_all_use_one_session(env):
    d = google(env)
    base = env.aw.connects.count(d["ip"])                           # pairing verified the credential with its own short connection
    listen(env, d)
    status(env, d)
    assert send(env, d, "abc").json()["ok"]
    assert env.client.post("/api/text/key", json={"device_id": d["id"], "expected_ip": d["ip"], "key": "backspace", "count": 2}).json()["ok"]
    env.client.post(f"/api/diagnostics/{d['id']}/ime/send-test")
    ime(env, d)
    assert env.aw.connects.count(d["ip"]) == base + 1, env.aw.connects
    assert [k for (ip, k, _dir) in env.aw.sent if ip == d["ip"]].count(67) == 2           # KEYCODE_DEL on the same session


def test_the_only_remote_construction_site_requests_ime():
    import re
    hits = []
    for f in (ROOT / "app").rglob("*.py"):
        for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"\bAndroidTVRemote\(", line) and "class " not in line:
                hits.append((f.name, n, line.strip()))
    assert len(hits) == 1 and hits[0][0] == "android.py" and "enable_ime=True" in hits[0][2], hits


# ----------------------------------------------------------------------------- feature negotiation ---- #
def _cfg(code1):
    from androidtvremote2.remotemessage_pb2 import RemoteMessage
    m = RemoteMessage()
    m.remote_configure.code1 = code1
    m.remote_configure.device_info.vendor = "Google"
    return m.SerializeToString()


def test_feature_negotiation_is_traced_on_the_real_protocol_class():
    from androidtvremote2.remote import Feature
    from androidtvremote2.remotemessage_pb2 import RemoteMessage
    from test_android_ime0106 import _LOOP
    from androidtvremote2.remote import RemoteProtocol
    android_ime.install_observer()
    tl = android_ime.Timeline()
    android_ime.SINKS["10.1.1.1"] = tl
    sent = []

    class Tr:
        def get_extra_info(self, n):
            return ("10.1.1.1", 6466) if n == "peername" else None

        def write(self, b):
            sent.append(b)

        def is_closing(self):
            return False

    async def make():
        return RemoteProtocol(_LOOP.create_future(), _LOOP.create_future(), lambda *_: None, lambda *_: None, lambda *_: None, _LOOP, True, False)
    p = _LOOP.run_until_complete(make())
    p.transport = Tr()
    tv = int(Feature.PING | Feature.KEY | Feature.IME | Feature.POWER | Feature.APP_LINK)
    p._handle_message(_cfg(tv))
    k = {e["kind"]: e["detail"] for e in tl.since(0)}
    assert "IME" in k["FEATURES REQUESTED"] and "[IME requested: YES]" in k["FEATURES REQUESTED"]
    assert "IME" in k["REMOTE CONFIGURE RECEIVED"] and "[IME negotiated: YES]" in k["ACTIVE FEATURES SENT"]
    m = RemoteMessage()
    m.remote_start.started = True
    p._handle_message(m.SerializeToString())
    assert "REMOTE START RECEIVED" in [e["kind"] for e in tl.since(0)]
    snap = android_ime.snapshot(types.SimpleNamespace(_remote_message_protocol=p), True)
    assert snap["configure_received"] and snap["start_received"] and "IME" in snap["features_active"] and snap["ime_negotiated"] == "YES"


def test_a_tv_that_does_not_offer_ime_is_reported_as_not_negotiated():
    from androidtvremote2.remote import Feature, RemoteProtocol
    from test_android_ime0106 import _LOOP
    android_ime.install_observer()
    tl = android_ime.Timeline()
    android_ime.SINKS["10.1.1.2"] = tl

    class Tr:
        def get_extra_info(self, n):
            return ("10.1.1.2", 6466) if n == "peername" else None

        def write(self, b):
            pass

        def is_closing(self):
            return False

    async def make():
        return RemoteProtocol(_LOOP.create_future(), _LOOP.create_future(), lambda *_: None, lambda *_: None, lambda *_: None, _LOOP, True, False)
    p = _LOOP.run_until_complete(make())
    p.transport = Tr()
    p._handle_message(_cfg(int(Feature.PING | Feature.KEY | Feature.POWER | Feature.APP_LINK)))
    d = {e["kind"]: e["detail"] for e in tl.since(0)}
    assert "[IME requested: YES]" in d["FEATURES REQUESTED"] and "[IME negotiated: NO]" in d["ACTIVE FEATURES SENT"]
    assert android_ime.negotiated(types.SimpleNamespace(_remote_message_protocol=p)) == "NO"


# ----------------------------------------------------------------------------- operator observations ---- #
def test_virtual_keyboard_observations_are_recorded_in_the_timeline(env):
    d = google(env)
    r = env.client.post(f"/api/diagnostics/{d['id']}/ime/observe", json={"item": "virtual_keyboard_message", "value": True}).json()
    assert any("USE KEYBOARD ON MOBILE DEVICE SCREEN" in k and k.endswith("YES") for k in kinds(r))
    assert env.client.post(f"/api/diagnostics/{d['id']}/ime/observe", json={"item": "anything", "value": True}).status_code == 422


# ----------------------------------------------------------------------------- Apple trace ---- #
def test_apple_keyboard_trace_reports_companion_focus_and_feature_availability(env):
    a = apple(env)
    r = env.client.get(f"/api/diagnostics/{a['id']}/keyboard-trace").json()
    assert r["ok"] and r["companion_connected"] is True and r["focus"] == "ACTIVE"
    assert set(r["features"]) == {"TextFocusState", "TextGet", "TextSet", "TextAppend", "TextClear"} and r["features"]["TextGet"] == "Available"
    d = google(env)
    assert env.client.get(f"/api/diagnostics/{d['id']}/keyboard-trace").json()["code"] == "UNSUPPORTED"


# ----------------------------------------------------------------------------- direct tool ---- #
def _tool():
    spec = importlib.util.spec_from_file_location("ime_direct_test", ROOT / "tools" / "ime_direct_test.py")
    m = importlib.util.module_from_spec(spec)
    sys.modules["ime_direct_test"] = m
    spec.loader.exec_module(m)
    return m


def _direct(env, d, **kw):
    import fake_androidtv as fk
    tool = _tool()
    lines = []
    show, batch = kw.pop("show", None), kw.pop("batch", None)

    async def main():
        async def tv():
            await asyncio.sleep(0.15)
            if show is not None:
                env.aw.tv_says(d["ip"], show=show)
            if batch is not None:
                env.aw.tv_says(d["ip"], batch=batch)
        t = asyncio.create_task(tv())
        res = await tool.run_direct(d["ip"], env.manager.android.store, listen=0.5, remote_factory=fk.FakeRemote, out=lines.append, poll=0.05, **kw)
        await t
        return res
    return asyncio.run(main()), "\n".join(lines)


def test_direct_tool_refuses_to_send_without_ime_state_and_says_so(env):
    d = google(env)
    no_field(env, d)
    before = len(env.aw.texts)
    res, out = _direct(env, d)
    assert res["ime_ready"] is False and res["sent"] is False and len(env.aw.texts) == before
    assert "IME READY: NO" in out and "IME SESSION NOT READY" in out and "TEXT FIELD SIGNAL: NOT RECEIVED" in out and "unavailable" in out


def test_direct_tool_sends_once_the_tv_supplied_counters_and_prints_what_it_used(env):
    d = google(env)
    no_field(env, d)
    res, out = _direct(env, d, show=5, batch=(4, 3))
    assert res["ime_ready"] and res["sent"]
    assert "IME READY: YES" in out and "IME COUNTER: 4" in out and "FIELD COUNTER: 3" in out and "TEXT FIELD SIGNAL: RECEIVED" in out
    assert "IME counter used: 4   Field counter used: 3   Text length: 14" in out and "enable_ime passed to AndroidTVRemote: True" in out
    assert env.aw.text_counters[-1] == (d["ip"], 4, 3) and "hardware display" in out.lower()
    assert MARKER not in out


def test_direct_tool_force_send_and_delete_keys(env):
    d = google(env)
    no_field(env, d)
    res, out = _direct(env, d, force=True, delete=3)
    assert res["sent"] and res["deleted"] == 3 and env.aw.text_counters[-1] == (d["ip"], 0, 0)
    assert [k for (ip, k, _dir) in env.aw.sent if ip == d["ip"]].count(67) == 3
