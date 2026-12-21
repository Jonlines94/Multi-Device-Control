"""Android TV Remote v2 IME state (0.10.6, timeline and classification 0.10.7), read from the traffic androidtvremote2 already receives.

What the installed library (0.3.2) does with the TV's IME messages:
  * remote_ime_key_inject   -> updates `current_app` only (its text_field_status is ignored)
  * remote_ime_batch_edit   -> stores `ime_counter` / `ime_field_counter` (the ONLY source of the counters send_text uses) and nothing else
  * remote_ime_show_request -> NOT handled (logged as "Unhandled" and dropped); it carries a RemoteTextFieldStatus whose `counter_field`
                               the library never copies into `ime_field_counter`
  * send_text(text)         -> RemoteImeBatchEdit(ime_counter=self.ime_counter, field_counter=self.ime_field_counter,
                               edit_info=[RemoteEditInfo(insert=1, text_field_status=RemoteImeObject(start=len-1, end=len-1, value=text))]).
                               Both counters start at 0 and change only when the TV sends a remote_ime_batch_edit. The TV never acknowledges it.
This module observes the same messages a second time, read-only, and keeps COUNTS, COUNTER VALUES, LENGTHS, MESSAGE TYPES and TIMES.
It never keeps `value` (the field's current text) or `label`, so no field content can leak.

Focus state, strongest the protocol supports:
  ACTIVE    a RemoteImeShowRequest carrying a RemoteTextFieldStatus arrived: the TV asked for text entry into an editable field
  UNKNOWN   nothing positive has been seen (or what was seen is no longer current: the foreground app changed)
  INACTIVE  reserved. The message set has no 'field closed' message, so nothing produces it. UNKNOWN is never INACTIVE.
UNKNOWN never blocks sending."""
from __future__ import annotations

import logging
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Deque, Dict, List, Optional

log = logging.getLogger("atvfc.android.ime")

ACTIVE, INACTIVE, UNKNOWN = "ACTIVE", "INACTIVE", "UNKNOWN"
IME_FEATURE_BIT = 2 ** 2          # androidtvremote2.remote.Feature.IME
QUIET = {"remote_ping_request", "remote_ping_response"}          # heartbeat noise: counted, not listed


# The ONLY strings the engineering diagnostics may show in full. Anything else is reduced to its length.
SAFE_TEST_TEXTS = ("GOOGLE TV TEST", "ABCDEF", "abcdef", "123456", "hello world", "test@linesdev.com")


def safe_value(v: str) -> str:
    return v if v == "" or v in SAFE_TEST_TEXTS else f"<{len(v)} chars>"


def _repeated(f: Any) -> bool:
    return bool(f.is_repeated) if hasattr(f, "is_repeated") else f.label == f.LABEL_REPEATED


def describe(msg: Any, _app: bool = False) -> str:
    """Compact STRUCTURE of a protobuf message for the diagnostics: every field name and number, nested messages, repeated entries and
    unknown field numbers. Strings are shown only when they are an exact engineering test text (safe_value), an app package or an app label;
    every other string is reduced to its length. Never raises."""
    try:
        from google.protobuf.unknown_fields import UnknownFieldSet
        is_app = msg.DESCRIPTOR.name == "RemoteAppInfo"
        parts: List[str] = []
        always = msg.DESCRIPTOR.name in ("RemoteImeBatchEdit", "RemoteEditInfo", "RemoteImeObject", "RemoteTextFieldStatus")
        items = list(msg.ListFields())
        if always:                                    # proto3 omits zero values; for the IME messages a 0 (start=0, counter 0) is evidence, so show it
            have = {f.name for f, _ in items}
            items += [(f, getattr(msg, f.name)) for f in msg.DESCRIPTOR.fields if f.name not in have and f.type != f.TYPE_MESSAGE
                      and not _repeated(f) and f.type != f.TYPE_STRING]
            items.sort(key=lambda fv: fv[0].number)
        for f, v in items:
            def one(x: Any) -> str:
                if f.type == f.TYPE_MESSAGE:
                    return "{" + describe(x) + "}"
                if f.type == f.TYPE_STRING:
                    return x if (is_app and f.name in ("app_package", "label")) else safe_value(x)
                return str(x)
            if _repeated(f):
                parts.append(f"{f.name}[" + ", ".join(one(x) for x in v) + "]")
            else:
                parts.append(f"{f.name}={one(v)}" if f.type != f.TYPE_MESSAGE else f"{f.name}{one(v)}")
        try:
            for u in UnknownFieldSet(msg):
                parts.append(f"unknown#{u.field_number}")
        except Exception:  # noqa: BLE001
            pass
        return " ".join(parts) or "(empty)"
    except Exception:  # noqa: BLE001
        return "(unreadable)"


