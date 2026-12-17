"""The generic, application-independent sign-in flow: launch, ask what the television shows, then (only when allowed)
type the assigned account's credentials through the shared keyboard service, one checkpoint at a time.

Nothing in here is specific to one streaming service. A provisioner that knows more (Netflix's login methods, its
verification screens) subclasses the strategy and overrides a hook; an application with no special knowledge uses
`AssistedProvisioner` as it is. The flow is STATE-AWARE rather than a blind key sequence:

    LAUNCHING_APP -> WAITING_FOR_APP -> DETECTING_AUTH_STATE -> [operator: what is on screen?]
        SIGN_IN -> LOGIN_REQUIRED -> [operator: username field ready?]
        -> WAITING_FOR_TEXT_FIELD -> ENTERING_USERNAME (typed only if the platform reports a focused text field,
           or the operator confirmed it where the platform cannot report focus)
        -> [operator: password field ready?] -> ENTERING_PASSWORD -> [operator: submit, then what is shown?]
        -> ALREADY_AUTHENTICATED -> VERIFYING -> SUCCESS (verified_by operator: the controller cannot read the screen)

Credentials are typed ONLY when RunContext.credentials_allowed() says so (assigned account with stored credentials,
secure storage, the operator's switch ON, text entry confirmed on real hardware for this platform). Otherwise the
operator is told why and the device is left alone. No OCR, no private service APIs, no MFA bypass.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, Optional

from app.providers.base import ANDROID_TV, APPLE_TV

from .base import ApplicationProvisioner, CredentialBlocked, NoTextField, Outcome, PlatformStrategy, RunContext
from .model import AuthMethod, EvidenceLevel as L, MethodReport, MethodState, ProvState

CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9\- ]{2,15}$")
FIELD_OPTIONS_USER = ["USERNAME_FIELD_READY", "ACTIVATION_CODE", "ERROR", "OTHER"]
FIELD_OPTIONS_PASSWORD = ["PASSWORD_FIELD_READY", "ERROR", "OTHER"]


def clean_code(code: Any) -> str:
    c = str(code or "").strip()
    if not CODE_RE.match(c):
        raise ValueError("The code must be 3-16 letters, digits or hyphens")
    return c.upper()


class AssistedStrategy(PlatformStrategy):
    provider = ""

    async def run(self, ctx: RunContext) -> Outcome:
        name = ctx.app.name
        target = ctx.app.target_for(self.provider)
        if not target:
            return Outcome.failed("NO_APP_MAPPING", f"{name} has no application mapping for this platform (Applications -> Advanced)")
        await ctx.go(ProvState.LAUNCHING_APP, "Sending the launch command")
        await ctx.handle.launch_app(target)
        await ctx.go(ProvState.WAITING_FOR_APP, "Launch command accepted by the device (not confirmed on screen)")
        note = await self._foreground(ctx, target)
        await ctx.go(ProvState.DETECTING_AUTH_STATE, f"{name}'s sign-in state cannot be read from the device")
        ctx.observe("auth_state", "NOT_OBSERVABLE")
        return Outcome.action(f"{name} was launched on this television. Look at it and choose what is displayed.",
                              message=note or "Waiting for the operator to confirm what is shown")

    async def _foreground(self, ctx: RunContext, target: str) -> str:
        """Platform hook: confirm the application is in front where the platform can say so. Returns a note."""
        return ""

    def _sign_in_prompt(self, ctx: RunContext) -> Outcome:
        name = ctx.app.name
        ok, why = ctx.credentials_allowed()
        acct = ctx.account
        if acct and acct.get("credentials_configured") and ok:
            return Outcome.action(f"{name} needs to be signed in as {acct['name']}. Move to the e-mail / username field so the keyboard is active, "
                                  "then choose USERNAME FIELD READY. Or choose ACTIVATION CODE if the television shows a code.",
                                  kind="FIELD", options=FIELD_OPTIONS_USER, status="LOGIN_REQUIRED")
        reason = why if acct else "No account is assigned to this device for this application"
        if acct and not acct.get("credentials_configured"):
            reason = f"The account {acct['name']} has no credentials stored"
        return Outcome.action(f"{name} needs to be signed in. The controller will not type credentials here: {reason}. "
                              "Sign in with the remote, or if the television shows an activation code choose Activation code, then confirm what is displayed.",
                              status="LOGIN_REQUIRED")

    async def resume(self, ctx: RunContext, answer: str, data: Dict[str, Any]) -> Outcome:
        answer = (answer or "").upper()
        name = ctx.app.name
        ctx.observe("screen", answer, "operator")
        if answer == "HOME":
            await ctx.go(ProvState.ALREADY_AUTHENTICATED, f"Operator confirmed the {name} home screen")
            await ctx.go(ProvState.VERIFYING, "Confirmed by the operator looking at the screen")
            sent = ctx.run.credentials_sent
            return Outcome.success(f"Operator confirmed {name} is signed in and usable" + ("" if sent else " (which account was not verified)"),
                                   verified_by="operator")
        if answer == "PROFILE_PICKER":
            await ctx.go(ProvState.WAITING_FOR_PROFILE, "Profile picker is showing")
            return Outcome.action("The profile picker is showing. Profile selection is not automated: choose the profile with the remote, then confirm what is displayed.",
                                  status="PROFILE_REQUIRED")
        if answer == "SIGN_IN":
            await ctx.go(ProvState.LOGIN_REQUIRED, f"{name} is showing a sign-in screen")
            return self._sign_in_prompt(ctx)
        if answer == "USERNAME_FIELD_READY":
            return await self._type(ctx, "username")
        if answer == "PASSWORD_FIELD_READY":
            return await self._type(ctx, "password")
        if answer == "ACTIVATION_CODE":
            await ctx.go(ProvState.WAITING_FOR_DEVICE_CODE, "The television shows an activation code")
            return Outcome.action("Type the activation code shown on this television. The controller cannot read it from the device.",
                                  kind="ACTIVATION_CODE", status="LOGIN_REQUIRED")
        if answer == "CODE":
            code = clean_code((data or {}).get("code"))
            mins = (data or {}).get("expires_minutes")
            mins = int(mins) if str(mins or "").isdigit() and 1 <= int(mins) <= 240 else None
            ctx.record_code(user_code=code, retrieval_method="MANUAL_ENTRY", expires_minutes=mins)
            ctx.observe("activation_code", "RECORDED_MANUALLY", "operator")
            await ctx.go(ProvState.DEVICE_CODE_AVAILABLE, "Code entered by the operator")
            await ctx.go(ProvState.WAITING_FOR_AUTHORIZATION, "Authorization is not automated")
            return Outcome.action("Code recorded for this device. Authorising it happens on the account side, outside the controller. When done, choose what the television now shows.",
                                  status="LOGIN_REQUIRED")
        if answer == "ERROR":
            return Outcome.failed("OPERATOR_REPORTED_ERROR", "The operator reported an error on screen")
        return Outcome.action("Choose what is displayed once it is one of the known screens, or cancel this device.",
                              message="Operator reported another screen")

    async def _type(self, ctx: RunContext, which: str) -> Outcome:
        """One typed field, then back to the operator. The device is never typed at unless every gate is open."""
        if which == "username":
            await ctx.go(ProvState.WAITING_FOR_TEXT_FIELD, "Waiting for a text field")
            await ctx.go(ProvState.ENTERING_USERNAME, "Typing the username")
        else:
            await ctx.go(ProvState.ENTERING_PASSWORD, "Typing the password")
        try:
            n = await ctx.type_credential(which)
        except CredentialBlocked as exc:
            return Outcome.action(f"Credentials were NOT typed: {exc}. Sign in with the remote, then choose what is displayed.", status="LOGIN_REQUIRED")
        except NoTextField as exc:
            return Outcome.action(f"{exc}. Move to the field so the keyboard is open, then choose again.", kind="FIELD",
                                  options=FIELD_OPTIONS_USER if which == "username" else FIELD_OPTIONS_PASSWORD, status="LOGIN_REQUIRED")
        if which == "username":
            return Outcome.action(f"Username sent - {n} characters. Move to the password field, then choose PASSWORD FIELD READY.",
                                  kind="FIELD", options=FIELD_OPTIONS_PASSWORD, status="LOGIN_REQUIRED")
        return Outcome.action(f"Password sent - {n} characters. Select Sign In on the television, then choose what is displayed.",
                              status="LOGIN_REQUIRED")


class AssistedProvisioner(ApplicationProvisioner):
    """An application with no application-specific knowledge: launch, operator-confirmed state, gated credential entry."""
    status = "GENERIC"
    notes = ("Generic assisted sign-in. The controller launches the application and asks the operator what is displayed. "
             "Nothing application-specific has been researched or tested.")

    def __init__(self, app_id: str, display_name: str, apple_id: Optional[str], android_id: Optional[str]) -> None:
        self.app_id, self.display_name = app_id, display_name
        self.default_apple_id, self.default_android_id = apple_id, android_id

    def strategy_for(self, provider: str) -> Optional[PlatformStrategy]:
        cls = {APPLE_TV: _Apple, ANDROID_TV: _Android}.get(provider)
        return cls() if cls else None

    def methods(self, provider: str, evidence_level: Callable[[str], str]) -> Dict[AuthMethod, MethodReport]:
        text = L(evidence_level("text_set" if provider == APPLE_TV else "text_append"))
        return {AuthMethod.TEXT_CREDENTIALS: MethodReport(MethodState.UNKNOWN, text, f"Text entry API: {text.value}. This application's login fields have not been tested."),
                AuthMethod.DEVICE_CODE: MethodReport(MethodState.UNKNOWN, L.UNKNOWN, "Not researched for this application."),
                AuthMethod.ACCOUNT_LINK: MethodReport(MethodState.UNKNOWN, L.UNKNOWN, "Not researched for this application."),
                AuthMethod.MANUAL_ASSISTED: MethodReport(MethodState.AVAILABLE, L.SIMULATED, "The controller launches the application and the operator confirms the screen.")}


class _Apple(AssistedStrategy):
    provider = APPLE_TV

    async def _foreground(self, ctx: RunContext, target: str) -> str:
        cur = await ctx.handle.current_app()
        if not cur.available:
            ctx.observe("foreground_app", "NOT_OBSERVABLE")
            return "tvOS does not report the foreground application: the operator must confirm"
        return ""


class _Android(AssistedStrategy):
    provider = ANDROID_TV

    async def _foreground(self, ctx: RunContext, target: str) -> str:
        cur = await ctx.handle.current_app()
        if not cur.available:
            ctx.observe("foreground_app", "NOT_OBSERVABLE")
            return "Google TV did not report a foreground application: the operator must confirm"
        if cur.value and cur.value == target:
            ctx.observe("foreground_app", "MATCH")
            return "The TV reports the application as the foreground application"
        ctx.observe("foreground_app", "NO_MATCH" if cur.value else "NOT_REPORTED")
        return "The TV did not report the application as the foreground application: confirm on screen"
