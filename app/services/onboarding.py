"""Device onboarding engine: scan jobs + the network diagnostics engine.

SCAN JOBS (cancellable, with progress, bounded concurrency)
    auto      multicast mDNS discovery (pyatv)                      -> method "mdns-multicast"
    range     an IP range / CIDR / list                             -> methods "mdns-unicast" / "ip-probe"
    networks  every enabled configured network (same pipeline)

    Range pipeline - cheap first, expensive only for likely Apple TVs:
      1. TCP connect to the AirPlay port (7000) of every address     (bounded concurrency)
      2. GET /info on the ones that answered; keep only real Apple TVs
      3. ask pyatv for the full service data of the survivors (one targeted unicast
         scan per small batch); anything that does not answer mDNS is described from
         its /info instead and gets its Companion candidates port-probed

NETWORK DIAGNOSTICS ENGINE
    run_network_check() explains, for one address, how far onboarding can get:
        NETWORK REACHABLE -> APPLE TV IDENTIFIED -> APPLE TV PAIRED -> APPLE TV CONTROLLABLE
    and, when it cannot go further, WHY (likely cause + what to try).
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence

from pyatv.const import Protocol

from app import config
from app.providers.android import PAIR_PORT as ANDROID_PAIR_PORT
from app.services import network
from app.services.apple_tv import METHOD_LABELS, AppleTVDevice, AppleTVManager, describe_config
from app.services.errors import technical, translate_error
from app.services.events import console
from app.services.fleet import friendly_model

log = logging.getLogger("atvfc.onboarding")

LEVELS = [
    ("reachable", "NETWORK REACHABLE"),
    ("identified", "APPLE TV IDENTIFIED"),
    ("paired", "APPLE TV PAIRED"),
    ("controllable", "APPLE TV CONTROLLABLE"),
]
STATE_LABELS = {"unreachable": "UNREACHABLE", **dict(LEVELS)}
INTERROGATE_BATCH = 24      # addresses per targeted pyatv scan
IDENTIFY_CONCURRENCY = 24   # simultaneous GET /info
INTERROGATE_CONCURRENCY = 3  # simultaneous pyatv scans


# --------------------------------------------------------------------------- #
# Candidates (what the browser shows for a found device)
# --------------------------------------------------------------------------- #
def candidate_from_desc(desc: Dict[str, Any], method: str) -> Dict[str, Any]:
    """Browser-safe description of a found Apple TV. Never contains credentials."""
    paired = desc.get("companion_paired")
    available = desc.get("companion_available")
    candidates = desc.get("companion_candidates") or []
    if paired:
        ready, state = "READY", "paired"
    elif available:
        ready, state = "NEEDS_PAIRING", "identified"
    else:
        ready, state = "NO_COMPANION", "identified"
    notes: List[str] = []
    if method == "ip-probe":
        notes.append("Identified over HTTP (no mDNS answer). Services are found while pairing.")
    if ready == "NO_COMPANION":
        notes.append("The Companion port was not seen during the scan (busy network or firewall). "
                     "Add & pair searches for it again on this Apple TV.")
    if candidates and not any(s["protocol"] == "Companion" for s in desc["services"]):
        notes.append("Companion port not advertised; open candidates: "
                     + ", ".join(str(p) for p in candidates))
    return {
        "key": desc["address"],
        "ip": desc["address"],
        "name": desc.get("name"),
        "identifier": desc.get("identifier"),
        "all_identifiers": desc.get("all_identifiers", []),
        "model": friendly_model(desc.get("model")) or desc.get("model_str") or desc.get("raw_model"),
        "tvos_version": desc.get("version"),
        "build": desc.get("build"),
        "protocols": [{"protocol": s["protocol"], "port": s["port"], "paired": s["has_credentials"],
                       "pairing": s["pairing"]} for s in desc["services"]],
        "companion_available": bool(available),
        "companion_paired": bool(paired),
        "companion_candidates": candidates,
        "method": method,
        "method_label": METHOD_LABELS.get(method, method),
        "state": state,
        "state_label": STATE_LABELS[state],
        "ready": ready,
        "notes": notes,
        "service_cache": desc.get("service_cache"),
    }


# --------------------------------------------------------------------------- #
# Scan jobs
# --------------------------------------------------------------------------- #
@dataclass
class ScanJob:
    id: str
    kind: str                     # auto | range | networks
    description: str = ""
    state: str = "running"        # running | done | cancelled | error
    phase: str = "Starting"
    total: int = 0
    done: int = 0
    found: List[Dict[str, Any]] = field(default_factory=list)
    skipped_other: int = 0        # AirPlay devices that are not Apple TVs
    message: str = ""
    started: float = field(default_factory=time.time)
    finished: Optional[float] = None
    task: Optional["asyncio.Task[None]"] = None
    stats: Dict[str, Any] = field(default_factory=dict)
    diags: List[Any] = field(default_factory=list)    # 0.10.1: one identify.ScanDiag per network scanned

    def to_dict(self, since: int = 0) -> Dict[str, Any]:
        d = {
            "id": self.id, "kind": self.kind, "description": self.description,
            "state": self.state, "phase": self.phase, "total": self.total, "done": self.done,
            "percent": (min(100, int(self.done * 100 / self.total)) if self.total else
                        (100 if self.state == "done" else 0)),
            "found": self.found[since:], "found_total": len(self.found),
            "skipped_other": self.skipped_other, "message": self.message,
            "elapsed": round((self.finished or time.time()) - self.started, 1),
            "stats": self.stats,
        }
        if self.diags:
            cur = self.diags[-1]
            live = cur.live()
            if self.state == "running":
                d.update(phase=cur.phase, total=cur.total, done=cur.checked,
                         percent=min(99, int(cur.checked * 100 / cur.total)) if cur.total else 0)
            from app.services.identify import combine_summaries
            sums = [s for dg in self.diags for s in dg.unit_summaries()]
            d["scan"] = {"live": live, "networks": sums, "summary": combine_summaries(sums) if sums else None,
                         "unknown_total": sum(s["unknown_candidates"] for s in sums)}
        return d


class ScanJobs:
    MAX_RUNNING = 3
    KEEP = 25

    def __init__(self) -> None:
        self.jobs: Dict[str, ScanJob] = {}

    def running(self) -> List[ScanJob]:
        return [j for j in self.jobs.values() if j.state == "running"]

    def start(self, kind: str, description: str,
              runner: Callable[[ScanJob], Any],
              on_done: Optional[Callable[[ScanJob], None]] = None,
              job_cls: type = ScanJob) -> ScanJob:
        if len(self.running()) >= self.MAX_RUNNING:
            raise RuntimeError("TOO_MANY_SCANS")
        job = job_cls(id=uuid.uuid4().hex[:12], kind=kind, description=description)
        self.jobs[job.id] = job

        async def wrapper() -> None:
            try:
                await runner(job)
                if job.state == "running":
                    job.state = "done"
            except asyncio.CancelledError:
                job.state = "cancelled"
                job.message = f"Cancelled - {len(job.found)} Apple TV(s) found so far"
            except Exception as exc:  # noqa: BLE001 - never leak a trace to the browser
                log.exception("scan job %s failed", job.id)
                job.state = "error"
                job.message = translate_error(exc, "scan")[1]
                job.stats["technical"] = technical(exc)
            finally:
                job.finished = time.time()
                if on_done:
                    try:
                        on_done(job)
                    except Exception:  # noqa: BLE001
                        log.exception("scan completion hook failed")

        job.task = asyncio.get_running_loop().create_task(wrapper())
        self._prune()
        return job

    def get(self, job_id: str) -> Optional[ScanJob]:
        return self.jobs.get(job_id)

    def cancel(self, job_id: str) -> Optional[ScanJob]:
        job = self.jobs.get(job_id)
        if job and job.task and job.state == "running":
            job.task.cancel()
        return job

    def _prune(self) -> None:
        finished = sorted((j for j in self.jobs.values() if j.state != "running"),
                          key=lambda j: j.finished or 0)
        for j in finished[:-self.KEEP]:
            self.jobs.pop(j.id, None)

    async def cancel_all(self) -> None:
        tasks = [j.task for j in self.running() if j.task]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


# ---- runners ---------------------------------------------------------------- #
async def run_auto(manager: AppleTVManager, job: ScanJob, timeout: int = 8) -> None:
    """SCAN NETWORK: pyatv multicast discovery."""
    job.phase = "Listening for Apple TVs (multicast mDNS)"
    job.total = timeout * 2

    async def ticker() -> None:
        while job.done < job.total - 1:
            await asyncio.sleep(0.5)
            job.done += 1

    tick = asyncio.create_task(ticker())
    try:
        found = await manager.discover(timeout)
    finally:
        tick.cancel()
    job.done = job.total
    for desc in found:
        job.found.append(candidate_from_desc(desc, "mdns-multicast"))
    job.phase = "Finished"
    job.message = (f"{len(found)} Apple TV(s) found by automatic discovery." if found else
                   "Nothing answered automatic discovery. This is normal across routed networks "
                   "- use ADD BY IP or SCAN IP RANGE.")


async def run_range(manager: AppleTVManager, job: ScanJob, hosts: Sequence[str], *,
                    concurrency: int, timeout_s: float, match_identifiers: Optional[set] = None,
                    emit: Optional[Callable[[Dict[str, Any]], None]] = None,
                    settings: Any = None, matcher: Any = None, units: Optional[List[Dict[str, Any]]] = None,
                    exclude: Sequence[str] = (), on_diag: Optional[Callable[[Any], None]] = None) -> None:
    """Scan `hosts` with the shared identification engine (app/services/identify.py).

    0.10.1: every usable address is probed (TCP 7000/49152/49153/6466/6467; ping is never required), silent
    addresses get one longer retry, candidates are identified by protocol evidence with staged timeouts and one
    bounded retry, and every address gets a record saying why it is (not) in the results.

    `emit(candidate)` is called the moment a device is known - first a provisional Apple candidate as soon as it
    identifies itself over AirPlay, then the full one - so FIND DEVICES shows results while the scan continues.
    `job.found` receives the final candidates; `job.diags` receives the per-address diagnostics."""
    from app.services.identify import IdentifyEngine, ScanSettings
    st = settings or ScanSettings.from_settings({"scan_concurrency": concurrency, "scan_timeout_ms": int(timeout_s * 1000)})
    engine = IdentifyEngine(manager, st, matcher)
    v6 = [h for h in hosts if ":" in h]

    def hook(diag: Any) -> None:
        job.diags.append(diag)
        if on_diag is not None:
            on_diag(diag)

    job.phase = "Probing addresses"
    job.total, job.done = len(hosts), 0
    try:
        diag = await engine.scan(hosts, units=units, exclude=exclude, emit=emit, found=job.found,
                                 match_identifiers=match_identifiers, on_diag=hook)
    finally:
        job.found.sort(key=lambda c: _ip_key(c["ip"]))
    sm = diag.summary()
    job.done = sm["addresses_checked"]
    job.skipped_other = sm["unknown_candidates"]
    job.stats["responding_on_7000"] = sum(1 for r in diag.records.values() if 7000 in r.open_ports)
    job.stats["responding_on_6467"] = sum(1 for r in diag.records.values() if 6467 in r.open_ports)
    job.phase = "Finished"
    pieces = [f"{len(job.found)} device(s) found", f"{sm['addresses_checked']:,} addresses checked"]
    if sm["unknown_candidates"]:
        pieces.append(f"{sm['unknown_candidates']} unknown candidate(s) not identified (see Diagnostics)")
    job.message = " - ".join(pieces) + "."
    if v6:
        job.stats["ipv6_note"] = "IPv6 addresses can be identified but pyatv 0.18.0 cannot control them."
    console.add(f"Range scan finished: {job.message}", "ok" if job.found else "warn")


def _ip_key(ip: str) -> tuple:
    try:
        return tuple(int(x) for x in ip.split("."))
    except ValueError:
        return (999, 0, 0, 0)


def _provisional(info: "network.AirPlayInfo") -> Dict[str, Any]:
    """What is known the instant an address answers /info as an Apple TV (full details follow)."""
    ids = [info.device_id] if info.device_id else []
    return {
        "key": info.ip, "ip": info.ip, "name": info.name, "identifier": info.device_id,
        "all_identifiers": ids, "model": friendly_model(info.model) or info.model, "tvos_version": None,
        "build": info.build, "protocols": [], "companion_available": False, "companion_paired": False,
        "companion_candidates": [], "method": "ip-probe", "method_label": METHOD_LABELS["ip-probe"],
        "state": "identified", "state_label": STATE_LABELS["identified"], "ready": "CHECK",
        "notes": ["Reading service details..."], "service_cache": None, "provisional": True,
    }


def _bare_candidate(info: "network.AirPlayInfo") -> Dict[str, Any]:
    """An Apple TV that answered /info but gave no usable identifier."""
    return {
        "key": info.ip, "ip": info.ip, "name": info.name, "identifier": None, "all_identifiers": [],
        "model": info.model, "tvos_version": None, "build": info.build, "protocols": [],
        "companion_available": False, "companion_paired": False, "companion_candidates": [],
        "method": "ip-probe", "method_label": METHOD_LABELS["ip-probe"], "state": "identified",
        "state_label": STATE_LABELS["identified"], "ready": "CHECK",
        "notes": ["The device did not report an identifier, so it cannot be added automatically."],
        "service_cache": None,
    }


# --------------------------------------------------------------------------- #
# Network diagnostics engine
# --------------------------------------------------------------------------- #
def _check(key: str, label: str, status: str, word: str, detail: str = "") -> Dict[str, str]:
    # status: pass | fail | warn | unknown | skip ; word: what the person reads
    return {"key": key, "label": label, "status": status, "word": word, "detail": detail}


async def run_network_check(
    manager: AppleTVManager,
    ip: str,
    *,
    device: Optional[AppleTVDevice] = None,
    multicast: bool = True,
    connect_test: bool = False,
    on_step: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """Explain how far onboarding can get for `ip`, and why it stops where it does."""
    step = on_step or (lambda s: console.add(s, "info", ip))
    t = manager.net_timeout
    cache = (device.cache if device is not None else None) or manager.cache_for(ip)
    cached_ports = [s["port"] for s in (cache or {}).get("services", []) if s.get("port")]
    ipv6 = ":" in ip
    checks: List[Dict[str, str]] = []

    # 1. IP reachability ---------------------------------------------------------
    step("Checking IP reachability")
    ports_to_try = sorted({network.AIRPLAY_PORT, *cached_ports})
    ping_ok, tcp = await asyncio.gather(network.ping(ip), network.probe_many(ip, ports_to_try, t))
    t7000 = tcp[network.AIRPLAY_PORT]
    alive = bool(ping_ok) or any(r.host_alive for r in tcp.values())
    parts = [{True: "ICMP echo reply", False: "no ICMP reply", None: "ICMP not tested"}[ping_ok]]
    for p in ports_to_try:
        parts.append(f"TCP {p} {tcp[p].state if tcp[p].state != 'closed' else 'refused'}")
    if alive:
        checks.append(_check("reachability", "IP REACHABILITY", "pass", "PASS", "; ".join(parts)))
    elif ping_ok is None and all(r.state == "filtered" for r in tcp.values()):
        checks.append(_check("reachability", "IP REACHABILITY", "unknown", "UNKNOWN",
                             "; ".join(parts) + " (silence could mean a firewall)"))
    else:
        checks.append(_check("reachability", "IP REACHABILITY", "fail", "FAIL", "; ".join(parts)))

    # 2. AirPlay port + identity ---------------------------------------------------
    info: Optional[network.AirPlayInfo] = None
    if not alive:
        checks.append(_check("identity", "APPLE TV IDENTITY", "skip", "NOT TESTED",
                             "Address not reachable"))
    elif not t7000.open:
        checks.append(_check("identity", "APPLE TV IDENTITY", "fail", "FAIL",
                             f"AirPlay port {network.AIRPLAY_PORT} is {'refused' if t7000.state == 'closed' else 'not answering'}"))
    else:
        step("Asking the AirPlay service who it is")
        info = await network.airplay_info(ip, timeout=max(t * 2, 3.0))
        if info.is_apple_tv:
            checks.append(_check("identity", "APPLE TV IDENTITY", "pass", "APPLE TV",
                                 f"{info.name or 'Apple TV'} - {info.model} - id {info.device_id or 'not reported'}"))
        elif info.ok:
            checks.append(_check("identity", "APPLE TV IDENTITY", "warn", "NOT AN APPLE TV",
                                 f"AirPlay device: {info.name or '?'} ({info.model or 'unknown model'})"))
        else:
            checks.append(_check("identity", "APPLE TV IDENTITY", "fail", "FAIL",
                                 f"Port {network.AIRPLAY_PORT} open but /info failed: {info.reason}"))

    # 3. Service ports -----------------------------------------------------------
    ports: List[int] = []
    if alive and not ipv6:
        step("Looking for open service ports")
        ports = await network.open_ports(ip, network.COMPANION_PORT_RANGE, t)
    if not alive:
        checks.append(_check("ports", "SERVICE PORTS", "skip", "NOT TESTED", ""))
    else:
        have7000 = t7000.open
        if have7000 and ports:
            checks.append(_check("ports", "SERVICE PORTS", "pass", "DETECTED",
                                 f"TCP {network.AIRPLAY_PORT} open; dynamic ports open: "
                                 + ", ".join(map(str, ports[:8]))))
        elif have7000 or ports:
            what = f"TCP {network.AIRPLAY_PORT}" if have7000 else "dynamic ports " + ", ".join(map(str, ports[:8]))
            checks.append(_check("ports", "SERVICE PORTS", "warn", "PARTIAL", f"Only {what} open"))
        else:
            checks.append(_check("ports", "SERVICE PORTS", "fail", "NONE OPEN", ""))

    # 4. Targeted (unicast) discovery -----------------------------------------------
    conf = None
    if not alive or ipv6:
        checks.append(_check("targeted", "TARGETED DISCOVERY", "skip", "NOT TESTED",
                             "IPv6 is not supported by pyatv" if ipv6 else ""))
    else:
        step("Targeted (unicast) mDNS discovery")
        probe_dev = AppleTVDevice(manager, ip, cache=cache)
        try:
            conf = await probe_dev._mdns_scan(4)
        except Exception as exc:  # noqa: BLE001
            checks.append(_check("targeted", "TARGETED DISCOVERY", "fail", "FAIL",
                                 translate_error(exc, "scan")[1]))
        else:
            if conf is not None:
                names = ", ".join(sorted({s.protocol.name for s in conf.services}))
                checks.append(_check("targeted", "TARGETED DISCOVERY", "pass", "PASS",
                                     f"Services advertised: {names}"))
            else:
                checks.append(_check("targeted", "TARGETED DISCOVERY", "fail", "FAIL",
                                     "No mDNS answer to a direct query"))

    # 5. Bonjour / multicast -----------------------------------------------------------
    bonjour_seen = None
    if multicast and alive and not ipv6:
        step("Automatic (multicast) discovery")
        ids = None
        if conf is not None:
            ids = set(conf.all_identifiers)
        elif info is not None and info.device_id:
            ids = {info.device_id}
        try:
            found = await manager.discover(3, identifier=ids)
            bonjour_seen = any(d["address"] == ip for d in found)
        except Exception:  # noqa: BLE001
            bonjour_seen = None
        if bonjour_seen:
            checks.append(_check("bonjour", "BONJOUR DISCOVERY", "pass", "VISIBLE",
                                 "Found by automatic discovery"))
        elif bonjour_seen is False:
            checks.append(_check("bonjour", "BONJOUR DISCOVERY", "warn", "UNAVAILABLE",
                                 "Not visible to multicast discovery from this network"))
        else:
            checks.append(_check("bonjour", "BONJOUR DISCOVERY", "unknown", "UNKNOWN", ""))
    else:
        checks.append(_check("bonjour", "BONJOUR DISCOVERY", "skip", "NOT TESTED", ""))

    # 6. Companion ----------------------------------------------------------------------
    comp = conf.get_service(Protocol.Companion) if conf else None
    if comp is not None:
        checks.append(_check("companion", "COMPANION", "pass", "DETECTED",
                             f"Advertised on port {comp.port}"))
    elif ports:
        checks.append(_check("companion", "COMPANION", "unknown", "UNKNOWN",
                             "Not advertised to this computer. Candidate ports open: "
                             + ", ".join(map(str, ports[:6]))
                             + ". The right one is found automatically while pairing."))
    elif alive:
        checks.append(_check("companion", "COMPANION", "fail", "NOT FOUND", "No candidate port open"))
    else:
        checks.append(_check("companion", "COMPANION", "skip", "NOT TESTED", ""))

    # 7. Pairing ---------------------------------------------------------------------------
    identifier = (conf.identifier if conf else None) or (info.device_id if info else None) \
        or (cache or {}).get("identifier")
    paired: Optional[bool] = None
    if comp is not None:
        paired = bool(comp.credentials)
    elif identifier:
        paired = await manager.stored_pairing(identifier)
    if paired is True:
        checks.append(_check("pairing", "PAIRING", "pass", "PAIRED", "Companion credentials are stored"))
    elif paired is False and (comp is not None or ports):
        checks.append(_check("pairing", "PAIRING", "warn", "NOT PAIRED", "Press PAIR to pair Companion"))
    elif paired is False:
        checks.append(_check("pairing", "PAIRING", "unknown", "NOT PAIRED", ""))
    else:
        checks.append(_check("pairing", "PAIRING", "unknown", "NOT CONFIGURED", "No device identifier yet"))

    # 8. Control (only on request, only if paired) -----------------------------------------
    controllable: Optional[bool] = None
    if connect_test and paired and alive and not ipv6:
        step("Connecting with the stored pairing")
        dev = device or manager.new_device(ip)
        try:
            await dev.close()
            await dev.connect()
            controllable = True
            checks.append(_check("control", "CONTROL", "pass", "CONTROLLABLE",
                                 f"Connected ({METHOD_LABELS.get(dev.method or '', dev.method or '?')})"))
        except Exception as exc:  # noqa: BLE001
            controllable = False
            checks.append(_check("control", "CONTROL", "fail", "FAIL", translate_error(exc, "connect")[1]))
        finally:
            if device is None:
                await dev.close()
    else:
        word = "NOT TESTED"
        checks.append(_check("control", "CONTROL", "skip", word,
                             "Run CONNECT TEST to try" if paired else ""))

    # ---- ladder + diagnosis ---------------------------------------------------------------
    identified = bool(conf is not None or (info is not None and info.is_apple_tv))
    if not alive:
        state = "unreachable"
    elif controllable:
        state = "controllable"
    elif identified and paired:
        state = "paired"
    elif identified:
        state = "identified"
    else:
        state = "reachable"
    order = ["reachable", "identified", "paired", "controllable"]
    reached = order.index(state) if state in order else -1
    levels = [{"key": k, "label": lab, "reached": i <= reached} for i, (k, lab) in enumerate(LEVELS)]

    cause, suggestions = diagnose(ip=ip, alive=alive, tcp7000=t7000, info=info, conf_found=conf is not None,
                                  ports=ports, bonjour=bonjour_seen, paired=paired, ipv6=ipv6,
                                  controllable=controllable, multicast_tested=multicast)
    return {
        "ip": ip,
        "checks": checks,
        "state": state,
        "state_label": STATE_LABELS[state],
        "levels": levels,
        "likely_cause": cause,
        "suggestions": suggestions,
        "can_add_by_ip": bool(identified and not ipv6 and identifier),
        "identifier": identifier,
        "identity": info.to_dict() if info else None,
        "companion_candidates": ports,
        "method": ("mdns-unicast" if conf is not None else ("ip-probe" if identified else None)),
    }


def diagnose(*, ip: str, alive: bool, tcp7000: "network.TcpResult", info: Optional["network.AirPlayInfo"],
             conf_found: bool, ports: List[int], bonjour: Optional[bool], paired: Optional[bool],
             ipv6: bool, controllable: Optional[bool], multicast_tested: bool) -> tuple:
    """(likely cause, [suggestions]) for the first thing that stops onboarding."""
    if not alive:
        return (f"This computer cannot reach {ip}: it answers neither ping nor the Apple TV's TCP port.", [
            "Check the address is correct and the Apple TV is powered on and awake.",
            "Check the route between this computer's network and the Apple TV's network.",
            "Check network firewall rules allow this computer to reach the Apple TV "
            "(at least TCP 7000 and the Apple TV's other service ports).",
        ])
    if not tcp7000.open:
        return (f"{ip} is reachable but its Apple TV AirPlay service (TCP {network.AIRPLAY_PORT}) is not.", [
            f"Allow TCP {network.AIRPLAY_PORT} from this computer to the Apple TV in the network firewall.",
            "Check that AirPlay is enabled on the Apple TV (Settings > AirPlay and HomeKit).",
            "Check this really is an Apple TV and not another device using the address.",
        ])
    if info is not None and info.ok and not info.is_apple_tv:
        return (f"{ip} is an AirPlay device but not an Apple TV ({info.model or 'unknown model'}).",
                ["Check the IP address of the Apple TV you meant to add."])
    if info is not None and not info.ok:
        return (f"Port {network.AIRPLAY_PORT} on {ip} is open but did not answer like an Apple TV.", [
            "Check this really is an Apple TV and not another device using the address.",
            "Try again in a moment; a device that is just waking can be slow to answer.",
        ])
    if ipv6:
        return ("The Apple TV was identified over IPv6, but pyatv 0.18.0 can only control devices over IPv4.",
                ["Add the Apple TV using its IPv4 address."])
    if controllable is False:
        return ("The Apple TV is identified and paired, but a control connection could not be opened.", [
            "Check the Apple TV is awake and not in the middle of an update.",
            "If it was reset or re-registered, pair it again.",
            "Check the firewall allows the Apple TV's dynamic service ports "
            f"({network.COMPANION_PORT_RANGE.start}-{network.COMPANION_PORT_RANGE.stop - 1}).",
        ])
    if not conf_found:
        s = [
            "No action is needed to use it: this application adds it by IP and finds its services itself.",
            "To make it appear in automatic discovery: use routed/IP discovery (ADD BY IP, SCAN IP RANGE).",
            "If you want mDNS answers to this computer: allow UDP 5353 between the networks in the firewall.",
            "Or configure Bonjour/mDNS forwarding between the networks.",
        ]
        if not ports:
            s.insert(0, "No dynamic service ports are open; allow the Apple TV's service ports "
                        f"({network.COMPANION_PORT_RANGE.start}-{network.COMPANION_PORT_RANGE.stop - 1}) "
                        "so Companion can be found and used.")
        return ("The device is reachable by IP and recognised as an Apple TV, but its Apple TV service "
                "advertisements (mDNS/Bonjour) are not visible from this network.", s)
    if multicast_tested and bonjour is False:
        return ("Targeted discovery works, but automatic (multicast) discovery cannot see this Apple TV "
                "from this network. That is normal across routed networks.", [
                    "Use ADD BY IP or SCAN IP RANGE (or a configured network) to find devices here.",
                    "For automatic discovery, configure Bonjour/mDNS forwarding between the networks.",
                ])
    if paired is False:
        return ("Ready to pair.", ["Press PAIR and enter the PIN shown on the Apple TV."])
    return ("No problems found.", [])
