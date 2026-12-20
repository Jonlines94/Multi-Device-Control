"""Network probing primitives - no pyatv in here.

Everything the onboarding engine needs to learn about an address WITHOUT mDNS:

* parse_targets()   single IP / range / CIDR / list  ->  address list (with limits)
* probe_tcp()       is a TCP port open / refused / filtered / unreachable
* ping()            ICMP echo through the operating system's own `ping`
* airplay_info()    HTTP GET /info on the AirPlay port (standard, unauthenticated
                    AirPlay identity request; returns model / name / device id)
* open_ports()      which ports of a candidate list accept connections

These are small, bounded and safe: they only ever open a TCP connection, send one
unauthenticated HTTP request, or run `ping`. No pairing frames are ever sent here.

Tests replace these module-level functions with fakes (callers look them up at
call time through the module), so scan/diagnostic logic is testable without hardware.
"""
from __future__ import annotations

import asyncio
import errno
import ipaddress
import math
import os
import plistlib
import re
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence

from app import config

AIRPLAY_PORT = 7000
# Ports that tvOS typically uses for Companion are dynamic; the range below is only used
# to *find which port answers*, never assumed (the advertised port is always preferred).
COMPANION_PORT_RANGE = range(49152, 49216)
COMPANION_PORT_WIDE = range(49152, 49664)   # 0.17.2: last-resort search while pairing
MAX_INFO_BYTES = 512 * 1024

UNREACHABLE_ERRNOS = {
    errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ENETDOWN, errno.EHOSTDOWN,
    10050, 10051, 10065,  # WSAENETDOWN, WSAENETUNREACH, WSAEHOSTUNREACH
}


class TargetError(ValueError):
    """The text entered for an IP / range / CIDR could not be understood."""


# --------------------------------------------------------------------------- #
# Target parsing
# --------------------------------------------------------------------------- #
@dataclass
class Targets:
    hosts: List[str]                 # unique addresses, input order
    description: str                 # e.g. "254 addresses (192.168.1.1 - 192.168.1.254)"
    has_ipv6: bool = False

    @property
    def count(self) -> int:
        return len(self.hosts)


def _usable_v4(ip: ipaddress.IPv4Address) -> bool:
    return not (ip.is_multicast or ip.is_unspecified or ip.is_loopback or ip.is_reserved
                or ip == ipaddress.IPv4Address("255.255.255.255"))


def parse_single(text: str) -> str:
    """One device address (IPv4 or IPv6). Raises TargetError."""
    text = (text or "").strip().strip("[]")
    if not text:
        raise TargetError("Enter an IP address.")
    if "/" in text or re.search(r"\d\s*-\s*\d", text):
        raise TargetError("That looks like a range. Use SCAN IP RANGE for ranges.")
    try:
        ip = ipaddress.ip_address(text.split("%", 1)[0])
    except ValueError:
        raise TargetError(f"'{text}' is not a valid IP address.") from None
    if isinstance(ip, ipaddress.IPv4Address):
        if not _usable_v4(ip):
            raise TargetError(f"{ip} cannot be an Apple TV address.")
    elif ip.is_multicast or ip.is_unspecified or ip.is_loopback:
        raise TargetError(f"{ip} cannot be an Apple TV address.")
    return str(ip)


