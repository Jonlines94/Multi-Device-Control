"""A fake Android TV world for tests ONLY (never used by the real application).

It replaces the `androidtvremote2.AndroidTVRemote` class used by app.providers.android and the TCP /
Bonjour layer, so the REAL provider code (identification, pairing, persistent session, key mapping,
reconnect handling, API routes) runs without a physical Google TV. Not a demo mode.
"""
from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from androidtvremote2 import CannotConnect, ConnectionClosed, InvalidAuth

from app.providers import android
from app.services import network

KEYCODES = {"KEYCODE_DPAD_UP": 19, "KEYCODE_DPAD_DOWN": 20, "KEYCODE_DPAD_LEFT": 21, "KEYCODE_DPAD_RIGHT": 22,
            "KEYCODE_DPAD_CENTER": 23, "KEYCODE_BACK": 4, "KEYCODE_HOME": 3, "KEYCODE_DEL": 67}


class AndroidWorld:
    def __init__(self) -> None:
        self.devices: Dict[str, Dict[str, Any]] = {}
        self.connects: List[str] = []          # ip of every successful async_connect
        self.sent: List[tuple] = []            # (ip, key_code, direction)
        self.sessions: List["FakeRemote"] = []
        self.mdns: List[Dict[str, Any]] = []   # what a Bonjour browse "hears"
        self.pair_attempts: List[tuple] = []
        self.connect_delay = 0.0
        self.launched: List[tuple] = []        # (ip, app link)
        self.texts: List[tuple] = []           # (ip, text) - only delivered when the session was opened with enable_ime
        self.text_counters: List[tuple] = []   # (ip, ime_counter, field_counter) the library would put in each send_text
        self.foreground: Dict[str, str] = {}   # ip -> package the TV 'reports' (IME sessions only)
        self.power: Dict[str, bool] = {}       # ip -> is_on the TV reports (0.22.0)
        self.volume: Dict[str, dict] = {}      # ip -> volume_info the TV reports (0.22.0)
        self.batches: List[tuple] = []         # (ip, RemoteMessage) every message put on the wire through _send_message

    def add(self, ip: str, name: str = "Google TV Streamer", mac: str = "AA:BB:CC:11:22:33", *,
            code: str = "A1B2C3", online: bool = True, tcp_open: Optional[set] = None,
            tls_identity: bool = True, manufacturer: str = "Google", model: str = "Google TV Streamer",
            sw_version: str = "14", cert_cn: Optional[str] = None, san_ips: tuple = (), tls_6466: bool = True,
            filtered: tuple = ()) -> Dict[str, Any]:
        dev = dict(ip=ip, name=name, mac=mac, code=code, online=online,
                   tcp_open=set(tcp_open) if tcp_open is not None else {6466, 6467},
                   tls_identity=tls_identity, authorized=set(), manufacturer=manufacturer, model=model,
                   sw_version=sw_version, cert_cn=cert_cn, san_ips=list(san_ips), tls_6466=tls_6466, filtered=set(filtered))
        self.devices[ip] = dev
        return dev

    # simulations -----------------------------------------------------------------------
    def tv_says(self, ip: str, **kw) -> None:
        """The TV sends an IME message on every open session: show=<counter_field>, batch=(ime_counter, field_counter), pkg=<package>.
        Field text is included on purpose so tests can prove it is never kept."""
        from androidtvremote2.remotemessage_pb2 import RemoteMessage
        m = RemoteMessage()
        if "show" in kw:
            m.remote_ime_show_request.remote_text_field_status.counter_field = kw["show"]
            m.remote_ime_show_request.remote_text_field_status.value = "FIELD-TEXT-MARKER"
        if "batch" in kw:
            m.remote_ime_batch_edit.ime_counter, m.remote_ime_batch_edit.field_counter = kw["batch"]
        if "pkg" in kw:
            m.remote_ime_key_inject.app_info.app_package = kw["pkg"]
            if "label" in kw:
                m.remote_ime_key_inject.app_info.label = kw["label"]
            if "app_counter" in kw:
                m.remote_ime_key_inject.app_info.counter = kw["app_counter"]
            if "key_field" in kw:
                m.remote_ime_key_inject.text_field_status.counter_field = kw["key_field"]
                m.remote_ime_key_inject.text_field_status.value = "FIELD-TEXT-MARKER"
        if "edit" in kw:                                  # a batch edit carrying edit_info (start, end, value) as the TV sends them
            e = m.remote_ime_batch_edit.edit_info.add()
            e.insert = 1
            e.text_field_status.start, e.text_field_status.end = kw["edit"][0], kw["edit"][1]
            e.text_field_status.value = kw["edit"][2]
        if "error" in kw:
            m.remote_error.value = True                      # the TV echoes the message it rejected - which holds the typed text
            m.remote_error.message.remote_ime_batch_edit.ime_counter = 1
            e = m.remote_error.message.remote_ime_batch_edit.edit_info.add()
            e.text_field_status.value = kw["error"]
        for s in self.sessions_of(ip):
            s._proto._handle_message(m.SerializeToString())

    def sessions_of(self, ip: str) -> List["FakeRemote"]:
        return [s for s in self.sessions if s.host == ip and not s.disconnected]

    def drop(self, ip: str, recover_after: Optional[float] = 0.05) -> int:
        """The device closes the socket; the (fake) library announces unavailable, then reconnects."""
        n = 0
        for s in self.sessions_of(ip):
            n += 1
            s.dropped = True

            def go(s=s):                      # runs on the application's event loop
                for cb in s._avail_cbs:
                    cb(False)
                if recover_after is not None:
                    s._loop.call_later(recover_after, s._recover)

            s._loop.call_soon_threadsafe(go)
        return n

    def kill(self, ip: str) -> int:
        """The library object is gone (as after disconnect): the next send raises ConnectionClosed."""
        n = 0
        for s in self.sessions_of(ip):
            s.dead = True
            n += 1
        return n

    def revoke(self, ip: str) -> None:
        """The user removed the pairing on the TV."""
        self.devices[ip]["authorized"].clear()


