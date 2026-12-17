"""Commissioning workflow (0.10.0), provider independent.

A CommissioningSession holds several devices; each device carries one result per stage, persisted after every
step, so a session survives a restart and can be resumed. The stages follow the product workflow:

    DISCOVER, SELECT_NEW      recorded when the device joins the session (it was found and chosen)
    IDENTIFY                  provider + identifier + model are known                     required
    NAME                      a friendly name other than the default
    ASSIGN_LOCATION           a location node is assigned
    GROUPS, TAGS              organisational, optional
    PAIR                      control credentials exist                                    required
    CONNECTION_TEST           a real read-only command (`info`) succeeds                   required
    REMOTE_TEST               HOME key accepted (capability driven)                        required (NOT_SUPPORTED ok)
    APP_LAUNCH_TEST           the test application launch is accepted (NOT visually confirmed)  required (NOT_SUPPORTED ok)
    TEXT_INPUT_TEST           capability driven; NOT_SUPPORTED is never a failure           optional
    PROVISIONING_STATUS       from the provisioning records                                optional
    HEALTH_CHECK              the calculated health                                        required

States: NOT_RUN, PASS, WARNING, FAIL, NOT_SUPPORTED, REQUIRES_ACTION.
"Accepted" is not "seen": a launch/key the device ACCEPTED is PASS with the note that it was not visually
confirmed; the operator may confirm visually (an override with a mandatory note, recorded as such).
"""
from __future__ import annotations

import base64
import html
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from app import config
from app.database.db import now_iso
from app.providers.base import Capability
from app.services.fleet import device_for_row
from app.services.health import annotate_health

log = logging.getLogger("atvfc.commissioning")

STAGES = ["DISCOVER", "SELECT_NEW", "IDENTIFY", "NAME", "ASSIGN_LOCATION", "GROUPS", "TAGS", "PAIR",
          "CONNECTION_TEST", "REMOTE_TEST", "APP_LAUNCH_TEST", "TEXT_INPUT_TEST", "PROVISIONING_STATUS", "APPLICATION_READINESS", "HEALTH_CHECK"]
LABELS = {"DISCOVER": "Discover", "SELECT_NEW": "Select new device", "IDENTIFY": "Identify", "NAME": "Name",
          "ASSIGN_LOCATION": "Assign location", "GROUPS": "Groups", "TAGS": "Tags", "PAIR": "Pair",
          "CONNECTION_TEST": "Connection test", "REMOTE_TEST": "Remote test", "APP_LAUNCH_TEST": "App launch test",
          "TEXT_INPUT_TEST": "Text input test", "PROVISIONING_STATUS": "Provisioning status", "APPLICATION_READINESS": "Application readiness",
          "HEALTH_CHECK": "Health check"}
REQUIRED = ("IDENTIFY", "PAIR", "CONNECTION_TEST", "REMOTE_TEST", "APP_LAUNCH_TEST", "HEALTH_CHECK")
AUTOMATIC = ("IDENTIFY", "NAME", "ASSIGN_LOCATION", "GROUPS", "TAGS", "PAIR", "PROVISIONING_STATUS", "APPLICATION_READINESS", "HEALTH_CHECK")
ACTIVE_TESTS = ("CONNECTION_TEST", "REMOTE_TEST", "APP_LAUNCH_TEST", "TEXT_INPUT_TEST")
OVERRIDABLE = ("REMOTE_TEST", "APP_LAUNCH_TEST", "TEXT_INPUT_TEST")
STATES = ("NOT_RUN", "PASS", "WARNING", "FAIL", "NOT_SUPPORTED", "REQUIRES_ACTION")
OK_FOR_REQUIRED = ("PASS", "WARNING", "NOT_SUPPORTED")
TEST_APP = config.NETFLIX_BUNDLE_ID    # any launchable app; the operator can choose another


def _r(state: str, message: str = "", **extra: Any) -> Dict[str, Any]:
    return {"state": state, "message": message, "at": now_iso(), **extra}


def blank() -> Dict[str, Dict[str, Any]]:
    return {s: {"state": "NOT_RUN", "message": "", "at": None} for s in STAGES}


