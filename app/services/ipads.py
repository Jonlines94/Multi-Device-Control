"""iPad version dashboard (0.34.0): see each iPad's iPadOS version and warn the ones behind.

This is visibility only - it never changes an iPad. Pushing an iPadOS update to a fleet is not
possible without MDM (Apple gates OS updates behind supervised MDM), so this feature deliberately
stops at reading versions and flagging the ones that are out of date.

How it works:
  * Each iPad is paired once (the same trust/PIN flow the Apple TV screen view uses), which stores a
    pairing record. Reading the version needs only that pairing - no Developer Mode, no DDI.
  * A check spawns the screen helper's `info` command per iPad, reads ProductType/ProductVersion/name
    through the tunnel, and saves them.
  * The "is it the latest?" verdict comes from Apple's public version feed (see ipad_versions).

Nothing about an iPad's screen content is read or stored - only its OS version, model and name.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from app.services import atv_bridge, ipad_versions

log = logging.getLogger(__name__)

SCHEDULE_KEY = "ipad_schedule"

SCHEMA = """CREATE TABLE IF NOT EXISTS ipads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL DEFAULT '',
    ip TEXT NOT NULL,
    record TEXT NOT NULL DEFAULT '',
    product_type TEXT NOT NULL DEFAULT '',
    product_version TEXT NOT NULL DEFAULT '',
    device_name TEXT NOT NULL DEFAULT '',
    last_checked TEXT,
    last_ok INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    added_at TEXT NOT NULL DEFAULT '')"""


def _ensure(db) -> None:
    with db._conn() as c:
        c.execute(SCHEMA)


def _ipad_words(msg: str) -> str:
    """The shared bridge speaks of "the Apple TV"; say "the iPad" on this page."""
    return (msg or "").replace("THE APPLE TV", "THE IPAD").replace("APPLE TV", "IPAD")


# ------------------------------------------------------------------------------------- storage -------
def _row_public(row: Dict[str, Any], feed: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    a = ipad_versions.assess(row.get("product_type", ""), row.get("product_version", ""), feed)
    return {"id": row["id"], "name": row.get("name") or row.get("device_name") or row.get("ip"),
            "ip": row.get("ip", ""), "paired": bool(row.get("record")),
            "product_type": row.get("product_type", ""), "product_version": row.get("product_version", ""),
            "device_name": row.get("device_name", ""), "model_name": a["model_name"],
            "status": a["status"], "latest": a["latest"], "why": a["why"],
            "last_checked": row.get("last_checked"), "last_ok": bool(row.get("last_ok")),
            "last_error": _ipad_words(row.get("last_error") or ""), "added_at": row.get("added_at")}


def list_ipads(db) -> Dict[str, Any]:
    _ensure(db)
    feed, fresh = ipad_versions.load_feed()
    with db._conn() as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM ipads ORDER BY id").fetchall()]
    items = [_row_public(r, feed) for r in rows]
    behind = sum(1 for i in items if i["status"] == "behind")
    return {"ipads": items, "feed_ok": feed is not None, "feed_fresh": fresh,
            "counts": {"total": len(items), "behind": behind,
                       "up_to_date": sum(1 for i in items if i["status"] == "up_to_date"),
                       "unknown": sum(1 for i in items if i["status"] == "unknown")}}


def get(db, ipad_id: int) -> Optional[Dict[str, Any]]:
    _ensure(db)
    with db._conn() as c:
        r = c.execute("SELECT * FROM ipads WHERE id=?", (ipad_id,)).fetchone()
    return dict(r) if r else None


def add_ipad(db, ip: str, name: str = "") -> Dict[str, Any]:
    _ensure(db)
    ip = (ip or "").strip()
    if not ip:
        raise ValueError("TYPE THE IPAD'S IP ADDRESS")
    with db._conn() as c:
        if c.execute("SELECT 1 FROM ipads WHERE ip=?", (ip,)).fetchone():
            raise ValueError("AN IPAD WITH THAT IP ADDRESS IS ALREADY ON THE LIST")
        cur = c.execute("INSERT INTO ipads(name, ip, added_at) VALUES (?,?,?)",
                        (name.strip(), ip, time.strftime("%Y-%m-%dT%H:%M:%S")))
        rid = cur.lastrowid
    feed, _ = ipad_versions.load_feed()
    return _row_public(get(db, rid), feed)


def rename_ipad(db, ipad_id: int, name: str) -> None:
    _ensure(db)
    with db._conn() as c:
        c.execute("UPDATE ipads SET name=? WHERE id=?", ((name or "").strip(), ipad_id))


def remove_ipad(db, ipad_id: int) -> None:
    _ensure(db)
    with db._conn() as c:
        c.execute("DELETE FROM ipads WHERE id=?", (ipad_id,))


def _save_record(db, ipad_id: int, record: str, device_name: str) -> None:
    with db._conn() as c:
        c.execute("UPDATE ipads SET record=?, device_name=COALESCE(NULLIF(?, ''), device_name) WHERE id=?",
                  (record, device_name, ipad_id))


def _save_check(db, ipad_id: int, info: Dict[str, Any]) -> None:
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    with db._conn() as c:
        if info.get("ok"):
            c.execute("""UPDATE ipads SET product_version=?, product_type=COALESCE(NULLIF(?, ''), product_type),
                         device_name=COALESCE(NULLIF(?, ''), device_name), last_checked=?, last_ok=1, last_error=''
                         WHERE id=?""",
                      (info.get("version", ""), info.get("model", ""), info.get("name", ""), now, ipad_id))
        else:
            c.execute("UPDATE ipads SET last_checked=?, last_ok=0, last_error=? WHERE id=?",
                      (now, info.get("error", "CHECK FAILED"), ipad_id))


# ------------------------------------------------------------------------------------- the check -----
_check_lock = threading.Lock()
_check: Dict[str, Any] = {"running": False}


def check_status() -> Dict[str, Any]:
    return dict(_check)


def _run_check(db, ids: List[int], concurrency: int) -> None:
    rows = [get(db, i) for i in ids]
    rows = [r for r in rows if r]
    _check.update(running=True, total=len(rows), done=0, started=time.time(),
                  checking=[], cancel=False, finished_at=None)
    sem = threading.Semaphore(max(1, min(concurrency, 6)))
    lock = threading.Lock()

    def one(row: Dict[str, Any]) -> None:
        with sem:
            if _check.get("cancel"):
                return
            with lock:
                _check["checking"] = sorted(set(_check["checking"]) | {row["id"]})
            info = atv_bridge.read_info(row.get("ip", ""), row.get("record", ""))
            _save_check(db, row["id"], info)
            with lock:
                _check["done"] += 1
                _check["checking"] = [x for x in _check["checking"] if x != row["id"]]

    threads = [threading.Thread(target=one, args=(r,), daemon=True) for r in rows]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    _check.update(running=False, finished_at=time.time(), checking=[])


def start_check(db, ids: Optional[List[int]] = None, concurrency: int = 4) -> Dict[str, Any]:
    _ensure(db)
    with _check_lock:
        if _check.get("running"):
            return check_status()
        if ids is None:
            with db._conn() as c:
                ids = [r["id"] for r in c.execute("SELECT id FROM ipads WHERE record != '' ORDER BY id").fetchall()]
        ids = list(ids or [])
        _check.update(running=True, total=len(ids), done=0, checking=[], cancel=False,
                      started=time.time(), finished_at=None)
        threading.Thread(target=_run_check, args=(db, ids, concurrency),
                         name="ipad-check", daemon=True).start()
    return check_status()


def cancel_check() -> None:
    _check["cancel"] = True


# ------------------------------------------------------------------------------------- pairing -------
class PairSession:
    """Pair this computer with one iPad (trust/PIN), then store the pairing record on its row."""

    def __init__(self, db, ipad: Dict[str, Any]) -> None:
        self.id = uuid.uuid4().hex
        self.db = db
        self.ipad_id = int(ipad["id"])
        self.host = str(ipad.get("ip") or "")
        self.state = "STARTING"
        self.text = ""
        self.name = ""
        self.created = time.time()
        self._proc = None

    def start(self) -> None:
        if not self.host:
            raise ValueError("THIS IPAD HAS NO IP ADDRESS ON RECORD")
        self._proc = atv_bridge._spawn(["pair", "--host", self.host], f"bridge-pair-ipad-{self.ipad_id}.log")
        import queue
        q: "queue.Queue[Optional[Dict[str, Any]]]" = queue.Queue()
        atv_bridge._reader(self._proc, q)
        self.state = "SEARCHING"
        threading.Thread(target=self._pump, args=(q,), name=f"ipad-pair-{self.ipad_id}", daemon=True).start()

    def _pump(self, q) -> None:
        while True:
            ev = q.get()
            if ev is None:
                break
            kind = ev.get("event")
            if kind == "status":
                self.text = _ipad_words(str(ev.get("text") or ""))
            elif kind == "need_pin":
                self.state, self.text = "NEED_PIN", "TYPE THE 6-DIGIT CODE SHOWN ON THE IPAD"
            elif kind == "paired":
                self.name = str(ev.get("name") or "")
                _save_record(self.db, self.ipad_id, str(ev.get("record") or ""), self.name)
                self.state, self.text = "PAIRED", "PAIRED"
            elif kind == "error":
                self.state, self.text = "ERROR", _ipad_words(str(ev.get("message") or "PAIRING FAILED"))
        if self.state not in ("PAIRED", "ERROR"):
            self.state, self.text = "ERROR", self.text or "THE SCREEN HELPER STOPPED"
        atv_bridge._end(self._proc)

    def send_pin(self, pin: str) -> None:
        import re
        pin = re.sub(r"\D", "", pin or "")
        if not pin:
            raise ValueError("TYPE THE CODE SHOWN ON THE IPAD")
        if self.state != "NEED_PIN" or self._proc is None or self._proc.stdin is None:
            raise ValueError("THE IPAD IS NOT WAITING FOR A CODE")
        self.state, self.text = "PAIRING", "CHECKING THE CODE"
        self._proc.stdin.write(pin + "\n")
        self._proc.stdin.flush()

    def cancel(self) -> None:
        if self.state not in ("PAIRED", "ERROR"):
            self.state, self.text = "ERROR", "PAIRING CANCELLED"
        p = self._proc
        if p is not None and p.poll() is None:
            try:
                p.kill()
            except Exception:  # noqa: BLE001
                pass

    def public(self) -> Dict[str, Any]:
        return {"session": self.id, "ipad_id": self.ipad_id, "state": self.state,
                "text": self.text, "name": self.name}


_pairs: Dict[str, PairSession] = {}


def start_pairing(db, ipad: Dict[str, Any]) -> PairSession:
    for s in list(_pairs.values()):
        if s.ipad_id == int(ipad["id"]) or time.time() - s.created > 900:
            s.cancel()
            _pairs.pop(s.id, None)
    s = PairSession(db, ipad)
    s.start()
    _pairs[s.id] = s
    return s


def pairing_session(session_id: str) -> Optional[PairSession]:
    return _pairs.get(session_id)


# ------------------------------------------------------------------------------------- schedule ------
def get_schedule(db) -> Dict[str, Any]:
    s = json.loads(db.get_settings().get(SCHEDULE_KEY) or "{}")
    return {"enabled": bool(s.get("enabled")), "time": s.get("time", "03:30"),
            "concurrency": int(s.get("concurrency", 4)), "last_run": s.get("last_run")}


def set_schedule(db, s: Dict[str, Any]) -> Dict[str, Any]:
    cur = get_schedule(db)
    for k in ("enabled", "time", "concurrency"):
        if s.get(k) is not None:
            cur[k] = s[k]
    db.set_setting(SCHEDULE_KEY, json.dumps(cur))
    return get_schedule(db)


def schedule_tick(db) -> bool:
    """Run the nightly check if it is due. Returns True when it kicked one off."""
    raw = json.loads(db.get_settings().get(SCHEDULE_KEY) or "{}")
    if not raw.get("enabled"):
        return False
    want = str(raw.get("time", "03:30"))
    today = time.strftime("%Y-%m-%d")
    if raw.get("last_run", "")[:10] == today:
        return False
    if time.strftime("%H:%M") < want:
        return False
    raw["last_run"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    db.set_setting(SCHEDULE_KEY, json.dumps(raw))
    start_check(db, None, int(raw.get("concurrency", 4)))
    return True
