"""GOOGLE TV TEXT TRANSPORT TEST - ENGINEERING ONLY (never reachable from the operator text UI).

Several LEGITIMATE Remote v2 ways of getting printable text into a Google TV text field, each runnable alone so a hardware run can tell
them apart. All of them use the persistent, paired Remote v2 session the remote keys already use. No ADB, no Cast, no Developer Mode.

  A   androidtvremote2 send_text() as shipped (RemoteImeBatchEdit, insert=1, start=end=len-1, counters from the library)
  B1  the same message built EXPLICITLY here (control: must be byte-identical to A)
  B2  explicit batch edit, caret AFTER the inserted text (start=end=len)
  B3  explicit batch edit, caret at 0 (insert into an empty field / at the start)
  B4  explicit batch edit with the field counter taken from the TV's latest RemoteImeKeyInject (the IME target's own counter)
  B5  explicit batch edit with ime_counter + 1 ("the next edit")
  C   printable characters as Remote v2 KEY events (KEYCODE_A.., Shift via START_LONG/END_LONG) - the same channel DEL/ENTER work on

Every result has two SEPARATE parts: the protocol status (what the library/transport did) and the visible result (what the engineer saw
on the television: VISIBLE PASS / VISIBLE FAIL). A protocol status is never turned into a visible result. Only the engineering allow-list
of test strings can be sent, and text is never logged: the diagnostics hold lengths, counters and structure.
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from androidtvremote2.remotemessage_pb2 import (RemoteDirection, RemoteEditInfo, RemoteImeBatchEdit, RemoteImeObject, RemoteKeyCode,
                                               RemoteMessage)

from app.providers import android_ime

METHODS: Dict[str, str] = {
    "A": "androidtvremote2 send_text() as shipped (native)",
    "B1": "explicit IME batch edit, start=end=len-1 (control for A)",
    "B2": "explicit IME batch edit, start=end=len (caret after the text) = what the independent reference libraries send",
    "B3": "explicit IME batch edit, start=end=0",
    "B4": "explicit IME batch edit, field counter from the TV's key-inject target",
    "B5": "explicit IME batch edit, ime_counter + 1",
    "B6": "GoogleTVImeSession edit (the product default): generation-checked counters, tracked caret",
    "C": "printable characters as Remote v2 key events",
}
EXTERNAL = "REF"             # @kud/androidtv-remote run by tools/reference_remote_test (outside this process); only its VISIBLE result is recorded here
ALLOWED_TEXTS = android_ime.SAFE_TEST_TEXTS

_PUNCT = {" ": "KEYCODE_SPACE", "@": "KEYCODE_AT", ".": "KEYCODE_PERIOD", ",": "KEYCODE_COMMA", "-": "KEYCODE_MINUS"}


class TransportRefused(Exception):
    """Nothing was sent. `code` says why."""

    def __init__(self, code: str, text: str) -> None:
        super().__init__(text)
        self.code, self.text = code, text


def keymap(text: str) -> List[Tuple[str, bool]]:
    """text -> [(KEYCODE name, shift)]. A character with no plain key (needs a layout or AltGr) refuses the whole run."""
    out: List[Tuple[str, bool]] = []
    for ch in text:
        if "a" <= ch <= "z":
            out.append(("KEYCODE_" + ch.upper(), False))
        elif "A" <= ch <= "Z":
            out.append(("KEYCODE_" + ch, True))
        elif "0" <= ch <= "9":
            out.append(("KEYCODE_" + ch, False))
        elif ch in _PUNCT:
            out.append((_PUNCT[ch], False))
        else:
            raise TransportRefused("UNMAPPABLE_CHARACTER", "A CHARACTER HAS NO PLAIN KEY ON THE REMOTE KEY CHANNEL - NOTHING WAS SENT")
    return out


def key_steps(text: str) -> List[Tuple[str, str]]:
    """The exact (KEYCODE, direction) sequence method C sends. Shift is held with START_LONG / released with END_LONG around a capital."""
    steps: List[Tuple[str, str]] = []
    for code, shift in keymap(text):
        if shift:
            steps.append(("KEYCODE_SHIFT_LEFT", "START_LONG"))
        steps.append((code, "SHORT"))
        if shift:
            steps.append(("KEYCODE_SHIFT_LEFT", "END_LONG"))
    return steps


def plan(method: str, text: str, snap: Dict[str, Any]) -> Dict[str, Any]:
    """The parameters a B method will put in the message (counters, start, end). Raises TransportRefused when it cannot be built honestly."""
    lib = snap.get("library_counters") or {}
    ime, fld = lib.get("ime_counter"), lib.get("field_counter")
    if ime is None or fld is None:
        raise TransportRefused("NO_COUNTERS", "THE TV HAS NOT GIVEN ANY IME COUNTERS IN THIS SESSION - NOTHING WAS SENT")
    n = len(text)
    if method in ("A", "B1"):
        return {"ime_counter": ime, "field_counter": fld, "start": n - 1, "end": n - 1}
    if method == "B2":
        return {"ime_counter": ime, "field_counter": fld, "start": n, "end": n}
    if method == "B3":
        return {"ime_counter": ime, "field_counter": fld, "start": 0, "end": 0}
    if method == "B4":
        kf = (snap.get("ime_target") or {}).get("key_field_counter")
        if kf is None:
            raise TransportRefused("NO_KEY_INJECT", "THE TV HAS NOT SENT A KEY-INJECT TARGET YET - NOTHING WAS SENT")
        return {"ime_counter": ime, "field_counter": kf, "start": n - 1, "end": n - 1}
    if method == "B5":
        return {"ime_counter": ime + 1, "field_counter": fld, "start": n - 1, "end": n - 1}
    raise TransportRefused("BAD_METHOD", "UNKNOWN METHOD")


def build(p: Dict[str, Any], text: str) -> RemoteMessage:
    msg = RemoteMessage()
    obj = RemoteImeObject(start=p["start"], end=p["end"], value=text)
    edit = RemoteEditInfo(insert=1, text_field_status=obj)
    msg.remote_ime_batch_edit.CopyFrom(RemoteImeBatchEdit(ime_counter=p["ime_counter"], field_counter=p["field_counter"], edit_info=[edit]))
    return msg


def matrix(device: Any) -> Dict[str, Any]:
    """The test matrix: connection / IME state / target / counters, then one row per method with protocol status and the visible result."""
    snap = device.ime_info()
    rows = []
    for m, label in METHODS.items():
        last = next((r for r in reversed(device.transport_results) if r["method"] == m), None)
        rows.append({"method": m, "label": label,
                     "protocol": (last or {}).get("protocol", "NOT RUN"), "visible": (last or {}).get("visible", "NOT RECORDED"),
                     "run": (last or {}).get("run"), "detail": (last or {}).get("detail"), "params": (last or {}).get("params"),
                     "text": (last or {}).get("text")})
    ext = next((r for r in reversed(device.transport_results) if r["method"] == EXTERNAL), None)
    rows.append({"method": EXTERNAL, "label": "independent implementation @kud/androidtv-remote (development tool, run outside the controller)",
                 "protocol": "EXTERNAL TOOL" if ext else "NOT RUN", "visible": (ext or {}).get("visible", "NOT RECORDED"), "run": (ext or {}).get("run"),
                 "detail": None, "params": None, "text": None})
    tgt = snap.get("ime_target") or {}
    return {
        "remote_connected": snap["remote_connected"], "ime_negotiated": snap["ime_negotiated"], "ime_ready": snap["ime_ready"],
        "ime_ready_text": snap["ime_ready_text"],
        "ime_target": tgt.get("package"), "ime_target_label": tgt.get("label"), "ime_target_is_launcher": tgt.get("is_launcher"),
        "counters_belong_to": tgt.get("counters_belong_to"),
        "field_counter": (snap.get("library_counters") or {}).get("field_counter"),
        "ime_counter": (snap.get("library_counters") or {}).get("ime_counter"),
        "tv_field_counter": snap.get("field_counter"), "key_field_counter": tgt.get("key_field_counter"),
        "stale_target": bool(snap.get("target_changed_since_counters")),
        "warning": ("THE IME TARGET CHANGED AFTER THE COUNTERS WERE RECEIVED - THE COUNTERS MAY BE STALE. OPEN THE TEXT FIELD AGAIN"
                    if snap.get("target_changed_since_counters") else
                    "THE IME TARGET IS A THIRD-PARTY APP (EXPECTED IN APPS-ONLY MODE, WHERE NATIVE SEARCH IS DISABLED) - RECORD IT WITH THE RESULT" if tgt.get("package") and not tgt.get("is_launcher") else None),
        "session": snap.get("session"),
        "default_method": device.owner.text_method, "feature_profile": device.owner.feature_profile,
        "features_active": snap.get("features_active"), "features_tv": snap.get("features_tv"),
        "methods": rows, "allowed_texts": list(ALLOWED_TEXTS), "library_version": snap.get("library_version"),
    }


async def run(device: Any, method: str, text: str, delay: float = 0.08, wait: float = 2.0) -> Dict[str, Any]:
    """Run ONE method once, on the device's persistent session. Returns the result row (protocol status only; visible = NOT RECORDED)."""
    if method not in METHODS:
        raise TransportRefused("BAD_METHOD", "UNKNOWN METHOD")
    if text not in ALLOWED_TEXTS:
        raise TransportRefused("TEXT_NOT_ALLOWED", "ONLY THE ENGINEERING TEST TEXTS CAN BE SENT HERE")
    await device.ensure_connected()
    at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    seq0 = device.ime_log.seq
    run_id = len(device.transport_results) + 1
    row: Dict[str, Any] = {"run": run_id, "method": method, "at": at, "chars": len(text), "text": text, "visible": "NOT RECORDED",
                           "protocol": "REFUSED", "detail": None, "params": None}
    device.transport_results.append(row)
    try:
        if method in ("A", "B6"):
            await device.send_text(text, method="native" if method == "A" else "session")
            lt = device.last_text or {}
            row["params"] = {"ime_counter": lt.get("ime_counter"), "field_counter": lt.get("field_counter"),
                             "start": lt.get("start", len(text) - 1), "end": lt.get("end", len(text) - 1)}
        elif method == "C":
            steps = key_steps(text)                                     # refuses before anything is sent
            ok, why = await device.wait_ime_ready()
            if why == "NOT_NEGOTIATED":
                raise TransportRefused("IME_NOT_NEGOTIATED", "THE TV DID NOT ACCEPT THE KEYBOARD CHANNEL - NOTHING WAS SENT")
            device.ime_log.add("TEST C KEY SEQUENCE START", f"{len(steps)} key events for {len(text)} characters")
            for code, direction in steps:
                await device._call("transport.key", lambda r, c=code, d=direction: r.send_key_command(c, d), retry=False)
                await asyncio.sleep(delay)
            device.ime_log.add("TEST C KEY SEQUENCE SENT", f"{len(steps)} key events", chars=len(text))
            row["params"] = {"key_events": len(steps), "shift_events": sum(1 for c, _ in steps if c == "KEYCODE_SHIFT_LEFT")}
        else:
            ok, why = await device.wait_ime_ready()
            if not ok:
                raise TransportRefused("IME_NOT_READY", "KEYBOARD NOT READY - " + android_ime.READY_TEXT.get(why, why).upper() + ". NOTHING WAS SENT")
            p = plan(method, text, device.ime_info())
            msg = build(p, text)

            def go(r: Any) -> None:
                proto = r._remote_message_protocol
                if hasattr(proto, "_reset_idle_disconnect_task"):
                    proto._reset_idle_disconnect_task()
                proto._send_message(msg)
            await device._call("transport.ime_batch_edit", go, retry=False)
            row["params"] = p
            device.ime_log.add(f"TEST {method} IME BATCH EDIT SENT",
                               f"{len(text)} characters; ime {p['ime_counter']} field {p['field_counter']} start {p['start']} end {p['end']}", chars=len(text))
        await asyncio.sleep(wait)
        after = device.ime_log.since(seq0)
        bad = [e["kind"] for e in after if e["kind"] in ("RemoteError", "CONNECTION CLOSED")]
        row["protocol"] = "PROTOCOL ERROR" if bad else "SENT"
        row["detail"] = ("TV REPORTED: " + ", ".join(bad)) if bad else "COMMAND HANDED TO THE TRANSPORT - NOT PROOF THE TEXT WAS APPLIED"
        row["tv_ime_traffic_after"] = [e["kind"] for e in after if e["kind"].startswith("RemoteIme")][:6]
    except TransportRefused as exc:
        row["protocol"], row["detail"], row["code"] = "REFUSED", exc.text, exc.code
        device.ime_log.add(f"TEST {method} NOT SENT", exc.code)
    except Exception as exc:  # noqa: BLE001
        name = type(exc).__name__
        row["protocol"], row["detail"], row["code"] = ("REFUSED" if name.startswith("Ime") else "FAILED"), name, name
        device.ime_log.add(f"TEST {method} FAILED", name)
    return row


