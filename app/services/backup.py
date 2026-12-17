"""Backup, restore and database recovery (0.10.0).

PACKAGE  `.linesdevbackup` is a ZIP with a `manifest.json` (product, version, schema/format versions, creation
time, machine identifier, and a SHA-256 for every file) and:

    database/fleet.db             PORTABLE        devices, locations, tags, groups, applications, mappings, saved
                                                  actions, views, commissioning + audit history, settings
    branding/*                    PORTABLE        site logo
    credentials/pyatv_storage.json
    credentials/android_tv/*      PORTABLE, SENSITIVE   pairing credentials. ONLY with include_credentials=True
                                                  (default OFF); the package is then a secret - guard it.
    machine/secrets.dpapi.json    MACHINE-BOUND   Windows DPAPI blobs. They decrypt ONLY on the same computer and
                                                  Windows user. Included only with include_credentials=True and
                                                  restored only when the machine identifier matches. Elsewhere the
                                                  application accounts must be re-entered - they are NOT portable.

RESTORE  validates the package and schema, takes a safety snapshot, refuses writes while it runs, migrates a COPY
of the database first, swaps files only once the copy is healthy, and rolls everything back on any failure.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import platform
import shutil
import sqlite3
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from app import config
from app.database.db import SCHEMA_VERSION, Database

log = logging.getLogger("atvfc.backup")

BACKUP_FORMAT = 1
EXT = ".linesdevbackup"
MAX_UNCOMPRESSED = 600 * 1024 * 1024
ALLOWED_PREFIXES = ("database/", "branding/", "credentials/", "machine/")


class BackupError(Exception):
    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def machine_id() -> str:
    raw = f"{platform.node()}|{uuid.getnode()}|{os.environ.get('USERNAME') or os.environ.get('USER') or ''}"
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _backups_dir(db: Database) -> Path:
    d = db.path.parent / "backups"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _data_dir(db: Database) -> Path:
    return db.path.parent


def create_backup(db: Database, include_credentials: bool = False, note: str = "") -> Dict[str, Any]:
    data = _data_dir(db)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = _backups_dir(db) / f"fleet-{stamp}{EXT}"
    tmp = target.with_suffix(".tmp")
    work = data / ".backup-work"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    try:
        dbcopy = work / "fleet.db"
        src = sqlite3.connect(db.path)
        try:
            dst = sqlite3.connect(dbcopy)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        entries: List[Dict[str, Any]] = []   # (archive path, source, category, portable)

        def add(arc: str, src_path: Path, category: str, portable: bool, sensitive: bool = False) -> None:
            entries.append({"path": arc, "src": src_path, "category": category, "portable": portable,
                            "sensitive": sensitive})
        add("database/fleet.db", dbcopy, "database", True)
        brand = data / "branding"
        if brand.is_dir():
            for f in sorted(brand.iterdir()):
                if f.is_file():
                    add(f"branding/{f.name}", f, "branding", True)
        if include_credentials:
            ps = data / "pyatv_storage.json"
            if ps.exists():
                add("credentials/pyatv_storage.json", ps, "pairing_credentials", True, True)
            ad = data / "credentials" / "android_tv"
            if ad.is_dir():
                for f in sorted(ad.rglob("*")):
                    if f.is_file():
                        add(f"credentials/android_tv/{f.relative_to(ad).as_posix()}", f, "pairing_credentials", True, True)
            vf = data / "secrets.dpapi.json"
            if vf.exists():
                add("machine/secrets.dpapi.json", vf, "dpapi_secrets", False, True)
        with db._conn() as c:
            n_dev = c.execute("SELECT COUNT(*) FROM devices").fetchone()[0]
        manifest = {
            "product": config.PRODUCT_NAME, "vendor": "Lines Dev Ltd", "app_version": config.PROJECT_VERSION,
            "schema_version": SCHEMA_VERSION, "backup_format_version": BACKUP_FORMAT,
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "machine_id": machine_id(), "note": note[:200], "devices": n_dev,
            "includes_credentials": include_credentials,
            "files": [{"path": e["path"], "sha256": _sha(e["src"]), "size": e["src"].stat().st_size,
                       "category": e["category"], "portable": e["portable"], "sensitive": e["sensitive"]}
                      for e in entries],
            "portability": {
                "portable": "database, branding, pairing credentials (if included)",
                "machine_bound": "Windows DPAPI secrets (application account passwords): restore only on the SAME "
                                 "computer and Windows user; otherwise re-enter them",
            },
        }
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("manifest.json", json.dumps(manifest, indent=2))
            for e in entries:
                z.write(e["src"], e["path"])
        tmp.replace(target)
    finally:
        shutil.rmtree(work, ignore_errors=True)
        tmp.unlink(missing_ok=True)
    return {"name": target.name, "path": str(target), "size": target.stat().st_size, "manifest": {
        k: v for k, v in manifest.items() if k != "files"} | {"file_count": len(manifest["files"])}}


def list_backups(db: Database) -> List[Dict[str, Any]]:
    out = []
    for p in sorted(_backups_dir(db).glob(f"*{EXT}"), reverse=True):
        out.append({"name": p.name, "size": p.stat().st_size,
                    "created_at": datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")})
    return out


def backup_path(db: Database, name: str) -> Optional[Path]:
    if not name or "/" in name or "\\" in name or not name.endswith(EXT):
        return None
    p = _backups_dir(db) / name
    return p if p.exists() else None


def inspect_package(path: Path) -> Dict[str, Any]:
    """Validate a package WITHOUT touching anything. Raises BackupError with a precise code."""
    if not zipfile.is_zipfile(path):
        raise BackupError("NOT_A_BACKUP", "THE FILE IS NOT A LINES DEV BACKUP PACKAGE")
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        if "manifest.json" not in names:
            raise BackupError("NO_MANIFEST", "THE PACKAGE HAS NO MANIFEST")
        if sum(i.file_size for i in z.infolist()) > MAX_UNCOMPRESSED:
            raise BackupError("TOO_LARGE", "THE PACKAGE IS LARGER THAN ANY BACKUP THIS PRODUCT CREATES")
        try:
            m = json.loads(z.read("manifest.json"))
        except ValueError:
            raise BackupError("BAD_MANIFEST", "THE MANIFEST IS NOT READABLE") from None
        if not isinstance(m, dict) or "Lines Dev" not in str(m.get("vendor", "")) + str(m.get("product", "")):
            raise BackupError("NOT_A_BACKUP", "THE PACKAGE WAS NOT CREATED BY THIS PRODUCT")
        if int(m.get("backup_format_version", 0)) > BACKUP_FORMAT or int(m.get("backup_format_version", 0)) < 1:
            raise BackupError("FORMAT_UNSUPPORTED", "THE BACKUP FORMAT IS NOT SUPPORTED BY THIS VERSION")
        if int(m.get("schema_version", 0)) > SCHEMA_VERSION:
            raise BackupError("SCHEMA_TOO_NEW", f"THE BACKUP WAS MADE BY A NEWER VERSION (SCHEMA v{m.get('schema_version')}); "
                                                f"THIS VERSION UNDERSTANDS UP TO v{SCHEMA_VERSION}")
        files = m.get("files") or []
        for f in files:
            p = str(f.get("path", ""))
            if p.startswith("/") or ".." in p.split("/") or "\\" in p or not p.startswith(ALLOWED_PREFIXES):
                raise BackupError("UNSAFE_PATH", "THE PACKAGE CONTAINS AN UNSAFE FILE PATH")
            if p not in names:
                raise BackupError("MISSING_FILE", f"THE PACKAGE IS MISSING {p}")
            h = hashlib.sha256()
            with z.open(p) as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
            if h.hexdigest() != f.get("sha256"):
                raise BackupError("CHECKSUM_MISMATCH", f"{p} FAILED ITS CHECKSUM - THE PACKAGE IS DAMAGED OR CHANGED")
        if not any(f["path"] == "database/fleet.db" for f in files):
            raise BackupError("NO_DATABASE", "THE PACKAGE CONTAINS NO DATABASE")
    warnings = []
    same_machine = m.get("machine_id") == machine_id()
    if any(f.get("category") == "dpapi_secrets" for f in files) and not same_machine:
        warnings.append("MACHINE-BOUND SECRETS WERE MADE ON ANOTHER COMPUTER AND WILL NOT BE RESTORED - "
                        "RE-ENTER APPLICATION ACCOUNTS")
    if int(m.get("schema_version", 0)) < SCHEMA_VERSION:
        warnings.append(f"THE DATABASE WILL BE UPGRADED FROM SCHEMA v{m.get('schema_version')} TO v{SCHEMA_VERSION}")
    return {"manifest": m, "same_machine": same_machine, "warnings": warnings,
            "categories": sorted({f["category"] for f in files})}


def swap_database(db: Database, candidate: Path) -> Dict[str, Any]:
    """Replace the live database file by `candidate` (already validated + migrated + healthy).
    Returns a rollback token (the path of the previous file). The caller holds the write lock."""
    old = db.path.with_name(db.path.name + ".pre-restore")
    with db._lock:   # no query can start while the files are swapped
        c = sqlite3.connect(db.path)
        try:
            c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            c.close()
        for suf in ("-wal", "-shm"):
            Path(str(db.path) + suf).unlink(missing_ok=True)
        old.unlink(missing_ok=True)
        os.replace(db.path, old)
        try:
            os.replace(candidate, db.path)
        except Exception:
            os.replace(old, db.path)
            raise
    return {"previous": old}


def rollback_database(db: Database, token: Dict[str, Any]) -> None:
    with db._lock:
        for suf in ("-wal", "-shm"):
            Path(str(db.path) + suf).unlink(missing_ok=True)
        os.replace(token["previous"], db.path)


def prepare_candidate(db: Database, source_db: Path) -> Path:
    """Copy `source_db` beside the live database, run migrations on the COPY and health-check it."""
    tmp = db.path.with_name(db.path.name + ".restore-tmp")
    for suf in ("", "-wal", "-shm"):
        Path(str(tmp) + suf).unlink(missing_ok=True)
    shutil.copy2(source_db, tmp)
    cand = Database(tmp)
    try:
        try:
            cand.init()
        except Exception as exc:  # noqa: BLE001
            raise BackupError("MIGRATION_FAILED", f"THE DATABASE COULD NOT BE UPGRADED: {type(exc).__name__}") from exc
        h = cand.check_health()
        if not h["ok"]:
            raise BackupError("DATABASE_UNHEALTHY", "THE DATABASE IN THE PACKAGE FAILED ITS INTEGRITY CHECK")
        c = sqlite3.connect(tmp)
        try:
            c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            c.close()
    except Exception:
        for suf in ("", "-wal", "-shm"):
            Path(str(tmp) + suf).unlink(missing_ok=True)
        raise
    for f in tmp.parent.glob(tmp.name + ".bak-v*"):
        f.unlink(missing_ok=True)
    for suf in ("-wal", "-shm"):
        Path(str(tmp) + suf).unlink(missing_ok=True)
    return tmp


async def restore_database(app, source_db: Path, *, kind: str = "restore", note: str = "") -> Dict[str, Any]:
    """Shared by 'restore snapshot', 'restore backup' and 'database recovery'. Transactional: either the new
    database is live and healthy, or the previous one is back."""
    state = app.state
    db: Database = state.db
    if getattr(state, "restoring", False):
        raise BackupError("BUSY", "A RESTORE IS ALREADY RUNNING", 409)
    state.restoring = True
    token = None
    candidate = None
    try:
        candidate = prepare_candidate(db, source_db)            # nothing live touched yet
        safety = None
        if db.check_health(deep=False)["checks"][0]["ok"]:
            try:
                safety = state.snapshots.create("pre-restore", note or "before restore")
            except Exception:  # noqa: BLE001 - a corrupt live DB cannot be snapshotted; keep the file copy below
                safety = None
        await state.manager.close_all()                          # live device sessions
        token = swap_database(db, candidate)
        candidate = None
        health = db.check_health()
        if not health["ok"]:
            raise BackupError("DATABASE_UNHEALTHY", "THE RESTORED DATABASE FAILED ITS HEALTH CHECK")
        db.init()                                                # settings defaults, columns, etc.
        db.fleet.audit(f"{kind}_performed", detail={"note": note, "safety_snapshot": (safety or {}).get("name")})
        return {"restored": True, "safety_snapshot": safety["name"] if safety else None,
                "previous_database": token["previous"].name}
    except Exception:
        if token is not None:
            try:
                rollback_database(db, token)
                log.error("Restore failed - the previous database was put back")
            except Exception:  # noqa: BLE001
                log.exception("ROLLBACK FAILED")
        raise
    finally:
        if candidate is not None:
            candidate.unlink(missing_ok=True)
        state.restoring = False


async def restore_backup(app, path: Path, restore_credentials: bool = False) -> Dict[str, Any]:
    info = inspect_package(path)
    db: Database = app.state.db
    data = _data_dir(db)
    work = data / ".restore-work"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    moved: List[tuple] = []
    try:
        with zipfile.ZipFile(path) as z:
            for f in info["manifest"]["files"]:
                dest = work / f["path"]
                dest.parent.mkdir(parents=True, exist_ok=True)
                with z.open(f["path"]) as src, dest.open("wb") as out:
                    shutil.copyfileobj(src, out)
        result = await restore_database(app, work / "database" / "fleet.db", kind="restore",
                                        note=f"package {path.name}")
        try:
            # Files beside the database: branding always; credentials only on request; DPAPI only same machine.
            plan: List[tuple] = []
            if (work / "branding").is_dir():
                plan.append((work / "branding", data / "branding"))
            skipped: List[str] = []
            if restore_credentials:
                if (work / "credentials" / "pyatv_storage.json").exists():
                    plan.append((work / "credentials" / "pyatv_storage.json", data / "pyatv_storage.json"))
                if (work / "credentials" / "android_tv").is_dir():
                    plan.append((work / "credentials" / "android_tv", data / "credentials" / "android_tv"))
                if (work / "machine" / "secrets.dpapi.json").exists():
                    if info["same_machine"]:
                        plan.append((work / "machine" / "secrets.dpapi.json", data / "secrets.dpapi.json"))
                    else:
                        skipped.append("secrets.dpapi.json (machine-bound, different computer)")
            for src, dest in plan:
                backup = dest.with_name(dest.name + ".pre-restore")
                if backup.is_dir():
                    shutil.rmtree(backup, ignore_errors=True)
                else:
                    backup.unlink(missing_ok=True)
                if dest.exists():
                    os.replace(dest, backup)
                moved.append((dest, backup if backup.exists() else None))
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(dest))
        except Exception:
            for dest, backup in reversed(moved):   # put the file-level changes back
                if dest.is_dir():
                    shutil.rmtree(dest, ignore_errors=True)
                else:
                    dest.unlink(missing_ok=True)
                if backup is not None:
                    os.replace(backup, dest)
            raise
        # Application accounts whose secret did not come along must be re-entered (references only in the DB).
        reentry = 0
        try:
            vault = app.state.provisioning.vault
            for a in db.list_accounts():
                if not (vault.available and vault.has(a["app_id"])):
                    db.delete_account(a["app_id"])
                    reentry += 1
            # New-style accounts keep their names and assignments; the ones whose secret is not readable here must be re-entered.
            for a in db.appaccounts.list_accounts():
                if a.get("secret_ref") and not (vault.available and vault.has_ref(a["secret_ref"])):
                    reentry += 1
        except Exception:  # noqa: BLE001
            log.debug("account reconciliation skipped", exc_info=True)
        result.update(warnings=info["warnings"], skipped=skipped, accounts_requiring_reentry=reentry)
        return result
    finally:
        shutil.rmtree(work, ignore_errors=True)
