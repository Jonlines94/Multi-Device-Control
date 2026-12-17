"""0.10.7 - Google TV IME investigation tooling: safe event timeline, A-J cause classification, IME Test endpoints and the direct-library tool.
Fake worlds + real protobuf. NOT hardware proof - the real Google TV Streamer 4K has not been tested from here."""
import asyncio
import importlib.util
import json
import sys
from pathlib import Path

from app import config
from app.providers import android_ime
from test_android import add_tv
from test_textinput0104 import google, send

ROOT = Path(config.STATIC_DIR).parent.parent
MARKER = "FIELD-TEXT-MARKER"
SECRET = "Zq9#TypedSecret-3310"


def ime(env, d, **q):
    r = env.client.get(f"/api/diagnostics/{d['id']}/ime", params=q)
    assert r.status_code == 200, r.text
    return r.json()


def kinds(r):
    return [e["kind"] for e in r["timeline"]]


def listen(env, d):
    r = env.client.post(f"/api/diagnostics/{d['id']}/ime/listen").json()
    assert r["ok"], r
    return r


# ------------------------------------------------------------------------------------ timeline ---- #
def test_listen_connects_and_the_timeline_tells_the_story_in_order(env):
    d = google(env)
    r0 = ime(env, d)
    assert r0["state"] == "DISCONNECTED" and r0["timeline"] == []
    r = listen(env, d)
    k = [x for x in kinds(r) if not x.startswith("RemoteIme")]
    assert k[:4] == ["REMOTE CONNECTION ESTABLISHED", "IME SUPPORT ENABLED", "IME NEGOTIATED YES", "WAITING FOR TEXT FIELD"]
    assert r["ime_negotiated"] == "YES" and r["remote_connected"] and r["show_request_received"] is False


def test_show_request_is_reported_with_safe_metadata_and_no_field_text(env):
    d = google(env)
    listen(env, d)
    env.aw.tv_says(d["ip"], show=9)
    r = ime(env, d)
    ev = [e for e in r["timeline"] if e["kind"] == "RemoteImeShowRequest"][0]
    assert ev["detail"].startswith("TEXT FIELD DETECTED") and ev["counter_field"] == 9 and ev["value_chars"] == len(MARKER)
    assert r["show_request_received"] and r["text_field_status_received"] and r["focus"] == "ACTIVE" and r["field_counter"] == 9
    assert MARKER not in json.dumps(r)


def test_batch_edit_from_the_tv_sets_the_counters_the_library_will_use(env):
    d = google(env)
    listen(env, d)
    env.aw.tv_says(d["ip"], batch=(4, 2))
    r = ime(env, d)
    assert r["batch_edit_received"] and r["library_counters"] == {"ime_counter": 4, "field_counter": 2}
    assert send(env, d, "GOOGLE TV TEST").json()["ok"]
    assert env.aw.text_counters[-1] == (d["ip"], 4, 2)
    assert ime(env, d)["last_text_send"]["ime_counter"] == 4


def test_show_request_alone_leaves_the_library_counters_at_zero_and_that_is_reported(env):
    """The library takes the counters only from a batch edit. A show request alone leaves 0/0 - exactly what the hardware test must reveal."""
    d = google(env)
    env.aw.devices[d["ip"]]["field"] = False            # this TV sends no counters when the session starts
    listen(env, d)
    env.aw.tv_says(d["ip"], show=7)
    r = ime(env, d)
    assert r["library_counters"] == {"ime_counter": 0, "field_counter": 0} and r["field_counter"] == 7
    states = {c["code"]: c["state"] for c in r["causes"]}
    assert states["A"] == "NO" and states["B"] == "NO" and states["D"] == "YES" and states["E"] == "YES"
    assert [c["code"] for c in r["causes"]] == list("ABCDEFGHIJ")


def test_no_ime_traffic_at_all_is_cause_a_and_b(env):
    d = google(env)
    env.aw.devices[d["ip"]]["field"] = False
    r = listen(env, d)
    states = {c["code"]: c["state"] for c in r["causes"]}
    assert states["A"] == "YES" and states["B"] == "YES" and states["C"] == "NO" and states["G"] == "NO"


