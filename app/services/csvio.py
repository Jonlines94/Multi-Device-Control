"""CSV import / export (0.10.0).

IMPORT never pairs, connects or probes anything. Imported devices are created UNPAIRED and UNVERIFIED with a
placeholder identity (IMPORT-*) that is replaced by the real identifier when the device is later discovered or
added through the normal flow. Flow: PREVIEW (validation, duplicate detection, per-row errors) -> COMMIT (only
valid, non-duplicate rows; one transaction-sized snapshot is taken first for large imports).

EXPORT writes only safe fields. It never reads credentials, provider_data or the vault.
"""
from __future__ import annotations

import csv
import io
import ipaddress
import uuid
from typing import Any, Dict, List, Tuple

from app.database.db import now_iso

MAX_ROWS = 5000
MAX_BYTES = 2 * 1024 * 1024
IMPORT_COLUMNS = ["name", "ip", "provider", "location", "groups", "tags", "notes"]
EXPORT_COLUMNS = ["name", "provider", "model", "serial", "mac", "ip", "location", "groups", "tags", "os_version",
                  "last_seen", "health", "commission_status"]
PROVIDER_ALIASES = {
    "apple_tv": "APPLE_TV", "appletv": "APPLE_TV", "apple tv": "APPLE_TV", "tvos": "APPLE_TV",
    "android_tv": "ANDROID_TV", "androidtv": "ANDROID_TV", "android tv": "ANDROID_TV",
    "google_tv": "ANDROID_TV", "googletv": "ANDROID_TV", "google tv": "ANDROID_TV",
}
_FORMULA = ("=", "+", "-", "@", "\t", "\r")


class ImportError_(ValueError):
    pass


def _split(v: str) -> List[str]:
    return [x.strip() for x in (v or "").replace(";", ",").split(",") if x.strip()]


def _safe_cell(v: Any) -> str:
    """Spreadsheet formula injection guard for exported text."""
    s = "" if v is None else str(v)
    return "'" + s if s.startswith(_FORMULA) else s


def parse(text: str) -> Tuple[List[str], List[Dict[str, str]]]:
    if len(text.encode("utf-8", "replace")) > MAX_BYTES:
        raise ImportError_("THE FILE IS TOO LARGE (MAX 2 MB)")
    text = text.lstrip("﻿")
    try:
        dialect = csv.Sniffer().sniff(text[:2048], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    cols = [(c or "").strip().lower() for c in (reader.fieldnames or [])]
    if not cols:
        raise ImportError_("THE FILE HAS NO HEADER ROW")
    reader.fieldnames = cols
    if "ip" not in cols:
        raise ImportError_("THE FILE NEEDS AN 'ip' COLUMN (columns: " + ", ".join(IMPORT_COLUMNS) + ")")
    rows = []
    for i, r in enumerate(reader):
        if i >= MAX_ROWS:
            raise ImportError_(f"TOO MANY ROWS (MAX {MAX_ROWS})")
        rows.append({k: (v or "").strip() for k, v in r.items() if k})
    return cols, rows


def preview(db, text: str) -> Dict[str, Any]:
    cols, rows = parse(text)
    existing_ip = {r["ip"]: r for r in db.list_devices() if r["lifecycle"] == "ACTIVE"}
    existing_name = {r["room_name"].lower(): r for r in db.list_devices() if r["lifecycle"] == "ACTIVE"}
    seen_ip: Dict[str, int] = {}
    out = []
    for n, r in enumerate(rows, start=2):   # line 1 is the header
        problems: List[str] = []
        status = "OK"
        ip = r.get("ip", "")
        try:
            ipaddress.IPv4Address(ip)
        except ValueError:
            problems.append("IP address is not a valid IPv4 address")
        provider = PROVIDER_ALIASES.get((r.get("provider", "") or "").lower().replace("-", "_"),
                                        (r.get("provider", "") or "").upper())
        if provider not in ("APPLE_TV", "ANDROID_TV"):
            problems.append("Provider must be APPLE_TV or ANDROID_TV")
        name = r.get("name") or ip
        if len(name) > 80:
            problems.append("Name is longer than 80 characters")
        if problems:
            status = "ERROR"
        else:
            if ip in existing_ip:
                status, problems = "DUPLICATE", [f"IP already used by '{existing_ip[ip]['room_name']}'"]
            elif ip in seen_ip:
                status, problems = "DUPLICATE", [f"IP repeated from line {seen_ip[ip]}"]
            elif name.lower() in existing_name:
                status, problems = "DUPLICATE", [f"Name already used by device #{existing_name[name.lower()]['id']}"]
            seen_ip.setdefault(ip, n)
        out.append({"line": n, "status": status, "problems": problems, "name": name, "ip": ip, "provider": provider,
                    "location": r.get("location", ""), "groups": _split(r.get("groups", "")),
                    "tags": _split(r.get("tags", "")), "notes": r.get("notes", "")})
    summary = {k: sum(1 for x in out if x["status"] == k) for k in ("OK", "DUPLICATE", "ERROR")}
    return {"columns": cols, "unknown_columns": [c for c in cols if c not in IMPORT_COLUMNS], "rows": out,
            "summary": summary | {"total": len(out)}, "never_pairs": True}


def commit(db, text: str) -> Dict[str, Any]:
    pv = preview(db, text)
    f = db.fleet
    created = []
    for r in pv["rows"]:
        if r["status"] != "OK":
            continue
        group_ids = [db.ensure_group(g)["id"] for g in r["groups"]]
        row = db.add_device(identifier=f"IMPORT-{uuid.uuid4().hex[:12].upper()}", room_name=r["name"], ip=r["ip"],
                            provider=r["provider"], notes=r["notes"], group_ids=group_ids, net_state=None,
                            discovery_sources=["manual"], discovery_method="csv-import")
        loc = f.ensure_location_path(r["location"]) if r["location"] else None
        fields: Dict[str, Any] = {"verification": "UNVERIFIED", "companion_paired": False}
        if loc:
            fields["location_id"] = loc
        db.update_device(row["id"], **fields)
        if loc:
            f.assign_location([row["id"]], loc)   # also keeps the legacy text in step
        if r["tags"]:
            f.tag_devices([f.ensure_tag(t) for t in r["tags"]], [row["id"]])
        created.append(row["id"])
        f.audit("device_added", row, {"via": "csv-import"})
    f.audit("import_completed", detail={"created": len(created), "skipped": pv["summary"]["DUPLICATE"] + pv["summary"]["ERROR"]})
    return {"created": len(created), "device_ids": created, "summary": pv["summary"]}


def export(db) -> str:
    from app.services.health import annotate_health
    rows = annotate_health(db, [r for r in db.list_devices() if r["lifecycle"] == "ACTIVE"])
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(EXPORT_COLUMNS)
    for r in rows:
        w.writerow([_safe_cell(x) for x in (
            r["room_name"], r["provider"], r["model"], r["serial"], r["mac"], r["ip"], r["location_path"],
            "; ".join(g["name"] for g in r["groups"]), "; ".join(t["name"] for t in r["tags"]), r["tvos_version"],
            r["last_seen"], r["health"]["state"], r["commission_status"])])
    return buf.getvalue()
