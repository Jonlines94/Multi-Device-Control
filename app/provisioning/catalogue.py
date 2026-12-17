"""The application catalogue: which streaming applications Fleet Controller knows about, and what is known about each
on each platform. Adding an application means adding a row here and (optionally) a provisioner class; nothing in the
engine, the readiness computation, the device model or the API routes changes.

`apple_id` / `android_id` are the technical identifiers the operator never sees. Only Netflix's are confirmed by
earlier hardware bench tests. The others are UNVERIFIED defaults taken from public listings: the operator can override
any of them under Applications (favourites), and installed-detection must not be trusted for an application whose
identifier is unverified.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from app import config

CATALOGUE: List[Dict[str, Any]] = [
    {"id": "netflix", "name": "Netflix", "apple_id": config.NETFLIX_BUNDLE_ID, "android_id": config.NETFLIX_ANDROID_PACKAGE, "ids_verified": True},
    {"id": "plex", "name": "Plex", "apple_id": "com.plexapp.plex", "android_id": "com.plexapp.android", "ids_verified": False},
    {"id": "youtube", "name": "YouTube", "apple_id": "com.google.ios.youtube", "android_id": "com.google.android.youtube.tv", "ids_verified": False},
    {"id": "prime", "name": "Prime Video", "apple_id": "com.amazon.aiv.AIVApp", "android_id": "com.amazon.amazonvideo.livingroom", "ids_verified": False},
    {"id": "disney", "name": "Disney+", "apple_id": "com.disney.disneyplus", "android_id": "com.disney.disneyplus", "ids_verified": False},
    {"id": "hulu", "name": "Hulu", "apple_id": "com.hulu.plus", "android_id": "com.hulu.livingroomplus", "ids_verified": False},
]
BY_ID = {a["id"]: a for a in CATALOGUE}


def entry(app_id: str) -> Optional[Dict[str, Any]]:
    return BY_ID.get(app_id)


def target_for(app_id: str, provider: str, favourites: Optional[List[Dict[str, Any]]] = None) -> Optional[str]:
    """Technical identifier of the application on a platform. A favourite whose name matches overrides the default."""
    e = BY_ID.get(app_id)
    if e is None:
        return None
    key = "android_id" if provider == "ANDROID_TV" else "apple_id"
    for f in favourites or []:
        if (f.get("name") or "").strip().lower() == e["name"].lower() and f.get(key):
            return f[key]
    return e[key]