def parse_targets(text: str, max_hosts: int = config.MAX_SCAN_HOSTS) -> Targets:
    """Parse '192.168.1.0/24', '10.0.0.5-10.0.0.60', '10.0.0.5-60', a single IP,
    or any comma/space/newline separated mixture. IPv6 is accepted for single
    addresses only."""
    if not text or not text.strip():
        raise TargetError("Enter an IP range, a CIDR such as 192.168.1.0/24, or an address.")
    norm = re.sub(r"\s*[-–—]\s*", "-", text.strip())
    tokens = [t for t in re.split(r"[,;\s]+", norm) if t]
    hosts: List[str] = []
    seen = set()
    has_v6 = False
    total = 0

    def add(ip_s: str) -> None:
        if ip_s not in seen:
            seen.add(ip_s)
            hosts.append(ip_s)

    for tok in tokens:
        if "/" in tok:
            try:
                net = ipaddress.ip_network(tok, strict=False)
            except ValueError:
                raise TargetError(f"'{tok}' is not a valid CIDR network.") from None
            if net.version != 4:
                raise TargetError("IPv6 networks cannot be range-scanned; enter single IPv6 addresses.")
            usable = net.num_addresses - 2 if net.prefixlen < 31 else net.num_addresses
            total += usable
            if total > max_hosts:
                raise TargetError(f"Too many addresses ({total:,}+). The limit is {max_hosts:,}; "
                                  "use a smaller range.")
            it = net.hosts() if net.prefixlen < 31 else iter(net)
            for ip in it:
                if _usable_v4(ip):
                    add(str(ip))
        elif "-" in tok:
            left, _, right = tok.partition("-")
            try:
                start = ipaddress.IPv4Address(left)
                if right.isdigit() and "." not in right:
                    last = int(right)
                    if not 0 <= last <= 255:
                        raise ValueError
                    end = ipaddress.IPv4Address((int(start) & 0xFFFFFF00) | last)
                else:
                    end = ipaddress.IPv4Address(right)
            except ValueError:
                raise TargetError(f"'{tok}' is not a valid IPv4 range "
                                  "(use 10.0.0.1-10.0.0.254 or 10.0.0.1-254).") from None
            if int(end) < int(start):
                raise TargetError(f"Range '{tok}' ends before it starts.")
            total += int(end) - int(start) + 1
            if total > max_hosts:
                raise TargetError(f"Too many addresses ({total:,}+). The limit is {max_hosts:,}; "
                                  "use a smaller range.")
            for n in range(int(start), int(end) + 1):
                ip = ipaddress.IPv4Address(n)
                if _usable_v4(ip):
                    add(str(ip))
        else:
            ip_s = parse_single(tok)
            if ":" in ip_s:
                has_v6 = True
            total += 1
            if total > max_hosts:
                raise TargetError(f"Too many addresses. The limit is {max_hosts:,}.")
            add(ip_s)

    if not hosts:
        raise TargetError("That range contains no usable addresses.")
    if len(hosts) == 1:
        desc = hosts[0]
    else:
        desc = f"{len(hosts):,} addresses ({hosts[0]} - {hosts[-1]})"
    return Targets(hosts=hosts, description=desc, has_ipv6=has_v6)


def estimate_scan_seconds(count: int, concurrency: int, timeout_ms: int) -> int:
    """Worst-case duration of stage 1 (every address silent)."""
    concurrency = max(1, concurrency)
    return int(math.ceil(count / concurrency) * (timeout_ms / 1000.0)) + 3


# --------------------------------------------------------------------------- #
# TCP / ICMP probes
# --------------------------------------------------------------------------- #
@dataclass
class TcpResult:
    ip: str
    port: int
    state: str   # open | closed (refused: host is up) | filtered (silence) | unreachable | error
    ms: int
    error: str = ""

    @property
    def open(self) -> bool:
        return self.state == "open"

    @property
    def host_alive(self) -> bool:
        """True when the address answered at all (a refusal is still an answer)."""
        return self.state in ("open", "closed")


async def probe_tcp(ip: str, port: int, timeout: float = 0.8) -> TcpResult:
    start = time.monotonic()

    def done(state: str, error: str = "") -> TcpResult:
        return TcpResult(ip, port, state, int((time.monotonic() - start) * 1000), error)

    writer = None
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(ip, port), timeout)
        return done("open")
    except asyncio.TimeoutError:
        return done("filtered", "no answer")
    except ConnectionRefusedError:
        return done("closed", "connection refused")
    except OSError as exc:
        if exc.errno in UNREACHABLE_ERRNOS:
            return done("unreachable", f"{exc.strerror or exc}")
        return done("error", f"{type(exc).__name__}: {exc}")
    finally:
        if writer is not None:
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), 1)
            except Exception:  # noqa: BLE001
                pass


