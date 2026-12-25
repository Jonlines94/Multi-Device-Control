"""Android TV / Google TV provider: Android TV Remote Protocol v2 via the `androidtvremote2` library.

Why a dependency and not our own code: the protocol is TLS + protobuf with a certificate/PIN pairing
handshake that has several device quirks; `androidtvremote2` (Apache-2.0, pinned in requirements.txt)
implements it, answers the device's keep-alive pings and is maintained. Everything specific to it lives in
this one module behind `BaseStreamingDevice`, so the library can be replaced without touching the rest.

Identity and identification (0.10.2). These are SEPARATE questions:
  * Is this an Android TV Remote v2 device?  Decided from PROTOCOL EVIDENCE (see `classify_evidence`): a
    read-only TLS handshake on 6467 and 6466, and whether the certificate follows the `atvremote/...`
    convention the library documents. An open port alone proves nothing. The certificate does NOT have to
    contain the IP address (it never does) and does not have to contain a MAC address.
  * Which device is it?  The strongest stable identifier available: the MAC address carried in the
    certificate when there is one. When there is none, discovery does NOT invent an identity: the candidate
    stays "identity pending" and the identifier is settled when the device is paired (see `cert_identifier`).
Discovery is strictly read-only: it never sends a pairing request, a PIN or any protocol message.

Credentials: one self-signed client certificate + key per device under config.ANDROID_CREDENTIALS_DIR,
owner-only permissions. Nothing secret is stored in SQLite, returned by the API or written to the log.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import ssl
import time
import uuid
from datetime import datetime, timezone
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from app import config
from app.providers.base import (
    ANDROID_TV,
    BaseStreamingDevice,
    Capability,
    ConnectionDropped,
    DeviceUnreachable,
    NeedsPairing,
    PairingRejected,
    UnsupportedOperation,
    canonical_key,
    keys_for,
)
from app.providers import android_ime, android_text
from app.services import network
from app.services.connection import ConnState, LinkStats, Trace
from app.services.errors import InvalidRequestError, technical
from app.services.events import console

try:  # pragma: no cover - exercised implicitly
    from androidtvremote2 import AndroidTVRemote, CannotConnect, ConnectionClosed, InvalidAuth
    LIB_ERROR: Optional[str] = None
except Exception as _exc:  # noqa: BLE001 - the app must still start without the optional library
    AndroidTVRemote = None  # type: ignore[assignment,misc]
    LIB_ERROR = f"{type(_exc).__name__}: {_exc}"

    class CannotConnect(Exception):  # type: ignore[no-redef]
        pass

    class ConnectionClosed(Exception):  # type: ignore[no-redef]
        pass

    class InvalidAuth(Exception):  # type: ignore[no-redef]
        pass

log = logging.getLogger("atvfc.android")

API_PORT = 6466          # remote / control
PAIR_PORT = 6467         # pairing
SERVICE_TYPE = "_androidtvremote2._tcp.local."
CLIENT_NAME = "Streaming Device Fleet Controller"
PROTOCOL_NAME = "Android TV Remote v2"
METHOD_TLS = "androidtv-tls"
METHOD_MDNS = "androidtv-mdns"
PAIRING_TTL = 180.0
CONNECT_TIMEOUT = 8.0     # TLS + remote start over a routed link
AVAILABLE_WAIT = 4.0      # how long a press waits for the library's own reconnect
IDENTIFY_TIMEOUT = 4.0
MAC_RE = re.compile(r"^(?:[0-9A-F]{2}:){5}[0-9A-F]{2}$")
CODE_RE = re.compile(r"^[0-9A-F]{6}$")

# ---- identification evidence model (0.10.2) -------------------------------------------------------
CONFIRMED = "ANDROID_TV_CONFIRMED"           # remote-v2 certificate convention AND a MAC-style device identity
HIGH = "ANDROID_TV_HIGH_CONFIDENCE"          # protocol evidence without a MAC identity (identity settles at pairing)
CANDIDATE = "ANDROID_TV_CANDIDATE"           # service port(s) open, not enough protocol evidence: NOT listed as a device
NO_EVIDENCE = "UNKNOWN_HOST"
CONFIDENCE_LABELS = {CONFIRMED: "CONFIRMED", HIGH: "HIGH CONFIDENCE", CANDIDATE: "CANDIDATE ONLY", NO_EVIDENCE: "NONE"}
IDENTIFIED_LEVELS = (CONFIRMED, HIGH)
PENDING_PREFIX = "PENDING:"                   # placeholder identifier of a fleet row whose identity is settled at pairing
CERT_ID_PREFIX = "CERT:"

# generic key -> Android KeyEvent name (the library adds the KEYCODE_ prefix). Phase 1: navigation only.
ANDROID_KEYCODES = {
    "UP": "DPAD_UP", "DOWN": "DPAD_DOWN", "LEFT": "DPAD_LEFT", "RIGHT": "DPAD_RIGHT",
    "SELECT": "DPAD_CENTER", "BACK": "BACK", "HOME": "HOME",
    # 0.22.0: the rest of a Google TV remote (androidtvremote2 RemoteKeyCode names)
    "PLAY_PAUSE": "MEDIA_PLAY_PAUSE", "PLAY": "MEDIA_PLAY", "PAUSE": "MEDIA_PAUSE", "STOP": "MEDIA_STOP",
    "REWIND": "MEDIA_REWIND", "FAST_FORWARD": "MEDIA_FAST_FORWARD", "NEXT": "MEDIA_NEXT", "PREVIOUS": "MEDIA_PREVIOUS",
    "VOLUME_UP": "VOLUME_UP", "VOLUME_DOWN": "VOLUME_DOWN", "MUTE": "VOLUME_MUTE", "POWER": "POWER",
    "CHANNEL_UP": "CHANNEL_UP", "CHANNEL_DOWN": "CHANNEL_DOWN", "SETTINGS": "SETTINGS", "TV_INFO": "INFO",
    "GUIDE": "GUIDE", "CAPTIONS": "CAPTIONS", "INPUT": "TV_INPUT", "MENU": "MENU",
}
HOLD_SECONDS = 1.0          # a "hold" press: START_LONG, this long, END_LONG

# Package -> name for the apps a yacht fleet usually runs (the Applications page mapping wins over this list).
KNOWN_PACKAGES = {
    "com.google.android.apps.tv.launcherx": "Home", "com.google.android.tvlauncher": "Home",
    "com.google.android.leanbacklauncher": "Home", "com.android.tv.settings": "Settings",
    "com.netflix.ninja": "Netflix", "com.google.android.youtube.tv": "YouTube",
    "com.google.android.youtube.tvmusic": "YouTube Music", "com.google.android.youtube.tvkids": "YouTube Kids",
    "com.amazon.amazonvideo.livingroom": "Prime Video", "com.disney.disneyplus": "Disney+",
    "com.plexapp.android": "Plex", "com.spotify.tv.android": "Spotify", "com.hulu.livingroomplus": "Hulu",
    "com.apple.atve.androidtv.appletv": "Apple TV", "com.wbd.stream": "Max", "com.hbo.hbonow": "Max",
    "uk.co.bbc.iplayer": "BBC iPlayer", "air.ITVMobilePlayer": "ITVX", "com.channel4.ondemand": "Channel 4",
    "com.peacocktv.peacockandroid": "Peacock", "com.cbs.ott": "Paramount+", "com.google.android.videos": "Google TV",
    "com.nvidia.tegrazone3": "GeForce NOW", "org.videolan.vlc": "VLC", "com.kodi.android": "Kodi",
    "org.xbmc.kodi": "Kodi", "tv.twitch.android.app": "Twitch", "com.dazn": "DAZN", "com.bskyb.skygo": "Sky Go",
}


def app_name(package: Optional[str], mapping: Optional[Dict[str, str]] = None) -> Optional[str]:
    """A readable name for a Google TV package: the Applications page mapping first, then the list above,
    then the package itself (never invented)."""
    if not package:
        return None
    if mapping and package in mapping:
        return mapping[package]
    return KNOWN_PACKAGES.get(package, package)


class PairingError(Exception):
    """Pairing did not complete (wrong code, cancelled on the TV, expired)."""


class PairingCredentialMissing(NeedsPairing):
    """The device WAS paired (we have a record of it) but its credential files cannot be found."""


class PairingCredentialInvalid(PairingRejected):
    """Credentials exist but cannot be used: unreadable, or the device no longer accepts them."""


class AuthenticatedConnectionFailed(ConnectionDropped):
    """The TLS connection to the control port opened but the authenticated Remote v2 session did not start."""


class RemoteConnectionTimeout(Exception):
    """The control port did not complete an authenticated session in time."""


class ImeNotReady(Exception):
    """The Remote v2 session is up but the TV has not supplied the IME state send_text needs (see android_ime.ready)."""

    def __init__(self, reason: str) -> None:
        super().__init__(android_ime.READY_TEXT.get(reason, reason))
        self.reason = reason


class ImeNotNegotiated(Exception):
    """The TV did not accept the keyboard (IME) channel when the session was set up, so text cannot be delivered."""


# pairing states: ONE vocabulary, ONE function (AndroidTVProvider.pairing_state) calculates them
UNPAIRED, PAIRING, VERIFYING, PAIRED = "UNPAIRED", "PAIRING", "VERIFYING", "PAIRED"
PAIRING_FAILED, CREDENTIAL_MISSING, CREDENTIAL_INVALID = "PAIRING_FAILED", "CREDENTIAL_MISSING", "CREDENTIAL_INVALID"
PAIRING_STATES = (UNPAIRED, PAIRING, VERIFYING, PAIRED, PAIRING_FAILED, CREDENTIAL_MISSING, CREDENTIAL_INVALID)
PAIRING_TEXT = {
    UNPAIRED: "Not paired", PAIRING: "Pairing in progress", VERIFYING: "Verifying the connection", PAIRED: "Paired",
    PAIRING_FAILED: "Pairing failed", CREDENTIAL_MISSING: "Pairing credential missing", CREDENTIAL_INVALID: "Pairing credential invalid",
}


def display_model(info: Dict[str, Any]) -> Optional[str]:
    """"Google Chromecast" / "SHIELD Android TV" style text from the library's device_info."""
    man, model = (info.get("manufacturer") or "").strip(), (info.get("model") or "").strip()
    if man and model and not model.lower().startswith(man.lower()):
        return f"{man} {model}"
    return model or man or None


