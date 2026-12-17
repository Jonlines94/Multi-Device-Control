"""FIND APPLE TVs (DiscoveryManager), discovery status / diagnostics and the networks it searches."""
from __future__ import annotations

import re
from typing import Any, Dict, List

from fastapi import APIRouter, Request

from app.api.deps import ApiError, db_of, discovery_of
from app.api.onboarding import _job_view, _net_view, _require_confirmation
from app.models.schemas import DismissOfferRequest, FindRequest, TestIpRequest, TestIpsRequest
from app.services import network
from app.services.identify import INVALID_ADDRESS, combine_summaries

router = APIRouter(prefix="/api")


def _start(request: Request, fn):
    try:
        return fn()
    except RuntimeError:
        raise ApiError(429, "TOO_MANY_SCANS", "TOO MANY SCANS RUNNING - WAIT OR CANCEL ONE") from None


@router.post("/find")
async def find_apple_tvs(body: FindRequest, request: Request):
    """FIND APPLE TVs: every discovery strategy at once, as one cancellable job.
    Poll GET /api/scan/{id}; cancel with POST /api/scan/{id}/cancel. Adds nothing to the fleet."""
    dm, db = discovery_of(request), db_of(request)
    if body.network_ids is not None:
        known = {n["id"] for n in db.list_networks()}
        ids = [i for i in body.network_ids if i in known]
        if not ids:
            raise ApiError(422, "NO_NETWORKS", "THAT NETWORK DOES NOT EXIST")
        sizes = [len(network.parse_targets(n["cidr"]).hosts) for n in db.list_networks() if n["id"] in ids]
        _require_confirmation(sum(sizes), body.confirm_large, request)
        job = _start(request, lambda: dm.start_find(ids))
    else:
        job = _start(request, lambda: dm.start_find(None))
    return {"job": _job_view(request, job)}


@router.get("/discovery/status")
async def discovery_status(request: Request, firewall: bool = False):
    return await discovery_of(request).status(with_firewall=firewall)


@router.post("/discovery/test")
async def discovery_test(request: Request):
    """DISCOVERY TEST: times local mDNS, each local/configured network and the known-device
    refresh, one after another. Poll GET /api/scan/{id}; rows are in job.stats.rows."""
    job = _start(request, lambda: discovery_of(request).start_test())
    return {"job": _job_view(request, job)}


@router.get("/networks/detected")
async def networks_detected(request: Request):
    """This computer's own IPv4 networks, with the real prefix length and why each is (not) used."""
    return {"interfaces": discovery_of(request).detected()}


@router.post("/networks/detect")
async def networks_detect(request: Request):
    """RE-DETECT: add this computer's suitable networks as AUTO discovery networks."""
    dm = discovery_of(request)
    added = dm.register_local_networks(reset_ignored=True)
    return {"added": [_net_view(n, request) for n in added], "interfaces": dm.detected()}


@router.get("/networks/suggestions")
async def network_suggestions(request: Request):
    """Networks where fleet Apple TVs live that are not searched yet (the 'learn this network' offers)."""
    return {"suggestions": discovery_of(request).suggestions()}


@router.post("/networks/suggestions/dismiss")
async def dismiss_suggestion(body: DismissOfferRequest, request: Request):
    discovery_of(request).dismiss_offer(body.cidr)
    return {"dismissed": True}


# ---------------------------------------------------------------- 0.10.1: identification diagnostics --- #
MAX_TEST_IPS = 64


@router.post("/discovery/test-ip")
async def discovery_test_ip(body: TestIpRequest, request: Request):
    """TEST IP: run the shared identification engine against ONE address and show every stage -
    network (ping + each port), Apple TV, Android TV, fleet match, final result and WHY.
    Read-only: nothing is added to the fleet, paired or changed."""
    try:
        ip = network.parse_single(body.ip)
    except network.TargetError as exc:
        raise ApiError(422, "BAD_REQUEST", str(exc).upper()) from exc
    engine = discovery_of(request).engine()
    rec = await engine.identify_device(ip)
    return {"report": engine.report(rec)}


@router.post("/discovery/test-ips")
async def discovery_test_ips(body: TestIpsRequest, request: Request):
    """KNOWN-IP COMPARISON: the same engine against several addresses; one comparison row per address.
    Invalid entries are listed (INVALID_ADDRESS), never dropped silently."""
    tokens = [t for t in re.split(r"[\s,;]+", body.ips.strip()) if t]
    if not tokens:
        raise ApiError(422, "BAD_REQUEST", "ENTER AT LEAST ONE IP ADDRESS")
    if len(tokens) > MAX_TEST_IPS:
        raise ApiError(422, "BAD_REQUEST", f"TEST AT MOST {MAX_TEST_IPS} ADDRESSES AT A TIME")
    good: List[str] = []
    bad: Dict[str, str] = {}
    for t in dict.fromkeys(tokens):
        try:
            good.append(network.parse_single(t))
        except network.TargetError as exc:
            bad[t] = str(exc)
    engine = discovery_of(request).engine()
    results = await engine.compare(good)
    by_ip = {r["ip"]: r for r in results}
    rows: List[Dict[str, Any]] = []
    for t in dict.fromkeys(tokens):
        if t in bad:
            rows.append({"ip": t, "final_result": "UNKNOWN_HOST", "final_label": "UNKNOWN HOST",
                         "reason_not_shown": INVALID_ADDRESS, "reason_detail": bad[t], "why": [bad[t]],
                         "network": {"ping": "NOT_RUN", "ports": []}, "apple_tv": {}, "android_tv": {}, "fleet": {}})
        else:
            rows.append(by_ip[network.parse_single(t)])
    return {"rows": rows, "tested": len(good), "invalid": len(bad)}


@router.get("/discovery/diagnostics")
async def discovery_diagnostics(request: Request, job: str = "", view: str = "all", q: str = "",
                                limit: int = 500, offset: int = 0):
    """DISCOVERY -> DIAGNOSTICS: the per-address record of a scan (default: the newest one):
    ip, scan_started, ping_result, ports_tested, open_ports, provider_probe_attempted / _result, duration_ms,
    final_classification, reason_not_shown - plus the SCAN COMPLETE summary per network and overall.
    view = all | responding | unknown | not_shown | apple | google | managed | silent."""
    dm = discovery_of(request)
    diags = dm.diags_for(job or None)
    if not diags:
        return {"available": False, "message": "No scan has run yet in this session. Run FIND DEVICES or a range scan first.",
                "rows": [], "rows_total": 0, "networks": [], "summary": None, "scans": 0}
    limit, offset = max(1, min(limit, 2000)), max(0, offset)
    rows: List[Dict[str, Any]] = []
    for dg in diags:
        rows.extend(dg.rows(view, limit=100000, q=q)[0])
    rows.sort(key=lambda r: tuple(int(x) for x in r["ip"].split(".")) if ":" not in r["ip"] else (999,))
    total = len(rows)
    nets = [s for dg in diags for s in dg.unit_summaries()]
    return {"available": True, "scans": len(diags), "view": view, "rows": rows[offset:offset + limit], "rows_total": total,
            "networks": nets, "summary": combine_summaries(nets), "live": diags[-1].live(),
            "settings": diags[-1].settings,
            "truncated": any(dg.dropped_silent for dg in diags),
            "state": "running" if any(dg.state == "running" for dg in diags) else diags[-1].state}