async def probe_many(ip: str, ports: Iterable[int], timeout: float = 0.8,
                     concurrency: int = 32) -> Dict[int, TcpResult]:
    sem = asyncio.Semaphore(concurrency)

    async def one(p: int) -> TcpResult:
        async with sem:
            return await probe_tcp(ip, p, timeout)

    ports = list(ports)
    results = await asyncio.gather(*(one(p) for p in ports))
    return {r.port: r for r in results}


async def open_ports(ip: str, ports: Iterable[int], timeout: float = 0.6,
                     concurrency: int = 32) -> List[int]:
    res = await probe_many(ip, ports, timeout, concurrency)
    return sorted(p for p, r in res.items() if r.open)


def _ping_blocking(ip: str, timeout: float) -> Optional[bool]:
    v6 = ":" in ip
    if os.name == "nt":
        cmd = ["ping", "-6" if v6 else "-4", "-n", "1", "-w", str(int(timeout * 1000)), ip]
        flags = 0x08000000  # CREATE_NO_WINDOW
    else:
        cmd = ["ping", "-6" if v6 else "-4", "-c", "1", "-W", str(max(1, int(math.ceil(timeout)))), ip]
        flags = 0
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 3,
                              creationflags=flags)
    except (FileNotFoundError, PermissionError):
        return None  # no usable ping on this machine
    except subprocess.TimeoutExpired:
        return False
    if proc.returncode != 0:
        return False
    if os.name == "nt":  # Windows returns 0 for "Destination host unreachable" replies too
        return "ttl=" in proc.stdout.lower()
    return True


_PING_POOL = None


def _ping_pool():
    """A dedicated pool: a scan pings hundreds of addresses and must not queue behind (or starve) the
    default executor that the rest of the application shares."""
    global _PING_POOL
    if _PING_POOL is None:
        from concurrent.futures import ThreadPoolExecutor
        _PING_POOL = ThreadPoolExecutor(max_workers=32, thread_name_prefix="ping")
    return _PING_POOL