WORLD = AndroidWorld()


def _fake_launch_m(self, app_link):
    if self.disconnected or self.dead:
        raise ConnectionClosed("Called send_launch_app_command after disconnect")
    WORLD.launched.append((self.host, app_link))


def _fake_text_m(self, text):
    if self.disconnected or self.dead:
        raise ConnectionClosed("Called send_text after disconnect")
    if not text:
        raise ValueError("Empty text")
    p = self._remote_message_protocol
    from androidtvremote2.remote import RemoteProtocol
    RemoteProtocol.send_text(p, text)                  # the REAL library construction of the RemoteImeBatchEdit


class FakeRemote:
    def __init__(self, client_name, certfile, keyfile, host, api_port=6466, pair_port=6467, loop=None,
                 enable_ime=True, enable_voice=False):
        self.client_name, self.certfile, self.keyfile, self.host = client_name, certfile, keyfile, host
        self.enable_ime = enable_ime
        self.enable_voice = enable_voice
        self._avail_cbs: List[Any] = []
        self._invalid_cb = None
        self.disconnected = False
        self.dropped = False
        self.dead = False
        self.connected = False
        self._reconnecting = False
        self._loop = asyncio.get_event_loop()
        import types
        from app.providers import android_ime
        host_ = host

        class _Tr:
            def get_extra_info(self, name):
                return (host_, 6466) if name == "peername" else None
        # what the real library exposes after connect: _active_features is requested features AND what the TV supports;
        # the counters change only when the TV sends a batch edit (as in androidtvremote2 0.3.2)
        proto = types.SimpleNamespace(_active_features=0, ime_counter=0, ime_field_counter=0, transport=_Tr())

        def handle(raw):
            android_ime.observe(proto, raw)
            from androidtvremote2.remotemessage_pb2 import RemoteMessage
            m = RemoteMessage()
            m.ParseFromString(raw)
            if m.HasField("remote_ime_batch_edit"):
                proto.ime_counter, proto.ime_field_counter = m.remote_ime_batch_edit.ime_counter, m.remote_ime_batch_edit.field_counter
        proto._handle_message = handle

        def send_message(msg, *a, **k):
            android_ime.observe_outbound(proto, msg)
            WORLD.batches.append((host_, msg))
            if msg.HasField("remote_ime_batch_edit") and msg.remote_ime_batch_edit.edit_info:
                b = msg.remote_ime_batch_edit             # what the TV would receive: the text and the counters that came with it
                WORLD.texts.append((host_, b.edit_info[0].text_field_status.value))
                WORLD.text_counters.append((host_, b.ime_counter, b.field_counter))
        proto._send_message = send_message
        proto._reset_idle_disconnect_task = lambda: None
        self._proto = proto

    @property
    def _remote_message_protocol(self):
        """As in the real library: gone after disconnect."""
        return None if (self.disconnected or self.dead) else self._proto

    # ---- certificates --------------------------------------------------------------------
    async def async_generate_cert_if_missing(self) -> bool:
        if Path(self.certfile).is_file() and Path(self.keyfile).is_file():
            return False
        from androidtvremote2.certificate_generator import generate_selfsigned_cert
        cert_pem, key_pem = generate_selfsigned_cert(self.client_name)       # REAL self-signed pair, as the library makes
        Path(self.certfile).write_text(cert_pem.decode())
        Path(self.keyfile).write_text(key_pem.decode())
        return True

    def _fingerprint(self) -> str:
        return Path(self.certfile).read_text()

    def _dev(self, port_kind: str) -> Dict[str, Any]:
        dev = WORLD.devices.get(self.host)
        port = 6467 if port_kind == "pair" else 6466
        if dev is None or not dev["online"] or port not in dev["tcp_open"]:
            raise CannotConnect(f"Couldn't connect to {self.host}")
        return dev

    async def async_get_name_and_mac(self):
        dev = self._dev("pair")
        if not dev["tls_identity"]:
            raise CannotConnect("not an Android TV certificate")   # the library raises on TLS failure
        if not Path(self.certfile).is_file():
            raise InvalidAuth
        return dev["name"], dev["mac"]

    # ---- pairing ---------------------------------------------------------------------------
    async def async_start_pairing(self) -> None:
        self._dev("pair")
        WORLD.pair_attempts.append((self.host, "start"))
        self._pairing = True

    async def async_finish_pairing(self, pairing_code: str) -> None:
        dev = self._dev("pair")
        WORLD.pair_attempts.append((self.host, "finish"))
        if pairing_code != dev["code"]:
            raise InvalidAuth(f"Unexpected hash for pairing code: {pairing_code}")
        dev["authorized"].add(self._fingerprint())

    # ---- control session ----------------------------------------------------------------------
    async def async_connect(self) -> None:
        if WORLD.connect_delay:
            await asyncio.sleep(WORLD.connect_delay)
        dev = self._dev("api")
        if not Path(self.certfile).is_file():
            raise InvalidAuth("Need to pair")
        if self._fingerprint() not in dev["authorized"]:
            raise InvalidAuth("Need to pair again")
        self.connected = True
        self.disconnected = False
        self._remote_message_protocol._active_features = 2 | 32 | (4 if dev.get("ime", True) and self.enable_ime else 0)
        WORLD.connects.append(self.host)
        WORLD.sessions.append(self)
        if dev.get("field", True):          # a TV with a text field open sends its IME counters when a session starts (dev["field"]=False: it sends nothing)
            from androidtvremote2.remotemessage_pb2 import RemoteMessage
            m = RemoteMessage()
            m.remote_ime_batch_edit.ime_counter, m.remote_ime_batch_edit.field_counter = 1, 1
            self._remote_message_protocol._handle_message(m.SerializeToString())

    @property
    def device_info(self):
        dev = WORLD.devices[self.host]
        return {"manufacturer": dev["manufacturer"], "model": dev["model"], "sw_version": dev["sw_version"]}

    def add_is_available_updated_callback(self, cb) -> None:
        self._avail_cbs.append(cb)

    def keep_reconnecting(self, invalid_auth_callback=None) -> None:
        self._invalid_cb = invalid_auth_callback

    def _recover(self) -> None:
        if self.disconnected:
            return
        dev = WORLD.devices.get(self.host)
        if dev and dev["online"] and self._fingerprint() in dev["authorized"]:
            self.dropped = False
            for cb in self._avail_cbs:
                cb(True)
        elif self._invalid_cb:
            self._invalid_cb()

    def disconnect(self) -> None:
        self.disconnected = True
        self.connected = False

    send_launch_app_command = _fake_launch_m
    send_text = _fake_text_m

    @property
    def current_app(self):
        return WORLD.foreground.get(self.host)

    @property
    def is_on(self):
        return WORLD.power.get(self.host)

    @property
    def volume_info(self):
        return WORLD.volume.get(self.host)

    def send_key_command(self, key_code, direction="SHORT") -> None:
        if self.disconnected or self.dead:
            raise ConnectionClosed("Called send_key_command after disconnect")
        if isinstance(key_code, str):
            k = key_code.upper()
            k = k if k.startswith("KEYCODE_") else "KEYCODE_" + k
            from androidtvremote2.remotemessage_pb2 import RemoteKeyCode
            key_code = KEYCODES.get(k) or RemoteKeyCode.Value(k)
        if not self.dropped:
            WORLD.sent.append((self.host, key_code, direction))


