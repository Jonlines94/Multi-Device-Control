"""Wiring: builds the engine around the real manager/database/vault. The only module that knows all the parts.

The device-facing executor goes through `manager.command` (the same path as every remote command), so nothing
application-specific is added to AppleTVDevice, AndroidTVDevice, the connection manager or discovery.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from app import config
from app.providers import base as pbase
from app.providers.base import APPLE_TV
from app.services.fleet import device_for_row
from app.services.vault import SecretVault

from . import catalogue as cat
from .assisted import AssistedProvisioner
from .base import AppInfo, ApplicationProvisioner
from .engine import ProvisioningEngine, clamp_concurrency
from .netflix import NetflixProvisioner
from .readiness_service import ReadinessService
from .recorder import FactsRecorder

log = logging.getLogger("atvfc.provisioning")

# The Application Accounts catalogue. Only Netflix has a provisioner; the others are listed honestly as not implemented.
CATALOGUE: List[Dict[str, Any]] = [
    {"id": "netflix", "name": "Netflix", "status": "RESEARCH", "implemented": True},
    {"id": "plex", "name": "Plex", "status": "NOT_IMPLEMENTED", "implemented": False},
    {"id": "disney", "name": "Disney+", "status": "NOT_IMPLEMENTED", "implemented": False},
    {"id": "prime", "name": "Prime Video", "status": "NOT_IMPLEMENTED", "implemented": False},
]


def build_vault() -> SecretVault:
    from app.services.secrets import get_store
    store = get_store(config.DATA_DIR / "secrets.dpapi.json", require_encrypted=True)
    return SecretVault(store)


class ManagerDriver:
    """Executor for the DeviceHandle: (device_id, command, params) -> {ok, code, message, data}."""

    def __init__(self, manager: Any, db: Any) -> None:
        self.manager, self.db = manager, db

    async def __call__(self, device_id: int, command: str, params: Dict[str, Any]) -> Dict[str, Any]:
        row = self.db.get_device(device_id)
        if row is None:
            return {"ok": False, "code": "NOT_FOUND", "message": "Device not found", "data": {}}
        r = await self.manager.command(device_for_row(self.manager, row), command, params)
        return {"ok": r.ok, "code": r.code, "message": r.message, "data": r.data or {}}


class ProvisioningService:
    def __init__(self, manager: Any, db: Any, vault: Optional[SecretVault] = None) -> None:
        self.manager, self.db = manager, db
        self.vault = vault if vault is not None else build_vault()
        self.provisioners: Dict[str, ApplicationProvisioner] = {"netflix": NetflixProvisioner()}
        for e in cat.CATALOGUE:            # every catalogued application gets the generic assisted flow; Netflix keeps its own class
            self.provisioners.setdefault(e["id"], AssistedProvisioner(e["id"], e["name"], e["apple_id"], e["android_id"]))
        self.driver = ManagerDriver(manager, db)
        self.recorder = FactsRecorder(db)
        self.engine = ProvisioningEngine(
            db=db, provisioners=self.provisioners, executor=self.driver, app_info=self.app_info,
            device_info=db.get_device, vault=self.vault,
            default_concurrency=clamp_concurrency(db.get_settings().get("provisioning_concurrency")),
            account_for=self.account_for, recorder=self.recorder, credential_gate=self.credential_gate)
        self.readiness = ReadinessService(db, live_state=self.engine.live_state)
        db.appaccounts.history_interrupt_running()      # a run that was RUNNING when the program stopped did not finish
        self.apply_settings()
        self.seed_evidence()

    # ---- which account a device SHOULD have, and whether the controller may type its credentials
    def account_for(self, device_id: int, app_id: str) -> Optional[Dict[str, Any]]:
        d = self.db.get_device(device_id)
        if d is None:
            return None
        exp = self.db.appaccounts.resolver(app_id).resolve(d, app_id)
        if not exp["account_id"]:
            return None
        a = self.db.appaccounts.get_account(exp["account_id"])
        if a is None:
            return None
        return {"id": a["id"], "name": a["display_name"], "secret_ref": a["secret_ref"], "auth_method": a["auth_method"],
                "credentials_configured": bool(a["secret_ref"]) and self.vault.available and self.vault.has_ref(a["secret_ref"]),
                "profile": exp["expected_profile"] or a["profile_name"]}

    def credential_gate(self, provider: str, account: Optional[Dict[str, Any]]):
        """(allowed, reason). Typing a credential into a television requires EVERY one of these."""
        from .capabilities import level_of
        if not account:
            return False, "no account is assigned to this device for this application"
        if not account.get("credentials_configured"):
            return False, "the assigned account has no readable credentials on this computer"
        if account.get("auth_method") != "TEXT_CREDENTIALS":
            return False, f"the account uses {account.get('auth_method', '').replace('_', ' ').lower()}, not typed credentials"
        if not self.vault.available:
            return False, "secure credential storage is not available"
        if self.db.get_settings().get("provisioning_credential_entry") != "true":
            return False, "credential entry is switched off (Applications > Settings)"
        feature = "text_set" if provider == APPLE_TV else "text_append"
        if level_of(self.db.list_evidence(), provider, feature) != "HARDWARE_TESTED":
            return False, ("text entry has not been confirmed on a real " + ("Apple TV" if provider == APPLE_TV else "Google TV") +
                           " yet (Diagnostics > Application provisioning > text test)")
        return True, ""

    # ---- application mapping: the Applications page (favourites) overrides the built-in defaults
    def app_info(self, app_id: str) -> AppInfo:
        prov = self.provisioners[app_id]
        apple, android = getattr(prov, "default_apple_id", None), getattr(prov, "default_android_id", None)
        for f in self.db.list_favourites():
            if f["apple_id"] == apple or (f["name"] or "").strip().lower() == prov.display_name.lower():
                apple = f["apple_id"] or apple
                android = f["android_id"] or android
                break
        return AppInfo(app_id, prov.display_name, apple, android)

    def apply_settings(self) -> None:
        """Nothing to apply: Google TV text input (the Remote v2 IME channel) is always requested (0.10.6)."""

    def seed_evidence(self) -> None:
        """One honest seed: the operator reported (bench tests, 0.5-0.7) that Netflix launched on a real Apple TV."""
        have = {(e["provider"], e["app_id"], e["feature"]) for e in self.db.list_evidence()}
        if (pbase.APPLE_TV, "*", "launch_app") not in have:
            self.db.set_evidence(pbase.APPLE_TV, "*", "launch_app", "HARDWARE_TESTED",
                                 "Operator reported Netflix launching on a real Apple TV during the earlier bench tests.",
                                 source="operator (earlier bench report)")

    def evidence_level(self, provider: str):
        from .capabilities import level_of
        rows = self.db.list_evidence()
        return lambda feature: level_of(rows, provider, feature)