async def ping(ip: str, timeout: float = 1.5) -> Optional[bool]:
    """ICMP echo via the OS `ping` (run in a thread; asyncio subprocesses are not
    available on every Windows event loop). True / False / None (ping unavailable).
    DIAGNOSTIC ONLY (0.10.1): nothing in discovery depends on ping succeeding."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_ping_pool(), _ping_blocking, ip, timeout)


# --------------------------------------------------------------------------- #
# AirPlay identity (HTTP GET /info on port 7000)
# --------------------------------------------------------------------------- #
@dataclass
class AirPlayInfo:
    ip: str
    port: int = AIRPLAY_PORT
    ok: bool = False
    reason: str = ""                 # why not ok: refused / timeout / http 4xx / not a plist ...
    name: Optional[str] = None
    model: Optional[str] = None      # raw model string, e.g. "AppleTV14,1"
    device_id: Optional[str] = None  # MAC style id; pyatv's AirPlay identifier
    build: Optional[str] = None
    server: Optional[str] = None
    keys: List[str] = field(default_factory=list)   # names of keys seen (never values)

    @property
    def kind(self) -> str:
        if not self.ok:
            return "unknown"
        if self.model and self.model.startswith("AppleTV"):
            return "apple_tv"
        if self.model:
            return "other_airplay"
        return "airplay_unknown"

    @property
    def is_apple_tv(self) -> bool:
        return self.kind == "apple_tv"

    def to_dict(self) -> Dict[str, Any]:
        return {"ip": self.ip, "port": self.port, "ok": self.ok, "reason": self.reason,
                "name": self.name, "model": self.model, "device_id": self.device_id,
                "build": self.build, "server": self.server, "kind": self.kind}


def _first(d: Dict[str, Any], *keys: str) -> Optional[str]:
    for k in keys:
        v = d.get(k)
        if isinstance(v, (str, int)) and str(v).strip():
            return str(v).strip()
    return None


_MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}([:-][0-9A-Fa-f]{2}){5}$")


def parse_airplay_info(ip: str, port: int, body: bytes, server: Optional[str] = None) -> AirPlayInfo:
    """Interpret the /info plist. Tolerant: every key is optional."""
    info = AirPlayInfo(ip=ip, port=port, server=server)
    try:
        data = plistlib.loads(body)
    except Exception:  # noqa: BLE001 - plistlib raises several unrelated types
        info.reason = "response was not a property list"
        return info
    if not isinstance(data, dict):
        info.reason = "unexpected /info format"
        return info
    info.ok = True
    info.keys = sorted(str(k) for k in data.keys())
    info.name = _first(data, "name", "deviceName")
    info.model = _first(data, "model")
    dev = _first(data, "deviceID", "deviceid", "macAddress")
    if dev and _MAC_RE.match(dev):
        dev = dev.upper().replace("-", ":")
    info.device_id = dev
    info.build = _first(data, "osBuildVersion", "buildVersion")
    return info


async def airplay_info(ip: str, port: int = AIRPLAY_PORT, timeout: float = 3.0) -> AirPlayInfo:
    """Ask the AirPlay service on `port` who it is. Never raises."""
    import aiohttp  # dependency of pyatv; imported lazily so tests can run without it

    host = f"[{ip}]" if ":" in ip else ip
    url = f"http://{host}:{port}/info"
    info = AirPlayInfo(ip=ip, port=port)
    try:
        client_timeout = aiohttp.ClientTimeout(total=timeout, connect=timeout)
        async with aiohttp.ClientSession(timeout=client_timeout) as session:
            async with session.get(url, headers={"User-Agent": "AirPlay/320.20",
                                                 "Connection": "close"}) as resp:
                server = resp.headers.get("Server")
                if resp.status != 200:
                    info.server = server
                    info.reason = f"HTTP {resp.status}"
                    return info
                body = await resp.content.read(MAX_INFO_BYTES)
        return parse_airplay_info(ip, port, body, server)
    except asyncio.TimeoutError:
        info.reason = "timed out"
    except aiohttp.ClientConnectorError as exc:
        info.reason = "connection refused" if isinstance(exc.os_error, ConnectionRefusedError) \
            else f"could not connect ({type(exc.os_error).__name__})"
    except (aiohttp.ClientError, OSError, ValueError) as exc:
        info.reason = f"{type(exc).__name__}"
    return info


# --------------------------------------------------------------------------- #
# Helpers for the UI
# --------------------------------------------------------------------------- #
def local_address_hint() -> Optional[str]:
    """This computer's primary IPv4 address (no packet is sent: UDP connect only)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # TEST-NET-1: never routed, only selects the interface
            ip = s.getsockname()[0]
        return ip if ip and not ip.startswith("127.") else None
    except OSError:
        return None


def suggest_cidr(ip: Optional[str]) -> Optional[str]:
    """A starting-point /24 around an address. A suggestion only - never assumed."""
    if not ip:
        return None
    try:
        return str(ipaddress.ip_network(f"{ip}/24", strict=False))
    except ValueError:
        return None


def chunked(seq: Sequence[Any], size: int) -> Iterable[Sequence[Any]]:
    for i in range(0, len(seq), size):
        yield seq[i:i + size]


# --------------------------------------------------------------------------- #
# This computer's own networks (first-run detection) - 0.5.0
# --------------------------------------------------------------------------- #
# Networks bigger than this are not added automatically (a /16 is 65k addresses to sweep);
# the person adds the specific ranges where Apple TVs live instead.
MAX_AUTO_HOSTS = 1024

_VIRTUAL_NAMES = ("vethernet", "hyper-v", "vmware", "vmnet", "virtualbox", "vbox", "docker", "veth",
                  "br-", "virbr", "wsl", "loopback", "bluetooth", "isatap", "teredo", "npcap",
                  "podman", "lxc", "kube", "flannel", "cni")
_VPN_NAMES = ("tailscale", "zerotier", "wireguard", "openvpn", "nordlynx", "vpn", "anyconnect",
              "fortissl", "globalprotect", "pangp", "proton", "mullvad", "cloudflare warp")
_VPN_WORDS = re.compile(r"\b(tun\d*|tap\d*|wg\d*|ppp\d*|utun\d*|ipsec\d*)\b", re.I)
_CGNAT = ipaddress.ip_network("100.64.0.0/10")


