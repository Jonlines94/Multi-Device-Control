"""Calculated device health, the fleet overview and notification evaluation (0.10.0).

Health is DERIVED from measurable facts - never stored, never guessed:

    MAINTENANCE  the operator put the device in maintenance mode (it stays controllable; no alerts)
    CRITICAL     offline for at least `offline_critical_minutes`
    WARNING      offline, or not seen for `offline_warning_minutes`, or `connection_failure_threshold`
                 consecutive failed commands, or pairing is missing
    UNKNOWN      never seen / imported but not verified
    HEALTHY      none of the above

Thresholds are settings (offline_warning_minutes, offline_critical_minutes, connection_failure_threshold) so
a later release can expose them in the GUI. Provider specific facts are NOT consulted here.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from app.database.db import now_iso

HEALTH_STATES = ("HEALTHY", "WARNING", "CRITICAL", "MAINTENANCE", "UNKNOWN")
# provisioning states that need a person (counted in the overview, raised as notifications)
ATTENTION_PROV = ("REQUIRES_ACTION", "LOGIN_REQUIRED", "RE_PROVISION_REQUIRED", "FAILED", "PROFILE_REQUIRED")


def _parse(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        d = datetime.fromisoformat(ts)
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def minutes_since(ts: Optional[str], now: Optional[datetime] = None) -> Optional[float]:
    d = _parse(ts)
    if d is None:
        return None
    return max(0.0, ((now or datetime.now(timezone.utc)) - d).total_seconds() / 60.0)


def ago(ts: Optional[str], now: Optional[datetime] = None, prefix: str = "") -> str:
    """'Seen 17 minutes ago' - human text for a stored timestamp ('UNKNOWN' when there is none)."""
    m = minutes_since(ts, now)
    if m is None:
        return "UNKNOWN"
    if m < 1:
        text = "just now"
    elif m < 60:
        n = int(m)
        text = f"{n} minute{'s' if n != 1 else ''} ago"
    elif m < 60 * 24:
        n = int(m // 60)
        text = f"{n} hour{'s' if n != 1 else ''} ago"
    else:
        n = int(m // (60 * 24))
        text = f"{n} day{'s' if n != 1 else ''} ago"
    return f"{prefix} {text}".strip()


def _int(settings: Dict[str, str], key: str, default: int) -> int:
    try:
        return max(1, int(settings.get(key, default)))
    except (TypeError, ValueError):
        return default


def calculate_health(row: Dict[str, Any], settings: Dict[str, str], failures: int = 0,
                     now: Optional[datetime] = None) -> Dict[str, Any]:
    """-> {state, reasons[], seen_text}. Pure function of the row, the settings and the failure count."""
    warn_m = _int(settings, "offline_warning_minutes", 10)
    crit_m = _int(settings, "offline_critical_minutes", 60)
    fail_n = _int(settings, "connection_failure_threshold", 3)
    reasons: List[str] = []
    seen = ago(row.get("last_seen"), now, "Seen")
    if row.get("lifecycle", "ACTIVE") != "ACTIVE":
        return {"state": "UNKNOWN", "reasons": [row.get("lifecycle", "").title()], "seen_text": seen}
    if (row.get("maintenance") or {}).get("enabled"):
        return {"state": "MAINTENANCE", "reasons": ["In maintenance"], "seen_text": seen}
    state = "HEALTHY"
    since = minutes_since(row.get("last_seen"), now)
    status = row.get("status")
    if row.get("verification") == "UNVERIFIED":
        return {"state": "UNKNOWN", "reasons": ["Imported - not verified yet"], "seen_text": seen}
    if status == "offline":
        if since is not None and since >= crit_m:
            state = "CRITICAL"
            reasons.append(f"Offline for {int(since)} minutes")
        else:
            state = "WARNING"
            reasons.append("Offline")
    elif status != "online":
        if since is None:
            return {"state": "UNKNOWN", "reasons": ["Never seen"], "seen_text": seen}
        state = "WARNING"
        reasons.append("Status unknown")
    elif since is not None and since >= warn_m:
        state = "WARNING"
        reasons.append(f"Not seen for {int(since)} minutes")
    if failures >= fail_n:
        state = "WARNING" if state == "HEALTHY" else state
        reasons.append(f"{failures} failed commands in a row")
    if row.get("paired") is False or (row.get("net_state") in ("reachable", "identified")
                                      and row.get("paired") is not True):
        if state == "HEALTHY":
            state = "WARNING"
        reasons.append("Pairing missing")
    return {"state": state, "reasons": reasons, "seen_text": seen}


# 0.10.3: set at start-up (fleet.install_hooks). Maps a fleet row of a provider that has its own pairing model
# to the provider's authoritative pairing state; the stored `companion_paired` flag is then only a cache.
PAIRING_RESOLVER = None


def apply_pairing(rows: List[Dict[str, Any]]) -> None:
    if PAIRING_RESOLVER is None:
        return
    for r in rows:
        try:
            st = PAIRING_RESOLVER(r)
        except Exception:  # noqa: BLE001 - never let a state calculation break a list
            continue
        if st is None:
            continue
        r["pairing_state"], r["pairing_label"], r["pairing_detail"] = st["state"], st["label"], st["detail"]
        r["paired"] = r["companion_paired"] = bool(st["paired"])
        r["readiness"] = st.get("readiness")
        if r.get("capabilities") and st.get("readiness"):
            blocked = st["readiness"]["blocked_by"]
            r["capabilities"] = {k: {**v, "available": (not blocked) or not v.get("supported"),
                                     "availability": ("NOT SUPPORTED" if not v.get("supported") else
                                                      ("AVAILABLE" if not blocked else f"BLOCKED - {blocked}"))}
                                 for k, v in r["capabilities"].items()}


def annotate_health(db, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Attach `health`, `seen_text` and last-activity texts to every row (one settings read, one metrics read)."""
    apply_pairing(rows)
    settings = db.get_settings()
    fails = db.fleet.failure_counts()
    now = datetime.now(timezone.utc)
    for r in rows:
        r["health"] = calculate_health(r, settings, fails.get(r["id"], 0), now)
        r["last_command_text"] = ago(r.get("last_command_at"), now)
        r["last_connected_text"] = ago(r.get("last_connected"), now)
    return rows


