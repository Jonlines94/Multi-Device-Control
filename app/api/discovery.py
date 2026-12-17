"""Discovery (multicast + targeted by IP) and GUI-driven pairing."""
from __future__ import annotations

from fastapi import APIRouter, Request

from app.api.deps import ApiError, api_error_from, db_of, discovery_of, manager_of
from app.models.schemas import DiscoverRequest, IpRequest, PairCancelRequest, PairFinishRequest, PairStartRequest
from app.providers import android as android_provider
from app.providers.base import ANDROID_TV
from app.services import network
from app.database.db import now_iso
from app.services.fleet import annotate, apply_conf, link_credential
from app.services.identify import APPLE, GOOGLE
from app.services.onboarding import candidate_from_desc, run_network_check

router = APIRouter(prefix="/api")


def record_android_info(db, row, device: dict) -> None:
    """Model / OS version learned while verifying a fresh pairing."""
    from app.providers.android import display_model
    fields = {}
    model = display_model({"manufacturer": device.get("manufacturer"), "model": device.get("model")})
    if model:
        fields["model"] = model
    if device.get("version"):
        fields["tvos_version"] = device["version"]
    if fields:
        db.update_device(row["id"], **fields)


@router.post("/discover")
async def discover(body: DiscoverRequest, request: Request):
    """Multicast discovery (synchronous form). Finds devices only; adds nothing to the fleet.
    The GUI normally uses the cancellable job form: POST /api/scan/auto."""
    try:
        found = await manager_of(request).discover(body.timeout)
    except Exception as exc:  # noqa: BLE001
        raise api_error_from(exc, "discover") from exc
    db = db_of(request)
    return {"devices": [annotate(db, candidate_from_desc(d, "mdns-multicast")) for d in found],
            "method": "mdns-multicast"}


@router.post("/discover/ip")
async def discover_ip(body: IpRequest, request: Request):
    """ADD BY IP: "CHECKING DEVICE..." -> "APPLE TV FOUND" / "GOOGLE TV FOUND" or a useful diagnostic result.

    0.10.1: this runs the SAME identification engine as the network scanner and TEST IP
    (`identify_device`): fast TCP candidate probe (ping is never required), AirPlay /info, pyatv's targeted scan
    and the Android TV Remote v2 identity handshake, each with a staged timeout and one bounded retry.
    When nothing is identified, `identification` says exactly why and the network diagnostics engine explains
    what to check."""
    manager, db = manager_of(request), db_of(request)
    try:
        ip = network.parse_single(body.ip)
    except network.TargetError as exc:
        raise ApiError(422, "BAD_REQUEST", str(exc).upper()) from exc
    engine = discovery_of(request).engine()
    try:
        rec = await engine.identify_device(ip)
    except Exception as exc:  # noqa: BLE001
        raise api_error_from(exc, "probe") from exc
    report = engine.report(rec)
    if rec.cand is not None and rec.final_classification in (APPLE, GOOGLE):
        cand = annotate(db, dict(rec.cand))
        cand["sources"] = ["manual"]
        # a device on a network we do not search yet: offer to search that network too
        return {"found": True, "devices": [cand], "method": cand.get("method"), "diagnostics": None,
                "network_offer": discovery_of(request).network_offer(ip), "identification": report}
    diag = await run_network_check(manager, ip, multicast=False)
    return {"found": False, "devices": [], "method": None, "diagnostics": diag, "identification": report}


@router.post("/pair/start")
async def pair_start(body: PairStartRequest, request: Request):
    if body.provider == ANDROID_TV:
        try:
            ip = network.parse_single(body.ip)
            res = await manager_of(request).android.start_pairing(ip)
        except network.TargetError as exc:
            raise ApiError(422, "BAD_REQUEST", str(exc).upper()) from exc
        except Exception as exc:  # noqa: BLE001
            raise api_error_from(exc, "pair") from exc
        return res
    try:
        ip = network.parse_single(body.ip)
        res = await manager_of(request).start_pairing(ip, body.protocol, body.port)
    except network.TargetError as exc:
        raise ApiError(422, "BAD_REQUEST", str(exc).upper()) from exc
    except Exception as exc:  # noqa: BLE001
        raise api_error_from(exc, "pair") from exc
    d = res["device"]
    return {
        "session_id": res["session_id"],
        "protocol": res["protocol"],
        "port": res["port"],
        "method": d.get("method"),
        "device_provides_pin": res["device_provides_pin"],
        "device": {"name": d["name"], "ip": d["address"], "identifier": d["identifier"]},
    }


