"""Device onboarding: scan jobs (auto / IP range / configured networks) and networks."""
from __future__ import annotations

import ipaddress
from typing import Any, Dict, List

from fastapi import APIRouter, Request

from app import config
from app.api.deps import ApiError, db_of, discovery_of, jobs_of, manager_of
from app.database.db import now_iso
from app.models.schemas import (
    DiscoverRequest,
    NetworkRequest,
    NetworkUpdateRequest,
    ScanNetworksRequest,
    TargetRequest,
)
from app.services import network
from app.services import fleet as fleet_service
from app.services.fleet import annotate, split_managed
from app.services.identify import ScanSettings
from app.services.onboarding import ScanJob, run_auto, run_range

router = APIRouter(prefix="/api")

MIN_PREFIX = 16  # a configured network may be at most a /16


def _scan_params(request: Request) -> tuple[int, float]:
    s = db_of(request).get_settings()
    return int(s["scan_concurrency"]), int(s["scan_timeout_ms"]) / 1000.0


def _job_view(request: Request, job: ScanJob, since: int = 0) -> Dict[str, Any]:
    db = db_of(request)
    d = job.to_dict(since)
    d["found"] = [annotate(db, c) for c in d["found"]]
    d["counts"] = split_managed(d["found"])      # new / already managed (the default view hides the latter)
    return d


def _start(request: Request, kind: str, description: str, runner, on_done=None) -> ScanJob:
    try:
        return jobs_of(request).start(kind, description, runner, on_done)
    except RuntimeError:
        raise ApiError(429, "TOO_MANY_SCANS", "TOO MANY SCANS RUNNING - WAIT OR CANCEL ONE") from None


def _require_confirmation(count: int, confirmed: bool, request: Request) -> None:
    """Scanning more than MAX_AUTO_HOSTS addresses at once is allowed, but only on purpose (0.10.1)."""
    if count > network.MAX_AUTO_HOSTS and not confirmed:
        concurrency, timeout_s = _scan_params(request)
        est = network.estimate_scan_seconds(count, concurrency, int(timeout_s * 1000))
        raise ApiError(409, "CONFIRM_LARGE_SCAN",
                       f"THIS SCANS {count:,} ADDRESSES (ABOUT {est // 60 + 1} MINUTE(S)). CONFIRM TO CONTINUE.",
                       extra={"hosts": count, "estimate_seconds": est, "limit": network.MAX_AUTO_HOSTS})


def _engine_args(request: Request) -> Dict[str, Any]:
    db = db_of(request)
    return {"settings": ScanSettings.from_settings(db.get_settings()),
            "matcher": lambda c: fleet_service.match_managed_ex(db, c)}


def _preview(text: str, request: Request) -> Dict[str, Any]:
    concurrency, timeout_s = _scan_params(request)
    try:
        t = network.parse_targets(text)
    except network.TargetError as exc:
        return {"ok": False, "message": str(exc)}
    est = network.estimate_scan_seconds(t.count, concurrency, int(timeout_s * 1000))
    out = {"ok": True, "count": t.count, "description": t.description, "estimate_seconds": est,
           "has_ipv6": t.has_ipv6, "warning": None}
    if t.count > 1024:
        out["warning"] = (f"{t.count:,} addresses can take up to about {est // 60 + 1} minute(s). "
                          "You can cancel at any time.")
    return out


# ------------------------------------------------------------------ helpers ---- #
@router.get("/network/hint")
async def network_hint():
    """A starting point for the IP range box. A suggestion only - never assumed."""
    ip = network.local_address_hint()
    return {"local_ip": ip, "suggested_cidr": network.suggest_cidr(ip)}


@router.post("/targets/preview")
async def targets_preview(body: TargetRequest, request: Request):
    return _preview(body.target, request)


# ------------------------------------------------------------------ scan jobs --- #
@router.post("/scan/auto")
async def scan_auto(body: DiscoverRequest, request: Request):
    """SCAN NETWORK: multicast mDNS discovery as a cancellable job."""
    manager = manager_of(request)
    job = _start(request, "auto", "Automatic discovery (multicast mDNS)",
                 lambda j: run_auto(manager, j, body.timeout))
    return {"job": _job_view(request, job)}


@router.post("/scan/range")
async def scan_range(body: TargetRequest, request: Request):
    """SCAN IP RANGE: single IP, 'a - b', 'a-b', CIDR or a list."""
    try:
        t = network.parse_targets(body.target)
    except network.TargetError as exc:
        raise ApiError(422, "BAD_RANGE", str(exc).upper()) from exc
    _require_confirmation(t.count, body.confirm_large, request)
    manager = manager_of(request)
    concurrency, timeout_s = _scan_params(request)
    args = _engine_args(request)
    dm = discovery_of(request)
    unit = {"id": "range", "name": "IP range", "cidr": t.description, "hosts": t.hosts, "total": t.count}
    job = _start(request, "range", t.description,
                 lambda j: run_range(manager, j, t.hosts, concurrency=concurrency, timeout_s=timeout_s, units=[unit], **args),
                 lambda j: (dm.remember(j), j.state in ("done", "cancelled") and dm.apply_findings(j)))
    return {"job": _job_view(request, job)}


