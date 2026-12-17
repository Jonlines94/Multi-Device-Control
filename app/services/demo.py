"""Demo / developer mode data (0.10.0). Only ever runs when the process was started with --demo (separate,
ephemeral data directory). Every simulated device is flagged three ways so it cannot be mistaken for hardware:
identifier prefix SIM-, name suffix, and provider_data.simulated - and the GUI shows a permanent banner and badge."""
from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from app import config
from app.database.db import now_iso

STATES = ("online", "offline", "warning", "maintenance", "provisioning_required")
DEFAULT_MIX = {"online": 0.7, "offline": 0.08, "warning": 0.1, "maintenance": 0.06, "provisioning_required": 0.06}


class DemoRefused(Exception):
    pass


def require_demo() -> None:
    if not config.DEMO_MODE:
        raise DemoRefused("DEMO MODE IS OFF - START THE CONTROLLER WITH --demo")


def _ago(minutes: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat(timespec="seconds")


def populate(db, count: int = 30, mix: Optional[Dict[str, float]] = None, seed: int = 7) -> Dict[str, Any]:
    require_demo()
    rnd = random.Random(seed)
    mix = {k: v for k, v in (mix or DEFAULT_MIX).items() if k in STATES and v > 0} or DEFAULT_MIX
    states = list(mix)
    weights = [mix[s] for s in states]
    f = db.fleet
    with db._conn() as c:
        site = f.default_site_id(c)
    decks = {}
    for i, deck in enumerate(("Deck 1", "Deck 2", "Deck 3", "Deck 4")):
        decks[deck] = f.create_location(deck, type="DECK", site_id=site)["id"] if not _loc(db, deck) else _loc(db, deck)
    tags = [f.ensure_tag(t) for t in ("Guest", "Crew", "Needs review")]
    start = db.count_devices()
    made = 0
    for n in range(start, start + count):
        idx = n - start
        # the first devices cycle through every requested state so a small demo always shows all of them
        state = states[idx] if idx < len(states) else rnd.choices(states, weights)[0]
        provider = "ANDROID_TV" if n % 3 == 0 else "APPLE_TV"
        ident = f"SIM-{n:05d}"
        if db.get_by_identifier(ident):
            continue
        deck = list(decks)[n % len(decks)]
        cabin = f"Cabin {n % 40 + 1}"
        loc = _child(db, decks[deck], cabin)
        row = db.add_device(
            identifier=ident, room_name=f"SIMULATED {cabin} TV {n}", ip=f"10.250.{n // 250}.{n % 250 + 1}",
            atv_name=f"SIM {n}", model="Simulated Apple TV 4K" if provider == "APPLE_TV" else "Simulated Google TV",
            tvos_version="SIM 1.0", companion_paired=state != "provisioning_required" or True,
            provider=provider, provider_data={"simulated": True, "sim_state": "offline" if state == "offline" else "online"},
            protocols=[], net_state="controllable")
        fields: Dict[str, Any] = dict(location_id=loc, location=f"{deck} / {cabin}", serial=f"SIM{n:07d}",
                                     mac=f"02:00:00:{(n >> 16) & 255:02x}:{(n >> 8) & 255:02x}:{n & 255:02x}",
                                     hostname=f"sim-{n}", commission_status="COMMISSIONED", verification="VERIFIED",
                                     commission_date=_ago(60 * 24 * 3))
        if state == "offline":
            fields.update(status="offline", last_seen=_ago(rnd.choice((5, 45, 180, 1500))), net_state="unreachable")
        elif state == "warning":
            fields.update(status="online", last_seen=_ago(rnd.choice((15, 25))))
        else:
            fields.update(status="online", last_seen=_ago(rnd.random() * 2), last_connected=_ago(rnd.random() * 30))
        if state == "maintenance":
            fields.update(maintenance_enabled=1, maintenance_reason="Simulated maintenance",
                          maintenance_started_at=now_iso())
        db.update_device(row["id"], **fields)
        f.tag_devices([tags[n % len(tags)]], [row["id"]])
        if state == "provisioning_required":
            db.set_prov_status(row["id"], "com.netflix.Netflix", "REQUIRES_ACTION", note="Simulated")
        made += 1
    return {"created": made, "total": db.count_devices()}


def _loc(db, name: str) -> Optional[int]:
    with db._conn() as c:
        r = c.execute("SELECT id FROM locations WHERE parent_id IS NULL AND name=? COLLATE NOCASE", (name,)).fetchone()
        return r["id"] if r else None


def _child(db, parent: int, name: str) -> int:
    with db._conn() as c:
        r = c.execute("SELECT id FROM locations WHERE parent_id=? AND name=? COLLATE NOCASE", (parent, name)).fetchone()
    return r["id"] if r else db.fleet.create_location(name, parent_id=parent, type="ROOM")["id"]


def clear(db) -> int:
    require_demo()
    n = 0
    for r in db.list_devices():
        if r["simulated"]:
            db.delete_device(r["id"])
            n += 1
    return n
