"""NetflixProvisioner: RESEARCH / EXPERIMENTAL (not tested on a real Apple TV or Google TV).

Netflix uses the generic assisted flow in `assisted.py`; Netflix-specific knowledge belongs in this module and nowhere else.
What it does today:
  * launches Netflix through the normal launch capability,
  * cannot observe what Netflix shows, so it ASKS THE OPERATOR (a checkpoint) instead of guessing,
  * records the operator's answer and any activation code the operator types, associated with that device,
  * types the assigned account's credentials ONLY when `RunContext.credentials_allowed()` is true: stored credentials,
    secure storage, the operator's switch ON and text entry confirmed on real hardware for that platform. Until then it
    tells the operator why and leaves the television alone,
  * does not log in to Netflix web pages, call private Netflix APIs, intercept traffic, read the screen or use ADB.

Apple TV and Google TV are separate strategy classes because they diverge (Google TV can report the foreground app when
its IME setting is on; Apple TV cannot).
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, Optional

from app import config
from app.providers.base import ANDROID_TV, APPLE_TV

from .assisted import AssistedStrategy, clean_code, CODE_RE  # noqa: F401
from .base import AppInfo, ApplicationProvisioner, Outcome, PlatformStrategy, RunContext
from .handle import ObservationUnavailable
from .model import AuthMethod, MethodReport, MethodState, ProvState, EvidenceLevel as L

CREDENTIAL_ENTRY_ENABLED = True           # the CAPABILITY exists (0.13.0); typing is gated per run by RunContext.credentials_allowed()


class _NetflixStrategy(AssistedStrategy):
    """Netflix-specific knowledge belongs here (login methods, screens). Today there is none beyond the generic flow."""


class NetflixAppleStrategy(_NetflixStrategy):
    provider = APPLE_TV

    async def _foreground(self, ctx: RunContext, target: str) -> str:
        cur = await ctx.handle.current_app()
        if not cur.available:
            ctx.observe("foreground_app", "NOT_OBSERVABLE")
            return "tvOS does not report the foreground application: the operator must confirm"
        return ""


class NetflixAndroidStrategy(_NetflixStrategy):
    provider = ANDROID_TV

    async def _foreground(self, ctx: RunContext, target: str) -> str:
        cur = await ctx.handle.current_app()
        if not cur.available:
            ctx.observe("foreground_app", "NOT_OBSERVABLE")
            return "Google TV did not report a foreground application: the operator must confirm"
        if cur.value and cur.value == target:
            ctx.observe("foreground_app", "MATCH")
            return "The TV reports Netflix as the foreground application"
        ctx.observe("foreground_app", "NO_MATCH" if cur.value else "NOT_REPORTED")
        return "The TV did not report Netflix as the foreground application: confirm on screen"


class NetflixProvisioner(ApplicationProvisioner):
    app_id = "netflix"
    display_name = "Netflix"
    status = "RESEARCH"
    notes = ("Research / experimental. Launches Netflix and asks the operator what is displayed. "
             "No e-mail or password is ever sent to a device in this build.")
    default_apple_id = config.NETFLIX_BUNDLE_ID
    default_android_id = config.NETFLIX_ANDROID_PACKAGE

    def strategy_for(self, provider: str) -> Optional[PlatformStrategy]:
        return {APPLE_TV: NetflixAppleStrategy, ANDROID_TV: NetflixAndroidStrategy}.get(provider, lambda: None)()

    def methods(self, provider: str, evidence_level: Callable[[str], str]) -> Dict[AuthMethod, MethodReport]:
        text_feature = "text_set" if provider == APPLE_TV else "text_append"
        text_level = L(evidence_level(text_feature))
        return {
            AuthMethod.DEVICE_CODE: MethodReport(
                MethodState.UNKNOWN, L.UNKNOWN,
                "Whether this Netflix app offers an activation-code sign-in on this platform has not been mapped. "
                "The code cannot be read from the device (UNSUPPORTED); the operator can enter it manually."),
            AuthMethod.TEXT_CREDENTIALS: MethodReport(
                MethodState.UNKNOWN, text_level,
                f"Text entry API: {text_level.value}. Netflix's own login fields have not been tested, and credential entry is disabled in this build."),
            AuthMethod.ACCOUNT_LINK: MethodReport(MethodState.UNKNOWN, L.UNKNOWN, "No supported account-linking flow has been selected."),
            AuthMethod.MANUAL_ASSISTED: MethodReport(
                MethodState.AVAILABLE, L.SIMULATED,
                "The controller launches the app and the operator confirms the screen and types any activation code."),
        }
