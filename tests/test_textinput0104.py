"""0.10.4 - clipboard paste / text send for Apple TV and Google TV, against the fake worlds only (NOT hardware proof)."""
import json
import logging
import re
import zipfile
import io
from pathlib import Path

import pytest

from app import config
from app.services import events
from app.services.textinput import TextRejected, prepare
from conftest import add_to_fleet
from test_android import add_tv

APPLE_IP = "10.48.1.1"
SECRET = "Zq9#SecretPaste-7741"          # a recognisable marker that must never appear anywhere except on the fake TV


def apple(env, focused=True, ip=APPLE_IP, name="Guest Cabin 07"):
    env.world.add(ip, name, "ID-" + ip)
    env.world.devices[ip]["focus"] = "Focused" if focused else "Unfocused"
    return add_to_fleet(env, ip)


def google(env, ime=True):
    d = add_tv(env)
    if not ime:                                    # 0.10.6: no setting exists; "ime=False" now means the TV refuses the IME channel
        env.aw.devices[d["ip"]]["ime"] = False
    return d


def send(env, d, text, **kw):
    body = {"device_id": d["id"], "expected_ip": d["ip"], "text": text}
    body.update(kw)
    return env.client.post("/api/text/send", json=body)


def field(env, ip=APPLE_IP):
    return env.world.devices[ip]["text"]


# ------------------------------------------------------------------ preparation (unit) ---- #
@pytest.mark.parametrize("raw,expected", [
    ("test@linesdev.com", "test@linesdev.com"),
    ("https://example.com/activate", "https://example.com/activate"),
    ("Jonathan Lines", "Jonathan Lines"),
    ("ABC-123-XYZ", "ABC-123-XYZ"),
    ("Test123!@#", "Test123!@#"),
    ("hello world", "hello world"),
    ("Zoë Müller – Ñandú 日本語", "Zoë Müller – Ñandú 日本語"),
    ("  keep  inner   spaces  ", "  keep  inner   spaces  "),
])
def test_prepare_keeps_text_exactly(raw, expected):
    p = prepare(raw, "APPLE_TV")
    assert p.text == expected and p.length == len(expected) and not p.changed


@pytest.mark.parametrize("raw", ["one\ntwo", "one\r\ntwo", "one\rtwo", "one\n\n\ntwo", "one two"])
def test_prepare_turns_line_breaks_into_one_space_never_enter(raw):
    p = prepare(raw, "APPLE_TV")
    assert p.text == "one two" and p.line_breaks_replaced == 1
    assert "\n" not in p.text and "\r" not in p.text


def test_prepare_drops_leading_and_trailing_line_breaks_from_copied_lines():
    p = prepare("test@linesdev.com\r\n", "ANDROID_TV")
    assert p.text == "test@linesdev.com" and p.edges_trimmed is True


def test_prepare_removes_invisible_controls_and_counts_them():
    p = prepare("a\x00b\x07c", "APPLE_TV")
    assert p.text == "abc" and p.controls_removed == 2


def test_prepare_refuses_empty_oversize_and_unencodable():
    for bad, code in (("", "TEXT_EMPTY"), ("   \n ", "TEXT_EMPTY"), ("x" * 501, "TEXT_TOO_LARGE"), ("\ud800", "TEXT_INVALID")):
        with pytest.raises(TextRejected) as e:
            prepare(bad, "APPLE_TV")
        assert e.value.code == code
    with pytest.raises(TextRejected) as e:
        prepare("x" * 201, "ANDROID_TV")
    assert e.value.message == "Clipboard text is too large to send."
    with pytest.raises(TextRejected):
        prepare("x" * 6000, "APPLE_TV")


# ------------------------------------------------------------------------- Apple TV ---- #
@pytest.mark.parametrize("source", ["paste", "direct_paste", "textbox", "typed"])
def test_every_entry_point_uses_the_same_apple_text_path(env, source):
    d = apple(env)
    r = send(env, d, "APPLE TV CLIPBOARD TEST", source=source).json()
    assert r["ok"] is True and r["focus"] == ("UNKNOWN" if source == "typed" else "ACTIVE") and r["characters"] == 23 and r["sent"] is True
    assert field(env) == "APPLE TV CLIPBOARD TEST"
    # 0.27.7: the whole field is SET (read + set), not pyatv's append, which lost letters during live typing
    assert ("10.48.1.1", "text_set") in env.world.calls and ("10.48.1.1", "text_append") not in env.world.calls
    assert r["target"]["name"] == "Guest Cabin 07" and r["target"]["ip"] == APPLE_IP
    assert r["message"] == ("PASTE SENT" if source in ("paste", "direct_paste") else "TEXT SENT")
    assert r["readback"] == (None if source == "typed" else "MATCH") and isinstance(r["duration_ms"], int)


