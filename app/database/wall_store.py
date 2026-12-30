"""SCREEN WALL storage: saved walls and their 25 fixed slots (positions 1-25).

0.21.0: a wall SHOWS only its first `size` slots (1-25), laid out by `layout(size)` (10 -> 4 x 3, 6 -> 3 x 2).
Slots past the size keep their devices, hidden, so making the wall bigger again brings them back. A wall can
belong to one GROUP: then only that group's devices can be put on it, and only they are shown and controlled.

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
import re
import sqlite3
from typing import Any, Dict, List, Optional

from app.database.db import now_iso
from app.database.fleet_store import StoreError

COLUMNS, ROWS = 5, 5
SLOTS = COLUMNS * ROWS          # the most screens a wall can show
MIN_SIZE = 1
AUTO = -1                       # 0.27.12: "Automatic" - the wall shows its devices plus one empty space, growing as devices are added


def check_size(size: Any) -> int:
    if isinstance(size, str) and size.strip().lower() == "auto":
        return AUTO
    try:
        n = int(size)
    except (TypeError, ValueError):
        raise StoreError("BAD_REQUEST", f"THE NUMBER OF SCREENS MUST BE {MIN_SIZE} TO {SLOTS}", 422) from None
    if isinstance(size, bool) or not MIN_SIZE <= n <= SLOTS:
        raise StoreError("BAD_REQUEST", f"THE NUMBER OF SCREENS MUST BE {MIN_SIZE} TO {SLOTS}", 422)
    return n


def _natural(name: Any) -> list:
    return [(0, int(t), "") if t.isdigit() else (1, 0, t) for t in re.split(r"(\d+)", str(name or "").lower()) if t]


def layout(size: int) -> tuple:
    """Columns x rows for `size` screens: the biggest tiles (squarest grid, since tiles and screen are both
    wide), then the fewest empty cells, then wider rather than taller. At most 5 x 5."""
    size = max(MIN_SIZE, min(SLOTS, int(size)))
    best = None
    for cols in range(1, COLUMNS + 1):
        rows = -(-size // cols)
        if rows > ROWS:
            continue
        score = (max(cols, rows), cols * rows - size, -cols)
        if best is None or score < best[0]:
            best = (score, cols, rows)
    return best[1], best[2]
MAX_WALL_NAME = 40
MAX_SLOT_LABEL = 40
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
    if "label" in clean:                       # a custom tile name (e.g. the channel showing); blank removes it
        name = " ".join(str(clean["label"] or "").split())
        if len(name) > MAX_SLOT_LABEL:
            raise StoreError("BAD_REQUEST", f"A TILE NAME IS LIMITED TO {MAX_SLOT_LABEL} CHARACTERS", 422)
        if name:
            clean["label"] = name
        else:
            del clean["label"]
    if len(json.dumps(clean)) > MAX_OPTIONS_BYTES:
        raise StoreError("BAD_REQUEST", "DISPLAY OPTIONS ARE TOO LARGE", 422)
    return clean


class WallStore:
    def __init__(self, db) -> None:
        self.db = db

    # ------------------------------ reading ------------------------------ #
    @staticmethod
    def _eff(c: sqlite3.Connection, w: sqlite3.Row) -> int:
        """Screens the wall shows now. Automatic: up to the last screen with a device, plus one empty space to add
        the next (a new wall shows one screen)."""
        size = w["size"] if "size" in w.keys() and w["size"] else SLOTS
        if size != AUTO:
            return size
        last = c.execute("SELECT MAX(position) FROM screen_wall_slots WHERE wall_id=? AND (device_id IS NOT NULL "
                         "OR (removed_name IS NOT NULL AND removed_name != ''))", (w["id"],)).fetchone()[0]
        return max(MIN_SIZE, min(SLOTS, (last or 0) + 1))

    @staticmethod
    def _limit(w: sqlite3.Row) -> int:
        """The highest position that can hold a device: every one for an automatic wall (it grows to it)."""
        size = w["size"] or SLOTS
        return SLOTS if size == AUTO else size

    @staticmethod
    def _wall(r: sqlite3.Row, assigned: int = 0, hidden: int = 0, group: Optional[sqlite3.Row] = None,
              eff: Optional[int] = None) -> Dict[str, Any]:
        stored = r["size"] if "size" in r.keys() and r["size"] else SLOTS
        size = eff if eff is not None else (SLOTS if stored == AUTO else stored)
        cols, rows = layout(size)
        return {"id": r["id"], "name": r["name"], "is_default": bool(r["is_default"]), "slots": size,
                "size": size, "auto": stored == AUTO, "max_size": SLOTS, "columns": cols, "rows": rows, "assigned": assigned,
                "hidden_assigned": hidden,
                "group_id": group["id"] if group is not None else None,
                "group_name": group["name"] if group is not None else None,
                "group_device_ids": group["device_ids"] if group is not None else None,
                "created_at": r["created_at"], "updated_at": r["updated_at"]}

    @staticmethod
    def _group(c: sqlite3.Connection, group_id: Optional[int]) -> Optional[Dict[str, Any]]:
        if not group_id:
            return None
        g = c.execute("SELECT id, name FROM groups WHERE id=?", (group_id,)).fetchone()
        if g is None:
            return None
        rows = c.execute(
            "SELECT dg.device_id, d.room_name FROM device_groups dg JOIN devices d ON d.id = dg.device_id "
            "WHERE dg.group_id=? AND d.lifecycle='ACTIVE'", (group_id,)).fetchall()
        ids = [r[0] for r in sorted(rows, key=lambda r: (_natural(r[1]), r[0]))]   # Cabin 2 before Cabin 10
        return {"id": g["id"], "name": g["name"], "device_ids": ids}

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
            out = []
            for r in c.execute("SELECT * FROM screen_walls ORDER BY is_default DESC, id").fetchall():
                size = self._eff(c, r)
                n_vis, n_all = c.execute(
                    "SELECT SUM(CASE WHEN position<=? THEN 1 ELSE 0 END), COUNT(*) FROM screen_wall_slots "
                    "WHERE wall_id=? AND device_id IS NOT NULL", (size, r["id"])).fetchone()
                out.append(self._wall(r, n_vis or 0, (n_all or 0) - (n_vis or 0), self._group(c, r["group_id"]), size))
            return out

    def _require(self, c: sqlite3.Connection, wall_id: int) -> sqlite3.Row:
        r = c.execute("SELECT * FROM screen_walls WHERE id=?", (wall_id,)).fetchone()
        if r is None:
            raise StoreError("NOT_FOUND", "WALL NOT FOUND", 404)
        return r

    def get_wall(self, wall_id: int) -> Dict[str, Any]:
        """The wall and the slots it SHOWS (positions 1..size, empty ones included), in position order.
        On a group wall each slot says whether its device is in the group (`in_group`)."""
        with self.db._conn() as c:
            w = self._require(c, wall_id)
            size = self._eff(c, w)
            every = [self._slot(r) for r in c.execute(
                "SELECT * FROM screen_wall_slots WHERE wall_id=? ORDER BY position", (wall_id,))]
            group = self._group(c, w["group_id"])
        slots = [s for s in every if s["position"] <= size]
        members = set(group["device_ids"]) if group else None
        for s in slots:
            s["in_group"] = True if members is None or s["device_id"] is None else s["device_id"] in members
        hidden = sum(1 for s in every if s["position"] > size and s["device_id"] is not None)
        out = self._wall(w, sum(1 for s in slots if s["device_id"] is not None), hidden, group, size)
        if group:
            shown = {s["device_id"] for s in slots if s["device_id"] is not None}
            out["group_missing"] = [i for i in group["device_ids"] if i not in shown]
        out["slot_list"] = slots
        return out

    def wall_device_ids(self, wall_id: int) -> List[int]:
        """The devices this wall SHOWS and CONTROLS: visible slots, and on a group wall only group members."""
        w = self.get_wall(wall_id)
        return [s["device_id"] for s in w["slot_list"] if s["device_id"] is not None and s["in_group"]]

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
    def _new_wall(self, c: sqlite3.Connection, name: str, is_default: bool = False, size: int = SLOTS,
                  group_id: Optional[int] = None) -> int:
        when = now_iso()
        cur = c.execute("INSERT INTO screen_walls(name, is_default, created_at, updated_at, size, group_id) "
                        "VALUES (?,?,?,?,?,?)", (name, 1 if is_default else 0, when, when, size, group_id))
        for pos in range(1, SLOTS + 1):
            c.execute("INSERT INTO screen_wall_slots(wall_id, position, created_at, updated_at) VALUES (?,?,?,?)",
                      (cur.lastrowid, pos, when, when))
        return cur.lastrowid

    def _unique_name(self, c: sqlite3.Connection, name: str) -> None:
        if c.execute("SELECT 1 FROM screen_walls WHERE name = ? COLLATE NOCASE", (name,)).fetchone():
            raise StoreError("DUPLICATE", "A WALL WITH THIS NAME ALREADY EXISTS", 409)

    def create_wall(self, name: str, size: Any = AUTO, group_id: Optional[int] = None,
                    fill: bool = False) -> Dict[str, Any]:
        n = _name(name)
        sz = AUTO if size is None or size == AUTO else check_size(size)   # 0.27.12: a new wall starts with one screen and grows
        with self.db._conn() as c:
            self._unique_name(c, n)
            if group_id is not None:
                self._require_group(c, group_id)
            wid = self._new_wall(c, n, size=sz, group_id=group_id)
        self.db.fleet.audit("screenwall_created", detail={"wall_id": wid, "name": n, "size": sz, "group_id": group_id})
        if fill and group_id is not None:
            return self.fill_from_group(wid)["wall"]
        return self.get_wall(wid)

    @staticmethod
    def _require_group(c: sqlite3.Connection, group_id: int) -> None:
        if c.execute("SELECT 1 FROM groups WHERE id=?", (group_id,)).fetchone() is None:
            raise StoreError("NOT_FOUND", "GROUP NOT FOUND", 404)

    def set_layout(self, wall_id: int, size: Any = None, group_id: Any = "keep") -> Dict[str, Any]:
        """Change how many screens the wall shows and / or which group it belongs to (None = no group).
        Shrinking never deletes an assignment: devices past the new size are kept, hidden."""
        with self.db._conn() as c:
            w = self._require(c, wall_id)
            sz = check_size(size) if size is not None else (w["size"] or SLOTS)
            gid = w["group_id"] if group_id == "keep" else group_id
            if gid is not None:
                gid = int(gid)
                self._require_group(c, gid)
            c.execute("UPDATE screen_walls SET size=?, group_id=?, updated_at=? WHERE id=?", (sz, gid, now_iso(), wall_id))
        self.db.fleet.audit("screenwall_layout", detail={"wall_id": wall_id, "size": sz, "group_id": gid})
        return self.get_wall(wall_id)

    def fill_from_group(self, wall_id: int, replace: bool = False) -> Dict[str, Any]:
        """Put the wall's group devices into its visible slots. `replace` first empties the visible slots;
        otherwise devices already shown stay where they are and the rest go into empty slots in name order."""
        with self.db._conn() as c:
            w = self._require(c, wall_id)
            group = self._group(c, w["group_id"])
            if group is None:
                raise StoreError("BAD_REQUEST", "THIS WALL HAS NO GROUP - CHOOSE ONE IN WALL SETTINGS", 422)
            size, when = self._limit(w), now_iso()           # an automatic wall takes every group device
            if replace:
                c.execute("UPDATE screen_wall_slots SET device_id=NULL, removed_name=NULL, display_options='{}', updated_at=? "
                          "WHERE wall_id=? AND position<=?", (when, wall_id, size))
            rows = c.execute("SELECT position, device_id, removed_name FROM screen_wall_slots WHERE wall_id=? ORDER BY position",
                             (wall_id,)).fetchall()
            shown = {r["device_id"] for r in rows if r["device_id"] is not None and r["position"] <= size}
            hidden_at = {r["device_id"]: r["position"] for r in rows if r["device_id"] is not None and r["position"] > size}
            free = [r["position"] for r in rows if r["position"] <= size and r["device_id"] is None and not r["removed_name"]]
            placed, left = 0, []
            for did in group["device_ids"]:
                if did in shown:
                    continue
                if not free:
                    left.append(did)
                    continue
                pos = free.pop(0)
                if did in hidden_at:     # the unique index allows a device once per wall: bring a hidden one forward
                    c.execute("UPDATE screen_wall_slots SET device_id=NULL, display_options='{}', updated_at=? "
                              "WHERE wall_id=? AND position=?", (when, wall_id, hidden_at[did]))
                c.execute("UPDATE screen_wall_slots SET device_id=?, removed_name=NULL, display_options='{}', updated_at=? "
                          "WHERE wall_id=? AND position=?", (did, when, wall_id, pos))
                placed += 1
            self._touch(c, wall_id)
        self.db.fleet.audit("screenwall_filled", detail={"wall_id": wall_id, "group_id": group["id"],
                                                         "placed": placed, "did_not_fit": len(left)})
        return {"wall": self.get_wall(wall_id), "placed": placed, "did_not_fit": len(left)}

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
            new_id = self._new_wall(c, n, size=src["size"] or SLOTS, group_id=src["group_id"])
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
            w = self._require(c, wall_id)
            self._visible(w, pos)
            dev = c.execute("SELECT id, room_name, lifecycle FROM devices WHERE id=?", (device_id,)).fetchone()
            if dev is None:
                raise StoreError("NOT_FOUND", "DEVICE NOT FOUND", 404)
            if dev["lifecycle"] != "ACTIVE":
                raise StoreError("BAD_REQUEST", "THIS DEVICE IS REPLACED OR RETIRED", 422)
            if w["group_id"] and not c.execute("SELECT 1 FROM device_groups WHERE group_id=? AND device_id=?",
                                               (w["group_id"], device_id)).fetchone():
                g = c.execute("SELECT name FROM groups WHERE id=?", (w["group_id"],)).fetchone()
                raise StoreError("NOT_IN_GROUP", f"THIS WALL SHOWS {g['name'].upper() if g else 'ONE GROUP'} ONLY - "
                                 "ADD THE DEVICE TO THAT GROUP FIRST", 422)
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

    def set_slot_options(self, wall_id: int, position: Any, display_options: Any) -> Dict[str, Any]:
        """Change a slot's display options (its tile name / label and toggles) WITHOUT moving the device.

        Merges over what's there, so sending just {"label": "Sky Sports"} keeps the other toggles; a blank
        label removes it and the tile falls back to the device's own name. The slot must hold a device."""
        pos = check_position(position)
        raw = display_options if isinstance(display_options, dict) else {}
        provided = _options(raw)
        with self.db._conn() as c:
            w = self._require(c, wall_id)
            self._visible(w, pos)
            row = c.execute("SELECT device_id, removed_name, display_options FROM screen_wall_slots "
                            "WHERE wall_id=? AND position=?", (wall_id, pos)).fetchone()
            if row is None:
                raise StoreError("NOT_FOUND", "SLOT NOT FOUND", 404)
            if row["device_id"] is None and not row["removed_name"]:
                raise StoreError("BAD_REQUEST", "THIS SLOT IS EMPTY - PUT A DEVICE ON IT FIRST", 422)
            try:
                opts = json.loads(row["display_options"] or "{}")
            except ValueError:
                opts = {}
            if "label" in raw and "label" not in provided:
                opts.pop("label", None)                 # a blank label was sent: remove the custom name
            opts.update(provided)
            opts = _options(opts)
            c.execute("UPDATE screen_wall_slots SET display_options=?, updated_at=? WHERE wall_id=? AND position=?",
                      (json.dumps(opts), now_iso(), wall_id, pos))
            self._touch(c, wall_id)
        self.db.fleet.audit("screenwall_slot_labelled", device_id=row["device_id"],
                            detail={"wall_id": wall_id, "position": pos, "label": opts.get("label", "")})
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
            w = self._require(c, wall_id)
            self._visible(w, a)
            self._visible(w, b)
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
    def _visible(w: sqlite3.Row, pos: int) -> None:
        size = WallStore._limit(w)
        if pos > size:
            raise StoreError("BAD_POSITION", f"THIS WALL SHOWS {size} SCREENS - SLOT {pos} IS HIDDEN", 422)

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
