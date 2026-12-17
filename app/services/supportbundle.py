"""Support bundle (0.10.0): a sanitized ZIP an engineer can send to Lines Dev support.

Flow: PREVIEW (categories, what each contains, sizes, redaction statement) -> the operator ticks categories ->
GENERATE. Every text goes through the central redaction policy BEFORE it is packaged, and a final scan of the
finished files refuses to produce a bundle that still matches a secret pattern. Never included, by construction:
passwords, pairing credentials, certificates/private keys, DPAPI blobs, the vault file, cookies, session or
activation tokens, the SQLite file itself, provider_data.
"""
from __future__ import annotations

import io
import json
import logging
import platform
import re
import zipfile
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

from app import config
from app.database.db import SCHEMA_VERSION
from app.providers.base import ANDROID_TV, APPLE_TV, capabilities_for
from app.services import redaction
from app.services.apple_tv import pkg_version
from app.services.health import annotate_health

log = logging.getLogger("atvfc.supportbundle")

CATEGORIES = {
    "versions": "Application, schema, Python, Windows and library versions",
    "config": "Non-sensitive configuration (settings; no credentials)",
    "inventory": "Device inventory: name, platform, model, serial, MAC, IP, OS, location, groups, tags, status",
    "health": "Calculated health state of every device and the reasons",
    "diagnostics": "Database health checks and background-task status",
    "command_errors": "Recent command errors (device, command, safe error code, duration)",
    "networks": "Configured network definitions",
    "capabilities": "Capability matrix per platform",
    "applications": "Application accounts (names only), assignments, readiness states, provisioning history codes - no credentials",
    "logs": "Recent application log lines (redacted)",
}
_RESIDUAL = [re.compile(p, re.I) for p in (
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----", r"(?<![A-Za-z0-9])(?:password|passwd|secret|token)\s*[:=]\s*(?!<redacted)[^\s\"',<]{3,}",
    r"set-cookie\s*:", r"authorization\s*:\s*(?:bearer|basic)\s+(?!<redacted)\S+")]


def _tail(path, max_lines: int = 600) -> str:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return "\n".join(lines[-max_lines:])


def _applications(app) -> Dict[str, Any]:
    """Names, states, codes and timestamps. Never a user name, password, secret reference, activation code or token."""
    db = app.state.db
    try:
        svc = app.state.provisioning
        vault = svc.vault
        accounts = [{"id": a["id"], "application": a["app_id"], "name": a["display_name"], "auth_method": a["auth_method"],
                     "credentials_stored": bool(a.get("secret_ref")),
                     "credentials_readable_here": bool(a.get("secret_ref") and vault.available and vault.has_ref(a["secret_ref"])),
                     "assignments": a.get("assignment_count", 0)} for a in db.appaccounts.list_accounts()]
        m = svc.readiness.matrix({"all_apps": True})
        cells = [{"device": r["name"], "platform": r.get("platform"), "application": a, "state": c["state"],
                  "verified_by": c.get("verified_by"), "last_verified_at": c.get("last_verified_at"),
                  "last_error": c.get("last_error")} for r in m["devices"] for a, c in r["cells"].items()]
        hist = [{k: h.get(k) for k in ("started_at", "finished_at", "device_name", "app_id", "account_name", "result", "method",
                                       "verified_by", "error_code")} for h in db.appaccounts.list_history(None, None, 200)]
        return {"vault": {"available": vault.available, "kind": vault.kind}, "accounts": accounts, "readiness": cells, "history": hist}
    except Exception as exc:  # noqa: BLE001
        return {"error": type(exc).__name__}


def _collect(app, cats: Sequence[str]) -> Dict[str, str]:
    db = app.state.db
    out: Dict[str, Any] = {}
    if "versions" in cats:
        out["versions.json"] = {
            "product": config.PRODUCT_NAME, "app_version": config.PROJECT_VERSION, "schema_version": SCHEMA_VERSION,
            "python": platform.python_version(), "os": platform.platform(), "pyatv": pkg_version("pyatv"),
            "androidtvremote2": pkg_version("androidtvremote2"), "fastapi": pkg_version("fastapi"),
            "uvicorn": pkg_version("uvicorn"), "packaged": config.FROZEN}
    if "config" in cats:
        s = db.get_settings()
        out["config.json"] = {k: v for k, v in s.items() if k not in ("logo_file",)}
    rows = db.list_devices()
    if "inventory" in cats:
        out["inventory.json"] = [{
            "id": r["id"], "name": r["room_name"], "platform": r["platform"], "model": r["model"], "serial": r["serial"],
            "mac": r["mac"], "ip": r["ip"], "hostname": r["hostname"], "os_version": r["tvos_version"],
            "location": r["location_path"], "groups": [g["name"] for g in r["groups"]],
            "tags": [t["name"] for t in r["tags"]], "status": r["status"], "paired": r["paired"],
            "lifecycle": r["lifecycle"], "commission_status": r["commission_status"],
            "last_seen": r["last_seen"], "last_connected": r["last_connected"], "simulated": r["simulated"],
        } for r in rows]
    if "health" in cats:
        act = annotate_health(db, [r for r in rows if r["lifecycle"] == "ACTIVE"])
        out["health.json"] = [{"id": r["id"], "name": r["room_name"], **r["health"]} for r in act]
    if "diagnostics" in cats:
        out["diagnostics.json"] = {"database": db.check_health(), "background": getattr(app.state, "tasks", {})}
    if "command_errors" in cats:
        out["command_errors.json"] = db.fleet.recent_command_errors(100)
    if "networks" in cats:
        out["networks.json"] = [{k: n.get(k) for k in ("id", "name", "cidr", "enabled", "source")} for n in db.list_networks()]
    if "capabilities" in cats:
        out["capabilities.json"] = {p: capabilities_for(p) for p in (APPLE_TV, ANDROID_TV)}
    if "applications" in cats:
        out["applications.json"] = _applications(app)
    texts = {k: json.dumps(redaction.redact_obj(v, drop_keys=("provider_data", "services")), indent=2, default=str)
             for k, v in out.items()}
    if "logs" in cats:
        logs = [p for p in sorted(config.LOG_DIR.glob("*.log"))] if config.LOG_DIR.exists() else []
        body = "\n".join(_tail(p) for p in logs[-2:])
        texts["logs.txt"] = redaction.redact(body)
    return texts


def preview(app) -> Dict[str, Any]:
    texts = _collect(app, list(CATEGORIES))
    sizes = {k: len(v.encode()) for k, v in texts.items()}
    cats = []
    for cid, desc in CATEGORIES.items():
        fname = {"versions": "versions.json", "config": "config.json", "inventory": "inventory.json",
                 "health": "health.json", "diagnostics": "diagnostics.json", "command_errors": "command_errors.json",
                 "networks": "networks.json", "capabilities": "capabilities.json", "applications": "applications.json", "logs": "logs.txt"}[cid]
        cats.append({"id": cid, "description": desc, "file": fname, "size": sizes.get(fname, 0)})
    return {"categories": cats,
            "never_included": ["passwords", "pairing credentials and certificates", "private keys", "the encrypted vault / DPAPI data",
                               "cookies, session tokens, activation tokens", "the database file"],
            "redaction": "Every text is passed through the central redaction policy before packaging and the finished "
                         "files are scanned again; a bundle that still matches a secret pattern is not produced."}


def build(app, categories: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    cats = [c for c in (categories or list(CATEGORIES)) if c in CATEGORIES]
    if not cats:
        raise ValueError("no categories selected")
    texts = _collect(app, cats)
    for name, body in texts.items():
        for rx in _RESIDUAL:
            if rx.search(body):
                raise RuntimeError(f"REDACTION CHECK FAILED IN {name} - BUNDLE NOT CREATED")
    manifest = {"product": config.PRODUCT_NAME, "vendor": "Lines Dev Ltd", "app_version": config.PROJECT_VERSION,
                "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "categories": cats,
                "files": [{"path": k, "size": len(v.encode())} for k, v in texts.items()],
                "redaction_applied": True}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(manifest, indent=2))
        for name, body in texts.items():
            z.writestr(name, body)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return {"filename": f"support-bundle-{stamp}.zip", "data": buf.getvalue(), "manifest": manifest}
