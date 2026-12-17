"""Builds the fleet-level views (matrix, per-application summaries, per-device view, provisioning targets) from the
stored facts, the account assignments and the live operations. Read-only apart from `record_*`."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Set

from . import catalogue, readiness
from .model import ProvState

PLATFORM_SHORT = {"APPLE_TV": "Apple TV", "ANDROID_TV": "Google TV"}


def _descendants(db, loc_id: int) -> Set[int]:
    with db._conn() as c:
        rows = c.execute("SELECT id, parent_id FROM locations").fetchall()
    kids: Dict[int, List[int]] = {}
    for r in rows:
        kids.setdefault(r["parent_id"], []).append(r["id"])
    out, stack = set(), [loc_id]
    while stack:
        n = stack.pop()
        if n in out:
            continue
        out.add(n)
        stack.extend(kids.get(n, []))
    return out


class ReadinessService:
    def __init__(self, db: Any, live_state=None, favourites=None) -> None:
        self.db = db
        self._live = live_state or (lambda device_id, app_id: None)     # -> None | PROVISIONING | VERIFYING | PARKED
        self._favs = favourites or db.list_favourites

    # ---------------------------------------------------------------- applications in play
    def app_ids(self, include_all: bool = False) -> List[str]:
        s = self.db.appaccounts
        used = {a["app_id"] for a in s.list_accounts()} | {a["app_id"] for a in s.list_assignments()}
        used |= {k[1] for k in s.all_states()}
        used.add("netflix")
        return [a["id"] for a in catalogue.CATALOGUE if include_all or a["id"] in used]

    def _supported(self, app_id: str, provider: str) -> bool:
        return bool(catalogue.target_for(app_id, provider, self._favs()))

    # ---------------------------------------------------------------- one cell
    def cell(self, device: Dict[str, Any], app_id: str, resolver, facts: Optional[Dict[str, Any]], now: Optional[datetime] = None, stale_days: Optional[int] = None) -> Dict[str, Any]:
        exp = resolver.resolve(device, app_id)
        r = readiness.compute(supported=self._supported(app_id, device["provider"]), expected=exp if exp["account_id"] else None,
                              conflict=exp["conflict"], facts=facts, run=self._live(device["id"], app_id), now=now,
                              stale_days=stale_days or self.stale_days())
        f = facts or {}
        return {"app_id": app_id, "device_id": device["id"], **r,
                "expected_account": ({"id": exp["account_id"], "name": exp["account_name"], "source": exp["source"],
                                      "profile": exp["expected_profile"]} if exp["account_id"] else None),
                "conflict": exp["conflict"], "installed": f.get("installed"), "auth_state": f.get("auth_state", "UNKNOWN"),
                "last_verified_at": f.get("last_verified_at"), "last_provisioned_at": f.get("last_provisioned_at"),
                "provisioned_account": f.get("provisioned_account_name"), "last_error": f.get("last_error"),
                "activation_expires_at": f.get("activation_expires_at")}

    def stale_days(self) -> int:
        import time as _t
        c = getattr(self, "_stale_cache", None)
        if c and _t.monotonic() - c[0] < 3:
            return c[1]
        try:
            v = max(1, min(90, int(self.db.get_settings().get("provisioning_stale_days") or readiness.STALE_DAYS)))
        except (TypeError, ValueError):
            v = readiness.STALE_DAYS
        self._stale_cache = (_t.monotonic(), v)
        return v

    # ---------------------------------------------------------------- filters
    def _devices(self, flt: Dict[str, Any]) -> List[Dict[str, Any]]:
        devs = [d for d in self.db.list_devices() if (d.get("lifecycle") or "ACTIVE") == "ACTIVE"]
        if flt.get("group_id"):
            devs = [d for d in devs if int(flt["group_id"]) in d["group_ids"]]
        if flt.get("location_id"):
            ids = _descendants(self.db, int(flt["location_id"]))
            devs = [d for d in devs if d.get("location_id") in ids]
        if flt.get("platform"):
            devs = [d for d in devs if d["provider"] == flt["platform"]]
        if flt.get("device_ids"):
            want = set(flt["device_ids"])
            devs = [d for d in devs if d["id"] in want]
        return devs

    def matrix(self, flt: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        flt = flt or {}
        store = self.db.appaccounts
        apps = [a for a in (flt.get("app_ids") or self.app_ids(bool(flt.get("all_apps"))))]
        resolver = store.resolver()
        states = store.all_states()
        want_states = set(flt.get("states") or [])
        rows = []
        for d in self._devices(flt):
            cells = {a: self.cell(d, a, resolver, states.get((d["id"], a))) for a in apps}
            if flt.get("account_id"):
                cells_match = any((c["expected_account"] or {}).get("id") == int(flt["account_id"]) for c in cells.values())
                if not cells_match:
                    continue
            if want_states and not any(c["state"] in want_states for c in cells.values()):
                continue
            if flt.get("attention") and not any(c["attention"] for c in cells.values()):
                continue
            rows.append({"device_id": d["id"], "name": d["room_name"], "provider": d["provider"], "platform": PLATFORM_SHORT.get(d["provider"], d["provider"]),
                         "location_path": d.get("location_path") or "", "groups": [g["name"] for g in d["groups"]], "cells": cells,
                         "attention": any(c["attention"] for c in cells.values())})
        per_app = {a: self._tally([r["cells"][a] for r in rows]) for a in apps}
        return {"apps": [{"id": a, "name": (catalogue.entry(a) or {"name": a})["name"]} for a in apps], "devices": rows, "summary": per_app,
                "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "legend": {"verified": "READY VERIFIED", "expected": "READY EXPECTED / NEEDS VERIFICATION", "attention": "SIGN-IN / ATTENTION REQUIRED",
                           "none": "NOT INSTALLED / NOT AVAILABLE", "unknown": "UNKNOWN"}}

    @staticmethod
    def _tally(cells: Iterable[Dict[str, Any]]) -> Dict[str, int]:
        t = {"devices": 0, "assigned": 0, "verified": 0, "expected": 0, "attention": 0, "not_installed": 0, "unknown": 0, "provisionable": 0}
        for c in cells:
            t["devices"] += 1
            if c["expected_account"]:
                t["assigned"] += 1
            if c["state"] == "READY_VERIFIED" and not c["stale"]:
                t["verified"] += 1
            elif c["state"] in ("READY_EXPECTED", "READY_VERIFIED"):
                t["expected"] += 1
            if c["attention"]:
                t["attention"] += 1
            if c["state"] == "NOT_INSTALLED":
                t["not_installed"] += 1
            if c["state"] in ("UNKNOWN", "INSTALLED"):
                t["unknown"] += 1
            if c["provisionable"]:
                t["provisionable"] += 1
        return t

    # ---------------------------------------------------------------- applications page
    def applications(self) -> List[Dict[str, Any]]:
        store = self.db.appaccounts
        m = self.matrix({"all_apps": True})
        out = []
        for a in catalogue.CATALOGUE:
            accounts = store.list_accounts(a["id"])
            summary = m["summary"][a["id"]]
            per_acct = []
            for acc in accounts:
                cells = [r["cells"][a["id"]] for r in m["devices"] if (r["cells"][a["id"]]["expected_account"] or {}).get("id") == acc["id"]]
                per_acct.append({"id": acc["id"], "display_name": acc["display_name"], "credentials_configured": acc["credentials_configured"],
                                 **self._tally(cells)})
            out.append({"id": a["id"], "name": a["name"], "ids_verified": a["ids_verified"], "accounts": per_acct, **summary})
        return out

    # ---------------------------------------------------------------- device view
    def device_view(self, device_id: int) -> Optional[Dict[str, Any]]:
        d = self.db.get_device(device_id)
        if d is None:
            return None
        store = self.db.appaccounts
        resolver, states = store.resolver(), store.all_states()
        apps = self.app_ids()
        return {"device_id": device_id, "name": d["room_name"], "provider": d["provider"], "platform": PLATFORM_SHORT.get(d["provider"], d["provider"]),
                "applications": [{**self.cell(d, a, resolver, states.get((device_id, a))), "name": (catalogue.entry(a) or {"name": a})["name"]} for a in apps],
                "history": store.list_history(device_id=device_id, limit=20)}

    # ---------------------------------------------------------------- targets for PROVISION MISSING
    def missing(self, app_id: str, account_id: Optional[int] = None, device_ids: Optional[List[int]] = None) -> List[int]:
        flt: Dict[str, Any] = {"app_ids": [app_id]}
        if device_ids:
            flt["device_ids"] = device_ids
        m = self.matrix(flt)
        out = []
        for r in m["devices"]:
            c = r["cells"][app_id]
            if not c["provisionable"]:
                continue
            if account_id and c["expected_account"]["id"] != account_id:
                continue
            out.append(r["device_id"])
        return out

    # ---------------------------------------------------------------- recording facts (called by the engine / API)
    def record_installed(self, device_id: int, app_id: str, installed: Optional[bool]) -> None:
        self.db.appaccounts.upsert_state(device_id, app_id, installed=installed, installed_checked_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))

    def record_observation(self, device_id: int, app_id: str, auth_state: str, by: str) -> None:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        extra: Dict[str, Any] = {}
        if auth_state == "SIGNED_OUT":
            extra["last_verified_at"] = None
        self.db.appaccounts.upsert_state(device_id, app_id, auth_state=auth_state, auth_observed_at=now, auth_observed_by=by, **extra)

    def record_verified(self, device_id: int, app_id: str, by: str) -> None:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.db.appaccounts.upsert_state(device_id, app_id, auth_state="SIGNED_IN", auth_observed_at=now, auth_observed_by=by,
                                         last_verified_at=now, verified_by=by, last_error=None, installed=True, installed_checked_at=now)
