"""A fake pyatv for tests ONLY (never used by the real application).

It replaces pyatv.scan / pyatv.connect / pyatv.pair so the REAL service code
(AppleTVManager, AppleTVDevice, CommandDispatcher, API routes) can be exercised
without a physical Apple TV. This is a test double, not a DEMO mode.
"""
from __future__ import annotations

import asyncio
import ipaddress
from typing import Any, Dict, List, Optional

import pyatv
from app.services import network
from pyatv import conf as pconf
from pyatv import exceptions as atv_exc
from pyatv import interface
from pyatv.const import DeviceModel, FeatureState, KeyboardFocusState, OperatingSystem, Protocol
from pyatv.interface import App

SECRET = "SUPER-SECRET-CREDENTIAL-0123456789abcdef"  # must never appear in any API output / log


class FakeWorld:
    """Mutable description of the 'network' for one test run."""

    def __init__(self) -> None:
        self.devices: Dict[str, Dict[str, Any]] = {}
        self.calls: List[tuple] = []          # (ip, op)
        self.pairings: List[tuple] = []
        self.multicast_blocked = False
        # network model (TCP / ICMP / AirPlay-/info probes that need no mDNS)
        self.tcp_delay = 0.0
        self.inflight = 0
        self.max_inflight = 0
        self.tcp_calls: List[tuple] = []
        self.info_calls: List[str] = []
        # session lifecycle bookkeeping (what the connection manager must get right)
        self.scans = 0                      # pyatv.scan() calls
        self.connects: List[str] = []       # ip of every pyatv.connect()
        self.closes: List[str] = []         # ip of every FakeATV.close()
        self.actions: List[tuple] = []      # (ip, key, InputAction-or-None)
        self.interfaces: List[Dict[str, Any]] = []   # this "computer's" adapters (see add_interface)
        self.mdns_ok = True
        self.live_peak = 0                  # most keys in flight at once, across devices
        self._live = 0

    def add_interface(self, name: str, ip: str, prefix: int = 24) -> None:
        """Give the test computer a network adapter (real prefix length, classified like production)."""
        net = ipaddress.ip_network(f"{ip}/{prefix}", strict=False)
        self.interfaces.append({"name": name, "ip": ip, "prefix": prefix, "cidr": str(net),
                                **network.classify_interface(name, ip, prefix)})

    def kill_sessions(self, ip: str, mode: str = "reset") -> int:
        """Make every open session to `ip` go bad.
           reset        next command raises ConnectionLostError (peer reset the socket)
           silent       next command never answers (half-open socket: only a timeout notices)
           notconnected next command raises InvalidStateError("not connected")
           notify       pyatv tells the listener connection_lost() right now"""
        n = 0
        for atv in list(self.devices[ip].get("sessions", [])):
            if atv.closed:
                continue
            n += 1
            if mode == "notify":
                if atv.listener is not None:
                    atv.listener.connection_lost(ConnectionResetError("simulated"))
            else:
                atv.dead = mode
        return n

    def add(self, ip: str, name: str, identifier: str, *, paired: bool = True, online: bool = True,
            apps: Optional[List[tuple]] = None, version: str = "18.5", power: bool = True,
            fail: Optional[set] = None, hang: Optional[set] = None,
            mdns: bool = True, tcp_open: Optional[set] = None, companion_port: int = 49153,
            info_ok: bool = True, model: str = "AppleTV14,1", icmp: bool = True) -> Dict[str, Any]:
        dev = dict(ip=ip, name=name, identifier=identifier, paired=paired, online=online,
                   mdns=mdns, tcp_open=set(tcp_open) if tcp_open is not None else {7000, 49152, 49153},
                   companion_port=companion_port, info_ok=info_ok, model=model, icmp=icmp,
                   version=version, power=power, fail=fail or set(), hang=hang or set(),
                   apps=apps if apps is not None else [("Netflix", "com.netflix.Netflix"), ("YouTube", "com.google.ios.youtube"), ("Plex", "com.plexapp.plex")],
                   focus="Unfocused", text="", keyboard_supported=True, pin="1234")
        self.devices[ip] = dev
        return dev