@router.post("/scan/networks")
async def scan_networks(body: ScanNetworksRequest, request: Request):
    """SCAN CONFIGURED NETWORKS: every enabled network (or the ones chosen)."""
    db = db_of(request)
    nets = [n for n in db.list_networks()
            if (n["id"] in body.network_ids if body.network_ids else n["enabled"])]
    if not nets:
        raise ApiError(422, "NO_NETWORKS", "NO ENABLED NETWORKS - ADD ONE IN SETTINGS OR ON THE DISCOVERY PAGE")
    hosts: List[str] = []
    seen = set()
    units: List[Dict[str, Any]] = []
    for n in nets:
        part = network.parse_targets(n["cidr"]).hosts
        units.append({"id": str(n["id"]), "name": n["name"], "cidr": n["cidr"], "hosts": part, "total": len(part)})
        for h in part:
            if h not in seen:
                seen.add(h)
                hosts.append(h)
    if len(hosts) > config.MAX_SCAN_HOSTS:
        raise ApiError(422, "BAD_RANGE", f"THE SELECTED NETWORKS HOLD TOO MANY ADDRESSES (LIMIT {config.MAX_SCAN_HOSTS:,})")
    _require_confirmation(len(hosts), body.confirm_large, request)
    manager = manager_of(request)
    concurrency, timeout_s = _scan_params(request)
    args = _engine_args(request)
    dm = discovery_of(request)

    def done(job: ScanJob) -> None:
        dm.remember(job)
        if job.state in ("done", "cancelled"):
            dm.apply_findings(job)
        if job.state != "done":
            return
        for u in units:                       # each network keeps its OWN result (overlapping networks are not merged)
            addrs = set(u["hosts"])
            db.update_network(int(u["id"]), last_scanned=now_iso(),
                              last_found=sum(1 for c in job.found if c["ip"] in addrs))

    desc = f"{len(nets)} network(s): " + ", ".join(n["cidr"] for n in nets)
    job = _start(request, "networks", desc,
                 lambda j: run_range(manager, j, hosts, concurrency=concurrency, timeout_s=timeout_s, units=units, **args), done)
    return {"job": _job_view(request, job)}


@router.get("/scan")
async def list_scans(request: Request):
    jobs = sorted(jobs_of(request).jobs.values(), key=lambda j: j.started, reverse=True)
    return {"jobs": [{**j.to_dict(len(j.found)), "found": []} for j in jobs]}


@router.get("/scan/{job_id}")
async def get_scan(job_id: str, request: Request, since: int = 0):
    job = jobs_of(request).get(job_id)
    if job is None:
        raise ApiError(404, "NOT_FOUND", "SCAN NOT FOUND")
    return {"job": _job_view(request, job, max(0, since))}


@router.post("/scan/{job_id}/cancel")
async def cancel_scan(job_id: str, request: Request):
    job = jobs_of(request).cancel(job_id)
    if job is None:
        raise ApiError(404, "NOT_FOUND", "SCAN NOT FOUND")
    if job.task is not None:  # let the cancellation settle so the reply shows the final state
        import asyncio
        await asyncio.wait({job.task}, timeout=2)
    return {"job": _job_view(request, job)}


# ------------------------------------------------------------------ networks ---- #
def _clean_cidr(text: str) -> str:
    try:
        net = ipaddress.ip_network(text.strip(), strict=False)
    except ValueError:
        raise ApiError(422, "BAD_NETWORK", "NOT A VALID NETWORK - USE CIDR SUCH AS 192.168.10.0/24") from None
    if net.version != 4:
        raise ApiError(422, "BAD_NETWORK", "ONLY IPV4 NETWORKS CAN BE SCANNED")
    if net.prefixlen < MIN_PREFIX:
        raise ApiError(422, "BAD_NETWORK", f"NETWORK TOO LARGE - USE /{MIN_PREFIX} OR SMALLER")
    return str(net)


def _net_view(n: Dict[str, Any], request: Request) -> Dict[str, Any]:
    concurrency, timeout_s = _scan_params(request)
    count = ipaddress.ip_network(n["cidr"]).num_addresses
    count = count - 2 if count > 2 else count
    return {**n, "hosts": count,
            "estimate_seconds": network.estimate_scan_seconds(count, concurrency, int(timeout_s * 1000))}


@router.get("/networks")
async def list_networks(request: Request):
    return {"networks": [_net_view(n, request) for n in db_of(request).list_networks()]}


@router.post("/networks")
async def add_network(body: NetworkRequest, request: Request):
    db = db_of(request)
    cidr = _clean_cidr(body.cidr)
    if any(n["cidr"] == cidr for n in db.list_networks()):
        raise ApiError(409, "DUPLICATE", "THAT NETWORK IS ALREADY CONFIGURED")
    n = db.add_network(" ".join(body.name.split()), cidr, body.enabled, body.source)
    return {"network": _net_view(n, request)}


@router.patch("/networks/{network_id}")
async def update_network(network_id: int, body: NetworkUpdateRequest, request: Request):
    db = db_of(request)
    if db.get_network(network_id) is None:
        raise ApiError(404, "NOT_FOUND", "NETWORK NOT FOUND")
    fields: Dict[str, Any] = {}
    if body.name is not None:
        fields["name"] = " ".join(body.name.split())
    if body.cidr is not None:
        cidr = _clean_cidr(body.cidr)
        if any(n["cidr"] == cidr and n["id"] != network_id for n in db.list_networks()):
            raise ApiError(409, "DUPLICATE", "THAT NETWORK IS ALREADY CONFIGURED")
        fields["cidr"] = cidr
        fields["last_scanned"], fields["last_found"] = None, None
    if body.enabled is not None:
        fields["enabled"] = body.enabled
    return {"network": _net_view(db.update_network(network_id, **fields), request)}


@router.delete("/networks/{network_id}")
async def delete_network(network_id: int, request: Request):
    db = db_of(request)
    n = db.get_network(network_id)
    if n is None or not db.delete_network(network_id):
        raise ApiError(404, "NOT_FOUND", "NETWORK NOT FOUND")
    if n["source"] == "auto":   # the person removed a detected network: do not silently re-add it
        discovery_of(request).ignore_network(n["cidr"])
    return {"removed": True}