# ------------------------------------------------------------------------------------ SEND TEST TEXT ---- #
def test_send_test_text_sends_exactly_the_fixed_string_and_reports_levels(env):
    d = google(env)
    r = env.client.post(f"/api/diagnostics/{d['id']}/ime/send-test").json()
    assert r["ok"] and r["sent"] and r["test_text"] == "GOOGLE TV TEST" and "CHECK THE TELEVISION" in r["message"], {k: r.get(k) for k in ("code", "message", "exception")}
    assert env.aw.texts == [(d["ip"], "GOOGLE TV TEST")]
    lt = r["last_text_send"]
    assert lt["result"] == "SUCCESS" and lt["level"] == "TEXT COMMAND SENT" and lt["tv_responded"] is False and lt["chars"] == 14
    assert "TEXT COMMAND SENT" in kinds(r)
    assert r["levels"][0] == "TEXT COMMAND SENT" and "VISUALLY VERIFIED" in r["levels"][2]
    assert r["causes"][8]["code"] == "I" and r["causes"][8]["state"] == "UNKNOWN"          # only the television can answer this one


def test_ime_traffic_after_the_send_is_shown_but_is_not_called_proof(env):
    d = google(env)
    listen(env, d)
    assert send(env, d, "ABC").json()["ok"]
    env.aw.tv_says(d["ip"], batch=(1, 1))
    lt = ime(env, d)["last_text_send"]
    assert lt["tv_responded"] and "NOT" in lt["level"].upper() and "not proof" in lt["level"]
    assert lt.get("visual") is None


def test_operator_confirmation_is_the_only_thing_that_marks_it_visually_verified(env):
    d = google(env)
    env.client.post(f"/api/diagnostics/{d['id']}/ime/send-test")
    r = env.client.post(f"/api/diagnostics/{d['id']}/ime/confirm", json={"seen": True}).json()
    assert r["last_text_send"]["visual"] == "VERIFIED" and "OPERATOR: TEXT VISUALLY VERIFIED" in kinds(r)
    r = env.client.post(f"/api/diagnostics/{d['id']}/ime/confirm", json={"seen": False}).json()
    assert r["last_text_send"]["visual"] == "NOT VISIBLE"


def test_refused_ime_is_cause_c_with_the_exception_named_not_collapsed(env):
    d = google(env, ime=False)
    r = env.client.post(f"/api/diagnostics/{d['id']}/ime/send-test").json()
    assert r["ok"] is False and r["sent"] is False and r["exception"] == "ImeNotNegotiated" and env.aw.texts == []
    states = {c["code"]: c["state"] for c in r["causes"]}
    assert states["C"] == "YES" and states["H"] == "YES"
    assert "TEXT NOT SENT - IME SESSION NOT READY" in kinds(r)


def test_unpaired_device_is_cause_g(env):
    u = add_tv(env, ip="10.48.52.61", mac="AA:BB:CC:11:22:44", paired=False)
    r = ime(env, u)
    assert {c["code"]: c["state"] for c in r["causes"]}["G"] == "YES"


def test_nothing_typed_or_on_screen_appears_in_any_ime_response(env):
    d = google(env)
    listen(env, d)
    env.aw.tv_says(d["ip"], show=3)
    assert send(env, d, SECRET).json()["ok"]
    for url in (f"/api/diagnostics/{d['id']}/ime", f"/api/text/{d['id']}/status", "/api/console"):
        t = env.client.get(url).text
        assert SECRET not in t and MARKER not in t, url
    assert SECRET not in json.dumps(env.client.post(f"/api/diagnostics/{d['id']}/ime/listen").json())


def test_apple_tv_is_refused_not_faked(env):
    from test_textinput0104 import apple
    a = apple(env)
    for call in (lambda: env.client.post(f"/api/diagnostics/{a['id']}/ime/send-test"), lambda: env.client.post(f"/api/diagnostics/{a['id']}/ime/listen")):
        assert call().json()["code"] == "UNSUPPORTED"
    assert env.aw.texts == []


def test_classify_is_pure_and_names_all_ten_causes():
    info = {"remote_connected": True, "show_request_received": True, "text_field_status_received": True, "ime_negotiated": "YES",
            "batch_edit_received": True, "library_counters": {"ime_counter": 3, "field_counter": 1}, "device_errors": 1, "library_version": "0.3.2"}
    c = {x["code"]: x for x in android_ime.classify(info, pairing_state="PAIRED", sent=True, responded=True, device_version="14")}
    assert list(c) == list("ABCDEFGHIJ")
    assert c["F"]["state"] == "YES" and c["H"]["state"] == "NO" and c["J"]["state"] == "UNKNOWN" and "0.3.2" in c["J"]["evidence"]


