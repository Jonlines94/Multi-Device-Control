"""DiscoveryManager - one place that coordinates every way of finding Apple TVs.

FIND DEVICES runs these strategies together, each reporting its own progress:

    local_mdns         pyatv multicast mDNS (Bonjour). Best on the computer's own network.
    known_networks     every enabled network that is AUTO (this computer's own) or MANUAL.
    learned_networks   networks the user accepted after an Apple TV was found there ("learned").
    known_devices      reachability check of the Apple TVs already in the fleet.

The network strategies, ADD BY IP, TEST IP and the known-device check all use ONE identification
engine (`app/services/identify.py`, 0.10.1): probe every address (ping is never required), identify the
candidates by protocol evidence, then match against the fleet. There is no second detection system. Results appear while the scan is still running, are de-duplicated by the stable
Apple TV identifier (falling back to the IP only when no identifier is known) and remember which
strategies saw each one (`sources`: mdns | network_scan | cached; `manual` is added by ADD BY IP).

Nothing found here is added to the fleet automatically.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from app import config
from app.database.db import Database, now_iso
from app.providers.base import APPLE_TV
from app.services import fleet, network
from app.services.apple_tv import AppleTVManager
from app.services.errors import translate_error
from app.services.events import console
from app.services.identify import APPLE, GOOGLE, IdentifyEngine, ScanSettings
from app.services.onboarding import ScanJob, ScanJobs, candidate_from_desc, run_range

log = logging.getLogger("atvfc.discovery")

SOURCE_MDNS, SOURCE_SCAN, SOURCE_CACHED, SOURCE_MANUAL = "mdns", "network_scan", "cached", "manual"
SOURCE_LABELS = {SOURCE_MDNS: "Bonjour / mDNS", SOURCE_SCAN: "Network scan",
                 SOURCE_CACHED: "Known device", SOURCE_MANUAL: "Added by IP"}
# which description to prefer when two strategies describe the same Apple TV
RANK = {"mdns-multicast": 3, "mdns-unicast": 3, "ip-probe": 2, "cached-services": 1}

STRATEGY_LABELS = {
    "local_mdns": ("Local discovery", "Listening..."),
    "known_networks": ("Known networks", "Scanning..."),
    "learned_networks": ("Learned networks", "Scanning..."),
    "known_devices": ("Known devices", "Checking..."),
    "selected_networks": ("Selected networks", "Scanning..."),
}


def _ids(c: Dict[str, Any]) -> set:
    out = {str(i).upper() for i in (c.get("all_identifiers") or []) if i}
    if c.get("identifier"):
        out.add(str(c["identifier"]).upper())
    return out


def _rank(c: Dict[str, Any]) -> int:
    return 0 if c.get("provisional") else RANK.get(c.get("method") or "", 2)


@dataclass
class Strategy:
    key: str
    label: str
    verb: str
    state: str = "pending"          # pending | running | complete | skipped | error | cancelled
    detail: str = ""
    found_keys: set = field(default_factory=set)
    started: Optional[float] = None
    finished: Optional[float] = None
    sub: Optional[ScanJob] = None   # progress of the scan currently running inside this strategy
    networks: List[Dict[str, Any]] = field(default_factory=list)
    hint: Optional[str] = None
    total: int = 0                  # items this strategy will handle (networks / devices)
    done: int = 0
    mdns_seconds: float = 0.0

    @property
    def state_label(self) -> str:
        return {"pending": "Waiting", "running": self.verb, "complete": "Complete", "skipped": "Nothing to do",
                "error": "Failed", "cancelled": "Cancelled"}[self.state]

    def progress(self) -> float:
        if self.state in ("complete", "skipped", "error", "cancelled"):
            return 1.0
        if self.state == "pending":
            return 0.0
        if self.key == "local_mdns":
            return min(0.95, (time.monotonic() - (self.started or time.monotonic())) / max(self.mdns_seconds, 1))
        if self.total:
            sub = 0.0
            if self.sub is not None and self.sub.total:
                sub = min(1.0, self.sub.done / self.sub.total)
            return min(0.99, (self.done + sub) / self.total)
        return 0.0

    def seconds(self) -> Optional[float]:
        if self.started is None:
            return None
        return round((self.finished or time.monotonic()) - self.started, 1)

    def to_dict(self) -> Dict[str, Any]:
        return {"key": self.key, "label": self.label, "state": self.state, "state_label": self.state_label,
                "detail": self.detail, "found": len(self.found_keys), "seconds": self.seconds(),
                "phase": self.sub.phase if self.sub is not None and self.state == "running" else "",
                "progress": round(self.progress(), 3), "networks": self._network_rows(), "hint": self.hint}

    def _network_rows(self) -> List[Dict[str, Any]]:
        """Per-network rows with a 0..1 `progress` (UI only; the scan itself is unchanged)."""
        out = []
        for r in self.networks:
            r2 = dict(r)
            if r2.get("state") == "running" and self.sub is not None and self.sub.total:
                r2["progress"] = round(min(1.0, self.sub.done / self.sub.total), 3)
            else:
                r2["progress"] = 1.0 if r2.get("state") in ("done", "skipped") else 0.0
            out.append(r2)
        return out


@dataclass
class FindJob(ScanJob):
    """A FIND DEVICES run. `found` always holds one entry per Apple TV (de-duplicated)."""
    strategies: Dict[str, Strategy] = field(default_factory=dict)

    def add(self, cand: Dict[str, Any], source: str, strategy: Optional[str] = None) -> bool:
        """Merge `cand` into the results. Returns True when it is a NEW Apple TV."""
        ids = _ids(cand)
        idx = None
        for i, ex in enumerate(self.found):
            eids = _ids(ex)
            if (ids and eids and ids & eids) or (ex["ip"] == cand["ip"] and not (ids and eids)):
                idx = i
                break
        if idx is None:
            c = dict(cand)
            c.setdefault("provider", APPLE_TV)
            c["sources"] = [source]
            self.found.append(c)
            if strategy in self.strategies:
                self.strategies[strategy].found_keys.add(len(self.found) - 1)
            return True
        if strategy in self.strategies:
            self.strategies[strategy].found_keys.add(idx)
        ex = self.found[idx]
        winner = cand if _rank(cand) >= _rank(ex) else ex
        merged = dict(winner)
        merged["sources"] = sorted(set(ex.get("sources", [])) | {source})
        merged["all_identifiers"] = sorted(ids | _ids(ex))
        merged["identifier"] = merged.get("identifier") or ex.get("identifier") or cand.get("identifier")
        if not winner.get("provisional"):
            merged.pop("provisional", None)
        self.found[idx] = merged
        return False

    def to_dict(self, since: int = 0) -> Dict[str, Any]:
        d = super().to_dict(0)           # always the full, merged list (entries can improve in place)
        live = list(self.strategies.values())
        if live:
            d["percent"] = 100 if self.state == "done" else min(99, int(sum(s.progress() for s in live) * 100 / len(live)))
        d["strategies"] = [s.to_dict() for s in live]
        d["found"] = [dict(c) for c in self.found]
        return d


class DiscoveryManager:
    MDNS_SECONDS = 4
    BACKGROUND_EVERY = 600          # seconds between background ticks (mDNS + known devices only)

    def __init__(self, manager: AppleTVManager, db: Database, jobs: ScanJobs) -> None:
        self.manager, self.db, self.jobs = manager, db, jobs
        self.last_find: Optional[Dict[str, Any]] = None
        self.pool: Dict[str, Dict[str, Any]] = {}    # seen by background discovery, not in the fleet
        self.bg: Dict[str, Any] = {"last_run": None, "error": None}
        self._bg_waited = 0.0
        self.history: Dict[str, List[Any]] = {}      # job id -> its ScanDiags (Discovery -> Diagnostics); newest 8 kept
        self.last_job_id: Optional[str] = None

    # ----------------------------------------------------------------- engine ---- #
    def engine(self, **over: Any) -> IdentifyEngine:
        """A configured identification engine (settings from the database, fleet matching wired in)."""
        return IdentifyEngine(self.manager, ScanSettings.from_settings(self.db.get_settings(), **over),
                              matcher=lambda c: fleet.match_managed_ex(self.db, c))

    def remember(self, job: ScanJob) -> None:
        """Keep a scan's per-address diagnostics reachable after the job itself is pruned."""
        if not getattr(job, "diags", None):
            return
        self.history[job.id] = job.diags
        self.last_job_id = job.id
        for k in list(self.history)[:-8]:
            self.history.pop(k, None)

    def diags_for(self, job_id: Optional[str] = None) -> List[Any]:
        """The per-address diagnostics of a scan: the one asked for, else the newest scan that has any."""
        if job_id:
            job = self.jobs.get(job_id)
            return job.diags if job is not None and job.diags else self.history.get(job_id, [])
        live = sorted((j for j in self.jobs.jobs.values() if getattr(j, "diags", None)), key=lambda j: j.started, reverse=True)
        if live:
            return live[0].diags
        return self.history.get(self.last_job_id or "", [])

    # ------------------------------------------------------------------ settings --- #
    def _scan_params(self) -> tuple:
        s = self.db.get_settings()
        return int(s["scan_concurrency"]), int(s["scan_timeout_ms"]) / 1000.0

    # ------------------------------------------------------------------ networks --- #
    def _ignored(self) -> List[str]:
        try:
            return list(json.loads(self.db.get_settings().get("ignored_networks", "[]")))
        except ValueError:
            return []

    def ignore_network(self, cidr: str) -> None:
        ig = self._ignored()
        if cidr not in ig:
            self.db.set_setting("ignored_networks", json.dumps(ig + [cidr]))

    def register_local_networks(self, reset_ignored: bool = False) -> List[Dict[str, Any]]:
        """Add this computer's own suitable networks as AUTO discovery networks (real prefix length).
        Networks the person removed stay removed, unless `reset_ignored` (RE-DETECT)."""
        if reset_ignored:
            self.db.set_setting("ignored_networks", "[]")
        have = {n["cidr"] for n in self.db.list_networks()}
        ignored = set(self._ignored())
        added = []
        for itf in network.local_interfaces():
            if not (itf["suitable"] and itf["auto"]) or itf["cidr"] in have or itf["cidr"] in ignored:
                continue
            added.append(self.db.add_network(itf["name"] or itf["cidr"], itf["cidr"], True, "auto"))
            have.add(itf["cidr"])
        self.db.set_setting("networks_detected", "true")
        if added:
            console.add("Detected this computer's network(s): " + ", ".join(n["cidr"] for n in added), "ok")
        return added

    def detected(self) -> List[Dict[str, Any]]:
        have = {n["cidr"]: n for n in self.db.list_networks()}
        out = []
        for itf in network.local_interfaces():
            if itf["kind"] in ("loopback", "invalid"):
                continue
            n = have.get(itf["cidr"])
            out.append({**itf, "configured": n is not None, "network_id": n["id"] if n else None})
        return out

    def _dismissed(self) -> List[str]:
        try:
            return list(json.loads(self.db.get_settings().get("dismissed_network_hints", "[]")))
        except ValueError:
            return []

    def dismiss_offer(self, cidr: str) -> None:
        d = self._dismissed()
        if cidr not in d:
            self.db.set_setting("dismissed_network_hints", json.dumps(d + [cidr]))

    def network_offer(self, ip: str) -> Optional[Dict[str, Any]]:
        """After an Apple TV is found at `ip`: offer to search its network, unless that network is
        already configured or the person said NOT NOW. The prefix is the real one when this
        computer is on that network; otherwise it cannot be known remotely, so a /24 is only
        SUGGESTED (and says so) - the person can edit it."""
        if ":" in ip:
            return None
        for n in self.db.list_networks():
            if network.ip_in(n["cidr"], ip):
                return None
        mask_known, cidr = False, None
        for itf in network.local_interfaces():
            if itf["kind"] not in ("loopback", "invalid", "link-local") and network.ip_in(itf["cidr"], ip):
                mask_known, cidr = True, itf["cidr"]
                break
        if cidr is None:
            cidr = network.suggest_cidr(ip)
        if cidr is None or cidr in self._dismissed():
            return None
        if mask_known:
            msg = (f"An Apple TV was found on network {cidr}. Would you like Apple TV Fleet Controller "
                   "to search this network for other Apple TVs?")
        else:
            msg = (f"An Apple TV was found at {ip}. Its network size cannot be read from here, so "
                   f"{cidr} (a /24) is only a suggestion - change it if your network is different. "
                   "Would you like to search this network for other Apple TVs?")
        return {"ip": ip, "cidr": cidr, "mask_known": mask_known, "message": msg}

    def suggestions(self) -> List[Dict[str, Any]]:
        """Network offers for every fleet device whose network is not configured yet."""
        out: Dict[str, Dict[str, Any]] = {}
        for row in self.db.list_devices():
            o = self.network_offer(row["ip"])
            if o is None:
                continue
            cur = out.setdefault(o["cidr"], {**o, "devices": []})
            cur["devices"].append(row["room_name"])
        return list(out.values())

    def _enabled_networks(self, sources: tuple, only_ids: Optional[List[int]] = None) -> List[Dict[str, Any]]:
        nets = [n for n in self.db.list_networks() if n["enabled"] and n["source"] in sources]
        if only_ids is not None:
            nets = [n for n in self.db.list_networks() if n["id"] in only_ids]
        return nets

    # --------------------------------------------------------------------- FIND --- #
    def start_find(self, network_ids: Optional[List[int]] = None) -> FindJob:
        scope = "selected" if network_ids else "all"
        desc = ("Search of the selected network(s)" if scope == "selected" else
                "Unified discovery: local mDNS, configured and learned networks, known devices")
        return self.jobs.start("find", desc, lambda j: self._run_find(j, network_ids),
                               self._after_find, job_cls=FindJob)  # type: ignore[return-value]

    def _setup(self, job: FindJob, keys: List[str]) -> None:
        for k in keys:
            label, verb = STRATEGY_LABELS[k]
            job.strategies[k] = Strategy(k, label, verb)

    async def _run_find(self, job: FindJob, network_ids: Optional[List[int]]) -> None:
        job.phase = "Finding Apple TVs"
        if network_ids:
            self._setup(job, ["selected_networks"])
            nets = self._enabled_networks((), network_ids)
            runs = [self._guard(job, "selected_networks", self._networks(job, "selected_networks", nets))]
        else:
            self._setup(job, ["local_mdns", "known_networks", "learned_networks", "known_devices"])
            runs = [
                self._guard(job, "local_mdns", self._mdns(job)),
                self._guard(job, "known_networks",
                            self._networks(job, "known_networks", self._enabled_networks(("auto", "manual")))),
                self._guard(job, "learned_networks",
                            self._networks(job, "learned_networks", self._enabled_networks(("learned",)))),
                self._guard(job, "known_devices", self._known(job)),
            ]
        try:
            await asyncio.gather(*runs)
        except asyncio.CancelledError:
            for st in job.strategies.values():
                if st.state in ("running", "pending"):
                    st.state, st.finished = "cancelled", time.monotonic()
            raise
        job.phase = "Finished"
        await self._summarise(job)

    async def _guard(self, job: FindJob, key: str, coro: Any) -> None:
        """One strategy failing never stops the others."""
        st = job.strategies[key]
        try:
            await coro
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.exception("discovery strategy %s failed", key)
            st.state, st.detail = "error", translate_error(exc, "discover")[1]
        finally:
            st.finished = st.finished or time.monotonic()

    # ---- A: local Bonjour / mDNS ------------------------------------------------------- #
    async def _mdns(self, job: FindJob) -> None:
        st = job.strategies["local_mdns"]
        st.state, st.started, st.mdns_seconds = "running", time.monotonic(), float(self.MDNS_SECONDS)
        apple, droid = await asyncio.gather(self.manager.discover(self.MDNS_SECONDS),
                                            self.manager.android.discover_mdns(self.MDNS_SECONDS))
        for desc in apple:
            job.add(candidate_from_desc(desc, "mdns-multicast"), SOURCE_MDNS, "local_mdns")
        for cand in droid:
            job.add(cand, SOURCE_MDNS, "local_mdns")
        st.state, st.finished = "complete", time.monotonic()
        st.detail = f"{len(apple) + len(droid)} found"

    # ---- B / C: scan configured networks with the cross-subnet identification ---------- #
    async def _networks(self, job: FindJob, key: str, nets: List[Dict[str, Any]]) -> None:
        st = job.strategies[key]
        st.started = time.monotonic()
        if not nets:
            st.state, st.detail, st.finished = "skipped", "None configured", time.monotonic()
            return
        st.state, st.total = "running", len(nets)
        settings = ScanSettings.from_settings(self.db.get_settings())
        explicit = key == "selected_networks"
        # every network is listed from the start ("queued"), so the UI can show what is still to come
        for n in nets:
            st.networks.append({"id": n["id"], "name": n["name"], "cidr": n["cidr"], "source": n["source"], "found": 0,
                                "seconds": 0.0, "state": "queued"})
        for i, n in enumerate(nets):
            st.detail = f"{n['cidr']} ({i + 1} of {len(nets)})"
            t0 = time.monotonic()
            row = st.networks[i]
            row["state"] = "running"
            try:
                hosts = network.parse_targets(n["cidr"]).hosts
            except network.TargetError as exc:
                row.update(state="skipped", note=str(exc))
                st.done += 1
                continue
            if len(hosts) > network.MAX_AUTO_HOSTS and not explicit:
                # automatic scans never sweep a huge network; the operator scans it on purpose (Scan now)
                row.update(state="skipped", note=f"{len(hosts):,} addresses - too large for automatic scanning; use Scan now")
                st.done += 1
                continue
            sub = ScanJob(id="sub", kind="range")
            st.sub = sub
            unit = {"id": str(n["id"]), "name": n["name"], "cidr": n["cidr"], "hosts": hosts, "total": len(hosts)}
            await run_range(self.manager, sub, hosts, concurrency=settings.socket_cap, timeout_s=settings.probe_timeout,
                            emit=lambda c: job.add(c, SOURCE_SCAN, key), settings=settings, units=[unit],
                            matcher=lambda c: fleet.match_managed_ex(self.db, c), on_diag=job.diags.append)
            row.update(found=len({c['ip'] for c in sub.found}), seconds=round(time.monotonic() - t0, 1), state="done")
            self.db.update_network(n["id"], last_scanned=now_iso(), last_found=row["found"])
            st.done += 1
        st.sub = None
        st.state, st.finished = "complete", time.monotonic()
        n_found = len(st.found_keys)
        st.detail = f"{n_found} found in {len(nets)} network{'s' if len(nets) != 1 else ''}"

    # ---- D: Apple TVs already in the fleet --------------------------------------------- #
    async def _known(self, job: Optional[FindJob], rows: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        """Direct check of every fleet device. It does NOT depend on rediscovery: each saved address is asked
        through the shared identification engine (its saved service ports are probed too, ping is not needed)."""
        st = job.strategies["known_devices"] if job is not None else None
        rows = [r for r in (self.db.list_devices() if rows is None else rows)
                if r.get("lifecycle", "ACTIVE") == "ACTIVE" and not r.get("simulated")]
        if st is not None:
            st.started = time.monotonic()
        if not rows:
            if st is not None:
                st.state, st.detail, st.finished = "skipped", "No devices in the fleet yet", time.monotonic()
            return {"total": 0, "reachable": 0, "offline": []}
        if st is not None:
            st.state, st.total = "running", len(rows)
        sem = asyncio.Semaphore(32)
        offline: List[str] = []
        changed: List[str] = []
        ok = 0
        engine = self.engine()

        async def check(row: Dict[str, Any]) -> None:
            nonlocal ok
            async with sem:
                live = self.manager.is_live(row["id"])
                rec = None if live else await engine.identify_device(
                    row["ip"], deep=False, trace=False, extra_ports=fleet.service_ports(row), ping_always=False)
            if st is not None:
                st.done += 1
            reachable = live
            if rec is not None:
                ids = {str(i).upper() for i in ((rec.cand or {}).get("all_identifiers") or []) if i}
                ids |= {str((rec.cand or {}).get("identifier") or "").upper()} - {""}
                if (rec.final_classification in (APPLE, GOOGLE) and ids and not (ids & fleet.row_identifiers(row))
                        and not fleet.android_provider.is_pending(row.get("identifier"))):
                    changed.append(row["room_name"])          # a DIFFERENT device answers at the saved address
                else:
                    # identified as the same device, or at least a saved/candidate service port still answers
                    reachable = rec.final_classification in (APPLE, GOOGLE) or any(
                        p in rec.open_ports for p in set(fleet.service_ports(row)) | {7000, 6466, 6467})
            if reachable:
                ok += 1
                fleet.mark_reachable(self.db, row)
                if job is not None:
                    job.add(fleet.candidate_from_row(self.db.get_device(row["id"]) or row), SOURCE_CACHED, "known_devices")
            else:
                offline.append(row["room_name"])
                fleet.mark_missed(self.db, row)

        await asyncio.gather(*(check(r) for r in rows))
        if st is not None:
            st.state, st.finished = "complete", time.monotonic()
            st.detail = f"{ok}/{len(rows)} reachable" + (f" - not answering: {', '.join(sorted(offline))}" if offline else "")
            if changed:
                st.detail += f" - a different device answers at the saved address: {', '.join(sorted(changed))}"
        return {"total": len(rows), "reachable": ok, "offline": offline, "changed": changed}

    # ---- finishing -------------------------------------------------------------------- #
    async def _summarise(self, job: FindJob) -> None:
        by = lambda src: sum(1 for c in job.found if src in c.get("sources", []))  # noqa: E731
        stats = {"mdns_found": by(SOURCE_MDNS), "network_scan_found": by(SOURCE_SCAN),
                 "cached_found": by(SOURCE_CACHED), "total": len(job.found)}
        # help an engineer see WHY local discovery found nothing
        mdns = job.strategies.get("local_mdns")
        if mdns is not None and mdns.state == "complete" and stats["mdns_found"] == 0:
            local = [i["cidr"] for i in network.local_interfaces() if i["suitable"]]
            on_lan = [c for c in job.found if SOURCE_SCAN in c.get("sources", [])
                      and any(network.ip_in(cidr, c["ip"]) for cidr in local)]
            if on_lan:
                mdns.hint = ("Apple TVs on this computer's own network were found by scanning but not by Bonjour: "
                             "multicast is probably being blocked (Windows Firewall, a VPN adapter or switch IGMP "
                             "filtering). Scanning still works.")
                fw = await network.firewall_report()
                if fw.get("applicable"):
                    job.stats["firewall"] = fw
                    if fw.get("status") == "likely_blocking":
                        mdns.hint = fw["summary"]
            elif job.found:
                mdns.hint = ("Nothing answered Bonjour. That is normal for Apple TVs on other (routed) networks; "
                             "they were found by scanning.")
            else:
                mdns.hint = "Nothing answered Bonjour on this computer's network."
        job.stats.update(stats)
        n = len(job.found)
        job.message = (f"{n} device{'s' if n != 1 else ''} found." if n else
                       "No devices found. Check the configured networks (Settings -> Networks) or use ADD BY IP.")
        console.add(f"FIND DEVICES finished: {job.message}", "ok" if n else "warn")

    def apply_findings(self, job: ScanJob) -> None:
        """Fleet matching after ANY scan: record how each fleet device was seen, and follow a device whose stable
        identifier answers at a NEW address (DHCP) by updating its current address. Never creates a duplicate,
        never merges two rows, never touches an address another fleet device holds, and does nothing when the
        stable identifier answered at several addresses at once (ambiguous)."""
        seen: Dict[str, set] = {}
        for dg in getattr(job, "diags", []):
            for rec in dg.records.values():
                ident = ((rec.cand or {}).get("identifier") or "").upper()
                if ident:
                    seen.setdefault(ident, set()).add(rec.ip)
        for c in job.found:
            row = fleet.match_managed(self.db, c)
            if row is None:
                continue
            live = set(c.get("sources", [])) - {SOURCE_CACHED}
            ident_hits = _ids(c) & fleet.row_identifiers(row)
            if (live or not c.get("sources")) and c["ip"] != row["ip"] and ident_hits:
                answering = set().union(*(seen.get(i, set()) for i in ident_hits)) or {c["ip"]}
                holder = self.db.get_by_ip(c["ip"])
                if row["ip"] in answering:
                    pass                                   # it still answers at its saved address: nothing moved
                elif len(answering) > 1:
                    log.info("device %s answers at several addresses %s - address left unchanged", row["room_name"], sorted(answering))
                elif holder is not None and holder["id"] != row["id"]:
                    log.warning("device %s would move to %s but that address belongs to %s", row["room_name"], c["ip"], holder["room_name"])
                    self.db.fleet.audit("device_ip_conflict", row, {"from": row["ip"], "to": c["ip"], "held_by": holder["room_name"]})
                else:
                    log.info("device %s moved %s -> %s", row["room_name"], row["ip"], c["ip"])
                    old_ip = row["ip"]
                    row = self.db.update_device(row["id"], ip=c["ip"]) or row
                    self.db.fleet.audit("device_ip_updated", row, {"from": old_ip, "to": c["ip"], "matched_by": "stable identifier"})
                    console.add(f"Found again at {c['ip']} (was {old_ip})", "ok", row["room_name"])
            if c.get("sources"):
                merged = sorted(set(row.get("discovery_sources") or []) | set(c.get("sources", [])))
                if merged != sorted(row.get("discovery_sources") or []):
                    self.db.update_device(row["id"], discovery_sources=merged)

    def _after_find(self, job: ScanJob) -> None:
        """Record sources on fleet devices, and remember the numbers for the status panel."""
        if not isinstance(job, FindJob):
            return
        self.remember(job)
        if job.state in ("done", "cancelled"):
            self.apply_findings(job)
        self.last_find = {"at": now_iso(), "state": job.state, "seconds": round((job.finished or time.time()) - job.started, 1),
                          "mdns_found": job.stats.get("mdns_found", 0),
                          "network_scan_found": job.stats.get("network_scan_found", 0),
                          "cached_found": job.stats.get("cached_found", 0), "total": job.stats.get("total", len(job.found))}

    # -------------------------------------------------------------- background --- #
    async def background_tick(self, elapsed: float) -> None:
        """Lightweight and periodic: refresh known devices + local mDNS. Never sweeps a network."""
        self._bg_waited += elapsed
        if self._bg_waited < self.BACKGROUND_EVERY:
            return
        self._bg_waited = 0.0
        if self.db.get_settings().get("background_discovery") != "true" or self.jobs.running():
            return
        try:
            await self._known(None)
            found = await self.manager.discover(self.MDNS_SECONDS)
            cands = [candidate_from_desc(d, "mdns-multicast") for d in found]
            cands += await self.manager.android.discover_mdns(self.MDNS_SECONDS)
            for cand in cands:
                cand.setdefault("provider", APPLE_TV)
                if fleet.match_managed(self.db, cand) is None:
                    cand["sources"] = [SOURCE_MDNS]
                    self.pool[cand.get("identifier") or cand["ip"]] = {**cand, "seen": now_iso()}
            self.bg = {"last_run": now_iso(), "error": None}
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self.bg = {"last_run": now_iso(), "error": translate_error(exc, "discover")[1]}
            log.exception("background discovery failed")

    def pool_view(self) -> List[Dict[str, Any]]:
        out = []
        for key, c in list(self.pool.items()):
            if fleet.match_managed(self.db, c) is not None:
                self.pool.pop(key, None)       # added since: no longer "new"
                continue
            out.append({k: v for k, v in c.items() if k != "service_cache"})
        return out

    # ------------------------------------------------------------------- status --- #
    async def status(self, with_firewall: bool = False) -> Dict[str, Any]:
        s = self.db.get_settings()
        mdns = await asyncio.to_thread(network.mdns_socket_check)
        nets = self.db.list_networks()
        enabled = [n for n in nets if n["enabled"]]
        out: Dict[str, Any] = {
            "methods": [
                {"key": "mdns", "label": "Local Bonjour/mDNS", "value": "AVAILABLE" if mdns["available"] else "UNAVAILABLE",
                 "ok": mdns["available"], "detail": mdns["reason"]},
                {"key": "networks", "label": "Known Networks", "value": f"{len(enabled)} configured",
                 "ok": bool(enabled), "detail": ", ".join(n["cidr"] for n in enabled)},
                {"key": "devices", "label": "Known Devices", "value": str(self.db.count_devices()), "ok": True, "detail": ""},
                {"key": "background", "label": "Background Discovery",
                 "value": "ON" if s.get("background_discovery") == "true" else "OFF", "ok": True,
                 "detail": "Refreshes known devices and listens for Bonjour about every 10 minutes. It never sweeps networks."},
            ],
            "last_find": self.last_find,
            "background": {"enabled": s.get("background_discovery") == "true", **self.bg,
                           "new_devices": len(self.pool_view())},
            "suggestions": self.suggestions(),
        }
        if with_firewall:
            out["firewall"] = await network.firewall_report()
        return out

    # --------------------------------------------------------- DISCOVERY TEST ---- #
    def start_test(self) -> ScanJob:
        return self.jobs.start("test", "Discovery diagnostics", self._run_test)

    async def _run_test(self, job: ScanJob) -> None:
        """Time each method on its own, one after another, so the numbers are honest."""
        rows: List[Dict[str, Any]] = job.stats.setdefault("rows", [])
        concurrency, timeout_s = self._scan_params()

        def add(**row: Any) -> None:
            rows.append(row)
            job.done = len(rows)

        job.total, job.phase = 4, "Local mDNS"
        sock = await asyncio.to_thread(network.mdns_socket_check)
        t0 = time.monotonic()
        try:
            found = await self.manager.discover(3)
            add(key="mdns", label="Local mDNS", devices=len(found), seconds=round(time.monotonic() - t0, 1),
                ok=True, note="" if sock["available"] else sock["reason"])
        except Exception as exc:  # noqa: BLE001
            add(key="mdns", label="Local mDNS", devices=0, seconds=round(time.monotonic() - t0, 1), ok=False,
                note=translate_error(exc, "discover")[1])

        tested: set = set()

        async def scan_one(label: str, cidr: str, kind: str) -> None:
            job.phase = f"{kind}: {cidr}"
            t = time.monotonic()
            try:
                hosts = network.parse_targets(cidr).hosts
                sub = ScanJob(id="sub", kind="range")
                await run_range(self.manager, sub, hosts, concurrency=concurrency, timeout_s=timeout_s)
                add(key="scan", label=cidr, kind=kind, devices=len(sub.found), seconds=round(time.monotonic() - t, 1),
                    ok=True, note=label)
            except Exception as exc:  # noqa: BLE001
                add(key="scan", label=cidr, kind=kind, devices=0, seconds=round(time.monotonic() - t, 1), ok=False,
                    note=str(exc))
            tested.add(cidr)

        local = [i for i in network.local_interfaces() if i["suitable"] and i["auto"]]
        for itf in local:
            await scan_one(itf["name"], itf["cidr"], "Local network scan")
        for n in self.db.list_networks():
            if n["enabled"] and n["cidr"] not in tested:
                await scan_one(n["name"], n["cidr"], "Configured network")

        job.phase = "Known devices"
        t = time.monotonic()
        res = await self._known(None)
        add(key="known", label="Known devices", devices=res["reachable"], total=res["total"],
            seconds=round(time.monotonic() - t, 1), ok=res["reachable"] == res["total"],
            note=(f"Not answering: {', '.join(res['offline'])}" if res["offline"] else ""))
        fw = await network.firewall_report()
        if fw.get("applicable"):
            job.stats["firewall"] = fw
        job.phase, job.message = "Finished", "Discovery test finished."
