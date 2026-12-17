"""Configuration snapshots (0.10.0): a point-in-time copy of the fleet database (devices, locations, tags,
groups, applications, saved actions, branding records, commissioning and audit history - everything the
controller itself keeps in SQLite) taken automatically before significant operations.

A snapshot is NOT a backup package: it never contains pairing credentials, certificates or the encrypted
vault, and it lives next to the database. Restoring one therefore keeps the current pairing credentials."""
from __future__ import annotations

import json
import logging
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from app import config

log = logging.getLogger("atvfc.snapshots")
SAFE = re.compile(r"^[A-Za-z0-9_.\-]+$")
KINDS = ("manual", "bulk-edit", "replace-device", "import", "restore", "migration", "pre-restore", "scheduled")


class SnapshotService:
    def __init__(self, db) -> None:
        self.db = db

    @property
    def dir(self) -> Path:
        d = self.db.path.parent / "snapshots"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def create(self, kind: str = "manual", note: str = "") -> Dict[str, Any]:
        kind = kind if kind in KINDS else "manual"
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        name = f"{stamp}__{kind}"
        target = self.dir / f"{name}.db"
        src = sqlite3.connect(self.db.path)
        try:
            dst = sqlite3.connect(target)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        with self.db._conn() as c:
            version = c.execute("PRAGMA user_version").fetchone()[0]
            n = c.execute("SELECT COUNT(*) FROM devices").fetchone()[0]
        meta = {"name": name, "kind": kind, "note": note[:200], "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "schema_version": version, "app_version": config.PROJECT_VERSION, "devices": n,
                "size": target.stat().st_size}
        (self.dir / f"{name}.json").write_text(json.dumps(meta), encoding="utf-8")
        self.prune()
        log.info("Snapshot created: %s (%s)", name, kind)
        return meta

    def adopt_file(self, source: Path, kind: str, note: str = "") -> Dict[str, Any]:
        """Register an existing database file (the automatic pre-migration backup) as a listed snapshot."""
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        name = f"{stamp}__{kind}"
        target = self.dir / f"{name}.db"
        src = sqlite3.connect(source)
        try:
            ver = src.execute("PRAGMA user_version").fetchone()[0]
            n = src.execute("SELECT COUNT(*) FROM devices").fetchone()[0]
            dst = sqlite3.connect(target)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        meta = {"name": name, "kind": kind, "note": note[:200],
                "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "schema_version": ver,
                "app_version": config.PROJECT_VERSION, "devices": n, "size": target.stat().st_size}
        (self.dir / f"{name}.json").write_text(json.dumps(meta), encoding="utf-8")
        return meta

    def list(self) -> List[Dict[str, Any]]:
        out = []
        for j in sorted(self.dir.glob("*.json"), reverse=True):
            try:
                m = json.loads(j.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if (self.dir / f"{m.get('name', '')}.db").exists():
                out.append(m)
        return out

    def path_for(self, name: str) -> Optional[Path]:
        if not SAFE.match(name or ""):
            return None
        p = self.dir / f"{name}.db"
        return p if p.exists() else None

    def delete(self, name: str) -> bool:
        p = self.path_for(name)
        if p is None:
            return False
        p.unlink(missing_ok=True)
        (self.dir / f"{name}.json").unlink(missing_ok=True)
        return True

    def prune(self) -> None:
        """Keep the newest `snapshot_retention` snapshots (default 20); always keep the newest pre-restore one."""
        try:
            keep = max(3, int(self.db.get_settings().get("snapshot_retention", "20")))
        except (ValueError, TypeError):
            keep = 20
        items = self.list()
        protected = next((m["name"] for m in items if m["kind"] == "pre-restore"), None)
        for m in items[keep:]:
            if m["name"] != protected:
                self.delete(m["name"])