def classify_interface(name: str, ip: str, prefix: int) -> Dict[str, Any]:
    """Is this adapter address a real LAN worth searching for Apple TVs?

    Returns kind (lan | vpn | virtual | loopback | link-local | invalid), `suitable` (include it
    as a discovery network at all), `auto` (add it automatically) and a plain-language reason."""
    low = (name or "").lower()
    try:
        addr = ipaddress.IPv4Address(ip)
    except ValueError:
        return {"kind": "invalid", "suitable": False, "auto": False, "reason": "not an IPv4 address"}

    def out(kind: str, suitable: bool, reason: str, auto: Optional[bool] = None) -> Dict[str, Any]:
        return {"kind": kind, "suitable": suitable, "auto": suitable if auto is None else auto, "reason": reason}

    if addr.is_loopback:
        return out("loopback", False, "loopback (this computer only)")
    if addr.is_link_local:
        return out("link-local", False, "no address assigned (adapter disconnected or waiting for DHCP)")
    if addr.is_unspecified or addr.is_multicast:
        return out("invalid", False, "not a usable address")
    if prefix >= 30:
        return out("lan", False, f"/{prefix} is a tiny point-to-point link, not a network to search")
    if any(k in low for k in _VIRTUAL_NAMES):
        return out("virtual", False, "virtual adapter (VM, container or WSL) - not where Apple TVs are")
    if any(k in low for k in _VPN_NAMES) or _VPN_WORDS.search(low) or addr in _CGNAT:
        return out("vpn", False, "VPN adapter - not searched automatically (add its ranges by hand if needed)")
    hosts = 2 ** (32 - prefix) - 2
    if hosts > MAX_AUTO_HOSTS:
        return out("lan", True, f"/{prefix} is large ({hosts:,} addresses): not added automatically - "
                                "add the specific ranges where Apple TVs live", auto=False)
    return out("lan", True, "this computer's own network")


def local_interfaces() -> List[Dict[str, Any]]:
    """Every IPv4 address on this computer with its REAL prefix length (never assumed /24).
    Uses `ifaddr` (already installed by zeroconf/pyatv); works on Windows, macOS and Linux."""
    try:
        import ifaddr
    except ImportError:  # pragma: no cover - ifaddr ships with pyatv's dependencies
        return []
    found: List[Dict[str, Any]] = []
    try:
        adapters = ifaddr.get_adapters()
    except Exception:  # noqa: BLE001 - enumeration must never break startup
        return []
    for ad in adapters:
        for ip in ad.ips:
            if not ip.is_IPv4:
                continue
            addr, prefix = str(ip.ip), int(ip.network_prefix)
            name = ad.nice_name or ad.name
            net = ipaddress.ip_network(f"{addr}/{prefix}", strict=False)
            found.append({"name": name, "ip": addr, "prefix": prefix, "cidr": str(net),
                          **classify_interface(f"{name} {ad.name}", addr, prefix)})
    return found


def ip_in(cidr: str, ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip) in ipaddress.ip_network(cidr, strict=False)
    except ValueError:
        return False


