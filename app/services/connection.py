"""Connection bookkeeping for one Apple TV: lifecycle state, timings, counters.

No pyatv here and no secrets. `AppleTVDevice` (services/apple_tv.py) *is* the managed
connection - it owns the pyatv instance, the per-device lock and the reconnect logic -
and keeps one `LinkStats` for the numbers the GUI shows (Diagnostics -> CONNECTION DIAGNOSTICS).
"""
from __future__ import annotations

import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Deque, Dict, Iterator, Optional


class ConnState(str, Enum):
    DISCONNECTED = "DISCONNECTED"
    CONNECTING = "CONNECTING"
    CONNECTED = "CONNECTED"
    RECONNECTING = "RECONNECTING"
    FAILED = "FAILED"


class Trace:
    """Per-command stage timings (milliseconds). Names used by the control layer:

        lookup      resolving the device record (set by the API layer)
        config      retrieving / building the pyatv configuration (cache, stored settings)
        discovery   mDNS scan / AirPlay identification (zero on a healthy session)
        connect     pyatv.connect()
        command     the pyatv call itself
        queue       time spent waiting for the per-device lock (earlier commands to this TV)
    """

    __slots__ = ("stages", "t0", "reused", "retried")

    def __init__(self) -> None:
        self.stages: Dict[str, float] = {}
        self.t0 = time.monotonic()
        self.reused = True      # becomes False when this command had to (re)connect
        self.retried = False    # a stale session was replaced and the command re-sent once

    @contextmanager
    def stage(self, name: str) -> Iterator[None]:
        start = time.monotonic()
        try:
            yield
        finally:
            self.add(name, (time.monotonic() - start) * 1000)

    def add(self, name: str, ms: float) -> None:
        self.stages[name] = self.stages.get(name, 0.0) + ms

    def total_ms(self) -> float:
        return (time.monotonic() - self.t0) * 1000

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {k: round(v) for k, v in self.stages.items()}
        out["total"] = round(self.total_ms())
        out["connection"] = "reused" if self.reused else "new"
        out["retried"] = self.retried
        return out


@dataclass
class LinkStats:
    state: ConnState = ConnState.DISCONNECTED
    connected_at: Optional[float] = None        # monotonic
    connected_wall: Optional[float] = None      # wall clock, for display
    connects: int = 0                           # successful connections made
    reconnects: int = 0                         # stale sessions replaced
    last_command: Optional[str] = None
    last_command_wall: Optional[float] = None
    last_latency_ms: Optional[int] = None
    last_ok: Optional[bool] = None
    commands_ok: int = 0
    commands_failed: int = 0
    last_error: Optional[str] = None            # short, user-safe text (never a secret)
    last_error_code: Optional[str] = None
    last_timing: Dict[str, Any] = field(default_factory=dict)
    latencies: Deque[int] = field(default_factory=lambda: deque(maxlen=50))

    def record(self, command: str, ok: bool, trace: Trace) -> None:
        self.last_command = command
        self.last_command_wall = time.time()
        self.last_ok = ok
        self.last_timing = trace.to_dict()
        cmd_ms = trace.stages.get("command")
        if ok:
            self.commands_ok += 1
            if cmd_ms is not None:
                self.last_latency_ms = round(cmd_ms)
                self.latencies.append(round(cmd_ms))
        else:
            self.commands_failed += 1

    def to_dict(self) -> Dict[str, Any]:
        age = (time.monotonic() - self.connected_at) if self.connected_at is not None else None
        lat = list(self.latencies)
        return {
            "state": self.state.value,
            "connection_age_s": round(age) if age is not None else None,
            "connects": self.connects,
            "reconnects": self.reconnects,
            "last_command": self.last_command,
            "last_command_at": self.last_command_wall,
            "last_ok": self.last_ok,
            "last_latency_ms": self.last_latency_ms,
            "average_latency_ms": round(sum(lat) / len(lat)) if lat else None,
            "samples": len(lat),
            "commands_ok": self.commands_ok,
            "commands_failed": self.commands_failed,
            "last_error": self.last_error,
            "last_error_code": self.last_error_code,
            "last_timing": self.last_timing,
        }
