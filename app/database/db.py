"""SQLite persistence for the fleet.

Holds devices, the NON-SECRET service cache, configured networks, branding,
groups/locations, settings and favourites.

Pairing credentials are NOT stored here - they stay in pyatv's FileStorage.
`companion_paired` is only a derived yes/no flag, never a secret, and the
service cache holds only IP/identifier/port/model facts that any device on the
network advertises anyway.

Schema versions (PRAGMA user_version):
    0 + no tables   fresh install  -> created directly at SCHEMA_VERSION
    0 + devices     0.3.x database -> migrated step by step (a backup is taken first)
    1               (reserved: the 0.3.x layout is treated as version 1)
    2               0.4.0: location, service cache, state columns, networks, branding
    3               0.5.0: groups + device_groups (many-to-many), network source, discovery sources
    4               0.6.0: devices.provider (APPLE_TV | ANDROID_TV) + provider_data; existing rows -> APPLE_TV
    5               0.8.0: favourites.android_id (logical applications), fleet_actions
    6               0.9.0: application provisioning: app_accounts (secret REFERENCES only), provisioning_status,
                    profile_mappings, device_code_challenges, provisioning_observations, capability_evidence,
                    provisioning_reports. Additive: no existing table or row changes.
    7               0.10.0: fleet management: sites, locations (hierarchy), tags, saved_views, audit_log,
                    command_metrics, notifications, commissioning_sessions/commissioning_devices, and
                    additive devices columns (location_id, serial, mac, hostname, lifecycle, maintenance_*,
                    replacement_*, commission_*, last_command_*). Legacy flat `devices.location` text is
                    converted into location nodes; the old column is kept in step. Nothing is dropped.
    10              0.13.0: application_accounts, application_assignments, device_application_state, provisioning_history
                    (additive; legacy app_accounts rows are COPIED into application_accounts, never removed).
    9               0.12.0: device_screen_sources (per-device SCREEN SOURCE mapping; credentials stay in the vault).
    8               0.11.0: Screen Wall: screen_walls, screen_wall_slots (+ delete trigger on devices). Additive;
                    the default "Main Wall" with 25 empty slots is created when no wall exists.
    11              0.21.0: screen_walls.size (how many of the 25 slots the wall shows, 1-25) and
                    screen_walls.group_id (a wall that belongs to one group). Additive columns, added on start.
"""
from __future__ import annotations

import json
import logging
import shutil
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional

from app import config
from app.providers.base import PLATFORM_LABELS, PLATFORM_SHORT, capabilities_for, keys_for

log = logging.getLogger("atvfc.db")

SCHEMA_VERSION = 11

PROVIDERS = ("APPLE_TV", "ANDROID_TV")

# A fresh install starts with NO groups: every installation defines its own (GROUPS page).
# Groups the 0.3.x release shipped with; kept when migrating an old database.
LEGACY_GROUPS = ["OWNER", "GUEST", "CREW", "OTHER"]
GROUP_KINDS = ("manual", "smart")   # smart = reserved for later (rule based); only manual is implemented
MAX_GROUP_NAME = 40
MAX_GROUP_DESCRIPTION = 200
NETWORK_SOURCES = ("auto", "manual", "learned")


class GroupError(ValueError):
    """A group operation was refused. `code` is machine readable, the text is for the user."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message

DEFAULT_SETTINGS: Dict[str, str] = {
    "auto_open_browser": "true",
    "refresh_interval": "30",  # seconds; 0 = off
    "signin_schedule": "{}",   # 0.28.0: the automatic daily sign-in check (JSON)
    "setup_guide_hidden": "false",   # 0.29.0: the Overview's setup guide card was closed
    "last_seen_version": "",   # 0.29.2: What's new is shown once after an update
    "theme": "system",   # 0.30.1: system | dark | light
    "auto_backup": "{}",   # 0.31.0: automatic nightly backups (JSON)
    "ipad_schedule": "{}",   # 0.34.0: the automatic daily iPad version check (JSON)
    # --- installation branding (never hard-coded in the product) ---
    "site_name": "",
    "system_name": "",
    "logo_file": "",
    "locations": "[]",
    "setup_complete": "false",
    # --- network scanning ---
    "scan_concurrency": str(config.DEFAULT_SCAN_CONCURRENCY),
    "connection_idle_seconds": "300",
    "google_live_status": "true",
    "app_library_confirmed": "{}",      # 0.24.0: app ids confirmed on this fleet's own devices (JSON)       # 0.22.0: keep paired Google TV sessions open for live power / app / volume
    "scan_timeout_ms": str(config.DEFAULT_SCAN_TIMEOUT_MS),
    # --- discovery (0.5.0) ---
    "background_discovery": "true",   # lightweight: known-device refresh + local mDNS only
    "networks_detected": "false",     # first-run detection of this computer's own networks done
    "ignored_networks": "[]",         # auto-detected networks the user removed (not re-added)
    "dismissed_network_hints": "[]",  # "search this network?" offers answered NOT NOW
    # --- provisioning (0.9.0) ---
    "provisioning_credential_entry": "false",   # 0.13.0: the controller types account credentials only when the operator switches this ON (and text entry is hardware-confirmed)
    "provisioning_stale_days": "7",             # a READY VERIFIED sign-in older than this is shown as NEEDS VERIFICATION
    "provisioning_concurrency": "4",  # devices provisioned at once (1-8); separate from remote-command concurrency
    # --- fleet management (0.10.0) ---
    "offline_warning_minutes": "10",  # not seen for this long -> WARNING
    "offline_critical_minutes": "60",  # not seen for this long -> CRITICAL
    "connection_failure_threshold": "3",  # consecutive failed commands -> WARNING
    "metrics_retention_days": "14",
    "audit_retention_days": "365",
    "snapshot_retention": "20",
}

# Fresh-install schema (version 2). Migrations below must produce the same shape.
SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    identifier TEXT NOT NULL UNIQUE,
    room_name TEXT NOT NULL,
    atv_name TEXT,
    ip TEXT NOT NULL,
    model TEXT,
    tvos_version TEXT,
    build TEXT,
    deck TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'unknown',
    last_seen TEXT,
    companion_paired INTEGER,
    current_app TEXT,
    protocols TEXT,
    added_at TEXT NOT NULL,
    location TEXT NOT NULL DEFAULT '',
    services TEXT,
    last_connected TEXT,
    discovery_method TEXT,
    net_state TEXT,
    discovery_sources TEXT,
    provider TEXT NOT NULL DEFAULT 'APPLE_TV',
    provider_data TEXT
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS favourites (
    bundle_id TEXT PRIMARY KEY,   -- the Apple TV identifier; the row is a LOGICAL application (name)
    name TEXT NOT NULL,
    added_at TEXT NOT NULL,
    android_id TEXT               -- the Google TV / Android TV package for the same application (0.8.0)
);
-- SAVED FLEET ACTIONS (0.8.0): user-created quick actions. A target (all / a group / devices) plus
-- one action. No scheduling: they run when the operator presses them.
CREATE TABLE IF NOT EXISTS fleet_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    target_type TEXT NOT NULL DEFAULT 'all',   -- all | group | devices
    target_ids TEXT NOT NULL DEFAULT '[]',     -- JSON list of group ids or device ids
    action TEXT NOT NULL,                      -- launch_app | command
    params TEXT NOT NULL DEFAULT '{}',         -- JSON, e.g. {"app": "<bundle_id of the logical app>"} or {"command": "home"}
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS networks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    cidr TEXT NOT NULL UNIQUE,
    enabled INTEGER NOT NULL DEFAULT 1,
    added_at TEXT NOT NULL,
    last_scanned TEXT,
    last_found INTEGER,
    source TEXT NOT NULL DEFAULT 'manual'
);
-- GROUPS (0.5.0): fully user defined; a device may belong to any number of them.
-- kind/rule are reserved so smart (rule based) groups can be added later without a migration.
CREATE TABLE IF NOT EXISTS groups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'manual',
    rule TEXT,
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS groups_name_nocase ON groups(name COLLATE NOCASE);
CREATE TABLE IF NOT EXISTS device_groups (
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    PRIMARY KEY (device_id, group_id)
);
CREATE INDEX IF NOT EXISTS device_groups_group ON device_groups(group_id);
"""

