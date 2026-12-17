"""0.10.5 - keyboard readiness without a Google TV focus checkbox, Apple TV tri-state focus, backspace, forget pairing,
and the one pairing component. Fake worlds only; NOT hardware proof."""
import json
from pathlib import Path

import pytest

from app import config
from conftest import add_to_fleet
from test_android import add_tv
from test_textinput0104 import APPLE_IP, apple, field, google, send

JS = Path(config.STATIC_DIR) / "js"


def status(env, d, **q):
    r = env.client.get(f"/api/text/{d['id']}/status", params=q)
    assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------------------------------------- Apple TV focus ---- #
def test_apple_status_is_tri_state_and_unknown_is_not_not_active(env):
    d = apple(env, focused=True)
    s = status(env, d)
    assert s["focus"] == "ACTIVE" and s["readiness"] == "READY" and s["focus_reporting"] is True and s["capability"] == "SUPPORTED"
    env.world.devices[APPLE_IP]["focus"] = "Unfocused"
    assert status(env, d)["focus"] == "NOT ACTIVE"
    env.world.devices[APPLE_IP]["fail"] = {"text_get"}
    s = status(env, d)
    assert s["focus"] == "UNKNOWN" and s["readiness"] == "READY"          # could not be read: never treated as NOT ACTIVE


def test_apple_not_paired_blocks_keyboard_with_a_pairing_reason(env):
    env.world.add("10.48.1.9", "New ATV", "ID9", paired=False)
    row = add_to_fleet(env, "10.48.1.9")
    env.db.update_device(row["id"], companion_paired=False)
    s = status(env, row)
    assert s["readiness"] == "BLOCKED" and s["blocker"] == "PAIRING" and "Pair this device" in s["reason"]


# -------------------------------------------------------------------------- Google TV ---- #
def test_google_ready_when_paired_and_text_input_on_with_no_focus_demand(env):
    d = google(env)
    s = status(env, d)
    assert s["readiness"] == "READY" and s["focus"] == "UNKNOWN" and s["focus_reporting"] is False and s["capability"] == "SUPPORTED"
    r = send(env, d, "GOOGLE TV TEST").json()                              # no checkbox, no confirmation field
    assert r["ok"] is True and env.aw.texts == [(d["ip"], "GOOGLE TV TEST")]


def test_google_text_input_off_and_unpaired_are_distinct_blockers(env):
    d = google(env, ime=False)
    assert send(env, d, "x").json()["code"] == "IME_NOT_NEGOTIATED"        # the session is now up and the TV did not accept IME
    s = status(env, d)
    assert s["readiness"] == "BLOCKED" and s["blocker"] == "IME_NOT_NEGOTIATED" and s["capability"] == "SUPPORTED"
    u = add_tv(env, ip="10.48.52.61", mac="AA:BB:CC:11:22:44", paired=False)
    s = status(env, u)
    assert s["readiness"] == "BLOCKED" and s["blocker"] == "PAIRING" and s["pairing_state"] != "PAIRED"
    r = send(env, u, "hello").json()
    assert r["ok"] is False and r["sent"] is False and env.aw.texts == []


def test_confirm_unknown_focus_field_is_gone(env):
    d = google(env)
    r = env.client.post("/api/text/send", json={"device_id": d["id"], "expected_ip": d["ip"], "text": "x y", "confirm_unknown_focus": True})
    assert r.status_code == 422


# ----------------------------------------------------------------------------- backspace ---- #
def key(env, d, count=1, **kw):
    body = {"device_id": d["id"], "expected_ip": d["ip"], "key": "backspace", "count": count}
    body.update(kw)
    return env.client.post("/api/text/key", json=body)


def test_apple_backspace_removes_last_characters_via_text_set(env):
    d = apple(env)
    env.world.devices[APPLE_IP]["text"] = "hello"
    assert key(env, d).json()["ok"] and field(env) == "hell"
    assert key(env, d, 3).json()["ok"] and field(env) == "h"
    assert key(env, d, 5).json()["ok"] and field(env) == ""
    assert key(env, d).json()["ok"] and field(env) == ""                  # nothing left: harmless


def test_google_backspace_is_a_real_delete_key_press(env):
    d = google(env)
    assert key(env, d, 3).json()["ok"] is True
    assert [k for ip, k, _ in env.aw.sent if ip == d["ip"]] == [67, 67, 67]


def test_backspace_is_single_device_and_target_checked(env):
    d = apple(env)
    assert key(env, d, device_ids=[d["id"]]).status_code == 422
    assert key(env, d, expected_ip="10.9.9.9").status_code == 409
    assert env.client.post("/api/text/key", json={"device_id": d["id"], "expected_ip": d["ip"], "key": "enter"}).status_code == 422


