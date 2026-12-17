"""User-facing error translation and the per-device command result type.

The GUI never shows Python stack traces. Every exception is mapped to a short
code + message (e.g. "APPLE TV OFFLINE"); the full technical error goes to the
local log only (and the CLI keeps printing pyatv's raw errors).
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Optional, Tuple


class DeviceOfflineError(Exception):
    """The Apple TV did not answer the targeted (unicast) mDNS scan."""

    def __init__(self, ip: str):
        super().__init__(f"No Apple TV answered the targeted mDNS scan of {ip}")
        self.ip = ip


class NotPairedError(Exception):
    """Companion is advertised by the device but we hold no credentials for it."""


class ProtocolNotAdvertisedError(Exception):
    def __init__(self, protocol: str):
        super().__init__(f"{protocol} is not advertised by this device")
        self.protocol = protocol


class NetflixNotFoundError(Exception):
    pass


class CompanionPortNotFoundError(Exception):
    """No Companion service could be found on the device (none advertised, none open)."""


class InvalidRequestError(Exception):
    """Bad parameters supplied to a command (caller error, not a device error)."""


MESSAGES: Dict[str, str] = {
    "OFFLINE": "APPLE TV OFFLINE",
    "NOT_PAIRED": "COMPANION NOT PAIRED",
    "APPS_UNSUPPORTED": "APP LIST NOT SUPPORTED",
    "LAUNCH_UNSUPPORTED": "APP LAUNCH NOT SUPPORTED",
    "KEYBOARD_UNSUPPORTED": "KEYBOARD INPUT NOT SUPPORTED",
    "KEYBOARD_NOT_FOCUSED": "NO TEXT FIELD FOCUSED ON APPLE TV",
    "POWER_UNSUPPORTED": "POWER CONTROL NOT SUPPORTED",
    "UNSUPPORTED": "NOT SUPPORTED ON THIS APPLE TV",
    "TIMEOUT": "CONNECTION TIMED OUT",
    "CONNECTION_FAILED": "CONNECTION FAILED",
    "CONNECTION_LOST": "CONNECTION LOST",
    "AUTH_FAILED": "COMPANION CREDENTIALS REJECTED - RE-PAIR",
    "PAIRING_FAILED": "PAIRING FAILED",
    "TOO_MANY_ATTEMPTS": "TOO MANY ATTEMPTS - WAIT A FEW MINUTES",
    "NETFLIX_NOT_FOUND": "NETFLIX NOT FOUND",
    "INVALID_STATE": "APPLE TV NOT READY FOR THIS COMMAND",
    "BAD_REQUEST": "INVALID REQUEST",
    "PROTOCOL_MISSING": "PROTOCOL NOT ADVERTISED BY THIS APPLE TV",
    "COMPANION_PORT_NOT_FOUND": "NO COMPANION SERVICE FOUND - CHECK THE APPLE TV IS AWAKE AND THE NETWORK ALLOWS IT",
    "UNKNOWN": "COMMAND FAILED",
    # provider-neutral (Android TV / Google TV and any later platform)
    "DEVICE_OFFLINE": "DEVICE OFFLINE",
    "DEVICE_NOT_PAIRED": "DEVICE NOT PAIRED - PAIR IT FIRST",
    "DEVICE_AUTH_FAILED": "PAIRING NO LONGER VALID - PAIR THE DEVICE AGAIN",
    "CREDENTIAL_MISSING": "PAIRING CREDENTIAL MISSING - PAIR THE DEVICE AGAIN",
    "CREDENTIAL_INVALID": "PAIRING CREDENTIAL INVALID - PAIR THE DEVICE AGAIN",
    "AUTH_CONNECTION_FAILED": "AUTHENTICATED CONNECTION FAILED",
    "REMOTE_TIMEOUT": "REMOTE CONNECTION TIMEOUT",
    "IME_NOT_READY": "KEYBOARD NOT READY - OPEN A TEXT FIELD ON THE TV, THEN TRY AGAIN",
    "IME_NOT_NEGOTIATED": "THE DEVICE DID NOT ACCEPT THE KEYBOARD CHANNEL",
    "DEVICE_UNSUPPORTED": "NOT SUPPORTED ON THIS DEVICE",
    "DEVICE_CONNECTION_LOST": "CONNECTION LOST",
}


def _mro_names(exc: BaseException) -> set:
    return {c.__name__ for c in type(exc).__mro__}


def translate_error(exc: BaseException, command: Optional[str] = None) -> Tuple[str, str]:
    """Return (code, user-facing message) for any exception."""
    names = _mro_names(exc)
    cmd = command or ""

    if "UnsupportedOperation" in names:
        return "UNSUPPORTED", MESSAGES["DEVICE_UNSUPPORTED"]
    if "DeviceUnreachable" in names:
        return "OFFLINE", MESSAGES["DEVICE_OFFLINE"]
    # Android TV (0.10.3): say WHICH part of the pairing is wrong - "not paired" only when it was never paired
    if "PairingCredentialMissing" in names:
        return "CREDENTIAL_MISSING", MESSAGES["CREDENTIAL_MISSING"]
    if "PairingCredentialInvalid" in names:
        return "CREDENTIAL_INVALID", MESSAGES["CREDENTIAL_INVALID"]
    if "AuthenticatedConnectionFailed" in names:
        return "AUTH_CONNECTION_FAILED", MESSAGES["AUTH_CONNECTION_FAILED"]
    if "ImeNotReady" in names:
        return "IME_NOT_READY", MESSAGES["IME_NOT_READY"]
    if "ImeNotNegotiated" in names:
        return "IME_NOT_NEGOTIATED", MESSAGES["IME_NOT_NEGOTIATED"]
    if "RemoteConnectionTimeout" in names:
        return "REMOTE_TIMEOUT", MESSAGES["REMOTE_TIMEOUT"]
    if "NeedsPairing" in names:
        return "NOT_PAIRED", MESSAGES["DEVICE_NOT_PAIRED"]
    if "PairingRejected" in names:
        return "AUTH_FAILED", MESSAGES["DEVICE_AUTH_FAILED"]
    if "ConnectionDropped" in names:
        return "CONNECTION_LOST", MESSAGES["DEVICE_CONNECTION_LOST"]
    if "DeviceOfflineError" in names:
        return "OFFLINE", MESSAGES["OFFLINE"]
    if "NotPairedError" in names:
        return "NOT_PAIRED", MESSAGES["NOT_PAIRED"]
    if "NetflixNotFoundError" in names:
        return "NETFLIX_NOT_FOUND", MESSAGES["NETFLIX_NOT_FOUND"]
    if "InvalidRequestError" in names:
        return "BAD_REQUEST", f"{MESSAGES['BAD_REQUEST']}: {exc}"
    if "CompanionPortNotFoundError" in names:
        return "COMPANION_PORT_NOT_FOUND", MESSAGES["COMPANION_PORT_NOT_FOUND"]
    if "ProtocolNotAdvertisedError" in names:
        return "PROTOCOL_MISSING", MESSAGES["PROTOCOL_MISSING"]
    if "BackOffError" in names:
        return "TOO_MANY_ATTEMPTS", MESSAGES["TOO_MANY_ATTEMPTS"]
    if "PairingError" in names:
        return "PAIRING_FAILED", MESSAGES["PAIRING_FAILED"]
    if names & {"NoCredentialsError"}:
        return "NOT_PAIRED", MESSAGES["NOT_PAIRED"]
    if names & {"AuthenticationError", "InvalidCredentialsError"}:
        return "AUTH_FAILED", MESSAGES["AUTH_FAILED"]
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)) or "OperationTimeoutError" in names:
        return "TIMEOUT", MESSAGES["TIMEOUT"]
    if names & {"NotSupportedError", "NoServiceError", "UnsupportedProtocolError"}:
        if cmd.startswith("app_list"):
            return "APPS_UNSUPPORTED", MESSAGES["APPS_UNSUPPORTED"]
        if cmd.startswith("launch_app"):
            return "LAUNCH_UNSUPPORTED", MESSAGES["LAUNCH_UNSUPPORTED"]
        if cmd.startswith("text") or cmd.startswith("keyboard"):
            return "KEYBOARD_UNSUPPORTED", MESSAGES["KEYBOARD_UNSUPPORTED"]
        if cmd.startswith("power"):
            return "POWER_UNSUPPORTED", MESSAGES["POWER_UNSUPPORTED"]
        return "UNSUPPORTED", MESSAGES["UNSUPPORTED"]
    if names & {"InvalidStateError", "BlockedStateError"}:
        if cmd.startswith("text") or cmd.startswith("keyboard"):
            return "KEYBOARD_NOT_FOCUSED", MESSAGES["KEYBOARD_NOT_FOCUSED"]
        return "INVALID_STATE", MESSAGES["INVALID_STATE"]
    if "ConnectionLostError" in names:
        return "CONNECTION_LOST", MESSAGES["CONNECTION_LOST"]
    if names & {"ConnectionFailedError", "ConnectionRefusedError", "OSError", "NonLocalSubnetError"}:
        return "CONNECTION_FAILED", MESSAGES["CONNECTION_FAILED"]
    return "UNKNOWN", MESSAGES["UNKNOWN"]


# --------------------------------------------------------------------------- #
# Redaction (pyatv prints stored credentials in full in some string forms)
# --------------------------------------------------------------------------- #
def _redact_value(match: "re.Match[str]") -> str:
    value = match.group(2).strip()
    if value in ("None", "", "<redacted>"):
        return match.group(0)
    return f"{match.group(1)}<redacted>"


_REDACTIONS = [
    (re.compile(r"(Credentials:[ \t]*)([^,\r\n]*)"), _redact_value),
    (re.compile(r"((?<!Requires )Password:[ \t]*)([^,\r\n]*)"), _redact_value),
    (re.compile(r"(--\w+-(?:credentials|password)\s+)\S+"), r"\1<redacted>"),
    (re.compile(r'("(?:credentials|password)"\s*:\s*)"[^"]*"', re.I), r'\1"<redacted>"'),
    (re.compile(r"\b[0-9a-fA-F:]{64,}\b"), "<redacted-long-hex>"),
]


def redact(text: str) -> str:
    for pattern, repl in _REDACTIONS:
        text = pattern.sub(repl, text)
    from app.services.redaction import redact as central   # 0.9.0: the central policy has the last word
    return central(text)


def technical(exc: BaseException) -> str:
    """One-line technical description for the LOCAL LOG only (redacted)."""
    return redact(f"{type(exc).__module__}.{type(exc).__name__}: {exc}")[:600]


@dataclass
class CommandResult:
    """Result of one command on one Apple TV. One failure never affects others."""

    device_id: Optional[int]
    name: str
    ip: str
    command: str
    ok: bool
    code: str = "OK"
    message: str = "SUCCESS"
    duration_ms: int = 0
    protocol: Optional[str] = None
    # True when "ok" only means pyatv accepted the command; the effect (app
    # opened, text typed) must be confirmed visually on the Apple TV.
    verify: bool = False
    data: Dict[str, Any] = field(default_factory=dict)

    @property
    def status(self) -> str:
        return "SUCCESS" if self.ok else "FAILED"

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["status"] = self.status
        return d