# --------------------------------- overview --------------------------------- #
def _readiness_totals(db) -> Dict[str, int]:
    """Streaming-account totals across every application in use (assigned / verified / expected / attention)."""
    try:
        from app.provisioning.readiness_service import ReadinessService
        sm = ReadinessService(db).matrix({})["summary"]
    except Exception:  # noqa: BLE001
        return {"assigned": 0, "verified": 0, "expected": 0, "attention": 0}
    return {k: sum(v[k] for v in sm.values()) for k in ("assigned", "verified", "expected", "attention")}


def fleet_overview(db) -> Dict[str, Any]:
    rows = annotate_health(db, [r for r in db.list_devices() if r["lifecycle"] == "ACTIVE"])
    health = {k: 0 for k in HEALTH_STATES}
    for r in rows:
        health[r["health"]["state"]] += 1
    maint = health["MAINTENANCE"]
    online = sum(1 for r in rows if r["status"] == "online" and not r["maintenance"]["enabled"])
    offline = sum(1 for r in rows if r["status"] == "offline" and not r["maintenance"]["enabled"])
    platforms: Dict[str, Dict[str, int]] = {}
    for r in rows:
        p = platforms.setdefault(r["provider"], {"label": r["platform_label"], "total": 0, "online": 0, "offline": 0})
        p["total"] += 1
        p["online"] += r["status"] == "online"
        p["offline"] += r["status"] == "offline"
    prov: Dict[str, int] = {}
    ids = {r["id"] for r in rows}
    with db._conn() as c:
        for x in c.execute("SELECT device_id, state FROM provisioning_status"):
            if x["device_id"] in ids:
                prov[x["state"]] = prov.get(x["state"], 0) + 1
    needs = [r for r in rows if r["health"]["state"] in ("CRITICAL", "WARNING")]
    needs.sort(key=lambda r: (r["health"]["state"] != "CRITICAL", r["room_name"].lower()))
    notes = db.fleet.list_notifications(unread_only=True, limit=8)
    return {
        "devices": len(rows), "online": online, "offline": offline, "maintenance": maint,
        "requires_attention": len(needs), "health": health,
        "commissioned": sum(1 for r in rows if r["commission_status"] == "COMMISSIONED"),
        "not_commissioned": sum(1 for r in rows if r["commission_status"] != "COMMISSIONED"),
        "unassigned_location": sum(1 for r in rows if not r["location_id"]),
        "platforms": platforms,
        "app_readiness": _readiness_totals(db),
        "provisioning": {"counts": prov,
                         "attention": sum(prov.get(k, 0) for k in ATTENTION_PROV)},
        "recent_issues": [{"id": r["id"], "name": r["room_name"], "state": r["health"]["state"],
                           "reasons": r["health"]["reasons"], "seen_text": r["health"]["seen_text"],
                           "location": r["location_path"], "platform": r["platform"]} for r in needs[:12]],
        "notifications": notes["notifications"], "unread_notifications": notes["unread"],
        "generated_at": now_iso(),
    }