async def _finish_android_pairing(request: Request, body: PairFinishRequest) -> dict:
    """Android pairing as ONE transaction:
       code accepted -> credential persisted AND loadable -> credential associated with the fleet device (or kept by
       address until it is added) -> managed connection built from the saved credential -> authenticated session
       verified -> only then PAIRED. Any failure is reported as such; success is never declared on the code alone."""
    manager, db = manager_of(request), db_of(request)
    provider = manager.android
    try:
        res = await provider.finish_pairing(body.session_id, body.pin)
    except Exception as exc:  # noqa: BLE001
        raise api_error_from(exc, "pair") from exc
    ip, ident, ref = res["ip"], res["identifier"], res["credential_ref"]
    row = None
    try:
        row = db.get_by_identifier(ident)
        if row is None:
            at_ip = db.get_by_ip(ip)
            if at_ip is not None and (at_ip.get("provider") or "") == ANDROID_TV:
                if android_provider.is_pending(at_ip["identifier"]):
                    # a device added before pairing carries a PENDING placeholder: settle the identity in place
                    row = db.update_device(at_ip["id"], identifier=ident)
                    db.fleet.audit("device_identity_settled", row, {"from": "PENDING", "kind": res.get("identity_kind")})
                else:
                    row = at_ip       # the record at this address keeps its identity; the credential is linked to it by reference
        if row is not None:
            link_credential(db, row["id"], ref)
            row = db.get_device(row["id"])
    except Exception:  # noqa: BLE001
        provider._phase.pop(ip, None)
        raise
    v = await provider.verify_pairing(ip, row["identifier"] if row else ident, ref,
                                      device_id=row["id"] if row else None, label=row["room_name"] if row else None, name=res.get("name"))
    st = provider.pairing_state(ip, row["identifier"] if row else ident, ref)
    if row is not None:
        if v["verified"]:
            db.update_device(row["id"], companion_paired=True, net_state="controllable", status="online", last_seen=now_iso())
            record_android_info(db, row, {"manufacturer": v["info"].get("manufacturer"), "model": v["info"].get("model"),
                                          "version": v["info"].get("sw_version")})
            db.fleet.audit("pairing_completed", row, {"provider": "ANDROID_TV", "verified": True, "identity_kind": res.get("identity_kind")})
        else:
            db.update_device(row["id"], companion_paired=False, net_state="identified")
            db.fleet.audit("pairing_not_verified", row, {"provider": "ANDROID_TV", "error": v.get("error_code")})
    if not v["verified"]:
        raise ApiError(502, "PAIRING_NOT_VERIFIED", "PAIRING CREDENTIAL SAVED BUT NOT VERIFIED - " + str(v["message"]),
                       extra={"state": st["state"], "credentials_saved": True, "verified": False, "error_code": v.get("error_code")})
    info = v["info"]
    return {"paired": True, "state": st["state"], "verified": True, "connected": bool(v["connected"]),
            "message": v["message"], "protocol": res["protocol"], "identifier": ident, "identity_kind": res.get("identity_kind"),
            "device": {"name": res.get("name"), "model": info.get("model"), "manufacturer": info.get("manufacturer"),
                       "version": info.get("sw_version")}}


@router.post("/pair/finish")
async def pair_finish(body: PairFinishRequest, request: Request):
    manager, db = manager_of(request), db_of(request)
    if body.session_id in manager.android.pairings:
        return await _finish_android_pairing(request, body)
    try:
        res = await manager.finish_pairing(body.session_id, body.pin)
    except Exception as exc:  # noqa: BLE001
        raise api_error_from(exc, "pair") from exc
    # reflect the new pairing (and the Companion port that worked) on the fleet record
    try:
        row = db.get_by_ip(res["ip"])
        if row is not None:
            if res.get("service_cache"):
                db.update_device(row["id"], services=res["service_cache"])
            desc = await manager.probe_ip(row["ip"])
            if desc:
                apply_conf(db, db.get_device(row["id"]), desc)
            db.fleet.audit("pairing_completed", row, {"provider": "APPLE_TV"})
    except Exception:  # noqa: BLE001 - pairing itself succeeded
        pass
    return {"paired": True, "protocol": res["protocol"]}


@router.post("/pair/cancel")
async def pair_cancel(body: PairCancelRequest, request: Request):
    manager = manager_of(request)
    if body.session_id in manager.android.pairings:
        await manager.android.cancel_pairing(body.session_id)
        return {"cancelled": True}
    await manager.cancel_pairing(body.session_id)
    return {"cancelled": True}