def available() -> bool:
    return AndroidTVRemote is not None


def is_pending(identifier: Optional[str]) -> bool:
    return bool(identifier) and str(identifier).startswith(PENDING_PREFIX)


def pending_identifier(ip: str) -> str:
    return PENDING_PREFIX + ip


def cert_identifier(fingerprint: Optional[str]) -> Optional[str]:
    """Identity for a device whose certificate carries no MAC: a short SHA-256 of its (public) server
    certificate. Only ever assigned when the person pairs the device, never during discovery."""
    f = re.sub(r"[^0-9A-Fa-f]", "", fingerprint or "")
    return (CERT_ID_PREFIX + f[:20].upper()) if len(f) >= 20 else None


def _short_text(x: Any, n: int = 160) -> str:
    t = " ".join(str(x).split())
    return t if len(t) <= n else t[: n - 1] + "…"


async def peek_tls(ip: str, port: int, certfile: str, keyfile: str, timeout: float) -> Dict[str, Any]:
    """READ-ONLY look at what a TLS endpoint presents: connect, complete the handshake, read the server
    certificate, close. Nothing is sent over the connection - no pairing request, no PIN, no protocol message -
    so the device's state cannot change. Returns handshake PASS | TIMEOUT | REFUSED | FAIL and the certificate facts."""
    out: Dict[str, Any] = {"port": port, "handshake": "FAIL", "detail": "", "tls_version": None, "cert_present": False,
                           "subject_cn": None, "dn_qualifier": None, "issuer_cn": None, "san_ips": [], "san_dns": [],
                           "has_ip_san": False, "marker": False, "token": None, "fingerprint": None}
    try:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE           # device certificates are self-signed; identity comes from content
        with contextlib.suppress(Exception):
            ctx.load_cert_chain(certfile, keyfile)
        _, writer = await asyncio.wait_for(asyncio.open_connection(ip, port, ssl=ctx), timeout)
    except asyncio.TimeoutError:
        out.update(handshake="TIMEOUT", detail=f"no TLS handshake within {timeout:.1f} s")
        return out
    except ConnectionRefusedError:
        out.update(handshake="REFUSED", detail="connection refused")
        return out
    except ssl.SSLError as exc:
        out.update(detail=_short_text(f"TLS handshake failed: {exc.reason or exc}"))
        return out
    except OSError as exc:
        out.update(detail=_short_text(technical(exc)))
        return out
    try:
        obj = writer.transport.get_extra_info("ssl_object")
        der = obj.getpeercert(True) if obj is not None else None
        out["tls_version"] = obj.version() if obj is not None else None
    finally:
        writer.close()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(writer.wait_closed(), 1.0)
    out["handshake"] = "PASS"
    if not der:
        out["detail"] = "TLS completed but the device presented no certificate"
        return out
    out["cert_present"] = True
    out["fingerprint"] = hashlib.sha256(der).hexdigest()
    try:
        from cryptography import x509
        cert = x509.load_der_x509_certificate(der)
        cn = cert.subject.get_attributes_for_oid(x509.OID_COMMON_NAME)
        dq = cert.subject.get_attributes_for_oid(x509.OID_DN_QUALIFIER)
        icn = cert.issuer.get_attributes_for_oid(x509.OID_COMMON_NAME)
        out["subject_cn"] = _short_text(cn[0].value) if cn else None
        out["dn_qualifier"] = _short_text(dq[0].value) if dq else None
        out["issuer_cn"] = _short_text(icn[0].value) if icn else None
        with contextlib.suppress(Exception):
            san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            out["san_ips"] = [str(v) for v in san.get_values_for_type(x509.IPAddress)]
            out["san_dns"] = [str(v) for v in san.get_values_for_type(x509.DNSName)]
        out["has_ip_san"] = bool(out["san_ips"])
        out["marker"] = bool(out["subject_cn"] and out["subject_cn"].lower().startswith("atvremote"))
        out["token"] = (out["subject_cn"] or "").split("/")[-1] or None
    except Exception as exc:  # noqa: BLE001 - an unparseable certificate is evidence too, not an error
        out["detail"] = _short_text(f"certificate could not be parsed: {technical(exc)}")
    return out