# ------------------------------------------------------------------------------------ direct tool ---- #
def _tool():
    spec = importlib.util.spec_from_file_location("ime_direct_test", ROOT / "tools" / "ime_direct_test.py")
    m = importlib.util.module_from_spec(spec)
    sys.modules["ime_direct_test"] = m
    spec.loader.exec_module(m)
    return m


def _run_tool(env, d, *, show=None, batch=None, seed=False, send_it=True):
    import fake_androidtv as fk
    tool = _tool()
    lines = []

    async def main():
        async def tv():
            await asyncio.sleep(0.15)
            if show is not None:
                env.aw.tv_says(d["ip"], show=show)
            if batch is not None:
                env.aw.tv_says(d["ip"], batch=batch)
        t = asyncio.create_task(tv())
        res = await tool.run_direct(d["ip"], env.manager.android.store, listen=0.5, send=send_it, seed=seed, remote_factory=fk.FakeRemote,
                                    out=lines.append, poll=0.05)
        await t
        return res
    return asyncio.run(main()), "\n".join(lines)


def test_direct_tool_uses_the_stored_credential_connects_waits_and_sends(env, monkeypatch):
    import fake_androidtv as fk
    monkeypatch.setattr(asyncio, "sleep", asyncio.sleep)
    d = google(env)
    before = len(env.aw.texts)
    res, out = _run_tool(env, d, show=5, batch=(2, 1))
    assert res["ok"] and res["sent"] and res["batch_edit"] and res["show_request"]
    assert "REMOTE V2 CONNECTED" in out and "IME negotiated: YES" in out and "RemoteImeShowRequest" in out and "TEXT FIELD DETECTED" in out
    assert "send_text() returned normally (14 characters)" in out and "LOOK AT THE TELEVISION" in out
    assert env.aw.texts[before:] == [(d["ip"], "GOOGLE TV TEST")] and env.aw.text_counters[-1] == (d["ip"], 2, 1)
    assert MARKER not in out and "FIELD-TEXT" not in out


def test_direct_tool_seed_experiment_is_explicit_and_only_for_a_show_request_without_batch_edit(env):
    d = google(env)
    env.aw.devices[d["ip"]]["field"] = False
    n = len(env.aw.texts)
    res, out = _run_tool(env, d, show=6, seed=True)
    assert res.get("seeded") and "EXPERIMENT" in out and env.aw.text_counters[-1] == (d["ip"], 0, 6)
    res, out = _run_tool(env, d, show=6, seed=False)
    assert not res.get("seeded") and res["sent"] is True and len(env.aw.texts) == n + 2           # a show request alone is READY now (0.10.11); the library still uses its own counters


def test_direct_tool_without_a_credential_says_so(env):
    import fake_androidtv as fk
    tool = _tool()
    lines = []
    res = asyncio.run(tool.run_direct("10.9.9.9", env.manager.android.store, listen=0.1, remote_factory=fk.FakeRemote, out=lines.append))
    assert res["reason"] == "NO_CREDENTIAL" and "Pair it" in lines[0]


def test_direct_tool_does_not_enable_the_library_debug_log():
    src = (ROOT / "tools" / "ime_direct_test.py").read_text()
    assert "setLevel" not in src and "basicConfig" not in src and "logging" not in src.replace("DEBUG LOG", "")


# ------------------------------------------------------------------------------------ UI ---- #
def test_ime_test_view_is_wired_and_has_the_requested_wording():
    js = Path(config.STATIC_DIR) / "js"
    t = (js / "imetest.js").read_text(encoding="utf-8")
    for s in ("Google TV IME Trace", "SEND GOOGLE TV TEST", "START IME TRACE", "IME READY", "IME SESSION NOT READY", "TEXT FIELD SIGNAL", "IME show request received", "Text field status received",
              "IME key inject received", "IME enabled by controller", "Field counter", "IME counter", "send_text available", "Event timeline",
              "GOOGLE TV TEST is visible"):
        assert s in t, s
    assert "cast" not in t.lower()
    assert "imetest.js" in (js / "diagnostics.js").read_text(encoding="utf-8") and "imeTest" in (js / "diagnostics.js").read_text(encoding="utf-8")