def mark_visible(device: Any, run_id: int, seen: bool) -> Dict[str, Any]:
    """Record what the engineer saw. Separate from the protocol status and never inferred."""
    for r in device.transport_results:
        if r["run"] == run_id:
            r["visible"] = "VISIBLE PASS" if seen else "VISIBLE FAIL"
            device.ime_log.add(f"OPERATOR: TEST {r['method']} " + r["visible"], "operator observation of the television")
            return r
    raise TransportRefused("NO_SUCH_RUN", "NO SUCH TEST RUN")


def record_external(device: Any, seen: bool) -> Dict[str, Any]:
    """The engineer ran tools/reference_remote_test/kud_text_test.mjs against the same TV and records what the television showed."""
    row = {"run": len(device.transport_results) + 1, "method": EXTERNAL, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "chars": 14, "text": "GOOGLE TV TEST", "protocol": "EXTERNAL TOOL", "detail": "run outside the controller", "params": None,
           "visible": "VISIBLE PASS" if seen else "VISIBLE FAIL"}
    device.transport_results.append(row)
    device.ime_log.add(f"OPERATOR: TEST {EXTERNAL} " + row["visible"], "independent implementation, operator observation of the television")
    return row


def passed(device: Any, method: str) -> bool:
    """Has this method a recorded VISIBLE PASS on this TV in this session? (the only thing that may promote it to the default)"""
    return any(r["method"] == method and r["visible"] == "VISIBLE PASS" for r in device.transport_results)
