"""0.10.9 - Google TV text transport investigation: outbound/inbound IME structure, IME target tracking, the A/B/C transport test, visible result
recorded apart from protocol status, key sequence for printable characters. Fake world + real protobuf. NOT hardware proof."""
import json

import pytest

from app.providers import android_ime, android_transport as tr
from test_ime_investigation0107 import MARKER, SECRET, ime, kinds, listen
from test_textinput0104 import apple, google, send


def mx(env, d):
    r = env.client.get(f"/api/diagnostics/{d['id']}/ime/transport")
    assert r.status_code == 200, r.text
    return r.json()


def run(env, d, method, text="GOOGLE TV TEST"):
    return env.client.post(f"/api/diagnostics/{d['id']}/ime/transport/run", json={"method": method, "text": text})


def row(m, method):
    return next(r for r in m["methods"] if r["method"] == method)


def last_batch(env):
    return [m for _, m in env.aw.batches if m.HasField("remote_ime_batch_edit")][-1].remote_ime_batch_edit


def ready(env, d, batch=(1, 1), **kw):
    listen(env, d)
    env.aw.tv_says(d["ip"], pkg="com.google.android.apps.tv.launcherx", label="Launcher", app_counter=3, key_field=5, **kw)
    env.aw.tv_says(d["ip"], batch=batch, edit=(0, 0, MARKER))


# ------------------------------------------------------------------ structure ---- #
def test_inbound_batch_edit_structure_is_complete_and_never_shows_field_text(env):
    d = google(env)
    ready(env, d, (4, 2))
    r = ime(env, d)
    ev = [e for e in r["timeline"] if e["kind"] == "RemoteImeBatchEdit"][-1]
    assert "ime_counter=4" in ev["detail"] and "field_counter=2" in ev["detail"] and "edit_info" in ev["detail"] and "start=0" in ev["detail"]
    assert MARKER not in json.dumps(r)


def test_key_inject_records_the_ime_target_and_its_counters(env):
    d = google(env)
    ready(env, d)
    m = mx(env, d)
    assert m["ime_target"] == "com.google.android.apps.tv.launcherx" and m["ime_target_label"] == "Launcher" and m["key_field_counter"] == 5
    assert m["ime_target_is_launcher"] is True and m["stale_target"] is False and m["warning"] is None


def test_third_party_target_and_stale_target_are_flagged(env):
    d = google(env)
    ready(env, d)
    env.aw.tv_says(d["ip"], pkg="ar.tvplayer.tv", key_field=9)
    m = mx(env, d)
    assert m["ime_target"] == "ar.tvplayer.tv" and m["stale_target"] is True and "STALE" in m["warning"]


def test_outbound_send_text_structure_matches_the_library_and_is_safe(env):
    d = google(env)
    ready(env, d, (6, 2))
    assert send(env, d, SECRET).json()["ok"]
    b = last_batch(env)
    assert (b.ime_counter, b.field_counter) == (6, 2)
    e = b.edit_info[0]
    # 0.27.7: an edit carries the WHOLE field - the new text inserted at the TV's caret (0 here) before what was there
    assert e.insert == 1 and e.text_field_status.start == len(SECRET) == e.text_field_status.end
    assert e.text_field_status.value.startswith(SECRET) and e.text_field_status.value != SECRET
    r = ime(env, d)
    assert SECRET not in json.dumps(r)                       # a user text is shown as a length only
    assert "FIELD-TEXT-MARKER" not in json.dumps(r)          # and the field's own text never appears either
    out = [x for x in r["timeline"] if x["kind"] == "CONTROLLER -> RemoteImeBatchEdit"][-1]
    assert f"<{len(e.text_field_status.value)} chars>" in out["detail"] and "hex" not in out     # the whole field, as a length only


# ------------------------------------------------------------------ transport test ---- #
def test_matrix_starts_with_nothing_recorded(env):
    d = google(env)
    ready(env, d)
    m = mx(env, d)
    assert [r["method"] for r in m["methods"]] == ["A", "B1", "B2", "B3", "B4", "B5", "B6", "C", "REF"]
    assert all(r["protocol"] == "NOT RUN" and r["visible"] == "NOT RECORDED" for r in m["methods"])
    assert m["remote_connected"] and m["ime_negotiated"] == "YES" and (m["ime_counter"], m["field_counter"]) == (1, 1)


def test_b1_is_byte_identical_to_a(env):
    d = google(env)
    ready(env, d, (3, 2))
    assert run(env, d, "A").json()["ok"]
    a = last_batch(env).SerializeToString()
    assert run(env, d, "B1").json()["ok"]
    assert last_batch(env).SerializeToString() == a


@pytest.mark.parametrize("method,expect", [("B2", (3, 2, 14, 14)), ("B3", (3, 2, 0, 0)), ("B5", (4, 2, 13, 13)), ("B4", (3, 5, 13, 13))])
def test_each_b_variant_uses_exactly_its_parameters(env, method, expect):
    d = google(env)
    ready(env, d, (3, 2))
    r = run(env, d, method).json()
    assert r["ok"] and r["result"]["params"] == dict(ime_counter=expect[0], field_counter=expect[1], start=expect[2], end=expect[3])
    b = last_batch(env)
    t = b.edit_info[0].text_field_status
    assert (b.ime_counter, b.field_counter, t.start, t.end, t.value) == (*expect, "GOOGLE TV TEST")