# ------------------------- notification evaluation -------------------------- #
def evaluate_notifications(db, readiness=None) -> int:
    """Raise / resolve notifications from the CURRENT state. Idempotent and deduplicated: calling it every
    refresh never produces a second copy of the same condition. Returns the number of open conditions."""
    f = db.fleet
    rows = annotate_health(db, [r for r in db.list_devices() if r["lifecycle"] == "ACTIVE"])
    open_n = 0
    for r in rows:
        key = f"offline:{r['id']}"
        st = r["health"]["state"]
        if st in ("WARNING", "CRITICAL") and r["status"] == "offline":
            f.notify(key, "DEVICE_OFFLINE", f"{r['room_name']} is offline",
                     r["health"]["seen_text"], "error" if st == "CRITICAL" else "warn", r["id"])
            open_n += 1
        else:
            f.resolve_notification(key)
    with db._conn() as c:
        prov = c.execute("SELECT device_id, app_id, state FROM provisioning_status").fetchall()
    by_id = {r["id"]: r for r in rows}
    live_keys = set()
    for p in prov:
        d = by_id.get(p["device_id"])
        key = f"prov:{p['device_id']}:{p['app_id']}"
        if d and p["state"] in ATTENTION_PROV and not d["maintenance"]["enabled"]:
            live_keys.add(key)
            f.notify(key, "PROVISIONING_REQUIRES_ACTION", f"{d['room_name']}: provisioning needs attention",
                     f"{p['app_id']} - {p['state'].replace('_', ' ').title()}", "warn", d["id"])
            open_n += 1
        else:
            f.resolve_notification(key)
    return open_n + _evaluate_application_attention(db, readiness)


def _evaluate_application_attention(db, readiness=None) -> int:
    """Streaming-account readiness. Low noise: ONE summary notification ("N devices require streaming account attention")
    plus one per device only when an activation code has run out. A device in maintenance never raises one. Everything
    resolves itself when the cell is back to READY / NOT_INSTALLED / UNKNOWN."""
    f = db.fleet
    try:
        if readiness is None:
            from app.provisioning.readiness_service import ReadinessService
            readiness = ReadinessService(db)
        m = readiness.matrix({})
    except Exception:  # noqa: BLE001 - a readiness bug must never stop the other notifications
        return 0
    open_n, needing = 0, []
    expired_keys = set()
    now = datetime.now(timezone.utc)
    for r in m["devices"]:
        dev = db.get_device(r["device_id"])
        if dev is None or (dev.get("maintenance") or {}).get("enabled") or dev.get("maintenance_enabled"):
            continue
        bad = [(a, c) for a, c in r["cells"].items() if c["attention"] and c.get("expected_account") and c["state"] != "NOT_INSTALLED"]
        if bad:
            needing.append(r["name"])
        for a, c in r["cells"].items():
            exp = c.get("activation_expires_at")
            if c["state"] == "ACTIVATION_REQUIRED" and exp:
                try:
                    dt = datetime.fromisoformat(exp)
                    dt = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
                except ValueError:
                    continue
                if dt < now:
                    key = f"appact:{r['device_id']}:{a}"
                    expired_keys.add(key)
                    f.notify(key, "ACTIVATION_EXPIRED", f"{r['name']}: activation code expired",
                             f"{a.title()} needs a new activation code", "warn", r["device_id"])
                    open_n += 1
    for r in m["devices"]:
        for a in r["cells"]:
            k = f"appact:{r['device_id']}:{a}"
            if k not in expired_keys:
                f.resolve_notification(k)
    if needing:
        n = len(needing)
        f.notify("appready:summary", "STREAMING_ACCOUNTS_ATTENTION", f"{n} device{'s' if n != 1 else ''} require streaming account attention",
                 "Open Applications > Readiness and choose Needs Attention", "warn", None)
        open_n += 1
    else:
        f.resolve_notification("appready:summary")
    return open_n
