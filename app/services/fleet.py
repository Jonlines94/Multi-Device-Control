"""Glue between the SQLite fleet records and the Apple TV control layer."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from app.database.db import Database, now_iso
from app.providers.base import ANDROID_TV, APPLE_TV, PLATFORM_LABELS, BaseStreamingDevice
from app.providers import android as android_provider
from app.services import network
from app.services.apple_tv import AppleTVDevice, AppleTVManager, cache_identifiers, describe_config
from app.services.errors import CommandResult
from app.services.events import console

log = logging.getLogger("atvfc.fleet")

MODEL_NAMES = {
    "Gen2": "Apple TV (2nd gen)",
    "Gen3": "Apple TV (3rd gen)",
    "Gen4": "Apple TV HD",
    "Gen4K": "Apple TV 4K (1st gen)",
    "AppleTV4KGen2": "Apple TV 4K (2nd gen)",
    "AppleTV4KGen3": "Apple TV 4K (3rd gen)",
    "AppleTVGen1": "Apple TV (1st gen)",
}

_misses: Dict[int, int] = {}
_last_multicast = 0.0
MULTICAST_RESCUE_EVERY = 300  # seconds
TCP_CHECK_CONCURRENCY = 64


def friendly_model(model: Optional[str]) -> Optional[str]:
    if not model or model == "Unknown":
        return None
    return MODEL_NAMES.get(model, model)


_SIMULATED: Dict[int, Any] = {}


def _simulated_device(manager: AppleTVManager, row: Dict[str, Any]) -> BaseStreamingDevice:
    """Demo mode only (rows flagged simulated, identifier SIM-*): a local stand-in, never a network connection."""
    from app.providers.simulated import SimulatedDevice
    dev = _SIMULATED.get(row["id"])
    state = (row.get("provider_data") or {}).get("sim_state", "online")
    if dev is None:
        dev = _SIMULATED[row["id"]] = SimulatedDevice(row["ip"], row["identifier"], row["room_name"], row["id"],
                                                      row["provider"], state)
    dev.ip, dev.label, dev.state = row["ip"], row["room_name"], state
    return dev


def device_for_row(manager: AppleTVManager, row: Dict[str, Any]) -> BaseStreamingDevice:
    """The managed device object for a fleet row, from the provider that owns its platform."""
    if row.get("simulated") and str(row.get("identifier", "")).startswith("SIM-"):
        return _simulated_device(manager, row)
    if row.get("provider") == ANDROID_TV:
        return manager.android.device(row["ip"], row["identifier"], row["room_name"], row["id"],
                                      (row.get("provider_data") or {}).get("credential_ref"))
    return manager.device(row["ip"], row["identifier"], row["room_name"], row["id"],
                          cache=row.get("services"))


def android_pairing(manager: AppleTVManager, row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The Android TV pairing state of a fleet row (None for other providers) plus what it blocks.
    ONE calculation, used by every list, detail, health and report."""
    if row.get("provider") != ANDROID_TV:
        return None
    pd = row.get("provider_data") or {}
    prov = manager.android
    st = prov.pairing_state(row["ip"], row.get("identifier"), pd.get("credential_ref"),
                            device=prov.device_by_id(row["id"]), legacy_paired=bool(row.get("companion_paired")))
    blocked = None
    if st["state"] != "PAIRED":
        blocked = {"UNPAIRED": "not paired", "PAIRING": "pairing in progress", "VERIFYING": "verifying the pairing",
                   "PAIRING_FAILED": "pairing not verified", "CREDENTIAL_MISSING": "pairing credential missing",
                   "CREDENTIAL_INVALID": "pairing credential invalid"}.get(st["state"], "not paired")
    st["readiness"] = {"ready": blocked is None, "blocked_by": blocked}
    return st


def install_hooks(manager: AppleTVManager, db: Database) -> None:
    """Let the control layer reuse and persist the non-secret service cache."""
    from app.services import health as _health
    _health.PAIRING_RESOLVER = lambda row: android_pairing(manager, row)
    def lookup(ip: str) -> Optional[dict]:
        row = db.get_by_ip(ip)
        return row["services"] if row else None

    manager.cache_lookup = lookup
    manager.recorder = lambda device: record_connection(db, device)
    manager.android.recorder = lambda device: record_android(db, device)