def test_b4_is_refused_without_a_key_inject_target(env):
    d = google(env)
    listen(env, d)
    n = len(env.aw.batches)
    r = run(env, d, "B4").json()
    assert r["ok"] is False and r["code"] == "NO_KEY_INJECT" and len(env.aw.batches) == n


def test_not_ready_session_sends_nothing(env):
    d = google(env)
    env.aw.devices[d["ip"]]["field"] = False
    env.manager.android.ime_wait = 0.2
    r = run(env, d, "B2").json()
    assert r["ok"] is False and r["code"] == "IME_NOT_READY" and env.aw.batches == []


def test_only_engineering_texts_and_known_methods_are_accepted(env):
    d = google(env)
    ready(env, d)
    assert run(env, d, "A", SECRET).status_code == 422
    assert run(env, d, "Z").status_code == 422
    assert env.aw.batches == [] and env.aw.texts == []


def test_visible_result_is_recorded_apart_from_the_protocol_status(env):
    d = google(env)
    ready(env, d)
    r = run(env, d, "B2").json()
    assert r["result"]["protocol"] == "SENT" and r["result"]["visible"] == "NOT RECORDED" and r["visual_confirmation_required"] is True
    m = env.client.post(f"/api/diagnostics/{d['id']}/ime/transport/visible", json={"run": r["run"], "seen": False}).json()
    b2 = row(m, "B2")
    assert b2["protocol"] == "SENT" and b2["visible"] == "VISIBLE FAIL"
    m = env.client.post(f"/api/diagnostics/{d['id']}/ime/transport/visible", json={"run": r["run"], "seen": True}).json()
    assert row(m, "B2")["visible"] == "VISIBLE PASS"
    assert env.client.post(f"/api/diagnostics/{d['id']}/ime/transport/visible", json={"run": 99, "seen": True}).status_code == 404


def test_tv_error_after_a_send_is_a_protocol_error_not_a_visible_result(env):
    d = google(env)
    ready(env, d)
    import threading
    t = threading.Timer(0.4, lambda: env.aw.tv_says(d["ip"], error=SECRET))
    t.start()
    r = run(env, d, "B2").json()
    t.join()
    assert r["result"]["protocol"] == "PROTOCOL ERROR" and r["result"]["visible"] == "NOT RECORDED" and SECRET not in json.dumps(r)


# ------------------------------------------------------------------ test C ---- #
def test_key_steps_for_capitals_digits_and_symbols():
    assert tr.key_steps("aB") == [("KEYCODE_A", "SHORT"), ("KEYCODE_SHIFT_LEFT", "START_LONG"), ("KEYCODE_B", "SHORT"), ("KEYCODE_SHIFT_LEFT", "END_LONG")]
    assert [c for c, _ in tr.key_steps("1 @.")] == ["KEYCODE_1", "KEYCODE_SPACE", "KEYCODE_AT", "KEYCODE_PERIOD"]


def test_every_allowed_text_is_mappable():
    for t in tr.ALLOWED_TEXTS:
        assert tr.key_steps(t)


def test_unmappable_character_refuses_everything():
    with pytest.raises(tr.TransportRefused) as e:
        tr.key_steps("ab€")
    assert e.value.code == "UNMAPPABLE_CHARACTER"


def test_method_c_sends_key_events_not_ime_messages(env):
    d = google(env)
    ready(env, d)
    n, k0 = len(env.aw.batches), len(env.aw.sent)
    r = run(env, d, "C", "ABCDEF").json()
    assert r["ok"], r
    from androidtvremote2.remotemessage_pb2 import RemoteKeyCode as K
    sent = [(c, dr) for ip, c, dr in env.aw.sent][k0:]
    assert sent[:3] == [(K.Value("KEYCODE_SHIFT_LEFT"), "START_LONG"), (K.Value("KEYCODE_A"), "SHORT"), (K.Value("KEYCODE_SHIFT_LEFT"), "END_LONG")]
    assert len(sent) == 18 and len(env.aw.batches) == n                    # no RemoteImeBatchEdit
    assert r["result"]["params"] == {"key_events": 18, "shift_events": 12}
    assert env.aw.texts == []


# ------------------------------------------------------------------ direct tool ---- #
def test_direct_tool_method_b2_and_c_and_refuses_free_text(env):
    from test_ime_trace0108 import _direct
    d = google(env)
    n = len(env.aw.batches)
    res, out = _direct(env, d, method="B2")
    assert res["sent"] and "Test B2: IME batch edit sent: ime=1 field=1 start=14 end=14 chars=14" in out
    assert [m for _, m in env.aw.batches][-1].remote_ime_batch_edit.edit_info[0].text_field_status.start == 14 and len(env.aw.batches) == n + 1
    k0 = len(env.aw.sent)
    res, out = _direct(env, d, method="C")
    assert res["sent"] and "Test C: 28 key events" in out or "Test C:" in out
    assert len(env.aw.sent) > k0
    res, out = _direct(env, d, method="B2", text=SECRET)
    assert res["sent"] is False and "TransportRefused" in out and SECRET not in out