def overall(stages: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """-> {overall, blockers[], warnings[]}. Pure; the single place the completion rules live.
    A REQUIRED stage must be PASS, WARNING or NOT_SUPPORTED. Anything else blocks completion (NOT_READY)."""
    blockers, warnings = [], []
    for s in STAGES:
        entry = stages.get(s) or {}
        st = entry.get("state", "NOT_RUN")
        if s in REQUIRED and st not in OK_FOR_REQUIRED:
            blockers.append({"stage": s, "state": st})
        elif st in ("WARNING", "FAIL", "REQUIRES_ACTION"):
            warnings.append({"stage": s, "state": st, "message": entry.get("message", "")})
    state = "NOT_READY" if blockers else ("READY_WITH_WARNINGS" if warnings else "READY")
    return {"overall": state, "blockers": blockers, "warnings": warnings}


class CommissioningService:
    def __init__(self, app) -> None:
        self.app = app

    @property
    def db(self):
        return self.app.state.db

    # ------------------------------------------------------------ sessions
    def create(self, name: str, device_ids: List[int]) -> Dict[str, Any]:
        s = self.db.fleet.create_session(name, device_ids)
        for d in s["devices"]:
            stages = blank()
            stages["DISCOVER"] = _r("PASS", "Found by discovery")
            stages["SELECT_NEW"] = _r("PASS", "Selected for commissioning")
            self.db.fleet.save_session_device(s["id"], d["device_id"], stages, "NOT_READY")
        self.db.fleet.audit("commissioning_started", detail={"session": s["id"], "devices": len(s["devices"])})
        return self.get(s["id"])  # type: ignore[return-value]

    def get(self, sid: int) -> Optional[Dict[str, Any]]:
        s = self.db.fleet.get_session(sid)
        if s is None:
            return None
        for d in s["devices"]:
            row = self.db.get_device(d["device_id"])
            d["device"] = None if row is None else {
                "id": row["id"], "name": row["room_name"], "platform": row["platform"], "provider": row["provider"],
                "ip": row["ip"], "model": row["model"], "location": row["location_path"],
                "commission_status": row["commission_status"], "capabilities": row["capabilities"]}
            d.update(overall(d["stages"]))
        return s

    # ------------------------------------------------------------ evaluation
    def _auto(self, row: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        known = bool(row.get("identifier")) and bool(row.get("provider"))
        out["IDENTIFY"] = _r("PASS" if known and row.get("model") else ("WARNING" if known else "FAIL"),
                             "Identified" if known and row.get("model") else
                             ("Model not reported by the device" if known else "Device could not be identified"))
        default_names = {row.get("name"), row.get("ip"), None, ""}
        out["NAME"] = _r("PASS" if row["room_name"] not in default_names else "WARNING",
                         "Friendly name set" if row["room_name"] not in default_names else "Still using the default name")
        out["ASSIGN_LOCATION"] = _r("PASS" if row.get("location_id") else "WARNING",
                                    row["location_path"] if row.get("location_id") else "No location assigned")
        out["GROUPS"] = _r("PASS" if row["groups"] else "NOT_RUN",
                           ", ".join(g["name"] for g in row["groups"]) or "No group (optional)")
        out["TAGS"] = _r("PASS" if row["tags"] else "NOT_RUN",
                         ", ".join(t["name"] for t in row["tags"]) or "No tags (optional)")
        paired = row.get("paired")
        out["PAIR"] = _r("PASS" if paired else "REQUIRES_ACTION",
                         "Control credentials present" if paired else "Pair this device, then run the tests again")
        with self.db._conn() as c:
            prov = [dict(x) for x in c.execute("SELECT app_id, state FROM provisioning_status WHERE device_id=?",
                                               (row["id"],))]
        bad = [p for p in prov if p["state"] in ("REQUIRES_ACTION", "LOGIN_REQUIRED", "RE_PROVISION_REQUIRED",
                                                  "FAILED", "PROFILE_REQUIRED")]
        if bad:
            out["PROVISIONING_STATUS"] = _r("REQUIRES_ACTION", f"{len(bad)} application(s) need provisioning")
        elif prov:
            out["PROVISIONING_STATUS"] = _r("PASS", "Provisioning records are in order")
        else:
            out["PROVISIONING_STATUS"] = _r("NOT_RUN", "No applications configured for this device (optional)")
        out["APPLICATION_READINESS"] = self._app_readiness(row)
        h = annotate_health(self.db, [row])[0]["health"]
        out["HEALTH_CHECK"] = _r({"HEALTHY": "PASS", "WARNING": "WARNING", "CRITICAL": "FAIL"}.get(h["state"], "WARNING"),
                                 f"{h['state'].title()}: " + ("; ".join(h["reasons"]) or "no issues"))
        return out

    def _app_readiness(self, row: Dict[str, Any]) -> Dict[str, Any]:
        """Optional step: the streaming accounts this device is expected to carry, and whether anyone has verified them."""
        try:
            cells = [c for c in self.app.state.provisioning.readiness.device_view(row["id"])["applications"] if c.get("expected_account")]
        except Exception:  # noqa: BLE001
            return _r("NOT_RUN", "Application readiness is not available (optional)")
        if not cells:
            return _r("NOT_RUN", "No streaming accounts assigned (optional)")
        bad = [c for c in cells if c["attention"]]
        if bad:
            return _r("REQUIRES_ACTION", f"{len(bad)} of {len(cells)} application(s) need sign-in or attention")
        exp = [c for c in cells if c["state"] != "READY_VERIFIED" or c.get("stale")]
        if exp:
            return _r("WARNING", f"{len(exp)} of {len(cells)} application(s) are expected but not verified")
        return _r("PASS", f"{len(cells)} application(s) verified")

    async def _active(self, row: Dict[str, Any], which: List[str], app_id: str) -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        manager = self.app.state.manager
        device = device_for_row(manager, row)
        caps = row["capabilities"]

        async def run(cmd: str, params: Optional[dict] = None):
            return await manager.command(device, cmd, params or {})
        conn_ok = None
        if "CONNECTION_TEST" in which:
            if not row.get("paired"):
                out["CONNECTION_TEST"] = _r("REQUIRES_ACTION", "Not paired - pair the device first")
                conn_ok = False
            else:
                res = await run("info")
                conn_ok = res.ok
                out["CONNECTION_TEST"] = _r("PASS" if res.ok else "FAIL",
                                            f"Connected in {res.duration_ms} ms" if res.ok else res.message,
                                            code=res.code)
        if conn_ok is False:
            for s in ("REMOTE_TEST", "APP_LAUNCH_TEST", "TEXT_INPUT_TEST"):
                if s in which:
                    out[s] = _r("REQUIRES_ACTION", "Skipped: the connection test did not pass")
            return out
        if "REMOTE_TEST" in which:
            if not caps.get(Capability.REMOTE_CONTROL.value, {}).get("supported"):
                out["REMOTE_TEST"] = _r("NOT_SUPPORTED", "Not supported by this provider.")
            else:
                res = await run("home")
                out["REMOTE_TEST"] = _r("PASS" if res.ok else "FAIL",
                                        "HOME key accepted by the device (not visually confirmed)" if res.ok else res.message,
                                        code=res.code, visual=False)
        if "APP_LAUNCH_TEST" in which:
            if not caps.get(Capability.APP_LAUNCH.value, {}).get("supported"):
                out["APP_LAUNCH_TEST"] = _r("NOT_SUPPORTED", "Not supported by this provider.")
            else:
                res = await run("launch_app", {"bundle_id": app_id})
                out["APP_LAUNCH_TEST"] = _r("PASS" if res.ok else "FAIL",
                                            "Launch accepted by the device (not visually confirmed)" if res.ok else res.message,
                                            code=res.code, visual=False, app=app_id)
        if "TEXT_INPUT_TEST" in which:
            if not caps.get(Capability.TEXT_INPUT.value, {}).get("supported"):
                out["TEXT_INPUT_TEST"] = _r("NOT_SUPPORTED", "Not supported by this provider.")
            elif row["provider"] == "APPLE_TV":
                res = await run("text_get")
                out["TEXT_INPUT_TEST"] = _r("PASS" if res.ok else "REQUIRES_ACTION",
                                            "A text field is focused and readable" if res.ok else
                                            "Open a text field on the TV, then run this test again", code=res.code)
            else:
                out["TEXT_INPUT_TEST"] = _r("REQUIRES_ACTION", "Append-only input cannot be checked automatically - "
                                            "confirm on the screen")
        return out

    async def run(self, sid: int, device_id: int, stages: Optional[List[str]] = None,
                  app_id: Optional[str] = None) -> Dict[str, Any]:
        s = self.db.fleet.get_session(sid)
        entry = next((d for d in (s or {}).get("devices", []) if d["device_id"] == device_id), None)
        if entry is None:
            raise KeyError("not in session")
        row = self.db.get_device(device_id)
        if row is None:
            raise KeyError("device gone")
        want = [x for x in (stages or [*AUTOMATIC, *ACTIVE_TESTS]) if x in STAGES]
        results = dict(entry["stages"]) or blank()
        for k in STAGES:
            results.setdefault(k, {"state": "NOT_RUN", "message": "", "at": None})
        results.update({k: v for k, v in self._auto(row).items() if k in want})
        self.db.fleet.save_session_device(sid, device_id, results, overall(results)["overall"])
        active = [x for x in want if x in ACTIVE_TESTS]
        if active:
            for name, r in (await self._active(row, active, app_id or TEST_APP)).items():
                prev = results.get(name, {})
                if prev.get("override_note") and r["state"] in ("PASS", "NOT_SUPPORTED"):
                    r["override_note"] = prev["override_note"]
                results[name] = r
                self.db.fleet.save_session_device(sid, device_id, results, overall(results)["overall"])
            # health depends on what the tests just did
            row = self.db.get_device(device_id) or row
            results["HEALTH_CHECK"] = self._auto(row)["HEALTH_CHECK"]
        ov = overall(results)
        self.db.fleet.save_session_device(sid, device_id, results, ov["overall"])
        return {"device_id": device_id, "stages": results, **ov}

    def override(self, sid: int, device_id: int, stage: str, note: str) -> Dict[str, Any]:
        if stage not in OVERRIDABLE:
            raise ValueError("ONLY THE ON-SCREEN TESTS CAN BE CONFIRMED BY THE OPERATOR")
        note = " ".join((note or "").split())
        if len(note) < 3:
            raise ValueError("A NOTE IS REQUIRED WHEN CONFIRMING A TEST BY HAND")
        s = self.db.fleet.get_session(sid)
        entry = next((d for d in (s or {}).get("devices", []) if d["device_id"] == device_id), None)
        if entry is None:
            raise KeyError("not in session")
        stages = entry["stages"]
        stages[stage] = _r("PASS", "Confirmed on screen by the operator", override_note=note[:200], visual=True)
        ov = overall(stages)
        self.db.fleet.save_session_device(sid, device_id, stages, ov["overall"])
        self.db.fleet.audit("commissioning_override", detail={"stage": stage, "note": note[:200]}, device_id=device_id)
        return {"stages": stages, **ov}

    def set_notes(self, sid: int, device_id: int, notes: str) -> None:
        s = self.db.fleet.get_session(sid)
        entry = next((d for d in (s or {}).get("devices", []) if d["device_id"] == device_id), None)
        if entry is None:
            raise KeyError("not in session")
        self.db.fleet.save_session_device(sid, device_id, entry["stages"], entry["overall"], notes=notes[:1000])

    def complete(self, sid: int, device_id: int) -> Dict[str, Any]:
        """Mark the device COMMISSIONED. Refused unless every REQUIRED stage passed (or is NOT_SUPPORTED)."""
        s = self.db.fleet.get_session(sid)
        entry = next((d for d in (s or {}).get("devices", []) if d["device_id"] == device_id), None)
        if entry is None:
            raise KeyError("not in session")
        ov = overall(entry["stages"])
        if ov["overall"] == "NOT_READY":
            raise PermissionError(ov["blockers"])
        when = now_iso()
        self.db.update_device(device_id, commission_status="COMMISSIONED", commission_date=when)
        self.db.fleet.save_session_device(sid, device_id, entry["stages"], ov["overall"], completed_at=when)
        row = self.db.get_device(device_id)
        self.db.fleet.audit("commissioning_completed", row, {"overall": ov["overall"], "session": sid})
        if ov["warnings"]:
            self.db.fleet.notify(f"commission-warning:{device_id}", "COMMISSIONING_WARNING",
                                 f"{row['room_name']} was commissioned with warnings",
                                 "; ".join(f"{w['stage']}" for w in ov["warnings"]), "warn", device_id)
        return {"device_id": device_id, "commissioned": True, "commission_date": when, **ov}

    # ------------------------------------------------------------ report
    def report_html(self, sid: int, device_id: int) -> str:
        s = self.get(sid)
        entry = next((d for d in (s or {}).get("devices", []) if d["device_id"] == device_id), None)
        row = self.db.get_device(device_id)
        if entry is None or row is None:
            raise KeyError("not found")
        settings = self.db.get_settings()
        e = html.escape

        def img(path, mime="image/png"):
            try:
                return "data:%s;base64,%s" % (mime, base64.b64encode(path.read_bytes()).decode())
            except OSError:
                return ""
        ld = img(config.STATIC_DIR / "brand" / "lines-dev-logo.png")
        site_logo = ""
        stored = (settings.get("logo_file") or "").split("?")[0]
        if stored and (config.BRANDING_DIR / stored).exists():
            ext = stored.rsplit(".", 1)[-1].lower()
            site_logo = img(config.BRANDING_DIR / stored, {"svg": "image/svg+xml", "jpg": "image/jpeg",
                                                         "jpeg": "image/jpeg"}.get(ext, "image/" + ext))

        def unk(v):
            return e(str(v)) if v not in (None, "") else "UNKNOWN"
        rows = "".join(
            f"<tr><td>{e(LABELS[k])}</td><td class='{e(v['state'].lower())}'>{e(v['state'].replace('_', ' '))}</td>"
            f"<td>{e(v.get('message', ''))}{(' (operator note: ' + e(v['override_note']) + ')') if v.get('override_note') else ''}</td></tr>"
            for k, v in ((k, entry['stages'].get(k, {'state': 'NOT_RUN'})) for k in STAGES))
        warns = "".join(f"<li>{e(LABELS.get(w['stage'], w['stage']))}: {e(w.get('message', '') or w['state'])}</li>"
                        for w in entry["warnings"]) or "<li>None</li>"
        when = row.get("commission_date") or entry.get("completed_at")
        return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>Commissioning report - {e(row['room_name'])}</title>
<style>
body{{font:13px/1.45 Segoe UI,Arial,sans-serif;color:#10151c;margin:32px auto;max-width:860px;padding:0 24px}}
header{{display:flex;justify-content:space-between;align-items:center;border-bottom:2px solid #10151c;padding-bottom:12px}}
header img{{max-height:46px;max-width:240px}}
h1{{font-size:20px;margin:18px 0 4px}} h2{{font-size:13px;letter-spacing:.04em;margin:22px 0 6px;border-bottom:1px solid #c8d0da;padding-bottom:3px}}
table{{border-collapse:collapse;width:100%}} td,th{{padding:4px 8px;border-bottom:1px solid #dfe4ea;text-align:left;vertical-align:top}}
td:first-child{{width:34%;color:#46515f}} .pass{{color:#0a7a3c;font-weight:600}} .fail,.requires_action{{color:#b3261e;font-weight:600}}
.warning{{color:#9a6200;font-weight:600}} .not_supported,.not_run{{color:#5a6674}}
footer{{margin-top:34px;border-top:1px solid #c8d0da;padding-top:8px;color:#5a6674;font-size:11px}}
@media print{{body{{margin:0}}}}
</style></head><body>
<header><img src="{ld}" alt="Lines Dev"><div>{('<img src="%s" alt="Site logo">' % site_logo) if site_logo else ''}</div></header>
<h1>Commissioning report</h1>
<p>{e(entry['overall'].replace('_', ' '))} - {unk(when)}</p>
<h2>DEVICE</h2><table>
<tr><td>Site</td><td>{unk(settings.get('site_name'))}</td></tr>
<tr><td>Location</td><td>{unk(row['location_path'])}</td></tr>
<tr><td>Device</td><td>{e(row['room_name'])}</td></tr>
<tr><td>Provider</td><td>{e(row['platform_label'])}</td></tr>
<tr><td>Model</td><td>{unk(row['model'])}</td></tr>
<tr><td>Serial</td><td>{unk(row['serial'])}</td></tr>
<tr><td>MAC</td><td>{unk(row['mac'])}</td></tr>
<tr><td>IP address</td><td>{unk(row['ip'])}</td></tr>
<tr><td>OS version</td><td>{unk(row['tvos_version'])}</td></tr>
<tr><td>Commission date</td><td>{unk(when)}</td></tr></table>
<h2>RESULTS</h2><table>{rows}</table>
<h2>WARNINGS</h2><ul>{warns}</ul>
<h2>NOTES</h2><p>{e(entry.get('notes') or '') or 'None'}</p>
<footer>&copy; 2026 Lines Dev Ltd. All rights reserved.</footer></body></html>"""