def row_identifiers(row: Dict[str, Any]) -> set:
    ids = {row["identifier"].upper()} if row.get("identifier") else set()
    return ids | cache_identifiers(row.get("services"))


def find_row_by_any_identifier(db: Database, identifiers: Iterable[str]) -> Optional[Dict[str, Any]]:
    """The fleet row that any of `identifiers` belongs to. A device found by two
    different methods can carry different primary identifiers; this keeps it one device."""
    wanted = {str(i).upper() for i in identifiers if i}
    if not wanted:
        return None
    for row in db.list_devices():
        if row_identifiers(row) & wanted:
            return row
    return None


def protocol_summary(desc: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [{"protocol": s["protocol"], "paired": s["has_credentials"], "pairing": s["pairing"],
             "port": s.get("port")} for s in desc["services"]]


def info_fields(desc: Dict[str, Any]) -> Dict[str, Any]:
    """DB columns derived from a describe_config()/snapshot device dict."""
    fields: Dict[str, Any] = {
        "atv_name": desc.get("name"),
        "model": friendly_model(desc.get("model")),
        "tvos_version": desc.get("version"),
        "build": desc.get("build"),
        "companion_paired": desc.get("companion_paired") if desc.get("companion_available") else None,
    }
    return {k: v for k, v in fields.items() if v is not None or k == "companion_paired"}


def state_for(online: bool, paired: Optional[bool], previous: Optional[str],
              identified: bool = True) -> str:
    """Where the device sits on the reachable -> identified -> paired -> controllable ladder."""
    if not online:
        return "unreachable"
    if paired:
        return "controllable" if previous == "controllable" else "paired"
    return "identified" if identified else "reachable"


def apply_conf(db: Database, row: Dict[str, Any], desc: Dict[str, Any],
               method: Optional[str] = None) -> Dict[str, Any]:
    """Record a successful look at the device (mDNS answer or manual identification)."""
    fields = info_fields(desc)
    method = method or desc.get("method") or "mdns-unicast"
    paired = fields.get("companion_paired", row.get("companion_paired"))
    fields.update(status="online", last_seen=now_iso(), last_discovery_at=now_iso(),
                  protocols=protocol_summary(desc),
                  discovery_method=method,
                  net_state=state_for(True, paired, row.get("net_state")))
    if desc.get("service_cache"):
        fields["services"] = desc["service_cache"]
    if desc.get("address") and desc["address"] != row["ip"]:
        fields["ip"] = desc["address"]
    # A CSV-imported device has only a placeholder identity (IMPORT-*) until a real device answers at its address:
    # adopt the identifier the device reports (it is NOT paired by this - pairing stays an explicit action).
    new_id = desc.get("identifier")
    if (row.get("verification") == "UNVERIFIED" and str(row.get("identifier", "")).startswith("IMPORT-")
            and new_id and db.get_by_identifier(new_id) is None):
        fields["identifier"] = new_id
        fields["verification"] = "VERIFIED"
    return db.update_device(row["id"], **fields) or row


def record_connection(db: Database, device: AppleTVDevice) -> None:
    """Called by the control layer after every successful pyatv connection."""
    if device.device_id is None:
        return
    row = db.get_device(device.device_id)
    if row is None:
        return
    fields: Dict[str, Any] = dict(status="online", last_seen=now_iso(), last_connected=now_iso(),
                                  net_state="controllable", companion_paired=True)
    if device.method:
        fields["discovery_method"] = device.method
    cache = device.service_cache()
    if cache:
        fields["services"] = cache
    if device.ip != row["ip"]:
        fields["ip"] = device.ip
    db.update_device(row["id"], **fields)


def link_credential(db: Database, device_id: int, ref: Optional[str]) -> None:
    """Store the credential REFERENCE (never the secret) on the fleet device, so the pairing follows the device record."""
    row = db.get_device(device_id)
    if not row or not ref:
        return
    data = dict(row.get("provider_data") or {})
    if data.get("credential_ref") != ref:
        data["credential_ref"] = ref
        db.update_device(device_id, provider_data=data)


def record_android(db: Database, device: BaseStreamingDevice) -> None:
    """Called after every successful Android TV session start."""
    if device.device_id is None or db.get_device(device.device_id) is None:
        return
    link_credential(db, device.device_id, getattr(device, "credential_ref", None))
    fields: Dict[str, Any] = dict(status="online", last_seen=now_iso(), last_connected=now_iso(),
                                  net_state="controllable", companion_paired=True,
                                  discovery_method=device.method)
    info = getattr(device, "info", None) or {}
    model = android_provider.display_model(info)
    if model:
        fields["model"] = model
    if info.get("sw_version"):
        fields["tvos_version"] = info["sw_version"]     # the column holds the OS version of any platform
    row = db.get_device(device.device_id)
    ident = str((row or {}).get("identifier") or "")
    if row and not row.get("mac") and android_provider.MAC_RE.match(ident):
        fields["mac"] = ident                  # only when the device itself reported a MAC identity
    db.update_device(device.device_id, **fields)


def apply_results(db: Database, results: Sequence[CommandResult]) -> None:
    """Keep status / last seen / pairing flag fresh from real command outcomes."""
    for r in results:
        if r.device_id is None:
            continue
        try:
            if r.ok:
                db.update_device(r.device_id, status="online", last_seen=now_iso(),
                                 companion_paired=True, net_state="controllable")
                _misses[r.device_id] = 0
            elif r.code == "OFFLINE":
                db.update_device(r.device_id, status="offline", net_state="unreachable")
            elif r.code in ("NOT_PAIRED", "CREDENTIAL_MISSING", "CREDENTIAL_INVALID"):
                # the flag is only a cache of the provider's pairing state (see AndroidTVProvider.pairing_state)
                db.update_device(r.device_id, status="online", last_seen=now_iso(),
                                 companion_paired=False, net_state="identified")
            elif r.code in ("AUTH_FAILED", "AUTH_CONNECTION_FAILED", "REMOTE_TIMEOUT"):
                db.update_device(r.device_id, status="online", last_seen=now_iso(),
                                 net_state="identified")
        except Exception:  # noqa: BLE001 - never let bookkeeping break a command
            log.exception("could not record command outcome for device %s", r.device_id)


def service_ports(row: Dict[str, Any]) -> List[int]:
    """Ports worth testing to see if a saved device is still there (never a hard-coded guess
    beyond the standard AirPlay port; Companion's own port is whatever we saved)."""
    if row.get("provider") == ANDROID_TV:
        return [android_provider.API_PORT, android_provider.PAIR_PORT]
    saved = [s["port"] for s in (row.get("services") or {}).get("services", []) if s.get("port")]
    return sorted({network.AIRPLAY_PORT, *saved})


async def refresh_status(manager: AppleTVManager, db: Database,
                         rescue: bool = False) -> List[Dict[str, Any]]:
    """Update online/offline + details for every fleet device.

    1. one targeted unicast scan over all fleet IPs (devices that answer mDNS);
    2. for those that did not answer, a TCP check of their saved service ports - this
       is what keeps devices on routed networks (where mDNS never arrives) ONLINE;
    3. otherwise a miss; a previously-online device goes offline after two misses,
       so one lost packet does not flap the display.
    """
    global _last_multicast
    # 0.10.0: replaced/retired devices and demo (simulated) devices are never probed.
    all_rows = [r for r in db.list_devices() if r.get("lifecycle") == "ACTIVE" and not r.get("simulated")]
    if not all_rows:
        return []
    android_rows = [r for r in all_rows if r.get("provider") == ANDROID_TV]
    rows = [r for r in all_rows if r.get("provider") != ANDROID_TV]
    if android_rows:
        await refresh_android(manager, db, android_rows)
    if not rows:
        return db.list_devices()
    # A device with a live control session is demonstrably online: do not probe it (no
    # needless network traffic, and no status flapping while it is being controlled).
    live = [r for r in rows if manager.is_live(r["id"])]
    for r in live:
        _misses[r["id"]] = 0
        db.update_device(r["id"], status="online", last_seen=now_iso())
    rows = [r for r in rows if not manager.is_live(r["id"])]
    if not rows:
        return db.list_devices()
    try:
        found = await manager.scan_hosts([r["ip"] for r in rows])
    except Exception:  # noqa: BLE001
        log.exception("fleet status scan failed")
        found = {}
    missing: List[Dict[str, Any]] = []
    for row in rows:
        conf = found.get(row["ip"])
        if conf is not None:
            _misses[row["id"]] = 0
            apply_conf(db, row, describe_config(conf), "mdns-unicast")
        else:
            missing.append(row)

    still_missing: List[Dict[str, Any]] = []
    if missing:
        sem = asyncio.Semaphore(TCP_CHECK_CONCURRENCY)

        async def tcp_check(row: Dict[str, Any]) -> bool:
            async with sem:
                port = await manager.reachable(row["ip"], service_ports(row))
            if port is None:
                return False
            _misses[row["id"]] = 0
            paired = row.get("companion_paired")
            db.update_device(
                row["id"], status="online", last_seen=now_iso(),
                discovery_method=("cached-services" if row.get("services") else "ip-probe"),
                net_state=state_for(True, paired, row.get("net_state"),
                                    identified=bool(row.get("services"))))
            if row["status"] != "online":
                console.add(f"Reachable by IP on TCP {port} (no mDNS answer)", "ok", row["room_name"])
            return True

        outcomes = await asyncio.gather(*(tcp_check(r) for r in missing))
        for row, ok in zip(missing, outcomes):
            if not ok:
                _misses[row["id"]] = _misses.get(row["id"], 0) + 1
                still_missing.append(row)
                if row["status"] != "online" or _misses[row["id"]] >= 2:
                    if row["status"] != "offline":
                        console.add("No answer by mDNS or TCP - marked OFFLINE", "warn", row["room_name"])
                    db.update_device(row["id"], status="offline", net_state="unreachable")

    # IP may have changed (DHCP): look the missing ones up by identifier via multicast
    if still_missing and (rescue or time.monotonic() - _last_multicast > MULTICAST_RESCUE_EVERY):
        _last_multicast = time.monotonic()
        try:
            wanted = set()  # raw spelling: pyatv compares identifiers case-sensitively
            for r in still_missing:
                wanted.add(r["identifier"])
                wanted |= {s.get("identifier") for s in (r.get("services") or {}).get("services", [])
                           if s.get("identifier")}
            for desc in await manager.discover(timeout=4, identifier=wanted):
                row = next((r for r in still_missing
                            if row_identifiers(r) & {i.upper() for i in desc["all_identifiers"]}), None)
                if row:
                    console.add(f"Found again at {desc['address']} (was {row['ip']})", "ok", row["room_name"])
                    apply_conf(db, row, desc, "mdns-multicast")
        except Exception:  # noqa: BLE001
            log.exception("multicast rescue failed")
    return db.list_devices()


_live_retry: Dict[int, float] = {}       # device id -> monotonic time before which no new live session is tried
_live_tasks: Dict[int, "asyncio.Task[None]"] = {}
LIVE_RETRY_S = 60.0


def _google_live_fields(manager: AppleTVManager, row: Dict[str, Any]) -> Dict[str, Any]:
    """Power, foreground app and volume as the Google TV last reported them on its live session."""
    dev = manager.android.device_by_id(row["id"])
    live = dev.live_state() if dev is not None else {}
    if not live:
        return {}
    out: Dict[str, Any] = {}
    if live.get("power"):
        out["power_state"] = live["power"]
    if "app_id" in live:
        out["current_app"] = android_provider.app_name(live["app_id"], manager.android_package_names())
    if live.get("volume"):
        out["volume"] = json.dumps(live["volume"])
    return out


def _open_live_session(manager: AppleTVManager, row: Dict[str, Any]) -> None:
    """A reachable, paired Google TV with no session: open one in the background so its power, app and volume
    stay current. A failure waits LIVE_RETRY_S before the next try (a refused TV is not hammered)."""
    if not getattr(manager, "google_keep_live", True) or not row.get("companion_paired"):
        return
    did, now = row["id"], time.monotonic()
    if _live_retry.get(did, 0) > now or (did in _live_tasks and not _live_tasks[did].done()):
        return
    try:
        dev = device_for_row(manager, row)
    except Exception:  # noqa: BLE001
        return

    async def go() -> None:
        try:
            await dev.ensure_connected()
            _live_retry.pop(did, None)
        except Exception as exc:  # noqa: BLE001 - live status is best effort; control still connects on demand
            _live_retry[did] = time.monotonic() + LIVE_RETRY_S
            log.debug("live session for %s not opened: %s", row.get("room_name"), exc)

    _live_tasks[did] = asyncio.get_running_loop().create_task(go())


async def refresh_android(manager: AppleTVManager, db: Database, rows: List[Dict[str, Any]]) -> None:
    """Online/offline for Android TV / Google TV devices: a live session proves it; otherwise a TCP
    check of the control (6466) and pairing (6467) ports. Offline only after two misses in a row."""
    sem = asyncio.Semaphore(TCP_CHECK_CONCURRENCY)
    try:   # names for the packages the TVs report (Applications page mapping)
        manager._package_names = {f["android_id"]: f["name"] for f in db.list_favourites() if f.get("android_id") and f.get("name")}
    except Exception:  # noqa: BLE001
        pass

    async def one(row: Dict[str, Any]) -> None:
        if manager.is_live(row["id"]):
            _misses[row["id"]] = 0
            db.update_device(row["id"], status="online", last_seen=now_iso(), **_google_live_fields(manager, row))
            return
        async with sem:
            port = await manager.reachable(row["ip"], [android_provider.API_PORT, android_provider.PAIR_PORT])
        if port is not None:
            _misses[row["id"]] = 0
            if row["status"] != "online":
                console.add(f"Reachable on TCP {port}", "ok", row["room_name"])
            db.update_device(row["id"], status="online", last_seen=now_iso(),
                             net_state=state_for(True, row.get("companion_paired"), row.get("net_state")))
            _open_live_session(manager, row)
        else:
            _misses[row["id"]] = _misses.get(row["id"], 0) + 1
            if row["status"] != "online" or _misses[row["id"]] >= 2:
                if row["status"] != "offline":
                    console.add("No answer on the remote-control port - marked OFFLINE", "warn", row["room_name"])
                db.update_device(row["id"], status="offline", net_state="unreachable")

    await asyncio.gather(*(one(r) for r in rows))


def match_managed_ex(db: Database, cand: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], str]:
    """(fleet row | None, how it matched): STABLE_ID | IP | NONE.

    1. Stable identifier (any of the identifiers either side knows) - survives an IP change.
    2. Address, but ONLY when the found device reported no identifier at all: an address that now
       answers with a DIFFERENT identifier is a different device that inherited the address.
    Whether a pairing credential exists somewhere is deliberately not part of this test: managed
    means "present in the fleet", which is not the same as paired or connected."""
    provider = cand.get("provider") or APPLE_TV
    ids = list(cand.get("all_identifiers") or []) + ([cand["identifier"]] if cand.get("identifier") else [])
    wanted = {str(i).upper() for i in ids if i}
    for row in db.list_devices():
        if (row.get("provider") or APPLE_TV) != provider:
            continue
        if wanted and row_identifiers(row) & wanted:
            return row, "STABLE_ID"
    pending = bool(cand.get("identity_pending"))
    if not wanted or pending:
        row = db.get_by_ip(cand["ip"])
        if row is not None and (row.get("provider") or APPLE_TV) == provider:
            # an identity-pending device may only be matched by address to a row that is itself still pending
            # (0.10.2); a row with a settled identity that differs is a different device
            if not pending or str(row.get("identifier") or "").startswith(android_provider.PENDING_PREFIX):
                return row, "IP"
    return None, "NONE"


