"""Capability matrix: what we KNOW about each provisioning-relevant feature, per platform.

Two sources, never blended:
  1. DEFAULTS below: written from reading the installed libraries (pyatv 0.18.0, androidtvremote2 0.3.2) and from
     the test suites that exercise the code. They can never say HARDWARE_TESTED.
  2. EVIDENCE rows in the database: recorded by the operator after a real-hardware result (the text test's
     visual confirmation, or the evidence form). Only these can raise a feature to HARDWARE_TESTED.

An implemented code path is NOT 'tested'. A library gap is UNSUPPORTED only where the library's public API (and
the protocol messages it handles) were read and the feature is not there.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from app.providers.base import ANDROID_TV, APPLE_TV
from .model import EvidenceLevel as L

FEATURES: List[tuple] = [
    # key, label
    ("launch_app", "Application launch"),
    ("current_app", "Current application"),
    ("text_focus", "Text focus"),
    ("text_get", "Read field text"),
    ("text_set", "Replace field text"),
    ("text_append", "Append field text"),
    ("text_clear", "Clear field"),
    ("device_code_read", "Device-code read"),
    ("qr_payload_read", "QR payload read"),
    ("manual_activation", "Manual activation code"),
    ("profile_select", "Profile select"),
    ("auto_login", "Automatic login"),
    ("account_link", "Account linking"),
]
LABEL = dict(FEATURES)

_PYATV = "pyatv 0.18.0 Keyboard interface (Companion text-input session)"
_NOSCREEN_APPLE = ("pyatv exposes no API for arbitrary on-screen text. The Companion keyboard session returns only the "
                   "text of the field that currently has keyboard focus. (pyatv/interface.py class Keyboard; "
                   "pyatv/protocols/companion/__init__.py CompanionKeyboard; no screen/accessibility interface exists.)")
_NOSCREEN_ANDROID = ("androidtvremote2 0.3.2 exposes is_on, current_app, device_info, volume_info, send_key_command, "
                     "send_text and send_launch_app_command only. Nothing reads screen text, QR codes or accessibility "
                     "data. (androidtv_remote.py public API; remote.py message handling.)")

DEFAULTS: Dict[str, Dict[str, Dict[str, str]]] = {
    APPLE_TV: {
        "launch_app": {"level": L.SIMULATED.value, "note": "pyatv Apps.launch_app (Companion). Accepted is not the same as opened: confirm visually."},
        "current_app": {"level": L.UNSUPPORTED.value, "note": "tvOS does not report the foreground app over Companion. pyatv Metadata.app only names an app that is playing media."},
        "text_focus": {"level": L.SIMULATED.value, "note": _PYATV + ": text_focus_state (Focused / Unfocused / Unknown)."},
        "text_get": {"level": L.SIMULATED.value, "note": _PYATV + ": text_get returns the focused field's text."},
        "text_set": {"level": L.SIMULATED.value, "note": _PYATV + ": text_set replaces the focused field's text."},
        "text_append": {"level": L.SIMULATED.value, "note": _PYATV + ": text_append."},
        "text_clear": {"level": L.SIMULATED.value, "note": _PYATV + ": text_clear."},
        "device_code_read": {"level": L.UNSUPPORTED.value, "note": _NOSCREEN_APPLE},
        "qr_payload_read": {"level": L.UNSUPPORTED.value, "note": _NOSCREEN_APPLE},
        "manual_activation": {"level": L.SIMULATED.value, "note": "The operator types the code shown on the television; it is associated with that device."},
        "profile_select": {"level": L.UNKNOWN.value, "note": "Not implemented. Blind profile navigation is deliberately not built in Phase 1."},
        "auto_login": {"level": L.UNKNOWN.value, "note": "Credential entry is disabled in Phase 1. Whether a given app's login fields accept the keyboard session is untested."},
        "account_link": {"level": L.UNKNOWN.value, "note": "No supported account-linking flow has been selected."},
    },
    ANDROID_TV: {
        "launch_app": {"level": L.SIMULATED.value, "note": "androidtvremote2 send_launch_app_command (market://launch?id=<package>). The call only queues the message: confirm visually."},
        "current_app": {"level": L.SIMULATED.value, "note": "androidtvremote2 current_app, filled from the TV's IME messages: needs the Google TV text-input (IME) setting ON."},
        "text_focus": {"level": L.UNSUPPORTED.value, "note": "androidtvremote2 reports no text-focus state. " + _NOSCREEN_ANDROID},
        "text_get": {"level": L.UNSUPPORTED.value, "note": "The library keeps only the IME counters; it does not expose the field's text."},
        "text_set": {"level": L.UNSUPPORTED.value, "note": "No clear/replace operation in the library; only insert."},
        "text_append": {"level": L.SIMULATED.value, "note": "androidtvremote2 send_text inserts text through the TV's IME. Needs the IME setting ON; the library notes it may not work while a virtual keyboard is on screen."},
        "text_clear": {"level": L.UNSUPPORTED.value, "note": "No clear operation in the library."},
        "device_code_read": {"level": L.UNSUPPORTED.value, "note": _NOSCREEN_ANDROID},
        "qr_payload_read": {"level": L.UNSUPPORTED.value, "note": _NOSCREEN_ANDROID},
        "manual_activation": {"level": L.SIMULATED.value, "note": "The operator types the code shown on the television; it is associated with that device."},
        "profile_select": {"level": L.UNKNOWN.value, "note": "Not implemented. Blind profile navigation is deliberately not built in Phase 1."},
        "auto_login": {"level": L.UNKNOWN.value, "note": "Credential entry is disabled in Phase 1."},
        "account_link": {"level": L.UNKNOWN.value, "note": "No supported account-linking flow has been selected."},
    },
}

# Application-specific rows (key -> label). Netflix is the first research target.
APP_FEATURES: Dict[str, List[tuple]] = {
    "netflix": [("netflix_search_text", "Netflix search text entry"), ("netflix_login_method", "Netflix login method"),
                ("netflix_state_observation", "Netflix screen state")],
}
APP_DEFAULTS: Dict[str, Dict[str, Dict[str, str]]] = {
    "netflix": {
        "netflix_search_text": {"level": L.UNKNOWN.value, "note": "Run the Netflix search text test (NETFLIX TEST) after the native test passes."},
        "netflix_login_method": {"level": L.UNKNOWN.value, "note": "Which sign-in screens the Netflix app offers (device code, e-mail/password, QR) is not mapped yet."},
        "netflix_state_observation": {"level": L.UNSUPPORTED.value, "note": "No supported interface reports what Netflix is showing. The operator confirms it (checkpoints)."},
    }
}


def _entry(level: str, note: str, source: str, updated: Optional[str] = None, model: str = "") -> Dict[str, Any]:
    return {"level": level, "note": note, "source": source, "updated_at": updated, "device_model": model}


def matrix(evidence_rows: List[Dict[str, Any]], app_id: str = "netflix") -> Dict[str, Any]:
    """{providers: [...], rows: [{feature, label, APPLE_TV: entry, ANDROID_TV: entry}]} with evidence merged in."""
    ev = {(r["provider"], r["app_id"], r["feature"]): r for r in evidence_rows}

    def cell(provider: str, feature: str, app_specific: bool) -> Dict[str, Any]:
        row = ev.get((provider, app_id, feature)) or (None if app_specific else ev.get((provider, "*", feature)))
        if row:
            return _entry(row["level"], row["note"], row["source"], row["updated_at"], row["device_model"])
        base = (APP_DEFAULTS.get(app_id, {}) if app_specific else DEFAULTS[provider]).get(feature)
        if app_specific and base is None:
            base = {"level": L.UNKNOWN.value, "note": ""}
        return _entry(base["level"], base["note"], "code review / simulator tests")

    rows = []
    for key, label in FEATURES:
        rows.append({"feature": key, "label": label, "app_specific": False,
                     **{p: cell(p, key, False) for p in (APPLE_TV, ANDROID_TV)}})
    for key, label in APP_FEATURES.get(app_id, []):
        rows.append({"feature": key, "label": label, "app_specific": True,
                     **{p: cell(p, key, True) for p in (APPLE_TV, ANDROID_TV)}})
    return {"app_id": app_id, "providers": [APPLE_TV, ANDROID_TV], "rows": rows,
            "levels": [l.value for l in L]}


def level_of(evidence_rows: List[Dict[str, Any]], provider: str, feature: str, app_id: str = "*") -> str:
    m = matrix(evidence_rows, app_id if app_id != "*" else "netflix")
    for r in m["rows"]:
        if r["feature"] == feature:
            return r[provider]["level"]
    return L.UNKNOWN.value