# ----------------------------------------------------------------- forget / re-pair ---- #
def test_forget_pairing_needs_confirmation_and_really_forgets_google_tv(env):
    d = add_tv(env)
    assert env.client.post(f"/api/devices/{d['id']}/forget-pairing", json={}).status_code == 422
    assert env.client.post(f"/api/devices/{d['id']}/forget-pairing", json={"confirm": True}).json()["ok"] is True
    row = next(x for x in env.client.get("/api/devices").json()["devices"] if x["id"] == d["id"])
    assert row["paired"] is False and row["pairing_state"] in ("UNPAIRED", "CREDENTIAL_MISSING")
    r = env.client.post(f"/api/remote/{d['id']}/home").json()
    assert r["ok"] is False


def test_forget_pairing_apple_clears_the_flag(env):
    d = apple(env)
    r = env.client.post(f"/api/devices/{d['id']}/forget-pairing", json={"confirm": True})
    assert r.status_code == 200 and r.json()["ok"] is True
    row = env.db.get_device(d["id"])
    assert not row["companion_paired"]


# ---------------------------------------------------------------------- UI contracts ---- #
def src(name):
    return (JS / name).read_text()


def test_no_focus_checkbox_in_the_keyboard_ui():
    t = src("textinput.js")
    assert "A text field is open on the TV" not in t and "confirm_unknown_focus" not in t and "confirmFocus" not in t
    assert "Open a text field on the TV. Typing starts as soon as it appears." in t and "Settings" not in t and "turned off" not in t


def test_one_pairing_component_used_everywhere():
    for name in ("fleet.js", "drawer.js", "discovery.js", "commissioning.js", "devicemodal.js", "wizard.js", "discdiag.js", "textinput.js", "pairqueue.js"):
        s = src(name)
        assert "/pair/start" not in s and "/pair/finish" not in s, name           # only pairing.js talks to the pairing API
    assert "/pair/start" in src("pairing.js") and "/pair/finish" in src("pairing.js")
    for name in ("fleet.js", "drawer.js", "discovery.js", "pairqueue.js"):
        assert "pairDevice" in src(name), name
    assert "openPairModal" in src("textinput.js") and "openPairModal" in src("pairstate.js")


def test_live_keyboard_key_mapping_and_escape_stop():
    t = src("textinput.js")
    for needle in ("'Escape'", "'Backspace'", "'Enter'", "ArrowUp", "/text/key", "'select'"):
        assert needle in t, needle
    assert "document.addEventListener" not in t and "window.addEventListener" not in t     # no global keyboard capture


# ----------------------------------------------------------- add & pair / live row update ---- #
def test_add_then_pair_from_the_devices_page_updates_the_row_without_a_refresh(env):
    from test_android import tv, pair
    tv(env)                                                   # discovered, not yet in the fleet
    row = env.client.post("/api/devices", json={"ip": "10.48.52.60", "provider": "ANDROID_TV"}).json()["device"]   # ADD (then) PAIR
    before = next(x for x in env.client.get("/api/devices").json()["devices"] if x["id"] == row["id"])
    assert before["paired"] is False and before["pairing_state"] == "UNPAIRED"
    pair(env, "10.48.52.60")
    after = next(x for x in env.client.get("/api/devices").json()["devices"] if x["id"] == row["id"])
    assert after["paired"] is True and after["pairing_state"] == "PAIRED"
    assert env.client.post(f"/api/remote/{row['id']}/home").json()["ok"] is True       # usable at once, no re-pairing


def test_pairing_failure_states_are_distinct_for_the_failed_filter(env):
    d = add_tv(env)
    ref = env.manager.android.store.lookup_ip(d["ip"])[0]
    import os
    for p in env.manager.android.store.paths_ref(ref):
        os.remove(p)
    row = next(x for x in env.client.get("/api/devices").json()["devices"] if x["id"] == d["id"])
    assert row["pairing_state"] == "CREDENTIAL_MISSING"        # the Devices page files this under "Pairing failed" and offers Pair


def test_devices_page_has_pair_button_filter_and_queue():
    f = src("fleet.js")
    assert "['failed', 'Pairing failed']" in f and "['unpaired', 'Not paired']" in f and "pair-btn" in f
    assert "openPairQueue" in f and "require pairing" in f
    q = src("pairqueue.js")
    assert "one at a time" in q.lower() and "Completed:" in q
    assert "Promise.all" not in q and "forEach(async" not in q          # never paired in bulk / unattended


def test_discovery_offers_add_and_pair_and_add_only():
    s = src("discovery.js")
    assert "'Add & pair'" in s and "'Add only'" in s and "addOne(c, true)" in s


def test_drawer_has_pairing_on_top_and_confirmed_advanced_actions():
    d = src("drawer.js")
    assert d.index("pairBox, info") < d.index("text: 'Remote'")
    p = src("pairstate.js")
    assert "confirmDialog" in p and "forget-pairing" in p and "confirm: true" in p


def test_pairing_dialog_has_safe_failure_reasons_and_progress():
    p = src("pairing.js")
    for needle in ("Incorrect code", "Pairing timed out", "Credential could not be saved", "Authenticated connection failed", "Try again", "PAIRING FAILED", "PAIRED ✓", "Verifying credential and connecting"):
        assert needle in p, needle
    assert "Traceback" not in p
