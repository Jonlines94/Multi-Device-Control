"""The ONE Apple TV control layer (AppleTVManager + AppleTVDevice).

Both the web GUI (FastAPI) and the CLI diagnostic tool (tools/atv_test.py) use
these classes. There is no second pyatv implementation anywhere.

How a device is reached ("by IP"):
    1. A TARGETED (unicast) mDNS scan of its IP -- pyatv.scan(loop, hosts=[ip]).
       This avoids *multicast* discovery but still needs the Apple TV's mDNS
       answer (UDP 5353) to reach us.
    2. If that gets no answer (typical across routed networks with a firewall in
       between) we fall back to what we can learn over plain TCP/HTTP:
         - the saved, non-secret service information from an earlier discovery, or
         - an unauthenticated AirPlay "GET /info" on port 7000 (model, name, id).
       The pyatv configuration is then built with pyatv's own supported public
       API (pyatv.conf.AppleTV + pyatv.conf.ManualService). pyatv still does the
       pairing and the control; nothing here speaks the Apple protocols itself.
    The Companion *port* is normally taken from mDNS. Without mDNS it is not
    advertised to us, so it is found by trying the open ports of the dynamic
    range with pyatv (see AppleTVDevice._connect_trying_ports and start_pairing).

Credentials:
    Pairing credentials live only in pyatv's FileStorage (data/pyatv_storage.json).
    A fresh FileStorage is loaded for every scan/connect so that a pairing done
    by the CLI is seen by the GUI immediately (and vice versa), and nothing here
    ever returns, logs or prints credential values.
"""
from __future__ import annotations

import asyncio
import re
import contextlib
import inspect
import ipaddress
import logging
import os
import platform
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence

import pyatv
from pyatv import conf as atv_conf
from pyatv import exceptions as atv_exc
from pyatv.const import (
    DeviceModel,
    InputAction,
    FeatureName,
    FeatureState,
    KeyboardFocusState,
    OperatingSystem,
    PairingRequirement,
    Protocol,
)
from pyatv.interface import DeviceInfo, DeviceListener
from pyatv.storage.file_storage import FileStorage
from pyatv.support.device_info import lookup_model, lookup_os

from app import config
from app.services.connection import ConnState, LinkStats, Trace
from app.providers.android import AndroidTVProvider
from app.providers.base import APPLE_TV, BaseStreamingDevice, UnsupportedOperation, canonical_key
from app.services.dispatcher import CommandDispatcher, _clean_bundle, _clean_text
from app.services import network
from app.services.errors import (
    CommandResult,
    CompanionPortNotFoundError,
    DeviceOfflineError,
    InvalidRequestError,
    NotPairedError,
    ProtocolNotAdvertisedError,
    redact,
    technical,
    translate_error,
)
from app.services.events import console

log = logging.getLogger("atvfc.atv")

PAIRING_NAME = config.PRODUCT_NAME  # name the Apple TV shows for our remote while pairing
PAIRING_TTL = 300  # seconds an unfinished pairing session is kept
IDLE_CLOSE_SECONDS = 300   # default: a connection nobody uses for this long is closed (Settings can change it)
MAX_CONNECTIONS = 64       # open sessions at once; the least recently used idle one is closed beyond this
CLOSE_TIMEOUT = 2.0        # pyatv's close() of a DEAD session can take many seconds; never wait longer
KEY_TIMEOUT = 4.0          # a remote key round trip is milliseconds; a silent socket is detected after this
FAST_CONNECT_TIMEOUT = 5.0 # reconnecting with a configuration that worked before

PROTOCOLS_BY_NAME = {
    "companion": Protocol.Companion,
    "airplay": Protocol.AirPlay,
    "mrp": Protocol.MRP,
    "raop": Protocol.RAOP,
    "dmap": Protocol.DMAP,
}

# pyatv remote_control method names accepted by AppleTVDevice.remote()
# generic key -> pyatv remote_control method. BACK is the Apple "Menu" key. VOLUME_*, MUTE and POWER
# have no mapping in this build; they are refused as NOT SUPPORTED rather than guessed.
APPLE_KEY_METHODS = {
    "UP": "up", "DOWN": "down", "LEFT": "left", "RIGHT": "right", "SELECT": "select",
    "BACK": "menu", "HOME": "home", "PLAY": "play", "PAUSE": "pause", "PLAY_PAUSE": "play_pause",
    "MENU": "menu", "STOP": "stop", "TOP_MENU": "top_menu", "HOME_HOLD": "home_hold",
    # 0.26.0: pyatv RemoteControl has these too. Volume goes to the TV / amplifier over HDMI-CEC (or the Apple TV's
    # own volume for AirPlay speakers) - it only does something where the Apple TV controls volume.
    "VOLUME_UP": "volume_up", "VOLUME_DOWN": "volume_down", "NEXT": "next", "PREVIOUS": "previous",
    "REWIND": "skip_backward", "FAST_FORWARD": "skip_forward", "CHANNEL_UP": "channel_up", "CHANNEL_DOWN": "channel_down",
}
REMOTE_METHODS = sorted(set(APPLE_KEY_METHODS.values()) | {"wakeup", "suspend"})

# Keys whose pyatv method takes an InputAction (SingleTap / DoubleTap / Hold).
ACTION_KEYS = {"up", "down", "left", "right", "select", "menu", "home"}
ACTIONS = {"single_tap": InputAction.SingleTap, "double_tap": InputAction.DoubleTap,
           "hold": InputAction.Hold}

# Feature groups shown on the Diagnostics page (pyatv FeatureName members).
FEATURE_GROUPS: Dict[str, List[str]] = {
    "Remote Control": ["Up", "Down", "Left", "Right", "Select", "Menu", "Home", "PlayPause"],
    "App List": ["AppList"],
    "Launch App": ["LaunchApp"],
    "Keyboard": ["TextFocusState", "TextGet", "TextClear", "TextAppend", "TextSet"],
    "Power": ["PowerState", "TurnOn", "TurnOff"],
    "Playing Information": ["Title", "Artist", "Album", "Position", "TotalTime", "App"],
}

FACADE_INTERFACES = ("remote_control", "apps", "keyboard", "power", "features", "metadata")


# --------------------------------------------------------------------------- #
# Pure helpers (shared with the CLI)
# --------------------------------------------------------------------------- #
_PROTECTED: Dict[str, float] = {}     # file -> modified time when it was last restricted (Windows)


def protect_file(path: Path) -> None:
    """Best-effort: restrict a sensitive file to the current user.
    Windows: runs icacls with NO console window (0.21.1 - it used to flash one per Google TV check) and only when
    the file is new or has changed since it was last restricted."""
    try:
        if os.name == "posix":
            os.chmod(path, 0o600)
        elif os.name == "nt":
            user = os.environ.get("USERNAME")
            if user:
                key = os.path.abspath(str(path))
                try:
                    mtime = os.stat(key).st_mtime
                except OSError:
                    return
                if _PROTECTED.get(key) == mtime:
                    return
                subprocess.run(
                    ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:F"],
                    capture_output=True,
                    check=False,
                    timeout=20,
                    creationflags=0x08000000,     # CREATE_NO_WINDOW
                )
                _PROTECTED[key] = mtime
    except Exception as exc:  # noqa: BLE001 - best effort only
        log.warning("Could not restrict permissions on %s: %s", path.name, exc)


def pkg_version(name: str) -> Optional[str]:
    try:
        from importlib.metadata import version

        return version(name)
    except Exception:  # noqa: BLE001
        return None


def environment_info() -> dict:
    return {
        "project_version": config.PROJECT_VERSION,
        "python_version": platform.python_version(),
        "python_implementation": platform.python_implementation(),
        "python_executable": sys.executable,
        "os": platform.platform(),
        "machine": platform.machine(),
        "pyatv_version": pkg_version("pyatv"),
        "pyatv_pinned_version": config.pinned_pyatv_version(),
        "key_dependencies": {
            n: pkg_version(n)
            for n in ("zeroconf", "aiohttp", "cryptography", "protobuf", "pydantic",
                      "fastapi", "uvicorn")
        },
    }


def exc_chain(exc: BaseException) -> List[str]:
    lines: List[str] = []
    seen = set()
    cur: Optional[BaseException] = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        lines.append(redact(f"{type(cur).__module__}.{type(cur).__name__}: {cur}"))
        cur = cur.__cause__ or cur.__context__
    return lines