@pytest.mark.parametrize("text", ["test@linesdev.com", "https://example.com/activate", "Jonathan Lines", "ABC-123-XYZ",
                                  "Test123!@#", "hello world", "Zoë Müller – Ñandú 日本語 ✓"])
def test_apple_text_arrives_exactly(env, text):
    d = apple(env)
    assert send(env, d, text).json()["ok"] is True
    assert field(env) == text


def test_apple_multiline_clipboard_is_flattened_and_never_submits(env):
    d = apple(env)
    r = send(env, d, "line one\r\nline two\nline three").json()
    assert r["ok"] and field(env) == "line one line two line three"
    assert r["sanitized"]["line_breaks_replaced"] == 2
    sent_ops = [op for ip, op in env.world.calls if ip == APPLE_IP]
    assert "select" not in sent_ops and "enter" not in sent_ops


def test_apple_appends_to_existing_text(env):
    d = apple(env)
    env.world.devices[APPLE_IP]["text"] = "abc "
    assert send(env, d, "def").json()["ok"] and field(env) == "abc def"


def test_apple_no_text_focus_sends_nothing(env):
    d = apple(env, focused=False)
    r = send(env, d, "APPLE TV CLIPBOARD TEST").json()
    assert r["ok"] is False and r["code"] == "NO_FIELD" and r["sent"] is False and r["focus"] == "NOT ACTIVE"
    assert "PASTE FAILED" in r["message"] and "Guest Cabin 07" in r["message"] and "Navigate to a text field" in r["message"]
    assert field(env) == "" and (APPLE_IP, "text_append") not in env.world.calls


def test_apple_connection_loss_reports_and_does_not_retry(env):
    d = apple(env)
    env.world.devices[APPLE_IP]["fail"] = {"text_append", "text_set"}
    ops = ("text_append", "text_set")
    before = sum(1 for c in env.world.calls if c[0] == APPLE_IP and c[1] in ops)
    r = send(env, d, SECRET, sensitive=True).json()
    assert r["ok"] is False and r["sent"] is False and r["code"] != "OK"
    assert sum(1 for c in env.world.calls if c[0] == APPLE_IP and c[1] in ops) - before <= 2     # no retry loop
    assert SECRET not in json.dumps(r)


def test_apple_clear_tv_field(env):
    d = apple(env)
    env.world.devices[APPLE_IP]["text"] = "something"
    r = env.client.post("/api/text/clear", json={"device_id": d["id"], "expected_ip": d["ip"]}).json()
    assert r["ok"] and field(env) == ""
    env.world.devices[APPLE_IP]["focus"] = "Unfocused"
    r = env.client.post("/api/text/clear", json={"device_id": d["id"], "expected_ip": d["ip"]}).json()
    assert r["ok"] is False and r["code"] == "NO_FIELD"


def test_apple_live_typing_keeps_every_letter(env):
    """0.27.6 bug: typing in the live keyboard replaced the previous letter(s) with the next ones."""
    d = apple(env)
    env.world.devices[APPLE_IP]["append_replaces_last"] = True      # the real tvOS behaviour with pyatv's append
    for chunk in ("h", "el", "lo", " ", "w", "orld"):
        assert send(env, d, chunk, source="typed").json()["ok"]
    assert field(env) == "hello world"


def test_a_space_typed_on_its_own_is_sent(env):
    d = apple(env)
    for chunk in ("hello", " ", "there"):
        assert send(env, d, chunk, source="typed").json()["ok"], chunk
    assert field(env) == "hello there"
    assert send(env, d, "   ", source="paste").json()["ok"] is False      # a blank paste is still refused


# ------------------------------------------------------------------------ Google TV ---- #
def test_google_paste_uses_the_remote_v2_text_channel_after_confirmation(env):
    d = google(env)
    r = send(env, d, "GOOGLE TV CLIPBOARD TEST").json()
    assert r["ok"] is True and r["focus"] == "NOT REPORTED" and r["readback"] is None
    assert env.aw.texts == [(d["ip"], "GOOGLE TV CLIPBOARD TEST")]


def test_google_focus_is_not_reported_and_nothing_is_demanded_of_the_operator(env):
    d = google(env)
    r = send(env, d, "test@linesdev.com").json()
    assert r["ok"] is True and r["focus"] == "NOT REPORTED" and r["message"] == "PASTE COMMAND SENT"
    assert env.aw.texts == [(d["ip"], "test@linesdev.com")]
    assert "confirm_unknown_focus" not in json.dumps(r).lower()


