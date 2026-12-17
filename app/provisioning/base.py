"""Provisioner and strategy interfaces. Device providers expose capabilities; provisioners orchestrate them."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from .handle import DeviceHandle, ObservationUnavailable
from .model import AuthMethod, Checkpoint, MethodReport, MethodState, ProvState
from .statemachine import DeviceRun


class RunCancelled(Exception):
    pass


@dataclass
class AppInfo:
    app_id: str            # logical id, e.g. "netflix"
    name: str
    apple_id: Optional[str] = None
    android_id: Optional[str] = None

    def target_for(self, provider: str) -> Optional[str]:
        return self.android_id if provider == "ANDROID_TV" else self.apple_id


@dataclass
class Outcome:
    kind: str                                  # success | requires_action | failed
    code: str = ""
    message: str = ""
    checkpoint: Optional[Checkpoint] = None
    verified_by: Optional[str] = None          # operator | automatic (only with kind == success)
    status: Optional[str] = None               # RunStatus word to remember when parked (LOGIN_REQUIRED, PROFILE_REQUIRED ...)

    @staticmethod
    def success(message: str = "", verified_by: str = "automatic") -> "Outcome":
        return Outcome("success", "", message, None, verified_by)

    @staticmethod
    def action(prompt: str, *, kind: str = "SCREEN", options: Optional[List[str]] = None, message: str = "",
               status: Optional[str] = None) -> "Outcome":
        from .model import SCREEN_CHOICES
        return Outcome("requires_action", "REQUIRES_USER_ACTION", message or prompt,
                       Checkpoint(kind, prompt, options if options is not None else (SCREEN_CHOICES if kind == "SCREEN" else [])),
                       None, status)

    @staticmethod
    def failed(code: str, message: str) -> "Outcome":
        return Outcome("failed", code, message)


class CredentialBlocked(Exception):
    """Credential entry is not allowed for this run. The message is safe to show and says why."""


class NoTextField(Exception):
    """The platform reports that no text field has keyboard focus."""


class RunContext:
    """What a strategy sees for one device. It cannot see other devices, the engine, or the database."""

    def __init__(self, run: DeviceRun, app: AppInfo, handle: DeviceHandle, *, credentials_configured: bool,
                 gate: Callable[[], Awaitable[None]], observe: Callable[..., None],
                 record_code: Callable[..., None], reveal: Optional[Callable[[], Any]] = None,
                 account: Optional[Dict[str, Any]] = None,
                 credential_gate: Optional[Callable[[], Tuple[bool, str]]] = None) -> None:
        self.run, self.app, self.handle = run, app, handle
        self.account = account
        self._credential_gate = credential_gate
        self.credentials_configured = credentials_configured
        self._gate, self._observe, self._record_code, self._reveal = gate, observe, record_code, reveal

    async def go(self, state: ProvState, detail: str = "") -> None:
        """Enter a state. Waits here while the operation is paused; raises RunCancelled when cancelled."""
        await self._gate()
        self.run.transition(state, detail)

    async def gate(self) -> None:
        await self._gate()

    def observe(self, kind: str, value: str, source: str = "automatic") -> None:
        """Record a NON-SENSITIVE workflow observation (e.g. SIGN_IN). Never pass credentials or codes."""
        self._observe(kind, value, source)

    def record_code(self, **kw: Any) -> None:
        self._record_code(**kw)

    def credentials_allowed(self) -> Tuple[bool, str]:
        """(allowed, reason). Credential entry needs: an assigned account that has credentials, secure storage, the
        operator's switch, and text entry CONFIRMED ON REAL HARDWARE for this platform. Anything less and it is refused
        with the reason, so the operator is told what is missing rather than the device being typed at."""
        if self._credential_gate is None:
            return False, "Credential entry is not enabled in this installation"
        return self._credential_gate()

    async def type_credential(self, which: str) -> int:
        """Type the account's username or password into the focused field through the SAME keyboard service as the
        normal keyboard (DeviceHandle -> manager.command text_set / text_append). Returns the number of characters sent.
        The value exists in memory only inside `reveal()` and is never logged: the record says how many characters."""
        if which not in ("username", "password"):
            raise ValueError(which)
        ok, why = self.credentials_allowed()
        if not ok:
            raise CredentialBlocked(why)
        try:
            await self.handle.wait_for_focus(timeout=8.0)
        except ObservationUnavailable:
            pass                                    # this platform cannot say: the operator confirmed the field in the checkpoint
        except TimeoutError:
            raise NoTextField("No text field has keyboard focus on this television") from None
        sent = 0
        with self.reveal() as cred:
            value = cred.username if which == "username" else cred.password
            sent = len(value)
            if self.run.provider == "APPLE_TV":
                await self.handle.set_text(value)
            else:
                await self.handle.append_text(value)
            value = ""
        self.run.credentials_sent = True
        label = which.upper()
        self.observe("credential_sent", f"{label}_SENT_{sent}_CHARS")
        self.run.detail = f"{label} SENT - {sent} CHARACTERS"
        return sent

    def reveal(self):
        """Context manager yielding the account credentials; ONLY for a strategy that is allowed to type them.
        Phase 1 strategies never call this."""
        if self._reveal is None:
            raise PermissionError("credentials are not available to this run")
        return self._reveal()


class PlatformStrategy:
    provider: str = ""

    async def run(self, ctx: RunContext) -> Outcome:               # pragma: no cover - interface
        raise NotImplementedError

    async def resume(self, ctx: RunContext, answer: str, data: Dict[str, Any]) -> Outcome:   # pragma: no cover
        raise NotImplementedError


class ApplicationProvisioner:
    app_id: str = ""
    display_name: str = ""
    status: str = "RESEARCH"                   # RESEARCH | EXPERIMENTAL | SUPPORTED
    notes: str = ""

    def strategy_for(self, provider: str) -> Optional[PlatformStrategy]:
        return None

    def methods(self, provider: str, evidence_level: Callable[[str], str]) -> Dict[AuthMethod, MethodReport]:
        return {AuthMethod.UNSUPPORTED: MethodReport(MethodState.AVAILABLE, note="no provisioning strategy exists for this application")}