WORLD = FakeWorld()


def make_conf(dev: Dict[str, Any]):
    di = interface.DeviceInfo({
        interface.DeviceInfo.MODEL: DeviceModel.AppleTV4KGen3,
        interface.DeviceInfo.OPERATING_SYSTEM: OperatingSystem.TvOS,
        interface.DeviceInfo.VERSION: dev["version"],
        interface.DeviceInfo.BUILD_NUMBER: "22L572",
        interface.DeviceInfo.MAC: "AA:BB:CC:DD:EE:FF",
    })
    c = pconf.AppleTV(dev["ip"], dev["name"], deep_sleep=False, device_info=di)
    c.add_service(pconf.ManualService(dev["identifier"], Protocol.Companion, dev["companion_port"], {},
                                      credentials=SECRET if dev["paired"] else None))
    c.add_service(pconf.ManualService(dev["identifier"], Protocol.AirPlay, 7000, {}))
    return c


async def fake_scan(loop, timeout=5, identifier=None, protocol=None, hosts=None, aiozc=None, storage=None):
    WORLD.scans += 1
    await asyncio.sleep(0.01)
    if hosts:
        found = [WORLD.devices[h] for h in hosts if h in WORLD.devices
                 and WORLD.devices[h]["online"] and WORLD.devices[h]["mdns"]]
    else:
        if WORLD.multicast_blocked:
            return []
        found = [d for d in WORLD.devices.values() if d["online"] and d["mdns"]]
    if identifier:
        wanted = identifier if isinstance(identifier, set) else {identifier}
        found = [d for d in found if d["identifier"] in wanted]
    return [make_conf(d) for d in found]


class _Relay:
    """Minimal stand-in for pyatv's facade relayers (get / relay / main_protocol)."""

    def __init__(self, inst, proto=Protocol.Companion):
        self.inst, self.proto = inst, proto
        self.main_protocol = proto

    def get(self, proto):
        return self.inst if proto == self.proto else None

    def relay(self, name):
        return getattr(self.inst, name)

    def __getattr__(self, name):  # remote_control.home() etc.
        return getattr(self.inst, name)