def service_row(svc: Any) -> dict:
    """Describe a scanned service WITHOUT exposing credentials."""
    return {
        "protocol": svc.protocol.name,
        "port": svc.port,
        "pairing": getattr(svc.pairing, "name", str(svc.pairing)),
        "has_credentials": bool(svc.credentials),
        "requires_password": bool(getattr(svc, "requires_password", False)),
        "enabled": bool(getattr(svc, "enabled", True)),
    }



def tvos_version(version: Optional[str], build: Optional[str]) -> Optional[str]:
    """tvOS version for display. pyatv guesses unknown builds as "build number - 4" (17A -> 13.x), which broke when
    Apple renumbered from tvOS 18 to tvOS 26 (2025): builds 23x are tvOS 26 and 24x tvOS 27, not "19.x" / "20.x"."""
    m = re.match(r"^(\d+)[A-Z]", build or "")
    if m and int(m.group(1)) >= 23 and (not version or version.endswith(".x")):
        return f"{int(m.group(1)) + 3}.x"
    return version

def describe_config(conf: Any) -> dict:
    """Plain-dict description of a scanned device. Never contains credentials."""
    di = conf.device_info
    companion = conf.get_service(Protocol.Companion)
    return {
        "name": conf.name,
        "address": str(conf.address),
        "identifier": conf.identifier,
        "all_identifiers": sorted(conf.all_identifiers),
        "model": str(di.model.name) if di else None,
        "model_str": di.model_str if di else None,
        "raw_model": di.raw_model if di else None,
        "os": di.operating_system.name if di else None,
        "version": tvos_version(di.version if di else None, di.build_number if di else None),
        "build": di.build_number if di else None,
        "mac": di.mac if di else None,
        "services": [service_row(s) for s in conf.services],
        "companion_available": companion is not None,
        "companion_paired": bool(companion and companion.credentials),
        "deep_sleep": getattr(conf, "deep_sleep", None),
        # Non-secret facts needed to reconnect later without mDNS (never credentials).
        "service_cache": services_from_conf(conf),
    }



# --------------------------------------------------------------------------- #
# Service cache + manually built configurations (no mDNS)
# --------------------------------------------------------------------------- #
METHOD_LABELS = {
    "mdns-multicast": "Automatic discovery (multicast mDNS)",
    "mdns-unicast": "Targeted discovery (unicast mDNS)",
    "ip-probe": "IP probe (AirPlay identity over HTTP)",
    "cached-services": "Saved service information",
}


