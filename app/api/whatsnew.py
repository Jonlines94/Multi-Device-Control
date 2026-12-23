"""WHAT'S NEW (0.29.2): after an update, the changes since the version this person last used - shown once.

The changelog travels inside the app (CHANGELOG.md next to requirements.txt). A brand-new install shows nothing (it
just remembers the current version); after an update, every changelog section newer than the remembered version is
returned until the person presses Got it.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple

from fastapi import APIRouter, Request

from app import config
from app.api.deps import db_of

router = APIRouter(prefix="/api/whats-new")
KEY = "last_seen_version"
_HEAD = re.compile(r"^## (\d+(?:\.\d+){1,3})\s*[-–]?\s*(.*)$")


def _ver(v: str) -> Tuple[int, ...]:
    try:
        return tuple(int(x) for x in v.split("."))
    except ValueError:
        return (0,)


def sections(text: str) -> List[Dict[str, Any]]:
    """Changelog sections, newest first: [{version, title, lines}]."""
    out: List[Dict[str, Any]] = []
    cur = None
    for line in text.splitlines():
        m = _HEAD.match(line.strip())
        if m:
            cur = {"version": m.group(1), "title": m.group(2).strip(), "lines": []}
            out.append(cur)
        elif cur is not None and line.strip() and not line.startswith("# "):
            cur["lines"].append(line.rstrip())
    return out


def _changelog() -> str:
    for p in (config.RESOURCE_ROOT / "CHANGELOG.md", config.ROOT / "CHANGELOG.md"):
        try:
            return p.read_text(encoding="utf-8")
        except OSError:
            continue
    return ""


def pending(db, current: str) -> Dict[str, Any]:
    seen = (db.get_settings().get(KEY) or "").strip()
    if not seen:                       # first run of a new install: nothing to announce
        db.set_setting(KEY, current)
        return {"version": current, "since": None, "sections": []}
    if _ver(seen) >= _ver(current):
        return {"version": current, "since": seen, "sections": []}
    new = [s for s in sections(_changelog()) if _ver(seen) < _ver(s["version"]) <= _ver(current)]
    return {"version": current, "since": seen, "sections": new[:8]}


@router.get("")
async def get_new(request: Request):
    return pending(db_of(request), config.PROJECT_VERSION)


@router.post("/seen")
async def seen(request: Request):
    db_of(request).set_setting(KEY, config.PROJECT_VERSION)
    return {"ok": True, "version": config.PROJECT_VERSION}