# ---- is local mDNS able to work here? ------------------------------------------------ #
def mdns_socket_check() -> Dict[str, Any]:
    """Can this computer receive multicast DNS at all? (bind UDP 5353 + join the mDNS group)
    A failure here points at the OS / firewall / another program, not at the Apple TVs."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.settimeout(1.0)
        try:
            sock.bind(("", 5353))
        except OSError as exc:
            return {"available": False, "reason": f"cannot listen on UDP 5353 ({exc.strerror or exc})"}
        joined = 0
        for itf in local_interfaces():
            if not itf["suitable"]:
                continue
            try:
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                                socket.inet_aton("224.0.0.251") + socket.inet_aton(itf["ip"]))
                joined += 1
            except OSError:
                continue
        if joined == 0:
            return {"available": False, "reason": "no network adapter accepted the multicast group"}
        return {"available": True, "reason": f"listening on UDP 5353 via {joined} adapter(s)"}
    except OSError as exc:
        return {"available": False, "reason": str(exc)}
    finally:
        sock.close()


# ---- Windows Defender Firewall (report only - this program never changes firewall rules) ---- #
def parse_firewall_rules(text: str) -> List[Dict[str, str]]:
    """Parse `netsh advfirewall firewall show rule name=all dir=in verbose` into rule dicts.
    Each rule starts at a 'Rule Name:' line; a dashed line follows it and is ignored."""
    rules: List[Dict[str, str]] = []
    cur: Dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or set(line) <= {"-"} or ":" not in line:
            continue
        k, v = line.split(":", 1)
        k = k.strip().lower()
        if k == "rule name":
            if cur:
                rules.append(cur)
            cur = {}
        cur[k] = v.strip()
    if cur:
        rules.append(cur)
    return [r for r in rules if "rule name" in r]


def assess_firewall(profiles_text: str, rules_text: str, program: str) -> Dict[str, Any]:
    """Decide, from netsh output, whether Windows Firewall is LIKELY blocking local discovery."""
    state_on = [p.strip() for p in re.findall(r"^(.*Profile Settings)", profiles_text, re.M)]
    enabled = bool(re.search(r"State\s+ON", profiles_text, re.I))
    prog = (program or "").lower()
    exe = os.path.basename(prog)
    mine = []
    for r in parse_firewall_rules(rules_text):
        rp = r.get("program", "").lower()
        if r.get("enabled", "").lower() != "yes" or r.get("direction", "").lower() != "in":
            continue
        if rp and (rp == prog or os.path.basename(rp) == exe):
            mine.append(r)
    blocks = [r for r in mine if r.get("action", "").lower() == "block"]
    allows = [r for r in mine if r.get("action", "").lower() == "allow"
              and r.get("protocol", "").lower() in ("udp", "any")]
    rule = (f'netsh advfirewall firewall add rule name="Apple TV Fleet Controller (mDNS)" dir=in '
            f'action=allow protocol=UDP localport=5353 program="{program}" profile=private')
    base = {"applicable": True, "firewall_enabled": enabled, "program": program, "suggested_rule": rule,
            "profiles": state_on}
    if not enabled:
        return {**base, "status": "ok", "summary": "Windows Firewall is off for the active profiles."}
    if blocks:
        return {**base, "status": "likely_blocking", "rule_found": False,
                "summary": ("Windows Firewall has a BLOCK rule for this program. This usually happens when "
                            "'Cancel' was pressed on the first-run 'Allow access' prompt. Local (Bonjour/mDNS) "
                            "discovery will find nothing until it is allowed on the Private profile.")}
    if allows:
        return {**base, "status": "ok", "rule_found": True,
                "summary": "Windows Firewall has an allow rule for this program."}
    return {**base, "status": "unknown", "rule_found": False,
            "summary": ("Windows Firewall is on and has no explicit rule for this program. Windows normally asks "
                        "once ('Allow access'); if that was dismissed, replies to local discovery may be dropped. "
                        "Routed-network scanning and add-by-IP are not affected (they only make outbound connections).")}


async def firewall_report() -> Dict[str, Any]:
    """Report-only: is Windows Defender Firewall likely blocking local discovery?
    Never changes a rule, never turns the firewall off, never opens it wide."""
    if sys.platform != "win32":
        return {"applicable": False, "status": "not_applicable",
                "summary": "Windows Firewall check applies to Windows only."}

    def run(args: List[str]) -> str:
        try:
            p = subprocess.run(args, capture_output=True, text=True, timeout=20, check=False,
                               creationflags=0x08000000)      # CREATE_NO_WINDOW (Windows only code path)
            return p.stdout or ""
        except (OSError, subprocess.SubprocessError):
            return ""

    profiles, rules = await asyncio.gather(
        asyncio.to_thread(run, ["netsh", "advfirewall", "show", "allprofiles", "state"]),
        asyncio.to_thread(run, ["netsh", "advfirewall", "firewall", "show", "rule", "name=all", "dir=in", "verbose"]))
    if not profiles and not rules:
        return {"applicable": True, "status": "unknown", "summary": "The firewall state could not be read (needs no admin rights normally; try again)."}
    return assess_firewall(profiles, rules, sys.executable)