class Timeline:
    """Per-device ordered list of SAFE events (kind + short metadata, never field or typed text). Survives reconnects."""

    def __init__(self, size: int = 300) -> None:
        self.events: Deque[Dict[str, Any]] = deque(maxlen=size)
        self.seq = 0

    def add(self, kind: str, detail: str = "", **meta: Any) -> int:
        self.seq += 1
        self.events.append({"seq": self.seq, "time": datetime.now(timezone.utc).strftime("%H:%M:%S.%f")[:-3], "kind": kind,
                            "detail": detail, **meta})
        return self.seq

    def since(self, seq: int = 0, limit: int = 200) -> List[Dict[str, Any]]:
        return [e for e in self.events if e["seq"] > seq][-limit:]


# ip -> the device's timeline. The observer finds it from the connection's peer address, so events that arrive while the
# session is still starting are not lost.
SINKS: Dict[str, Timeline] = {}



class Hidden:
    """Field text held for the keyboard (a Remote v2 edit carries the whole field). Its repr / str never show the
    content, so it cannot reach a log, a status page or a report by accident."""
    __slots__ = ("value",)

    def __init__(self, value: str) -> None:
        self.value = value

    def __repr__(self) -> str:
        return f"<field text: {len(self.value)} characters>"

    __str__ = __repr__

@dataclass
class ImeState:
    messages: int = 0
    show_requests: int = 0
    key_injects: int = 0
    batch_edits: int = 0
    errors: int = 0
    field_status_received: bool = False
    field_counter: Optional[int] = None                 # counter_field of the latest show request / key inject status
    ime_counter: Optional[int] = None                   # from the latest batch edit (what the library will use)
    batch_field_counter: Optional[int] = None           # field_counter of the latest batch edit (what the library will use)
    focus: str = UNKNOWN
    focus_since: Optional[float] = None                 # monotonic
    app_package: Optional[str] = None                   # latest foreground app the TV reported (package name only)
    focus_app: Optional[str] = None                     # the foreground app when the field signal arrived
    other_messages: int = 0                             # every other non-heartbeat message type seen
    configure_received: bool = False
    start_received: bool = False
    requested_features: Optional[str] = None
    tv_features: Optional[str] = None
    active_features: Optional[str] = None
    last_show_counter: Optional[int] = None             # counter_field of the latest show request (the TV's current field)
    closed: bool = False
    app_label: Optional[str] = None                     # the label the TV gave the current IME target app
    app_counter: Optional[int] = None                   # RemoteAppInfo.counter of the latest key inject
    key_field_counter: Optional[int] = None             # counter_field of the latest key inject's text field status
    last_key_seq: int = 0
    batch_seq: int = 0
    batch_app: Optional[str] = None                     # the IME target at the moment the latest batch edit arrived
    last_outbound: Optional[str] = None                 # structure of the latest RemoteImeBatchEdit WE sent
    # ---- GoogleTVImeSession state (kept current by the observer; see android_ime_session.py) ----
    generation: int = 0                                 # +1 every time the TV's text target changes (app, field) or the session restarts
    fresh_batch: bool = False                           # a RemoteImeBatchEdit arrived in THIS generation
    fresh_status: bool = False                          # a text-field status (show request / key inject) arrived in THIS generation
    status_counter: Optional[int] = None                # counter_field of the latest field status in this generation
    sel_start: Optional[int] = None                     # selection of the TV's field (positions only, never its content)
    sel_end: Optional[int] = None
    value_chars: Optional[int] = None                   # length of the TV's field content
    field_text: Optional["Hidden"] = None               # the field's content, IN MEMORY ONLY for the field being typed in (never logged or saved):
                                                        # a Remote v2 edit carries the WHOLE field, so the keyboard must know what is there
    caret: Optional[int] = None                         # where the NEXT insert lands: sel_end, then advanced by our own inserts/deletes
    out_seq: int = 0                                    # outgoing edits in this session
    last_incoming: Optional[str] = None                 # kind of the latest incoming IME message
    invalidated: Optional[str] = None                   # why the previous generation ended (None while the first one lives)
    status_after_batch: bool = False                    # the latest field status is newer than the latest batch edit
    tl: Optional[Timeline] = None
    own: Deque[Dict[str, Any]] = field(default_factory=lambda: deque(maxlen=60))

    def note(self, kind: str, detail: str = "", **meta: Any) -> int:
        if self.tl is not None:
            return self.tl.add(kind, detail, **meta)
        self.own.append({"seq": len(self.own) + 1, "kind": kind, "detail": detail, **meta})
        return len(self.own)