def classify_evidence(open_ports: Sequence[int], lib: Optional[Dict[str, Any]], p67: Optional[Dict[str, Any]],
                      p66: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Protocol evidence -> confidence level, never port -> identity.

    CONFIRMED  a TLS handshake completed AND the certificate follows the `atvremote/...` convention AND it carries a MAC identity
    HIGH       a TLS handshake completed AND (the atvremote convention, OR both remote-v2 ports speak TLS, OR a MAC identity)
    CANDIDATE  only one TLS endpoint without any of those, or open ports that do not complete TLS
    UNKNOWN    nothing (no relevant port, nothing answered)
    The certificate's IP/SAN is NOT evidence either way; the connected IP is the network address."""
    reasons: List[str] = []
    tls67 = bool((lib and lib.get("outcome") == "PASS") or (p67 and p67.get("handshake") == "PASS"))
    tls66 = bool(p66 and p66.get("handshake") == "PASS")
    marker = bool((p67 and p67.get("marker")) or (p66 and p66.get("marker")))
    token = (lib or {}).get("token") if (lib and lib.get("outcome") == "PASS") else None
    token = token or (p67 or {}).get("token")
    mac = normalise_mac(token)
    if tls67:
        reasons.append(f"TLS handshake on {PAIR_PORT} completed")
    if tls66:
        reasons.append(f"TLS handshake on {API_PORT} completed")
    if marker:
        reasons.append("the certificate follows the Android TV Remote convention (CN atvremote/…)")
    if mac:
        reasons.append("the certificate carries a MAC-style device identity")
    if not (tls67 or tls66):
        level = CANDIDATE if any(p in (API_PORT, PAIR_PORT) for p in open_ports) else NO_EVIDENCE
        if level == CANDIDATE:
            reasons.append("service port open but no TLS handshake completed - not enough to call it an Android TV")
    elif marker and mac:
        level = CONFIRMED
    elif marker or (tls67 and tls66) or mac:
        level = HIGH
        if not mac:
            reasons.append("no MAC-style identity in the certificate - the stable identity is settled when the device is paired")
    else:
        level = CANDIDATE
        reasons.append("TLS works but nothing marks it as the Android TV Remote service")
    return {"level": level, "tls_6467": tls67, "tls_6466": tls66, "marker": marker, "mac": mac, "token": token, "reasons": reasons}


def safe_dirname(identifier: str) -> str:
    return re.sub(r"[^0-9A-Za-z]", "_", identifier.upper())


def normalise_mac(value: Optional[str]) -> Optional[str]:
    v = (value or "").strip().upper().replace("-", ":")
    return v if MAC_RE.match(v) else None


# --------------------------------------------------------------------------- #
# Credential storage (provider-specific, separate from the Apple credentials)
# --------------------------------------------------------------------------- #
def _protect(path: Path) -> None:
    from app.services.apple_tv import protect_file
    protect_file(path)


class CredentialStore:
    """Pairing material of Android TVs, outside SQLite and outside every API response.

    `<root>/<ref>/cert.pem` + `key.pem`   the CONTROLLER's own client certificate and private key. This is what
                                         androidtvremote2 needs to reconnect: certfile, keyfile, and the host IP it is
                                         given at construction. The TV's server certificate is not stored or needed.
    `<root>/registry.json`               NON-SECRET index: ref -> {ip, name, identifier, identity_kind, paired_at,
                                         verified_at, verify_error}. It lets a credential be found again by address when
                                         the fleet record was created after (or with a different identity than) the pairing.
    `<root>/_probe/`                     the client certificate used only for read-only identification.
    The `ref` (directory name) is the credential reference stored on the fleet device (provider_data.credential_ref)."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    @staticmethod
    def ref_of(identifier: Optional[str]) -> Optional[str]:
        return safe_dirname(identifier) if identifier and not is_pending(identifier) else None

    def _dir(self, name: str) -> Path:
        return self.root / name

    def paths_ref(self, ref: Optional[str]) -> Optional[tuple]:
        if not ref or ref.startswith("_") or "/" in ref or "\\" in ref or ref in (".", ".."):
            return None
        d = self._dir(ref)
        cert, key = d / "cert.pem", d / "key.pem"
        return (str(cert), str(key)) if cert.is_file() and key.is_file() else None

    def paths(self, identifier: Optional[str]) -> Optional[tuple]:
        return self.paths_ref(self.ref_of(identifier))

    def has(self, identifier: Optional[str]) -> bool:
        return self.paths(identifier) is not None

    def validate(self, ref: Optional[str]) -> "tuple[bool, str]":
        """Can the credential be loaded again? Checks the files exist, are not empty and are a matching certificate/key pair."""
        paths = self.paths_ref(ref)
        if paths is None:
            return False, "the credential files are missing"
        try:
            if any(os.path.getsize(p) == 0 for p in paths):
                return False, "a credential file is empty"
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.load_cert_chain(paths[0], paths[1])
        except (OSError, ssl.SSLError) as exc:
            return False, f"the credential could not be loaded ({type(exc).__name__})"
        return True, ""

    def _make(self, d: Path) -> Path:
        d.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            d.chmod(0o700)
        return d

    def probe_paths(self) -> tuple:
        d = self._make(self._dir("_probe"))
        return str(d / "cert.pem"), str(d / "key.pem")

    def new_pending(self) -> Path:
        return self._make(self._dir("_pending") / uuid.uuid4().hex[:12])

    # ---- the non-secret registry -----------------------------------------------------------
    @property
    def _reg_path(self) -> Path:
        return self._dir("registry.json")

    def registry(self) -> Dict[str, Dict[str, Any]]:
        try:
            data = json.loads(self._reg_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write_registry(self, data: Dict[str, Dict[str, Any]]) -> None:
        self._make(self.root)
        tmp = self._reg_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self._reg_path)

    def note(self, ref: str, **fields: Any) -> Dict[str, Any]:
        data = self.registry()
        entry = data.setdefault(ref, {})
        entry.update({k: v for k, v in fields.items()})
        self._write_registry(data)
        return entry

    def entry(self, ref: Optional[str]) -> Dict[str, Any]:
        return dict(self.registry().get(ref or "", {})) if ref else {}

    def lookup_ip(self, ip: str) -> "Optional[tuple]":
        """(ref, entry) of the newest paired credential recorded for this address that still has files, else None."""
        hits = [(r, e) for r, e in self.registry().items() if e.get("ip") == ip and self.paths_ref(r)]
        if not hits:
            return None
        return max(hits, key=lambda x: str(x[1].get("paired_at") or ""))

    def commit(self, pending: Path, identifier: str, *, ip: str = "", name: str = "", kind: str = "MAC") -> str:
        """Make a freshly paired identity permanent (replacing an older one for the same device).
        Returns the credential ref. Raises OSError / PairingError when it cannot be persisted AND loaded back."""
        ref = safe_dirname(identifier)
        target = self._dir(ref)
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        self._make(target.parent)
        shutil.move(str(pending), str(target))
        for f in target.iterdir():
            _protect(f)
        ok, why = self.validate(ref)
        if not ok:
            shutil.rmtree(target, ignore_errors=True)
            raise PairingError(f"the pairing credential could not be saved: {why}")
        self.note(ref, ip=ip, name=name, identifier=identifier, identity_kind=kind, paired_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                  verified_at=None, verify_error=None)
        return ref

    def discard(self, pending: Optional[Path]) -> None:
        if pending is not None:
            shutil.rmtree(pending, ignore_errors=True)

    def forget(self, identifier: Optional[str] = None, *, ref: Optional[str] = None) -> None:
        ref = ref or self.ref_of(identifier)
        if ref and not ref.startswith("_"):
            shutil.rmtree(self._dir(ref), ignore_errors=True)
            data = self.registry()
            if data.pop(ref, None) is not None:
                self._write_registry(data)


# --------------------------------------------------------------------------- #
# Candidates (what the browser shows for a found device)
# --------------------------------------------------------------------------- #
def candidate(ip: str, name: Optional[str], identifier: Optional[str], *, paired: bool, method: str,
              sources: Optional[List[str]] = None, notes: Optional[List[str]] = None,
              model: Optional[str] = None, confidence: Optional[str] = None,
              aliases: Optional[List[str]] = None) -> Dict[str, Any]:
    state = "paired" if paired else "identified"
    if is_pending(identifier):
        identifier = None                      # a placeholder is not an identity
    pending = identifier is None and confidence in IDENTIFIED_LEVELS
    ids = ([identifier] if identifier else []) + [a for a in (aliases or []) if a and a != identifier]
    return {
        "key": ip, "ip": ip, "provider": ANDROID_TV, "platform": "Google TV / Android TV",
        "name": name, "identifier": identifier, "all_identifiers": ids,
        "model": model, "tvos_version": None, "build": None,
        "protocols": [{"protocol": PROTOCOL_NAME, "port": API_PORT, "paired": paired, "pairing": "PIN"}],
        "companion_available": False, "companion_paired": False, "companion_candidates": [],
        "paired": paired,
        "method": method,
        "method_label": "Android TV Remote service" if method == METHOD_TLS else "Bonjour (Android TV)",
        "state": state, "state_label": "DEVICE PAIRED" if paired else "DEVICE IDENTIFIED",
        "ready": "READY" if paired else ("NEEDS_PAIRING" if (identifier or pending) else "CHECK"),
        "confidence": confidence, "confidence_label": CONFIDENCE_LABELS.get(confidence or ""), "identity_pending": pending,
        "notes": (notes or []) if (identifier or pending) else (notes or []) + ["The device did not report an identifier, so it cannot be added automatically."],
        "service_cache": None, "sources": list(sources or []),
    }


@dataclass
class PairingSession:
    id: str
    ip: str
    remote: Any
    name: str
    identifier: str
    pending: Path
    started: float = field(default_factory=time.monotonic)

    def expired(self) -> bool:
        return time.monotonic() - self.started > PAIRING_TTL


# --------------------------------------------------------------------------- #
# The device: one managed, persistent session
# --------------------------------------------------------------------------- #
class AndroidTVDevice(BaseStreamingDevice):
    """One Android TV / Google TV. The command socket stays open (the library answers the device's
    heartbeat pings), commands to one device are serialised, and a press never opens a new connection
    while a healthy one exists."""

    provider = ANDROID_TV

    def __init__(self, owner: "AndroidTVProvider", ip: str, identifier: Optional[str],
                 label: Optional[str] = None, device_id: Optional[int] = None, credential_ref: Optional[str] = None) -> None:
        self.owner = owner
        self.ip = ip
        self.identifier = identifier
        self.credential_ref = credential_ref      # the reference stored on the fleet device (provider_data.credential_ref)
        self.label = label or ip
        self.device_id = device_id
        self.method = METHOD_TLS
        self.remote: Any = None
        self._available = asyncio.Event()
        self._auth_lost = False
        self._lock = asyncio.Lock()
        self.last_used = 0.0
        self.link = LinkStats()
        self.trace: Optional[Trace] = None
        self.info: Dict[str, Any] = {}
        self.last_text: Optional[Dict[str, Any]] = None
        self.ime_log = android_ime.Timeline()            # safe IME event timeline; survives reconnects
        self.transport_results: List[Dict[str, Any]] = []   # engineering text-transport test runs (allow-listed texts only)
        android_ime.SINKS[ip] = self.ime_log

    # ----------------------------- state ----------------------------------- #
    @property
    def connected(self) -> bool:
        return self.remote is not None and self._available.is_set()

    @property
    def atv(self) -> Any:      # the manager asks "is a session open?" the same way for every provider
        return self.remote

    @property
    def state(self) -> ConnState:
        return self.link.state

    def _set_state(self, state: ConnState) -> None:
        self.link.state = state

    def _ev(self, message: str, level: str = "info") -> None:
        console.add(message, level, self.label)

    def _stage(self, name: str):
        return self.trace.stage(name) if self.trace is not None else contextlib.nullcontext()

    # ----------------------------- library callbacks ------------------------- #
    def _on_available(self, remote: Any, is_available: bool) -> None:
        if remote is not self.remote:       # a callback from a session we already threw away
            return
        if is_available:
            self._available.set()
            self.link.connected_at = time.monotonic()
            self._set_state(ConnState.CONNECTED)
            self._ev("Session re-established", "ok")
        else:
            self._available.clear()
            self.link.reconnects += 1
            self._set_state(ConnState.RECONNECTING)
            self._ev("Connection lost - reconnecting", "warn")
            self.ime_log.add("CONNECTION CLOSED", "the Remote v2 session ended; IME state is discarded until the next session")

    def _on_invalid_auth(self, remote: Any) -> None:
        if remote is not self.remote:
            return
        self._auth_lost = True
        self._available.clear()
        self._set_state(ConnState.FAILED)
        self.link.last_error, self.link.last_error_code = "Pairing no longer valid - pair again", "AUTH_FAILED"
        self._ev("The device no longer accepts our pairing - pair it again", "error")

    # ----------------------------- lifecycle ---------------------------------- #
    async def _discard_remote(self) -> None:
        remote, self.remote = self.remote, None
        self._available.clear()
        self.link.connected_at = None
        if remote is not None:
            with contextlib.suppress(Exception):
                remote.disconnect()

    async def _open(self) -> None:
        """Open a new session (lock held). Raises NeedsPairing / PairingRejected / DeviceUnreachable /
        ConnectionDropped / TimeoutError."""
        if not available():
            raise UnsupportedOperation("Android TV control", f"androidtvremote2 is not installed ({LIB_ERROR})")
        found = self.owner.resolve_credentials(self.ip, self.identifier, self.credential_ref)
        if found is None:
            if self.owner.ever_paired(self.ip, self.identifier, self.credential_ref):
                self.link.last_error, self.link.last_error_code = "Pairing credential missing - pair again", "CREDENTIAL_MISSING"
                raise PairingCredentialMissing(self.identifier or self.ip)
            raise NeedsPairing(self.identifier or self.ip)
        self.credential_ref, paths = found
        ok, why = self.owner.store.validate(self.credential_ref)
        if not ok:
            self.link.last_error, self.link.last_error_code = f"Pairing credential invalid: {why}", "CREDENTIAL_INVALID"
            raise PairingCredentialInvalid(why)
        self._auth_lost = False
        if self.trace is not None:
            self.trace.reused = False        # this command had to open a session
        self._set_state(ConnState.RECONNECTING if self.link.connects else ConnState.CONNECTING)
        remote = self.owner.make_remote(self.ip, paths[0], paths[1])
        try:
            with self._stage("connect"):
                await asyncio.wait_for(remote.async_connect(), self.owner.connect_timeout)
        except InvalidAuth as exc:
            self._fail(remote, "AUTH_FAILED", "Pairing no longer valid - pair again")
            raise PairingCredentialInvalid("the device no longer accepts the stored credential") from exc
        except CannotConnect as exc:
            self._fail(remote, "OFFLINE", "Device not reachable")
            raise DeviceUnreachable(str(exc)) from exc
        except ConnectionClosed as exc:
            self._fail(remote, "CONNECTION_LOST", "Connection closed during start-up")
            raise AuthenticatedConnectionFailed(str(exc)) from exc
        except asyncio.TimeoutError as exc:
            self._fail(remote, "TIMEOUT", "Connection timed out")
            raise RemoteConnectionTimeout(f"no authenticated session within {self.owner.connect_timeout:.0f} s") from exc
        except OSError as exc:
            self._fail(remote, "OFFLINE", "Device not reachable")
            raise DeviceUnreachable(str(exc)) from exc
        self.remote = remote
        remote.add_is_available_updated_callback(lambda ok, r=remote: self._on_available(r, ok))
        remote.keep_reconnecting(lambda r=remote: self._on_invalid_auth(r))
        self._available.set()
        self.link.connects += 1
        self.link.connected_at = time.monotonic()
        self.link.last_error = self.link.last_error_code = None
        self._set_state(ConnState.CONNECTED)
        self.info = dict(getattr(remote, "device_info", None) or {})
        self.last_used = time.monotonic()
        self._ev(f"Connected (Android TV Remote v2){' - ' + self.info.get('model', '') if self.info.get('model') else ''}", "ok")
        self.ime_log.add("REMOTE CONNECTION ESTABLISHED", "Remote v2, authenticated session")
        self.ime_log.add("IME SUPPORT ENABLED", "requested by the controller (enable_ime=True)")
        neg = android_ime.negotiated(remote)
        self.ime_log.add("IME NEGOTIATED " + neg, {"YES": "the TV accepted the IME feature", "NO": "the TV did not accept the IME feature"}.get(neg, "unknown"))
        self.ime_log.add("WAITING FOR TEXT FIELD", "open a text field on the TV")
        self.owner.record(self)

    def _fail(self, remote: Any, code: str, text: str) -> None:
        with contextlib.suppress(Exception):
            remote.disconnect()
        self._set_state(ConnState.FAILED if code == "AUTH_FAILED" else ConnState.DISCONNECTED)
        self.link.last_error, self.link.last_error_code = text, code

    async def connect(self) -> None:
        """Make sure a usable session exists (lock held)."""
        if self.remote is not None:
            if self._available.is_set():
                return
            # the library is mid-reconnect: give it a moment before building a new session
            try:
                with self._stage("reconnect_wait"):
                    await asyncio.wait_for(self._available.wait(), self.owner.available_wait)
                return
            except asyncio.TimeoutError:
                await self._discard_remote()
        await self._open()

    async def reset_session(self) -> None:
        """Close the current Remote v2 session and open a new one (engineering: a changed feature profile only applies to a new session)."""
        async with self._lock:
            await self._discard_remote()
            self._set_state(ConnState.DISCONNECTED)
        await self.ensure_connected()

    async def close(self) -> None:
        await self._discard_remote()
        if self.link.state != ConnState.FAILED:
            self._set_state(ConnState.DISCONNECTED)

    async def ensure_connected(self, force: bool = False) -> None:
        waited = time.monotonic()
        async with self._lock:
            trace = Trace()
            trace.add("queue", (time.monotonic() - waited) * 1000)
            self.trace = trace
            try:
                if force and self.remote is not None:
                    self.link.reconnects += 1
                    await self._discard_remote()
                await self.connect()
                self.link.last_timing = trace.to_dict()
            finally:
                self.trace = None

    # ----------------------------- plumbing ------------------------------------- #
    async def _call(self, name: str, fn: Callable[[Any], Any], *, retry: bool = True) -> Any:
        """Run `fn(remote)` on the managed session. Serialised per device; no new connection while a
        healthy one exists; if the session turns out to be gone BEFORE the command was handed over it
        is rebuilt and the command sent ONCE more (never a command that was already sent)."""
        trace = Trace()
        waited = time.monotonic()
        async with self._lock:
            trace.add("queue", (time.monotonic() - waited) * 1000)
            self.trace = trace
            try:
                for attempt in (1, 2):
                    was_live = self.connected
                    start = time.monotonic()
                    try:
                        await self.connect()
                        t_cmd = time.monotonic()
                        result = fn(self.remote)
                        if asyncio.iscoroutine(result) or isinstance(result, asyncio.Future):
                            result = await asyncio.wait_for(result, self.owner.key_timeout)
                        trace.stages["command"] = (time.monotonic() - t_cmd) * 1000
                        self.last_used = time.monotonic()
                        self.link.record(name, True, trace)
                        self._log(name, trace, True)
                        return result
                    except ConnectionClosed as exc:
                        trace.add("failed_attempt", (time.monotonic() - start) * 1000)
                        await self._discard_remote()
                        self._set_state(ConnState.DISCONNECTED)
                        if attempt == 1 and was_live and retry:
                            trace.retried, trace.reused = True, False
                            self.link.reconnects += 1
                            self._set_state(ConnState.RECONNECTING)
                            self._ev("Session was gone - reconnecting", "warn")
                            continue
                        self._note(exc, name)
                        self.link.record(name, False, trace)
                        self._log(name, trace, False)
                        raise ConnectionDropped(str(exc)) from exc
                    except Exception as exc:
                        self._note(exc, name)
                        self.link.record(name, False, trace)
                        self._log(name, trace, False)
                        raise
            finally:
                self.trace = None

    def _note(self, exc: BaseException, op: str) -> None:
        log.warning("op=%s device=%s ip=%s ok=False error=%s", op, self.label, self.ip, technical(exc))
        self.link.last_error = f"{type(exc).__name__}"
        from app.services.errors import translate_error
        self.link.last_error_code = translate_error(exc, op)[0]

    def _log(self, name: str, trace: Trace, ok: bool) -> None:
        t = trace.to_dict()
        parts = [f"COMMAND {name.split('.')[-1].upper()}", f"device={self.device_id or self.label}",
                 f"ok={ok}", f"connection={t['connection']}"]
        for key, label in (("connect", "connect_latency"), ("command", "command_latency")):
            if key in t:
                parts.append(f"{label}={t[key]}ms")
        if t.get("queue", 0) >= 5:
            parts.append(f"queue_wait={t['queue']}ms")
        parts.append(f"total_latency={t['total']}ms")
        if t["retried"]:
            parts.append("retried=1")
        log.log(logging.INFO if config.DEV_MODE else logging.DEBUG, " ".join(parts))

    # ----------------------------- generic operations --------------------------- #
    async def send_key(self, key: str, action: Optional[str] = None) -> None:
        canon = canonical_key(key)
        code = ANDROID_KEYCODES.get(canon or "")
        if code is None:
            raise UnsupportedOperation(f"key {key}", "not enabled for Google TV in this build")
        act = (action or "single_tap").lower()
        name = f"remote.{(canon or key).lower()}"
        if act == "single_tap":
            await self._call(name, lambda r: r.send_key_command(code, "SHORT"))
        elif act == "double_tap":
            await self._call(name, lambda r: (r.send_key_command(code, "SHORT"), r.send_key_command(code, "SHORT")))
        elif act == "hold":     # a long press: the TV sees the key held down for HOLD_SECONDS
            await self._call(name, lambda r: r.send_key_command(code, "START_LONG"))
            await asyncio.sleep(HOLD_SECONDS)
            await self._call(name + ".release", lambda r: r.send_key_command(code, "END_LONG"), retry=False)
        else:
            raise InvalidRequestError(f"unknown press type '{action}'")

    async def wait_ime_ready(self, timeout: Optional[float] = None) -> "tuple[bool, str]":
        """WAIT FOR IME SESSION: bounded wait for the TV's IME state in the CURRENT session. Never waits when the state is already there."""
        timeout = self.owner.ime_wait if timeout is None else timeout
        ok, why = android_ime.ready(self.remote)
        if ok or why == "NOT_NEGOTIATED" or timeout <= 0:
            return ok, why
        self.ime_log.add("WAITING FOR IME STATE", f"up to {timeout:.0f} s for the TV's IME counters")
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            await asyncio.sleep(0.1)
            ok, why = android_ime.ready(self.remote)
            if ok or why in ("NOT_NEGOTIATED", "NO_SESSION"):
                break
        self.ime_log.add("IME STATE RECEIVED" if ok else "IME STATE NOT RECEIVED", android_ime.READY_TEXT.get(why, why))
        return ok, why

    async def send_text(self, text: str, *, seed_field_counter: bool = False, wait: Optional[float] = None, method: Optional[str] = None) -> None:
        """Append text through Remote v2's IME channel (androidtvremote2 `send_text`) on the SAME persistent session the remote keys use.
        The protocol has no acknowledgement, so a normal return means COMMAND_QUEUED: the library queued the message. It is never 'entered'.
        Before sending, the TV's IME state for this session must exist (bounded wait); otherwise ImeNotReady and nothing is sent.
        Records WHAT WAS SENT (length and the two counters the library used), never the text.
        `seed_field_counter` is an ENGINEERING EXPERIMENT (copy the show request's counter into the library first); nothing in the product sets it."""
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        await self.ensure_connected()
        ok, why = await self.wait_ime_ready(wait)
        if not ok:
            self.last_text = {"result": "FAIL", "at": now, "chars": len(text), "state": "IME_NOT_READY", "reason": why, "level": "NOT SENT",
                              "exception": "ImeNotNegotiated" if why == "NOT_NEGOTIATED" else "ImeNotReady",
                              "seq": self.ime_log.seq}
            self.ime_log.add("TEXT NOT SENT - IME SESSION NOT READY", f"{android_ime.READY_TEXT.get(why, why)} ({len(text)} characters)")
            if why == "NOT_NEGOTIATED":
                raise ImeNotNegotiated("the TV did not accept the keyboard channel")
            raise ImeNotReady(why)
        used: Dict[str, Any] = {}

        def go(r: Any) -> Any:
            if android_ime.negotiated(r) == "NO":
                raise ImeNotNegotiated("the TV did not accept the keyboard channel")
            st = android_ime.state_of(r)
            if seed_field_counter and st and st.last_show_counter is not None and not st.batch_edits:
                r._remote_message_protocol.ime_field_counter = st.last_show_counter
                used["seeded"] = True
            used.update(android_ime.library_counters(r), show_requests=st.show_requests if st else 0,
                        batch_edits=st.batch_edits if st else 0, field_status=bool(st and st.field_status_received))
            res = android_text.transport(method or self.owner.text_method).deliver(r, text)
            if isinstance(res, dict):
                used.update({k: v for k, v in res.items() if k in ("ime_counter", "field_counter", "start", "end", "generation")})
            return None
        try:
            await self._call("ime.send_text", go, retry=False)
        except Exception as exc:
            self.last_text = {"result": "FAIL", "at": now, "chars": len(text), "exception": type(exc).__name__, "state": "PROTOCOL_ERROR",
                              "level": "NOT SENT", **used, "seq": self.ime_log.seq}
            self.ime_log.add("TEXT COMMAND FAILED", f"{type(exc).__name__} ({len(text)} characters)")
            raise
        seq = self.ime_log.add("TEXT COMMAND SENT", f"{len(text)} characters; IME counter used {used.get('ime_counter')}; field counter used {used.get('field_counter')}"
                               + ("; field counter seeded from the show request (EXPERIMENT)" if used.get("seeded") else ""),
                               chars=len(text), **{k: v for k, v in used.items() if k in ("ime_counter", "field_counter")})
        self.last_text = {"result": "SUCCESS", "at": now, "chars": len(text), "state": "COMMAND_QUEUED", "level": "TEXT COMMAND SENT",
                          "visual_confirmation_required": True, **used, "seq": seq}

    async def watch_after_send(self, seconds: float = 2.0) -> None:
        """Watch the session after a send: a RemoteError or a closed connection makes the state PROTOCOL_ERROR; otherwise PROTOCOL_SENT.
        Neither means the TV applied the text - that is VISUAL_CONFIRMATION_REQUIRED, always."""
        lt = self.last_text
        if not lt or lt.get("result") != "SUCCESS":
            return
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            await asyncio.sleep(0.2)
        after = self.ime_log.since(lt.get("seq", 0))
        bad = [e["kind"] for e in after if e["kind"] in ("RemoteError", "CONNECTION CLOSED")]
        lt["state"] = "PROTOCOL_ERROR" if bad else "PROTOCOL_SENT"
        lt["protocol_errors"] = bad

    def ime_info(self) -> Dict[str, Any]:
        """Diagnostics for the keyboard channel. No I/O, no field text."""
        info = android_ime.snapshot(self.remote, self.connected)
        lt = dict(self.last_text) if self.last_text else None
        if lt:
            after = [e for e in self.ime_log.since(lt.get("seq", 0)) if e["kind"].startswith("RemoteIme")]
            lt["tv_responded"] = bool(after)                       # an IME message arrived after the send: NOT proof the text was applied
            lt["responses_after_send"] = [e["kind"] for e in after][:5]
            if lt["result"] == "SUCCESS":
                lt["level"] = "TV RESPONDED WITH IME TRAFFIC (not proof)" if after else "TEXT COMMAND SENT"
                lt["counters_after"] = android_ime.library_counters(self.remote) if self.connected else None
        info["last_text_send"] = lt
        info["device_version"] = (self.info or {}).get("sw_version")
        return info

    async def ime_test_send(self, text: str, wait: float = 2.0, seed_field_counter: bool = False) -> Dict[str, Any]:
        """Engineering test: send `text` through the provider's native path, then watch the session for `wait` seconds."""
        with contextlib.suppress(Exception):
            await self.ensure_connected()              # so BEFORE shows the real session; failures surface in the send below
        before = self.ime_info()
        exc_name: Optional[str] = None
        reason: Optional[str] = None
        try:
            await self.send_text(text, seed_field_counter=seed_field_counter)
        except ImeNotReady as exc:
            exc_name, reason = type(exc).__name__, exc.reason
        except Exception as exc:  # noqa: BLE001 - reported by class name so A-J can be told apart
            exc_name = type(exc).__name__
        if exc_name is None:
            await self.watch_after_send(wait)
        after = self.ime_info()
        return {"before": before, "after": after, "exception": exc_name, "reason": reason, "sent": exc_name is None,
                "waited_s": wait if exc_name is None else 0}

    async def launch_app(self, app_id: str) -> None:
        """Open an app on the TV. Prefer ADB when the Google TV is set up for it (screen view): the remote-protocol
        launch opens a link, so it does nothing for a bare package name, which is what most app ids are. ADB opens a
        package by its own launcher activity. Falls back to the remote protocol when ADB is not available."""
        self.require(Capability.APP_LAUNCH, "app launch")
        if self.device_id is not None:
            from app.services import google_adb
            dev = {"id": self.device_id, "provider": "ANDROID_TV", "ip": self.ip}
            if google_adb.can_type(dev):
                try:
                    await asyncio.to_thread(google_adb.launch_app, dev, app_id)
                    return
                except Exception as exc:  # noqa: BLE001 - fall back to the remote protocol (handles deep links)
                    log.info("ADB app launch failed (%s); trying the remote protocol", type(exc).__name__)
        await self._call("launch_app", lambda r: r.send_launch_app_command(app_id), retry=False)

    async def get_current_app(self) -> Optional[Dict[str, Optional[str]]]:
        self.require(Capability.CURRENT_APP, "current app")
        pkg = await self._call("current_app", lambda r: r.current_app)
        return {"app_id": pkg, "name": app_name(pkg, self.owner.package_names())} if pkg else None

    async def get_device_info(self) -> Dict[str, Any]:
        await self._call("info", lambda r: None)
        return self._device_dict()

    def live_state(self) -> Dict[str, Any]:
        """What the TV last told this session about itself (no traffic): power, foreground app, volume.
        Empty when there is no live session."""
        r = self.remote
        if r is None or not self._available.is_set():
            return {}
        out: Dict[str, Any] = {}
        try:
            on = r.is_on
            out["power"] = None if on is None else ("ON" if on else "STANDBY")
            out["app_id"] = r.current_app or None
            v = r.volume_info or None
            if v:
                out["volume"] = {"level": v.get("level"), "max": v.get("max"), "muted": bool(v.get("muted"))}
        except Exception:  # noqa: BLE001 - a half-built session reports nothing
            return {}
        return out

    async def power(self, on: bool) -> None:
        """WAKEUP / SLEEP are explicit (not the POWER toggle), so pressing 'on' twice never turns a TV off."""
        self.require(Capability.POWER_CONTROL, "power control")
        await self._call("power_on" if on else "power_off",
                         lambda r: r.send_key_command("WAKEUP" if on else "SLEEP", "SHORT"), retry=False)

    def _device_dict(self) -> Dict[str, Any]:
        info = self.info or {}
        return {"name": self.label, "model": display_model(info), "manufacturer": info.get("manufacturer"),
                "version": info.get("sw_version"), "build": None, "address": self.ip,
                "identifier": self.identifier, "companion_available": True, "companion_paired": True,
                "method": self.method}

    async def execute(self, command: str, params: Dict[str, Any], res: Any) -> Optional[Dict[str, Any]]:
        if canonical_key(command) is not None:
            await self.send_key(command, params.get("action"))
            res.protocol = PROTOCOL_NAME
            return {"timing": self.link.last_timing} if params.get("_timing") else None
        if command in ("capabilities", "info"):
            snap = await self.snapshot()
            return {"snapshot": snap, "power_supported": True, "live": self.live_state()}
        if command == "launch_app":
            app = str(params.get("bundle_id") or "").strip()
            if not app or len(app) > 200 or any(c in app for c in " \t\r\n"):
                raise InvalidRequestError("a valid application id is required")
            await self.launch_app(app)
            res.protocol = PROTOCOL_NAME
            return None
        if command == "app_list":
            raise UnsupportedOperation("app list", "Android TV Remote v2 cannot list apps")
        if command == "text_append":
            text = params.get("text")
            if not isinstance(text, str) or not text or len(text) > 200 or any(c in text for c in "\r\n\x00"):
                raise InvalidRequestError("text must be 1-200 characters on one line")
            w = params.get("wait")
            await self.send_text(text, wait=float(w) if isinstance(w, (int, float)) else None)
            res.protocol = PROTOCOL_NAME
            return None
        if command == "text_backspace":
            n = max(1, min(int(params.get("count") or 1), 50))
            for _ in range(n):                    # a real Delete key press on the existing authenticated session
                await self._call("remote.delete", lambda r: r.send_key_command("DEL", "SHORT"), retry=False)
            if self.remote is not None:
                from app.providers.android_ime_session import GoogleTVImeSession
                GoogleTVImeSession.of(self.remote).note_delete(n)
            res.protocol = PROTOCOL_NAME
            return None
        if command in ("text_set", "text_clear", "text_get"):
            self.require(Capability.TEXT_INPUT, "text input")
            raise UnsupportedOperation(command.replace("_", " "), "the Android TV channel can only append; it cannot read, clear or replace text")
        if command == "focus_state":
            self.require(Capability.TEXT_INPUT, "text input")
            return {"focus": "UNKNOWN"}          # the protocol does not tell us whether a field has focus
        if command in ("power_on", "power_off"):
            await self.power(command == "power_on")
            res.protocol = PROTOCOL_NAME
            return None
        if command == "current_app":
            return {"app": await self.get_current_app()}
        raise InvalidRequestError(f"unknown command '{command}'")

    # ----------------------------- diagnostics ------------------------------------ #
    async def snapshot(self) -> Dict[str, Any]:
        await self._call("snapshot", lambda r: None)
        keys = set(keys_for(ANDROID_TV))
        caps = self.capabilities()
        groups = [{"name": "Remote Control", "state": "SUPPORTED",
                   "details": {k.replace("_", " ").title(): ("Available" if k in keys else "Unsupported") for k in
                               ("UP", "DOWN", "LEFT", "RIGHT", "SELECT", "BACK", "HOME", "PLAY_PAUSE", "VOLUME_UP",
                                "VOLUME_DOWN", "MUTE", "POWER", "REWIND", "FAST_FORWARD", "CHANNEL_UP", "CHANNEL_DOWN")}}]
        for label, c in (("App Launch", Capability.APP_LAUNCH), ("Text Input", Capability.TEXT_INPUT),
                         ("Power", Capability.POWER_CONTROL), ("Current App", Capability.CURRENT_APP)):
            on = caps[c.value]["supported"]
            groups.append({"name": label, "state": "SUPPORTED" if on else "NOT ENABLED",
                           "details": {"Status": caps[c.value]["note"] or ("Available" if on else "Unsupported")}})
        return {
            "device": self._device_dict(),
            "protocols": [{"protocol": PROTOCOL_NAME, "port": API_PORT, "pairing": "PIN", "has_credentials": True,
                           "identifier": self.identifier, "requires_password": False}],
            "companion": "SUPPORTED", "interface_map": {}, "feature_states": {}, "feature_protocol": {},
            "groups": groups, "power_supported": True, "capabilities": caps, "provider": ANDROID_TV,
            "live": self.live_state(),
        }

    async def connection_test(self) -> Dict[str, Any]:
        """Fresh connection with timings (Diagnostics: PING/CONNECT TEST)."""
        async with self._lock:
            await self._discard_remote()
        t0 = time.monotonic()
        r = await network.probe_tcp(self.ip, API_PORT, 3.0)
        scan_ms = int((time.monotonic() - t0) * 1000)
        if not r.open:
            raise DeviceUnreachable(f"TCP {API_PORT} {r.state}")
        t1 = time.monotonic()
        async with self._lock:
            await self.connect()
        return {"scan_ms": scan_ms, "connect_ms": int((time.monotonic() - t1) * 1000),
                "device": self._device_dict(), "method": self.method}


# --------------------------------------------------------------------------- #
# The provider: device registry, identification, discovery, pairing
# --------------------------------------------------------------------------- #
class AndroidTVProvider:
    def __init__(self, manager: Any, store_dir: Optional[Path] = None) -> None:
        self.manager = manager
        self.store = CredentialStore(store_dir or config.ANDROID_CREDENTIALS_DIR)
        self.devices: Dict[str, AndroidTVDevice] = {}
        self._by_id: Dict[int, AndroidTVDevice] = {}
        self.pairings: Dict[str, PairingSession] = {}
        self.choice_path = Path(store_dir or config.ANDROID_CREDENTIALS_DIR).parent / "android_text.json"
        _c = android_text.load_choice(self.choice_path)
        self.text_method, self.feature_profile = _c["method"], _c["profile"]     # engineering choice, see android_text.py
        self.ime_wait = 5.0                       # bounded WAIT FOR IME SESSION before send_text (seconds)
        self.connect_timeout = CONNECT_TIMEOUT
        self.available_wait = AVAILABLE_WAIT
        self.key_timeout = 5.0
        self.recorder: Optional[Callable[[AndroidTVDevice], None]] = None
        self._probe_lock = asyncio.Lock()
        self._phase: Dict[str, str] = {}          # ip -> PAIRING | VERIFYING (transient, in memory)
        self._failure: Dict[str, str] = {}        # ip -> why the last pairing/verification failed (in memory)

    # ----------------------------- library seam ----------------------------------- #
    def make_remote(self, ip: str, cert: str, key: str) -> Any:
        if not available():
            raise UnsupportedOperation("Android TV control", f"androidtvremote2 is not installed ({LIB_ERROR})")
        # Text input IS part of Remote v2: the keyboard (IME) channel is requested on every session. It is not an operator
        # option and has nothing to do with Google Cast. The wrapper below only observes the TV's IME messages.
        android_ime.install_observer()
        return AndroidTVRemote(CLIENT_NAME, cert, key, ip, api_port=API_PORT, pair_port=PAIR_PORT, enable_ime=True,
                             enable_voice=(self.feature_profile == "reference"))

    # ----------------------------- devices ----------------------------------------- #
    @property
    def idle_seconds(self) -> int:
        return getattr(self.manager, "idle_seconds", 300)

    def device(self, ip: str, identifier: Optional[str] = None, label: Optional[str] = None,
               device_id: Optional[int] = None, credential_ref: Optional[str] = None) -> AndroidTVDevice:
        if is_pending(identifier):
            identifier = None                  # identity settles at pairing; until then the device is tracked by address
        key = identifier or ip
        dev = self.devices.get(key) or self.devices.get(ip)
        if dev is None:
            dev = AndroidTVDevice(self, ip, identifier, label, device_id, credential_ref)
            self.devices[key] = dev
        else:
            if credential_ref:
                dev.credential_ref = credential_ref
            if dev.ip != ip:     # address changed (DHCP): drop the stale session
                dev.ip = ip
                dev.remote, old = None, dev.remote
                dev._available.clear()
                if old is not None:
                    with contextlib.suppress(Exception):
                        old.disconnect()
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

    # ----------------------------- credentials and pairing state (ONE source of truth) ---- #
    def resolve_credentials(self, ip: str, identifier: Optional[str] = None, ref: Optional[str] = None) -> "Optional[tuple]":
        """(ref, (cert, key)) of the credential that belongs to this device, or None.
        Order: the reference stored on the fleet device, then the device identity, then the credential recorded for this
        address (a pairing done before the fleet record existed). The last step is what stops a pairing from being lost
        when the fleet record was created with a different identity than the one the pairing used."""
        for r in (ref, CredentialStore.ref_of(identifier)):
            p = self.store.paths_ref(r)
            if p:
                return r, p
        hit = self.store.lookup_ip(ip)
        if hit:
            return hit[0], self.store.paths_ref(hit[0])
        return None

    def ever_paired(self, ip: str, identifier: Optional[str] = None, ref: Optional[str] = None) -> bool:
        reg = self.store.registry()
        refs = {r for r in (ref, CredentialStore.ref_of(identifier)) if r}
        return bool(refs & set(reg)) or any(e.get("ip") == ip for e in reg.values())

    def pairing_state(self, ip: str, identifier: Optional[str] = None, ref: Optional[str] = None,
                      device: Optional[AndroidTVDevice] = None, legacy_paired: bool = False) -> Dict[str, Any]:
        """THE pairing state of an Android TV, calculated in one place from facts that can be checked:
        an active pairing session, an active verification, the credential files (loadable?), the record of a verified
        connection, and whether the device has rejected the credential. The database flag is NOT consulted except for
        devices paired by earlier versions (no verification record yet), and a stored flag never overrides a missing file."""
        def out(state: str, detail: str = "", **kw: Any) -> Dict[str, Any]:
            return {"state": state, "label": PAIRING_TEXT[state], "detail": detail, "paired": state == PAIRED,
                    "credential_ref": kw.pop("ref", None), "verified_at": kw.pop("verified_at", None), **kw}
        if any(p.ip == ip for p in self.pairings.values()) or self._phase.get(ip) == PAIRING:
            return out(PAIRING, "waiting for the code from the television")
        if self._phase.get(ip) == VERIFYING:
            return out(VERIFYING, "opening an authenticated connection with the saved credential")
        found = self.resolve_credentials(ip, identifier, ref)
        if found is None:
            if self.ever_paired(ip, identifier, ref):
                return out(CREDENTIAL_MISSING, "this device was paired but its credential files are not on this computer")
            return out(UNPAIRED, self._failure.get(ip, "") if self._failure.get(ip) else "")
        ref, _paths = found
        ok, why = self.store.validate(ref)
        if not ok:
            return out(CREDENTIAL_INVALID, why, ref=ref)
        ent = self.store.entry(ref)
        dev = device or self.devices.get(identifier or "") or self.devices.get(ip)
        if dev is not None and getattr(dev, "_auth_lost", False):
            return out(CREDENTIAL_INVALID, "the device no longer accepts the saved credential", ref=ref)
        if ent.get("verified_at"):
            return out(PAIRED, "", ref=ref, verified_at=ent["verified_at"])
        if ent.get("verify_error"):
            return out(PAIRING_FAILED, ent["verify_error"], ref=ref)
        if legacy_paired:        # paired by an earlier version: the credential loads; the first connection proves it
            return out(PAIRED, "paired by an earlier version - not yet re-verified", ref=ref, legacy=True)
        return out(PAIRING_FAILED, "the credential was saved but the connection has not been verified yet", ref=ref)

    def device_by_id(self, device_id: int) -> Optional[AndroidTVDevice]:
        return self._by_id.get(device_id)

    def is_live(self, device_id: int) -> bool:
        dev = self._by_id.get(device_id)
        return bool(dev is not None and dev.connected)

    async def forget(self, key: str, *, delete_credentials: bool = True) -> bool:
        dev = self.devices.pop(key, None)
        if dev is None:
            return False
        if dev.device_id is not None:
            self._by_id.pop(dev.device_id, None)
        await dev.close()
        if delete_credentials:
            self.store.forget(dev.identifier, ref=dev.credential_ref)
        return True

    def package_names(self) -> Dict[str, str]:
        """Google TV package -> the name given to it under Applications (favourites)."""
        fn = getattr(self.manager, "android_package_names", None)
        try:
            return dict(fn() or {}) if callable(fn) else {}
        except Exception:  # noqa: BLE001
            return {}

    @property
    def keep_live(self) -> bool:
        """0.22.0: keep one Remote v2 session open per paired Google TV so power, app and volume stay current
        (the TV pings the session every 5 s; nothing is polled)."""
        return bool(getattr(self.manager, "google_keep_live", True))

    def record(self, dev: AndroidTVDevice) -> None:
        if self.recorder is not None:
            try:
                self.recorder(dev)
            except Exception:  # noqa: BLE001 - bookkeeping must never break control
                log.exception("recording connection failed")

    async def housekeeping(self) -> None:
        now = time.monotonic()
        for dev in [d for d in set(self.devices.values()) if d.remote is not None]:
            if self.keep_live:
                continue
            if self.idle_seconds > 0 and now - dev.last_used > self.idle_seconds and not dev._lock.locked():
                console.add(f"Closed idle connection (unused {int(now - dev.last_used)} s)", "info", dev.label)
                await dev.close()
        for sid in [s for s, p in self.pairings.items() if p.expired()]:
            await self.cancel_pairing(sid)

    async def close_all(self) -> None:
        for sid in list(self.pairings):
            await self.cancel_pairing(sid)
        await asyncio.gather(*(d.close() for d in set(self.devices.values())), return_exceptions=True)

    # ----------------------------- identification ----------------------------------- #
    async def identify(self, ip: str, timeout: float = IDENTIFY_TIMEOUT) -> Optional[Dict[str, Any]]:
        """Positively identify an Android TV: TLS handshake on the pairing port and read the identity
        the device presents. Returns None for anything else (an open port alone is never enough)."""
        return (await self.identify_ex(ip, timeout))[0]

    async def assess(self, ip: str, ports: Optional[Sequence[int]] = None, timeout: float = IDENTIFY_TIMEOUT) -> Dict[str, Any]:
        """Collect protocol evidence from an address (READ-ONLY) and classify it. `ports` = the remote-v2 ports that
        are open (None = try both). Nothing is sent beyond a TLS handshake: pairing is never started."""
        want = tuple(p for p in (PAIR_PORT, API_PORT) if ports is None or p in ports)
        base: Dict[str, Any] = {"ip": ip, "outcome": "FAIL", "detail": "", "name": None, "identifier": None, "id_kind": None,
                                "lib": None, "tls_6467": None, "tls_6466": None, "fingerprint": None,
                                "certificate": {"present": False, "subject_cn": None, "dn_qualifier": None, "san_ips": [],
                                                "ip_identity": "NOT PRESENT", "ip_identity_required": False}}
        if not available() or ":" in ip:
            base.update(outcome="UNAVAILABLE", level=NO_EVIDENCE, reasons=[], detail="Android TV library not installed" if not available() else "IPv6 is not supported")
            return base
        try:
            cert, key = self.store.probe_paths()
            remote = self.make_remote(ip, cert, key)
            async with self._probe_lock:     # one-time key generation must not race
                await remote.async_generate_cert_if_missing()
                for f in (cert, key):
                    _protect(Path(f))
        except Exception as exc:  # noqa: BLE001
            base.update(level=NO_EVIDENCE, reasons=[], detail=_short_text(technical(exc)))
            return base

        async def lib_call() -> Dict[str, Any]:
            try:
                name, token = await asyncio.wait_for(remote.async_get_name_and_mac(), timeout)
                return {"outcome": "PASS", "name": name, "token": token, "detail": ""}
            except asyncio.TimeoutError:
                return {"outcome": "TIMEOUT", "detail": f"no TLS identity within {timeout:.1f} s"}
            except Exception as exc:  # noqa: BLE001 - refused / not TLS / odd certificate
                log.debug("assess %s: library handshake failed (%s)", ip, technical(exc))
                return {"outcome": "FAIL", "detail": _short_text(technical(exc))}

        jobs: Dict[str, Any] = {}
        if PAIR_PORT in want:
            jobs["lib"] = lib_call()
            jobs["p67"] = peek_tls(ip, PAIR_PORT, cert, key, timeout)
        if API_PORT in want:
            jobs["p66"] = peek_tls(ip, API_PORT, cert, key, timeout)
        got = dict(zip(jobs, await asyncio.gather(*jobs.values(), return_exceptions=True)))
        for k, v in list(got.items()):
            if isinstance(v, BaseException):
                got[k] = ({"outcome": "FAIL", "detail": _short_text(technical(v))} if k == "lib"
                          else {"port": PAIR_PORT if k == "p67" else API_PORT, "handshake": "FAIL", "detail": _short_text(technical(v))})
        lib, p67, p66 = got.get("lib"), got.get("p67"), got.get("p66")
        ev = classify_evidence(list(ports) if ports is not None else [API_PORT, PAIR_PORT], lib, p67, p66)
        peeks = [p for p in (p67, p66) if p]
        shown = next((p for p in (p67, p66) if p and p.get("cert_present")), None)
        name = (lib or {}).get("name") if (lib and lib.get("outcome") == "PASS") else None
        outcomes = [(lib or {}).get("outcome")] + [p.get("handshake") for p in peeks]
        outcomes = [o for o in outcomes if o]
        identified = ev["level"] in IDENTIFIED_LEVELS
        if identified:
            outcome, detail = "PASS", "; ".join(ev["reasons"])
        elif outcomes and all(o == "TIMEOUT" for o in outcomes):
            outcome, detail = "TIMEOUT", f"no TLS identity within {timeout:.1f} s"
        else:
            bits = [d for d in ((lib or {}).get("detail"), (p67 or {}).get("detail"), (p66 or {}).get("detail")) if d]
            outcome = "FAIL"
            detail = _short_text("; ".join(ev["reasons"] + list(dict.fromkeys(bits))) or "no Android TV Remote evidence")
        cert_info = base["certificate"]
        if shown:
            cert_info.update(present=True, subject_cn=shown.get("subject_cn"), dn_qualifier=shown.get("dn_qualifier"),
                             san_ips=shown.get("san_ips", []), issuer_cn=shown.get("issuer_cn"),
                             ip_identity="PRESENT" if shown.get("has_ip_san") else "NOT PRESENT", fingerprint=shown.get("fingerprint"))
        elif lib and lib.get("outcome") == "PASS":
            cert_info.update(present=True)
        base.update(outcome=outcome, detail=detail, level=ev["level"], reasons=ev["reasons"], name=name or None,
                    identifier=ev["mac"], id_kind="MAC" if ev["mac"] else None, token=ev["token"],
                    lib=lib, tls_6467=p67, tls_6466=p66, fingerprint=(shown or {}).get("fingerprint"))
        return base

    async def identify_assessed(self, ip: str, ports: Optional[Sequence[int]] = None, timeout: float = IDENTIFY_TIMEOUT
                                ) -> "tuple[Optional[Dict[str, Any]], Dict[str, Any]]":
        """(candidate | None, assessment). A candidate exists only for CONFIRMED / HIGH confidence.
        A completed, VERIFIED pairing with this address is itself protocol evidence (the device accepted our client
        certificate and answered the Remote v2 handshake), so it upgrades the level to CONFIRMED."""
        a = await self.assess(ip, ports, timeout)
        mac = a["identifier"]
        alias = cert_identifier(a.get("fingerprint"))
        st = self.pairing_state(ip, mac or alias)
        if st["paired"] and st.get("verified_at") and a["level"] not in (CONFIRMED,):
            a["level"] = CONFIRMED
            a["reasons"] = list(a.get("reasons") or []) + ["a pairing with this device was completed and verified"]
            if a["outcome"] != "PASS":
                a["outcome"], a["detail"] = "PASS", "; ".join(a["reasons"])
        if a["level"] not in IDENTIFIED_LEVELS:
            return None, a
        ident = mac
        if ident is None and st["paired"]:
            # identity settled by an earlier pairing (certificate-derived): use it, do not fall back to "pending"
            ent = self.store.entry(st.get("credential_ref"))
            ident = ent.get("identifier") if ent.get("identity_kind") == "CERT_FINGERPRINT" else None
        c = candidate(ip, a["name"] or None, ident, paired=st["paired"], method=METHOD_TLS, confidence=a["level"],
                      aliases=[alias] if alias else None)
        c["pairing_state"], c["pairing_label"] = st["state"], st["label"]
        return c, a

    async def identify_ex(self, ip: str, timeout: float = IDENTIFY_TIMEOUT
                          ) -> "tuple[Optional[Dict[str, Any]], str, str]":
        """identify() that also says WHY it did not identify (discovery diagnostics).
        Returns (candidate | None, outcome, detail); outcome is PASS | TIMEOUT | FAIL | UNAVAILABLE."""
        cand, a = await self.identify_assessed(ip, None, timeout)
        return cand, a["outcome"], a["detail"] if cand is None else ""

    async def probe_ip(self, ip: str) -> Optional[Dict[str, Any]]:
        """ADD BY IP: is there an Android TV at this address? (fast when 6467 is closed)"""
        r = await network.probe_tcp(ip, PAIR_PORT, 1.5)
        if not r.open:
            return None
        return await self.identify(ip)

    # ----------------------------- discovery ----------------------------------------- #
    async def _browse_mdns(self, timeout: float) -> List[Dict[str, Any]]:
        """Raw _androidtvremote2._tcp answers: [{name, ip, port}]. Local network only (multicast)."""
        from zeroconf import IPVersion, ServiceStateChange
        from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo, AsyncZeroconf

        seen: Dict[str, None] = {}

        def on_change(zeroconf: Any, service_type: str, name: str, state_change: Any) -> None:
            if state_change in (ServiceStateChange.Added, ServiceStateChange.Updated):
                seen.setdefault(name)

        azc = AsyncZeroconf(ip_version=IPVersion.V4Only)
        out: List[Dict[str, Any]] = []
        try:
            browser = AsyncServiceBrowser(azc.zeroconf, SERVICE_TYPE, handlers=[on_change])
            await asyncio.sleep(timeout)
            await browser.async_cancel()
            for name in list(seen):
                info = AsyncServiceInfo(SERVICE_TYPE, name)
                if await info.async_request(azc.zeroconf, 1500):
                    for addr in info.parsed_addresses(IPVersion.V4Only):
                        out.append({"name": name.split("." + SERVICE_TYPE)[0], "ip": addr, "port": info.port})
        finally:
            await azc.async_close()
        return out

    async def discover_mdns(self, timeout: float = 4.0) -> List[Dict[str, Any]]:
        """Local Bonjour discovery of Android TVs, each confirmed by the same TLS identification."""
        if not available():
            return []
        try:
            raw = await self._browse_mdns(timeout)
        except Exception as exc:  # noqa: BLE001 - multicast unavailable here
            log.info("Android TV mDNS discovery unavailable: %s", technical(exc))
            return []
        results = await asyncio.gather(*(self.identify(r["ip"]) for r in raw))
        out: List[Dict[str, Any]] = []
        for r, cand in zip(raw, results):
            if cand is None:     # advertised but did not identify: keep it visible, honestly marked
                cand = candidate(r["ip"], r["name"], None, paired=False, method=METHOD_MDNS)
            else:
                cand["name"] = r["name"] or cand["name"]   # the friendly name beats the certificate's model
                cand["method"], cand["method_label"] = METHOD_MDNS, "Bonjour (Android TV)"
            cand["sources"] = ["mdns"]
            out.append(cand)
        return out

    # ----------------------------- pairing -------------------------------------------- #
    async def start_pairing(self, ip: str) -> Dict[str, Any]:
        """Open pairing: the TV now shows a code. Credentials are created in a pending folder and
        only become the device's identity once the code is accepted."""
        for sid in [s for s, p in self.pairings.items() if p.ip == ip]:
            await self.cancel_pairing(sid)
        self._phase.pop(ip, None)
        pending = self.store.new_pending()
        remote = self.make_remote(ip, str(pending / "cert.pem"), str(pending / "key.pem"))
        try:
            await remote.async_generate_cert_if_missing()
            a = await self.assess(ip, None, 6.0)         # read-only evidence first: no pairing request unless it is an Android TV
            if a["level"] not in IDENTIFIED_LEVELS:
                raise DeviceUnreachable("not an Android TV")
            name, mac = a["name"] or "", a["identifier"]
            kind = "MAC"
            if mac is None:
                mac, kind = cert_identifier(a.get("fingerprint")), "CERT_FINGERPRINT"
            if mac is None:
                raise DeviceUnreachable("the device did not present a certificate to take an identity from")
            await asyncio.wait_for(remote.async_start_pairing(), 10)
        except (CannotConnect, OSError) as exc:
            self._abort(remote, pending)
            raise DeviceUnreachable(str(exc)) from exc
        except ConnectionClosed as exc:
            self._abort(remote, pending)
            raise PairingError("the device closed the pairing connection") from exc
        except BaseException:
            self._abort(remote, pending)
            raise
        sid = "atv2-" + uuid.uuid4().hex[:12]
        self.pairings[sid] = PairingSession(sid, ip, remote, name, mac, pending)
        self._failure.pop(ip, None)
        console.add("Pairing started - a code is shown on the television", "info", name or ip)
        return {"session_id": sid, "protocol": "androidtvremote2", "port": PAIR_PORT, "method": METHOD_TLS,
                "device_provides_pin": True,
                "device": {"name": name, "address": ip, "identifier": mac, "identity_kind": kind, "provider": ANDROID_TV}}

    def _abort(self, remote: Any, pending: Optional[Path]) -> None:
        with contextlib.suppress(Exception):
            remote.disconnect()
        self.store.discard(pending)

    async def finish_pairing(self, session_id: str, code: str) -> Dict[str, Any]:
        s = self.pairings.get(session_id)
        if s is None or s.expired():
            if s is not None:
                await self.cancel_pairing(session_id)
            raise PairingError("pairing session expired - start again")
        code = re.sub(r"\s+", "", code or "").upper()
        if not CODE_RE.match(code):
            raise InvalidRequestError("the pairing code is 6 characters (0-9, A-F) shown on the television")
        try:
            await asyncio.wait_for(s.remote.async_finish_pairing(code), 15)
        except InvalidAuth as exc:
            await self.cancel_pairing(session_id)
            raise PairingError("wrong pairing code") from exc
        except (ConnectionClosed, asyncio.TimeoutError, OSError) as exc:
            await self.cancel_pairing(session_id)
            raise PairingError("pairing was cancelled or the device stopped answering") from exc
        self.pairings.pop(session_id, None)
        who = s.name or s.ip
        console.add("PIN accepted", "info", who)
        with contextlib.suppress(Exception):
            s.remote.disconnect()
        kind = "MAC" if MAC_RE.match(s.identifier) else "CERT_FINGERPRINT"
        try:
            ref = self.store.commit(s.pending, s.identifier, ip=s.ip, name=s.name, kind=kind)
        except (OSError, PairingError) as exc:
            self.store.discard(s.pending)
            self._failure[s.ip] = "the pairing credential could not be saved"
            console.add(f"Pairing FAILED - the credential could not be saved ({technical(exc)})", "error", who)
            raise PairingError("the pairing credential could not be saved on this computer") from exc
        console.add("Client credential created", "ok", who)
        console.add("Credential persisted", "ok", who)
        console.add("Pairing session closed", "info", who)
        live = self.devices.get(s.identifier) or self.devices.get(s.ip)
        if live is not None:
            live._auth_lost = False
            live.credential_ref = ref
            await live.close()      # the next session is built from the NEW credential
        self._phase[s.ip] = VERIFYING
        # NOT "paired" yet: the caller associates the credential with the fleet device and then runs verify_pairing()
        return {"ip": s.ip, "identifier": s.identifier, "credential_ref": ref, "identity_kind": kind, "name": s.name,
                "protocol": PROTOCOL_NAME}

    async def verify_pairing(self, ip: str, identifier: Optional[str], ref: str, *, device_id: Optional[int] = None,
                             label: Optional[str] = None, name: Optional[str] = None) -> Dict[str, Any]:
        """Prove the saved credential works: close nothing of the pairing session (already closed), build the NORMAL managed
        device from the persisted credential, open an authenticated Remote v2 session on the control port and read what
        the device reports. Sends no key press. PAIRED is only recorded when this succeeds."""
        who = label or name or ip
        self._phase[ip] = VERIFYING
        managed = device_id is not None
        dev = self.device(ip, identifier, label, device_id, ref) if managed else AndroidTVDevice(self, ip, identifier, label, None, ref)
        console.add("Creating managed connection", "info", who)
        try:
            dev._auth_lost = False
            await dev.close()
            await asyncio.wait_for(dev.ensure_connected(force=True), self.connect_timeout + 3)
            if not dev.connected:
                raise AuthenticatedConnectionFailed("the session did not become available")
            info = dict(dev.info or {})
        except BaseException as exc:  # noqa: BLE001 - reported, never raised: the credential IS saved
            from app.services.errors import translate_error
            code, msg = translate_error(exc, "connect")
            self._phase.pop(ip, None)
            self._failure[ip] = msg
            self.store.note(ref, verified_at=None, verify_error=msg)
            console.add(f"Pairing NOT verified - {msg}", "error", who)
            if not managed:
                with contextlib.suppress(Exception):
                    await dev.close()
            if isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt)):
                raise
            return {"verified": False, "connected": False, "error_code": code, "message": msg, "detail": technical(exc), "info": {}}
        self.store.note(ref, verified_at=datetime.now(timezone.utc).isoformat(timespec="seconds"), verify_error=None)
        self._failure.pop(ip, None)
        self._phase.pop(ip, None)
        console.add("Authenticated connection established", "ok", who)
        console.add("Pairing verified", "ok", who)
        if not managed:
            with contextlib.suppress(Exception):
                await dev.close()
        console.add("READY", "ok", who)
        return {"verified": True, "connected": managed, "info": info, "message": "PAIRING COMPLETE"}

    async def cancel_pairing(self, session_id: str) -> None:
        s = self.pairings.pop(session_id, None)
        if s is not None:
            self._abort(s.remote, s.pending)


