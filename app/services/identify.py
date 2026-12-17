"""The ONE device-identification engine (0.10.1).

Discovery is four separate operations. A device must not disappear because one of them failed:

    1. NETWORK SCANNING     enumerate the usable addresses of the configured network(s)
    2. CANDIDATE DETECTION  fast TCP probes of every address (ICMP is NEVER a prerequisite)
    3. DEVICE IDENTIFICATION provider/protocol evidence for the candidates only
    4. FLEET MATCHING       is it already managed? did a managed device move? is the stable id a duplicate?

`IdentifyEngine.identify_device(ip)` is the single implementation. It is used by the network scanner
(`scan()`), ADD BY IP / the add-device API, TEST IP, the several-IP comparison, and the known-device
refresh of FIND DEVICES. There is no second detector.

Evidence rules (an open port alone NEVER classifies a device):
    APPLE TV   AirPlay /info answers with an AppleTV model, or pyatv's targeted (unicast) scan returns an
               Apple TV configuration with AirPlay / Companion / MRP service data.
    GOOGLE TV  the Android TV Remote v2 TLS identity handshake on the pairing port returns a device identity.
    otherwise  UNKNOWN HOST (something answered, nothing identified) or NO RESPONSE (nothing answered).

Every address gets a HostRecord saying what was tried and, when it is not in the normal results, WHY
(`reason_not_shown`). Nothing here writes to the fleet database and nothing is ever added automatically.

Tests replace `network.probe_tcp / ping / airplay_info` and `pyatv.scan`; this module looks them up at call
time through the `network` module so those fakes apply.
"""
from __future__ import annotations

import asyncio
import collections
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Deque, Dict, Iterable, List, Optional, Sequence, Tuple

from app.providers.base import ANDROID_TV, APPLE_TV
from app.providers.android import CONFIDENCE_LABELS
from app.services import network
from app.services.apple_tv import AppleTVManager, describe_config
from app.services.errors import technical
from app.services.onboarding import _bare_candidate, _provisional, candidate_from_desc

log = logging.getLogger("atvfc.identify")

# --------------------------------------------------------------------------- #
# Vocabulary
# --------------------------------------------------------------------------- #
APPLE, GOOGLE, UNKNOWN, NO_RESPONSE, NOT_CHECKED = "APPLE_TV", "GOOGLE_TV", "UNKNOWN_HOST", "NO_RESPONSE", "NOT_CHECKED"
CLASS_LABELS = {APPLE: "APPLE TV", GOOGLE: "GOOGLE TV", UNKNOWN: "UNKNOWN HOST", NO_RESPONSE: "NO RESPONSE",
                NOT_CHECKED: "NOT CHECKED"}

ALREADY_MANAGED = "ALREADY_MANAGED"
NO_SUPPORTED_PROTOCOL = "NO_SUPPORTED_PROTOCOL"
ALL_PROBES_TIMEOUT = "ALL_PROBES_TIMEOUT"
PROVIDER_IDENTIFICATION_FAILED = "PROVIDER_IDENTIFICATION_FAILED"
SCAN_CANCELLED = "SCAN_CANCELLED"
INVALID_ADDRESS = "INVALID_ADDRESS"
DUPLICATE_STABLE_ID = "DUPLICATE_STABLE_ID"
FILTERED_BY_USER = "FILTERED_BY_USER"
HOST_UNREACHABLE = "HOST_UNREACHABLE"
REASON_TEXT = {
    ALREADY_MANAGED: "Already in the fleet (hidden by default; use Show managed).",
    NO_SUPPORTED_PROTOCOL: "Answered, but no supported streaming-device service was found.",
    ALL_PROBES_TIMEOUT: "Every probe timed out - nothing answered from this computer.",
    PROVIDER_IDENTIFICATION_FAILED: "A service port is open but the device could not be identified as a supported device.",
    SCAN_CANCELLED: "The scan was cancelled before this address was finished.",
    INVALID_ADDRESS: "Not a usable device address.",
    DUPLICATE_STABLE_ID: "Another address in this scan already reported the same device identifier.",
    FILTERED_BY_USER: "Excluded from the scan by the operator.",
    HOST_UNREACHABLE: "The network reported the address as unreachable.",
}

#: ports probed on every address. Apple: AirPlay + the first two dynamic ports (Companion / MRP usually live
#: here); Android TV Remote v2: control + pairing. A port is only EVIDENCE OF A CANDIDATE, never an identity.
APPLE_PORTS = (7000, 49152, 49153)
ANDROID_PORTS = (6466, 6467)
PROBE_PORTS = APPLE_PORTS + ANDROID_PORTS
STRONG_PORTS = {7000, 6466, 6467}           # service ports; the dynamic ones are shared with many other systems
PORT_LABELS = {7000: "AirPlay", 49152: "Dynamic (Companion / MRP)", 49153: "Dynamic (Companion / MRP)",
               6466: "Android TV Remote", 6467: "Android TV pairing"}