PROVISIONING_SCHEMA = """
-- APPLICATION PROVISIONING (0.9.0). NOTHING here is a secret: the credential itself lives only in the
-- encrypted vault (DPAPI); `secret_ref` is the vault entry name, `account_hint` a masked label.
CREATE TABLE IF NOT EXISTS app_accounts (
    app_id TEXT PRIMARY KEY,
    secret_ref TEXT NOT NULL,
    account_hint TEXT NOT NULL DEFAULT '',
    verified_state TEXT NOT NULL DEFAULT 'CONFIGURED',   -- CONFIGURED until a supported workflow really succeeds
    configured_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS provisioning_status (
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    app_id TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'UNKNOWN',
    last_attempt TEXT,
    last_success TEXT,
    last_error_code TEXT,
    confirmed_at TEXT,          -- when the state was last confirmed
    confirmed_by TEXT,          -- operator | automatic
    note TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (device_id, app_id)
);
CREATE TABLE IF NOT EXISTS profile_mappings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    app_id TEXT NOT NULL,
    group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    profile_name TEXT NOT NULL,
    UNIQUE (app_id, group_id)
);
CREATE TABLE IF NOT EXISTS device_code_challenges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    app_id TEXT NOT NULL,
    user_code TEXT,
    verification_uri TEXT,
    verification_uri_complete TEXT,
    expires_at TEXT,
    retrieval_method TEXT NOT NULL DEFAULT 'UNKNOWN',    -- MANUAL_ENTRY | LIBRARY_API | UNKNOWN
    status TEXT NOT NULL DEFAULT 'RECORDED',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS provisioning_observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    app_id TEXT NOT NULL,
    at TEXT NOT NULL,
    kind TEXT NOT NULL,          -- screen | text_test | note
    value TEXT NOT NULL,         -- non-sensitive: NETFLIX_HOME, SIGN_IN, ...
    source TEXT NOT NULL DEFAULT 'operator'
);
CREATE TABLE IF NOT EXISTS capability_evidence (
    provider TEXT NOT NULL,
    app_id TEXT NOT NULL,        -- '*' for a platform feature, an app id for an app-specific one
    feature TEXT NOT NULL,
    level TEXT NOT NULL,         -- IMPLEMENTED | SIMULATED | HARDWARE_TESTED | UNSUPPORTED | UNKNOWN
    note TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'operator',
    device_model TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (provider, app_id, feature)
);
CREATE TABLE IF NOT EXISTS provisioning_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER REFERENCES devices(id) ON DELETE SET NULL,
    app_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    created_at TEXT NOT NULL,
    report TEXT NOT NULL         -- redacted JSON
);
"""


FLEET_SCHEMA = """
CREATE TABLE IF NOT EXISTS sites (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS locations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    site_id INTEGER NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
    parent_id INTEGER REFERENCES locations(id) ON DELETE RESTRICT,
    name TEXT NOT NULL,
    type TEXT NOT NULL DEFAULT 'AREA',
    sort_order INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_locations_parent ON locations(parent_id);
CREATE TABLE IF NOT EXISTS tags (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS device_tags (
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    PRIMARY KEY (device_id, tag_id)
);
CREATE TABLE IF NOT EXISTS saved_views (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    filters TEXT NOT NULL DEFAULT '{}',
    is_default INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    action TEXT NOT NULL,
    device_id INTEGER,            -- deliberately NOT a foreign key: history outlives the device row
    device_name TEXT,
    actor TEXT NOT NULL DEFAULT 'operator',
    detail TEXT NOT NULL DEFAULT '{}'   -- redacted JSON
);
CREATE INDEX IF NOT EXISTS idx_audit_device ON audit_log(device_id);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts);
CREATE TABLE IF NOT EXISTS command_metrics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL,
    command TEXT NOT NULL,
    started_at TEXT NOT NULL,
    completed_at TEXT NOT NULL,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    success INTEGER NOT NULL DEFAULT 0,
    error_code TEXT
);
CREATE INDEX IF NOT EXISTS idx_metrics_device ON command_metrics(device_id, id);
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedupe_key TEXT NOT NULL,
    kind TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'info',
    title TEXT NOT NULL,
    body TEXT NOT NULL DEFAULT '',
    device_id INTEGER,
    count INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    is_read INTEGER NOT NULL DEFAULT 0,
    acknowledged INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_notif_key ON notifications(dedupe_key, acknowledged);
CREATE TABLE IF NOT EXISTS commissioning_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'OPEN',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT
);
CREATE TABLE IF NOT EXISTS commissioning_devices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES commissioning_sessions(id) ON DELETE CASCADE,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    stages TEXT NOT NULL DEFAULT '{}',   -- JSON {stage: {state, message, at, override_note}}
    overall TEXT NOT NULL DEFAULT 'NOT_READY',
    notes TEXT NOT NULL DEFAULT '',
    completed_at TEXT,
    UNIQUE(session_id, device_id)
);
"""


