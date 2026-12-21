"""0.10.11 - GoogleTVImeSession: show request / key inject / batch edit build ONE session state; target changes invalidate it; edits are numbered,
use the newest field counter of the current generation and a tracked caret; live typing never stalls. Fake world + real protobuf. NOT hardware proof."""
import json
import time
from pathlib import Path

from app import config
from app.providers.android_ime_session import GoogleTVImeSession
from test_ime_investigation0107 import MARKER, SECRET, ime, kinds, listen
from test_text_transport0109 import last_batch
from test_textinput0104 import google, send

ROOT = Path(config.STATIC_DIR).parent.parent
LAUNCHER = "com.google.android.apps.tv.launcherx"


def fresh(env, d, wait=0.3):
    env.aw.devices[d["ip"]]["field"] = False            # the TV starts with no text field
    env.manager.android.ime_wait = wait
    listen(env, d)


def session(env, d):
    return GoogleTVImeSession.of(env.manager.android._by_id[d["id"]].remote)


def counters(env):
    return env.aw.text_counters[-1][1:]


def test_a_show_request_is_a_first_class_event_that_makes_the_session_ready(env):
    d = google(env)
    fresh(env, d)
    assert ime(env, d)["ime_ready"] is False
    env.aw.tv_says(d["ip"], show=7)
    s = session(env, d).snapshot()
    assert s["ready"] and s["basis"] == "FIELD_STATUS" and s["field_counter"] == 7 and s["ime_counter"] == 0 and s["generation"] == 0
    assert send(env, d, "GOOGLE TV TEST").json()["ok"] and counters(env) == (0, 7)
    b = last_batch(env)
    assert b.edit_info[0].text_field_status.start == b.edit_info[0].text_field_status.end == 14


def test_batch_edit_supplies_the_ime_counter_and_the_newest_field_counter_wins(env):
    d = google(env)
    fresh(env, d)
    env.aw.tv_says(d["ip"], batch=(3, 2))
    assert session(env, d).snapshot()["basis"] == "BATCH_EDIT"
    assert send(env, d, "a").json()["ok"] and counters(env) == (3, 2)
    env.aw.tv_says(d["ip"], show=9)                      # the TV announced a newer field AFTER that batch edit
    assert send(env, d, "b").json()["ok"] and counters(env) == (3, 9)


def test_a_new_field_ends_the_generation_and_old_counters_are_never_used(env):
    d = google(env)
    fresh(env, d)
    env.aw.tv_says(d["ip"], show=4)
    env.aw.tv_says(d["ip"], batch=(2, 4))
    assert session(env, d).snapshot()["generation"] == 0
    env.aw.tv_says(d["ip"], pkg=LAUNCHER, key_field=5)   # status for ANOTHER field: this is a different text target
    s = session(env, d).snapshot()
    assert s["generation"] == 1 and s["invalidated_by"] == "FIELD CHANGED" and s["ready"]          # ready only because THIS status describes the new field
    assert s["field_counter"] == 5 and s["ime_counter"] == 0                                         # the old batch edit's ime counter (2) is gone
    assert "IME SESSION INVALIDATED" in kinds(ime(env, d))


def test_an_app_change_without_new_field_state_is_stale_and_blocks_sending(env):
    d = google(env)
    fresh(env, d)
    env.aw.tv_says(d["ip"], pkg=LAUNCHER)
    env.aw.tv_says(d["ip"], batch=(1, 1))
    assert send(env, d, "a").json()["ok"]
    n = len(env.aw.texts)
    env.aw.tv_says(d["ip"], pkg="ar.tvplayer.tv")        # another app now owns the keyboard; the TV has not described its field yet
    r = ime(env, d)
    assert r["ime_ready"] is False and r["ime_ready_reason"] == "STALE" and r["ime_target"]["package"] == "ar.tvplayer.tv"
    out = send(env, d, "b").json()
    assert out["ok"] is False and out["code"] == "IME_NOT_READY" and len(env.aw.texts) == n
    env.aw.tv_says(d["ip"], batch=(1, 3))                # the new target describes itself
    assert send(env, d, "c").json()["ok"] and counters(env) == (1, 3)


def test_edits_are_numbered_and_the_caret_follows_our_own_inserts_and_deletes(env):
    d = google(env)
    fresh(env, d)
    env.aw.tv_says(d["ip"], batch=(1, 1))
    pos = []
    for chunk in ("hel", "lo ", "wor", "ld"):
        assert send(env, d, chunk, source="typed").json()["ok"]
        t = last_batch(env).edit_info[0].text_field_status
        pos.append((t.start, t.end, t.value))
    # a Remote v2 edit carries the WHOLE field: sending only "lo " made the TV replace "hel" with it (0.27.6 bug)
    assert pos == [(3, 3, "hel"), (6, 6, "hello "), (9, 9, "hello wor"), (11, 11, "hello world")]
    assert session(env, d).snapshot()["edits_sent"] == 4
    assert env.client.post("/api/text/key", json={"device_id": d["id"], "expected_ip": d["ip"], "key": "backspace", "count": 4}).json()["ok"]
    assert send(env, d, "x", source="typed").json()["ok"] and last_batch(env).edit_info[0].text_field_status.start == 8     # 11 - 4 + 1
    assert last_batch(env).edit_info[0].text_field_status.value == "hello wx"
    env.aw.tv_says(d["ip"], show=1, **{})               # the TV reports its own caret again: our tracking resets to it
    assert session(env, d).snapshot()["caret"] == 0


