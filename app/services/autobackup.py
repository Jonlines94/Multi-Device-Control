"""AUTOMATIC BACKUPS (0.31.0): a backup package every night, copied to a folder you choose, kept N days.

Settings (JSON in setting "auto_backup"):
    enabled        on / off
    time           "HH:MM" local time (default 03:30)
    folder         where copies go, e.g. a NAS share (\\\\nas\\backups\\fleet). Empty = the app's own backups folder.
    keep_days      copies older than this are removed from that folder (only this app's .linesdevbackup files)
    pairings       include the TV pairings (needed to restore without re-pairing every TV; the file is then a secret)
    last_run / last_ok / last_error / last_file
A backup always runs at most once a day and also catches up if the computer was off at backup time.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import time
from pathlib import Path
from typing import Any, Dict, Optional

from app.services import backup

log = logging.getLogger("atvfc.autobackup")
KEY = "auto_backup"
DEFAULTS = {"enabled": False, "time": "03:30", "folder": "", "keep_days": 30, "pairings": False,
            "last_run": None, "last_ok": None, "last_error": None, "last_file": None}
_NAME = re.compile(r"^fleet-\d{8}T\d{6}Z\.linesdevbackup$")


def get(db) -> Dict[str, Any]:
    try:
        s = json.loads(db.get_settings().get(KEY) or "{}")
    except ValueError:
        s = {}
    return {**DEFAULTS, **{k: v for k, v in s.items() if k in DEFAULTS}}


def _save(db, s: Dict[str, Any]) -> None:
    db.set_setting(KEY, json.dumps(s))


def check_folder(folder: str) -> Optional[str]:
    """None when the folder can be written to, else a plain reason."""
    if not folder:
        return None
    p = Path(folder)
    try:
        p.mkdir(parents=True, exist_ok=True)
        probe = p / ".linesdev-write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return None
    except OSError as exc:
        return f"CANNOT WRITE TO THAT FOLDER ({exc.strerror or type(exc).__name__})"


def update(db, body: Dict[str, Any]) -> Dict[str, Any]:
    s = get(db)
    if "time" in body:
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(body["time"])):
            raise ValueError("THE TIME MUST BE HH:MM (24-HOUR)")
        s["time"] = str(body["time"])
    if "folder" in body:
        folder = str(body["folder"] or "").strip()
        why = check_folder(folder)
        if why:
            raise ValueError(why)
        s["folder"] = folder
    if "keep_days" in body:
        k = int(body["keep_days"])
        if not 1 <= k <= 365:
            raise ValueError("KEEP BETWEEN 1 AND 365 DAYS")
        s["keep_days"] = k
    for b in ("enabled", "pairings"):
        if b in body:
            s[b] = bool(body[b])
    _save(db, s)
    return s


def prune(folder: Path, keep_days: int) -> int:
    """Remove this app's backup files older than keep_days from folder; the newest is always kept."""
    files = sorted((f for f in folder.iterdir() if f.is_file() and _NAME.match(f.name)), key=lambda f: f.name)
    cutoff = time.time() - keep_days * 86400
    gone = 0
    for f in files[:-1]:
        if f.stat().st_mtime < cutoff:
            try:
                f.unlink()
                gone += 1
            except OSError:
                pass
    return gone


def run_now(db, note: str = "automatic nightly backup") -> Dict[str, Any]:
    s = get(db)
    s["last_run"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    try:
        r = backup.create_backup(db, include_credentials=bool(s["pairings"]), note=note)
        src = Path(r["path"])
        dest_dir = Path(s["folder"]) if s["folder"] else src.parent
        if s["folder"]:
            dest_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest_dir / src.name)
        removed = prune(dest_dir, int(s["keep_days"]))
        if s["folder"]:
            prune(src.parent, int(s["keep_days"]))
        s.update(last_ok=s["last_run"], last_error=None, last_file=str(dest_dir / src.name))
        _save(db, s)
        log.info("automatic backup made (%d old removed)", removed)
        return {**s, "removed": removed}
    except Exception as exc:  # noqa: BLE001
        s["last_error"] = str(exc)[:200] or type(exc).__name__
        _save(db, s)
        log.warning("automatic backup failed: %s", type(exc).__name__)
        raise


def due(s: Dict[str, Any], now: Optional[time.struct_time] = None) -> bool:
    if not s["enabled"]:
        return False
    now = now or time.localtime()
    today = time.strftime("%Y-%m-%d", now)
    if (s.get("last_ok") or "")[:10] == today:
        return False
    if (s.get("last_run") or "")[:10] == today and s.get("last_error"):
        return False                       # failed today already: try again tomorrow (the error is shown)
    return time.strftime("%H:%M", now) >= s["time"]


def tick(db) -> bool:
    """Called by the background loop. Runs the nightly backup when it is due; True if one ran."""
    s = get(db)
    if not due(s):
        return False
    try:
        run_now(db)
    except Exception:  # noqa: BLE001 - recorded in last_error, shown in Settings
        pass
    return True
