"""Per-device SCREEN SOURCE mapping: which source supplies a device's picture on the Screen Wall.

    AUTO          the normal installation: whatever the platform itself can genuinely deliver (today: nothing proven)
    APPLE_NATIVE  Apple TV via the paired RemotePairing / CoreDevice screenshot service (needs external pymobiledevice3)
    MAC_AIRPLAY   Apple TV via the Mac's AirPlay screen source - the QuickTime method (Mac app only, 0.17.0)
    GOOGLE_ADB    Google TV via ADB wireless debugging (0.27.0, opt-in per TV)
    APPLE_LIVE    Apple TV via the Apple TV Screen Bridge: wall stills + live view (tvOS 27+, proven 0.18.0)
    GOOGLE_NATIVE Google TV native source (none is proven; selecting it just reports that)
    NETWORK_VIDEO a legitimate network preview (HTTP snapshot, MJPEG, RTSP, HLS, SRT)
    EXTERNAL_AV   same transports, but for an external AV system's preview output (engineering label only)
    NONE          show metadata only
Credentials are NEVER stored here: `credential_ref` names an entry in the encrypted vault.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from app.database.db import now_iso
from app.database.fleet_store import StoreError
from app.services import network_video as nv

MODES = ("AUTO", "APPLE_LIVE", "APPLE_NATIVE", "MAC_AIRPLAY", "GOOGLE_ADB", "GOOGLE_NATIVE", "NETWORK_VIDEO", "EXTERNAL_AV", "NONE")
NETWORK_MODES = ("NETWORK_VIDEO", "EXTERNAL_AV")
MIN_FPS, MAX_FPS = 0.2, 10.0


def vault_key(device_id: int) -> str:
    return f"screen-source-{device_id}"


class ScreenSourceStore:
    def __init__(self, db) -> None:
        self.db = db

    @staticmethod
    def _row(r) -> Dict[str, Any]:
        try:
            opts = json.loads(r["options"] or "{}")
        except ValueError:
            opts = {}
        return {"device_id": r["device_id"], "mode": r["mode"], "source_type": r["source_type"],
                "address": r["address"], "has_credentials": bool(r["credential_ref"]),
                "credential_ref": r["credential_ref"], "expected_label": r["expected_label"], "fps": r["fps"],
                "options": opts, "created_at": r["created_at"], "updated_at": r["updated_at"]}

    def get(self, device_id: int) -> Optional[Dict[str, Any]]:
        with self.db._conn() as c:
            r = c.execute("SELECT * FROM device_screen_sources WHERE device_id=?", (device_id,)).fetchone()
        return self._row(r) if r else None

    def all(self) -> Dict[int, Dict[str, Any]]:
        with self.db._conn() as c:
            return {r["device_id"]: self._row(r) for r in c.execute("SELECT * FROM device_screen_sources")}

    def attach(self, devices: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Put each device's mapping on the row as `screen_config` (None = AUTO) - the sources read it from there."""
        cfg = self.all()
        for d in devices:
            d["screen_config"] = cfg.get(d["id"])
        return devices

    def put(self, device_id: int, mode: str, source_type: Optional[str] = None, address: Optional[str] = None,
            expected_label: str = "", fps: Optional[float] = None, credential_ref: Optional[str] = "keep") -> Dict[str, Any]:
        if mode not in MODES:
            raise StoreError("BAD_REQUEST", "UNKNOWN SCREEN SOURCE", 422)
        with self.db._conn() as c:
            if c.execute("SELECT 1 FROM devices WHERE id=?", (device_id,)).fetchone() is None:
                raise StoreError("NOT_FOUND", "DEVICE NOT FOUND", 404)
        old = self.get(device_id)
        if mode in NETWORK_MODES:
            try:
                address = nv.validate_address(source_type or "", address or "")
            except nv.SourceError as exc:
                raise StoreError("BAD_REQUEST", str(exc), 422) from None
        else:
            source_type, address = None, None
        f = 2.0 if fps is None else float(fps)
        if not MIN_FPS <= f <= MAX_FPS:
            raise StoreError("BAD_REQUEST", f"FRAME RATE MUST BE {MIN_FPS:g} TO {MAX_FPS:g}", 422)
        ref = (old or {}).get("credential_ref") if credential_ref == "keep" else credential_ref
        if mode not in NETWORK_MODES:
            ref = None
        when = now_iso()
        with self.db._conn() as c:
            c.execute(
                "INSERT INTO device_screen_sources(device_id, mode, source_type, address, credential_ref, expected_label, "
                "fps, options, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(device_id) DO UPDATE SET mode=excluded.mode, source_type=excluded.source_type, "
                "address=excluded.address, credential_ref=excluded.credential_ref, expected_label=excluded.expected_label, "
                "fps=excluded.fps, updated_at=excluded.updated_at",
                (device_id, mode, source_type, address, ref, " ".join((expected_label or "").split())[:80], f, "{}", when, when))
        self.db.fleet.audit("screen_source_configured", device_id=device_id,
                            detail={"mode": mode, "source_type": source_type,
                                    "address": nv.safe_label(address) if address else None, "fps": f,
                                    "authentication": bool(ref)})
        return self.get(device_id)

    def delete(self, device_id: int) -> bool:
        with self.db._conn() as c:
            gone = c.execute("DELETE FROM device_screen_sources WHERE device_id=?", (device_id,)).rowcount > 0
        if gone:
            self.db.fleet.audit("screen_source_removed", device_id=device_id)
        return gone

    @staticmethod
    def transfer(c, old_id: int, new_id: int) -> bool:
        """Device replacement: the external preview belongs to the PLACE, so it moves to the replacement (unless the
        replacement already has its own mapping). Runs inside the replacement transaction."""
        if c.execute("SELECT 1 FROM device_screen_sources WHERE device_id=?", (new_id,)).fetchone():
            return False
        return c.execute("UPDATE device_screen_sources SET device_id=?, updated_at=? WHERE device_id=?",
                         (new_id, now_iso(), old_id)).rowcount > 0
