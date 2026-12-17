"""CommandDispatcher: run one command on many Apple TVs concurrently.

Every device gets its own CommandResult. A failure (timeout, offline, crash)
on one device never stops the commands sent to the others.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence

from app.providers.base import KEY_ALIASES
from app.services.errors import (
    CommandResult,
    InvalidRequestError,
    technical,
    translate_error,
)
from app.services.events import console

if TYPE_CHECKING:  # pragma: no cover
    from app.providers.base import BaseStreamingDevice

log = logging.getLogger("atvfc.dispatcher")

# Every accepted key spelling -> canonical generic key (UP, BACK, HOME ...). Providers map these to
# their own protocol; the dispatcher knows nothing about Apple or Android.
REMOTE_KEYS = KEY_ALIASES

# Commands whose "success" only means "accepted by pyatv"
VERIFY_COMMANDS = {"launch_app", "text_set", "text_append", "text_clear", "text_backspace"}

MAX_TEXT_LEN = 500
MAX_BUNDLE_LEN = 300


def _clean_bundle(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InvalidRequestError("bundle_id is required")
    value = value.strip()
    if len(value) > MAX_BUNDLE_LEN or any(ord(c) < 32 for c in value):
        raise InvalidRequestError("bundle_id is not valid")
    return value


def _clean_text(value: Any) -> str:
    if not isinstance(value, str):
        raise InvalidRequestError("text is required")
    if len(value) > MAX_TEXT_LEN:
        raise InvalidRequestError(f"text is longer than {MAX_TEXT_LEN} characters")
    return value


class CommandDispatcher:
    def __init__(self, manager: Any, max_concurrency: int = 24, timeout: float = 25.0) -> None:
        self.manager = manager
        self._sem = asyncio.Semaphore(max_concurrency)
        self.timeout = timeout
        # 0.10.0: optional observer called with (result, started_at_iso) after EVERY command. It must never
        # affect the command: exceptions are swallowed here.
        self.on_result: Optional[Any] = None

    @staticmethod
    def known_commands() -> List[str]:
        return sorted(
            set(REMOTE_KEYS)
            | {"launch_app", "app_list", "text_get", "text_set", "text_append", "text_clear", "text_backspace",
               "focus_state", "power_on", "power_off", "capabilities", "info", "current_app"}
        )

    async def dispatch_one(
        self,
        device: "BaseStreamingDevice",
        command: str,
        params: Optional[Dict[str, Any]] = None,
        fast: bool = False,
    ) -> CommandResult:
        """Run one command on one device. `fast=True` (single remote key presses) skips the
        mass-control concurrency limit so a button press never queues behind a broadcast."""
        params = params or {}
        command = (command or "").strip().lower()
        start = time.monotonic()
        started_iso = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
        res = CommandResult(
            device_id=device.device_id, name=device.label, ip=device.ip, command=command, ok=False
        )
        try:
            if fast:
                data = await asyncio.wait_for(self._run(device, command, params, res), self.timeout)
            else:
                async with self._sem:
                    data = await asyncio.wait_for(self._run(device, command, params, res), self.timeout)
            res.ok = True
            res.code, res.message = "OK", "SUCCESS"
            res.verify = command in VERIFY_COMMANDS
            res.data = data or {}
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - isolate per-device failure
            res.ok = False
            res.code, res.message = translate_error(exc, command)
            # full technical error: local log only (redacted)
            log.warning(
                "cmd=%s device=%s ip=%s ok=False code=%s error=%s",
                command, device.label, device.ip, res.code, technical(exc),
            )
        res.duration_ms = int((time.monotonic() - start) * 1000)
        console.add(
            f"{command} -> {res.status}" + ("" if res.ok else f" ({res.message})")
            + f"  {res.duration_ms} ms",
            "ok" if res.ok else "error",
            device.label,
        )
        if self.on_result is not None:
            try:
                self.on_result(res, started_iso)
            except Exception:  # noqa: BLE001 - observers never break a command
                log.debug("result observer failed", exc_info=True)
        return res

    async def run_isolated(self, device: "BaseStreamingDevice", name: str, factory: Any) -> Any:
        """Run a multi-step per-device coroutine under the shared concurrency limit
        and timeout. Exceptions propagate to the caller (who records them per device)."""
        async with self._sem:
            return await asyncio.wait_for(factory(), self.timeout)

    async def broadcast(
        self,
        devices: Sequence["BaseStreamingDevice"],
        command: str,
        parameters: Optional[Dict[str, Any]] = None,
    ) -> List[CommandResult]:
        """Send `command` to every device at once; results keep input order."""
        return list(
            await asyncio.gather(
                *(self.dispatch_one(d, command, parameters) for d in devices)
            )
        )

    # ------------------------------------------------------------------ #
    async def _run(
        self, device: "BaseStreamingDevice", command: str, params: Dict[str, Any], res: CommandResult
    ) -> Optional[Dict[str, Any]]:
        """Provider-neutral: the device itself knows how its platform performs `command`."""
        if command not in self.known_commands():
            raise InvalidRequestError(f"unknown command '{command}'")
        return await device.execute(command, params, res)
