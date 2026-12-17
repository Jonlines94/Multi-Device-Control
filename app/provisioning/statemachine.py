"""The per-device run: a validated state machine with a timestamped history."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .model import ACTIVE, PARKED, TERMINAL, TRANSITIONS, Checkpoint, InvalidTransition, ProvState


@dataclass
class Transition:
    state: str
    at: str
    detail: str
    ms_since_previous: int


@dataclass
class DeviceRun:
    device_id: int
    name: str
    provider: str
    app_id: str
    state: ProvState = ProvState.QUEUED
    detail: str = ""
    error_code: Optional[str] = None
    attempts: int = 0
    checkpoint: Optional[Checkpoint] = None
    history: List[Transition] = field(default_factory=list)
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    verified_by: Optional[str] = None      # operator | automatic, set only when SUCCESS was really established
    account: Optional[Dict[str, Any]] = None        # {id, name, ...} the run is provisioning (never a secret)
    credentials_sent: bool = False                  # True only after OUR code typed the account's credentials
    history_id: Optional[int] = None
    _last: float = field(default_factory=time.monotonic, repr=False)

    def __post_init__(self) -> None:
        self._record(self.state, "")

    def _record(self, state: ProvState, detail: str) -> None:
        now = time.monotonic()
        self.history.append(Transition(state.value, datetime.now(timezone.utc).isoformat(timespec="seconds"), detail[:200],
                                       int((now - self._last) * 1000)))
        self._last = now
        self.history = self.history[-60:]

    def transition(self, new: ProvState, detail: str = "", *, error_code: Optional[str] = None) -> None:
        """Move to `new`. Raises InvalidTransition for an edge the machine does not allow: a strategy cannot skip
        'detecting' and jump to SUCCESS just because a command returned without an exception."""
        if new == self.state and new in PARKED:
            self.detail = detail
            self._record(new, detail)
            return
        if new not in TRANSITIONS[self.state]:
            raise InvalidTransition(f"{self.state.value} -> {new.value} is not allowed")
        self.state, self.detail = new, detail
        if new == ProvState.LAUNCHING_APP and self.started_at is None:
            self.started_at = time.monotonic()
        if new == ProvState.QUEUED:
            self.finished_at, self.error_code, self.checkpoint = None, None, None
        if new != ProvState.REQUIRES_USER_ACTION:
            self.checkpoint = None
        if error_code:
            self.error_code = error_code
        if new in TERMINAL:
            self.finished_at = time.monotonic()
        self._record(new, detail)

    @property
    def terminal(self) -> bool:
        return self.state in TERMINAL

    @property
    def parked(self) -> bool:
        return self.state in PARKED

    @property
    def active(self) -> bool:
        return self.state in ACTIVE

    def to_dict(self) -> Dict[str, Any]:
        return {"device_id": self.device_id, "name": self.name, "provider": self.provider, "app_id": self.app_id,
                "state": self.state.value, "detail": self.detail, "error_code": self.error_code, "attempts": self.attempts,
                "verified_by": self.verified_by, "account": ({"id": self.account["id"], "name": self.account["name"]} if self.account else None),
                "credentials_sent": self.credentials_sent,
                "checkpoint": ({"kind": self.checkpoint.kind, "prompt": self.checkpoint.prompt, "options": self.checkpoint.options}
                               if self.checkpoint else None),
                "history": [t.__dict__ for t in self.history[-12:]]}