async def _fake_browse(self, timeout):
    await asyncio.sleep(0)
    return [dict(m) for m in WORLD.mdns]


async def _fake_peek(ip, port, certfile, keyfile, timeout):
    """android.peek_tls against the fake world: what the TLS endpoint would present (read-only, nothing is sent)."""
    import hashlib
    out = {"port": port, "handshake": "FAIL", "detail": "", "tls_version": None, "cert_present": False, "subject_cn": None,
           "dn_qualifier": None, "issuer_cn": None, "san_ips": [], "san_dns": [], "has_ip_san": False, "marker": False,
           "token": None, "fingerprint": None}
    dev = WORLD.devices.get(ip)
    await asyncio.sleep(0)
    if dev is None or not dev["online"]:
        out.update(handshake="TIMEOUT", detail=f"no TLS handshake within {timeout:.1f} s")
        return out
    if port not in dev["tcp_open"]:
        out.update(handshake="REFUSED", detail="connection refused")
        return out
    if not dev["tls_identity"] or (port == 6466 and not dev.get("tls_6466", True)):
        out.update(detail="TLS handshake failed: WRONG_VERSION_NUMBER")
        return out
    cn = dev.get("cert_cn") or f"atvremote/{dev['name']}/{dev['mac']}"
    out.update(handshake="PASS", tls_version="TLSv1.2", cert_present=True, subject_cn=cn,
               san_ips=list(dev.get("san_ips") or []), has_ip_san=bool(dev.get("san_ips")),
               marker=cn.lower().startswith("atvremote"), token=cn.split("/")[-1],
               fingerprint=hashlib.sha256(f"{ip}|{dev['mac']}|{cn}".encode()).hexdigest())
    return out


