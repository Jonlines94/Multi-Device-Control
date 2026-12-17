"""Application readiness: what we EXPECT versus what we have VERIFIED, for every device and application.

`compute()` is a pure function over the facts the controller holds, so the rules are testable and no screen, network or
device access hides in it. Rules, in order (the first match wins):

  UNSUPPORTED            the application has no identity on this platform
  PROVISIONING/VERIFYING an operation is working on it right now
  ACTIVATION/MFA/USER    an operation is parked waiting for a person (or that was the last observed condition)
  NOT_INSTALLED          the device reported the application is not installed (never shown as SIGN_IN_REQUIRED)
  ERROR                  the last provisioning attempt failed and nothing succeeded after it
  SIGN_IN_REQUIRED       the last observation was "signed out", or the assigned account changed after provisioning
  READY_VERIFIED         an operator or automatic check saw the application signed in and usable (see `verified_by`)
  READY_EXPECTED         provisioning completed but nobody has verified the result
  INSTALLED / UNKNOWN    installed (or not known), nothing else established

A launch that succeeded is NOT evidence of anything here: launching never changes the readiness state.
There is no automatic verification on either platform today (the controller cannot read what an application shows),
so READY_VERIFIED is currently always `verified_by: operator`, and it goes stale (shown as needs verification).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

STATES = ("UNKNOWN", "NOT_INSTALLED", "INSTALLED", "SIGN_IN_REQUIRED", "ACTIVATION_REQUIRED", "MFA_REQUIRED",
          "USER_ACTION_REQUIRED", "PROVISIONING", "VERIFYING", "READY_EXPECTED", "READY_VERIFIED", "ERROR", "UNSUPPORTED")
ATTENTION = frozenset({"SIGN_IN_REQUIRED", "ACTIVATION_REQUIRED", "MFA_REQUIRED", "USER_ACTION_REQUIRED", "ERROR"})
TARGETABLE = frozenset({"INSTALLED", "UNKNOWN", "SIGN_IN_REQUIRED", "ACTIVATION_REQUIRED", "MFA_REQUIRED", "USER_ACTION_REQUIRED", "ERROR"})
GLYPH = {"READY_VERIFIED": "verified", "READY_EXPECTED": "expected", "NOT_INSTALLED": "none", "UNKNOWN": "unknown",
         "INSTALLED": "unknown", "UNSUPPORTED": "none"}
STALE_DAYS = 7


def _parse(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        d = datetime.fromisoformat(ts)
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def compute(*, supported: bool, expected: Optional[Dict[str, Any]], conflict: Optional[Dict[str, Any]] = None,
            facts: Optional[Dict[str, Any]] = None, run: Optional[str] = None, now: Optional[datetime] = None,
            stale_days: int = STALE_DAYS) -> Dict[str, Any]:
    """`run` is the live operation state for this device+application: None, "PROVISIONING", "VERIFYING" or "PARKED"."""
    f = facts or {}
    now = now or datetime.now(timezone.utc)
    reason, state = "", "UNKNOWN"
    auth = f.get("auth_state") or "UNKNOWN"
    exp_id = (expected or {}).get("account_id")
    prov_id = f.get("provisioned_account_id")
    provisioned = bool(f.get("last_provisioned_at"))
    verified_at = _parse(f.get("last_verified_at"))
    if not supported:
        state, reason = "UNSUPPORTED", "This application is not available on this platform"
    elif run in ("PROVISIONING", "VERIFYING"):
        state = run
    elif run == "PARKED":
        state = {"ACTIVATION_REQUIRED": "ACTIVATION_REQUIRED", "MFA_REQUIRED": "MFA_REQUIRED"}.get(auth, "USER_ACTION_REQUIRED")
        reason = "Waiting for a person"
    elif f.get("installed") is False:
        state, reason = "NOT_INSTALLED", "The device reports the application is not installed"
    elif f.get("last_error"):
        state, reason = "ERROR", "The last attempt failed"
    elif auth in ("ACTIVATION_REQUIRED", "MFA_REQUIRED", "USER_ACTION"):
        state = {"ACTIVATION_REQUIRED": "ACTIVATION_REQUIRED", "MFA_REQUIRED": "MFA_REQUIRED"}.get(auth, "USER_ACTION_REQUIRED")
        reason = "Observed " + auth.replace("_", " ").lower()
    elif auth == "SIGNED_OUT":
        state, reason = "SIGN_IN_REQUIRED", "The application was seen signed out"
    elif exp_id and prov_id and prov_id != exp_id:
        state, reason = "SIGN_IN_REQUIRED", "The assigned account changed after this device was provisioned"
    elif auth == "SIGNED_IN" and verified_at:
        state = "READY_VERIFIED"
    elif provisioned:
        state, reason = "READY_EXPECTED", "Provisioned, not yet verified"
    elif f.get("installed"):
        state = "INSTALLED"
    stale = False
    if state == "READY_VERIFIED" and verified_at and now - verified_at > timedelta(days=stale_days):
        stale, reason = True, f"Last verified more than {stale_days} days ago"
    wants = bool(exp_id)
    attention = state in ATTENTION or bool(conflict) or (wants and state == "NOT_INSTALLED")
    if conflict:
        reason = "Two groups give this device different accounts: assign one on the device"
    needs_verification = state == "READY_EXPECTED" or stale
    return {"state": state, "reason": reason, "attention": attention, "stale": stale, "needs_verification": needs_verification,
            "glyph": ("expected" if stale else GLYPH.get(state, "attention" if state in ATTENTION else "busy")),
            "verified_by": f.get("verified_by") if state == "READY_VERIFIED" else None,
            "provisionable": bool(wants and not conflict and state in TARGETABLE)}