def test_the_tvs_selection_is_the_starting_caret(env):
    from androidtvremote2.remotemessage_pb2 import RemoteMessage
    d = google(env)
    fresh(env, d)
    m = RemoteMessage()
    t = m.remote_ime_show_request.remote_text_field_status
    t.counter_field, t.start, t.end, t.value = 3, 5, 5, "hello"
    for s in env.aw.sessions_of(d["ip"]):
        s._proto._handle_message(m.SerializeToString())
    snap = session(env, d).snapshot()
    assert snap["caret"] == 5 and snap["field_chars"] == 5 and snap["selection"] == [5, 5]
    assert send(env, d, "ab").json()["ok"] and last_batch(env).edit_info[0].text_field_status.start == 7
    assert last_batch(env).edit_info[0].text_field_status.value == "helloab"     # inserted at the TV's caret, whole field sent
    assert "hello" not in json.dumps(ime(env, d))        # the field's own content is never kept


def test_typed_text_never_waits_for_a_missing_field(env):
    d = google(env)
    fresh(env, d, wait=5.0)
    t0 = time.monotonic()
    r = send(env, d, "a", source="typed").json()
    assert r["ok"] is False and r["code"] == "IME_NOT_READY" and time.monotonic() - t0 < 2.0 and env.aw.texts == []


def test_status_endpoint_says_waiting_then_ready(env):
    d = google(env)
    fresh(env, d)
    s = env.client.get(f"/api/text/{d['id']}/status").json()
    assert s["text_state"] == "WAITING FOR TEXT FIELD" and s["ime_ready"] is False
    env.aw.tv_says(d["ip"], show=2)
    s = env.client.get(f"/api/text/{d['id']}/status").json()
    assert s["text_state"] == "TEXT FIELD READY" and s["ime_ready"] is True


def test_nothing_sensitive_is_logged_by_the_session(env):
    d = google(env)
    fresh(env, d)
    env.aw.tv_says(d["ip"], show=2, pkg=LAUNCHER, key_field=2)
    assert send(env, d, SECRET).json()["ok"]
    blob = json.dumps(ime(env, d)) + json.dumps(session(env, d).snapshot())
    assert SECRET not in blob and MARKER not in blob


def test_lab_method_b6_is_the_product_edit_and_is_promoted_only_after_a_visible_pass(env):
    from test_text_transport0109 import run, ready
    d = google(env)
    ready(env, d, (3, 2))
    r = run(env, d, "B6").json()
    assert r["ok"] and r["result"]["params"]["ime_counter"] == 3 and r["result"]["params"]["field_counter"] == 2 and r["result"]["params"]["end"] == 14
    env.manager.android.text_method = "native"
    assert env.client.post(f"/api/diagnostics/{d['id']}/ime/transport/default", json={"method": "session"}).status_code == 409
    env.client.post(f"/api/diagnostics/{d['id']}/ime/transport/visible", json={"run": r["run"], "seen": True})
    assert env.client.post(f"/api/diagnostics/{d['id']}/ime/transport/default", json={"method": "session"}).json()["ok"]


def test_a_rebuilt_connection_inherits_nothing(env):
    d = google(env)
    listen(env, d)
    env.aw.tv_says(d["ip"], batch=(4, 4))
    assert session(env, d).snapshot()["ready"]
    env.aw.devices[d["ip"]]["field"] = False              # the next session starts with no text field
    env.manager.android.ime_wait = 0.2
    env.aw.drop(d["ip"], recover_after=None)
    time.sleep(0.3)
    n = len(env.aw.texts)
    r = send(env, d, "a", source="typed").json()
    assert r["ok"] is False and len(env.aw.texts) == n          # no stale counters are reused on a dead / new connection


def test_live_keyboard_contract_in_the_browser_code():
    t = (ROOT / "app/static/js/textinput.js").read_text(encoding="utf-8")
    assert "WAITING FOR TEXT FIELD" in t and "TEXT FIELD READY" in t and "LIVE_POLL_MS" in t
    assert "document.addEventListener('keydown'" not in t and "window.addEventListener('keydown'" not in t        # never a global hook
    assert "if (e.key === 'Escape') { e.preventDefault(); setLive(false); return; }" in t                      # Escape stops locally, never reaches the TV
    assert "TYPE_BUFFER_MS = 50" in t


def test_the_session_is_the_only_text_path_and_apple_is_untouched():
    import re
    src = (ROOT / "app/providers/android.py").read_text(encoding="utf-8")
    assert "android_text.transport(" in src and src.count("r.send_text(") == 0
    assert "android_ime_session" not in (ROOT / "app/services/apple_tv.py").read_text(encoding="utf-8")
