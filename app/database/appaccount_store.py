"""Application accounts, assignments, readiness facts and provisioning history (schema v10).

This module stores NO secret. An account row holds `secret_ref` (the vault entry name) and a masked hint. Facts about a
device's application (installed, last observed sign-in condition, which account was last provisioned, when it was
verified) are stored with the time and the source (operator / automatic), so the readiness computation can tell
"we expect it to be signed in" from "we have verified it".

Account resolution (which account a device SHOULD have for an application):
    1. a DEVICE assignment (the override),
    2. a GROUP assignment of any group the device belongs to,
    3. a LOCATION assignment of the device's location, then its parent, grandparent ... (nearest wins).
Two different accounts reaching a device through two groups is a CONFLICT: no account is chosen and the device is
flagged until the operator resolves it with a device-level assignment. Nothing is guessed.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple

from app.database.db import now_iso
from app.database.fleet_store import StoreError
from app.services import redaction

SCOPES = ("DEVICE", "GROUP", "LOCATION")
AUTH_METHODS = ("TEXT_CREDENTIALS", "DEVICE_CODE", "ACCOUNT_LINK", "QR_ACTIVATION", "USER_ACTION_REQUIRED", "UNSUPPORTED")
AUTH_STATES = ("UNKNOWN", "SIGNED_OUT", "SIGNED_IN", "ACTIVATION_REQUIRED", "MFA_REQUIRED", "USER_ACTION")
MAX_NAME = 60


def _name(value: str) -> str:
    n = " ".join((value or "").split())
    if not n:
        raise StoreError("BAD_REQUEST", "AN ACCOUNT NAME IS REQUIRED", 422)
    if len(n) > MAX_NAME:
        raise StoreError("BAD_REQUEST", f"THE ACCOUNT NAME IS TOO LONG (MAX {MAX_NAME})", 422)
    if "@" in n:
        raise StoreError("BAD_REQUEST", "USE A FRIENDLY NAME LIKE 'GUEST STREAMING', NOT AN E-MAIL ADDRESS", 422)
    if any(ord(ch) < 32 for ch in n):
        raise StoreError("BAD_REQUEST", "THE ACCOUNT NAME CONTAINS INVALID CHARACTERS", 422)
    return n


class Resolver:
    """Resolves the expected account for many devices with a handful of queries."""

    def __init__(self, store: "AppAccountStore", app_id: Optional[str] = None) -> None:
        with store.db._conn() as c:
            q = "SELECT a.*, acc.display_name AS account_name FROM application_assignments a " \
                "JOIN application_accounts acc ON acc.id = a.account_id"
            args: Tuple = ()
            if app_id:
                q += " WHERE a.app_id = ?"
                args = (app_id,)
            self.rows = [dict(r) for r in c.execute(q, args)]
            self.parent = {r["id"]: r["parent_id"] for r in c.execute("SELECT id, parent_id FROM locations")}
            self.loc_name = {r["id"]: r["name"] for r in c.execute("SELECT id, name FROM locations")}
            self.group_name = {r["id"]: r["name"] for r in c.execute("SELECT id, name FROM groups")}
        self.by: Dict[Tuple[str, str, int], Dict[str, Any]] = {(r["app_id"], r["scope_type"], r["scope_id"]): r for r in self.rows}

    def _hit(self, app_id: str, scope: str, sid: int) -> Optional[Dict[str, Any]]:
        return self.by.get((app_id, scope, sid))

    @staticmethod
    def _out(row: Dict[str, Any], source: Dict[str, Any]) -> Dict[str, Any]:
        return {"account_id": row["account_id"], "account_name": row["account_name"], "expected_profile": row["expected_profile"],
                "source": source, "conflict": None}

    def resolve(self, device: Dict[str, Any], app_id: str) -> Dict[str, Any]:
        none = {"account_id": None, "account_name": None, "expected_profile": "", "source": None, "conflict": None}
        r = self._hit(app_id, "DEVICE", device["id"])
        if r:
            return self._out(r, {"type": "DEVICE", "id": device["id"], "name": device.get("room_name", "")})
        hits = [self._hit(app_id, "GROUP", g) for g in device.get("group_ids") or []]
        hits = [h for h in hits if h]
        if hits:
            if len({h["account_id"] for h in hits}) > 1:
                names = sorted({self.group_name.get(h["scope_id"], "?") for h in hits})
                return {**none, "conflict": {"reason": "TWO_GROUPS_DIFFERENT_ACCOUNTS", "groups": names}}
            h = hits[0]
            return self._out(h, {"type": "GROUP", "id": h["scope_id"], "name": self.group_name.get(h["scope_id"], "")})
        loc, seen = device.get("location_id"), set()
        while loc and loc not in seen:
            seen.add(loc)
            h = self._hit(app_id, "LOCATION", loc)
            if h:
                return self._out(h, {"type": "LOCATION", "id": loc, "name": self.loc_name.get(loc, "")})
            loc = self.parent.get(loc)
        return none


class AppAccountStore:
    def __init__(self, db) -> None:
        self.db = db

    # ----------------------------------------------------------------- legacy import
    def import_legacy(self, c) -> int:
        """0.9-0.12 kept ONE account per application in `app_accounts`. Copy each into the new table (the vault entry
        is reused through its reference). The old table and its vault entry are left exactly as they were."""
        try:
            rows = c.execute("SELECT app_id, secret_ref, account_hint FROM app_accounts").fetchall()
        except Exception:  # noqa: BLE001  (table missing on a brand-new DB before PROVISIONING_SCHEMA ran)
            return 0
        n = 0
        for r in rows:
            if c.execute("SELECT 1 FROM application_accounts WHERE secret_ref = ?", (r["secret_ref"],)).fetchone():
                continue
            label = {"netflix": "Netflix", "plex": "Plex", "disney": "Disney+", "prime": "Prime Video"}.get(r["app_id"], r["app_id"].title())
            name, k = f"{label} account", 2
            while c.execute("SELECT 1 FROM application_accounts WHERE app_id=? AND display_name=? COLLATE NOCASE", (r["app_id"], name)).fetchone():
                name, k = f"{label} account {k}", k + 1
            ts = now_iso()
            c.execute("INSERT INTO application_accounts(app_id, display_name, secret_ref, username_hint, notes, created_at, updated_at) "
                      "VALUES (?,?,?,?,?,?,?)", (r["app_id"], name, r["secret_ref"], r["account_hint"] or "",
                                                  "Imported from the single-account storage of an earlier version. Rename it.", ts, ts))
            n += 1
        return n

    # ----------------------------------------------------------------- accounts
    @staticmethod
    def _account(r) -> Dict[str, Any]:
        return {"id": r["id"], "app_id": r["app_id"], "display_name": r["display_name"], "username_hint": r["username_hint"],
                "credentials_configured": bool(r["secret_ref"]), "secret_ref": r["secret_ref"],
                "auth_method": r["auth_method"], "profile_name": r["profile_name"], "notes": r["notes"],
                "created_at": r["created_at"], "updated_at": r["updated_at"]}

    def list_accounts(self, app_id: Optional[str] = None) -> List[Dict[str, Any]]:
        with self.db._conn() as c:
            rows = c.execute("SELECT * FROM application_accounts" + (" WHERE app_id = ?" if app_id else "") +
                             " ORDER BY app_id, display_name COLLATE NOCASE", (app_id,) if app_id else ()).fetchall()
            counts = {r[0]: r[1] for r in c.execute("SELECT account_id, COUNT(*) FROM application_assignments GROUP BY account_id")}
        out = [self._account(r) for r in rows]
        for a in out:
            a["assignment_count"] = counts.get(a["id"], 0)
        return out

    def get_account(self, account_id: int) -> Optional[Dict[str, Any]]:
        with self.db._conn() as c:
            r = c.execute("SELECT * FROM application_accounts WHERE id = ?", (account_id,)).fetchone()
        return self._account(r) if r else None

    def create_account(self, app_id: str, display_name: str, *, auth_method: str = "TEXT_CREDENTIALS", profile_name: str = "",
                       notes: str = "") -> Dict[str, Any]:
        name = _name(display_name)
        if auth_method not in AUTH_METHODS:
            raise StoreError("BAD_REQUEST", "UNKNOWN AUTHENTICATION METHOD", 422)
        ts = now_iso()
        with self.db._conn() as c:
            if c.execute("SELECT 1 FROM application_accounts WHERE app_id=? AND display_name=? COLLATE NOCASE", (app_id, name)).fetchone():
                raise StoreError("DUPLICATE", f"AN ACCOUNT CALLED '{name.upper()}' ALREADY EXISTS FOR THIS APPLICATION", 409)
            cur = c.execute("INSERT INTO application_accounts(app_id, display_name, auth_method, profile_name, notes, created_at, updated_at) "
                            "VALUES (?,?,?,?,?,?,?)", (app_id, name, auth_method, " ".join((profile_name or "").split())[:60], (notes or "")[:500], ts, ts))
            aid = cur.lastrowid
        return self.get_account(aid)  # type: ignore[return-value]

    def update_account(self, account_id: int, **fields: Any) -> Dict[str, Any]:
        cur = self.get_account(account_id)
        if cur is None:
            raise StoreError("NOT_FOUND", "ACCOUNT NOT FOUND", 404)
        sets, args = [], []
        if fields.get("display_name") is not None:
            name = _name(fields["display_name"])
            with self.db._conn() as c:
                if c.execute("SELECT 1 FROM application_accounts WHERE app_id=? AND display_name=? COLLATE NOCASE AND id<>?",
                             (cur["app_id"], name, account_id)).fetchone():
                    raise StoreError("DUPLICATE", f"AN ACCOUNT CALLED '{name.upper()}' ALREADY EXISTS FOR THIS APPLICATION", 409)
            sets.append("display_name=?"); args.append(name)
        if fields.get("auth_method") is not None:
            if fields["auth_method"] not in AUTH_METHODS:
                raise StoreError("BAD_REQUEST", "UNKNOWN AUTHENTICATION METHOD", 422)
            sets.append("auth_method=?"); args.append(fields["auth_method"])
        if fields.get("profile_name") is not None:
            sets.append("profile_name=?"); args.append(" ".join(fields["profile_name"].split())[:60])
        if fields.get("notes") is not None:
            sets.append("notes=?"); args.append(fields["notes"][:500])
        if sets:
            with self.db._conn() as c:
                c.execute(f"UPDATE application_accounts SET {', '.join(sets)}, updated_at=? WHERE id=?", (*args, now_iso(), account_id))
        return self.get_account(account_id)  # type: ignore[return-value]

    def set_secret(self, account_id: int, secret_ref: Optional[str], hint: str = "") -> None:
        with self.db._conn() as c:
            c.execute("UPDATE application_accounts SET secret_ref=?, username_hint=?, updated_at=? WHERE id=?",
                      (secret_ref, hint if secret_ref else "", now_iso(), account_id))

    def delete_account(self, account_id: int) -> Optional[Dict[str, Any]]:
        a = self.get_account(account_id)
        if a is None:
            return None
        with self.db._conn() as c:
            c.execute("DELETE FROM application_accounts WHERE id=?", (account_id,))
        return a

    # ----------------------------------------------------------------- assignments
    def list_assignments(self, app_id: Optional[str] = None, account_id: Optional[int] = None) -> List[Dict[str, Any]]:
        q, args = "SELECT a.*, acc.display_name AS account_name FROM application_assignments a JOIN application_accounts acc ON acc.id=a.account_id WHERE 1=1", []
        if app_id:
            q += " AND a.app_id=?"; args.append(app_id)
        if account_id:
            q += " AND a.account_id=?"; args.append(account_id)
        with self.db._conn() as c:
            rows = [dict(r) for r in c.execute(q + " ORDER BY a.app_id, a.scope_type, a.scope_id", args)]
            names = {("DEVICE", r["id"]): r["room_name"] for r in c.execute("SELECT id, room_name FROM devices")}
            names.update({("GROUP", r["id"]): r["name"] for r in c.execute("SELECT id, name FROM groups")})
            names.update({("LOCATION", r["id"]): r["name"] for r in c.execute("SELECT id, name FROM locations")})
        for r in rows:
            r["scope_name"] = names.get((r["scope_type"], r["scope_id"]), "")
        return rows

    def set_assignment(self, app_id: str, scope_type: str, scope_id: int, account_id: int, expected_profile: str = "") -> Dict[str, Any]:
        if scope_type not in SCOPES:
            raise StoreError("BAD_REQUEST", "SCOPE MUST BE DEVICE, GROUP OR LOCATION", 422)
        acc = self.get_account(account_id)
        if acc is None:
            raise StoreError("NOT_FOUND", "ACCOUNT NOT FOUND", 404)
        if acc["app_id"] != app_id:
            raise StoreError("BAD_REQUEST", "THAT ACCOUNT BELONGS TO A DIFFERENT APPLICATION", 422)
        table = {"DEVICE": "devices", "GROUP": "groups", "LOCATION": "locations"}[scope_type]
        ts = now_iso()
        with self.db._conn() as c:
            if not c.execute(f"SELECT 1 FROM {table} WHERE id=?", (scope_id,)).fetchone():
                raise StoreError("NOT_FOUND", f"{scope_type} NOT FOUND", 404)
            c.execute("INSERT INTO application_assignments(app_id, scope_type, scope_id, account_id, expected_profile, created_at, updated_at) "
                      "VALUES (?,?,?,?,?,?,?) ON CONFLICT(app_id, scope_type, scope_id) DO UPDATE SET "
                      "account_id=excluded.account_id, expected_profile=excluded.expected_profile, updated_at=excluded.updated_at",
                      (app_id, scope_type, scope_id, account_id, " ".join((expected_profile or "").split())[:60], ts, ts))
        return {"app_id": app_id, "scope_type": scope_type, "scope_id": scope_id, "account_id": account_id}

    def remove_assignment(self, app_id: str, scope_type: str, scope_id: int) -> bool:
        with self.db._conn() as c:
            return c.execute("DELETE FROM application_assignments WHERE app_id=? AND scope_type=? AND scope_id=?",
                             (app_id, scope_type, scope_id)).rowcount > 0

    def resolver(self, app_id: Optional[str] = None) -> Resolver:
        return Resolver(self, app_id)

    # ----------------------------------------------------------------- facts per device and application
    @staticmethod
    def _state(r) -> Dict[str, Any]:
        d = dict(r)
        d["installed"] = None if d["installed"] is None else bool(d["installed"])
        return d

    def get_state(self, device_id: int, app_id: str) -> Optional[Dict[str, Any]]:
        with self.db._conn() as c:
            r = c.execute("SELECT * FROM device_application_state WHERE device_id=? AND app_id=?", (device_id, app_id)).fetchone()
        return self._state(r) if r else None

    def all_states(self, app_id: Optional[str] = None) -> Dict[Tuple[int, str], Dict[str, Any]]:
        with self.db._conn() as c:
            rows = c.execute("SELECT * FROM device_application_state" + (" WHERE app_id=?" if app_id else ""), (app_id,) if app_id else ()).fetchall()
        return {(r["device_id"], r["app_id"]): self._state(r) for r in rows}

    def upsert_state(self, device_id: int, app_id: str, **f: Any) -> None:
        allowed = {"installed", "installed_checked_at", "auth_state", "auth_observed_at", "auth_observed_by", "provisioned_account_id",
                   "provisioned_account_name", "last_provisioned_at", "last_verified_at", "verified_by", "activation_expires_at", "last_error"}
        bad = set(f) - allowed
        if bad:
            raise ValueError(f"unknown state fields: {sorted(bad)}")
        if "auth_state" in f and f["auth_state"] not in AUTH_STATES:
            raise StoreError("BAD_REQUEST", "UNKNOWN SIGN-IN STATE", 422)
        if "last_error" in f and f["last_error"] is not None:
            f["last_error"] = redaction.redact(str(f["last_error"]))[:200]
        if "installed" in f and f["installed"] is not None:
            f["installed"] = 1 if f["installed"] else 0
        ts = now_iso()
        with self.db._conn() as c:
            c.execute("INSERT OR IGNORE INTO device_application_state(device_id, app_id, updated_at) VALUES (?,?,?)", (device_id, app_id, ts))
            if f:
                c.execute(f"UPDATE device_application_state SET {', '.join(k + '=?' for k in f)}, updated_at=? WHERE device_id=? AND app_id=?",
                          (*f.values(), ts, device_id, app_id))

    # ----------------------------------------------------------------- history (no secrets, ever)
    def history_start(self, device_id: int, device_name: str, app_id: str, account_id: Optional[int], account_name: str,
                      operation_id: str, method: str = "") -> int:
        with self.db._conn() as c:
            return c.execute("INSERT INTO provisioning_history(device_id, device_name, app_id, account_id, account_name, operation_id, started_at, method) "
                             "VALUES (?,?,?,?,?,?,?,?)", (device_id, device_name, app_id, account_id, account_name, operation_id, now_iso(), method)).lastrowid

    def history_finish(self, history_id: int, result: str, *, verified_by: Optional[str] = None, error_code: Optional[str] = None, detail: str = "") -> None:
        with self.db._conn() as c:
            c.execute("UPDATE provisioning_history SET finished_at=?, result=?, verified_by=?, error_code=?, detail=? WHERE id=?",
                      (now_iso(), result, verified_by, error_code, redaction.redact(detail)[:300], history_id))

    def history_finish_open(self, history_id: int, result: str, detail: str = "") -> None:
        """Mark a run as waiting for a person (it has not finished: finished_at stays empty)."""
        with self.db._conn() as c:
            c.execute("UPDATE provisioning_history SET result=?, detail=? WHERE id=? AND finished_at IS NULL", (result, redaction.redact(detail)[:300], history_id))

    def history_interrupt_running(self) -> int:
        """Called at start-up: a run that was RUNNING when the program stopped did not finish. It is recorded as
        INTERRUPTED and nothing is assumed about the device."""
        with self.db._conn() as c:
            return c.execute("UPDATE provisioning_history SET result='INTERRUPTED', finished_at=?, detail='The controller stopped while this was running' "
                             "WHERE result IN ('RUNNING','NEEDS_ACTION')", (now_iso(),)).rowcount

    def list_history(self, device_id: Optional[int] = None, app_id: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        q, args = "SELECT * FROM provisioning_history WHERE 1=1", []
        if device_id:
            q += " AND device_id=?"; args.append(device_id)
        if app_id:
            q += " AND app_id=?"; args.append(app_id)
        with self.db._conn() as c:
            return [dict(r) for r in c.execute(q + " ORDER BY id DESC LIMIT ?", (*args, max(1, min(limit, 500))))]