# --------------------------------------------------------------------------- #
# Network check (Diagnostics -> NETWORK CHECK for an Android TV / Google TV)
# --------------------------------------------------------------------------- #
ANDROID_LEVELS = [("reachable", "NETWORK REACHABLE"), ("identified", "DEVICE IDENTIFIED"),
                  ("paired", "DEVICE PAIRED"), ("controllable", "DEVICE CONTROLLABLE")]


def _check(key: str, label: str, status: str, word: str, detail: str = "") -> Dict[str, str]:
    return {"key": key, "label": label, "status": status, "word": word, "detail": detail}


async def network_check(provider: AndroidTVProvider, ip: str, *, device: Optional[AndroidTVDevice] = None,
                        connect_test: bool = False) -> Dict[str, Any]:
    """How far Android TV onboarding can get for `ip`, and why it stops. Same result shape as the Apple
    check so the page renders both the same way."""
    checks: List[Dict[str, str]] = []
    ping_ok, p_api, p_pair = await asyncio.gather(network.ping(ip), network.probe_tcp(ip, API_PORT, 1.5),
                                                  network.probe_tcp(ip, PAIR_PORT, 1.5))
    alive = bool(ping_ok) or p_api.host_alive or p_pair.host_alive
    parts = [{True: "ICMP echo reply", False: "no ICMP reply", None: "ICMP not tested"}[ping_ok],
             f"TCP {API_PORT} {p_api.state if p_api.state != 'closed' else 'refused'}",
             f"TCP {PAIR_PORT} {p_pair.state if p_pair.state != 'closed' else 'refused'}"]
    checks.append(_check("reachability", "IP REACHABILITY", "pass" if alive else "fail",
                         "PASS" if alive else "FAIL", "; ".join(parts)))
    cand: Optional[Dict[str, Any]] = None
    if not p_pair.open:
        checks.append(_check("identity", "ANDROID TV IDENTITY", "skip" if not alive else "fail",
                             "NOT TESTED" if not alive else "FAIL",
                             "" if not alive else f"Pairing port {PAIR_PORT} is not answering"))
    else:
        cand = await provider.identify(ip)
        if cand:
            checks.append(_check("identity", "ANDROID TV IDENTITY", "pass", "ANDROID / GOOGLE TV",
                                 f"{cand['name'] or 'device'} - id {cand['identifier']}"))
        else:
            checks.append(_check("identity", "ANDROID TV IDENTITY", "fail", "NOT RECOGNISED",
                                 f"Port {PAIR_PORT} is open but is not an Android TV Remote service"))
    identifier = cand["identifier"] if cand else (device.identifier if device else None)
    pst = provider.pairing_state(ip, identifier, device=device) if (identifier or device or cand) else None
    paired = bool(pst and pst["paired"]) if pst else None
    if paired:
        checks.append(_check("pairing", "PAIRING", "pass", "PAIRED", "A verified pairing credential is stored"))
    elif pst and pst["state"] not in ("UNPAIRED",):
        checks.append(_check("pairing", "PAIRING", "fail", pst["label"].upper(), pst["detail"]))
    elif cand:
        checks.append(_check("pairing", "PAIRING", "warn", "NOT PAIRED", "Press PAIR DEVICE and enter the code shown on the television"))
    else:
        checks.append(_check("pairing", "PAIRING", "unknown", "NOT CONFIGURED", ""))
    controllable: Optional[bool] = None
    if connect_test and paired and alive:
        dev = device or provider.device(ip, identifier)
        try:
            await dev.close()
            await dev.ensure_connected()
            controllable = True
            checks.append(_check("control", "CONTROL", "pass", "CONTROLLABLE",
                                 f"Connected - {dev.link.last_timing.get('connect', '?')} ms to open the session"))
        except Exception as exc:  # noqa: BLE001
            from app.services.errors import translate_error
            controllable = False
            checks.append(_check("control", "CONTROL", "fail", "FAIL", translate_error(exc, "connect")[1]))
    else:
        checks.append(_check("control", "CONTROL", "skip", "NOT TESTED", "Run CONNECT TEST to try" if paired else ""))
    identified = cand is not None
    state = ("unreachable" if not alive else "controllable" if controllable else "paired" if identified and paired
             else "identified" if identified else "reachable")
    order = [k for k, _ in ANDROID_LEVELS]
    reached = order.index(state) if state in order else -1
    labels = {"unreachable": "UNREACHABLE", **dict(ANDROID_LEVELS)}
    if not alive:
        cause = (f"This computer cannot reach {ip}.",
                 ["Check the address, that the device is on, and the route and firewall between the networks."])
    elif not p_pair.open and not p_api.open:
        cause = (f"{ip} is reachable but its Android TV Remote service is not (TCP {API_PORT}/{PAIR_PORT}).",
                 [f"Allow TCP {API_PORT} and {PAIR_PORT} from this computer to the device.",
                  "Check the device is a Google TV / Android TV with the remote service enabled (not an Apple TV)."])
    elif not identified:
        cause = (f"Port {PAIR_PORT} is open on {ip} but the device did not present an Android TV identity.",
                 ["Check this really is a Google TV / Android TV and not another device using the address."])
    elif controllable is False:
        cause = ("The device is paired but a control connection could not be opened.",
                 ["Check the device is awake (Google TV sleeps and may need a moment).",
                  "If the pairing was removed on the device, pair it again."])
    elif not paired:
        cause = ("Ready to pair.", ["Press PAIR DEVICE and enter the code shown on the television."])
    else:
        cause = ("No problems found.", [])
    return {
        "ip": ip, "provider": ANDROID_TV, "checks": checks, "state": state, "state_label": labels[state],
        "levels": [{"key": k, "label": lab, "reached": i <= reached} for i, (k, lab) in enumerate(ANDROID_LEVELS)],
        "likely_cause": cause[0], "suggestions": cause[1],
        "can_add_by_ip": bool(identified and (identifier or (cand or {}).get("identity_pending"))), "identifier": identifier, "identity": cand,
        "companion_candidates": [], "method": METHOD_TLS if identified else None,
    }