SCREEN_SOURCE_SCHEMA = """
-- Per-device SCREEN SOURCE mapping (0.12.0). AUTO is the normal installation. A network preview address never
-- carries credentials: those live in the vault under `credential_ref` (a reference, not a secret).
CREATE TABLE IF NOT EXISTS device_screen_sources (
    device_id INTEGER PRIMARY KEY REFERENCES devices(id) ON DELETE CASCADE,
    mode TEXT NOT NULL DEFAULT 'AUTO',
    source_type TEXT,
    address TEXT,
    credential_ref TEXT,
    expected_label TEXT NOT NULL DEFAULT '',
    fps REAL NOT NULL DEFAULT 2,
    options TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


APP_ACCOUNTS_SCHEMA = """
-- APPLICATION ACCOUNTS (0.13.0). NOTHING here is a secret. `secret_ref` names an entry in the encrypted vault (DPAPI);
-- `username_hint` is a masked label such as j***@example.com. The display name is a friendly label chosen by the
-- operator ("Guest Streaming"), never the e-mail address.
CREATE TABLE IF NOT EXISTS application_accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    app_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    secret_ref TEXT,
    username_hint TEXT NOT NULL DEFAULT '',
    auth_method TEXT NOT NULL DEFAULT 'TEXT_CREDENTIALS',
    profile_name TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (app_id, display_name COLLATE NOCASE)
);
-- WHICH account a device SHOULD have for an application, set on a device, a group or a location. The effective
-- account of a device is resolved at read time (device > group > nearest location), so moving a device or editing
-- a group changes it automatically and a device-level row is the override.
CREATE TABLE IF NOT EXISTS application_assignments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    app_id TEXT NOT NULL,
    scope_type TEXT NOT NULL CHECK (scope_type IN ('DEVICE','GROUP','LOCATION')),
    scope_id INTEGER NOT NULL,
    account_id INTEGER NOT NULL REFERENCES application_accounts(id) ON DELETE CASCADE,
    expected_profile TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (app_id, scope_type, scope_id)
);
-- What we KNOW about an application on a device: facts and the time they were established, never a credential.
CREATE TABLE IF NOT EXISTS device_application_state (
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    app_id TEXT NOT NULL,
    installed INTEGER,                    -- NULL unknown, 0 not installed, 1 installed
    installed_checked_at TEXT,
    auth_state TEXT NOT NULL DEFAULT 'UNKNOWN',   -- last OBSERVED: UNKNOWN SIGNED_OUT SIGNED_IN ACTIVATION_REQUIRED MFA_REQUIRED USER_ACTION
    auth_observed_at TEXT,
    auth_observed_by TEXT,                -- operator | automatic
    provisioned_account_id INTEGER,       -- no FK on purpose: deleting an account must not erase the fact
    provisioned_account_name TEXT,
    last_provisioned_at TEXT,
    last_verified_at TEXT,
    verified_by TEXT,                     -- operator | automatic
    activation_expires_at TEXT,
    last_error TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (device_id, app_id)
);
CREATE TABLE IF NOT EXISTS provisioning_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER REFERENCES devices(id) ON DELETE SET NULL,
    device_name TEXT NOT NULL DEFAULT '',
    app_id TEXT NOT NULL,
    account_id INTEGER,
    account_name TEXT NOT NULL DEFAULT '',
    operation_id TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL,
    finished_at TEXT,
    result TEXT NOT NULL DEFAULT 'RUNNING',   -- RUNNING SUCCESS FAILED CANCELLED NEEDS_ACTION INTERRUPTED
    method TEXT NOT NULL DEFAULT '',
    verified_by TEXT,
    error_code TEXT,
    detail TEXT NOT NULL DEFAULT ''           -- redacted, non-sensitive
);
CREATE INDEX IF NOT EXISTS idx_prov_history_device ON provisioning_history(device_id, app_id);
"""


WALL_SCHEMA = """
-- SCREEN WALL (0.11.0). A wall is a named 5x5 arrangement of managed devices. Slots are the 25 fixed
-- positions of a wall; a slot is empty (device_id NULL) or points at one device. The assignment lives
-- here (never in browser storage) so it survives restarts and travels with backup / restore.
CREATE TABLE IF NOT EXISTS screen_walls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    is_default INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    size INTEGER NOT NULL DEFAULT 25,        -- 0.21.0: how many screens the wall shows (1-25)
    group_id INTEGER REFERENCES groups(id) ON DELETE SET NULL   -- 0.21.0: a group wall
);
CREATE TABLE IF NOT EXISTS screen_wall_slots (
    slot_id INTEGER PRIMARY KEY AUTOINCREMENT,
    wall_id INTEGER NOT NULL REFERENCES screen_walls(id) ON DELETE CASCADE,
    position INTEGER NOT NULL CHECK (position BETWEEN 1 AND 25),
    device_id INTEGER REFERENCES devices(id) ON DELETE SET NULL,
    removed_name TEXT,           -- name of a device that was deleted while on the wall (DEVICE REMOVED)
    display_options TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (wall_id, position)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_wall_slot_device ON screen_wall_slots(wall_id, device_id)
    WHERE device_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_wall_slot_device_any ON screen_wall_slots(device_id);
-- Deleting a device never corrupts a wall: the slot keeps its position and remembers the name, so the tile
-- can show DEVICE REMOVED + SELECT REPLACEMENT (the FK above then sets device_id NULL).
CREATE TRIGGER IF NOT EXISTS trg_wall_device_removed BEFORE DELETE ON devices
BEGIN
    UPDATE screen_wall_slots SET removed_name = OLD.room_name, updated_at = strftime('%Y-%m-%dT%H:%M:%S', 'now')
     WHERE device_id = OLD.id;
END;
"""

# Columns added to `devices` in 0.10.0 (name -> DDL). Applied idempotently on every start so a fresh
# database and an upgraded one end up identical.
DEVICE_COLUMNS_V7 = {
    "location_id": "INTEGER REFERENCES locations(id) ON DELETE SET NULL",
    "serial": "TEXT", "mac": "TEXT", "hostname": "TEXT",
    "install_date": "TEXT", "commission_date": "TEXT",
    "commission_status": "TEXT NOT NULL DEFAULT 'NOT_COMMISSIONED'",
    "lifecycle": "TEXT NOT NULL DEFAULT 'ACTIVE'",
    "maintenance_enabled": "INTEGER NOT NULL DEFAULT 0",
    "maintenance_reason": "TEXT", "maintenance_started_at": "TEXT", "maintenance_expected_end": "TEXT",
    "replaced_by_device_id": "INTEGER", "replacement_of_device_id": "INTEGER", "replacement_date": "TEXT",
    "last_command_at": "TEXT", "last_command_success_at": "TEXT", "last_discovery_at": "TEXT",
    "verification": "TEXT NOT NULL DEFAULT 'VERIFIED'",
    # 0.22.0 (additive): what a Google TV reports about itself over its live session
    "power_state": "TEXT",          # ON | STANDBY | NULL (not reported)
    "volume": "TEXT",               # JSON {"level", "max", "muted"} or NULL
}
LOCATION_TYPES = ("AREA", "FLOOR", "DECK", "ZONE", "ROOM", "CUSTOM")

EDITABLE = {"room_name", "deck", "notes", "ip", "atv_name", "model", "tvos_version",
            "build", "status", "last_seen", "companion_paired", "current_app", "protocols", "power_state", "volume",
            "location", "services", "last_connected", "discovery_method", "net_state",
            "discovery_sources", "provider_data",
            "location_id", "serial", "mac", "hostname", "install_date", "commission_date",
            "commission_status", "lifecycle", "maintenance_enabled", "maintenance_reason",
            "maintenance_started_at", "maintenance_expected_end", "replaced_by_device_id",
            "replacement_of_device_id", "replacement_date", "last_command_at",
            "last_command_success_at", "last_discovery_at", "verification", "identifier"}

NET_STATES = ("unreachable", "reachable", "identified", "paired", "controllable")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _json_list(value: Optional[str]) -> List[str]:
    try:
        data = json.loads(value or "[]")
    except ValueError:
        return []
    return [str(x) for x in data] if isinstance(data, list) else []


def _location_paths(c: sqlite3.Connection) -> Dict[int, str]:
    """id -> 'Deck 3 / Cabin 4' for every location node (cycle-safe)."""
    rows = {r["id"]: (r["parent_id"], r["name"]) for r in c.execute("SELECT id, parent_id, name FROM locations")}
    out: Dict[int, str] = {}
    for lid in rows:
        parts, cur, seen = [], lid, set()
        while cur in rows and cur not in seen:
            seen.add(cur)
            parts.append(rows[cur][1])
            cur = rows[cur][0]
        out[lid] = " / ".join(reversed(parts))
    return out


class Database:
    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path or config.DB_FILE)
        self._lock = threading.Lock()
        self.migrated_from: Optional[int] = None  # set by init() when an upgrade happened
        self.backup_path: Optional[Path] = None
        self._fleet = None
        self.health: Dict[str, Any] = {"ok": True, "checks": []}

    @property
    def appaccounts(self):
        """Application accounts, assignments, readiness facts and provisioning history. Lazy like `fleet`."""
        if getattr(self, "_appaccounts", None) is None:
            from app.database.appaccount_store import AppAccountStore
            self._appaccounts = AppAccountStore(self)
        return self._appaccounts

    @property
    def screen_sources(self):
        """Per-device screen source mapping. Imported lazily like `fleet` / `walls`."""
        if getattr(self, "_screen_sources", None) is None:
            from app.database.screen_source_store import ScreenSourceStore
            self._screen_sources = ScreenSourceStore(self)
        return self._screen_sources

    @property
    def walls(self):
        """Screen Wall store (saved walls and their 25 slots). Imported lazily like `fleet`."""
        if getattr(self, "_walls", None) is None:
            from app.database.wall_store import WallStore
            self._walls = WallStore(self)
        return self._walls

    @property
    def fleet(self):
        """Fleet-management store (locations, tags, audit ...). Imported lazily: it imports this module."""
        if self._fleet is None:
            from app.database.fleet_store import FleetStore
            self._fleet = FleetStore(self)
        return self._fleet

    def check_health(self, deep: bool = True) -> Dict[str, Any]:
        """Startup health: file readable, schema version known, foreign keys consistent, integrity check.
        NEVER repairs or recreates anything - it only reports."""
        checks: List[Dict[str, Any]] = []

        def add(name: str, ok: bool, detail: str = "") -> None:
            checks.append({"name": name, "ok": ok, "detail": detail})
        try:
            with self._conn() as c:
                add("READABLE", True)
                v = c.execute("PRAGMA user_version").fetchone()[0]
                add("SCHEMA VERSION", v == SCHEMA_VERSION, f"v{v} (expected v{SCHEMA_VERSION})")
                fk = c.execute("PRAGMA foreign_key_check").fetchall()
                add("FOREIGN KEYS", not fk, f"{len(fk)} violation(s)" if fk else "")
                if deep:
                    res = c.execute("PRAGMA quick_check").fetchall()
                    msgs = [r[0] for r in res]
                    add("INTEGRITY", msgs == ["ok"], "" if msgs == ["ok"] else "; ".join(msgs[:3]))
        except Exception as exc:  # noqa: BLE001
            add("READABLE", False, type(exc).__name__)
        self.health = {"ok": all(x["ok"] for x in checks), "checks": checks}
        return self.health

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = sqlite3.connect(self.path, timeout=10)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            try:
                yield conn
                conn.commit()
            finally:
                conn.close()

    # ------------------------------ lifecycle ---------------------------- #
    def _adopt_legacy_file(self) -> None:
        """0.3.x kept the fleet in data/destiny.db; carry it over to the new name."""
        legacy = config.LEGACY_DB_FILE
        if self.path.exists() or self.path != config.DB_FILE or not legacy.exists():
            return
        src = sqlite3.connect(legacy)
        try:
            dst = sqlite3.connect(self.path)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        legacy.replace(legacy.with_name(legacy.name + ".migrated"))
        log.info("Adopted legacy database %s -> %s", legacy.name, self.path.name)

    def _version(self, c: sqlite3.Connection) -> int:
        has_devices = c.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='devices'").fetchone()
        v = c.execute("PRAGMA user_version").fetchone()[0]
        if not has_devices:
            return -1  # fresh
        return v or 1  # an existing 0.3.x database has user_version 0 -> layout version 1

    def _backup(self, version: int) -> Path:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        target = self.path.with_name(f"{self.path.name}.bak-v{version}-{stamp}")
        src = sqlite3.connect(self.path)
        try:
            dst = sqlite3.connect(target)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        return target

    def init(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._adopt_legacy_file()
        with self._conn() as c:
            c.execute("PRAGMA journal_mode=WAL")
            version = self._version(c)
        if 0 < version < SCHEMA_VERSION:
            self.migrated_from = version
            self.backup_path = self._backup(version)
            log.info("Migrating database v%d -> v%d (backup: %s)", version, SCHEMA_VERSION,
                     self.backup_path.name)
            with self._conn() as c:
                self._migrate(c, version)
        elif version > SCHEMA_VERSION:
            raise RuntimeError(
                f"The database was written by a newer version (schema v{version}); "
                f"this program understands up to v{SCHEMA_VERSION}.")
        with self._conn() as c:
            fresh = version == -1
            c.executescript(SCHEMA)
            c.executescript(PROVISIONING_SCHEMA)
            self._ensure_device_columns(c)
            c.executescript(FLEET_SCHEMA)
            c.executescript(WALL_SCHEMA)
            self._ensure_wall_columns(c)
            c.executescript(SCREEN_SOURCE_SCHEMA)
            c.executescript(APP_ACCOUNTS_SCHEMA)
            self.appaccounts.import_legacy(c)
            self._ensure_default_wall(c)
            if version in (-1,) or (0 < version < 7):
                self._convert_legacy_locations(c)
            c.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            for k, v in DEFAULT_SETTINGS.items():
                c.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (k, v))
            # Favourites start with Netflix only. Other bundle IDs are added only
            # after being discovered from one of our own Apple TVs.
            c.execute(
                "INSERT OR IGNORE INTO favourites(bundle_id, name, added_at) VALUES (?, ?, ?)",
                (config.NETFLIX_BUNDLE_ID, "Netflix", now_iso()),
            )
            # Netflix is the one application with a known Google TV mapping.
            c.execute("UPDATE favourites SET android_id = ? WHERE bundle_id = ? AND android_id IS NULL",
                      (config.NETFLIX_ANDROID_PACKAGE, config.NETFLIX_BUNDLE_ID))
            if fresh:
                log.info("Created new database (schema v%d)", SCHEMA_VERSION)

    # ------------------------------ migrations --------------------------- #
    def _migrate(self, c: sqlite3.Connection, version: int) -> None:
        """Run every step from `version` up to SCHEMA_VERSION in one transaction."""
        c.execute("BEGIN")
        try:
            if version < 2:
                self._migrate_1_to_2(c)
            if version < 3:
                self._migrate_2_to_3(c)
            if version < 4:
                self._migrate_3_to_4(c)
            if version < 5:
                self._migrate_4_to_5(c)
            if version < 6:
                self._migrate_5_to_6(c)
            if version < 7:
                self._migrate_6_to_7(c)
            if version < 8:
                self._migrate_7_to_8(c)
            # v10 -> v11 adds two screen_walls columns: added idempotently by init() (_ensure_wall_columns)
            # v8 -> v9 adds device_screen_sources and v9 -> v10 the application account tables: both created idempotently by init(); nothing to alter
            c.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            c.execute("COMMIT")
        except Exception:
            c.execute("ROLLBACK")
            raise

    @staticmethod
    def _migrate_1_to_2(c: sqlite3.Connection) -> None:
        cols = {r[1] for r in c.execute("PRAGMA table_info(devices)")}
        for name, ddl in (
            ("location", "TEXT NOT NULL DEFAULT ''"),
            ("services", "TEXT"),
            ("last_connected", "TEXT"),
            ("discovery_method", "TEXT"),
            ("net_state", "TEXT"),
        ):
            if name not in cols:
                c.execute(f"ALTER TABLE devices ADD COLUMN {name} {ddl}")
        c.execute("""CREATE TABLE IF NOT EXISTS networks (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, cidr TEXT NOT NULL UNIQUE,
            enabled INTEGER NOT NULL DEFAULT 1, added_at TEXT NOT NULL,
            last_scanned TEXT, last_found INTEGER)""")
        c.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")

        def put(key: str, value: str) -> None:
            c.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (key, value))

        n = c.execute("SELECT COUNT(*) FROM devices").fetchone()[0]
        used = [r[0] for r in c.execute("SELECT DISTINCT grp FROM devices ORDER BY grp") if r[0]]
        groups = list(LEGACY_GROUPS)
        for g in used:
            if g not in groups:
                groups.append(g)
        put("groups", json.dumps(groups))
        # The 0.3.x release was installed on one yacht and always showed "DESTINY".
        # Keep that wording for an upgraded install; fresh installs start unbranded.
        if n:
            put("site_name", "DESTINY")
            put("system_name", "APPLE TV FLEET MANAGEMENT")
            put("setup_complete", "true")
        # Existing devices were all reached by a targeted mDNS scan.
        c.execute("UPDATE devices SET discovery_method = 'mdns-unicast' WHERE discovery_method IS NULL")
        c.execute("UPDATE devices SET net_state = CASE "
                  "WHEN status = 'online' AND companion_paired = 1 THEN 'paired' "
                  "WHEN status = 'online' THEN 'identified' "
                  "WHEN status = 'offline' THEN 'unreachable' END WHERE net_state IS NULL")

    @staticmethod
    def _migrate_2_to_3(c: sqlite3.Connection) -> None:
        """Single `devices.grp` column + settings list  ->  groups / device_groups tables.

        Every group that was configured or in use becomes a group; every device keeps its
        membership. The old `grp` column stays in place (SQLite cannot cheaply drop it on every
        supported version) but is no longer read or written."""
        cols = {r[1] for r in c.execute("PRAGMA table_info(devices)")}
        if "discovery_sources" not in cols:
            c.execute("ALTER TABLE devices ADD COLUMN discovery_sources TEXT")
        ncols = {r[1] for r in c.execute("PRAGMA table_info(networks)")}
        if "source" not in ncols:
            c.execute("ALTER TABLE networks ADD COLUMN source TEXT NOT NULL DEFAULT 'manual'")
        c.execute("""CREATE TABLE IF NOT EXISTS groups (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT 'manual',
            rule TEXT, created_at TEXT NOT NULL)""")
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS groups_name_nocase ON groups(name COLLATE NOCASE)")
        c.execute("""CREATE TABLE IF NOT EXISTS device_groups (
            device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
            group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
            PRIMARY KEY (device_id, group_id))""")
        c.execute("CREATE INDEX IF NOT EXISTS device_groups_group ON device_groups(group_id)")
        row = c.execute("SELECT value FROM settings WHERE key = 'groups'").fetchone()
        names = _json_list(row[0] if row else None)
        if "grp" in cols:
            for (g,) in c.execute("SELECT DISTINCT grp FROM devices ORDER BY grp").fetchall():
                if g and g.casefold() not in {n.casefold() for n in names}:
                    names.append(g)
        ids: Dict[str, int] = {}
        for n in names:
            n = " ".join(str(n).split())[:MAX_GROUP_NAME]
            if n and n.casefold() not in ids:
                cur = c.execute("INSERT INTO groups(name, kind, created_at) VALUES (?, 'manual', ?)",
                                (n, now_iso()))
                ids[n.casefold()] = cur.lastrowid
        if "grp" in cols:
            for dev_id, g in c.execute("SELECT id, grp FROM devices").fetchall():
                gid = ids.get(" ".join((g or "").split()).casefold())
                if gid:
                    c.execute("INSERT OR IGNORE INTO device_groups(device_id, group_id) VALUES (?, ?)",
                              (dev_id, gid))
        c.execute("DELETE FROM settings WHERE key = 'groups'")

    @staticmethod
    def _migrate_3_to_4(c: sqlite3.Connection) -> None:
        """Add the device platform. Every existing row is an Apple TV; nothing else is touched
        (names, groups, identifiers, pairing flags, service cache and network info all stay)."""
        cols = {r[1] for r in c.execute("PRAGMA table_info(devices)")}
        if "provider" not in cols:
            c.execute("ALTER TABLE devices ADD COLUMN provider TEXT NOT NULL DEFAULT 'APPLE_TV'")
        if "provider_data" not in cols:
            c.execute("ALTER TABLE devices ADD COLUMN provider_data TEXT")
        c.execute("UPDATE devices SET provider = 'APPLE_TV' WHERE provider IS NULL OR provider = ''")

    @staticmethod
    def _migrate_4_to_5(c: sqlite3.Connection) -> None:
        """Logical applications: favourites gain an Android mapping; saved fleet actions get a table.
        Nothing existing is changed or removed."""
        cols = {r[1] for r in c.execute("PRAGMA table_info(favourites)")}
        if "android_id" not in cols:
            c.execute("ALTER TABLE favourites ADD COLUMN android_id TEXT")
        c.execute("""CREATE TABLE IF NOT EXISTS fleet_actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, target_type TEXT NOT NULL DEFAULT 'all',
            target_ids TEXT NOT NULL DEFAULT '[]', action TEXT NOT NULL, params TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL)""")

    @staticmethod
    def _migrate_5_to_6(c: sqlite3.Connection) -> None:
        """Application provisioning tables. Purely additive: devices, credentials references, groups,
        favourites, saved fleet actions, networks, branding and settings are not touched."""
        # The tables are created by init() (CREATE TABLE IF NOT EXISTS, right after the migrations), so a
        # database upgraded from v5 and a fresh one end up identical. Nothing to alter here.

    @staticmethod
    def _migrate_6_to_7(c: sqlite3.Connection) -> None:
        """Fleet management. The new tables and the new devices columns are created by init() right after
        the migrations (idempotent), and legacy flat locations are converted there too - so this step only
        has to make sure the DEVICES columns exist before anything reads them."""
        Database._ensure_device_columns(c)

    @staticmethod
    def _migrate_7_to_8(c: sqlite3.Connection) -> None:
        """Screen Wall. Purely additive: the two wall tables, their indexes and the device-delete trigger are
        created by init() (idempotent) right after the migrations, and the default "Main Wall" with its 25
        empty slots is created there too. No existing table is altered."""

    @staticmethod
    def _ensure_wall_columns(c: sqlite3.Connection) -> None:
        """0.21.0 (v11): walls made before this version get size 25 (unchanged picture) and no group."""
        cols = {r[1] for r in c.execute("PRAGMA table_info(screen_walls)")}
        if "size" not in cols:
            c.execute("ALTER TABLE screen_walls ADD COLUMN size INTEGER NOT NULL DEFAULT 25")
        if "group_id" not in cols:
            c.execute("ALTER TABLE screen_walls ADD COLUMN group_id INTEGER REFERENCES groups(id) ON DELETE SET NULL")

    @staticmethod
    def _ensure_default_wall(c: sqlite3.Connection) -> None:
        """A database without any wall (fresh install, or just upgraded from <= v7) gets exactly one:
        "Main Wall", the default, automatic size (positions 1-25 kept as slots). Existing walls are never touched."""
        if c.execute("SELECT 1 FROM screen_walls LIMIT 1").fetchone():
            return
        when = now_iso()
        cur = c.execute("INSERT INTO screen_walls(name, is_default, created_at, updated_at) VALUES (?,?,?,?)",
                        ("Main Wall", 1, when, when))
        cols = {r[1] for r in c.execute("PRAGMA table_info(screen_walls)")}
        if "size" in cols:        # 0.29.0: a fresh install's wall is automatic (one screen, grows) - no wall of empty boxes
            c.execute("UPDATE screen_walls SET size=-1 WHERE id=?", (cur.lastrowid,))
        for pos in range(1, 26):
            c.execute("INSERT INTO screen_wall_slots(wall_id, position, created_at, updated_at) VALUES (?,?,?,?)",
                      (cur.lastrowid, pos, when, when))

    @staticmethod
    def _ensure_device_columns(c: sqlite3.Connection) -> None:
        have = {r[1] for r in c.execute("PRAGMA table_info(devices)")}
        for name, ddl in DEVICE_COLUMNS_V7.items():
            if name not in have:
                c.execute(f"ALTER TABLE devices ADD COLUMN {name} {ddl}")

    @staticmethod
    def _convert_legacy_locations(c: sqlite3.Connection) -> None:
        """Flat `devices.location` text (and the settings location list) -> AREA nodes under a default site.
        Only runs for an upgrade (or a brand-new file, where it is a no-op). The old text is left in place."""
        names = [r[0] for r in c.execute(
            "SELECT DISTINCT location FROM devices WHERE location IS NOT NULL AND TRIM(location) != '' "
            "AND location_id IS NULL")]
        row = c.execute("SELECT value FROM settings WHERE key='locations'").fetchone()
        try:
            listed = [str(x) for x in json.loads(row[0])] if row else []
        except ValueError:
            listed = []
        names = list(dict.fromkeys(names + [n for n in listed if n.strip()]))
        if not names:
            return
        site = c.execute("SELECT id FROM sites ORDER BY id LIMIT 1").fetchone()
        if site is None:
            sn = c.execute("SELECT value FROM settings WHERE key='site_name'").fetchone()
            site_id = c.execute("INSERT INTO sites(name, created_at) VALUES (?,?)",
                                ((sn[0] if sn and sn[0].strip() else "Site"), now_iso())).lastrowid
        else:
            site_id = site[0]
        for i, name in enumerate(names):
            ex = c.execute("SELECT id FROM locations WHERE site_id=? AND parent_id IS NULL AND name=? "
                           "COLLATE NOCASE", (site_id, name.strip())).fetchone()
            lid = ex[0] if ex else c.execute(
                "INSERT INTO locations(site_id, parent_id, name, type, sort_order) VALUES (?,NULL,?,'AREA',?)",
                (site_id, name.strip(), i)).lastrowid
            c.execute("UPDATE devices SET location_id=? WHERE location=? AND location_id IS NULL",
                      (lid, name))

    # ------------------------------ devices ------------------------------ #
    @staticmethod
    def _device(row: sqlite3.Row) -> Dict[str, Any]:
        def load(col: str, default: Any) -> Any:
            if row[col]:
                try:
                    return json.loads(row[col])
                except ValueError:
                    return default
            return default

        return {
            "id": row["id"],
            "identifier": row["identifier"],
            "room_name": row["room_name"],
            "name": row["atv_name"],
            "ip": row["ip"],
            "model": row["model"],
            "tvos_version": row["tvos_version"],
            "build": row["build"],
            "deck": row["deck"],
            "location": row["location"],
            "notes": row["notes"],
            "status": row["status"],
            "last_seen": row["last_seen"],
            "companion_paired": None if row["companion_paired"] is None else bool(row["companion_paired"]),
            "provider": row["provider"] or "APPLE_TV",
            "platform": PLATFORM_SHORT.get(row["provider"] or "APPLE_TV", "Apple TV"),
            "platform_label": PLATFORM_LABELS.get(row["provider"] or "APPLE_TV", "Apple TV"),
            "capabilities": capabilities_for(row["provider"] or "APPLE_TV"),
            "keys": keys_for(row["provider"] or "APPLE_TV"),
            # `companion_paired` is the stored "control credentials accepted" flag for EVERY provider
            # (historic column name); `paired` is the provider-neutral name the API/GUI should use.
            "paired": None if row["companion_paired"] is None else bool(row["companion_paired"]),
            "provider_data": load("provider_data", {}),
            "current_app": row["current_app"],
            "power_state": row["power_state"] if "power_state" in row.keys() else None,
            "volume": load("volume", None) if "volume" in row.keys() else None,
            "protocols": load("protocols", []),
            "services": load("services", None),
            "last_connected": row["last_connected"],
            "discovery_method": row["discovery_method"],
            "discovery_sources": load("discovery_sources", []),
            "net_state": row["net_state"],
            "added_at": row["added_at"],
            "groups": [], "group_ids": [],   # filled in by _with_groups()
            "tags": [], "tag_ids": [],       # filled in by _with_groups()
            # --- 0.10.0 fleet management (UNKNOWN is shown by the GUI for None; never fabricated) ---
            "location_id": row["location_id"], "location_path": row["location"] or "",
            "serial": row["serial"], "mac": row["mac"], "hostname": row["hostname"],
            "install_date": row["install_date"], "commission_date": row["commission_date"],
            "commission_status": row["commission_status"], "lifecycle": row["lifecycle"],
            "maintenance": {"enabled": bool(row["maintenance_enabled"]),
                            "reason": row["maintenance_reason"],
                            "started_at": row["maintenance_started_at"],
                            "expected_end": row["maintenance_expected_end"]},
            "replaced_by_device_id": row["replaced_by_device_id"],
            "replacement_of_device_id": row["replacement_of_device_id"],
            "replacement_date": row["replacement_date"],
            "last_command_at": row["last_command_at"],
            "last_command_success_at": row["last_command_success_at"],
            "last_discovery_at": row["last_discovery_at"],
            "verification": row["verification"],
            "simulated": bool(((load("provider_data", {}) or {}).get("simulated"))),
        }

    def _with_groups(self, c: sqlite3.Connection, devices: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        by_id: Dict[int, Dict[str, Any]] = {d["id"]: d for d in devices}
        if not by_id:
            return devices
        for r in c.execute("""SELECT dg.device_id, g.id, g.name FROM device_groups dg
                              JOIN groups g ON g.id = dg.group_id
                              ORDER BY g.name COLLATE NOCASE"""):
            d = by_id.get(r["device_id"])
            if d is not None:
                d["groups"].append({"id": r["id"], "name": r["name"]})
                d["group_ids"].append(r["id"])
        for r in c.execute("""SELECT dt.device_id, t.id, t.name FROM device_tags dt
                              JOIN tags t ON t.id = dt.tag_id ORDER BY t.name COLLATE NOCASE"""):
            d = by_id.get(r["device_id"])
            if d is not None:
                d["tags"].append({"id": r["id"], "name": r["name"]})
                d["tag_ids"].append(r["id"])
        paths = _location_paths(c)
        for d in devices:
            if d.get("location_id") in paths:
                d["location_path"] = paths[d["location_id"]]
        return devices

    def list_devices(self) -> List[Dict[str, Any]]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM devices ORDER BY room_name COLLATE NOCASE").fetchall()
            return self._with_groups(c, [self._device(r) for r in rows])

    def count_devices(self) -> int:
        with self._conn() as c:
            return c.execute("SELECT COUNT(*) FROM devices").fetchone()[0]

    def get_device(self, device_id: int) -> Optional[Dict[str, Any]]:
        with self._conn() as c:
            row = c.execute("SELECT * FROM devices WHERE id = ?", (device_id,)).fetchone()
            return self._with_groups(c, [self._device(row)])[0] if row else None

    def get_by_identifier(self, identifier: str) -> Optional[Dict[str, Any]]:
        with self._conn() as c:
            row = c.execute("SELECT * FROM devices WHERE identifier = ?", (identifier,)).fetchone()
            return self._with_groups(c, [self._device(row)])[0] if row else None

    def get_by_ip(self, ip: str) -> Optional[Dict[str, Any]]:
        with self._conn() as c:
            row = c.execute("SELECT * FROM devices WHERE ip = ?", (ip,)).fetchone()
            return self._with_groups(c, [self._device(row)])[0] if row else None

    def add_device(self, *, identifier: str, room_name: str, ip: str, atv_name: Optional[str] = None,
                   model: Optional[str] = None, tvos_version: Optional[str] = None,
                   build: Optional[str] = None, group_ids: Optional[List[int]] = None, deck: str = "",
                   notes: str = "", companion_paired: Optional[bool] = None,
                   protocols: Optional[list] = None, location: str = "",
                   services: Optional[dict] = None, discovery_method: Optional[str] = None,
                   net_state: Optional[str] = None,
                   discovery_sources: Optional[List[str]] = None,
                   provider: str = "APPLE_TV", provider_data: Optional[dict] = None) -> Dict[str, Any]:
        if provider not in PROVIDERS:
            raise ValueError(f"unknown provider: {provider}")
        with self._conn() as c:
            cur = c.execute(
                """INSERT INTO devices(identifier, room_name, atv_name, ip, model, tvos_version, build,
                       deck, notes, status, companion_paired, protocols, added_at,
                       location, services, discovery_method, net_state, discovery_sources,
                       provider, provider_data)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (identifier, room_name, atv_name, ip, model, tvos_version, build, deck, notes,
                 "unknown", None if companion_paired is None else int(companion_paired),
                 json.dumps(protocols or []), now_iso(), location,
                 json.dumps(services) if services else None, discovery_method, net_state,
                 json.dumps(sorted(set(discovery_sources or []))),
                 provider, json.dumps(provider_data) if provider_data else None),
            )
            new_id = cur.lastrowid
            for gid in dict.fromkeys(group_ids or []):
                c.execute("INSERT OR IGNORE INTO device_groups(device_id, group_id) "
                          "SELECT ?, id FROM groups WHERE id = ?", (new_id, gid))
        return self.get_device(new_id)  # type: ignore[return-value]

    def update_device(self, device_id: int, **fields: Any) -> Optional[Dict[str, Any]]:
        cols, vals = [], []
        for k, v in fields.items():
            if k not in EDITABLE:
                raise ValueError(f"field not editable: {k}")
            if k == "protocols":
                v = json.dumps(v or [])
            elif k == "services":
                v = json.dumps(v) if v else None
            elif k == "discovery_sources":
                v = json.dumps(sorted(set(v or [])))
            elif k == "provider_data":
                v = json.dumps(v) if v else None
            elif k == "companion_paired" and v is not None:
                v = int(v)
            elif k == "net_state" and v is not None and v not in NET_STATES:
                raise ValueError(f"unknown net_state: {v}")
            cols.append(f"{k} = ?")
            vals.append(v)
        if cols:
            with self._conn() as c:
                c.execute(f"UPDATE devices SET {', '.join(cols)} WHERE id = ?", (*vals, device_id))
        return self.get_device(device_id)

    def delete_device(self, device_id: int) -> bool:
        with self._conn() as c:
            return c.execute("DELETE FROM devices WHERE id = ?", (device_id,)).rowcount > 0

    # ------------------------------ settings ----------------------------- #
    def get_settings(self) -> Dict[str, str]:
        with self._conn() as c:
            rows = c.execute("SELECT key, value FROM settings").fetchall()
        out = dict(DEFAULT_SETTINGS)
        out.update({r["key"]: r["value"] for r in rows})
        return out

    def set_setting(self, key: str, value: str) -> None:
        if key not in DEFAULT_SETTINGS:
            raise ValueError(f"unknown setting: {key}")
        with self._conn() as c:
            c.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))

    # ---- locations: an ordered list kept in settings ---- #
    def get_locations(self) -> List[str]:
        return _json_list(self.get_settings()["locations"])

    def set_list(self, key: str, values: List[str]) -> List[str]:
        """Store a de-duplicated (case-insensitive) ordered list. key: locations."""
        if key != "locations":
            raise ValueError(key)
        seen, clean = set(), []
        for v in values:
            v = " ".join(str(v).split())[:40]
            if v and v.casefold() not in seen:
                seen.add(v.casefold())
                clean.append(v)
        self.set_setting(key, json.dumps(clean))
        return clean

    def ensure_in_list(self, key: str, value: str) -> str:
        """Add `value` to the configured list if missing; return the canonical spelling."""
        value = " ".join((value or "").split())[:40]
        if not value:
            return value
        current = _json_list(self.get_settings()[key])
        for existing in current:
            if existing.casefold() == value.casefold():
                return existing
        self.set_list(key, current + [value])
        return value

    # ------------------------------ groups ------------------------------- #
    # A group is just a name + description; membership lives in device_groups so one device can
    # be in any number of groups. kind='smart' (rule based membership) is reserved: the schema
    # carries it, nothing creates or evaluates it yet.
    @staticmethod
    def _clean_group_name(name: Any) -> str:
        name = " ".join(str(name or "").split())
        if not name:
            raise GroupError("BAD_NAME", "A GROUP NEEDS A NAME")
        if len(name) > MAX_GROUP_NAME:
            raise GroupError("BAD_NAME", f"GROUP NAME IS TOO LONG (LIMIT {MAX_GROUP_NAME} CHARACTERS)")
        return name

    @staticmethod
    def _group(row: sqlite3.Row, members: Optional[List[int]] = None) -> Dict[str, Any]:
        return {"id": row["id"], "name": row["name"], "description": row["description"],
                "kind": row["kind"], "created_at": row["created_at"],
                "device_ids": members or [], "member_count": len(members or [])}

    def _group_members(self, c: sqlite3.Connection, group_id: int, kind: str = "manual") -> List[int]:
        if kind != "manual":   # smart groups: rule evaluation is intentionally not built yet
            return []
        return [r[0] for r in c.execute(
            "SELECT dg.device_id FROM device_groups dg JOIN devices d ON d.id = dg.device_id "
            "WHERE dg.group_id = ? ORDER BY d.room_name COLLATE NOCASE", (group_id,))]

    def list_groups(self) -> List[Dict[str, Any]]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM groups ORDER BY name COLLATE NOCASE").fetchall()
            return [self._group(r, self._group_members(c, r["id"], r["kind"])) for r in rows]

    def get_group(self, group_id: int) -> Optional[Dict[str, Any]]:
        with self._conn() as c:
            r = c.execute("SELECT * FROM groups WHERE id = ?", (group_id,)).fetchone()
            return self._group(r, self._group_members(c, r["id"], r["kind"])) if r else None

    def find_group(self, name: str) -> Optional[Dict[str, Any]]:
        wanted = " ".join((name or "").split()).casefold()
        return next((g for g in self.list_groups() if g["name"].casefold() == wanted), None)

    def create_group(self, name: str, description: str = "") -> Dict[str, Any]:
        name = self._clean_group_name(name)
        description = " ".join((description or "").split())[:MAX_GROUP_DESCRIPTION]
        if self.find_group(name):
            raise GroupError("DUPLICATE", f"A GROUP CALLED '{name.upper()}' ALREADY EXISTS")
        with self._conn() as c:
            cur = c.execute("INSERT INTO groups(name, description, kind, created_at) VALUES (?,?,?,?)",
                            (name, description, "manual", now_iso()))
            new_id = cur.lastrowid
        return self.get_group(new_id)  # type: ignore[return-value]

    def ensure_group(self, name: str) -> Dict[str, Any]:
        """The group with this name (any capitalisation), created if it does not exist yet."""
        return self.find_group(name) or self.create_group(name)

    def update_group(self, group_id: int, name: Optional[str] = None,
                     description: Optional[str] = None) -> Optional[Dict[str, Any]]:
        g = self.get_group(group_id)
        if g is None:
            return None
        sets, vals = [], []
        if name is not None:
            name = self._clean_group_name(name)
            other = self.find_group(name)
            if other and other["id"] != group_id:
                raise GroupError("DUPLICATE", f"A GROUP CALLED '{name.upper()}' ALREADY EXISTS")
            sets.append("name = ?"); vals.append(name)
        if description is not None:
            sets.append("description = ?")
            vals.append(" ".join(description.split())[:MAX_GROUP_DESCRIPTION])
        if sets:
            with self._conn() as c:
                c.execute(f"UPDATE groups SET {', '.join(sets)} WHERE id = ?", (*vals, group_id))
        return self.get_group(group_id)

    def delete_group(self, group_id: int) -> Optional[int]:
        """Delete the group only. Its devices are untouched (memberships cascade away).
        Returns how many devices were in it, or None if there was no such group."""
        g = self.get_group(group_id)
        if g is None:
            return None
        with self._conn() as c:
            c.execute("DELETE FROM groups WHERE id = ?", (group_id,))
        return g["member_count"]

    def set_device_groups(self, device_id: int, group_ids: Iterable[int]) -> None:
        wanted = list(dict.fromkeys(group_ids))
        with self._conn() as c:
            c.execute("DELETE FROM device_groups WHERE device_id = ?", (device_id,))
            for gid in wanted:
                c.execute("INSERT OR IGNORE INTO device_groups(device_id, group_id) "
                          "SELECT ?, id FROM groups WHERE id = ? AND kind = 'manual'", (device_id, gid))

    def add_to_group(self, group_id: int, device_ids: Iterable[int]) -> int:
        added = 0
        with self._conn() as c:
            for did in dict.fromkeys(device_ids):
                added += c.execute(
                    "INSERT OR IGNORE INTO device_groups(device_id, group_id) "
                    "SELECT d.id, g.id FROM devices d, groups g "
                    "WHERE d.id = ? AND g.id = ? AND g.kind = 'manual'", (did, group_id)).rowcount
        return added

    def remove_from_group(self, group_id: int, device_ids: Iterable[int]) -> int:
        removed = 0
        with self._conn() as c:
            for did in dict.fromkeys(device_ids):
                removed += c.execute("DELETE FROM device_groups WHERE group_id = ? AND device_id = ?",
                                     (group_id, did)).rowcount
        return removed

    def devices_in_groups(self, group_ids: Iterable[int]) -> List[int]:
        """UNION of the members of several groups: each device once, in room-name order."""
        ids = list(dict.fromkeys(group_ids))
        if not ids:
            return []
        with self._conn() as c:
            seen: Dict[int, None] = {}
            for gid in ids:
                r = c.execute("SELECT kind FROM groups WHERE id = ?", (gid,)).fetchone()
                if r is None:
                    continue
                for did in self._group_members(c, gid, r["kind"]):
                    seen.setdefault(did)
            if not seen:
                return []
            marks = ",".join("?" * len(seen))
            return [r[0] for r in c.execute(
                f"SELECT id FROM devices WHERE id IN ({marks}) ORDER BY room_name COLLATE NOCASE",
                tuple(seen))]

    # ----------------------------- favourites ---------------------------- #
    def list_favourites(self) -> List[Dict[str, Optional[str]]]:
        with self._conn() as c:
            rows = c.execute("SELECT bundle_id, name, android_id FROM favourites ORDER BY added_at, name").fetchall()
        return [{"bundle_id": r["bundle_id"], "name": r["name"], "apple_id": r["bundle_id"],
                 "android_id": r["android_id"]} for r in rows]

    def add_favourite(self, bundle_id: str, name: str, android_id: Optional[str] = None) -> None:
        with self._conn() as c:
            keep = c.execute("SELECT android_id, added_at FROM favourites WHERE bundle_id = ?", (bundle_id,)).fetchone()
            c.execute("INSERT OR REPLACE INTO favourites(bundle_id, name, added_at, android_id) VALUES (?,?,?,?)",
                      (bundle_id, name, keep["added_at"] if keep else now_iso(),
                       android_id if android_id is not None else (keep["android_id"] if keep else None)))

    def remove_favourite(self, bundle_id: str) -> bool:
        with self._conn() as c:
            return c.execute("DELETE FROM favourites WHERE bundle_id = ?", (bundle_id,)).rowcount > 0

    # ------------------------- saved fleet actions ------------------------ #
    @staticmethod
    def _fleet_action(r: sqlite3.Row) -> Dict[str, Any]:
        def load(v: str, d: Any) -> Any:
            try:
                return json.loads(v)
            except (TypeError, ValueError):
                return d
        return {"id": r["id"], "name": r["name"], "target_type": r["target_type"],
                "target_ids": load(r["target_ids"], []), "action": r["action"],
                "params": load(r["params"], {}), "created_at": r["created_at"]}

    def list_fleet_actions(self) -> List[Dict[str, Any]]:
        with self._conn() as c:
            return [self._fleet_action(r) for r in c.execute("SELECT * FROM fleet_actions ORDER BY id")]

    def get_fleet_action(self, action_id: int) -> Optional[Dict[str, Any]]:
        with self._conn() as c:
            r = c.execute("SELECT * FROM fleet_actions WHERE id = ?", (action_id,)).fetchone()
        return self._fleet_action(r) if r else None

    def save_fleet_action(self, name: str, target_type: str, target_ids: List[int], action: str,
                          params: Dict[str, Any], action_id: Optional[int] = None) -> int:
        with self._conn() as c:
            if action_id is not None:
                c.execute("UPDATE fleet_actions SET name=?, target_type=?, target_ids=?, action=?, params=? WHERE id=?",
                          (name, target_type, json.dumps(target_ids), action, json.dumps(params), action_id))
                return action_id
            return c.execute(
                "INSERT INTO fleet_actions(name, target_type, target_ids, action, params, created_at) VALUES (?,?,?,?,?,?)",
                (name, target_type, json.dumps(target_ids), action, json.dumps(params), now_iso())).lastrowid

    def delete_fleet_action(self, action_id: int) -> bool:
        with self._conn() as c:
            return c.execute("DELETE FROM fleet_actions WHERE id = ?", (action_id,)).rowcount > 0


    # ------------------------- application provisioning ------------------------ #
    # No method here ever receives or returns a password. `secret_ref` is a vault entry name.
    def get_account(self, app_id: str) -> Optional[Dict[str, Any]]:
        with self._conn() as c:
            r = c.execute("SELECT * FROM app_accounts WHERE app_id = ?", (app_id,)).fetchone()
        return dict(r) if r else None

    def list_accounts(self) -> List[Dict[str, Any]]:
        with self._conn() as c:
            return [dict(r) for r in c.execute("SELECT * FROM app_accounts ORDER BY app_id")]

    def save_account(self, app_id: str, secret_ref: str, account_hint: str) -> None:
        now = now_iso()
        with self._conn() as c:
            c.execute("""INSERT INTO app_accounts(app_id, secret_ref, account_hint, verified_state, configured_at, updated_at)
                         VALUES (?,?,?,?,?,?)
                         ON CONFLICT(app_id) DO UPDATE SET secret_ref=excluded.secret_ref, account_hint=excluded.account_hint,
                         verified_state='CONFIGURED', updated_at=excluded.updated_at""",
                      (app_id, secret_ref, account_hint, "CONFIGURED", now, now))

    def delete_account(self, app_id: str) -> bool:
        with self._conn() as c:
            return c.execute("DELETE FROM app_accounts WHERE app_id = ?", (app_id,)).rowcount > 0

    def get_prov_status(self, device_id: int, app_id: str) -> Optional[Dict[str, Any]]:
        with self._conn() as c:
            r = c.execute("SELECT * FROM provisioning_status WHERE device_id = ? AND app_id = ?", (device_id, app_id)).fetchone()
        return dict(r) if r else None

    def list_prov_status(self, app_id: str) -> List[Dict[str, Any]]:
        with self._conn() as c:
            return [dict(r) for r in c.execute("SELECT * FROM provisioning_status WHERE app_id = ?", (app_id,))]

    def set_prov_status(self, device_id: int, app_id: str, state: str, *, attempt: bool = False, success: bool = False,
                        error_code: Optional[str] = None, confirmed_by: Optional[str] = None, note: str = "") -> None:
        """Upsert one device/application status. Only state words and timestamps: never a credential or token."""
        now = now_iso()
        with self._conn() as c:
            old = c.execute("SELECT * FROM provisioning_status WHERE device_id=? AND app_id=?", (device_id, app_id)).fetchone()
            last_attempt = now if attempt else (old["last_attempt"] if old else None)
            last_success = now if success else (old["last_success"] if old else None)
            code = error_code if error_code is not None else (None if success else (old["last_error_code"] if old else None))
            conf_at = now if confirmed_by else (old["confirmed_at"] if old else None)
            conf_by = confirmed_by if confirmed_by else (old["confirmed_by"] if old else None)
            c.execute("""INSERT INTO provisioning_status(device_id, app_id, state, last_attempt, last_success, last_error_code,
                         confirmed_at, confirmed_by, note) VALUES (?,?,?,?,?,?,?,?,?)
                         ON CONFLICT(device_id, app_id) DO UPDATE SET state=excluded.state, last_attempt=excluded.last_attempt,
                         last_success=excluded.last_success, last_error_code=excluded.last_error_code,
                         confirmed_at=excluded.confirmed_at, confirmed_by=excluded.confirmed_by, note=excluded.note""",
                      (device_id, app_id, state, last_attempt, last_success, code, conf_at, conf_by, note[:300]))

    def list_profile_mappings(self, app_id: str) -> List[Dict[str, Any]]:
        with self._conn() as c:
            return [dict(r) for r in c.execute(
                """SELECT m.id, m.app_id, m.group_id, g.name AS group_name, m.profile_name FROM profile_mappings m
                   JOIN groups g ON g.id = m.group_id WHERE m.app_id = ? ORDER BY g.name COLLATE NOCASE""", (app_id,))]

    def set_profile_mapping(self, app_id: str, group_id: int, profile_name: str) -> None:
        with self._conn() as c:
            if profile_name.strip():
                c.execute("""INSERT INTO profile_mappings(app_id, group_id, profile_name) VALUES (?,?,?)
                             ON CONFLICT(app_id, group_id) DO UPDATE SET profile_name=excluded.profile_name""",
                          (app_id, group_id, profile_name.strip()))
            else:
                c.execute("DELETE FROM profile_mappings WHERE app_id=? AND group_id=?", (app_id, group_id))

    def add_device_code(self, device_id: int, app_id: str, user_code: Optional[str], *, verification_uri: Optional[str] = None,
                        verification_uri_complete: Optional[str] = None, expires_at: Optional[str] = None,
                        retrieval_method: str = "UNKNOWN", status: str = "RECORDED") -> int:
        with self._conn() as c:
            return c.execute(
                """INSERT INTO device_code_challenges(device_id, app_id, user_code, verification_uri, verification_uri_complete,
                   expires_at, retrieval_method, status, created_at) VALUES (?,?,?,?,?,?,?,?,?)""",
                (device_id, app_id, user_code, verification_uri, verification_uri_complete, expires_at, retrieval_method,
                 status, now_iso())).lastrowid

    def list_device_codes(self, app_id: Optional[str] = None, device_id: Optional[int] = None) -> List[Dict[str, Any]]:
        q, a = "SELECT * FROM device_code_challenges WHERE 1=1", []
        if app_id:
            q += " AND app_id = ?"; a.append(app_id)
        if device_id is not None:
            q += " AND device_id = ?"; a.append(device_id)
        with self._conn() as c:
            return [dict(r) for r in c.execute(q + " ORDER BY id DESC", a)]

    def purge_device_codes(self, older_than_iso: str) -> int:
        """Activation codes are short-lived: the ones recorded before the cut-off are deleted."""
        with self._conn() as c:
            return c.execute("DELETE FROM device_code_challenges WHERE created_at < ?", (older_than_iso,)).rowcount

    def add_observation(self, device_id: int, app_id: str, kind: str, value: str, source: str = "operator") -> None:
        with self._conn() as c:
            c.execute("INSERT INTO provisioning_observations(device_id, app_id, at, kind, value, source) VALUES (?,?,?,?,?,?)",
                      (device_id, app_id, now_iso(), kind, value[:80], source))

    def list_observations(self, device_id: Optional[int] = None, app_id: Optional[str] = None, limit: int = 200) -> List[Dict[str, Any]]:
        q, a = "SELECT * FROM provisioning_observations WHERE 1=1", []
        if device_id is not None:
            q += " AND device_id = ?"; a.append(device_id)
        if app_id:
            q += " AND app_id = ?"; a.append(app_id)
        with self._conn() as c:
            return [dict(r) for r in c.execute(q + " ORDER BY id DESC LIMIT ?", (*a, limit))]

    def list_evidence(self) -> List[Dict[str, Any]]:
        with self._conn() as c:
            return [dict(r) for r in c.execute("SELECT * FROM capability_evidence")]

    def set_evidence(self, provider: str, app_id: str, feature: str, level: str, note: str = "",
                     source: str = "operator", device_model: str = "") -> None:
        with self._conn() as c:
            c.execute("""INSERT INTO capability_evidence(provider, app_id, feature, level, note, source, device_model, updated_at)
                         VALUES (?,?,?,?,?,?,?,?)
                         ON CONFLICT(provider, app_id, feature) DO UPDATE SET level=excluded.level, note=excluded.note,
                         source=excluded.source, device_model=excluded.device_model, updated_at=excluded.updated_at""",
                      (provider, app_id, feature, level, note[:300], source, device_model[:80], now_iso()))

    def add_report(self, device_id: Optional[int], app_id: str, kind: str, report_json: str) -> int:
        with self._conn() as c:
            return c.execute("INSERT INTO provisioning_reports(device_id, app_id, kind, created_at, report) VALUES (?,?,?,?,?)",
                             (device_id, app_id, kind, now_iso(), report_json)).lastrowid

    def get_report(self, report_id: int) -> Optional[Dict[str, Any]]:
        with self._conn() as c:
            r = c.execute("SELECT * FROM provisioning_reports WHERE id = ?", (report_id,)).fetchone()
        return dict(r) if r else None

    def list_reports(self, limit: int = 30) -> List[Dict[str, Any]]:
        with self._conn() as c:
            return [dict(r) for r in c.execute("SELECT id, device_id, app_id, kind, created_at FROM provisioning_reports ORDER BY id DESC LIMIT ?", (limit,))]

    # ------------------------------ networks ----------------------------- #
    @staticmethod
    def _network(row: sqlite3.Row) -> Dict[str, Any]:
        return {"id": row["id"], "name": row["name"], "cidr": row["cidr"],
                "enabled": bool(row["enabled"]), "added_at": row["added_at"],
                "last_scanned": row["last_scanned"], "last_found": row["last_found"],
                "source": row["source"]}

    def list_networks(self) -> List[Dict[str, Any]]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM networks ORDER BY "
                             "CASE source WHEN 'auto' THEN 0 WHEN 'manual' THEN 1 ELSE 2 END, id").fetchall()
        return [self._network(r) for r in rows]

    def get_network(self, network_id: int) -> Optional[Dict[str, Any]]:
        with self._conn() as c:
            row = c.execute("SELECT * FROM networks WHERE id = ?", (network_id,)).fetchone()
        return self._network(row) if row else None

    def add_network(self, name: str, cidr: str, enabled: bool = True,
                    source: str = "manual") -> Dict[str, Any]:
        if source not in NETWORK_SOURCES:
            raise ValueError(f"unknown network source: {source}")
        with self._conn() as c:
            cur = c.execute("INSERT INTO networks(name, cidr, enabled, added_at, source) VALUES (?,?,?,?,?)",
                            (name, cidr, int(enabled), now_iso(), source))
            new_id = cur.lastrowid
        return self.get_network(new_id)  # type: ignore[return-value]

    def update_network(self, network_id: int, **fields: Any) -> Optional[Dict[str, Any]]:
        allowed = {"name", "cidr", "enabled", "last_scanned", "last_found", "source"}
        cols, vals = [], []
        for k, v in fields.items():
            if k not in allowed:
                raise ValueError(k)
            cols.append(f"{k} = ?")
            vals.append(int(v) if k == "enabled" else v)
        if cols:
            with self._conn() as c:
                c.execute(f"UPDATE networks SET {', '.join(cols)} WHERE id = ?", (*vals, network_id))
        return self.get_network(network_id)

    def delete_network(self, network_id: int) -> bool:
        with self._conn() as c:
            return c.execute("DELETE FROM networks WHERE id = ?", (network_id,)).rowcount > 0
