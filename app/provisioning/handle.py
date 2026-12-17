"""The device-facing primitives a provisioner may use. Every one goes through the public command path
(`manager.command` -> dispatcher -> the device's own `execute`), so nothing application-specific is added to
AppleTVDevice, AndroidTVDevice, the connection manager or discovery.

State-aware where state can be observed; where it cannot, the primitive raises ObservationUnavailable and the
strategy must park the run as REQUIRES_USER_ACTION. There are deliberately no 'sleep 2, right, right, down'
helpers: `wait()` exists for pacing only and a strategy must never use it to stand in for observed state.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, Optional

Executor = Callable[[int, str, Dict[str, Any]], Awaitable[Dict[str, Any]]]


class ObservationUnavailable(Exception):
    """This platform cannot report that state. Not a failure: the strategy asks the operator instead."""


class PrimitiveFailed(Exception):
    """A command was rejected. `code` is the product's error code; the message is already redacted/safe."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


@dataclass
class Observed:
    value: Optional[str]
    available: bool
    note: str = ""


class DeviceHandle:
    """Primitives: send_key, wait, wait_for_focus, set_text, append_text, clear_text, get_text, get_text_focus,
    launch_app, current_app. `execute(device_id, command, params)` returns a dict with ok, code, message, data."""

    def __init__(self, device_id: int, provider: str, execute: Executor, *, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        self.device_id, self.provider = device_id, provider
        self._execute, self._sleep = execute, sleep
        self.latencies: list = []            # [(command, ms)] for the diagnostic report

    async def _do(self, command: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        t0 = time.monotonic()
        r = await self._execute(self.device_id, command, params or {})
        self.latencies.append((command, int((time.monotonic() - t0) * 1000)))
        return r

    async def _ok(self, command: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        r = await self._do(command, params)
        if not r.get("ok"):
            if r.get("code") in ("UNSUPPORTED", "LAUNCH_UNSUPPORTED", "KEYBOARD_UNSUPPORTED", "APPS_UNSUPPORTED"):
                raise ObservationUnavailable(r.get("message") or "not supported")
            raise PrimitiveFailed(r.get("code") or "UNKNOWN", r.get("message") or "failed")
        return r

    # ---- actions ----
    async def send_key(self, key: str) -> None:
        await self._ok(key)

    async def wait(self, seconds: float) -> None:
        await self._sleep(max(0.0, min(float(seconds), 30.0)))

    async def launch_app(self, app_id: str) -> Dict[str, Any]:
        return await self._ok("launch_app", {"bundle_id": app_id})

    async def set_text(self, text: str) -> None:
        await self._ok("text_set", {"text": text})

    async def append_text(self, text: str) -> None:
        await self._ok("text_append", {"text": text})

    async def clear_text(self) -> None:
        await self._ok("text_clear")

    # ---- observations (may be unavailable) ----
    async def get_text_focus(self) -> Observed:
        try:
            r = await self._ok("focus_state")
        except ObservationUnavailable as exc:
            return Observed(None, False, str(exc))
        raw = str((r.get("data") or {}).get("focus") or "UNKNOWN").upper()
        norm = {"FOCUSED": "FOCUSED", "UNFOCUSED": "UNFOCUSED"}.get(raw, "UNKNOWN")
        return Observed(norm, norm != "UNKNOWN", "" if norm != "UNKNOWN" else "the device did not report a focus state")

    async def get_text(self) -> Observed:
        try:
            r = await self._ok("text_get")
        except ObservationUnavailable as exc:
            return Observed(None, False, str(exc))
        return Observed((r.get("data") or {}).get("text"), True)

    async def current_app(self) -> Observed:
        try:
            r = await self._ok("current_app")
        except ObservationUnavailable as exc:
            return Observed(None, False, str(exc))
        app = (r.get("data") or {}).get("app")
        if isinstance(app, dict):
            app = app.get("app_id") or app.get("bundle_id") or app.get("name")
        return Observed(app or None, True, "" if app else "the device has not reported a current application")

    async def wait_for_focus(self, timeout: float = 10.0, poll: float = 0.5) -> str:
        """Wait until a text field has focus. Raises ObservationUnavailable when the platform cannot say
        (never guesses), TimeoutError when it can say and the answer stayed 'unfocused'."""
        deadline = time.monotonic() + timeout
        while True:
            o = await self.get_text_focus()
            if not o.available:
                raise ObservationUnavailable(o.note or "text focus cannot be observed on this device")
            if o.value == "FOCUSED":
                return o.value
            if time.monotonic() >= deadline:
                raise TimeoutError("no text field gained focus")
            await self._sleep(poll)
