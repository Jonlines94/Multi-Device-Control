"""SCREEN WALL storage: saved walls and their 25 fixed slots (positions 1-25, laid out 5 columns x 5 rows).

Rules enforced here AND by the schema (so a hand-edited database cannot break them either):
  * every wall has exactly 25 slots, created with the wall; a slot is empty or holds ONE device;
  * a device appears at most once per wall (partial UNIQUE index);
  * moving onto an occupied slot SWAPS - nothing is ever overwritten by a move;
  * deleting a device never corrupts a wall (see trg_wall_device_removed): the tile becomes DEVICE REMOVED;
  * replacing a device transfers its wall assignments to the replacement (`transfer_device`).
Nothing here talks to a device.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any, Dict, List, Optional

from app.database.db import now_iso
from app.database.fleet_store import StoreError

COLUMNS, ROWS = 5, 5
SLOTS = COLUMNS * ROWS
MAX_WALL_NAME = 40
MAX_OPTIONS_BYTES = 2000
DISPLAY_OPTION_KEYS = ("label", "show_location", "show_app")   # the only display options accepted today


def check_position(position: Any) -> int:
    try:
        n = int(position)
    except (TypeError, ValueError):
        raise StoreError("BAD_POSITION", "SLOT POSITION MUST BE 1 TO 25", 422) from None
    if isinstance(position, bool) or not 1 <= n <= SLOTS:
        raise StoreError("BAD_POSITION", "SLOT POSITION MUST BE 1 TO 25", 422)
    return n


def _name(value: Any) -> str:
    n = " ".join(str(value or "").split())
    if not n:
        raise StoreError("BAD_REQUEST", "WALL NAME IS REQUIRED", 422)
    if len(n) > MAX_WALL_NAME:
        raise StoreError("BAD_REQUEST", f"WALL NAME IS LIMITED TO {MAX_WALL_NAME} CHARACTERS", 422)
    return n


def _options(value: Any) -> Dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise StoreError("BAD_REQUEST", "DISPLAY OPTIONS MUST BE AN OBJECT", 422)
    clean = {k: value[k] for k in DISPLAY_OPTION_KEYS if k in value}
    if len(json.dumps(clean)) > MAX_OPTIONS_BYTES:
        raise StoreError("BAD_REQUEST", "DISPLAY OPTIONS ARE TOO LARGE", 422)
    return clean


class WallStore:
    def __init__(self, db) -> None:
        self.db = db

    # ------------------------------ reading ------------------------------ #
    @staticmethod
    def _wall(r: sqlite3.Row, assigned: int = 0) -> Dict[str, Any]:
        return {"id": r["id"], "name": r["name"], "is_default": bool(r["is_default"]), "slots": SLOTS,
                "columns": COLUMNS, "rows": ROWS, "assigned": assigned,
                "created_at": r["created_at"], "updated_at": r["updated_at"]}

    @staticmethod
    def _slot(r: sqlite3.Row) -> Dict[str, Any]:
        try:
            opts = json.loads(r["display_options"] or "{}")
        except ValueError:
            opts = {}
        return {"slot_id": r["slot_id"], "wall_id": r["wall_id"], "position": r["position"],
                "device_id": r["device_id"], "removed_name": r["removed_name"] if r["device_id"] is None else None,
                "display_options": opts, "created_at": r["created_at"], "updated_at": r["updated_at"]}

    def list_walls(self) -> List[Dict[str, Any]]:
        with self.db._conn() as c:
            counts = {r[0]: r[1] for r in c.execute(
                "SELECT wall_id, COUNT(device_id) FROM screen_wall_slots GROUP BY wall_id")}
            return [self._wall(r, counts.get(r["id"], 0))
                    for r in c.execute("SELECT * FROM screen_walls ORDER BY is_default DESC, id")]

    def _require(self, c: sqlite3.Connection, wall_id: int) -> sqlite3.Row:
        r = c.execute("SELECT * FROM screen_walls WHERE id=?", (wall_id,)).fetchone()
        if r is None:
            raise StoreError("NOT_FOUND", "WALL NOT FOUND", 404)
        return r

    def get_wall(self, wall_id: int) -> Dict[str, Any]:
        """The wall and ALL 25 slots in position order (empty ones included)."""
        with self.db._conn() as c:
            w = self._require(c, wall_id)
            slots = [self._slot(r) for r in c.execute(
                "SELECT * FROM screen_wall_slots WHERE wall_id=? ORDER BY position", (wall_id,))]
        out = self._wall(w, sum(1 for s in slots if s["device_id"] is not None))
        out["slot_list"] = slots
        return out

    def default_wall_id(self) -> int:
        with self.db._conn() as c:
            r = c.execute("SELECT id FROM screen_walls ORDER BY is_default DESC, id LIMIT 1").fetchone()
        if r is None:                       # cannot normally happen; never leave the app without a wall
            with self.db._conn() as c:
                self.db._ensure_default_wall(c)
                r = c.execute("SELECT id FROM screen_walls ORDER BY id LIMIT 1").fetchone()
        return r["id"]

    def device_slots(self, device_id: int) -> List[Dict[str, Any]]:
        with self.db._conn() as c:
            return [{"wall_id": r["wall_id"], "wall_name": r["name"], "position": r["position"]}
                    for r in c.execute(
                        "SELECT s.wall_id, s.position, w.name FROM screen_wall_slots s "
                        "JOIN screen_walls w ON w.id = s.wall_id WHERE s.device_id=? ORDER BY w.id, s.position",
                        (device_id,))]

    # ------------------------------ walls -------------------------------- #
    def _new_wall(self, c: sqlite3.Connection, name: str, is_default: bool = False) -> int:
        when = now_iso()
        cur = c.execute("INSERT INTO screen_walls(name, is_default, created_at, updated_at) VALUES (?,?,?,?)",
                        (name, 1 if is_default else 0, when, when))
        for pos in range(1, SLOTS + 1):
            c.execute("INSERT INTO screen_wall_slots(wall_id, position, created_at, updated_at) VALUES (?,?,?,?)",
                      (cur.lastrowid, pos, when, when))
        return cur.lastrowid

    def _unique_name(self, c: sqlite3.Connection, name: str) -> None:
        if c.execute("SELECT 1 FROM screen_walls WHERE name = ? COLLATE NOCASE", (name,)).fetchone():
            raise StoreError("DUPLICATE", "A WALL WITH THIS NAME ALREADY EXISTS", 409)

    def create_wall(self, name: str) -> Dict[str, Any]:
        n = _name(name)
        with self.db._conn() as c:
            self._unique_name(c, n)
            wid = self._new_wall(c, n)
        self.db.fleet.audit("screenwall_created", detail={"wall_id": wid, "name": n})
        return self.get_wall(wid)

    def rename_wall(self, wall_id: int, name: str) -> Dict[str, Any]:
        n = _name(name)
        with self.db._conn() as c:
            old = self._require(c, wall_id)
            if old["name"].lower() != n.lower():
                self._unique_name(c, n)
            c.execute("UPDATE screen_walls SET name=?, updated_at=? WHERE id=?", (n, now_iso(), wall_id))
        self.db.fleet.audit("screenwall_renamed", detail={"wall_id": wall_id, "from": old["name"], "to": n})
        return self.get_wall(wall_id)

    def duplicate_wall(self, wall_id: int, name: Optional[str] = None) -> Dict[str, Any]:
        with self.db._conn() as c:
            src = self._require(c, wall_id)
            base = _name(name) if name else _name(f"{src['name']} Copy")
            n, i = base, 2
            while c.execute("SELECT 1 FROM screen_walls WHERE name = ? COLLATE NOCASE", (n,)).fetchone():
                if name:
                    raise StoreError("DUPLICATE", "A WALL WITH THIS NAME ALREADY EXISTS", 409)
                n, i = f"{base[:MAX_WALL_NAME - 4]} {i}", i + 1
            new_id = self._new_wall(c, n)
            for r in c.execute("SELECT position, device_id, display_options FROM screen_wall_slots "
                               "WHERE wall_id=? AND device_id IS NOT NULL", (wall_id,)).fetchall():
                c.execute("UPDATE screen_wall_slots SET device_id=?, display_options=? "
                          "WHERE wall_id=? AND position=?", (r["device_id"], r["display_options"], new_id, r["position"]))
        self.db.fleet.audit("screenwall_created", detail={"wall_id": new_id, "name": n, "duplicated_from": wall_id})
        return self.get_wall(new_id)

    def delete_wall(self, wall_id: int, confirm_default: bool = False) -> Dict[str, Any]:
        """The last wall cannot be deleted. The DEFAULT wall needs `confirm_default`; the oldest remaining wall
        then becomes the default, so there is always exactly one."""
        with self.db._conn() as c:
            w = self._require(c, wall_id)
            if c.execute("SELECT COUNT(*) FROM screen_walls").fetchone()[0] <= 1:
                raise StoreError("LAST_WALL", "AT LEAST ONE WALL IS REQUIRED - RENAME OR CLEAR IT INSTEAD", 409)
            if w["is_default"] and not confirm_default:
                raise StoreError("CONFIRM_DEFAULT", "THIS IS THE DEFAULT WALL - CONFIRM TO DELETE IT", 409,
                                 {"needs_confirm": True})
            c.execute("DELETE FROM screen_walls WHERE id=?", (wall_id,))   # slots cascade
            if w["is_default"]:
                c.execute("UPDATE screen_walls SET is_default=1 WHERE id=(SELECT MIN(id) FROM screen_walls)")
        self.db.fleet.audit("screenwall_deleted", detail={"wall_id": wall_id, "name": w["name"]})
        return {"deleted": wall_id, "default_wall_id": self.default_wall_id()}

    def set_default(self, wall_id: int) -> Dict[str, Any]:
        with self.db._conn() as c:
            self._require(c, wall_id)
            c.execute("UPDATE screen_walls SET is_default = CASE WHEN id=? THEN 1 ELSE 0 END", (wall_id,))
        return self.get_wall(wall_id)

    # ------------------------------ slots -------------------------------- #
    def assign(self, wall_id: int, position: Any, device_id: int, display_options: Any = None) -> Dict[str, Any]:
        """CHANGE DEVICE / first assignment. Saves immediately. A device already on this wall elsewhere is
        refused (DUPLICATE, with the slot it is on) - use `move` to rearrange."""
        pos = check_position(position)
        opts = _options(display_options)
        with self.db._conn() as c:
            self._require(c, wall_id)
            dev = c.execute("SELECT id, room_name, lifecycle FROM devices WHERE id=?", (device_id,)).fetchone()
            if dev is None:
                raise StoreError("NOT_FOUND", "DEVICE NOT FOUND", 404)
            if dev["lifecycle"] != "ACTIVE":
                raise StoreError("BAD_REQUEST", "THIS DEVICE IS REPLACED OR RETIRED", 422)
            other = c.execute("SELECT position FROM screen_wall_slots WHERE wall_id=? AND device_id=? AND position<>?",
                              (wall_id, device_id, pos)).fetchone()
            if other:
                raise StoreError("DUPLICATE", f"ALREADY ON THIS WALL - SLOT {other['position']}", 409,
                                 {"position": other["position"]})
            before = c.execute("SELECT device_id FROM screen_wall_slots WHERE wall_id=? AND position=?",
                               (wall_id, pos)).fetchone()
            c.execute("UPDATE screen_wall_slots SET device_id=?, removed_name=NULL, display_options=?, updated_at=? "
                      "WHERE wall_id=? AND position=?",
                      (device_id, json.dumps(opts), now_iso(), wall_id, pos))
            self._touch(c, wall_id)
        self.db.fleet.audit("screenwall_device_assigned", device_id=device_id, device_name=dev["room_name"],
                            detail={"wall_id": wall_id, "position": pos,
                                    "previous_device_id": before["device_id"] if before else None})
        return self.get_wall(wall_id)

    def clear(self, wall_id: int, position: Any) -> Dict[str, Any]:
        pos = check_position(position)
        with self.db._conn() as c:
            self._require(c, wall_id)
            cur = c.execute("SELECT device_id, removed_name FROM screen_wall_slots WHERE wall_id=? AND position=?",
                            (wall_id, pos)).fetchone()
            c.execute("UPDATE screen_wall_slots SET device_id=NULL, removed_name=NULL, display_options='{}', "
                      "updated_at=? WHERE wall_id=? AND position=?", (now_iso(), wall_id, pos))
            self._touch(c, wall_id)
        if cur and (cur["device_id"] is not None or cur["removed_name"]):
            self.db.fleet.audit("screenwall_slot_cleared", device_id=cur["device_id"],
                                detail={"wall_id": wall_id, "position": pos})
        return self.get_wall(wall_id)

    def move(self, wall_id: int, from_position: Any, to_position: Any) -> Dict[str, Any]:
        """MOVE TO SLOT / SWAP WITH / drag and drop. Empty target: the device moves. Occupied target: the two
        slots swap (assignment, removed-name placeholder and display options all travel together)."""
        a, b = check_position(from_position), check_position(to_position)
        if a == b:
            return self.get_wall(wall_id)
        with self.db._conn() as c:
            self._require(c, wall_id)
            ra = c.execute("SELECT * FROM screen_wall_slots WHERE wall_id=? AND position=?", (wall_id, a)).fetchone()
            rb = c.execute("SELECT * FROM screen_wall_slots WHERE wall_id=? AND position=?", (wall_id, b)).fetchone()
            if ra is None or rb is None:
                raise StoreError("NOT_FOUND", "SLOT NOT FOUND", 404)
            if ra["device_id"] is None and not ra["removed_name"]:
                raise StoreError("BAD_REQUEST", "THE SOURCE SLOT IS EMPTY", 422)
            when = now_iso()
            # park A (the unique index forbids two rows holding the same device mid-swap), then fill both
            c.execute("UPDATE screen_wall_slots SET device_id=NULL WHERE wall_id=? AND position=?", (wall_id, a))
            c.execute("UPDATE screen_wall_slots SET device_id=?, removed_name=?, display_options=?, updated_at=? "
                      "WHERE wall_id=? AND position=?",
                      (ra["device_id"], ra["removed_name"], ra["display_options"], when, wall_id, b))
            c.execute("UPDATE screen_wall_slots SET device_id=?, removed_name=?, display_options=?, updated_at=? "
                      "WHERE wall_id=? AND position=?",
                      (rb["device_id"], rb["removed_name"], rb["display_options"], when, wall_id, a))
            self._touch(c, wall_id)
        swapped = rb["device_id"] is not None or bool(rb["removed_name"])
        self.db.fleet.audit("screenwall_slot_moved", device_id=ra["device_id"],
                            detail={"wall_id": wall_id, "from": a, "to": b, "swapped": swapped})
        return self.get_wall(wall_id)

    @staticmethod
    def _touch(c: sqlite3.Connection, wall_id: int) -> None:
        c.execute("UPDATE screen_walls SET updated_at=? WHERE id=?", (now_iso(), wall_id))

    # ------------------------- device replacement ------------------------- #
    @staticmethod
    def transfer_device(c: sqlite3.Connection, old_id: int, new_id: int) -> int:
        """Called INSIDE the replacement transaction: every wall slot of the old device now shows the new one.
        If the new device is already on that wall the old slot is simply emptied (no duplicates)."""
        moved = 0
        for r in c.execute("SELECT slot_id, wall_id FROM screen_wall_slots WHERE device_id=?", (old_id,)).fetchall():
            on_wall = c.execute("SELECT 1 FROM screen_wall_slots WHERE wall_id=? AND device_id=?",
                                (r["wall_id"], new_id)).fetchone()
            if on_wall:
                c.execute("UPDATE screen_wall_slots SET device_id=NULL, updated_at=? WHERE slot_id=?",
                          (now_iso(), r["slot_id"]))
            else:
                c.execute("UPDATE screen_wall_slots SET device_id=?, updated_at=? WHERE slot_id=?",
                          (new_id, now_iso(), r["slot_id"]))
                moved += 1
        return moved