def install(apple_world=None) -> AndroidWorld:
    """Patch the Android library class, Bonjour browse and the TCP layer (falls back to the Apple fake)."""
    WORLD.__init__()
    android.AndroidTVRemote = FakeRemote
    android.AndroidTVProvider._browse_mdns = _fake_browse
    android.peek_tls = _fake_peek
    prev_probe, prev_ping = network.probe_tcp, network.ping
    if getattr(prev_probe, "_android_wrapped", False):          # re-install in the same process
        prev_probe, prev_ping = prev_probe._prev, prev_ping._prev

    async def probe(ip, port, timeout=0.8):
        dev = WORLD.devices.get(ip)
        if dev is not None:
            await asyncio.sleep(0)
            if not dev["online"]:
                return network.TcpResult(ip, port, "filtered", 1, "no answer")
            if port in dev.get("filtered", ()):
                return network.TcpResult(ip, port, "filtered", 1, "no answer")
            if port in dev["tcp_open"]:
                return network.TcpResult(ip, port, "open", 1)
            return network.TcpResult(ip, port, "closed", 1, "connection refused")
        return await prev_probe(ip, port, timeout)

    async def ping(ip, timeout=1.5):
        dev = WORLD.devices.get(ip)
        if dev is not None:
            return bool(dev["online"])
        return await prev_ping(ip, timeout)

    probe._android_wrapped = ping._android_wrapped = True
    probe._prev, ping._prev = prev_probe, prev_ping
    network.probe_tcp, network.ping = probe, ping
    return WORLD
