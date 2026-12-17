"""Fleet-management persistence (0.10.0): sites, locations, tags, saved views, maintenance, audit log,
command metrics, notifications, commissioning sessions and the device-replacement transaction.

Everything here is provider independent. Multi-table operations run inside ONE `with db._conn()` block, which
is a single SQLite transaction: an exception before the block ends discards every change in it.
"""
from __future__ import annotations

import json
from typing import Any, Dict, Iterable, List, Optional, Sequence

from app.database.db import LOCATION_TYPES, Database, _location_paths, now_iso
from app.services.redaction import redact, redact_obj

MAX_NAME = 80
MAINTENANCE_REASON_MAX = 200


class StoreError(ValueError):
    """A fleet-management operation was refused. `code` is machine readable, `message` is for the operator."""

    def __init__(self, code: str, message: str, status: int = 409, extra: Optional[dict] = None) -> None:
        super().__init__(message)
        self.code, self.message, self.status, self.extra = code, message, status, extra or {}


def _clean(name: Any, what: str = "NAME") -> str:
    n = " ".join(str(name or "").split())
    if not n:
        raise StoreError("BAD_REQUEST", f"{what} IS REQUIRED", 422)
    if len(n) > MAX_NAME:
        raise StoreError("BAD_REQUEST", f"{what} IS TOO LONG (MAX {MAX_NAME})", 422)
    return n


class FleetStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    # ------------------------------ sites -------------------------------- #
    def default_site_id(self, c) -> int:
        row = c.execute("SELECT id FROM sites ORDER BY id LIMIT 1").fetchone()
        if row:
            return row["id"]
        sn = c.execute("SELECT value FROM settings WHERE key='site_name'").fetchone()
        name = (sn["value"] if sn and sn["value"].strip() else "Site")
        return c.execute("INSERT INTO sites(name, created_at) VALUES (?,?)", (name, now_iso())).lastrowid

    def list_sites(self) -> List[Dict[str, Any]]:
        with self.db._conn() as c:
            self.default_site_id(c)
            return [dict(r) for r in c.execute("SELECT * FROM sites ORDER BY id")]

    def rename_site(self, site_id: int, name: str) -> Dict[str, Any]:
        name = _clean(name)
        with self.db._conn() as c:
            c.execute("UPDATE sites SET name=? WHERE id=?", (name, site_id))
            r = c.execute("SELECT * FROM sites WHERE id=?", (site_id,)).fetchone()
        if r is None:
            raise StoreError("NOT_FOUND", "SITE NOT FOUND", 404)
        return dict(r)

    # ----------------------------- locations ----------------------------- #
    def location_tree(self) -> Dict[str, Any]:
        with self.db._conn() as c:
            self.default_site_id(c)
            sites = [dict(r) for r in c.execute("SELECT * FROM sites ORDER BY id")]
            nodes = [dict(r) for r in c.execute(
                "SELECT * FROM locations ORDER BY sort_order, name COLLATE NOCASE")]
            direct = {r[0]: r[1] for r in c.execute(
                "SELECT location_id, COUNT(*) FROM devices WHERE location_id IS NOT NULL "
                "AND lifecycle='ACTIVE' GROUP BY location_id")}
            paths = _location_paths(c)
        by_id = {n["id"]: n for n in nodes}
        for n in nodes:
            n["children"], n["device_count"], n["path"] = [], direct.get(n["id"], 0), paths.get(n["id"], n["name"])
        roots: Dict[int, List[dict]] = {s["id"]: [] for s in sites}
        for n in nodes:
            p = by_id.get(n["parent_id"]) if n["parent_id"] else None
            (p["children"] if p else roots.setdefault(n["site_id"], [])).append(n)

        def total(n: dict) -> int:
            n["total_devices"] = n["device_count"] + sum(total(ch) for ch in n["children"])
            return n["total_devices"]
        for s in sites:
            s["children"] = roots.get(s["id"], [])
            s["total_devices"] = sum(total(n) for n in s["children"])
        with self.db._conn() as c:
            unassigned = c.execute("SELECT COUNT(*) FROM devices WHERE location_id IS NULL "
                                   "AND lifecycle='ACTIVE'").fetchone()[0]
        return {"sites": sites, "types": list(LOCATION_TYPES), "unassigned": unassigned}

    def get_location(self, loc_id: int) -> Optional[Dict[str, Any]]:
        with self.db._conn() as c:
            r = c.execute("SELECT * FROM locations WHERE id=?", (loc_id,)).fetchone()
            if r is None:
                return None
            d = dict(r)
            d["path"] = _location_paths(c).get(loc_id, d["name"])
            return d

    def create_location(self, name: str, parent_id: Optional[int] = None, type: str = "AREA",
                        site_id: Optional[int] = None, notes: str = "") -> Dict[str, Any]:
        name = _clean(name)
        type = (type or "AREA").upper()
        if type not in LOCATION_TYPES:
            raise StoreError("BAD_REQUEST", "UNKNOWN LOCATION TYPE", 422)
        with self.db._conn() as c:
            if parent_id:
                p = c.execute("SELECT site_id FROM locations WHERE id=?", (parent_id,)).fetchone()
                if p is None:
                    raise StoreError("NOT_FOUND", "PARENT LOCATION NOT FOUND", 404)
                site_id = p["site_id"]
            else:
                site_id = site_id or self.default_site_id(c)
                if c.execute("SELECT 1 FROM sites WHERE id=?", (site_id,)).fetchone() is None:
                    raise StoreError("NOT_FOUND", "SITE NOT FOUND", 404)
            dup = c.execute("SELECT 1 FROM locations WHERE site_id=? AND IFNULL(parent_id,0)=? AND name=? "
                            "COLLATE NOCASE", (site_id, parent_id or 0, name)).fetchone()
            if dup:
                raise StoreError("DUPLICATE", "A LOCATION WITH THAT NAME ALREADY EXISTS HERE")
            order = c.execute("SELECT IFNULL(MAX(sort_order),-1)+1 FROM locations WHERE site_id=? "
                              "AND IFNULL(parent_id,0)=?", (site_id, parent_id or 0)).fetchone()[0]
            lid = c.execute("INSERT INTO locations(site_id,parent_id,name,type,sort_order,notes) "
                            "VALUES (?,?,?,?,?,?)",
                            (site_id, parent_id, name, type, order, (notes or "").strip())).lastrowid
        return self.get_location(lid)  # type: ignore[return-value]

    def update_location(self, loc_id: int, *, name: Optional[str] = None, type: Optional[str] = None,
                        notes: Optional[str] = None, sort_order: Optional[int] = None,
                        parent_id: Any = "KEEP") -> Dict[str, Any]:
        with self.db._conn() as c:
            cur = c.execute("SELECT * FROM locations WHERE id=?", (loc_id,)).fetchone()
            if cur is None:
                raise StoreError("NOT_FOUND", "LOCATION NOT FOUND", 404)
            fields: Dict[str, Any] = {}
            if name is not None:
                fields["name"] = _clean(name)
            if type is not None:
                if type.upper() not in LOCATION_TYPES:
                    raise StoreError("BAD_REQUEST", "UNKNOWN LOCATION TYPE", 422)
                fields["type"] = type.upper()
            if notes is not None:
                fields["notes"] = notes.strip()
            if sort_order is not None:
                fields["sort_order"] = int(sort_order)
            if parent_id != "KEEP":
                new_parent = parent_id or None
                if new_parent:
                    self._check_no_cycle(c, loc_id, new_parent)
                    fields["site_id"] = c.execute("SELECT site_id FROM locations WHERE id=?",
                                                  (new_parent,)).fetchone()["site_id"]
                fields["parent_id"] = new_parent
            target_parent = fields.get("parent_id", cur["parent_id"])
            target_name = fields.get("name", cur["name"])
            dup = c.execute("SELECT 1 FROM locations WHERE id!=? AND site_id=? AND IFNULL(parent_id,0)=? "
                            "AND name=? COLLATE NOCASE",
                            (loc_id, fields.get("site_id", cur["site_id"]), target_parent or 0,
                             target_name)).fetchone()
            if dup:
                raise StoreError("DUPLICATE", "A LOCATION WITH THAT NAME ALREADY EXISTS HERE")
            if fields:
                c.execute(f"UPDATE locations SET {', '.join(k + '=?' for k in fields)} WHERE id=?",
                          (*fields.values(), loc_id))
                if "site_id" in fields:   # moved to another site: its subtree follows
                    self._cascade_site(c, loc_id, fields["site_id"])
            self._sync_location_text(c)
        return self.get_location(loc_id)  # type: ignore[return-value]

    @staticmethod
    def _cascade_site(c, loc_id: int, site_id: int) -> None:
        for r in c.execute("SELECT id FROM locations WHERE parent_id=?", (loc_id,)).fetchall():
            c.execute("UPDATE locations SET site_id=? WHERE id=?", (site_id, r["id"]))
            FleetStore._cascade_site(c, r["id"], site_id)

    @staticmethod
    def _check_no_cycle(c, loc_id: int, new_parent: int) -> None:
        cur, seen = new_parent, set()
        while cur and cur not in seen:
            if cur == loc_id:
                raise StoreError("CYCLE", "A LOCATION CANNOT BE MOVED INSIDE ITSELF", 422)
            seen.add(cur)
            r = c.execute("SELECT parent_id FROM locations WHERE id=?", (cur,)).fetchone()
            if r is None:
                raise StoreError("NOT_FOUND", "PARENT LOCATION NOT FOUND", 404)
            cur = r["parent_id"]

    @staticmethod
    def _sync_location_text(c) -> None:
        """Keep the legacy flat `devices.location` text equal to the full path (older screens read it)."""
        paths = _location_paths(c)
        for r in c.execute("SELECT id, location_id, location FROM devices WHERE location_id IS NOT NULL"):
            want = paths.get(r["location_id"], "")
            if want != r["location"]:
                c.execute("UPDATE devices SET location=? WHERE id=?", (want, r["id"]))

    def delete_location(self, loc_id: int, reassign_to: Any = "NONE", confirm: bool = False) -> Dict[str, Any]:
        """Empty locations delete freely. A location holding devices needs an explicit decision:
        `reassign_to` = another location id (devices move) or 0 (devices become unassigned) AND confirm=True.
        A location with children is always refused - move or delete the children first."""
        with self.db._conn() as c:
            row = c.execute("SELECT * FROM locations WHERE id=?", (loc_id,)).fetchone()
            if row is None:
                raise StoreError("NOT_FOUND", "LOCATION NOT FOUND", 404)
            kids = c.execute("SELECT COUNT(*) FROM locations WHERE parent_id=?", (loc_id,)).fetchone()[0]
            if kids:
                raise StoreError("HAS_CHILDREN", f"LOCATION HAS {kids} SUB-LOCATION(S) - MOVE OR DELETE THEM FIRST",
                                 409, {"children": kids})
            n = c.execute("SELECT COUNT(*) FROM devices WHERE location_id=?", (loc_id,)).fetchone()[0]
            moved = 0
            if n:
                if reassign_to == "NONE" or not confirm:
                    raise StoreError("HAS_DEVICES", f"LOCATION HAS {n} DEVICE(S) - CHOOSE WHERE THEY GO AND CONFIRM",
                                     409, {"devices": n})
                target = int(reassign_to or 0)
                if target == loc_id:
                    raise StoreError("BAD_REQUEST", "CHOOSE A DIFFERENT LOCATION", 422)
                if target and c.execute("SELECT 1 FROM locations WHERE id=?", (target,)).fetchone() is None:
                    raise StoreError("NOT_FOUND", "TARGET LOCATION NOT FOUND", 404)
                c.execute("UPDATE devices SET location_id=?, location=? WHERE location_id=?",
                          (target or None, _location_paths(c).get(target, "") if target else "", loc_id))
                moved = n
            c.execute("DELETE FROM locations WHERE id=?", (loc_id,))
        return {"deleted": True, "devices_moved": moved}

    def assign_location(self, device_ids: Sequence[int], location_id: Optional[int]) -> int:
        """Assign (or clear, with None) the location of several devices in one transaction."""
        with self.db._conn() as c:
            text = ""
            if location_id:
                if c.execute("SELECT 1 FROM locations WHERE id=?", (location_id,)).fetchone() is None:
                    raise StoreError("NOT_FOUND", "LOCATION NOT FOUND", 404)
                text = _location_paths(c).get(location_id, "")
            n = 0
            for did in dict.fromkeys(device_ids):
                n += c.execute("UPDATE devices SET location_id=?, location=? WHERE id=?",
                               (location_id or None, text, did)).rowcount
        return n

    def ensure_location_path(self, path: str) -> Optional[int]:
        """'Floor 2 / Room 5' (or a plain legacy name) -> the node id, creating missing nodes (AREA)."""
        parts = [p.strip() for p in (path or "").split("/") if p.strip()]
        if not parts:
            return None
        parent: Optional[int] = None
        node: Optional[dict] = None
        for p in parts:
            with self.db._conn() as c:
                site = None
                if parent:
                    site = c.execute("SELECT site_id FROM locations WHERE id=?", (parent,)).fetchone()["site_id"]
                else:
                    site = self.default_site_id(c)
                r = c.execute("SELECT id FROM locations WHERE site_id=? AND IFNULL(parent_id,0)=? AND name=? "
                              "COLLATE NOCASE", (site, parent or 0, p)).fetchone()
            node = {"id": r["id"]} if r else self.create_location(p, parent_id=parent)
            parent = node["id"]
        return parent

    # -------------------------------- tags ------------------------------- #
    def list_tags(self) -> List[Dict[str, Any]]:
        with self.db._conn() as c:
            return [dict(r) for r in c.execute(
                """SELECT t.id, t.name, COUNT(dt.device_id) AS device_count FROM tags t
                   LEFT JOIN device_tags dt ON dt.tag_id = t.id GROUP BY t.id ORDER BY t.name COLLATE NOCASE""")]

    def create_tag(self, name: str) -> Dict[str, Any]:
        name = _clean(name, "TAG")
        with self.db._conn() as c:
            ex = c.execute("SELECT id, name FROM tags WHERE name=?", (name,)).fetchone()
            if ex:
                raise StoreError("DUPLICATE", "TAG ALREADY EXISTS")
            tid = c.execute("INSERT INTO tags(name, created_at) VALUES (?,?)", (name, now_iso())).lastrowid
        return {"id": tid, "name": name, "device_count": 0}

    def ensure_tag(self, name: str) -> int:
        name = _clean(name, "TAG")
        with self.db._conn() as c:
            ex = c.execute("SELECT id FROM tags WHERE name=?", (name,)).fetchone()
            if ex:
                return ex["id"]
            return c.execute("INSERT INTO tags(name, created_at) VALUES (?,?)", (name, now_iso())).lastrowid

    def rename_tag(self, tag_id: int, name: str) -> Dict[str, Any]:
        name = _clean(name, "TAG")
        with self.db._conn() as c:
            if c.execute("SELECT 1 FROM tags WHERE id=?", (tag_id,)).fetchone() is None:
                raise StoreError("NOT_FOUND", "TAG NOT FOUND", 404)
            if c.execute("SELECT 1 FROM tags WHERE name=? AND id!=?", (name, tag_id)).fetchone():
                raise StoreError("DUPLICATE", "TAG ALREADY EXISTS")
            c.execute("UPDATE tags SET name=? WHERE id=?", (name, tag_id))
        return {"id": tag_id, "name": name}

    def delete_tag(self, tag_id: int) -> bool:
        with self.db._conn() as c:
            return c.execute("DELETE FROM tags WHERE id=?", (tag_id,)).rowcount > 0

    def tag_devices(self, tag_ids: Sequence[int], device_ids: Sequence[int], remove: bool = False) -> int:
        n = 0
        with self.db._conn() as c:
            for t in dict.fromkeys(tag_ids):
                if c.execute("SELECT 1 FROM tags WHERE id=?", (t,)).fetchone() is None:
                    raise StoreError("NOT_FOUND", "TAG NOT FOUND", 404)
                for d in dict.fromkeys(device_ids):
                    if remove:
                        n += c.execute("DELETE FROM device_tags WHERE device_id=? AND tag_id=?", (d, t)).rowcount
                    else:
                        n += c.execute("INSERT OR IGNORE INTO device_tags(device_id, tag_id) "
                                       "SELECT id, ? FROM devices WHERE id=?", (t, d)).rowcount
        return n

    def set_device_tags(self, device_id: int, tag_ids: Sequence[int]) -> None:
        with self.db._conn() as c:
            c.execute("DELETE FROM device_tags WHERE device_id=?", (device_id,))
            for t in dict.fromkeys(tag_ids):
                c.execute("INSERT OR IGNORE INTO device_tags(device_id, tag_id) "
                          "SELECT ?, id FROM tags WHERE id=?", (device_id, t))

    # ---------------------------- saved views ---------------------------- #
    VIEW_KEYS = ("search", "provider", "status", "health", "location_id", "group_id", "tag_id",
                 "maintenance", "commission", "sort")

    def list_views(self) -> List[Dict[str, Any]]:
        with self.db._conn() as c:
            out = []
            for r in c.execute("SELECT * FROM saved_views ORDER BY name COLLATE NOCASE"):
                d = dict(r)
                d["filters"] = json.loads(d["filters"] or "{}")
                d["is_default"] = bool(d["is_default"])
                out.append(d)
            return out

    def save_view(self, name: str, filters: Dict[str, Any], view_id: Optional[int] = None) -> Dict[str, Any]:
        name = _clean(name, "VIEW NAME")
        clean = {k: v for k, v in (filters or {}).items() if k in self.VIEW_KEYS and v not in (None, "", [])}
        with self.db._conn() as c:
            if view_id:
                if c.execute("SELECT 1 FROM saved_views WHERE id=?", (view_id,)).fetchone() is None:
                    raise StoreError("NOT_FOUND", "VIEW NOT FOUND", 404)
                if c.execute("SELECT 1 FROM saved_views WHERE name=? AND id!=?", (name, view_id)).fetchone():
                    raise StoreError("DUPLICATE", "A VIEW WITH THAT NAME EXISTS")
                c.execute("UPDATE saved_views SET name=?, filters=? WHERE id=?",
                          (name, json.dumps(clean), view_id))
                vid = view_id
            else:
                if c.execute("SELECT 1 FROM saved_views WHERE name=?", (name,)).fetchone():
                    raise StoreError("DUPLICATE", "A VIEW WITH THAT NAME EXISTS")
                vid = c.execute("INSERT INTO saved_views(name, filters, created_at) VALUES (?,?,?)",
                                (name, json.dumps(clean), now_iso())).lastrowid
        return next(v for v in self.list_views() if v["id"] == vid)

    def rename_view(self, view_id: int, name: str) -> Dict[str, Any]:
        v = next((x for x in self.list_views() if x["id"] == view_id), None)
        if v is None:
            raise StoreError("NOT_FOUND", "VIEW NOT FOUND", 404)
        return self.save_view(name, v["filters"], view_id)

    def delete_view(self, view_id: int) -> bool:
        with self.db._conn() as c:
            return c.execute("DELETE FROM saved_views WHERE id=?", (view_id,)).rowcount > 0

    def set_default_view(self, view_id: Optional[int]) -> None:
        with self.db._conn() as c:
            c.execute("UPDATE saved_views SET is_default=0")
            if view_id:
                if c.execute("UPDATE saved_views SET is_default=1 WHERE id=?", (view_id,)).rowcount == 0:
                    raise StoreError("NOT_FOUND", "VIEW NOT FOUND", 404)

    # ----------------------------- maintenance --------------------------- #
    def set_maintenance(self, device_ids: Sequence[int], enabled: bool, reason: str = "",
                        expected_end: Optional[str] = None) -> int:
        reason = " ".join((reason or "").split())[:MAINTENANCE_REASON_MAX]
        n = 0
        with self.db._conn() as c:
            for d in dict.fromkeys(device_ids):
                if enabled:
                    n += c.execute(
                        "UPDATE devices SET maintenance_enabled=1, maintenance_reason=?, "
                        "maintenance_started_at=?, maintenance_expected_end=? WHERE id=?",
                        (redact(reason), now_iso(), expected_end or None, d)).rowcount
                else:
                    n += c.execute(
                        "UPDATE devices SET maintenance_enabled=0, maintenance_reason=NULL, "
                        "maintenance_started_at=NULL, maintenance_expected_end=NULL WHERE id=?", (d,)).rowcount
        return n

    # -------------------------------- audit ------------------------------ #
    def audit(self, action: str, device: Optional[Dict[str, Any]] = None, detail: Optional[dict] = None,
              actor: str = "operator", device_id: Optional[int] = None, device_name: Optional[str] = None) -> None:
        """Append to the audit log. EVERYTHING goes through central redaction first, and values under
        secret-looking keys are dropped entirely."""
        safe = redact_obj(detail or {}, drop_keys=SECRET_KEYS)
        did = device["id"] if device else device_id
        name = device["room_name"] if device else device_name
        try:
            with self.db._conn() as c:
                c.execute("INSERT INTO audit_log(ts, action, device_id, device_name, actor, detail) "
                          "VALUES (?,?,?,?,?,?)",
                          (now_iso(), action, did, redact(name) if name else None, actor,
                           json.dumps(safe, default=str)))
        except Exception:  # noqa: BLE001 - the audit trail must never break the operation it describes
            pass

    def list_audit(self, device_id: Optional[int] = None, action: Optional[str] = None,
                   limit: int = 200, before_id: Optional[int] = None) -> List[Dict[str, Any]]:
        q, args = "SELECT * FROM audit_log WHERE 1=1", []
        if device_id is not None:
            q += " AND device_id=?"; args.append(device_id)
        if action:
            q += " AND action=?"; args.append(action)
        if before_id:
            q += " AND id<?"; args.append(before_id)
        q += " ORDER BY id DESC LIMIT ?"; args.append(max(1, min(int(limit), 1000)))
        with self.db._conn() as c:
            out = []
            for r in c.execute(q, args):
                d = dict(r)
                d["detail"] = json.loads(d["detail"] or "{}")
                out.append(d)
            return out

    # ------------------------------- metrics ----------------------------- #
    def record_metric(self, device_id: int, command: str, started_at: str, completed_at: str,
                      duration_ms: int, success: bool, error_code: Optional[str]) -> None:
        with self.db._conn() as c:
            c.execute("INSERT INTO command_metrics(device_id, command, started_at, completed_at, duration_ms,"
                      " success, error_code) VALUES (?,?,?,?,?,?,?)",
                      (device_id, command[:40], started_at, completed_at, int(duration_ms), int(bool(success)),
                       (error_code or None) and str(error_code)[:40]))
            c.execute("UPDATE devices SET last_command_at=? WHERE id=?", (completed_at, device_id))
            if success:
                c.execute("UPDATE devices SET last_command_success_at=? WHERE id=?", (completed_at, device_id))

    def device_stats(self, device_id: int, recent: int = 20) -> Dict[str, Any]:
        with self.db._conn() as c:
            rows = c.execute("SELECT * FROM command_metrics WHERE device_id=? ORDER BY id DESC LIMIT ?",
                             (device_id, recent)).fetchall()
        ok = [r for r in rows if r["success"]]
        consecutive = 0
        for r in rows:
            if r["success"]:
                break
            consecutive += 1
        reconnects = sum(1 for i in range(len(rows) - 1) if rows[i]["success"] and not rows[i + 1]["success"])
        return {
            "samples": len(rows),
            "last_latency_ms": ok[0]["duration_ms"] if ok else None,
            "average_latency_ms": round(sum(r["duration_ms"] for r in ok) / len(ok)) if ok else None,
            "success_rate": round(100 * len(ok) / len(rows)) if rows else None,
            "consecutive_failures": consecutive,
            "reconnect_count": reconnects,
            "last_error_code": next((r["error_code"] for r in rows if not r["success"]), None),
        }

    def recent_command_errors(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self.db._conn() as c:
            return [dict(r) for r in c.execute(
                "SELECT device_id, command, completed_at, duration_ms, error_code FROM command_metrics "
                "WHERE success=0 ORDER BY id DESC LIMIT ?", (limit,))]

    def failure_counts(self) -> Dict[int, int]:
        """device_id -> consecutive failed commands (newest first, last 10 samples), for health."""
        out: Dict[int, int] = {}
        done: set = set()
        with self.db._conn() as c:
            for r in c.execute("SELECT device_id, success FROM command_metrics ORDER BY device_id, id DESC"):
                did = r["device_id"]
                if did in done:
                    continue
                if r["success"]:
                    done.add(did)
                    out.setdefault(did, 0)
                else:
                    out[did] = out.get(did, 0) + 1
        return out

    def prune(self, metrics_days: int = 14, audit_days: int = 365) -> None:
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc)
        with self.db._conn() as c:
            c.execute("DELETE FROM command_metrics WHERE completed_at < ?",
                      ((now - timedelta(days=metrics_days)).isoformat(timespec="seconds"),))
            c.execute("DELETE FROM audit_log WHERE ts < ?",
                      ((now - timedelta(days=audit_days)).isoformat(timespec="seconds"),))

    # ---------------------------- notifications -------------------------- #
    def notify(self, dedupe_key: str, kind: str, title: str, body: str = "", severity: str = "info",
               device_id: Optional[int] = None) -> int:
        """Raise a notification. A still-unacknowledged one with the same key is updated (count++) rather than
        duplicated."""
        title, body = redact(title)[:160], redact(body)[:400]
        with self.db._conn() as c:
            ex = c.execute("SELECT id FROM notifications WHERE dedupe_key=? AND acknowledged=0",
                           (dedupe_key,)).fetchone()
            if ex:
                c.execute("UPDATE notifications SET count=count+1, updated_at=?, title=?, body=?, is_read=0 "
                          "WHERE id=?", (now_iso(), title, body, ex["id"]))
                return ex["id"]
            return c.execute(
                "INSERT INTO notifications(dedupe_key, kind, severity, title, body, device_id, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (dedupe_key, kind, severity, title, body, device_id, now_iso(), now_iso())).lastrowid

    def resolve_notification(self, dedupe_key: str) -> None:
        """The condition went away (device back online ...): acknowledge it automatically."""
        with self.db._conn() as c:
            c.execute("UPDATE notifications SET acknowledged=1, is_read=1 WHERE dedupe_key=? AND acknowledged=0",
                      (dedupe_key,))

    def list_notifications(self, unread_only: bool = False, limit: int = 100) -> Dict[str, Any]:
        with self.db._conn() as c:
            q = "SELECT * FROM notifications"
            if unread_only:
                q += " WHERE is_read=0 AND acknowledged=0"
            rows = [dict(r) for r in c.execute(q + " ORDER BY updated_at DESC, id DESC LIMIT ?", (limit,))]
            unread = c.execute("SELECT COUNT(*) FROM notifications WHERE is_read=0 AND acknowledged=0").fetchone()[0]
        for r in rows:
            r["is_read"], r["acknowledged"] = bool(r["is_read"]), bool(r["acknowledged"])
        return {"notifications": rows, "unread": unread}

    def mark_notifications(self, ids: Optional[Sequence[int]] = None, acknowledge: bool = False) -> int:
        col = "acknowledged=1, is_read=1" if acknowledge else "is_read=1"
        with self.db._conn() as c:
            if ids:
                return sum(c.execute(f"UPDATE notifications SET {col} WHERE id=?", (i,)).rowcount for i in ids)
            return c.execute(f"UPDATE notifications SET {col}").rowcount

    def clear_acknowledged(self) -> int:
        with self.db._conn() as c:
            return c.execute("DELETE FROM notifications WHERE acknowledged=1").rowcount

    # --------------------------- commissioning --------------------------- #
    def create_session(self, name: str, device_ids: Sequence[int]) -> Dict[str, Any]:
        name = _clean(name or f"Commissioning {now_iso()[:10]}", "SESSION NAME")
        with self.db._conn() as c:
            sid = c.execute("INSERT INTO commissioning_sessions(name, created_at, updated_at) VALUES (?,?,?)",
                            (name, now_iso(), now_iso())).lastrowid
            for d in dict.fromkeys(device_ids):
                c.execute("INSERT OR IGNORE INTO commissioning_devices(session_id, device_id) "
                          "SELECT ?, id FROM devices WHERE id=?", (sid, d))
        return self.get_session(sid)  # type: ignore[return-value]

    def get_session(self, sid: int) -> Optional[Dict[str, Any]]:
        with self.db._conn() as c:
            s = c.execute("SELECT * FROM commissioning_sessions WHERE id=?", (sid,)).fetchone()
            if s is None:
                return None
            out = dict(s)
            out["devices"] = []
            for r in c.execute("SELECT * FROM commissioning_devices WHERE session_id=? ORDER BY id", (sid,)):
                d = dict(r)
                d["stages"] = json.loads(d["stages"] or "{}")
                out["devices"].append(d)
            return out

    def list_sessions(self) -> List[Dict[str, Any]]:
        with self.db._conn() as c:
            return [dict(r) | {"device_count": c.execute(
                "SELECT COUNT(*) FROM commissioning_devices WHERE session_id=?", (r["id"],)).fetchone()[0]}
                for r in c.execute("SELECT * FROM commissioning_sessions ORDER BY id DESC")]

    def add_session_devices(self, sid: int, device_ids: Sequence[int]) -> None:
        with self.db._conn() as c:
            for d in dict.fromkeys(device_ids):
                c.execute("INSERT OR IGNORE INTO commissioning_devices(session_id, device_id) "
                          "SELECT ?, id FROM devices WHERE id=?", (sid, d))
            c.execute("UPDATE commissioning_sessions SET updated_at=? WHERE id=?", (now_iso(), sid))

    def save_session_device(self, sid: int, device_id: int, stages: Dict[str, Any], overall: str,
                            notes: Optional[str] = None, completed_at: Optional[str] = None) -> None:
        with self.db._conn() as c:
            c.execute("UPDATE commissioning_devices SET stages=?, overall=?, notes=COALESCE(?, notes), "
                      "completed_at=COALESCE(?, completed_at) WHERE session_id=? AND device_id=?",
                      (json.dumps(redact_obj(stages, drop_keys=SECRET_KEYS)), overall, notes, completed_at,
                       sid, device_id))
            c.execute("UPDATE commissioning_sessions SET updated_at=? WHERE id=?", (now_iso(), sid))
            left = c.execute("SELECT COUNT(*) FROM commissioning_devices WHERE session_id=? "
                             "AND completed_at IS NULL", (sid,)).fetchone()[0]
            if left == 0:
                c.execute("UPDATE commissioning_sessions SET status='COMPLETE', completed_at=? WHERE id=?",
                          (now_iso(), sid))

    def delete_session(self, sid: int) -> bool:
        with self.db._conn() as c:
            return c.execute("DELETE FROM commissioning_sessions WHERE id=?", (sid,)).rowcount > 0

    # ----------------------------- replacement --------------------------- #
    def replace_device(self, old_id: int, new_id: int, transfer: Dict[str, Any]) -> Dict[str, Any]:
        """The ENTIRE replacement is one transaction. `transfer` was computed by the replacement preview;
        nothing from the old device's credentials/identifiers is ever copied (only organisational data)."""
        when = now_iso()
        with self.db._conn() as c:
            old = c.execute("SELECT * FROM devices WHERE id=?", (old_id,)).fetchone()
            new = c.execute("SELECT * FROM devices WHERE id=?", (new_id,)).fetchone()
            if old is None or new is None:
                raise StoreError("NOT_FOUND", "DEVICE NOT FOUND", 404)
            if old_id == new_id:
                raise StoreError("BAD_REQUEST", "CHOOSE TWO DIFFERENT DEVICES", 422)
            if old["lifecycle"] != "ACTIVE":
                raise StoreError("BAD_REQUEST", "THE OLD DEVICE IS ALREADY REPLACED OR RETIRED", 422)
            if new["lifecycle"] != "ACTIVE" or new["replacement_of_device_id"]:
                raise StoreError("BAD_REQUEST", "THE NEW DEVICE IS ALREADY PART OF A REPLACEMENT", 422)
            new_name = transfer.get("friendly_name") or old["room_name"]
            old_name = old["room_name"]
            c.execute("UPDATE devices SET lifecycle='REPLACED', replaced_by_device_id=?, replacement_date=?, "
                      "room_name=?, maintenance_enabled=0 WHERE id=?",
                      (new_id, when, f"{old_name} (replaced)", old_id))
            c.execute("UPDATE devices SET room_name=?, location_id=?, location=?, notes=?, "
                      "replacement_of_device_id=?, replacement_date=?, commission_status='NOT_COMMISSIONED', "
                      "deck=? WHERE id=?",
                      (new_name, old["location_id"], old["location"], transfer.get("notes", new["notes"]),
                       old_id, when, old["deck"], new_id))
            for r in c.execute("SELECT group_id FROM device_groups WHERE device_id=?", (old_id,)).fetchall():
                c.execute("INSERT OR IGNORE INTO device_groups(device_id, group_id) VALUES (?,?)",
                          (new_id, r["group_id"]))
            for r in c.execute("SELECT tag_id FROM device_tags WHERE device_id=?", (old_id,)).fetchall():
                c.execute("INSERT OR IGNORE INTO device_tags(device_id, tag_id) VALUES (?,?)",
                          (new_id, r["tag_id"]))
            # saved fleet actions that targeted the old device now target the new one
            retargeted = 0
            for r in c.execute("SELECT id, target_ids FROM fleet_actions WHERE target_type='devices'").fetchall():
                try:
                    ids = json.loads(r["target_ids"] or "[]")
                except ValueError:
                    continue
                if old_id in ids:
                    ids = list(dict.fromkeys(new_id if x == old_id else x for x in ids))
                    c.execute("UPDATE fleet_actions SET target_ids=? WHERE id=?", (json.dumps(ids), r["id"]))
                    retargeted += 1
            # Application assignments: the new device needs its own provisioning. Only the FACT that an app was
            # set up on the old one is carried over - as RE_PROVISION_REQUIRED, never as a provisioned state.
            # (Profile mappings are per GROUP, and the new device inherits the groups above.)
            mapped = 0
            for r in c.execute("SELECT app_id FROM provisioning_status WHERE device_id=?", (old_id,)).fetchall():
                c.execute("INSERT OR REPLACE INTO provisioning_status(device_id, app_id, state, note) "
                          "VALUES (?,?,?,?)", (new_id, r["app_id"], "RE_PROVISION_REQUIRED",
                                               "Replacement device: provisioning must be repeated"))
                mapped += 1
            # Screen Wall: the replacement takes over the old device's tile(s)
            from app.database.wall_store import WallStore
            wall_slots = WallStore.transfer_device(c, old_id, new_id)
            from app.database.screen_source_store import ScreenSourceStore
            screen_source = ScreenSourceStore.transfer(c, old_id, new_id)
            return {"old_id": old_id, "new_id": new_id, "old_name": old_name, "new_name": new_name,
                    "replacement_date": when, "fleet_actions_retargeted": retargeted,
                    "apps_requiring_reprovision": mapped, "wall_slots_transferred": wall_slots,
                    "screen_source_transferred": screen_source}


SECRET_KEYS = ("password", "passwd", "secret", "token", "credential", "credentials", "private_key", "cookie",
               "authorization", "pairing", "pin", "otp", "dpapi", "key_material", "session")