class FakeATV:
    def __init__(self, dev):
        self.dev = dev
        ip = dev["ip"]
        outer = self

        def guard(op):
            WORLD.calls.append((ip, op))
            if op in dev["fail"] or "*" in dev["fail"]:
                raise atv_exc.ConnectionFailedError("simulated failure")

        class Remote:
            async def _k(self, op, action=None):
                await outer._alive()
                guard(op)
                WORLD.actions.append((ip, op, action))
                dev["inflight"] = dev.get("inflight", 0) + 1
                dev["max_inflight"] = max(dev.get("max_inflight", 0), dev["inflight"])
                WORLD._live += 1
                WORLD.live_peak = max(WORLD.live_peak, WORLD._live)
                try:
                    if dev.get("delay"):
                        await asyncio.sleep(dev["delay"])
                    if op in dev["hang"]:
                        await asyncio.sleep(60)
                finally:
                    dev["inflight"] -= 1
                    WORLD._live -= 1

            async def home(self, action=None): await self._k("home", action)
            async def menu(self, action=None): await self._k("menu", action)
            async def up(self, action=None): await self._k("up", action)
            async def down(self, action=None): await self._k("down", action)
            async def left(self, action=None): await self._k("left", action)
            async def right(self, action=None): await self._k("right", action)
            async def select(self, action=None): await self._k("select", action)
            async def play_pause(self): await self._k("play_pause")
            async def play(self): await self._k("play")
            async def pause(self): await self._k("pause")
            async def stop(self): await self._k("stop")
            async def top_menu(self): await self._k("top_menu")
            async def home_hold(self): await self._k("home_hold")
            async def volume_up(self): await self._k("volume_up")
            async def volume_down(self): await self._k("volume_down")
            async def next(self): await self._k("next")
            async def previous(self): await self._k("previous")
            async def skip_backward(self, time_interval=0.0): await self._k("skip_backward")
            async def skip_forward(self, time_interval=0.0): await self._k("skip_forward")
            async def channel_up(self): await self._k("channel_up")
            async def channel_down(self): await self._k("channel_down")

        class Apps:
            async def app_list(self):
                guard("app_list")
                if "app_list_unsupported" in dev["fail"]:
                    raise atv_exc.NotSupportedError("app_list")
                return [App(n, b) for n, b in dev["apps"]]

            async def launch_app(self, bundle):
                await outer._alive()
                guard("launch_app")
                dev["launched"] = bundle

        class Keyboard:
            @property
            def text_focus_state(self):
                guard("focus_state")
                return KeyboardFocusState[dev["focus"]]

            async def text_get(self):
                guard("text_get")
                # pyatv 0.18.0: no focused text field -> text_input_command returns None
                return dev["text"] if dev["focus"] == "Focused" else None

            async def text_set(self, text):
                guard("text_set")
                if dev["focus"] == "Focused":   # pyatv silently does nothing without a focused field
                    dev["text"] = text[: dev["max_len"]] if dev.get("max_len") else text

            async def text_clear(self):
                guard("text_clear")
                if dev["focus"] == "Focused":
                    dev["text"] = ""

            async def text_append(self, text):
                guard("text_append")
                if dev["focus"] == "Focused":
                    if dev.get("append_replaces_last"):  # what a real tvOS field did with pyatv's append (0.27.6 report)
                        last = dev.get("_last_append", "")
                        base = dev["text"][: len(dev["text"]) - len(last)] if last and dev["text"].endswith(last) else dev["text"]
                        dev["text"] = base + text
                        dev["_last_append"] = text
                    else:
                        dev["text"] += text

        class Power:
            async def turn_on(self):
                guard("power_on")

            async def turn_off(self):
                guard("power_off")

        class Features:
            def get_feature(self, f):
                name = f.name
                st = FeatureState.Unsupported
                if name in ("Up", "Down", "Left", "Right", "Select", "Menu", "Home", "PlayPause"):
                    st = FeatureState.Available
                elif name in ("AppList", "LaunchApp") and "app_list_unsupported" not in dev["fail"]:
                    st = FeatureState.Available
                elif name in ("TextFocusState", "TextGet", "TextClear", "TextAppend", "TextSet"):
                    st = FeatureState.Available
                elif name in ("PowerState", "TurnOn", "TurnOff") and dev["power"]:
                    st = FeatureState.Available
                elif name in ("Title", "Artist"):
                    st = FeatureState.Unavailable
                return interface.FeatureInfo(st)

        class Meta:
            @property
            def app(self):
                raise atv_exc.NotSupportedError("app")

        self.remote_control = _Relay(Remote())
        self.apps = _Relay(Apps())
        self.keyboard = _Relay(Keyboard())
        self.power = _Relay(Power())
        self.features = Features()
        self.features_relay = None
        self.metadata = _Relay(Meta())
        self.listener = None
        self.closed = False
        self.dead = None
        dev.setdefault("sessions", []).append(self)

    async def _alive(self):
        if self.closed:
            raise atv_exc.BlockedStateError("closed")
        if self.dead == "reset":
            raise atv_exc.ConnectionLostError("connection reset by peer")
        if self.dead == "notconnected":
            raise atv_exc.InvalidStateError("not connected")
        if self.dead == "silent":
            await asyncio.sleep(60)

    def close(self):
        if self.closed:
            return set()
        self.closed = True
        WORLD.closes.append(self.dev["ip"])
        if self.dev.get("notify_on_close"):  # pyatv may call back after close(); must be harmless
            asyncio.get_running_loop().call_later(0.05, lambda: self.listener and self.listener.connection_closed())
        if self.dev.get("slow_close") or self.dead in ("silent", "reset"):
            return {asyncio.ensure_future(asyncio.sleep(30))}   # goodbye to a dead peer: slow
        return set()