def bump(s: "ImeState", why: str) -> None:
    """The TV's text target changed: counters and field state of the previous generation must never be used again."""
    if not (s.fresh_batch or s.fresh_status or s.batch_edits or s.show_requests or s.key_injects):
        return                                              # nothing has been learned yet: nothing to invalidate
    s.generation += 1
    s.fresh_batch = s.fresh_status = s.status_after_batch = False
    s.caret = s.sel_start = s.sel_end = s.value_chars = None
    s.field_text = None
    s.invalidated = why
    s.focus, s.focus_since = UNKNOWN, time.monotonic()
    s.note("IME SESSION INVALIDATED", f"{why}; generation {s.generation}; waiting for the TV's new field state", generation=s.generation)


def _status(s: "ImeState", t: Any, kind: str) -> Dict[str, Any]:
    """Absorb a RemoteTextFieldStatus (positions and counter only)."""
    if s.status_counter is not None and t.counter_field != s.status_counter:
        bump(s, "FIELD CHANGED")
    s.status_counter, s.fresh_status, s.status_after_batch = t.counter_field, True, True
    s.sel_start, s.sel_end, s.value_chars = t.start, t.end, len(t.value)
    s.field_text = Hidden(t.value)
    s.caret = t.end
    s.last_incoming = kind
    return {"counter_field": t.counter_field, "start": t.start, "end": t.end, "value_chars": len(t.value), "generation": s.generation}


def features_text(value: Any) -> str:
    """'KEY, IME, POWER, ...' for a Feature flag value (names only)."""
    try:
        from androidtvremote2.remote import Feature
        f = Feature(int(value))
        names = [m.name for m in Feature if m.name and m in f and m.value]
        return ", ".join(names) or "none"
    except Exception:  # noqa: BLE001
        return str(value)


def _peer_ip(proto: Any) -> Optional[str]:
    try:
        return proto.transport.get_extra_info("peername")[0]
    except Exception:  # noqa: BLE001
        return None


def state_for(proto: Any) -> ImeState:
    st = getattr(proto, "_atvfc_ime", None)
    if st is None:
        st = ImeState(tl=SINKS.get(_peer_ip(proto) or ""))
        proto._atvfc_ime = st
    return st


def observe_outbound(proto: Any, msg: Any) -> None:
    """Called for every message WE send. Records the STRUCTURE of a RemoteImeBatchEdit (counters, edit type, selection, text length)."""
    if not msg.HasField("remote_ime_batch_edit"):
        return
    s = state_for(proto)
    b = msg.remote_ime_batch_edit
    struct = describe(b)
    s.last_outbound = struct
    values = [e.text_field_status.value for e in b.edit_info if e.HasField("text_field_status")]
    meta: Dict[str, Any] = {"ime_counter": b.ime_counter, "field_counter": b.field_counter, "outbound": True}
    if all(v in SAFE_TEST_TEXTS for v in values):
        meta["hex"] = msg.SerializeToString().hex()           # only an engineering test text may be shown as raw bytes
    s.note("CONTROLLER -> RemoteImeBatchEdit", struct, **meta)


