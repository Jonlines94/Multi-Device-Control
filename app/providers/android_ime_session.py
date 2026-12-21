"""GoogleTVImeSession - the production keyboard session of a Google / Android TV, on top of the SAME persistent Remote v2 connection.

androidtvremote2 0.3.2 only mirrors the two counters of the TV's latest RemoteImeBatchEdit, ignores the text-field status in RemoteImeShowRequest /
RemoteImeKeyInject, never notices a target change and never tracks where the caret is. This class owns the missing session behaviour:

  * negotiated state                   from the configure exchange (IME feature bit)
  * text target                        app package (RemoteImeKeyInject.app_info) and field counter (RemoteTextFieldStatus.counter_field)
  * generation                         +1 whenever the target changes (another app, another field); counters of an older generation are NEVER reused
  * READY                              the TV has described its current target in this generation (batch edit and/or field status)
  * caret                              the TV's selection end (positions only), advanced by our own inserts and deletes
  * outgoing edit sequence             every edit is numbered, and recorded (counters, caret, length - never text)

What a compliant client should do is NOT specified by Google. The rules below are derived from the message definitions and from what the TV sent on a
real Streamer (see docs/GOOGLE_TV_TEXT_RESEARCH.md); they are the best-evidence policy and are UNVERIFIED on hardware until the Text Lab records a VISIBLE PASS.

Outgoing edit policy ("session"):
  ime_counter    latest RemoteImeBatchEdit.ime_counter of this generation (0 when the TV has only sent a field status)
  field_counter  the newest field counter the TV announced in this generation: show request / key-inject counter_field or batch-edit field_counter, whichever came last
  insert         1
  start = end    caret after the insert = (TV caret or our tracked caret) + len(text)
Nothing here logs text.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from app.providers import android_ime
from androidtvremote2.remotemessage_pb2 import RemoteEditInfo, RemoteImeBatchEdit, RemoteImeObject, RemoteMessage


class SessionNotReady(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class GoogleTVImeSession:
    """A façade over the observer-maintained ImeState of one Remote v2 connection."""

    def __init__(self, remote: Any) -> None:
        self.remote = remote

    # ---- state -------------------------------------------------------------------------------------------------------- #
    @property
    def state(self) -> Optional["android_ime.ImeState"]:
        return android_ime.state_of(self.remote)

    def ready(self) -> "tuple[bool, str]":
        return android_ime.ready(self.remote)

    def basis(self) -> Optional[str]:
        st = self.state
        if st is None:
            return None
        return "BATCH_EDIT" if st.fresh_batch else ("FIELD_STATUS" if st.fresh_status else None)

    def field_counter(self) -> Optional[int]:
        """The newest field counter the TV announced in this generation."""
        st = self.state
        if st is None:
            return None
        if st.fresh_status and st.status_counter is not None and (not st.fresh_batch or st.status_after_batch):
            return st.status_counter
        if st.fresh_batch:
            return st.batch_field_counter
        return st.status_counter if st.fresh_status else None

    def snapshot(self) -> Dict[str, Any]:
        st = self.state
        ok, why = self.ready()
        if st is None:
            return {"ready": False, "reason": why}
        return {"ready": ok, "reason": why, "basis": self.basis(), "generation": st.generation, "target": st.app_package, "target_label": st.app_label,
                "field_counter": self.field_counter(), "ime_counter": st.ime_counter if st.fresh_batch else 0 if st.fresh_status else None,
                "caret": st.caret, "selection": [st.sel_start, st.sel_end], "field_chars": st.value_chars, "edits_sent": st.out_seq,
                "last_incoming": st.last_incoming, "invalidated_by": st.invalidated}

    # ---- outgoing edits ----------------------------------------------------------------------------------------------- #
    def plan(self, text: str) -> Dict[str, int]:
        if not text:
            raise ValueError("Text cannot be empty")
        ok, why = self.ready()
        if not ok:
            raise SessionNotReady(why)
        st = self.state
        assert st is not None
        # A Remote v2 edit carries the WHOLE field (Google's own library sends the full text): sending only the new
        # letters made the TV replace the field with them - live typing lost each previous letter (0.27.6).
        base = st.field_text.value if st.field_text is not None else ""
        at = len(base) if st.caret is None else max(0, min(st.caret, len(base)))
        value = base[:at] + text + base[at:]
        caret = at + len(text)
        return {"ime_counter": (st.ime_counter or 0) if st.fresh_batch else 0, "field_counter": self.field_counter() or 0,
                "start": caret, "end": caret, "generation": st.generation, "value": value}

    def commit(self, text: str) -> Dict[str, int]:
        """Queue ONE edit (synchronous; the library has no acknowledgement). Returns the numbers used. Never logs the text."""
        remote = self.remote
        proto = getattr(remote, "_remote_message_protocol", None)
        if proto is None:
            from androidtvremote2.exceptions import ConnectionClosed
            raise ConnectionClosed("Called send_text after disconnect")
        p = self.plan(text)
        value = p.pop("value")
        msg = RemoteMessage()
        obj = RemoteImeObject(start=p["start"], end=p["end"], value=value)
        msg.remote_ime_batch_edit.CopyFrom(RemoteImeBatchEdit(ime_counter=p["ime_counter"], field_counter=p["field_counter"],
                                                              edit_info=[RemoteEditInfo(insert=1, text_field_status=obj)]))
        if hasattr(proto, "_reset_idle_disconnect_task"):
            proto._reset_idle_disconnect_task()
        proto._send_message(msg)
        st = self.state
        assert st is not None
        st.out_seq += 1
        st.caret = p["end"]                                  # the next insert goes after this one, until the TV tells us otherwise
        st.field_text = android_ime.Hidden(value)            # the field as we just set it (memory only), until the TV reports otherwise
        st.value_chars = len(value)
        del value
        st.note("EDIT SENT", f"edit {st.out_seq}: {len(text)} characters; generation {p['generation']}; ime {p['ime_counter']} field {p['field_counter']} caret {p['end']}",
                chars=len(text), edit=st.out_seq, generation=p["generation"], ime_counter=p["ime_counter"], field_counter=p["field_counter"], caret=p["end"])
        return p

    def note_delete(self, count: int) -> None:
        """Backspace went out as Remote v2 DEL keys: move the tracked caret back (never below 0)."""
        st = self.state
        if st is not None and st.caret is not None:
            n = max(0, min(count, st.caret))
            if st.field_text is not None:                    # the DEL keys removed the characters before the caret
                v = st.field_text.value
                st.field_text = android_ime.Hidden(v[:st.caret - n] + v[st.caret:])
            st.caret = st.caret - n

    @classmethod
    def of(cls, remote: Any) -> "GoogleTVImeSession":
        return cls(remote)