async def fake_connect(config, loop, protocol=None, session=None, storage=None):
    await asyncio.sleep(0.01)
    dev = WORLD.devices[str(config.address)]
    if not dev["online"]:
        raise atv_exc.ConnectionFailedError("offline")
    if not config.services:
        raise atv_exc.NoServiceError("no service to connect to")
    comp = config.get_service(Protocol.Companion)
    if comp is not None and comp.port != dev["companion_port"]:
        raise atv_exc.ConnectionFailedError(f"connection refused on port {comp.port}")
    WORLD.calls.append((dev["ip"], f"connect:{comp.port if comp else '-'}"))
    WORLD.connects.append(dev["ip"])
    return FakeATV(dev)


class FakePairing:
    def __init__(self, dev, protocol, config=None, storage=None):
        self.dev, self.protocol = dev, protocol
        self.config, self.storage = config, storage
        self.has_paired = False
        self.device_provides_pin = True
        self._pin = None
        self.closed = False

    async def begin(self):
        svc = self.config.get_service(self.protocol) if self.config is not None else None
        if svc is not None and self.protocol == Protocol.Companion and svc.port != self.dev["companion_port"]:
            WORLD.pairings.append((self.dev["ip"], f"begin-wrong-port:{svc.port}"))
            raise atv_exc.PairingError(f"nothing speaks Companion on port {svc.port}")
        WORLD.pairings.append((self.dev["ip"], "begin"))

    def pin(self, pin):
        self._pin = str(pin)

    async def finish(self):
        if self._pin == self.dev["pin"]:
            self.has_paired = True
            self.dev["paired"] = True
            if self.storage is not None and self.config is not None:  # what pyatv does
                settings = await self.storage.get_settings(self.config)
                settings.protocols.companion.credentials = SECRET
            WORLD.pairings.append((self.dev["ip"], "finish-ok"))
        else:
            raise atv_exc.PairingError("wrong PIN")

    async def close(self):
        self.closed = True


async def fake_pair(config, protocol, loop, session=None, storage=None, **kwargs):
    return FakePairing(WORLD.devices[str(config.address)], protocol, config, storage)


# ---- fake network layer (replaces app.services.network probes) -------------- #
async def fake_probe_tcp(ip, port, timeout=0.8):
    WORLD.tcp_calls.append((ip, port))
    WORLD.inflight += 1
    WORLD.max_inflight = max(WORLD.max_inflight, WORLD.inflight)
    try:
        await asyncio.sleep(WORLD.tcp_delay)
    finally:
        WORLD.inflight -= 1
    dev = WORLD.devices.get(ip)
    if dev is None or not dev["online"]:
        return network.TcpResult(ip, port, "filtered", 1, "no answer")
    if port in dev["tcp_open"]:
        return network.TcpResult(ip, port, "open", 1)
    return network.TcpResult(ip, port, "closed", 1, "connection refused")


async def fake_ping(ip, timeout=1.5):
    dev = WORLD.devices.get(ip)
    return bool(dev and dev["online"] and dev["icmp"])


async def fake_airplay_info(ip, port=7000, timeout=3.0):
    WORLD.info_calls.append(ip)
    await asyncio.sleep(WORLD.tcp_delay)
    dev = WORLD.devices.get(ip)
    if dev is None or not dev["online"] or port not in dev["tcp_open"]:
        return network.AirPlayInfo(ip=ip, port=port, ok=False, reason="timed out")
    if not dev["info_ok"]:
        return network.AirPlayInfo(ip=ip, port=port, ok=False, reason="HTTP 403")
    return network.AirPlayInfo(ip=ip, port=port, ok=True, name=dev["name"], model=dev["model"],
                               device_id=dev["identifier"], build="22L572", server="AirTunes/770.8.1",
                               keys=["deviceID", "model", "name"])


def install() -> FakeWorld:
    pyatv.scan = fake_scan
    pyatv.connect = fake_connect
    pyatv.pair = fake_pair
    network.probe_tcp = fake_probe_tcp
    network.ping = fake_ping
    network.airplay_info = fake_airplay_info
    network.local_interfaces = lambda: [dict(i) for i in WORLD.interfaces]
    network.mdns_socket_check = lambda: {"available": WORLD.mdns_ok, "reason": "test"}
    WORLD.__init__()
    return WORLD