def observe(proto: Any, raw: bytes) -> bool:
    """Called for every message the TV sends, before the library handles it. Read-only; never raises.
    Returns True for remote_configure, so the caller can log the features that were ANSWERED once the library has handled it."""
    from androidtvremote2.remotemessage_pb2 import RemoteMessage
    msg = RemoteMessage()
    msg.ParseFromString(raw)

    def state() -> ImeState:
        return state_for(proto)

    names = [f.name for f, _ in msg.ListFields()]
    if msg.HasField("remote_configure"):
        s = state()
        s.configure_received = True
        cfg = msg.remote_configure
        s.requested_features = features_text(getattr(proto, "_active_features", 0))        # still what WE asked for: the handler has not run yet
        s.tv_features = features_text(cfg.code1)
        s.note("REMOTE CONFIGURE RECEIVED", f"the TV supports: {s.tv_features}")
        s.note("FEATURES REQUESTED", s.requested_features + ("  [IME requested: YES]" if "IME" in s.requested_features else "  [IME requested: NO]"))
        return True
    if msg.HasField("remote_start"):
        s = state()
        s.start_received = True
        s.note("REMOTE START RECEIVED", "the TV is ready for commands")
        return False
    if msg.HasField("remote_set_active"):
        state().note("REMOTE SET ACTIVE", "the TV asked which features are active")
        return False
    if msg.HasField("remote_ime_show_request"):
        s = state()
        s.messages += 1
        s.show_requests += 1
        req = msg.remote_ime_show_request
        has = req.HasField("remote_text_field_status")
        meta: Dict[str, Any] = {"has_field_status": has}
        s.last_incoming = "RemoteImeShowRequest"
        if has:
            t = req.remote_text_field_status
            s.field_status_received = True
            meta.update(_status(s, t, "RemoteImeShowRequest"), int5=t.int5, label_chars=len(t.label))
            s.field_counter = t.counter_field
            s.focus, s.focus_since, s.focus_app = ACTIVE, time.monotonic(), s.app_package
            s.last_show_counter = t.counter_field
        s.note("RemoteImeShowRequest", ("TEXT FIELD DETECTED  " if has else "show request without field status  ") + describe(req), **meta)
    elif msg.HasField("remote_ime_key_inject"):
        s = state()
        s.messages += 1
        s.key_injects += 1
        inj = msg.remote_ime_key_inject
        meta = {"has_field_status": inj.HasField("text_field_status")}
        pkg = inj.app_info.app_package if inj.HasField("app_info") else None
        if pkg and s.app_package and pkg != s.app_package:
            bump(s, "TARGET APP CHANGED")                    # a different app owns the IME now: the earlier counters belong to the old target
        s.last_incoming = "RemoteImeKeyInject"
        if inj.HasField("text_field_status"):
            t = inj.text_field_status
            s.field_status_received = True
            s.key_field_counter = t.counter_field
            meta.update(_status(s, t, "RemoteImeKeyInject"))
        if inj.HasField("app_info"):
            s.app_label = inj.app_info.label or s.app_label
            s.app_counter = inj.app_info.counter
            meta["app_counter"] = inj.app_info.counter
        if pkg:
            meta["app"] = pkg
            s.app_package = pkg
            if s.focus == ACTIVE and s.focus_app and pkg != s.focus_app:
                s.focus, s.focus_since = UNKNOWN, time.monotonic()      # a different app is in front: the earlier field signal is no longer current
        s.last_key_seq = s.note("RemoteImeKeyInject", "TV -> " + describe(inj), **meta)
    elif msg.HasField("remote_ime_batch_edit"):
        s = state()
        s.messages += 1
        s.batch_edits += 1
        b = msg.remote_ime_batch_edit
        s.ime_counter, s.batch_field_counter = b.ime_counter, b.field_counter
        s.field_counter = b.field_counter if s.field_counter is None else s.field_counter
        s.fresh_batch, s.last_incoming, s.status_after_batch = True, "RemoteImeBatchEdit", False
        for e in b.edit_info:                                  # the TV reports where its caret is after an edit (positions only)
            if e.HasField("text_field_status"):
                s.caret = e.text_field_status.end
                s.field_text = Hidden(e.text_field_status.value)  # what the field holds now (memory only)
        edits = [{"insert": e.insert, "has_status": e.HasField("text_field_status"),
                  "start": e.text_field_status.start if e.HasField("text_field_status") else None,
                  "end": e.text_field_status.end if e.HasField("text_field_status") else None,
                  "value_chars": len(e.text_field_status.value) if e.HasField("text_field_status") else 0} for e in b.edit_info]
        s.batch_seq = s.note("RemoteImeBatchEdit", "TV -> " + describe(b),
                             ime_counter=b.ime_counter, field_counter=b.field_counter, edits=len(edits), edit_info=edits[:3])
        s.batch_app = s.app_package
    elif msg.HasField("remote_error"):
        s = state()
        s.errors += 1
        e = msg.remote_error
        refers = [f.name for f, _ in e.message.ListFields()] if e.HasField("message") else []      # TYPES only: the echoed message may hold our text
        s.note("RemoteError", f"the TV reported an error (value={e.value}); it refers to: {', '.join(refers) or 'nothing'}",
               value=bool(e.value), refers_to=refers)
    else:
        quiet = [n for n in names if n in QUIET]
        loud = [n for n in names if n not in QUIET]
        if loud:
            s = state()
            s.other_messages += 1
            s.note("message", ",".join(loud))
        elif quiet:
            state()          # make sure the state exists once the first heartbeat arrives
    return False


