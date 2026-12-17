"""Keyboard diagnostics: each text operation tested on its own, honest about pyatv's silent no-ops."""
from conftest import add_to_fleet

TEXT = "DESTINY TEST"


def _dev(env, ip="10.48.1.1"):
    env.world.add(ip, "KB TV", "KBID1")
    return add_to_fleet(env, ip)["id"]


def _kb(env, did, test):
    r = env.client.post(f"/api/diagnostics/{did}/keyboard/{test}")
    assert r.status_code == 200, r.text
    return r.json()


def test_no_focused_field_is_reported_not_faked(env):
    did = _dev(env)
    env.world.devices["10.48.1.1"]["focus"] = "Unfocused"
    for t in ("clear", "append", "set"):
        r = _kb(env, did, t)
        assert r["ok"] is False and r["code"] == "NO_FIELD", r
        assert "NOTHING WAS SENT" in r["message"]
    assert env.world.devices["10.48.1.1"]["text"] == ""
    g = _kb(env, did, "get")
    assert g["code"] == "NO_FIELD" and g["focus"] == "NOT FOCUSED"


def test_each_operation_verified_by_read_back(env):
    did = _dev(env)
    env.world.devices["10.48.1.1"]["focus"] = "Focused"
    assert _kb(env, did, "focus")["focus"] == "FOCUSED"
    r = _kb(env, did, "set")
    assert r["ok"] and r["match"] and r["length"] == len(TEXT)
    r = _kb(env, did, "append")
    assert r["ok"] and r["length"] == len(TEXT) * 2
    g = _kb(env, did, "get")
    assert g["ok"] and g["length"] == len(TEXT) * 2
    r = _kb(env, did, "clear")
    assert r["ok"] and r["length"] == 0


def test_text_content_never_returned(env):
    did = _dev(env)
    env.world.devices["10.48.1.1"]["focus"] = "Focused"
    env.world.devices["10.48.1.1"]["text"] = "somebody-secret"
    for t in ("get", "focus"):
        assert "somebody-secret" not in str(_kb(env, did, t))


def test_failure_exposes_exact_code(env):
    did = _dev(env)
    env.world.devices["10.48.1.1"]["focus"] = "Focused"
    env.world.devices["10.48.1.1"]["fail"] = {"text_get"}
    r = _kb(env, did, "get")
    assert r["ok"] is False and r["code"] != "OK" and r["message"]


def test_unknown_test_404(env):
    did = _dev(env)
    assert env.client.post(f"/api/diagnostics/{did}/keyboard/nope").status_code == 404


def test_mismatch_is_exposed(env):
    did = _dev(env)
    env.world.devices["10.48.1.1"].update(focus="Focused", max_len=5)   # a field that truncates
    r = _kb(env, did, "set")
    assert r["ok"] is False and r["code"] == "MISMATCH" and r["length"] == 5 and r["expected_length"] == len(TEXT)
