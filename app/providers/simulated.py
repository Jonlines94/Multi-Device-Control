"""Simulated device for DEMO MODE ONLY (0.10.0).

A simulated device is a normal fleet row flagged `provider_data.simulated = true` whose identifier starts with
`SIM-`. `device_for_row` hands it to this class instead of a real provider, so a command on it can never open a
network connection: it answers locally, after a short randomised delay, according to its configured state.

Nothing here is reachable outside demo mode: `POST /api/demo/populate` is refused unless the process was
started with --demo, and demo mode keeps its data in a separate temporary folder.
"""
from __future__ import annotations

import asyncio
import random
from typing import Any, Dict, Optional

from app.providers.base import BaseStreamingDevice, Capability
from app.services.connection import ConnState, LinkStats
from app.services.errors import DeviceOfflineError, NotPairedError, InvalidRequestError

SIM_PREFIX = "SIM-"


class SimulatedDevice(BaseStreamingDevice):
    def __init__(self, ip: str, identifier: str, label: str, device_id: Optional[int], provider: str = "APPLE_TV",
                 state: str = "online") -> None:
        self.ip, self.identifier, self.label, self.device_id = ip, identifier, label, device_id
        self.provider = provider
        self.state = state
        self.link = LinkStats()
        self._lock = asyncio.Lock()
        self.last_used = 0.0
        self.method = "simulated"
        self.sent = []   # (command, params) - inspected by tests

    async def connect(self) -> None:
        self._check()
        self.link.state = ConnState.CONNECTED

    async def close(self) -> None:
        self.link.state = ConnState.DISCONNECTED

    async def ensure_connected(self, force: bool = False) -> None:
        await self.connect()

    @property
    def connected(self) -> bool:
        return self.link.state == ConnState.CONNECTED

    def _check(self) -> None:
        if self.state == "offline":
            raise DeviceOfflineError(self.ip)
        if self.state == "unpaired":
            raise NotPairedError("simulated device is not paired")

    async def _latency(self) -> None:
        await asyncio.sleep(random.uniform(0.01, 0.05))

    async def send_key(self, key: str, action: Optional[str] = None) -> None:
        await self._latency(); self._check(); self.sent.append(("key", key))

    async def send_text(self, text: str) -> None:
        await self._latency(); self._check(); self.sent.append(("text", len(text)))

    async def launch_app(self, app_id: str) -> None:
        await self._latency(); self._check(); self.sent.append(("launch", app_id))

    async def get_current_app(self) -> Optional[Dict[str, Optional[str]]]:
        return None

    async def get_device_info(self) -> Dict[str, Any]:
        self._check()
        return {"name": self.label, "address": self.ip, "model": "Simulated", "simulated": True}

    async def execute(self, command: str, params: Dict[str, Any], res: Any) -> Optional[Dict[str, Any]]:
        async with self._lock:
            res.protocol = "SIMULATED"
            await self._latency()
            self._check()
            self.link.state = ConnState.CONNECTED
            if command in ("info", "capabilities", "current_app", "app_list", "focus_state", "text_get"):
                return {"simulated": True}
            if command == "launch_app":
                self.sent.append(("launch", params.get("bundle_id")))
                return {"simulated": True}
            if command.startswith("text_"):
                self.require(Capability.TEXT_INPUT, "text input")
            self.sent.append((command, dict(params)))
            return {"simulated": True}