def install_observer() -> bool:
    """Wrap RemoteProtocol._handle_message once. The wrapper observes, then always calls the library's own handler."""
    try:
        from androidtvremote2 import remote as _remote
        cls = _remote.RemoteProtocol
    except Exception:  # noqa: BLE001 - library missing: nothing to observe
        return False
    if getattr(cls, "_atvfc_observed", False):
        return True
    original = cls._handle_message

    def handle(self, raw_msg):                                  # noqa: ANN001
        configure = False
        try:
            configure = observe(self, raw_msg)
        except Exception:  # noqa: BLE001 - observation must never affect the connection
            log.debug("ime observation failed", exc_info=True)
        result = original(self, raw_msg)
        if configure:
            try:
                st = getattr(self, "_atvfc_ime", None)
                if st is not None:
                    st.active_features = features_text(self._active_features)
                    st.note("ACTIVE FEATURES SENT", st.active_features + ("  [IME negotiated: YES]" if "IME" in st.active_features else "  [IME negotiated: NO]"))
            except Exception:  # noqa: BLE001
                log.debug("ime feature log failed", exc_info=True)
        return result

    cls._handle_message = handle
    original_send = cls._send_message

    def send(self, msg, *a, **k):                               # noqa: ANN001
        try:
            observe_outbound(self, msg)
        except Exception:  # noqa: BLE001
            log.debug("ime outbound observation failed", exc_info=True)
        return original_send(self, msg, *a, **k)

    cls._send_message = send
    cls._atvfc_observed = True
    return True


def _proto(remote: Any) -> Any:
    return getattr(remote, "_remote_message_protocol", None)


def negotiated(remote: Any) -> str:
    """YES / NO once the session is up and the TV answered our feature list; UNKNOWN when it cannot be read."""
    feats = getattr(_proto(remote), "_active_features", None)
    if feats is None:
        return "UNKNOWN"
    try:
        return "YES" if int(feats) & IME_FEATURE_BIT else "NO"
    except (TypeError, ValueError):
        return "UNKNOWN"


def library_counters(remote: Any) -> Dict[str, Optional[int]]:
    """The two numbers send_text() would put in the next RemoteImeBatchEdit (read from the library, not from us)."""
    p = _proto(remote)
    return {"ime_counter": getattr(p, "ime_counter", None), "field_counter": getattr(p, "ime_field_counter", None)}


def ready(remote: Any) -> "tuple[bool, str]":
    """Is the keyboard session READY? Ready = IME negotiated AND the TV has described its CURRENT text target in this generation
    (a RemoteImeBatchEdit and/or a text-field status from a show request / key inject). A target change (app or field) ends the generation:
    NOT ready again until the TV describes the new target. Reasons: NO_SESSION, NOT_NEGOTIATED, NO_IME_STATE, STALE."""
    if _proto(remote) is None:
        return False, "NO_SESSION"
    if negotiated(remote) == "NO":
        return False, "NOT_NEGOTIATED"
    st = state_of(remote)
    if st and (st.fresh_batch or st.fresh_status):
        return True, "READY"
    if st and st.invalidated:
        return False, "STALE"
    return False, "NO_IME_STATE"