@pytest.mark.parametrize("text", ["test@linesdev.com", "https://example.com/activate", "hello world", "Test123!@#", "Zoë Müller"])
def test_google_text_arrives_exactly(env, text):
    d = google(env)
    assert send(env, d, text).json()["ok"] is True
    assert env.aw.texts[-1][1] == text


def test_google_multiline_flattened(env):
    d = google(env)
    assert send(env, d, "a\r\nb").json()["ok"]
    assert env.aw.texts[-1][1] == "a b"


def test_google_tv_that_refuses_the_keyboard_channel_is_reported_honestly(env):
    d = google(env, ime=False)
    r = send(env, d, "x text").json()
    assert r["ok"] is False and r["code"] == "IME_NOT_NEGOTIATED" and r["sent"] is False and env.aw.texts == []
    assert "KEYBOARD CHANNEL" in r["message"] and "SETTINGS" not in r["message"].upper()


def test_google_limit_is_200_and_clear_is_unsupported(env):
    d = google(env)
    r = send(env, d, "x" * 201)
    assert r.status_code == 422 and r.json()["code"] == "TEXT_TOO_LARGE" and r.json()["message"] == "Clipboard text is too large to send."
    c = env.client.post("/api/text/clear", json={"device_id": d["id"], "expected_ip": d["ip"]}).json()
    assert c["ok"] is False and c["code"] == "UNSUPPORTED"


def test_google_connection_loss(env):
    d = google(env)
    env.aw.devices[d["ip"]]["online"] = False
    r = send(env, d, SECRET, sensitive=True).json()
    assert r["ok"] is False and r["sent"] is False and env.aw.texts == [] and SECRET not in json.dumps(r)


# ----------------------------------------------------- limits, targeting, single device ---- #
def test_oversize_clipboard_is_refused_not_sent(env):
    d = apple(env)
    for n in (501, 6000, 20000):
        r = send(env, d, "x" * n)
        assert r.status_code == 422 and r.json()["code"] == "TEXT_TOO_LARGE"
    assert field(env) == ""
    assert send(env, d, "x" * 30000).status_code == 422          # beyond the request limit too


def test_unknown_device_and_wrong_target_send_nothing(env):
    d = apple(env)
    assert env.client.post("/api/text/send", json={"device_id": 9999, "expected_ip": "10.0.0.1", "text": "x"}).status_code == 404
    r = send(env, {"id": d["id"], "ip": "10.48.9.9"}, "hello")
    assert r.status_code == 409 and r.json()["code"] == "TARGET_CHANGED"
    assert field(env) == ""
    r = env.client.post("/api/text/send", json={"device_id": d["id"], "text": "hello"})      # expected_ip is mandatory
    assert r.status_code == 422


def test_device_changing_during_paste_is_caught(env):
    d = apple(env)
    other = apple(env, ip="10.48.1.2", name="Guest Cabin 08")
    # the browser was looking at device d (ip 10.48.1.1); the record now points elsewhere -> refused
    env.db.update_device(d["id"], ip="10.48.1.77")
    r = send(env, d, "hello")
    assert r.status_code == 409 and r.json()["code"] == "TARGET_CHANGED"
    assert field(env) == "" and field(env, "10.48.1.2") == ""
    assert other["id"] != d["id"]


def test_text_cannot_be_sent_to_several_devices(env):
    a, b = apple(env), apple(env, ip="10.48.1.2", name="Two")
    for body in ({"device_ids": [a["id"], b["id"]], "expected_ip": a["ip"], "text": "x"},
                 {"device_id": [a["id"], b["id"]], "expected_ip": a["ip"], "text": "x"},
                 {"device_id": a["id"], "device_ids": [b["id"]], "expected_ip": a["ip"], "text": "x"},
                 {"device_id": a["id"], "expected_ip": a["ip"], "text": "x", "all": True}):
        assert env.client.post("/api/text/send", json=body).status_code == 422
    assert field(env) == "" and field(env, "10.48.1.2") == ""
    one = send(env, a, "only one")
    assert one.json()["ok"] and field(env) == "only one" and field(env, "10.48.1.2") == ""


# ---------------------------------------------------------- sensitive / persistence / logs ---- #
def _everything_on_disk() -> bytes:
    blob = b""
    for p in Path(config.DATA_DIR).rglob("*"):
        if p.is_file():
            blob += p.read_bytes()
    for p in Path(config.LOG_DIR).rglob("*"):
        if p.is_file():
            blob += p.read_bytes()
    return blob


