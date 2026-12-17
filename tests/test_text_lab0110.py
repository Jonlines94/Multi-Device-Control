"""0.10.10 - Google TV Text Lab: transport abstraction, reference-equivalent message, feature profile, promotion only after a recorded VISIBLE PASS,
external-tool results, byte-equivalence with the independent kud/androidtv-remote encoder. Fake world + real protobuf. NOT hardware proof."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from app import config
from app.providers import android_text, android_transport as tr
from test_text_transport0109 import last_batch, mx, ready, row, run
from test_textinput0104 import google, send

ROOT = Path(config.STATIC_DIR).parent.parent


def post(env, d, what, body):
    return env.client.post(f"/api/diagnostics/{d['id']}/ime/transport/{what}", json=body)


def visible(env, d, run_id, seen=True):
    return post(env, d, "visible", {"run": run_id, "seen": seen}).json()


def test_native_transport_is_selectable_and_unchanged(env):
    d = google(env)
    ready(env, d, (3, 2))
    assert env.manager.android.text_method == "session" and env.manager.android.feature_profile == "default"
    env.manager.android.text_method = "native"
    assert send(env, d, "GOOGLE TV TEST").json()["ok"]
    t = last_batch(env).edit_info[0].text_field_status
    assert (t.start, t.end) == (13, 13)


def test_reference_transport_puts_the_caret_after_the_text_and_keeps_the_counters(env):
    d = google(env)
    ready(env, d, (3, 2))
    env.manager.android.text_method = "reference"
    r = send(env, d, "GOOGLE TV TEST").json()
    assert r["ok"] and r["state"] == "COMMAND_QUEUED" and r["visual_confirmation_required"]
    b = last_batch(env)
    t = b.edit_info[0].text_field_status
    assert (b.ime_counter, b.field_counter, b.edit_info[0].insert, t.start, t.end, t.value) == (3, 2, 1, 14, 14, "GOOGLE TV TEST")


def test_reference_transport_is_the_same_message_as_lab_method_b2(env):
    d = google(env)
    ready(env, d, (3, 2))
    assert run(env, d, "B2").json()["ok"]
    b2 = last_batch(env).SerializeToString()
    env.manager.android.text_method = "reference"
    assert send(env, d, "GOOGLE TV TEST").json()["ok"]
    assert last_batch(env).SerializeToString() == b2


def test_empty_text_is_still_refused_by_every_transport():
    for t in android_text.TRANSPORTS.values():
        class R:
            _remote_message_protocol = None
        with pytest.raises(Exception):
            t.deliver(R(), "")


def test_promotion_needs_a_recorded_visible_pass(env):
    d = google(env)
    ready(env, d)
    r = post(env, d, "default", {"method": "reference"})
    assert r.status_code == 409 and env.manager.android.text_method == "session"
    run_id = run(env, d, "B2").json()["run"]
    assert post(env, d, "default", {"method": "reference"}).status_code == 409          # SENT is not a pass
    visible(env, d, run_id, False)
    assert post(env, d, "default", {"method": "reference"}).status_code == 409          # a visible FAIL is not a pass
    visible(env, d, run_id, True)
    m = post(env, d, "default", {"method": "reference"}).json()
    assert m["ok"] and m["default_method"] == "reference" and env.manager.android.text_method == "reference"
    assert android_text.load_choice(env.manager.android.choice_path)["method"] == "reference"
    assert post(env, d, "default", {"method": "bogus"}).status_code == 422


def test_feature_profile_rebuilds_the_session_and_offers_voice(env):
    d = google(env)
    ready(env, d)
    n = len(env.aw.sessions)
    assert env.aw.sessions[-1].enable_voice is False
    r = post(env, d, "profile", {"profile": "reference"}).json()
    assert r["ok"] and r["feature_profile"] == "reference" and len(env.aw.sessions) == n + 1
    assert env.aw.sessions[-1].enable_voice is True and env.aw.sessions[-1].enable_ime is True
    assert android_text.load_choice(env.manager.android.choice_path)["profile"] == "reference"
    assert post(env, d, "profile", {"profile": "x"}).status_code == 422


def test_external_reference_tool_result_is_recorded_separately(env):
    d = google(env)
    ready(env, d)
    m = mx(env, d)
    assert row(m, "REF")["protocol"] == "NOT RUN"
    m = post(env, d, "external", {"seen": False}).json()
    assert row(m, "REF")["visible"] == "VISIBLE FAIL" and row(m, "REF")["protocol"] == "EXTERNAL TOOL"


def test_choice_file_survives_a_bad_file(tmp_path):
    p = tmp_path / "x.json"
    p.write_text("{not json")
    assert android_text.load_choice(p) == {"method": "session", "profile": "default"}
    android_text.save_choice(p, "reference", "reference")
    assert android_text.load_choice(p) == {"method": "reference", "profile": "reference"}


@pytest.mark.skipif(not (ROOT / "tools/reference_remote_test/node_modules").exists() or not shutil.which("node"),
                    reason="needs `npm install` in tools/reference_remote_test (development only)")
def test_bytes_equal_the_independent_kud_encoder():
    from google.protobuf.internal.encoder import _VarintBytes
    out = subprocess.run(["node", "kud_text_test.mjs", "--hex", "GOOGLE TV TEST", "3", "2"], cwd=ROOT / "tools/reference_remote_test",
                         capture_output=True, text=True, timeout=30).stdout.strip()
    raw = android_text.batch_edit_message(3, 2, "GOOGLE TV TEST", 14).SerializeToString()
    assert out == (_VarintBytes(len(raw)) + raw).hex()


def test_reference_tool_is_development_only_and_text_allow_listed():
    src = (ROOT / "tools/reference_remote_test/kud_text_test.mjs").read_text()
    assert "DEVELOPMENT ONLY" in src and "ALLOWED" in src
    assert "debug" not in src.lower().replace("no debug", "")           # never turns on the library's logging (it prints field text)
    assert "node" not in (ROOT / "requirements.txt").read_text().lower() if (ROOT / "requirements.txt").exists() else True