def services_from_conf(conf: Any) -> dict:
    """Non-secret description of a device's services, safe to keep in SQLite.

    Holds IP-independent facts only: identifiers, ports, model. Credentials are
    never read here (the services' `credentials` attribute is not touched).
    """
    di = conf.device_info
    return {
        "v": 1,
        "identifier": conf.identifier,
        "name": conf.name,
        "device": {
            "raw_model": di.raw_model if di else None,
            "mac": di.mac if di else None,
            "build": di.build_number if di else None,
            "version": di.version if di else None,
        },
        "services": [
            {"protocol": s.protocol.name, "port": s.port, "identifier": s.identifier}
            for s in conf.services if s.port
        ],
        "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def cache_identifiers(cache: Optional[dict]) -> set:
    """Every identifier a cached device is known by (case-folded)."""
    if not cache:
        return set()
    ids = {cache.get("identifier")} | {s.get("identifier") for s in cache.get("services", [])}
    return {str(i).upper() for i in ids if i}


def manual_config(ip: str, *, name: str, identifier: str, services: Sequence[dict],
                  device: Optional[dict] = None) -> Any:
    """Build a pyatv configuration WITHOUT mDNS, using pyatv's public ManualService API."""
    try:
        addr = ipaddress.IPv4Address(ip)
    except ValueError:
        raise InvalidRequestError(
            "IPv6 addresses cannot be controlled: pyatv 0.18.0 works over IPv4 only") from None
    dev = device or {}
    info: Dict[str, Any] = {}
    raw = dev.get("raw_model")
    if raw:
        info[DeviceInfo.RAW_MODEL] = raw
        model = lookup_model(raw)
        if model != DeviceModel.Unknown:
            info[DeviceInfo.MODEL] = model
        os_ = lookup_os(raw)
        if os_ != OperatingSystem.Unknown:
            info[DeviceInfo.OPERATING_SYSTEM] = os_
    for key, const in (("version", DeviceInfo.VERSION), ("build", DeviceInfo.BUILD_NUMBER),
                       ("mac", DeviceInfo.MAC)):
        if dev.get(key):
            info[const] = dev[key]
    conf = atv_conf.AppleTV(addr, name or str(ip), device_info=DeviceInfo(info))
    for s in services:
        proto = PROTOCOLS_BY_NAME.get(str(s.get("protocol", "")).lower())
        port = s.get("port")
        if proto is None or not port:
            continue
        requirement = (PairingRequirement.Mandatory
                       if proto in (Protocol.Companion, Protocol.AirPlay)
                       else PairingRequirement.Unsupported)
        conf.add_service(atv_conf.ManualService(
            s.get("identifier") or identifier, proto, int(port), {},
            pairing_requirement=requirement))
    return conf


def with_companion_port(conf: Any, port: int) -> Any:
    """Copy of a manual config whose Companion service listens on `port`."""
    cache = services_from_conf(conf)
    identifier = cache["identifier"]
    services = [s for s in cache["services"] if s["protocol"] != Protocol.Companion.name]
    services.append({"protocol": Protocol.Companion.name, "port": port, "identifier": identifier})
    return manual_config(str(conf.address), name=conf.name, identifier=identifier,
                         services=services, device=cache["device"])


# pyatv's facade routes each call to one protocol implementation by priority
# (MRP > DMAP > Companion > AirPlay > RAOP). We ask the facade which one it
# would pick. This is pyatv's own routing decision, not a packet capture.
def serviced_by(relayer: Any, method: str) -> str:
    try:
        target = relayer.relay(method)
    except atv_exc.NotSupportedError:
        return "none (NotSupportedError)"
    except Exception as exc:  # noqa: BLE001
        return f"unknown ({type(exc).__name__})"
    inst = getattr(target, "__self__", None)
    if inst is not None:
        for proto in Protocol:
            if relayer.get(proto) is inst:
                return proto.name
    main = getattr(relayer, "main_protocol", None)
    return f"{main.name} (main protocol; property)" if main else "unknown"


def interface_map(atv: Any) -> dict:
    out = {}
    for name in FACADE_INTERFACES:
        relayer = getattr(atv, name, None)
        try:
            out[name] = [p.name for p in Protocol if relayer.get(p) is not None]
        except Exception as exc:  # noqa: BLE001
            out[name] = [f"error: {type(exc).__name__}"]
    return out


def feature_protocols(atv: Any) -> dict:
    try:
        fmap = atv.features._feature_map  # private; acceptable only because pyatv is pinned
        return {f.name: v[0].name for f, v in fmap.items()}
    except Exception:  # noqa: BLE001
        return {}


def aggregate_state(states: Sequence[str]) -> str:
    """Collapse feature states into one UI label."""
    s = set(states)
    if "Available" in s:
        return "AVAILABLE"
    if "Unavailable" in s:
        return "UNAVAILABLE"
    if "Unknown" in s:
        return "UNKNOWN"
    if s and s <= {"Unsupported"}:
        return "UNSUPPORTED"
    return "UNKNOWN"


# --------------------------------------------------------------------------- #
# AppleTVDevice
# --------------------------------------------------------------------------- #
class _ConnListener(DeviceListener):
    """Tell the device when ITS pyatv instance dies.

    The instance is passed along on purpose: a late callback from an old, already replaced
    session must never knock the new healthy one off the device.
    """

    def __init__(self, device: "AppleTVDevice", atv: Any) -> None:
        self.device = device
        self.atv = atv

    def connection_lost(self, exception: Exception) -> None:
        self.device._on_lost(self.atv, f"connection lost: {type(exception).__name__}")

    def connection_closed(self) -> None:
        self.device._on_lost(self.atv, "connection closed")


# Errors that mean "this session is dead", not "this command is wrong". Companion has no
# keepalive of its own, so a session that the Apple TV (or a firewall in between) dropped
# shows up as a reset, a "not connected" state error, or - worst - silence (a timeout).
STALE_ERRORS = (atv_exc.ConnectionLostError, atv_exc.ConnectionFailedError,
                atv_exc.InvalidStateError, atv_exc.OperationTimeoutError, atv_exc.BlockedStateError,
                asyncio.TimeoutError, TimeoutError, OSError)


class AppleTVDevice(BaseStreamingDevice):
    """One physical Apple TV, addressed by IP.

    Operations raise pyatv's own exceptions (the CLI shows them verbatim); the
    CommandDispatcher translates them into user-facing messages for the GUI.
    """

    provider = APPLE_TV

    def __init__(
        self,
        manager: "AppleTVManager",
        ip: str,
        identifier: Optional[str] = None,
        label: Optional[str] = None,
        device_id: Optional[int] = None,
        cache: Optional[dict] = None,
    ) -> None:
        self.manager = manager
        self.ip = ip
        self.identifier = identifier
        self.label = label or ip
        self.device_id = device_id
        self.cache = cache            # saved non-secret service information (SQLite)
        self.conf: Any = None
        self.atv: Any = None
        self.method: Optional[str] = None   # how the current conf was obtained (METHOD_LABELS)
        self.manual = False                 # conf was built by us (no mDNS answer)
        self.companion_candidates: List[int] = []
        self.identity: Optional[network.AirPlayInfo] = None
        self._lock = asyncio.Lock()          # one command at a time per Apple TV (FIFO)
        self.last_used = 0.0
        self.link = LinkStats()              # lifecycle state + latency numbers (GUI diagnostics)
        self.trace: Optional[Trace] = None   # timings of the command currently holding the lock

    # ----------------------------- state -------------------------------- #
    @property
    def connected(self) -> bool:
        return self.atv is not None

    def _ev(self, message: str, level: str = "info") -> None:
        console.add(message, level, self.label)

    @property
    def state(self) -> ConnState:
        return self.link.state

    def _set_state(self, state: ConnState) -> None:
        self.link.state = state

    def _stage(self, name: str):
        """Time a stage of the current command (no-op when no command is being traced)."""
        return self.trace.stage(name) if self.trace is not None else contextlib.nullcontext()

    def _on_lost(self, atv: Any, why: str) -> None:
        """pyatv says its connection is gone. Only acts if `atv` is still OUR current session."""
        if atv is None or self.atv is not atv:
            return
        self.atv = None
        self.link.connected_at = None
        self._set_state(ConnState.DISCONNECTED)
        self.link.last_error, self.link.last_error_code = f"Connection dropped ({why})", "CONNECTION_LOST"
        self._ev(f"Connection dropped ({why})", "warn")
        self._abandon(atv)

    def _abandon(self, atv: Any) -> None:
        """Release a session we no longer reference, without making anyone wait for it."""
        if atv is None:
            return
        try:
            asyncio.get_running_loop().create_task(self._dispose(atv))
        except RuntimeError:  # no running loop (interpreter shutting down)
            try:
                atv.close()
            except Exception:  # noqa: BLE001
                pass

    async def _dispose(self, atv: Any) -> None:
        """Close a pyatv instance cleanly but never for long.

        pyatv's close() returns tasks that say goodbye to the Apple TV. On a dead socket each
        step waits for a reply that never comes (5 s each), so waiting for them unbounded would
        stall every command queued behind this one. We wait briefly and leave the rest running.
        """
        try:
            pending = atv.close()
        except Exception as exc:  # noqa: BLE001
            log.warning("close failed for %s: %s", self.ip, technical(exc))
            return
        if not pending:
            return
        done, still = await asyncio.wait(pending, timeout=CLOSE_TIMEOUT)
        for t in done:
            if not t.cancelled():
                t.exception()  # retrieved, so asyncio does not complain about it later
        for t in still:
            t.add_done_callback(lambda f: f.cancelled() or f.exception())
        if still:
            log.debug("close of %s: %d goodbye task(s) abandoned after %.1fs", self.ip, len(still),
                      CLOSE_TIMEOUT)

    def _log_op(self, op: str, ok: bool, ms: float, protocol: str = "", error: str = "",
                detail: str = "") -> None:
        # timestamp comes from the log formatter; text content is never passed in
        log.info(
            "op=%s device=%s ip=%s ok=%s duration_ms=%.0f protocol=%s error=%s %s",
            op, self.label, self.ip, ok, ms, protocol or "-", error or "-", detail,
        )

    # ----------------------------- scan --------------------------------- #
    async def _mdns_scan(self, timeout: Optional[float] = None) -> Any:
        """Targeted (unicast) mDNS scan of this IP. Returns the config or None."""
        timeout = timeout or self.manager.scan_timeout
        loop = asyncio.get_running_loop()
        storage = await self.manager.open_storage()
        self._ev(f"Targeted unicast mDNS scan of {self.ip}")
        start = time.monotonic()
        try:
            res = await pyatv.scan(loop, hosts=[self.ip], timeout=int(timeout), storage=storage)
        except Exception as exc:
            self._log_op("scan", False, (time.monotonic() - start) * 1000, "mDNS", technical(exc))
            raise
        ms = (time.monotonic() - start) * 1000
        if not res:
            self._log_op("scan", False, ms, "mDNS", "no answer")
            self._ev(f"No mDNS answer from {self.ip}", "warn")
            return None
        self._log_op("scan", True, ms, "mDNS")
        return res[0]

    async def scan(self, timeout: Optional[float] = None) -> Any:
        """Locate this Apple TV. Returns a pyatv config, or None if it is not there.

        1. targeted unicast mDNS (pyatv.scan);
        2. otherwise a configuration built from saved services / AirPlay /info
           (see module docstring) - `self.method` records which one was used.
        """
        # A device already known to be reachable only by IP (no mDNS answers) is identified by
        # IP first, so recovery does not first sit through an mDNS timeout that cannot succeed.
        ip_first = self.method in ("ip-probe", "cached-services")
        if ip_first:
            conf = await self._scan_by_ip()
            if conf is not None:
                return conf
        conf = await self._mdns_scan(timeout)
        if conf is not None:
            self.conf, self.method, self.manual = conf, "mdns-unicast", False
            self.identifier = self.identifier or conf.identifier
            self.cache = services_from_conf(conf)
            return conf
        return None if ip_first else await self._scan_by_ip()

    async def _scan_by_ip(self) -> Any:
        try:
            conf = await self._fallback_conf()
        except InvalidRequestError:
            raise
        except Exception as exc:  # noqa: BLE001 - a probing problem must not look like a crash
            self._log_op("fallback", False, 0, "tcp/http", technical(exc))
            conf = None
        if conf is None:
            return None
        self.conf, self.manual = conf, True
        self.identifier = self.identifier or conf.identifier
        return conf

    async def _fallback_conf(self) -> Any:
        """Build a config without mDNS. None when the device cannot be confirmed present."""
        if ":" in self.ip:
            return None  # pyatv 0.18.0 is IPv4-only
        timeout = self.manager.net_timeout
        cache = self.cache or {}
        known = cache_identifiers(cache) | ({self.identifier.upper()} if self.identifier else set())
        services = [dict(s) for s in cache.get("services", []) if s.get("port")]
        device = dict(cache.get("device") or {})
        name = cache.get("name") or self.label
        identifier = cache.get("identifier") or self.identifier

        info = await network.airplay_info(self.ip, timeout=max(timeout, 2.0))
        self.identity = info
        if info.ok:
            if not info.is_apple_tv:
                self._ev(f"{self.ip} answers AirPlay but is not an Apple TV "
                         f"({info.model or 'unknown model'})", "warn")
                return None
            if known and info.device_id and info.device_id.upper() not in known:
                self._ev(f"{self.ip} is now a different device ({info.device_id}) - "
                         "not the Apple TV saved here", "warn")
                return None
            identifier = identifier or info.device_id
            name = info.name or name
            device.setdefault("raw_model", info.model)
            if info.model and not device.get("raw_model"):
                device["raw_model"] = info.model
            device["mac"] = device.get("mac") or info.device_id
            device["build"] = device.get("build") or info.build
            if not any(s["protocol"] == Protocol.AirPlay.name for s in services):
                services.append({"protocol": Protocol.AirPlay.name, "port": info.port,
                                 "identifier": info.device_id or identifier})
            method = "cached-services" if cache.get("services") else "ip-probe"
        elif services:
            # /info failed; a saved device may still be alive on a saved port
            probes = await network.probe_many(self.ip, [s["port"] for s in services], timeout)
            if not any(r.open for r in probes.values()):
                self._ev(f"No saved service port answers on {self.ip}", "warn")
                return None
            method = "cached-services"
            self._ev("AirPlay identity unavailable - using saved services (identity not verified)",
                     "warn")
        else:
            self._ev(f"No Apple TV identified at {self.ip} ({info.reason or 'no answer'})", "warn")
            return None
        if not identifier:
            self._ev("The Apple TV did not report an identifier", "warn")
            return None
        conf = manual_config(self.ip, name=name, identifier=identifier, services=services,
                             device=device)
        storage = await self.manager.open_storage()
        conf.apply(await storage.get_settings(conf))  # stored credentials, if paired before
        self.method = method
        self._ev(f"No mDNS answer - using {METHOD_LABELS[method].lower()}", "info")
        return conf

    def service_cache(self) -> Optional[dict]:
        """Non-secret service facts of the current configuration (for SQLite)."""
        return services_from_conf(self.conf) if self.conf is not None else None

    # ----------------------------- connect ------------------------------ #
    async def _has_stored_companion_credentials(self, conf: Any) -> bool:
        storage = await self.manager.open_storage()
        settings = await storage.get_settings(conf)
        return bool(settings.protocols.companion.credentials)

    async def _find_companion_ports(self, exclude: Sequence[int] = ()) -> List[int]:
        with self._stage("discovery"):
            ports = await network.open_ports(self.ip, network.COMPANION_PORT_RANGE,
                                             timeout=self.manager.net_timeout)
            if not [p for p in ports if p not in exclude]:
                # 0.17.2: slower second look, then a wider range (Companion is a dynamic port)
                slow = max(self.manager.net_timeout * 3, 2.0)
                self._ev(f"No Companion port seen quickly on {self.ip} - searching again more slowly", "info")
                ports = await network.open_ports(self.ip, network.COMPANION_PORT_RANGE, timeout=slow, concurrency=8)
                if not [p for p in ports if p not in exclude]:
                    ports = await network.open_ports(self.ip, network.COMPANION_PORT_WIDE, timeout=slow,
                                                     concurrency=32)
        self.companion_candidates = ports
        return [p for p in ports if p not in exclude]

    async def _connect_trying_ports(self, conf: Any, ports: Sequence[int],
                                    first_error: Optional[BaseException] = None) -> Any:
        """Connect with pyatv, trying each candidate Companion port in turn.

        Used only for configurations WE built (no mDNS), where the Companion port is
        a guess. A wrong port fails quickly; the first that connects is kept.
        """
        loop = asyncio.get_running_loop()
        last: Optional[BaseException] = first_error
        for port in ports:
            candidate = with_companion_port(conf, port)
            storage = await self.manager.open_storage()
            candidate.apply(await storage.get_settings(candidate))
            self._ev(f"Trying Companion on port {port}")
            try:
                with self._stage("connect"):
                    atv = await asyncio.wait_for(
                        pyatv.connect(candidate, loop, storage=storage),
                        min(self.manager.connect_timeout, 8))
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - wrong port / wrong service
                last = exc
                self._log_op("connect", False, 0, f"Companion:{port}", technical(exc))
                continue
            self.conf = candidate
            return atv
        raise last or atv_exc.ConnectionFailedError("no usable Companion port found")

    def _conf_from_cache(self) -> Any:
        """A pyatv configuration rebuilt from the saved (non-secret) services, or None.

        Only possible once a Companion port is known for this device. Credentials are NOT in
        the cache; they are applied from pyatv's storage by the caller.
        """
        cache = self.cache or {}
        services = [dict(x) for x in cache.get("services", []) if x.get("port")]
        identifier = cache.get("identifier") or self.identifier
        if ":" in self.ip or not identifier:
            return None
        if not any(x.get("protocol") == Protocol.Companion.name for x in services):
            return None
        return manual_config(self.ip, name=cache.get("name") or self.label, identifier=identifier,
                             services=services, device=dict(cache.get("device") or {}))

    async def _connect_known(self) -> Any:
        """FAST PATH: reconnect with a configuration that is already known. No discovery.

        Uses the configuration of the previous session of this run, or, after a restart,
        one rebuilt from the saved services. Returns the pyatv instance, or None when this
        path cannot work (first contact, no Companion port known yet, device moved, port
        changed): the caller then falls back to the full discovery path.
        """
        with self._stage("config"):
            conf, source = self.conf, "previous session"
            if conf is None:
                conf, source = self._conf_from_cache(), "saved services"
            if conf is None:
                return None
            companion = conf.get_service(Protocol.Companion)
            if companion is None or not companion.port:
                return None
            storage = await self.manager.open_storage()
            conf.apply(await storage.get_settings(conf))
            if self.manager.strict_pairing and not companion.credentials:
                return None  # the full path reports NOT PAIRED with the proper message
        loop = asyncio.get_running_loop()
        start = time.monotonic()
        try:
            with self._stage("connect"):
                atv = await asyncio.wait_for(
                    pyatv.connect(conf, loop, storage=storage),
                    min(self.manager.connect_timeout, FAST_CONNECT_TIMEOUT))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._log_op("connect", False, (time.monotonic() - start) * 1000,
                         f"Companion:{companion.port}", technical(exc), f"direct from {source}")
            self._ev(f"Direct reconnect failed ({type(exc).__name__}) - locating the device again",
                     "warn")
            return None
        self.conf = conf
        if source == "saved services":
            self.manual = True
            self.method = self.method or "cached-services"
        return atv

    async def _connect_full(self, conf: Any = None) -> Any:
        """Discovery path: scan (or fallback identification), then connect. Returns pyatv."""
        if conf is None:
            with self._stage("discovery"):
                conf = await self.scan()
        if conf is None:
            raise DeviceOfflineError(self.ip)
        self.conf = conf
        companion = conf.get_service(Protocol.Companion)
        needs_port_search = False
        if companion is not None:
            if self.manager.strict_pairing and not companion.credentials:
                self._ev("Companion is advertised but NOT paired", "warn")
                raise NotPairedError()
        elif self.manual:
            # We built this config and do not know the Companion port yet.
            if await self._has_stored_companion_credentials(conf):
                needs_port_search = True
            elif self.manager.strict_pairing:
                self._ev("Companion is not paired", "warn")
                raise NotPairedError()
        loop = asyncio.get_running_loop()
        storage = await self.manager.open_storage()
        self._ev(f"Connecting to {self.ip}")
        if needs_port_search:
            ports = await self._find_companion_ports()
            if not ports:
                raise CompanionPortNotFoundError()
            return await self._connect_trying_ports(conf, ports)
        try:
            with self._stage("connect"):
                return await asyncio.wait_for(
                    pyatv.connect(conf, loop, storage=storage), self.manager.connect_timeout)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            # A saved/guessed Companion port can be stale: look for another one.
            if not (self.manual and companion is not None
                    and isinstance(exc, (atv_exc.ConnectionFailedError, OSError,
                                         asyncio.TimeoutError))):
                raise
            others = await self._find_companion_ports(exclude=[companion.port])
            if not others:
                raise
            return await self._connect_trying_ports(conf, others, exc)

    async def connect(self, conf: Any = None) -> None:
        """Make sure there is a live pyatv session. No-op if there already is one.

        A supplied `conf` (diagnostics) goes straight to the full path. Otherwise the fast
        path is tried first and discovery only happens when it cannot work.
        """
        if self.atv is not None:
            return
        if self.trace is not None:
            self.trace.reused = False
        self._set_state(ConnState.RECONNECTING if self.link.connects else ConnState.CONNECTING)
        start = time.monotonic()
        try:
            atv = await self._connect_known() if conf is None else None
            if atv is None:
                atv = await self._connect_full(conf)
        except asyncio.CancelledError:
            self._set_state(ConnState.DISCONNECTED)
            raise
        except Exception as exc:
            self._log_op("connect", False, (time.monotonic() - start) * 1000, "-", technical(exc))
            self._note_error(exc, "connect")
            self._set_state(ConnState.FAILED)
            raise
        atv.listener = _ConnListener(self, atv)
        self.atv = atv
        now = time.monotonic()
        self.last_used = now
        first = self.link.connects == 0
        self.link.connects += 1
        self.link.connected_at = now
        self.link.connected_wall = time.time()
        self.link.last_error = self.link.last_error_code = None
        self._set_state(ConnState.CONNECTED)
        ms = (now - start) * 1000
        self._log_op("connect", True, ms, "all configured protocols")
        if first:
            self._report_connection()
        else:
            self._ev(f"Reconnected in {ms:.0f} ms", "ok")
        self.manager.record_connection(self)

    def _note_error(self, exc: BaseException, op: str) -> None:
        try:
            code, message = translate_error(exc, op)
        except Exception:  # noqa: BLE001
            code, message = "ERROR", "ERROR"
        self.link.last_error, self.link.last_error_code = message, code

    def _report_connection(self) -> None:
        imap = interface_map(self.atv)
        protos = sorted({p for v in imap.values() for p in v if not p.startswith("error")})
        if "Companion" in protos:
            self._ev("Companion connection successful", "ok")
        elif protos:
            self._ev(f"Connected via {', '.join(protos)} (no Companion)", "warn")
        for label, feature in (
            ("RemoteControl", FeatureName.Home),
            ("AppList", FeatureName.AppList),
            ("LaunchApp", FeatureName.LaunchApp),
            ("Keyboard", FeatureName.TextSet),
            ("Power", FeatureName.TurnOn),
        ):
            st = self.feature_state(feature)
            self._ev(
                f"{label} {st.lower()}",
                "ok" if st == "Available" else ("warn" if st in ("Unavailable", "Unknown") else "info"),
            )

    async def close(self) -> None:
        """Gracefully end the session (idle timeout, DISCONNECT button, shutdown)."""
        atv, self.atv = self.atv, None
        self.link.connected_at = None
        if self.link.state != ConnState.FAILED:
            self._set_state(ConnState.DISCONNECTED)
        if atv is not None:
            await self._dispose(atv)

    # ----------------------------- plumbing ----------------------------- #
    def feature_state(self, feature: FeatureName) -> str:
        """pyatv FeatureState name ('Available', 'Unavailable', 'Unsupported', 'Unknown')."""
        try:
            return self.atv.features.get_feature(feature).state.name
        except Exception as exc:  # noqa: BLE001
            return f"error: {type(exc).__name__}"

    def serviced_by(self, relayer_name: str, method: str) -> str:
        if self.atv is None:
            return "unknown"
        return serviced_by(getattr(self.atv, relayer_name), method)

    async def _call(
        self,
        name: str,
        fn: Callable[[Any], Any],
        *,
        timeout: Optional[float] = None,
        detail: str = "",
        protocol: str = "",
        retry: bool = True,
    ) -> Any:
        """Run `fn(atv)` on this device through its managed session.

        * Serialised per device (FIFO lock): commands to ONE Apple TV keep their order and
          never overlap; different Apple TVs run concurrently.
        * Uses the live session when there is one (no discovery, no reconnect); otherwise
          connects first (fast path, see connect()).
        * If a REUSED session turns out to be dead (reset, "not connected", or silence until
          the timeout) it is closed, replaced, and the command is re-sent ONCE. Never in a loop.
          `retry=False` is for commands that must not run twice (typing text, double taps).
        """
        timeout = timeout or self.manager.op_timeout
        trace = Trace()
        waited = time.monotonic()
        async with self._lock:
            trace.add("queue", (time.monotonic() - waited) * 1000)
            self.trace = trace
            try:
                for attempt in (1, 2):
                    was_cached = self.atv is not None
                    start = time.monotonic()
                    try:
                        await self.connect()
                        t_cmd = time.monotonic()
                        result = fn(self.atv)
                        if inspect.isawaitable(result):
                            result = await asyncio.wait_for(result, timeout)
                        trace.stages["command"] = (time.monotonic() - t_cmd) * 1000
                        self.last_used = time.monotonic()
                        self._log_op(name, True, (time.monotonic() - start) * 1000, protocol,
                                     detail=detail)
                        self.link.record(name, True, trace)
                        self._log_command(name, trace, True)
                        return result
                    except STALE_ERRORS as exc:
                        trace.add("failed_attempt", (time.monotonic() - start) * 1000)
                        self._log_op(name, False, (time.monotonic() - start) * 1000, protocol,
                                     technical(exc), detail)
                        if self.atv is not None:
                            # the session did not answer properly: it is not trustworthy any more
                            await self._drop()
                        if attempt == 1 and was_cached and retry:
                            trace.retried = True
                            trace.reused = False
                            self.link.reconnects += 1
                            self._set_state(ConnState.RECONNECTING)
                            self._ev(f"Session stale ({type(exc).__name__}) - reconnecting", "warn")
                            continue
                        self._note_error(exc, name)
                        self.link.record(name, False, trace)
                        self._log_command(name, trace, False)
                        raise
                    except Exception as exc:
                        self._log_op(name, False, (time.monotonic() - start) * 1000, protocol,
                                     technical(exc), detail)
                        self._note_error(exc, name)
                        self.link.record(name, False, trace)
                        self._log_command(name, trace, False)
                        raise
            finally:
                self.trace = None

    async def ensure_connected(self, force: bool = False) -> None:
        """Open the session now (Control page opened, CONNECT / RECONNECT buttons).
        Does nothing when a live session exists, unless `force` replaces it."""
        waited = time.monotonic()
        async with self._lock:
            trace = Trace()
            trace.add("queue", (time.monotonic() - waited) * 1000)
            self.trace = trace
            try:
                if force and self.atv is not None:
                    self.link.reconnects += 1
                    await self._drop()
                await self.connect()
                self.link.last_timing = trace.to_dict()
            finally:
                self.trace = None

    async def _drop(self) -> None:
        """Throw the current session away because it is dead or suspect.

        Its goodbye runs in the background: a session that is not answering would only make
        the retry wait (each goodbye step waits for a reply that is not coming)."""
        atv, self.atv = self.atv, None
        self.link.connected_at = None
        self._set_state(ConnState.DISCONNECTED)
        self._abandon(atv)

    def _log_command(self, name: str, trace: Trace, ok: bool) -> None:
        """One line per command: shows at a glance whether a session was reused or rebuilt.
        INFO in development mode (ATVFC_DEV=1), DEBUG otherwise. Never contains text/credentials."""
        t = trace.to_dict()
        parts = [f"COMMAND {name.split('.')[-1].upper()}", f"device={self.device_id or self.label}",
                 f"ok={ok}", f"connection={t['connection']}"]
        for key, label in (("config", "config_latency"), ("discovery", "discovery_latency"),
                           ("connect", "connect_latency"), ("command", "command_latency")):
            if key in t:
                parts.append(f"{label}={t[key]}ms")
        if t.get("queue", 0) >= 5:
            parts.append(f"queue_wait={t['queue']}ms")
        parts.append(f"total_latency={t['total']}ms")
        if t["retried"]:
            parts.append("retried=1")
        log.log(logging.INFO if config.DEV_MODE else logging.DEBUG, " ".join(parts))

    # ----------------------------- operations --------------------------- #
    async def remote(self, key: str, action: Optional[str] = None) -> None:
        """Press a remote key. `action` is pyatv's InputAction: single_tap (default),
        double_tap or hold - only for the keys pyatv gives an action to."""
        if key not in REMOTE_METHODS:
            raise InvalidRequestError(f"unknown remote key '{key}'")
        act = None
        action = (action or "single_tap").lower()
        if action not in ACTIONS:
            raise InvalidRequestError(f"unknown press type '{action}'")
        if action != "single_tap":
            if key not in ACTION_KEYS:
                raise InvalidRequestError(f"'{key}' only supports a single press")
            act = ACTIONS[action]

        def press(atv: Any) -> Any:
            method = getattr(atv.remote_control, key)
            return method(act) if act is not None else method()

        extra = 1.5 if action == "hold" else 0.0   # pyatv itself holds for one second
        await self._call(f"remote.{key}", press, timeout=self.manager.key_timeout + extra,
                         retry=(action == "single_tap"),
                         detail=f"action={action}" if action != "single_tap" else "")

    async def power(self, on: bool) -> None:
        method = "turn_on" if on else "turn_off"
        await self._call(f"power.{method}", lambda atv: getattr(atv.power, method)())

    async def app_list(self) -> List[Dict[str, Optional[str]]]:
        apps = await self._call("app_list", lambda atv: atv.apps.app_list())
        return sorted(
            ({"name": a.name, "bundle_id": a.identifier} for a in apps),
            key=lambda a: (a["name"] or "").lower(),
        )

    async def launch_app(self, bundle_id: str) -> None:
        await self._call(
            "launch_app", lambda atv: atv.apps.launch_app(bundle_id), detail=f"bundle_id={bundle_id}"
        )

    async def text_focus_state(self) -> str:
        return await self._call(
            "keyboard.text_focus_state", lambda atv: atv.keyboard.text_focus_state.name
        )

    async def keyboard_trace(self) -> Dict[str, Any]:
        """APPLE TV KEYBOARD TRACE: what pyatv's Companion keyboard reports right now. Reads only; never touches the field's text."""
        await self.ensure_connected()
        raw = await self.text_focus_state()
        names = ("TextFocusState", "TextGet", "TextSet", "TextAppend", "TextClear")
        feats = {n: self.feature_state(getattr(FeatureName, n)) if hasattr(FeatureName, n) else "Not in this pyatv" for n in names}
        return {"companion_connected": bool(self.connected), "text_focus_state": raw, "features": feats,
                "serviced_by": self.serviced_by("keyboard", "text_focus_state")}

    async def text_get(self) -> Optional[str]:
        return await self._call("keyboard.text_get", lambda atv: atv.keyboard.text_get())

    async def text_clear(self) -> None:
        await self._call("keyboard.text_clear", lambda atv: atv.keyboard.text_clear())

    # Text content is NEVER logged: only its length.
    async def text_append(self, text: str) -> None:
        """Add `text` to the focused field. pyatv's own append restarts the tvOS text session on every call, and the
        next insert could replace the previous one (live typing lost letters, 0.27.6). So: read the field, then SET the
        whole field to what it held plus `text` - one known result every time. Falls back to pyatv's append only when
        the field cannot be read (e.g. a secure field)."""
        current = await self.text_get()
        if current is None:
            await self._call("keyboard.text_append", lambda atv: atv.keyboard.text_append(text),
                             detail=f"text_len={len(text)}", retry=False)
            return
        full = current + text
        del current
        await self._call("keyboard.text_set", lambda atv: atv.keyboard.text_set(full),
                         detail=f"text_len={len(text)} field_len={len(full)}", retry=False)

    async def text_set(self, text: str) -> None:
        await self._call(
            "keyboard.text_set", lambda atv: atv.keyboard.text_set(text),
            detail=f"text_len={len(text)}",
        )

    async def current_app(self) -> Optional[Dict[str, Optional[str]]]:
        """Foreground app, if the connected protocols can report it.

        pyatv exposes this (Metadata.app) only via MRP. A Companion-only
        connection cannot report it, so None is the normal answer here.
        """
        def _get(atv: Any) -> Any:
            try:
                return atv.metadata.app
            except (atv_exc.NotSupportedError, atv_exc.NoServiceError):
                return None

        app = await self._call("metadata.app", _get)
        return {"name": app.name, "bundle_id": app.identifier} if app else None

    # ----------------------------- provider-neutral adapter ------------------------ #
    async def send_key(self, key: str, action: Optional[str] = None) -> None:
        canon = canonical_key(key)
        method = APPLE_KEY_METHODS.get(canon or "")
        if method is None:
            raise UnsupportedOperation(f"key {key}", "not mapped for Apple TV in this build")
        await self.remote(method, action)

    async def send_text(self, text: str) -> None:
        await self.text_set(text)

    async def get_current_app(self) -> Optional[Dict[str, Optional[str]]]:
        return await self.current_app()

    async def get_device_info(self) -> Dict[str, Any]:
        return (await self.snapshot())["device"]

    async def execute(self, command: str, params: Dict[str, Any], res: Any) -> Optional[Dict[str, Any]]:
        """Run one dispatcher command on this Apple TV (moved here from the dispatcher unchanged)."""
        canon = canonical_key(command)
        if canon is not None:
            method = APPLE_KEY_METHODS.get(canon)
            if method is None:
                raise UnsupportedOperation(f"key {command}", "not mapped for Apple TV in this build")
            await self.remote(method, params.get("action"))
            res.protocol = self.serviced_by("remote_control", method)
            # read straight after the command, before any other task can run: this call's timings
            return {"timing": self.link.last_timing} if params.get("_timing") else None
        if command == "power_on":
            await self.power(True)
            res.protocol = self.serviced_by("power", "turn_on")
            return None
        if command == "power_off":
            await self.power(False)
            res.protocol = self.serviced_by("power", "turn_off")
            return None
        if command == "app_list":
            apps = await self.app_list()
            res.protocol = self.serviced_by("apps", "app_list")
            return {"apps": apps}
        if command == "launch_app":
            await self.launch_app(_clean_bundle(params.get("bundle_id")))
            res.protocol = self.serviced_by("apps", "launch_app")
            return None
        if command == "focus_state":
            state = await self.text_focus_state()
            res.protocol = self.serviced_by("keyboard", "text_focus_state")
            return {"focus": state}
        if command == "text_get":
            text = await self.text_get()
            res.protocol = self.serviced_by("keyboard", "text_get")
            return {"text": text}
        if command == "text_set":
            await self.text_set(_clean_text(params.get("text")))
            res.protocol = self.serviced_by("keyboard", "text_set")
            return None
        if command == "text_append":
            await self.text_append(_clean_text(params.get("text")))
            res.protocol = self.serviced_by("keyboard", "text_append")
            return None
        if command == "text_backspace":
            n = max(1, min(int(params.get("count") or 1), 50))
            current = await self.text_get()
            if current is not None and current:
                await self.text_set(current[:-n])          # Companion has no delete key: rewrite the field without its last characters
            res.protocol = self.serviced_by("keyboard", "text_set")
            return None
        if command == "text_clear":
            await self.text_clear()
            res.protocol = self.serviced_by("keyboard", "text_clear")
            return None
        if command == "current_app":
            return {"app": await self.current_app()}
        if command in ("capabilities", "info"):
            snap = await self.snapshot()
            return {"snapshot": snap, "power_supported": snap["power_supported"]}
        raise InvalidRequestError(f"unknown command '{command}'")

    async def snapshot(self) -> Dict[str, Any]:
        """Device info + protocol + feature report. Never contains credentials."""

        def build(atv: Any) -> Dict[str, Any]:
            conf = self.conf
            d = describe_config(conf)
            feats = {f.name: self.feature_state(f) for f in FeatureName}
            imap = interface_map(atv)
            groups = []
            for gname, members in FEATURE_GROUPS.items():
                details = {m: feats.get(m, "Unknown") for m in members}
                groups.append({
                    "name": gname,
                    "state": aggregate_state(list(details.values())),
                    "details": details,
                })
            registered = {p for v in imap.values() for p in v}
            if not d["companion_available"]:
                comp = "NOT ADVERTISED"
            elif not d["companion_paired"]:
                comp = "NOT PAIRED"
            elif "Companion" in registered:
                comp = "SUPPORTED"
            else:
                comp = "UNAVAILABLE"
            return {
                "device": {k: v for k, v in d.items() if k not in ("services", "service_cache")},
                "protocols": d["services"],
                "companion": comp,
                "interface_map": imap,
                "feature_states": feats,
                "feature_protocol": feature_protocols(atv),
                "groups": groups,
                "power_supported": feats.get("TurnOn") == "Available"
                and feats.get("TurnOff") == "Available",
            }

        return await self._call("snapshot", build)

    async def connection_test(self) -> Dict[str, Any]:
        """Fresh scan + connect with timings (Diagnostics: PING/CONNECT TEST)."""
        async with self._lock:
            await self.close()
        t0 = time.monotonic()
        conf = await self.scan()
        scan_ms = int((time.monotonic() - t0) * 1000)
        if conf is None:
            raise DeviceOfflineError(self.ip)
        t1 = time.monotonic()
        async with self._lock:
            await self.connect(conf)
        return {"scan_ms": scan_ms, "connect_ms": int((time.monotonic() - t1) * 1000),
                "device": describe_config(self.conf), "method": self.method}


# --------------------------------------------------------------------------- #
# Pairing
# --------------------------------------------------------------------------- #
@dataclass
class PairingSession:
    id: str
    ip: str
    protocol: Protocol
    handler: Any
    device_provides_pin: bool
    storage: Any = None  # FileStorage instance used for this pairing
    port: Optional[int] = None          # port of the service being paired
    cache: Optional[dict] = None        # non-secret service facts incl. the port that worked
    started: float = field(default_factory=time.monotonic)

    def expired(self) -> bool:
        return time.monotonic() - self.started > PAIRING_TTL


# --------------------------------------------------------------------------- #
# AppleTVManager
# --------------------------------------------------------------------------- #
class AppleTVManager:
    """Owns the devices, discovery, pairing and the CommandDispatcher."""

    def __init__(
        self,
        storage_file: Optional[Path] = None,
        strict_pairing: bool = False,
        scan_timeout: float = 5,
        connect_timeout: float = 12,
        op_timeout: float = 12,
        net_timeout: float = 1.5,
    ) -> None:
        self.storage_file = Path(storage_file or config.STORAGE_FILE)
        # GUI: refuse commands to a device whose Companion is not paired
        # (clear "COMPANION NOT PAIRED"). CLI: let pyatv decide and show its error.
        self.strict_pairing = strict_pairing
        self.scan_timeout = scan_timeout
        self.connect_timeout = connect_timeout
        self.op_timeout = op_timeout
        self.net_timeout = net_timeout  # TCP / HTTP probes used when mDNS gives no answer
        # Optional hooks, set by the GUI so the control layer can reuse / persist the
        # non-secret service cache without knowing about SQLite:
        self.cache_lookup: Optional[Callable[[str], Optional[dict]]] = None
        self.recorder: Optional[Callable[["AppleTVDevice"], None]] = None
        self.hints: Dict[str, dict] = {}   # ip -> service cache learnt this run (e.g. at pairing)
        self.key_timeout = KEY_TIMEOUT          # remote key round trip limit (seconds)
        self.idle_seconds = IDLE_CLOSE_SECONDS  # close sessions unused this long (Settings)
        self.google_keep_live = True            # 0.22.0: keep paired Google TV sessions open for live status
        self._package_names: Dict[str, str] = {}
        self.max_connections = MAX_CONNECTIONS  # open sessions at once; LRU idle ones are closed
        self.devices: Dict[str, AppleTVDevice] = {}
        self._by_id: Dict[int, AppleTVDevice] = {}
        self.pairings: Dict[str, PairingSession] = {}
        self.dispatcher = CommandDispatcher(self)
        self._pair_lock = asyncio.Lock()
        self.android = AndroidTVProvider(self)   # Android TV / Google TV: same fleet, own provider

    # ----------------------------- storage ------------------------------ #
    async def open_storage(self) -> FileStorage:
        self.storage_file.parent.mkdir(parents=True, exist_ok=True)
        storage = FileStorage(str(self.storage_file), asyncio.get_running_loop())
        await storage.load()
        return storage

    async def _save_storage(self, storage: FileStorage) -> None:
        await storage.save()
        if self.storage_file.exists():
            protect_file(self.storage_file)

    # ----------------------------- devices ------------------------------ #
    def device(
        self,
        ip: str,
        identifier: Optional[str] = None,
        label: Optional[str] = None,
        device_id: Optional[int] = None,
        cache: Optional[dict] = None,
    ) -> AppleTVDevice:
        """Get (or create) the single AppleTVDevice object for this Apple TV."""
        key = identifier or ip
        dev = self.devices.get(key) or self.devices.get(ip)
        if dev is None:
            dev = AppleTVDevice(self, ip, identifier, label, device_id, cache)
            self.devices[key] = dev
        else:
            if cache is not None:
                dev.cache = cache
            if dev.ip != ip:  # address changed (DHCP): drop the stale connection
                dev.ip = ip
                old, dev.atv = dev.atv, None
                dev._abandon(old)
                dev.conf = None
                dev._set_state(ConnState.DISCONNECTED)
            if identifier:
                dev.identifier = identifier
                if self.devices.get(ip) is dev and key != ip:
                    self.devices.pop(ip, None)
                self.devices[key] = dev
            if label:
                dev.label = label
            if device_id is not None:
                dev.device_id = device_id
        if dev.device_id is not None:
            self._by_id[dev.device_id] = dev
        return dev

    def device_by_id(self, device_id: int) -> Optional[AppleTVDevice]:
        """The in-memory device for a fleet id (None until it has been resolved once).
        Lets the remote-key hot path skip the database entirely."""
        return self._by_id.get(device_id) or self.android.device_by_id(device_id)

    def android_package_names(self) -> Dict[str, str]:
        """Google TV package -> application name from the Applications page (refreshed with the fleet status)."""
        return self._package_names

    def is_live(self, device_id: int) -> bool:
        """True while a healthy session to this fleet device is open (any platform)."""
        dev = self._by_id.get(device_id)
        if dev is not None:
            return dev.atv is not None
        return self.android.is_live(device_id)

    async def forget(self, key: str, *, delete_credentials: bool = True) -> None:
        dev = self.devices.pop(key, None)
        if dev:
            if dev.device_id is not None:
                self._by_id.pop(dev.device_id, None)
            await dev.close()
        else:
            await self.android.forget(key, delete_credentials=delete_credentials)

    def cache_for(self, ip: str) -> Optional[dict]:
        """Saved non-secret service info for an address (fleet database, else this run)."""
        found = None
        if self.cache_lookup is not None:
            try:
                found = self.cache_lookup(ip)
            except Exception:  # noqa: BLE001
                log.exception("cache lookup failed")
        return found or self.hints.get(ip)

    def new_device(self, ip: str, timeout_hint: Optional[float] = None) -> AppleTVDevice:
        """A throw-away device object for discovery / pairing (not kept in self.devices)."""
        return AppleTVDevice(self, ip, cache=self.cache_for(ip))

    def record_connection(self, device: AppleTVDevice) -> None:
        if self.recorder is not None:
            try:
                self.recorder(device)
            except Exception:  # noqa: BLE001 - bookkeeping must never break control
                log.exception("recording connection failed")

    async def reachable(self, ip: str, ports: Sequence[int]) -> Optional[int]:
        """First of `ports` that accepts a TCP connection on `ip` (None if none does)."""
        res = await network.probe_many(ip, ports, self.net_timeout)
        for p in ports:
            if res[p].open:
                return p
        return None

    async def housekeeping(self) -> None:
        """Close idle sessions, enforce the open-session cap, drop expired pairing sessions."""
        now = time.monotonic()
        live = [d for d in set(self.devices.values()) if d.atv is not None]
        for dev in live:
            if self.idle_seconds > 0 and now - dev.last_used > self.idle_seconds \
                    and not dev._lock.locked():
                console.add(f"Closed idle connection (unused {int(now - dev.last_used)} s)",
                            "info", dev.label)
                await dev.close()
        live = [d for d in live if d.atv is not None]
        extra = len(live) - self.max_connections
        if extra > 0:  # never an unlimited number of open sessions: drop the least recently used
            for dev in sorted((d for d in live if not d._lock.locked()), key=lambda d: d.last_used)[:extra]:
                console.add("Closed connection (too many open sessions)", "info", dev.label)
                await dev.close()
        for sid in [s for s, p in self.pairings.items() if p.expired()]:
            await self.cancel_pairing(sid)
        await self.android.housekeeping()

    def connection_view(self, dev: BaseStreamingDevice) -> Dict[str, Any]:
        """JSON-safe lifecycle numbers for one device. Contains no credentials."""
        d = dev.link.to_dict()
        d.update(device_id=dev.device_id, ip=dev.ip, idle_timeout_s=self.idle_seconds,
                 idle_for_s=round(time.monotonic() - dev.last_used) if dev.last_used else None,
                 method=dev.method, provider=dev.provider)
        return d

    async def close_all(self) -> None:
        for sid in list(self.pairings):
            await self.cancel_pairing(sid)
        await asyncio.gather(*(d.close() for d in set(self.devices.values())), return_exceptions=True)
        await self.android.close_all()

    # ----------------------------- discovery ---------------------------- #
    async def discover(self, timeout: int = 8, identifier: Any = None) -> List[dict]:
        """Multicast mDNS discovery (often blocked across VLANs)."""
        storage = await self.open_storage()
        console.add(f"Multicast discovery started ({timeout}s)")
        start = time.monotonic()
        res = await pyatv.scan(
            asyncio.get_running_loop(), timeout=int(timeout), identifier=identifier, storage=storage
        )
        ms = (time.monotonic() - start) * 1000
        log.info("op=discover(multicast) ok=True found=%d duration_ms=%.0f", len(res), ms)
        console.add(f"Multicast discovery found {len(res)} device(s)", "ok" if res else "warn")
        return [describe_config(c) for c in res]

    async def probe_ip(self, ip: str, timeout: Optional[float] = None) -> Optional[dict]:
        """Locate ONE address (the 'ADD BY IP' path) and describe it.

        Tries the targeted unicast mDNS scan first, then the TCP/HTTP fallback.
        The result says which method worked (`method`) and, when the Companion
        service was not advertised, which dynamic-range ports are open
        (`companion_candidates`). Returns None when nothing Apple-TV-like is there.
        """
        dev = self.new_device(ip)
        conf = await dev.scan(timeout)
        if conf is None:
            return None
        desc = describe_config(conf)
        desc["method"] = dev.method
        desc["manual"] = dev.manual
        desc["companion_candidates"] = []
        if dev.manual and conf.get_service(Protocol.Companion) is None:
            desc["companion_candidates"] = await dev._find_companion_ports()
            # The Companion port is not advertised to us, so describe_config() cannot see
            # the pairing state; ask the credential store directly.
            desc["companion_available"] = bool(desc["companion_candidates"])
            desc["companion_paired"] = await dev._has_stored_companion_credentials(conf)
        return desc

    async def describe_identified(self, ip: str, info: "network.AirPlayInfo") -> Optional[dict]:
        """Describe an Apple TV known only from its AirPlay /info (no mDNS answer).

        Returns None when the device did not report an identifier (pyatv needs one).
        """
        if not info.ok or not info.device_id or ":" in ip:
            return None
        conf = manual_config(
            ip, name=info.name or ip, identifier=info.device_id,
            services=[{"protocol": Protocol.AirPlay.name, "port": info.port,
                       "identifier": info.device_id}],
            device={"raw_model": info.model, "mac": info.device_id, "build": info.build})
        storage = await self.open_storage()
        settings = await storage.get_settings(conf)
        conf.apply(settings)
        desc = describe_config(conf)
        desc["method"], desc["manual"] = "ip-probe", True
        cache = self.cache_for(ip) or {}
        known = next((s["port"] for s in cache.get("services", [])
                      if s.get("protocol") == Protocol.Companion.name), None)
        ports = await network.open_ports(ip, network.COMPANION_PORT_RANGE, self.net_timeout)
        if not ports and not known:
            # 0.17.2: a big scan sends many probes at once and busy Wi-Fi / firewalls drop some; ask again slowly
            ports = await network.open_ports(ip, network.COMPANION_PORT_RANGE, max(self.net_timeout * 3, 2.0),
                                             concurrency=8)
        if known and known not in ports:
            ports = [known] + ports
        desc["companion_candidates"] = ports
        desc["companion_available"] = bool(ports)
        desc["companion_paired"] = bool(settings.protocols.companion.credentials)
        return desc

    async def stored_pairing(self, identifier: Optional[str]) -> Optional[bool]:
        """Do we hold Companion credentials for this device id? (None if no id.)"""
        if not identifier:
            return None
        conf = manual_config("192.0.2.1", name="x", identifier=identifier, services=[
            {"protocol": Protocol.AirPlay.name, "port": network.AIRPLAY_PORT,
             "identifier": identifier}])
        storage = await self.open_storage()
        settings = await storage.get_settings(conf)
        return bool(settings.protocols.companion.credentials)

    async def forget_companion_pairing(self, identifier: Optional[str]) -> bool:
        """Delete the stored Companion credentials for this device id (the secret never leaves pyatv's storage). True if there were any."""
        if not identifier:
            return False
        conf = manual_config("192.0.2.1", name="x", identifier=identifier, services=[
            {"protocol": Protocol.AirPlay.name, "port": network.AIRPLAY_PORT, "identifier": identifier}])
        storage = await self.open_storage()
        settings = await storage.get_settings(conf)
        had = bool(settings.protocols.companion.credentials)
        settings.protocols.companion.credentials = None
        await self._save_storage(storage)
        return had

    async def scan_hosts(self, ips: Sequence[str], timeout: Optional[float] = None) -> Dict[str, Any]:
        """One targeted scan covering many IPs. Returns {ip: config} for responders."""
        if not ips:
            return {}
        storage = await self.open_storage()
        res = await pyatv.scan(
            asyncio.get_running_loop(), hosts=list(ips),
            timeout=int(timeout or self.scan_timeout), storage=storage,
        )
        return {str(c.address): c for c in res}

    # ----------------------------- pairing ------------------------------ #
    async def start_pairing(self, ip: str, protocol: str = "companion",
                            port: Optional[int] = None) -> Dict[str, Any]:
        proto = PROTOCOLS_BY_NAME.get(protocol.lower())
        if proto is None:
            raise InvalidRequestError(f"unknown protocol '{protocol}'")
        async with self._pair_lock:
            for sid, p in list(self.pairings.items()):  # one session per IP+protocol
                if p.ip == ip and p.protocol == proto:
                    await self.cancel_pairing(sid)
            dev = self.new_device(ip)
            conf = await dev.scan()
            if conf is None:
                raise DeviceOfflineError(ip)
            service = conf.get_service(proto)
            if port is not None:
                ports = [int(port)]
            elif service is not None:
                ports = [service.port]
            elif proto == Protocol.Companion and dev.manual:
                # Companion was not advertised to us (no mDNS): find which open port speaks it.
                ports = await dev._find_companion_ports()
                if not ports:
                    raise CompanionPortNotFoundError()
            else:
                raise ProtocolNotAdvertisedError(proto.name)
            storage = await self.open_storage()
            loop = asyncio.get_running_loop()
            console.add(f"Pairing {proto.name} started", "info", ip)
            handler, chosen, last = None, None, None
            for candidate_port in ports:
                cand = conf if (service is not None and service.port == candidate_port) \
                    else with_companion_port(conf, candidate_port)
                if len(ports) > 1:
                    console.add(f"Trying {proto.name} on port {candidate_port}", "info", ip)
                h = await pyatv.pair(cand, proto, loop, storage=storage, name=PAIRING_NAME)
                try:
                    await asyncio.wait_for(h.begin(), 8 if len(ports) > 1 else 30)
                except asyncio.CancelledError:
                    await h.close()
                    raise
                except Exception as exc:  # noqa: BLE001 - wrong port or device refused
                    await h.close()
                    last = exc
                    continue
                handler, chosen, conf = h, candidate_port, cand
                break
            if handler is None:
                raise last or atv_exc.PairingError("pairing could not be started")
            session = PairingSession(uuid.uuid4().hex, ip, proto, handler,
                                     bool(handler.device_provides_pin), storage,
                                     port=chosen, cache=services_from_conf(conf))
            self.pairings[session.id] = session
            log.info("op=pair.begin ip=%s protocol=%s port=%s method=%s ok=True", ip,
                     proto.name, chosen, dev.method)
            desc = describe_config(conf)
            desc["method"] = dev.method
            return {
                "session_id": session.id,
                "protocol": proto.name,
                "port": chosen,
                "device_provides_pin": session.device_provides_pin,
                "device": desc,
            }

    async def finish_pairing(self, session_id: str, pin: str) -> Dict[str, Any]:
        session = self.pairings.get(session_id)
        if session is None or session.expired():
            if session is not None:
                await self.cancel_pairing(session_id)
            raise atv_exc.PairingError("pairing session expired or unknown - start again")
        start = time.monotonic()
        try:
            session.handler.pin(pin.strip())
            await session.handler.finish()
            if not session.handler.has_paired:
                raise atv_exc.PairingError("pairing did not complete (wrong PIN?)")
            await self._save_storage(session.storage)
        except Exception as exc:
            log.error("op=pair.finish ip=%s protocol=%s ok=False duration_ms=%.0f error=%s",
                      session.ip, session.protocol.name, (time.monotonic() - start) * 1000,
                      technical(exc))
            console.add(f"Pairing {session.protocol.name} failed", "error", session.ip)
            await self.cancel_pairing(session_id)
            raise
        log.info("op=pair.finish ip=%s protocol=%s ok=True duration_ms=%.0f",
                 session.ip, session.protocol.name, (time.monotonic() - start) * 1000)
        console.add(f"Pairing {session.protocol.name} successful", "ok", session.ip)
        ip, proto, cache = session.ip, session.protocol.name, session.cache
        if cache:
            self.hints[ip] = cache  # remembered even if the device is added to the fleet later
        await self.cancel_pairing(session_id)
        for dev in self.devices.values():  # connections made before pairing must be rebuilt
            if dev.ip == ip:
                dev.cache = cache or dev.cache
                await dev.close()
        return {"paired": True, "protocol": proto, "ip": ip, "service_cache": cache}

    async def cancel_pairing(self, session_id: str) -> None:
        session = self.pairings.pop(session_id, None)
        if session is not None:
            try:
                await session.handler.close()
            except Exception as exc:  # noqa: BLE001
                log.warning("pairing close failed: %s", technical(exc))

    # ----------------------------- commands ----------------------------- #
    # Thin facade over the CommandDispatcher so callers write
    #   await manager.launch_app(device, bundle_id)
    #   await manager.remote(device, "home")
    #   await manager.broadcast(devices, command, parameters)
    async def command(self, device: AppleTVDevice, command: str,
                      parameters: Optional[dict] = None) -> CommandResult:
        return await self.dispatcher.dispatch_one(device, command, parameters)

    async def remote(self, device: AppleTVDevice, key: str) -> CommandResult:
        return await self.command(device, key)

    async def launch_app(self, device: AppleTVDevice, bundle_id: str) -> CommandResult:
        return await self.command(device, "launch_app", {"bundle_id": bundle_id})

    async def app_list(self, device: AppleTVDevice) -> CommandResult:
        return await self.command(device, "app_list")

    async def set_text(self, device: AppleTVDevice, text: str) -> CommandResult:
        return await self.command(device, "text_set", {"text": text})

    async def broadcast(self, devices: Sequence[AppleTVDevice], command: str,
                        parameters: Optional[dict] = None) -> List[CommandResult]:
        return await self.dispatcher.broadcast(devices, command, parameters)