def match_managed(db: Database, cand: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The fleet row this found device IS, or None when it is new (see match_managed_ex)."""
    return match_managed_ex(db, cand)[0]


def annotate(db: Database, cand: Dict[str, Any]) -> Dict[str, Any]:
    """Add platform and fleet membership to a found-device dict (browser view of a scan result).

    DISCOVERED is always true here; `in_fleet` / `managed` says whether it is ALREADY in the fleet;
    `paired` is a separate fact (a managed device can be unpaired)."""
    row = match_managed(db, cand)
    out = dict(cand)
    out.pop("service_cache", None)  # internal; the browser does not need it
    provider = out.setdefault("provider", APPLE_TV)
    out.setdefault("platform", PLATFORM_LABELS.get(provider, provider))
    out["platform_label"] = PLATFORM_LABELS.get(provider, provider)
    out["in_fleet"] = out["managed"] = row is not None
    out["device_id"] = row["id"] if row else None
    out["room_name"] = row["room_name"] if row else None
    out["managed_ip"] = row["ip"] if row else None
    out["ip_changed"] = bool(row and row["ip"] != cand["ip"])
    out["managed_paired"] = bool(row and row.get("companion_paired"))
    return out


def split_managed(found: List[Dict[str, Any]]) -> Dict[str, int]:
    """Counts for the "New devices found: N / Already managed: M hidden" line."""
    managed = sum(1 for c in found if c.get("managed"))
    return {"total": len(found), "managed": managed, "new": len(found) - managed}


def mark_reachable(db: Database, row: Dict[str, Any]) -> None:
    """A fleet device answered a reachability check (used by FIND APPLE TVs / known-device refresh)."""
    _misses[row["id"]] = 0
    db.update_device(row["id"], status="online", last_seen=now_iso(),
                     net_state=state_for(True, row.get("companion_paired"), row.get("net_state"),
                                         identified=True))


def mark_missed(db: Database, row: Dict[str, Any]) -> bool:
    """A fleet device did not answer. It only goes OFFLINE after two misses in a row (a single lost
    packet must not flap the display). Returns True when it is now marked offline."""
    _misses[row["id"]] = _misses.get(row["id"], 0) + 1
    if row["status"] != "online" or _misses[row["id"]] >= 2:
        db.update_device(row["id"], status="offline", net_state="unreachable")
        return True
    return False


def candidate_from_row(row: Dict[str, Any]) -> Dict[str, Any]:
    """A found-device dict (same shape the scans produce) for a device already in the fleet."""
    if row.get("provider") == ANDROID_TV:
        paired = bool(row.get("companion_paired"))
        c = android_provider.candidate(row["ip"], row.get("name") or row["room_name"], row["identifier"],
                                       paired=paired, method="cached-services", model=row.get("model"))
        c["method_label"] = "Saved device information"
        return c
    protocols = row.get("protocols") or []
    comp = next((p for p in protocols if p.get("protocol") == "Companion"), None)
    paired = bool(row.get("companion_paired"))
    state = row.get("net_state") if row.get("net_state") in ("identified", "paired", "controllable") else \
        ("paired" if paired else "identified")
    return {
        "key": row["ip"], "ip": row["ip"], "name": row.get("name") or row["room_name"],
        "identifier": row["identifier"], "all_identifiers": sorted(row_identifiers(row)),
        "model": row.get("model"), "tvos_version": row.get("tvos_version"), "build": row.get("build"),
        "protocols": [{"protocol": p.get("protocol"), "port": p.get("port"), "paired": p.get("paired"),
                       "pairing": p.get("pairing")} for p in protocols],
        "companion_available": comp is not None, "companion_paired": paired,
        "companion_candidates": [], "method": "cached-services",
        "method_label": "Saved service information", "state": state,
        "state_label": {"identified": "APPLE TV IDENTIFIED", "paired": "APPLE TV PAIRED",
                        "controllable": "APPLE TV CONTROLLABLE"}[state],
        "ready": "READY" if paired else "NEEDS_PAIRING", "notes": [], "service_cache": row.get("services"),
    }