READY_TEXT = {"READY": "IME session ready", "NO_SESSION": "No Remote v2 session",
              "NOT_NEGOTIATED": "The TV did not accept the IME feature",
              "NO_IME_STATE": "IME STATE NOT RECEIVED: the TV has sent no IME message in this session",
              "STALE": "The TV's text field or app changed: waiting for the new text field",
              "SHOW_REQUEST_ONLY": "The TV announced a text field but has not supplied IME counters (no RemoteImeBatchEdit)"}


def state_of(remote: Any) -> Optional[ImeState]:
    return getattr(_proto(remote), "_atvfc_ime", None) if remote is not None else None


def library_version() -> Optional[str]:
    try:
        from importlib.metadata import version
        return version("androidtvremote2")
    except Exception:  # noqa: BLE001
        return None


def _session_snapshot(remote: Any, connected: bool) -> Optional[Dict[str, Any]]:
    if not connected or remote is None:
        return None
    from app.providers.android_ime_session import GoogleTVImeSession
    return GoogleTVImeSession.of(remote).snapshot()


def snapshot(remote: Any, connected: bool) -> Dict[str, Any]:
    """Everything the diagnostics show. Counters and yes/no only - never field text."""
    st = state_of(remote)
    lib = library_counters(remote) if connected else {"ime_counter": None, "field_counter": None}
    return {
        "remote_connected": bool(connected),
        "ime_requested": True,
        "ime_negotiated": negotiated(remote) if connected else "UNKNOWN",
        "ime_messages_received": bool(st and st.messages),
        "ime_message_counts": {"show_request": st.show_requests, "key_inject": st.key_injects, "batch_edit": st.batch_edits} if st else
                             {"show_request": 0, "key_inject": 0, "batch_edit": 0},
        "show_request_received": bool(st and st.show_requests),
        "key_inject_received": bool(st and st.key_injects),
        "batch_edit_received": bool(st and st.batch_edits),
        "text_field_status_received": bool(st and st.field_status_received),
        "field_counter": st.field_counter if st else None,
        "ime_counter": st.ime_counter if st else None,
        "library_counters": lib,                                  # what send_text() would use right now
        "device_errors": st.errors if st else 0,
        "other_messages": st.other_messages if st else 0,
        "focus": st.focus if st and connected else UNKNOWN,
        "focus_age_s": int(time.monotonic() - st.focus_since) if st and st.focus_since else None,
        "send_text_available": bool(connected and negotiated(remote) != "NO"),
        "ime_ready": bool(connected and ready(remote)[0]),
        "ime_ready_reason": ready(remote)[1] if connected else "NO_SESSION",
        "ime_ready_text": READY_TEXT.get(ready(remote)[1] if connected else "NO_SESSION", ""),
        "text_field_signal": "RECEIVED" if st and st.field_status_received else "NOT RECEIVED",
        "configure_received": bool(st and st.configure_received),
        "start_received": bool(st and st.start_received),
        "features_requested": st.requested_features if st else None,
        "features_tv": st.tv_features if st else None,
        "features_active": st.active_features if st else None,
        "ime_target": {"package": st.app_package, "label": st.app_label, "app_counter": st.app_counter, "key_field_counter": st.key_field_counter,
                       "is_launcher": bool(st.app_package and "launcher" in st.app_package),
                       "counters_belong_to": st.batch_app} if st else {"package": None},
        "target_changed_since_counters": bool(st and st.last_key_seq > st.batch_seq and st.batch_seq > 0)
                                         or bool(st and st.batch_app and st.app_package and st.batch_app != st.app_package),
        "last_outbound": st.last_outbound if st else None,
        "tv_field_counter_differs": bool(st and st.last_show_counter is not None and st.batch_field_counter is not None
                                         and st.last_show_counter != st.batch_field_counter),
        "library_version": library_version(),
        "session": _session_snapshot(remote, connected),
    }


