"""Google / Android TV text transports behind ONE interface.

The application only ever calls `device.send_text()`. Which Remote v2 mechanism sits underneath is chosen here, so a firmware that needs
another legitimate method never forces a redesign. Every transport runs on the SAME persistent paired Remote v2 session; none uses ADB,
Developer Mode or Cast, and none logs text.

  session    GoogleTVImeSession (android_ime_session.py): numbered edits from the TV's CURRENT text target, counters never reused across a field/app change,
             caret tracked                                                                                                     [product default, UNVERIFIED on hardware]
  native     androidtvremote2's own send_text()  (RemoteImeBatchEdit, insert=1, caret start=end=len-1)                [current default]
  reference  the RemoteImeBatchEdit that the independent Remote v2 implementations send (@kud/androidtv-remote, louis49/androidtv-remote):
             identical message, but the caret is AFTER the inserted text (start=end=len). Counters come from the TV exactly as in native.

`reference` is only made the default after a recorded VISIBLE PASS on a physical TV (see GOOGLE_TV_TEXT_RESEARCH.md): protocol success proves nothing.
The Remote v2 feature profile is a second, separate dimension: `default` (androidtvremote2: PING|KEY|IME|POWER|VOLUME|APP_LINK) or `reference`
(the reference libraries' 622: KEY|IME|VOICE|POWER|VOLUME|APP_LINK; we additionally keep PING).
"""
from __future__ import annotations

import json
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Dict, Optional

from androidtvremote2.remotemessage_pb2 import RemoteEditInfo, RemoteImeBatchEdit, RemoteImeObject, RemoteMessage

PROFILES = ("default", "reference")


class AndroidTextTransport(ABC):
    name = ""
    description = ""

    @abstractmethod
    def deliver(self, remote: Any, text: str) -> Optional[Dict[str, Any]]:
        """Hand `text` to the library session SYNCHRONOUSLY (queue only). Raises ValueError for empty text. Never logs the text.
        May return the numbers it used (counters, caret)."""


def batch_edit_message(ime_counter: int, field_counter: int, text: str, caret: int) -> RemoteMessage:
    msg = RemoteMessage()
    obj = RemoteImeObject(start=caret, end=caret, value=text)
    msg.remote_ime_batch_edit.CopyFrom(RemoteImeBatchEdit(ime_counter=ime_counter, field_counter=field_counter,
                                                          edit_info=[RemoteEditInfo(insert=1, text_field_status=obj)]))
    return msg


class RemoteV2NativeTextTransport(AndroidTextTransport):
    name = "native"
    description = "androidtvremote2 send_text() as shipped (caret = len-1)"

    def deliver(self, remote: Any, text: str) -> None:
        remote.send_text(text)


class RemoteV2ReferenceTextTransport(AndroidTextTransport):
    name = "reference"
    description = "reference-implementation batch edit (caret = len), counters from the TV"

    def deliver(self, remote: Any, text: str) -> None:
        if not text:
            raise ValueError("Text cannot be empty")
        proto = remote._remote_message_protocol
        if proto is None:
            from androidtvremote2.exceptions import ConnectionClosed
            raise ConnectionClosed("Called send_text after disconnect")
        if hasattr(proto, "_reset_idle_disconnect_task"):
            proto._reset_idle_disconnect_task()
        proto._send_message(batch_edit_message(proto.ime_counter, proto.ime_field_counter, text, len(text)))


class RemoteV2SessionTextTransport(AndroidTextTransport):
    name = "session"
    description = "GoogleTVImeSession: edits from the TV's current text target (generation-checked counters, tracked caret)"

    def deliver(self, remote: Any, text: str) -> Optional[Dict[str, Any]]:
        from app.providers.android_ime_session import GoogleTVImeSession
        return GoogleTVImeSession.of(remote).commit(text)


DEFAULT_METHOD = "session"
TRANSPORTS: Dict[str, AndroidTextTransport] = {t.name: t for t in (RemoteV2SessionTextTransport(), RemoteV2NativeTextTransport(), RemoteV2ReferenceTextTransport())}


def transport(name: str) -> AndroidTextTransport:
    return TRANSPORTS.get(name) or TRANSPORTS[DEFAULT_METHOD]


# ------------------------------------------------------------------ the engineering choice (a small file, NOT an operator setting) ---- #
def load_choice(path: Path) -> Dict[str, str]:
    try:
        d = json.loads(path.read_text("utf-8"))
        method = d.get("method") if d.get("method") in TRANSPORTS else DEFAULT_METHOD
        profile = d.get("profile") if d.get("profile") in PROFILES else "default"
        return {"method": method, "profile": profile}
    except Exception:  # noqa: BLE001
        return {"method": DEFAULT_METHOD, "profile": "default"}


def save_choice(path: Path, method: str, profile: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"method": method, "profile": profile}), "utf-8")
