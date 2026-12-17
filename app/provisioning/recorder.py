"""Turns engine events into stored FACTS (device_application_state) and HISTORY (provisioning_history).

Rules that keep READY honest:
  * launching never changes readiness,
  * a run that ends in SUCCESS records the sign-in as verified BY WHOEVER CONFIRMED IT (operator today),
  * the `provisioned_account_*` facts are written only when OUR code typed that account's credentials,
  * a parked run records what the operator OBSERVED (signed out, activation required, profile required), nothing else,
  * nothing here ever receives or stores a credential, a code value or a token.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from app.services.redaction import redact

log = logging.getLogger("atvfc.provisioning")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class FactsRecorder:
    def __init__(self, db: Any) -> None:
        self.db = db
        self.store = db.appaccounts

    def _safe(self, fn, *a, **k):
        try:
            return fn(*a, **k)
        except Exception:  # noqa: BLE001  bookkeeping never breaks a run
            log.exception("could not record provisioning facts")
            return None

    def begin(self, run, account: Optional[Dict[str, Any]], op_id: int) -> None:
        run.history_id = self._safe(self.store.history_start, run.device_id, run.name, run.app_id, (account or {}).get("id"),
                                    (account or {}).get("name", ""), str(op_id), "ASSISTED")
        self._safe(self.store.upsert_state, run.device_id, run.app_id, last_error=None)

    def parked(self, run, outcome) -> None:
        kind = outcome.checkpoint.kind if outcome.checkpoint else ""
        if kind == "ACTIVATION_CODE" or run.state.value in ("WAITING_FOR_DEVICE_CODE", "DEVICE_CODE_AVAILABLE", "WAITING_FOR_AUTHORIZATION"):
            self._safe(self.store.upsert_state, run.device_id, run.app_id, auth_state="ACTIVATION_REQUIRED", auth_observed_at=_now(), auth_observed_by="operator")
        elif outcome.status == "LOGIN_REQUIRED":
            self._safe(self.store.upsert_state, run.device_id, run.app_id, auth_state="SIGNED_OUT", auth_observed_at=_now(), auth_observed_by="operator")
        elif outcome.status == "PROFILE_REQUIRED":
            self._safe(self.store.upsert_state, run.device_id, run.app_id, auth_state="USER_ACTION", auth_observed_at=_now(), auth_observed_by="operator")
        if run.history_id:
            self._safe(self.store.history_finish_open, run.history_id, "NEEDS_ACTION", redact(outcome.message)[:200])

    def code_recorded(self, run, expires_minutes: Optional[int]) -> None:
        exp = (datetime.now(timezone.utc) + timedelta(minutes=int(expires_minutes))).isoformat(timespec="seconds") if expires_minutes else None
        self._safe(self.store.upsert_state, run.device_id, run.app_id, auth_state="ACTIVATION_REQUIRED", auth_observed_at=_now(),
                   auth_observed_by="operator", activation_expires_at=exp)

    def success(self, run) -> None:
        by = run.verified_by or "operator"
        fields: Dict[str, Any] = {"auth_state": "SIGNED_IN", "auth_observed_at": _now(), "auth_observed_by": by, "last_verified_at": _now(),
                                  "verified_by": by, "last_error": None, "installed": True, "installed_checked_at": _now(),
                                  "activation_expires_at": None}
        if run.credentials_sent and run.account:
            fields.update(provisioned_account_id=run.account["id"], provisioned_account_name=run.account["name"], last_provisioned_at=_now())
        self._safe(self.store.upsert_state, run.device_id, run.app_id, **fields)
        if run.history_id:
            self._safe(self.store.history_finish, run.history_id, "SUCCESS", verified_by=by,
                       detail="Credentials typed by the controller" if run.credentials_sent else "Sign-in confirmed on screen; no credentials were typed")

    def failed(self, run, code: str, message: str) -> None:
        self._safe(self.store.upsert_state, run.device_id, run.app_id, last_error=code or "FAILED")
        if run.history_id:
            self._safe(self.store.history_finish, run.history_id, "FAILED", error_code=code, detail=message)

    def cancelled(self, run) -> None:
        if run.history_id:
            self._safe(self.store.history_finish, run.history_id, "CANCELLED", detail="Cancelled by the operator")