# ------------------------------------------------------------------------------------------------ failure causes ---- #
CAUSES = [
    ("A", "No IME show request received"),
    ("B", "Text field status not received"),
    ("C", "IME support not enabled / not negotiated"),
    ("D", "Field counter unavailable"),
    ("E", "IME counter not taken from the TV"),
    ("F", "Batch edit rejected by the TV"),
    ("G", "Connection not authenticated"),
    ("H", "Library raised an exception"),
    ("I", "Library reported success but the TV ignored the message"),
    ("J", "Android TV Remote Service / version incompatibility"),
]


def classify(info: Dict[str, Any], *, pairing_state: Optional[str] = None, exception: Optional[str] = None,
             sent: bool = False, responded: bool = False, device_version: Optional[str] = None) -> List[Dict[str, str]]:
    """Each of A-J with YES (this is the case) / NO / UNKNOWN and the evidence. Never collapses them into one 'failed'.
    I and J can only be decided by looking at the television, so they stay UNKNOWN unless something else explains the result."""
    c = info.get("library_counters") or {}
    out: Dict[str, Dict[str, str]] = {}

    def put(code: str, state: str, why: str) -> None:
        out[code] = {"code": code, "state": state, "evidence": why}

    connected = info.get("remote_connected")
    put("A", "YES" if connected and not info.get("show_request_received") else ("NO" if info.get("show_request_received") else "UNKNOWN"),
        "the TV has not sent RemoteImeShowRequest in this session" if not info.get("show_request_received") else "received")
    put("B", "YES" if connected and not info.get("text_field_status_received") else ("NO" if info.get("text_field_status_received") else "UNKNOWN"),
        "no RemoteTextFieldStatus has arrived (show request or key inject)" if not info.get("text_field_status_received") else "received")
    neg = info.get("ime_negotiated")
    put("C", "YES" if neg == "NO" else ("NO" if neg == "YES" else "UNKNOWN"),
        {"NO": "the TV answered our feature list without IME", "YES": "IME was requested and the TV accepted it"}.get(neg, "no session"))
    fc = c.get("field_counter")
    tv_field = info.get("field_counter")
    put("D", "YES" if connected and not info.get("batch_edit_received") else ("NO" if connected else "UNKNOWN"),
        (f"library field_counter={fc}: the library fills it only from a RemoteImeBatchEdit and none has arrived"
         + (f" (the TV did give counter_field={tv_field} in a show request, which the library ignores)" if tv_field is not None else ""))
        if connected and not info.get("batch_edit_received") else f"library field_counter={fc}")
    put("E", "YES" if connected and not info.get("batch_edit_received") else ("NO" if connected else "UNKNOWN"),
        f"library ime_counter={c.get('ime_counter')}; still the initial value, no RemoteImeBatchEdit has arrived"
        if connected and not info.get("batch_edit_received") else f"library ime_counter={c.get('ime_counter')} (from a TV batch edit)")
    put("F", "YES" if info.get("device_errors") else "UNKNOWN",
        "the TV sent remote_error" if info.get("device_errors") else "the protocol has no acknowledgement; a remote_error would be shown here if the TV sent one")
    put("G", "YES" if pairing_state and pairing_state != "PAIRED" or (not connected and exception and "Pairing" in exception) else
        ("NO" if connected else "UNKNOWN"), f"pairing state {pairing_state}" if pairing_state else "no pairing information")
    put("H", "YES" if exception else ("NO" if sent else "UNKNOWN"), exception or ("send_text returned normally" if sent else "nothing sent yet"))
    explained = any(out[k]["state"] == "YES" for k in "ACDEFGH")
    put("I", "UNKNOWN" if sent else "UNKNOWN",
        ("sent without error and the TV answered with IME traffic afterwards; only the screen shows whether the text appeared" if responded else
         "sent without error; the protocol cannot say whether the TV applied it. Look at the television") if sent and not exception else "not tested yet")
    put("J", "UNKNOWN", f"androidtvremote2 {info.get('library_version')}, TV software {device_version or 'unknown'}: compatibility cannot be detected, only observed")
    _ = explained
    return [out[k] for k, _n in CAUSES]