MIN_PROBE_TIMEOUT = 1.0           # seconds; shorter values lose SYNs on busy routed paths
MAX_WORKERS = 64
MIN_WORKERS = 4
MAX_RECORDS = 4096                # full per-address records kept for at most this many addresses
NON_TV_MODELS = {"HomePod", "HomePodMini", "HomePodGen2", "AirPortExpress", "AirPortExpressGen2", "Music"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _short(text: Any, n: int = 220) -> str:
    return " ".join(str(text).split())[:n]


# --------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------- #
@dataclass
class ScanSettings:
    """Timeouts and concurrency, staged: a fast candidate probe, then a longer provider-identification timeout."""
    workers: int = 32                    # concurrent IP workers
    socket_cap: int = 64                 # simultaneous connection attempts (the `scan_concurrency` setting)
    probe_timeout: float = 1.0           # per-port fast probe
    retry_timeout: float = 2.0           # one second chance for addresses that were completely silent
    retry_silent: bool = True
    identify_timeout: float = 4.0        # AirPlay /info, Android TLS identity
    identify_retry_timeout: float = 8.0  # the single bounded retry after an identification TIMEOUT
    pyatv_timeout: float = 4.0
    pyatv_retry_timeout: float = 8.0
    pyatv_batch: int = 16
    pyatv_concurrency: int = 4
    identify_concurrency: int = 24
    describe_concurrency: int = 4
    ping: bool = True                    # diagnostic only: never gates anything
    unicast_sweep: bool = False          # also ask silent addresses over unicast Bonjour (slower; engineering)

    @classmethod
    def from_settings(cls, s: Optional[Dict[str, Any]] = None, **over: Any) -> "ScanSettings":
        s = s or {}
        try:
            cap = int(s.get("scan_concurrency", 128))
        except (TypeError, ValueError):
            cap = 128
        try:
            ms = int(s.get("scan_timeout_ms", 1000))
        except (TypeError, ValueError):
            ms = 1000
        cap = max(8, min(cap, 256))
        probe = max(ms / 1000.0, MIN_PROBE_TIMEOUT)
        out = cls(socket_cap=cap, workers=max(MIN_WORKERS, min(MAX_WORKERS, cap // 2)),
                  probe_timeout=probe, retry_timeout=max(probe * 2, 2.0))
        for k, v in over.items():
            if v is not None and hasattr(out, k):
                setattr(out, k, v)
        return out

    def to_dict(self) -> Dict[str, Any]:
        return dict(self.__dict__)


# --------------------------------------------------------------------------- #
# Per-address record
# --------------------------------------------------------------------------- #
@dataclass
class HostRecord:
    ip: str
    networks: List[str] = field(default_factory=list)       # configured network ids/cidrs this address belongs to
    scan_started: str = ""
    ping_result: str = "NOT_RUN"                            # PASS | FAIL | UNAVAILABLE | NOT_RUN
    ports_tested: List[int] = field(default_factory=list)
    port_states: Dict[int, str] = field(default_factory=dict)   # OPEN | CLOSED | TIMEOUT | UNREACHABLE | ERROR
    port_ms: Dict[int, int] = field(default_factory=dict)
    probes: Dict[str, Dict[str, Any]] = field(default_factory=dict)   # provider probes: {outcome, detail}
    duration_ms: int = 0
    final_classification: str = "PENDING"
    reason_not_shown: Optional[str] = None
    reason_detail: str = ""
    retried: bool = False                                   # the silent-address retry ran
    provider_retried: bool = False                          # an identification timeout was retried once
    why: List[str] = field(default_factory=list)            # plain-language explanation
    timeline: List[Dict[str, Any]] = field(default_factory=list)
    # identification results (internal / report)
    provider: Optional[str] = None
    cand: Optional[Dict[str, Any]] = None
    cand_android: Optional[Dict[str, Any]] = None
    desc: Optional[Dict[str, Any]] = None                   # full Apple description (what ADD needs)
    apple: Dict[str, Any] = field(default_factory=dict)
    android: Dict[str, Any] = field(default_factory=dict)
    fleet: Dict[str, Any] = field(default_factory=dict)
    duplicate_of: Optional[str] = None
    extra_ports: List[int] = field(default_factory=list)    # known-device refresh: saved service ports
    _t0: float = field(default=0.0, repr=False)
    _trace: bool = field(default=False, repr=False)

    # ---- helpers -------------------------------------------------------------------
    @property
    def open_ports(self) -> List[int]:
        return sorted(p for p, s in self.port_states.items() if s == "OPEN")

    @property
    def silent(self) -> bool:
        """Nothing answered at all (a refusal still counts as an answer: the host is up)."""
        return bool(self.port_states) and all(s in ("TIMEOUT", "ERROR", "UNREACHABLE") for s in self.port_states.values())

    @property
    def answered(self) -> bool:
        return any(s in ("OPEN", "CLOSED") for s in self.port_states.values()) or self.ping_result == "PASS"

    @property
    def is_candidate(self) -> bool:
        return any(p in PROBE_PORTS for p in self.open_ports)

    @property
    def candidate_strength(self) -> str:
        o = set(self.open_ports) & set(PROBE_PORTS)
        if not o:
            return "none"
        return "strong" if o & STRONG_PORTS else "weak"

    def note(self, stage: str, text: str) -> None:
        if self._trace:
            self.timeline.append({"ms": int((time.monotonic() - self._t0) * 1000), "stage": stage, "text": text})

    def probe(self, name: str, outcome: str, detail: str = "") -> None:
        self.probes[name] = {"outcome": outcome, "detail": _short(detail)}
        self.note(name, f"{outcome}{': ' + _short(detail) if detail else ''}")

    def to_dict(self, with_timeline: bool = False) -> Dict[str, Any]:
        d = {
            "ip": self.ip, "networks": list(self.networks), "scan_started": self.scan_started,
            "ping_result": self.ping_result, "ports_tested": list(self.ports_tested),
            "open_ports": self.open_ports, "port_states": {str(p): s for p, s in sorted(self.port_states.items())},
            "provider_probe_attempted": sorted(self.probes), "provider_probe_result": dict(self.probes),
            "duration_ms": self.duration_ms, "final_classification": self.final_classification,
            "classification_label": CLASS_LABELS.get(self.final_classification, self.final_classification),
            "reason_not_shown": self.reason_not_shown, "reason_detail": self.reason_detail,
            "retried": self.retried, "provider_retried": self.provider_retried,
            "candidate": self.is_candidate, "candidate_strength": self.candidate_strength,
            "why": list(self.why), "duplicate_of": self.duplicate_of,
            "identifier": (self.cand or {}).get("identifier"), "name": (self.cand or {}).get("name"),
            "model": (self.cand or {}).get("model"),
            "managed": bool(self.fleet.get("managed")), "matched_device": self.fleet.get("name"),
            "match_method": self.fleet.get("method", "NONE"),
        }
        if with_timeline:
            d["timeline"] = list(self.timeline)
        return d


def _port_word(state: str) -> str:
    return {"open": "OPEN", "closed": "CLOSED", "filtered": "TIMEOUT", "unreachable": "UNREACHABLE"}.get(state, "ERROR")


# --------------------------------------------------------------------------- #
# Scan diagnostics (what Discovery -> Diagnostics shows)
# --------------------------------------------------------------------------- #
@dataclass
class ScanDiag:
    units: List[Dict[str, Any]]                       # [{id, name, cidr, total}]
    settings: Dict[str, Any]
    records: Dict[str, HostRecord] = field(default_factory=dict)
    started: float = field(default_factory=time.monotonic)
    started_at: str = field(default_factory=_now)
    finished: Optional[float] = None
    state: str = "running"
    phase: str = "Starting"
    total: int = 0
    checked: int = 0
    silent_total: int = 0
    silent_done: int = 0
    dropped_silent: int = 0                           # NO_RESPONSE records not kept for very large scans
    cancelled: bool = False

    # ---- counters --------------------------------------------------------------------
    def _count(self, pred: Callable[[HostRecord], bool], unit: Optional[str] = None) -> int:
        return sum(1 for r in self.records.values() if (unit is None or unit in r.networks) and pred(r))

    def live(self) -> Dict[str, Any]:
        recs = list(self.records.values())
        done = [r for r in recs if r.final_classification not in ("PENDING", NOT_CHECKED)]
        return {
            "phase": self.phase, "state": self.state,
            "network": ", ".join(u["cidr"] for u in self.units if u.get("cidr")),
            "checked": self.checked, "total": self.total,
            "apple": sum(1 for r in done if r.final_classification == APPLE and r.reason_not_shown != DUPLICATE_STABLE_ID),
            "google": sum(1 for r in done if r.final_classification == GOOGLE and r.reason_not_shown != DUPLICATE_STABLE_ID),
            "unknown": sum(1 for r in done if r.final_classification == UNKNOWN and r.is_candidate),
            "managed": sum(1 for r in done if r.reason_not_shown == ALREADY_MANAGED),
            "silent_total": self.silent_total, "silent_done": self.silent_done,
        }

    def summary(self, unit: Optional[str] = None) -> Dict[str, Any]:
        """The SCAN COMPLETE block (per network when `unit` is given)."""
        def n(pred):
            return self._count(pred, unit)
        u = next((x for x in self.units if x["id"] == unit), None) if unit else None
        checked = n(lambda r: r.final_classification not in ("PENDING", NOT_CHECKED)) + (self.dropped_silent if unit is None else 0)
        total = u["total"] if u else self.total
        end = self.finished or time.monotonic()
        return {
            "network": u["cidr"] if u else ", ".join(x["cidr"] for x in self.units if x.get("cidr")),
            "network_name": u["name"] if u else None,
            "addresses_total": total, "addresses_checked": min(checked, total) if total else checked,
            "responding_candidate_hosts": n(lambda r: r.answered or r.is_candidate),
            "apple_tvs": n(lambda r: r.final_classification == APPLE and r.reason_not_shown != DUPLICATE_STABLE_ID),
            "google_tvs": n(lambda r: r.final_classification == GOOGLE and r.reason_not_shown != DUPLICATE_STABLE_ID),
            "already_managed": n(lambda r: r.reason_not_shown == ALREADY_MANAGED),
            "unknown_candidates": n(lambda r: r.final_classification == UNKNOWN and r.is_candidate),
            "timeouts": n(lambda r: r.reason_not_shown == ALL_PROBES_TIMEOUT) + (self.dropped_silent if unit is None else 0),
            "provider_timeouts": n(lambda r: any(p.get("outcome") == "TIMEOUT" for p in r.probes.values())),
            "duplicates": n(lambda r: r.reason_not_shown == DUPLICATE_STABLE_ID),
            "retried_addresses": n(lambda r: r.retried),
            "not_checked": n(lambda r: r.final_classification == NOT_CHECKED),
            "duration_seconds": round(end - self.started, 1),
            "state": self.state, "cancelled": self.cancelled,
        }

    def unit_summaries(self) -> List[Dict[str, Any]]:
        return [self.summary(u["id"]) for u in self.units]

    def rows(self, view: str = "all", limit: int = 500, offset: int = 0, q: str = "") -> Tuple[List[Dict[str, Any]], int]:
        """Per-address records. view: all | responding | unknown | not_shown | apple | google | managed | silent"""
        def keep(r: HostRecord) -> bool:
            if view == "unknown":
                return r.final_classification == UNKNOWN and r.is_candidate
            if view == "responding":
                return r.answered or r.is_candidate
            if view == "not_shown":
                return bool(r.reason_not_shown)
            if view == "apple":
                return r.final_classification == APPLE
            if view == "google":
                return r.final_classification == GOOGLE
            if view == "managed":
                return r.reason_not_shown == ALREADY_MANAGED
            if view == "silent":
                return r.final_classification == NO_RESPONSE
            return True
        key = lambda r: tuple(int(x) for x in r.ip.split(".")) if ":" not in r.ip else (999,)  # noqa: E731
        sel = [r for r in sorted(self.records.values(), key=key) if keep(r) and (not q or q in r.ip)]
        return [r.to_dict() for r in sel[offset:offset + limit]], len(sel)

    def to_dict(self, view: str = "all", limit: int = 500, offset: int = 0, q: str = "") -> Dict[str, Any]:
        rows, total = self.rows(view, limit, offset, q)
        return {"state": self.state, "started_at": self.started_at, "settings": self.settings,
                "summary": self.summary(), "networks": self.unit_summaries(), "live": self.live(),
                "rows": rows, "rows_total": total, "view": view,
                "truncated": self.dropped_silent > 0,
                "note": (f"{self.dropped_silent:,} silent addresses are counted but not listed (large scan)."
                         if self.dropped_silent else "")}


# --------------------------------------------------------------------------- #
# Batched targeted (unicast) pyatv scans
# --------------------------------------------------------------------------- #
class _PyatvBatcher:
    """Many hosts, few pyatv scans: lookups arriving within a short window are answered by one targeted scan."""

    def __init__(self, manager: AppleTVManager, size: int, concurrency: int, window: float = 0.2) -> None:
        self.manager, self.size, self.window = manager, max(1, size), window
        self._sem = asyncio.Semaphore(max(1, concurrency))
        self._pending: List[Tuple[str, "asyncio.Future[Any]", float]] = []
        self._timer: Optional[asyncio.TimerHandle] = None
        self._tasks: set = set()

    async def lookup(self, ip: str, timeout: float) -> Tuple[Optional[Any], str, str]:
        """(config | None, outcome PASS|FAIL|TIMEOUT, detail)"""
        loop = asyncio.get_running_loop()
        fut: "asyncio.Future[Any]" = loop.create_future()
        self._pending.append((ip, fut, timeout))
        if len(self._pending) >= self.size:
            self._flush()
        elif self._timer is None:
            self._timer = loop.call_later(self.window, self._flush)
        return await fut

    def _flush(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if not self._pending:
            return
        batch, self._pending = self._pending[:self.size], self._pending[self.size:]
        t = asyncio.ensure_future(self._run(batch))
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)
        if self._pending:
            asyncio.get_running_loop().call_soon(self._flush)

    async def _run(self, batch: List[Tuple[str, "asyncio.Future[Any]", float]]) -> None:
        ips = [b[0] for b in batch]
        timeout = max(b[2] for b in batch)
        res: Dict[str, Tuple[Optional[Any], str, str]] = {}
        try:
            async with self._sem:
                confs = await asyncio.wait_for(self.manager.scan_hosts(ips, timeout=timeout), timeout + 6)
            for ip in ips:
                conf = confs.get(ip)
                res[ip] = (conf, "PASS", "") if conf is not None else \
                    (None, "FAIL", f"no Bonjour/mDNS answer to a direct (unicast) query within {timeout:.0f} s")
        except asyncio.TimeoutError:
            res = {ip: (None, "TIMEOUT", f"targeted pyatv scan did not finish within {timeout + 6:.0f} s") for ip in ips}
        except asyncio.CancelledError:
            for _, fut, _ in batch:
                if not fut.done():
                    fut.cancel()
            raise
        except Exception as exc:  # noqa: BLE001 - never lose the other hosts of the batch
            log.exception("targeted pyatv scan failed")
            res = {ip: (None, "FAIL", f"pyatv scan error: {_short(technical(exc), 160)}") for ip in ips}
        for ip, fut, _ in batch:
            if not fut.done():
                fut.set_result(res.get(ip, (None, "FAIL", "no result")))

    def cancel_all(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
        for t in list(self._tasks):
            t.cancel()


# --------------------------------------------------------------------------- #
# The engine
# --------------------------------------------------------------------------- #
Matcher = Callable[[Dict[str, Any]], Tuple[Optional[Dict[str, Any]], str]]


def desc_is_apple_tv(desc: Dict[str, Any]) -> Tuple[bool, str]:
    """Is a pyatv description an Apple TV (and not a HomePod / AirPort / Music device)? (verdict, why)"""
    model = (desc.get("model") or "")
    raw = desc.get("raw_model") or ""
    protos = {s.get("protocol") for s in desc.get("services", [])}
    if model in NON_TV_MODELS or raw.startswith(("AudioAccessory", "AirPort", "Mac", "iPhone", "iPad")):
        return False, f"pyatv reports a different Apple product ({raw or model})"
    if raw.startswith("AppleTV") or model.startswith("AppleTV") or model in ("Gen2", "Gen3", "Gen4", "Gen4K"):
        return True, ""
    if protos & {"Companion", "MRP", "AirPlay"}:
        return True, ""
    return False, "pyatv found no AirPlay, Companion or MRP service"


class IdentifyEngine:
    def __init__(self, manager: AppleTVManager, settings: Optional[ScanSettings] = None,
                 matcher: Optional[Matcher] = None) -> None:
        self.manager = manager
        self.s = settings or ScanSettings()
        self.matcher = matcher
        self._sockets = asyncio.Semaphore(self.s.socket_cap)
        self._ident_sem = asyncio.Semaphore(self.s.identify_concurrency)
        self._describe_sem = asyncio.Semaphore(self.s.describe_concurrency)
        self._ping_sem = asyncio.Semaphore(min(self.s.workers, 32))
        self._batcher = _PyatvBatcher(manager, self.s.pyatv_batch, self.s.pyatv_concurrency)
        self._seen_ids: Dict[Tuple[str, str], str] = {}
        self._emit: Optional[Callable[[Dict[str, Any]], None]] = None
        self._found: Optional[List[Dict[str, Any]]] = None
        self._match_ids: Optional[set] = None

    # ------------------------------------------------------------------ primitives --- #
    async def _tcp(self, ip: str, port: int, timeout: float) -> "network.TcpResult":
        async with self._sockets:
            return await network.probe_tcp(ip, port, timeout)

    async def _probe_ports(self, rec: HostRecord, timeout: float, ports: Sequence[int]) -> None:
        results = await asyncio.gather(*(self._tcp(rec.ip, p, timeout) for p in ports))
        for r in results:
            rec.port_states[r.port] = _port_word(r.state)
            rec.port_ms[r.port] = r.ms
            if r.port not in rec.ports_tested:
                rec.ports_tested.append(r.port)
        rec.note("tcp", ", ".join(f"{p}={rec.port_states[p]}" for p in ports))

    async def _ping(self, rec: HostRecord) -> None:
        """Diagnostic information only. The result never decides whether an address is probed or identified."""
        if rec.ping_result != "NOT_RUN":
            return
        async with self._ping_sem:
            try:
                r = await network.ping(rec.ip)
            except Exception:  # noqa: BLE001
                r = None
        rec.ping_result = "PASS" if r is True else "FAIL" if r is False else "UNAVAILABLE"
        rec.note("ping", rec.ping_result)

    # --------------------------------------------------------------------- stages --- #
    async def _stage_probe(self, rec: HostRecord, *, retry: bool = False, ping_always: bool = False) -> None:
        ports = list(dict.fromkeys(list(PROBE_PORTS) + list(rec.extra_ports)))
        timeout = self.s.retry_timeout if retry else self.s.probe_timeout
        ping_task = asyncio.ensure_future(self._ping(rec)) if (ping_always or (self.s.ping and retry)) else None
        try:
            await self._probe_ports(rec, timeout, ports)
        finally:
            if ping_task is not None:
                await asyncio.gather(ping_task, return_exceptions=True)
        if retry:
            rec.retried = True

    async def _airplay_info(self, rec: HostRecord) -> "network.AirPlayInfo":
        info = await network.airplay_info(rec.ip, timeout=self.s.identify_timeout)
        transient = (not info.ok) and (info.reason in ("timed out", "connection refused")
                                      or info.reason.startswith("could not connect")
                                      or info.reason in ("ServerDisconnectedError", "ClientOSError", "ClientPayloadError"))
        if transient:
            rec.provider_retried = True
            rec.note("airplay_info", f"retrying after: {info.reason}")
            info = await network.airplay_info(rec.ip, timeout=self.s.identify_retry_timeout)
        return info

    async def _stage_apple(self, rec: HostRecord, deep: bool) -> None:
        """AirPlay /info, then pyatv's targeted scan for service data. Sets rec.cand / rec.desc on success."""
        open_ = set(rec.open_ports)
        strong = 7000 in open_
        info = None
        if strong:
            info = await self._airplay_info(rec)
            if info.is_apple_tv:
                rec.probe("AIRPLAY_INFO", "PASS", f"{info.name or 'Apple TV'} {info.model} id {info.device_id or 'not reported'}")
                rec.apple.update(name=info.name, model=info.model, identifier=info.device_id, airplay="YES")
                if self._emit is not None and info.device_id and deep:
                    self._emit(_provisional(info))        # progressive result, completed below
            elif info.ok:
                rec.probe("AIRPLAY_INFO", "NOT_APPLE_TV", f"AirPlay device {info.name or '?'} ({info.model or 'unknown model'})")
                rec.apple.update(negative=f"an AirPlay device that is not an Apple TV ({info.model or 'unknown model'})")
                return
            else:
                outcome = "TIMEOUT" if info.reason == "timed out" else "FAIL"
                rec.probe("AIRPLAY_INFO", outcome, f"TCP 7000 is open but /info failed: {info.reason}")
        if not deep:
            if info is not None and info.is_apple_tv:
                rec.cand = _provisional(info) if info.device_id else _bare_candidate(info)
                rec.cand.pop("provisional", None)
                rec.cand["notes"] = []
                rec.provider = APPLE_TV
            return
        # ---- pyatv targeted scan: service-level evidence (also the only route when /info is unavailable)
        if ":" in rec.ip:
            conf, outcome, detail = None, "FAIL", "pyatv 0.18.0 cannot scan IPv6 addresses"
        else:
            conf, outcome, detail = await self._batcher.lookup(rec.ip, self.s.pyatv_timeout)
            if outcome == "TIMEOUT" or (outcome == "FAIL" and strong and info is not None and not info.ok):
                rec.provider_retried = True              # one bounded retry for a PROMISING candidate (7000 open)
                rec.note("pyatv", f"retrying after: {outcome}")
                conf, outcome, detail = await self._batcher.lookup(rec.ip, self.s.pyatv_retry_timeout)
        if conf is not None:
            desc = describe_config(conf)
            is_tv, why = desc_is_apple_tv(desc)
            protos = {s.get("protocol") for s in desc["services"]}
            rec.apple.update(companion="YES" if "Companion" in protos else "NO", mrp="YES" if "MRP" in protos else "NO",
                             airplay="YES" if "AirPlay" in protos else rec.apple.get("airplay", "NO"),
                             name=desc.get("name"), model=desc.get("raw_model") or desc.get("model_str") or desc.get("model"),
                             identifier=desc.get("identifier"))
            if is_tv:
                rec.probe("PYATV_UNICAST", "PASS", "services: " + ", ".join(sorted(p for p in protos if p)))
                desc["method"], desc["manual"], desc["companion_candidates"] = "mdns-unicast", False, []
                rec.desc = desc
                rec.cand = candidate_from_desc(desc, "mdns-unicast")
                rec.provider = APPLE_TV
                return
            rec.probe("PYATV_UNICAST", "NOT_APPLE_TV", why)
            rec.apple.setdefault("negative", why)
            return
        rec.probe("PYATV_UNICAST", outcome if outcome in ("TIMEOUT", "FAIL") else "FAIL", detail)
        rec.apple.update({k: rec.apple.get(k, "NO") for k in ("companion", "mrp")})
        # ---- /info said Apple TV, pyatv could not read services: describe it from /info (routed case)
        if info is not None and info.is_apple_tv:
            desc = None
            if info.device_id:
                async with self._describe_sem:
                    try:
                        desc = await self.manager.describe_identified(rec.ip, info)
                    except Exception as exc:  # noqa: BLE001
                        rec.probe("DESCRIBE_FROM_INFO", "FAIL", technical(exc))
            if desc is not None:
                rec.desc = desc
                rec.cand = candidate_from_desc(desc, "ip-probe")
                rec.apple["companion"] = "YES (port open)" if desc.get("companion_candidates") else "NO"
            else:
                rec.cand = _bare_candidate(info)
            rec.provider = APPLE_TV

    async def _stage_android(self, rec: HostRecord) -> None:
        """Android TV Remote v2: gather PROTOCOL evidence (read-only TLS look at 6467 / 6466), then classify by
        confidence. An open port alone never reaches HIGH / CONFIRMED; nothing here starts pairing."""
        ports = [p for p in rec.open_ports if p in ANDROID_PORTS]
        try:
            cand, a = await self.manager.android.identify_assessed(rec.ip, ports, self.s.identify_timeout)
            if a["outcome"] == "TIMEOUT":
                rec.provider_retried = True
                rec.note("android_tls", "retrying after timeout")
                cand, a = await self.manager.android.identify_assessed(rec.ip, ports, self.s.identify_retry_timeout)
        except Exception as exc:  # noqa: BLE001
            cand, a = None, {"outcome": "FAIL", "detail": technical(exc), "level": "UNKNOWN_HOST", "reasons": [],
                             "certificate": {}, "tls_6467": None, "tls_6466": None}
        outcome, detail = a["outcome"], a.get("detail", "")
        t67, t66, cert = a.get("tls_6467") or {}, a.get("tls_6466") or {}, a.get("certificate") or {}
        rec.android.update(
            candidate="YES", confidence=a.get("level"), reasons=list(a.get("reasons") or []),
            tls_6467=t67.get("handshake") or ("PASS" if (a.get("lib") or {}).get("outcome") == "PASS" else "NOT TESTED"),
            tls_6466=t66.get("handshake") or "NOT TESTED",
            tls_version=t67.get("tls_version") or t66.get("tls_version"),
            certificate="PRESENT" if cert.get("present") else "NOT PRESENT", cert_cn=cert.get("subject_cn"),
            cert_dn_qualifier=cert.get("dn_qualifier"), cert_ip_identity=cert.get("ip_identity", "NOT PRESENT"),
            cert_san_ips=list(cert.get("san_ips") or []))
        if cand is not None:
            rec.probe("ANDROID_TLS", "PASS", f"{a['level']}: {'; '.join(a.get('reasons') or [])}")
            rec.android.update(identification="PASS", identifier=cand.get("identifier"), name=cand.get("name"),
                               identity="MAC" if cand.get("identifier") else "PENDING (settled when paired)",
                               pairing_state="PAIRED" if cand.get("paired") else "UNPAIRED")
            cand["sources"] = []
            rec.cand_android = cand
        else:
            rec.probe("ANDROID_TLS", outcome, detail)
            rec.android.update(identification=outcome, detail=_short(detail), pairing_state="UNKNOWN")

    async def _stage_identify(self, rec: HostRecord, deep: bool) -> None:
        open_ = set(rec.open_ports)
        jobs = []
        if open_ & set(APPLE_PORTS):
            jobs.append(self._stage_apple(rec, deep))
        if open_ & set(ANDROID_PORTS):
            jobs.append(self._stage_android(rec))
        async with self._ident_sem:
            await asyncio.gather(*jobs)

    # --------------------------------------------------------------- classification --- #
    def _classify(self, rec: HostRecord) -> None:
        droid = rec.cand_android
        if rec.cand is not None and rec.provider == APPLE_TV:
            rec.final_classification = APPLE
        elif droid is not None:
            rec.final_classification, rec.provider, rec.cand = GOOGLE, ANDROID_TV, droid
        elif rec.is_candidate:
            rec.final_classification = UNKNOWN
            failed = [n for n, p in rec.probes.items() if p["outcome"] in ("FAIL", "TIMEOUT")]
            if failed:
                rec.reason_not_shown = PROVIDER_IDENTIFICATION_FAILED
            else:
                rec.reason_not_shown = NO_SUPPORTED_PROTOCOL
        elif rec.answered and rec.silent is False:
            rec.final_classification, rec.reason_not_shown = UNKNOWN, NO_SUPPORTED_PROTOCOL
        elif rec.ping_result == "PASS":
            rec.final_classification, rec.reason_not_shown = UNKNOWN, ALL_PROBES_TIMEOUT
        else:
            rec.final_classification = NO_RESPONSE
            unreachable = rec.port_states and all(s == "UNREACHABLE" for s in rec.port_states.values())
            rec.reason_not_shown = HOST_UNREACHABLE if unreachable else ALL_PROBES_TIMEOUT
        rec.reason_detail = REASON_TEXT.get(rec.reason_not_shown or "", "")
        rec.why = self._explain(rec)

    def _explain(self, rec: HostRecord) -> List[str]:
        s = self.s
        out: List[str] = []
        states = ", ".join(f"{p} {rec.port_states.get(p, '-')}" for p in rec.ports_tested)
        if rec.final_classification == NO_RESPONSE:
            out.append(f"No TCP port answered ({states}) within {s.probe_timeout:.1f} s"
                       + (f" and again within {s.retry_timeout:.1f} s" if rec.retried else "") + ".")
            if rec.ping_result == "PASS":
                out.append("It does answer ping, so something is at this address - a firewall may be dropping the service ports.")
            else:
                out.append("It does not answer ping either (ping is informational only)." if rec.ping_result == "FAIL"
                           else "Ping was not run (it is informational only).")
            out.append("The address may be empty, the device asleep or off, or a firewall may block this computer.")
        elif rec.final_classification == UNKNOWN and rec.is_candidate:
            out.append(f"Open candidate port(s): {', '.join(map(str, rec.open_ports))} - an open port alone is not an identity.")
            for n, p in rec.probes.items():
                if p["outcome"] != "PASS":
                    out.append(f"{n.replace('_', ' ').title()}: {p['outcome']}" + (f" - {p['detail']}" if p["detail"] else ""))
            if rec.android.get("confidence") == "ANDROID_TV_CANDIDATE":
                out.append("Android TV Remote candidate only: " + "; ".join(rec.android.get("reasons") or ["not enough protocol evidence"]) + ".")
            if rec.candidate_strength == "weak":
                out.append("Only dynamic ports (49152/49153) are open; many non-streaming systems use these.")
            neg = rec.apple.get("negative")
            if neg:
                out.append(f"It identified itself as {neg}.")
        elif rec.final_classification == UNKNOWN:
            if rec.reason_not_shown == ALL_PROBES_TIMEOUT:
                out.append("It answers ping, but every TCP probe timed out - the service ports are probably firewalled.")
            else:
                out.append(f"The address answered ({states}) but none of the streaming-device ports is open.")
        elif rec.final_classification == GOOGLE:
            conf = CONFIDENCE_LABELS.get(rec.android.get("confidence") or "", "")
            out.append(f"Android TV Remote v2 identified ({conf}): " + "; ".join(rec.android.get("reasons") or []) + ".")
            if not (rec.cand or {}).get("identifier"):
                out.append("The certificate carries no MAC-style identity, so the stable identity is read when the device is paired. "
                           "The address in the certificate is not needed.")
        elif rec.final_classification in (APPLE, GOOGLE):
            out.append("Identified from protocol evidence: " + "; ".join(f"{n.replace('_', ' ').title()} {p['outcome']}"
                                                                        for n, p in rec.probes.items() if p["outcome"] == "PASS") + ".")
        return out

    # ---------------------------------------------------------------------- matching --- #
    def _match(self, rec: HostRecord) -> None:
        cand = rec.cand
        if cand is None:
            return
        row, method = (self.matcher(cand) if self.matcher else (None, "NONE"))
        rec.fleet = {"managed": row is not None, "method": method if row else "NONE",
                     "name": row["room_name"] if row else None, "device_id": row["id"] if row else None,
                     "managed_ip": row["ip"] if row else None, "ip_changed": bool(row and row["ip"] != rec.ip)}
        # one stable id, one result per scan (never auto-merged into the fleet - only de-duplicated here)
        ident = (cand.get("identifier") or "").upper()
        if ident:
            key = (rec.provider or "", ident)
            first = self._seen_ids.get(key)
            if first is not None and first != rec.ip:
                rec.reason_not_shown, rec.duplicate_of = DUPLICATE_STABLE_ID, first
                rec.reason_detail = f"{REASON_TEXT[DUPLICATE_STABLE_ID]} (first seen at {first})"
                return
            self._seen_ids[key] = rec.ip
        if row is not None:
            rec.reason_not_shown, rec.reason_detail = ALREADY_MANAGED, REASON_TEXT[ALREADY_MANAGED]
            if rec.fleet["ip_changed"]:
                rec.reason_detail += f" Fleet address is {row['ip']}; it now answers at {rec.ip}."

    def _publish(self, rec: HostRecord) -> None:
        """Hand a finished, positively identified, non-duplicate result to the caller (progressive results)."""
        cand = rec.cand
        if cand is None or rec.reason_not_shown == DUPLICATE_STABLE_ID or rec.final_classification not in (APPLE, GOOGLE):
            return
        if self._match_ids and (cand.get("identifier") or "").upper() not in self._match_ids:
            return
        cand = dict(cand)
        cand.setdefault("provider", rec.provider)
        cand["detected_ports"] = rec.open_ports
        cand["ping"] = rec.ping_result
        if self._found is not None:
            self._found.append(cand)
        if self._emit is not None:
            self._emit(cand)

    # ------------------------------------------------------------------ single address --- #
    async def _finish(self, rec: HostRecord, deep: bool) -> HostRecord:
        await self._stage_identify(rec, deep)
        self._classify(rec)
        self._match(rec)
        rec.duration_ms = int((time.monotonic() - rec._t0) * 1000)
        return rec

    def _new(self, ip: str, *, trace: bool = False, extra_ports: Sequence[int] = ()) -> HostRecord:
        rec = HostRecord(ip=ip, scan_started=_now(), extra_ports=list(extra_ports))
        rec._t0, rec._trace = time.monotonic(), trace
        return rec

    async def identify_device(self, ip: str, *, deep: bool = True, trace: bool = True,
                              extra_ports: Sequence[int] = (), ping_always: bool = True) -> HostRecord:
        """THE shared identification of one address. Used by manual add, TEST IP, the comparison test, the
        known-device refresh (`deep=False`: no service reading, just the cheap identity) and - through the same
        stages - the network scanner."""
        rec = self._new(ip, trace=trace, extra_ports=extra_ports)
        try:
            bad = None
            try:
                network.parse_single(ip)
            except network.TargetError as exc:
                bad = str(exc)
            if bad or ":" in ip:
                rec.final_classification, rec.reason_not_shown = UNKNOWN, INVALID_ADDRESS
                rec.reason_detail = bad or "IPv6 addresses cannot be controlled (pyatv is IPv4-only)"
                rec.why = [rec.reason_detail]
                return rec
            await self._stage_probe(rec, ping_always=ping_always)
            if rec.silent and self.s.retry_silent:
                await self._stage_probe(rec, retry=True, ping_always=ping_always)
            if deep and not (set(rec.open_ports) & set(APPLE_PORTS)) and ":" not in ip:
                # last resort for ONE address: none of the Apple ports is open, so ask over unicast Bonjour anyway - a
                # device that answers only that way (the old ADD BY IP behaviour) must not be lost.
                conf, outcome, detail = await self._batcher.lookup(ip, self.s.pyatv_timeout)
                if conf is not None:
                    desc = describe_config(conf)
                    if desc_is_apple_tv(desc)[0]:
                        desc["method"], desc["manual"], desc["companion_candidates"] = "mdns-unicast", False, []
                        rec.desc, rec.cand, rec.provider = desc, candidate_from_desc(desc, "mdns-unicast"), APPLE_TV
                        rec.probe("PYATV_UNICAST", "PASS", "answered unicast Bonjour although no TCP port answered")
                        rec.apple.update(identifier=desc.get("identifier"), name=desc.get("name"), airplay="YES")
                else:
                    rec.probe("PYATV_UNICAST", outcome, detail)
            return await self._finish(rec, deep)
        finally:
            rec.duration_ms = rec.duration_ms or int((time.monotonic() - rec._t0) * 1000)

    # --------------------------------------------------------------------- the scanner --- #
    async def scan(self, hosts: Sequence[str], *, units: Optional[List[Dict[str, Any]]] = None,
                   exclude: Iterable[str] = (), emit: Optional[Callable[[Dict[str, Any]], None]] = None,
                   found: Optional[List[Dict[str, Any]]] = None, match_identifiers: Optional[set] = None,
                   on_diag: Optional[Callable[[ScanDiag], None]] = None) -> ScanDiag:
        """Scan `hosts` (all of them - each usable address gets its chance). Network-wide: bounded IP workers,
        every probe individually timed out, silent addresses retried once, identification pipelined behind the probe."""
        hosts = list(dict.fromkeys(hosts))
        units = units or [{"id": "scan", "name": "", "cidr": "", "hosts": hosts}]
        for u in units:
            u.setdefault("total", len(u.get("hosts") or hosts))
        member: Dict[str, List[str]] = collections.defaultdict(list)
        for u in units:
            for ip in (u.get("hosts") or hosts):
                member[ip].append(u["id"])
        diag = ScanDiag([{k: u.get(k) for k in ("id", "name", "cidr", "total")} for u in units], self.s.to_dict())
        diag.total = len(hosts)
        diag.phase = "Probing addresses"
        keep_all = len(hosts) <= MAX_RECORDS
        self._emit, self._found, self._match_ids = emit, found, match_identifiers
        if on_diag is not None:
            on_diag(diag)
        excluded = set(exclude)
        tasks: set = set()
        recs: Dict[str, HostRecord] = {}

        def rec_for(ip: str) -> HostRecord:
            rec = recs.get(ip)
            if rec is None:
                rec = recs[ip] = self._new(ip)
                rec.networks = list(member.get(ip, []))
                diag.records[ip] = rec
            return rec

        if keep_all:
            for ip in hosts:
                rec_for(ip)                                     # so a cancelled scan can say which were never reached

        async def identify_later(rec: HostRecord) -> None:
            try:
                await self._finish(rec, True)
                self._publish(rec)
            except asyncio.CancelledError:
                rec.final_classification, rec.reason_not_shown = NOT_CHECKED, SCAN_CANCELLED
                raise
            except Exception as exc:  # noqa: BLE001
                log.exception("identification of %s failed", rec.ip)
                rec.final_classification, rec.reason_not_shown = UNKNOWN, PROVIDER_IDENTIFICATION_FAILED
                rec.reason_detail = f"internal error while identifying: {_short(technical(exc), 160)}"
                rec.duration_ms = int((time.monotonic() - rec._t0) * 1000)

        def spawn(rec: HostRecord) -> None:
            t = asyncio.ensure_future(identify_later(rec))
            tasks.add(t)
            t.add_done_callback(tasks.discard)

        async def pass1(ip: str) -> None:
            rec = rec_for(ip)
            if ip in excluded:
                rec.final_classification, rec.reason_not_shown = NOT_CHECKED, FILTERED_BY_USER
                rec.reason_detail = REASON_TEXT[FILTERED_BY_USER]
                diag.checked += 1
                return
            rec._t0 = time.monotonic()
            rec.scan_started = _now()
            try:
                await self._stage_probe(rec)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.exception("probe of %s failed", ip)
                rec.port_states = {p: "ERROR" for p in PROBE_PORTS}
                rec.reason_detail = _short(technical(exc), 160)
            diag.checked += 1
            if rec.silent:
                return
            if self.s.ping and rec.is_candidate:
                await self._ping(rec)
            if rec.is_candidate:
                spawn(rec)
            else:
                self._classify(rec)
                rec.duration_ms = int((time.monotonic() - rec._t0) * 1000)

        async def pass2(ip: str) -> None:
            rec = rec_for(ip)
            try:
                await self._stage_probe(rec, retry=True)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("retry of %s failed", ip)
            diag.silent_done += 1
            if not rec.silent and rec.is_candidate:
                spawn(rec)
            else:
                self._classify(rec)
                rec.duration_ms = int((time.monotonic() - rec._t0) * 1000)
                if rec.final_classification == NO_RESPONSE and not keep_all:
                    diag.records.pop(ip, None)
                    diag.dropped_silent += 1

        try:
            await self._pool([ip for ip in hosts], pass1)
            silent = [ip for ip in hosts if ip not in excluded and rec_for(ip).silent]
            if self.s.retry_silent and silent:
                diag.phase = f"Re-checking {len(silent)} silent address(es)"
                diag.silent_total = len(silent)
                await self._pool(silent, pass2)
            else:
                for ip in silent:
                    rec = rec_for(ip)
                    self._classify(rec)
                    if not keep_all:
                        diag.records.pop(ip, None)
                        diag.dropped_silent += 1
            diag.phase = f"Identifying {len(tasks)} responding device(s)" if tasks else "Finishing"
            while tasks:
                await asyncio.gather(*list(tasks), return_exceptions=False)
            diag.state, diag.phase = "done", "Finished"
        except asyncio.CancelledError:
            diag.state, diag.phase, diag.cancelled = "cancelled", "Cancelled", True
            for t in list(tasks):
                t.cancel()
            self._batcher.cancel_all()
            for rec in diag.records.values():
                if rec.final_classification in ("PENDING",):
                    rec.final_classification, rec.reason_not_shown = NOT_CHECKED, SCAN_CANCELLED
                    rec.reason_detail = REASON_TEXT[SCAN_CANCELLED]
            raise
        finally:
            diag.finished = time.monotonic()
            for rec in diag.records.values():
                if rec.final_classification == "PENDING":
                    rec.final_classification = NOT_CHECKED
                    rec.reason_not_shown = rec.reason_not_shown or SCAN_CANCELLED
        return diag

    async def _pool(self, items: List[str], fn: Callable[[str], Any]) -> None:
        """A bounded set of workers drains the queue; one failing address never stops the rest."""
        q: Deque[str] = collections.deque(items)

        async def worker() -> None:
            while q:
                ip = q.popleft()
                await fn(ip)

        await asyncio.gather(*(worker() for _ in range(max(1, min(self.s.workers, len(items) or 1)))))

    # --------------------------------------------------------- Test IP / comparison reports --- #
    @staticmethod
    def report(rec: HostRecord) -> Dict[str, Any]:
        """The TEST IP view: every stage, in the order the operator reads them."""
        ports = [{"port": p, "label": PORT_LABELS.get(p, "Saved service port"), "state": rec.port_states.get(p, "NOT_TESTED"),
                  "ms": rec.port_ms.get(p)} for p in rec.ports_tested]
        probe = lambda n: rec.probes.get(n, {"outcome": "NOT_ATTEMPTED", "detail": ""})  # noqa: E731
        py, info = probe("PYATV_UNICAST"), probe("AIRPLAY_INFO")
        py_word = {"PASS": "PASS", "TIMEOUT": "TIMEOUT", "NOT_ATTEMPTED": "NOT ATTEMPTED"}.get(py["outcome"], "FAIL")
        apple_ev = bool(set(rec.open_ports) & set(APPLE_PORTS)) or rec.provider == APPLE_TV
        droid_ev = bool(set(rec.open_ports) & set(ANDROID_PORTS))
        a, d = rec.apple, rec.android
        ident = (rec.cand or {}).get("identifier")
        return {
            "ip": rec.ip, "duration_ms": rec.duration_ms,
            "network": {"ping": rec.ping_result, "ports": ports, "retried": rec.retried,
                        "note": "Ping is informational only; it never decides whether a device is probed or identified."},
            "apple_tv": {
                "attempted": any(n in rec.probes for n in ("AIRPLAY_INFO", "PYATV_UNICAST")),
                "airplay_info": info["outcome"], "airplay_info_detail": info["detail"],
                "pyatv_identification": py_word, "pyatv_detail": py["detail"],
                "companion_detected": "YES" if str(a.get("companion", "")).startswith("YES") else "NO",
                "mrp_detected": "YES" if a.get("mrp") == "YES" else "NO",
                "airplay_detected": "YES" if str(a.get("airplay", "")).startswith("YES") else "NO",
                "stable_identifier": a.get("identifier"), "name": a.get("name"), "model": a.get("model"),
                "candidate": "YES" if apple_ev else "NO",
            },
            "android_tv": {
                "remote_v2_candidate": "YES" if droid_ev else "NO",
                "protocol_identification": probe("ANDROID_TLS")["outcome"] if droid_ev else "NOT ATTEMPTED",
                "detail": probe("ANDROID_TLS")["detail"], "stable_identifier": d.get("identifier"), "name": d.get("name"),
                "confidence": d.get("confidence"), "confidence_label": CONFIDENCE_LABELS.get(d.get("confidence") or ""),
                "tls_handshake_6467": d.get("tls_6467", "NOT TESTED"), "tls_handshake_6466": d.get("tls_6466", "NOT TESTED"),
                "tls_version": d.get("tls_version"), "certificate": d.get("certificate", "NOT TESTED"),
                "certificate_cn": d.get("cert_cn"), "certificate_ip_identity": d.get("cert_ip_identity", "NOT TESTED"),
                "certificate_ip_identity_note": "Not required: the address connected to is the network address; the certificate's own address is not used.",
                "identity": d.get("identity"), "pairing_state": d.get("pairing_state", "UNKNOWN"),
                "evidence": list(d.get("reasons") or []),
            },
            "fleet": {"already_managed": "YES" if rec.fleet.get("managed") else "NO",
                      "matched_device": rec.fleet.get("name"), "match_method": {"STABLE_ID": "Stable ID", "IP": "IP", "NONE": "None"}.get(
                          rec.fleet.get("method", "NONE"), "None"),
                      "managed_ip": rec.fleet.get("managed_ip"), "ip_changed": bool(rec.fleet.get("ip_changed"))},
            "final_result": rec.final_classification, "final_label": CLASS_LABELS.get(rec.final_classification),
            "reason_not_shown": rec.reason_not_shown, "reason_detail": rec.reason_detail,
            "why": list(rec.why), "identifier": ident,
            "timeline": list(rec.timeline),
            "provider_retried": rec.provider_retried,
        }

    async def compare(self, ips: Sequence[str], *, concurrency: int = 8) -> List[Dict[str, Any]]:
        """Run the identification engine against several known addresses; one row each."""
        sem = asyncio.Semaphore(max(1, concurrency))

        async def one(ip: str) -> Dict[str, Any]:
            async with sem:
                return self.report(await self.identify_device(ip))
        return list(await asyncio.gather(*(one(ip) for ip in ips)))


def combine_summaries(summaries: List[Dict[str, Any]]) -> Dict[str, Any]:
    """One SCAN COMPLETE block for several networks (counts add up; duration is the sum)."""
    keys = ("addresses_total", "addresses_checked", "responding_candidate_hosts", "apple_tvs", "google_tvs",
            "already_managed", "unknown_candidates", "timeouts", "provider_timeouts", "duplicates",
            "retried_addresses", "not_checked")
    out: Dict[str, Any] = {k: sum(int(s.get(k, 0) or 0) for s in summaries) for k in keys}
    out["network"] = ", ".join(s["network"] for s in summaries if s.get("network"))
    out["duration_seconds"] = round(sum(float(s.get("duration_seconds", 0) or 0) for s in summaries), 1)
    out["cancelled"] = any(s.get("cancelled") for s in summaries)
    return out