def _bundle_text(env) -> str:
    r = env.client.post("/api/support-bundle", json={})
    assert r.status_code == 200, r.text                                    # the bundle really was built and inspected
    out = ""
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        for n in z.namelist():
            out += z.read(n).decode("utf-8", "ignore")
    return out


@pytest.mark.parametrize("sensitive", [True, False])
def test_text_never_in_response_console_audit_logs_disk_or_bundle(env, caplog, sensitive):
    d = apple(env)
    caplog.set_level(logging.DEBUG)
    r = send(env, d, SECRET, sensitive=sensitive)
    assert r.json()["ok"]
    assert SECRET not in r.text
    assert field(env) == SECRET                                           # it did reach the TV
    assert SECRET not in json.dumps(list(events.console._buf))
    assert SECRET not in caplog.text
    assert SECRET not in json.dumps(env.client.get("/api/activity").json() if env.client.get("/api/activity").status_code == 200 else {})
    audit = env.db.fleet.list_audit()
    assert SECRET not in json.dumps(audit, default=str) and any(a["action"] == "text_sent" for a in audit)
    assert SECRET.encode() not in _everything_on_disk()
    assert SECRET not in _bundle_text(env)
    assert SECRET not in env.client.get("/api/devices").text


def test_sensitive_activity_shows_only_the_count(env):
    d = apple(env)
    send(env, d, SECRET, sensitive=True)
    lines = [e["message"] for e in events.console._buf if "ensitive" in e["message"]]
    assert lines and "Sensitive text sent" in lines[-1] and f"{len(SECRET)} characters" in lines[-1] and "SUCCESS" in lines[-1]
    assert SECRET not in lines[-1]
    a = [x for x in env.db.fleet.list_audit() if x["action"] == "text_sent"][0]
    d_ = a["detail"] if isinstance(a["detail"], dict) else json.loads(a["detail"])
    assert d_["sensitive"] is True and d_["characters"] == len(SECRET)


def test_failure_never_leaks_text_either(env, caplog):
    d = apple(env, focused=False)
    caplog.set_level(logging.DEBUG)
    r = send(env, d, SECRET, sensitive=True)
    assert SECRET not in r.text and SECRET not in caplog.text
    assert SECRET not in json.dumps(list(events.console._buf))
    assert SECRET not in json.dumps(env.db.fleet.list_audit(), default=str)
    assert SECRET.encode() not in _everything_on_disk()


def test_validation_errors_do_not_echo_the_text(env):
    d = apple(env)
    r = send(env, d, SECRET + "x" * 600)
    assert r.status_code == 422 and SECRET not in r.text


# ---------------------------------------------------------------------- UI contract ---- #
JS = Path(config.STATIC_DIR) / "js" / "textinput.js"


def test_ui_reads_the_clipboard_only_on_explicit_action():
    src = JS.read_text()
    assert src.count("clipboard.readText") == 1                                  # only inside pasteToDevice
    body = src[src.index("async function pasteToDevice"):src.index("async function clearField")]
    assert "clipboard.readText" in body
    assert "setInterval" not in src and "requestAnimationFrame" not in src       # no polling / watching
    for banned in ("localStorage", "sessionStorage", "indexedDB", "document.cookie", "console.log"):
        assert banned not in src
    assert "'copy'" not in src and "'cut'" not in src and "clipboardchange" not in src


def test_ctrl_v_is_handled_only_by_the_live_keyboard_surface_and_never_forwarded():
    src = JS.read_text()
    assert "liveBox.addEventListener('paste'" in src
    assert "document.addEventListener" not in src and "window.addEventListener" not in src     # nothing global
    assert "e.preventDefault();" in src[src.index("liveBox.addEventListener('paste'"):src.index("liveBox.addEventListener('keydown'")]
    assert "clipboardData.getData('text/plain')" in src
    paste = src[src.index("liveBox.addEventListener('paste'"):src.index("liveBox.addEventListener('keydown'")]
    assert "/text/send" in src or "send(t, text, 'paste')" in paste
    assert "pressKey" not in paste and "send_key" not in src                                   # Ctrl+V is never turned into a key press
    assert src.count("pressKey(") == 2                                                          # definition + the Enter/arrow call only
    assert "if ((e.ctrlKey || e.metaKey) && (e.key === 'v' || e.key === 'V')) return;" in src
    assert "device_ids" not in src


def test_ui_text_box_is_a_normal_field_and_sensitive_masks_it():
    src = JS.read_text()
    assert "input.type = sensitive ? 'password' : 'text'" in src
    assert "autocomplete: 'off'" in src
    box = src[src.index("const input = h("):src.index("const sensBox")]
    assert "onpaste" not in box and "oncopy" not in box and "oncut" not in box          # native Ctrl+C / X / V untouched
