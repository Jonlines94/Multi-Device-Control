"""Provider-neutral device contract: platform names, generic keys, capabilities, the base class.

Nothing here imports pyatv or androidtvremote2, so every layer (database, API, tests) can use it.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from enum import Enum
from typing import Any, ClassVar, Dict, List, Optional, Sequence

APPLE_TV = "APPLE_TV"
ANDROID_TV = "ANDROID_TV"
PROVIDER_IDS = (APPLE_TV, ANDROID_TV)
PLATFORM_LABELS = {APPLE_TV: "Apple TV", ANDROID_TV: "Google TV / Android TV"}
# short label for badges and tables
PLATFORM_SHORT = {APPLE_TV: "Apple TV", ANDROID_TV: "Google TV"}


class Capability(str, Enum):
    REMOTE_CONTROL = "REMOTE_CONTROL"
    APP_LIST = "APP_LIST"
    APP_LAUNCH = "APP_LAUNCH"
    TEXT_INPUT = "TEXT_INPUT"
    POWER_CONTROL = "POWER_CONTROL"
    CURRENT_APP = "CURRENT_APP"
    # 0.10.0: formal vocabulary the GUI uses to offer only controls that make sense for a device.
    PAIRING = "PAIRING"
    RECONNECT = "RECONNECT"
    VOLUME = "VOLUME"
    DEVICE_CODE_READ = "DEVICE_CODE_READ"


def cap(supported: bool, note: str = "") -> Dict[str, Any]:
    return {"supported": supported, "note": note}


# ---- generic keys ------------------------------------------------------------------------- #
# The browser and the API only ever name these; a provider maps them to its own protocol.
GENERIC_KEYS = ("UP", "DOWN", "LEFT", "RIGHT", "SELECT", "BACK", "HOME", "PLAY", "PAUSE", "PLAY_PAUSE",
                "VOLUME_UP", "VOLUME_DOWN", "MUTE", "POWER")

# Every spelling the API accepts (lower case) -> canonical generic key. Apple-only extension keys
# (menu, stop, top_menu, home_hold) keep their historic names; other providers refuse them cleanly.
KEY_ALIASES: Dict[str, str] = {
    **{k.lower(): k for k in GENERIC_KEYS},
    "ok": "SELECT", "menu": "MENU", "playpause": "PLAY_PAUSE",
    "stop": "STOP", "top_menu": "TOP_MENU", "home_hold": "HOME_HOLD",
    # 0.22.0 Google TV extension keys (other platforms refuse them cleanly)
    **{k.lower(): k for k in ("REWIND", "FAST_FORWARD", "NEXT", "PREVIOUS", "CHANNEL_UP", "CHANNEL_DOWN",
                              "SETTINGS", "TV_INFO", "GUIDE", "CAPTIONS", "INPUT")},
    "volume_mute": "MUTE", "vol_up": "VOLUME_UP", "vol_down": "VOLUME_DOWN", "ff": "FAST_FORWARD", "rew": "REWIND",
}


def canonical_key(name: str) -> Optional[str]:
    return KEY_ALIASES.get((name or "").strip().lower())


class UnsupportedOperation(Exception):
    """This platform / this build does not offer the operation (shown as NOT SUPPORTED, not as a failure)."""

    def __init__(self, what: str, note: str = "") -> None:
        super().__init__(f"{what} is not supported" + (f" ({note})" if note else ""))
        self.what, self.note = what, note


class DeviceUnreachable(Exception):
    """The device did not accept a connection (powered off, asleep, blocked or wrong address)."""


class NeedsPairing(Exception):
    """No stored credentials for this device - pair it first."""


class PairingRejected(Exception):
    """The device refused our stored credentials (they were removed on the device) - pair again."""


class ConnectionDropped(Exception):
    """An established session ended."""


# ---- capabilities (static per platform; a device may still refuse at run time) -------------- #
_CAPS: Dict[str, Dict[str, Dict[str, Any]]] = {
    APPLE_TV: {
        Capability.REMOTE_CONTROL.value: cap(True),
        Capability.APP_LIST.value: cap(True),
        Capability.APP_LAUNCH.value: cap(True),
        Capability.TEXT_INPUT.value: cap(True, "needs a focused text field on the screen"),
        Capability.POWER_CONTROL.value: cap(True),
        Capability.CURRENT_APP.value: cap(False, "tvOS does not report the foreground app over Companion"),
        Capability.PAIRING.value: cap(True),
        Capability.RECONNECT.value: cap(True),
        Capability.VOLUME.value: cap(True, "volume up / down keys (sent on to the TV or amplifier over HDMI-CEC where the Apple TV controls volume); no mute"),
        Capability.DEVICE_CODE_READ.value: cap(False, "the controller cannot read a code from the TV screen"),
    },
    ANDROID_TV: {
        Capability.REMOTE_CONTROL.value: cap(True, "navigation, media, volume, channel and power keys; single, double or held press"),
        Capability.APP_LIST.value: cap(False, "Android TV Remote v2 cannot list apps"),
        # 0.9.0: launch uses androidtvremote2's send_launch_app_command (implemented, not yet hardware tested).
        Capability.APP_LAUNCH.value: cap(True, "androidtvremote2 launch command - not yet verified on real hardware"),
        Capability.TEXT_INPUT.value: cap(True, "Android TV Remote v2 IME"),
        Capability.POWER_CONTROL.value: cap(True, "wake / sleep keys; the TV reports whether it is on"),
        Capability.CURRENT_APP.value: cap(True, "reported live by the TV over Remote v2"),
        Capability.PAIRING.value: cap(True),
        Capability.RECONNECT.value: cap(True),
        Capability.VOLUME.value: cap(True, "volume up / down / mute keys; the TV reports its level"),
        Capability.DEVICE_CODE_READ.value: cap(False, "the controller cannot read a code from the TV screen"),
    },
}

# generic keys each platform implements today
_KEYS: Dict[str, frozenset] = {
    APPLE_TV: frozenset({"UP", "DOWN", "LEFT", "RIGHT", "SELECT", "BACK", "HOME", "PLAY", "PAUSE",
                         "PLAY_PAUSE", "MENU", "STOP", "TOP_MENU", "HOME_HOLD",
                         "VOLUME_UP", "VOLUME_DOWN", "NEXT", "PREVIOUS", "REWIND", "FAST_FORWARD",
                         "CHANNEL_UP", "CHANNEL_DOWN"}),
    ANDROID_TV: frozenset({"UP", "DOWN", "LEFT", "RIGHT", "SELECT", "BACK", "HOME", "PLAY", "PAUSE", "PLAY_PAUSE",
                           "STOP", "MENU", "VOLUME_UP", "VOLUME_DOWN", "MUTE", "POWER", "REWIND", "FAST_FORWARD",
                           "NEXT", "PREVIOUS", "CHANNEL_UP", "CHANNEL_DOWN", "SETTINGS", "TV_INFO", "GUIDE",
                           "CAPTIONS", "INPUT"}),
}


def capabilities_for(provider: str) -> Dict[str, Dict[str, Any]]:
    return {k: dict(v) for k, v in _CAPS.get(provider, _CAPS[APPLE_TV]).items()}


def keys_for(provider: str) -> List[str]:
    """Generic keys the provider implements, in the order the Control page shows them."""
    have = _KEYS.get(provider, _KEYS[APPLE_TV])
    return [k for k in GENERIC_KEYS if k in have] + sorted(have - set(GENERIC_KEYS))


class BaseStreamingDevice(ABC):
    """One managed streaming device. Subclasses (AppleTVDevice, AndroidTVDevice) keep their own
    connection state; this class fixes the vocabulary the dispatcher, API and GUI rely on.

    Attributes every subclass provides: ip, identifier, label, device_id, link (LinkStats),
    _lock (asyncio.Lock: one command at a time per device), last_used.
    """

    provider: ClassVar[str] = ""

    # -- lifecycle ------------------------------------------------------------------------ #
    @abstractmethod
    async def connect(self) -> None: ...

    @abstractmethod
    async def close(self) -> None: ...

    async def disconnect(self) -> None:
        await self.close()

    @abstractmethod
    async def ensure_connected(self, force: bool = False) -> None: ...

    @property
    @abstractmethod
    def connected(self) -> bool: ...

    def get_connection_state(self) -> str:
        return self.link.state.value

    # -- generic operations ----------------------------------------------------------------- #
    @abstractmethod
    async def send_key(self, key: str, action: Optional[str] = None) -> None: ...

    @abstractmethod
    async def send_text(self, text: str) -> None: ...

    @abstractmethod
    async def launch_app(self, app_id: str) -> None: ...

    @abstractmethod
    async def get_current_app(self) -> Optional[Dict[str, Optional[str]]]: ...

    @abstractmethod
    async def get_device_info(self) -> Dict[str, Any]: ...

    # -- what this device can do -------------------------------------------------------------- #
    def capabilities(self) -> Dict[str, Dict[str, Any]]:
        return capabilities_for(self.provider)

    def supported_keys(self) -> Sequence[str]:
        return keys_for(self.provider)

    def require(self, capability: Capability, what: str) -> None:
        c = self.capabilities().get(capability.value)
        if not c or not c["supported"]:
            raise UnsupportedOperation(what, (c or {}).get("note", ""))

    # -- command dispatch (called by CommandDispatcher with the validated command name) --------- #
    @abstractmethod
    async def execute(self, command: str, params: Dict[str, Any], res: Any) -> Optional[Dict[str, Any]]: ...

    def serviced_by(self, relayer_name: str, method: str) -> str:
        return self.provider
