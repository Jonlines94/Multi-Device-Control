"""In-memory diagnostic console (ring buffer) shown on the Diagnostics page.

Entries are short, human-readable and sanitized. Keyboard text and credentials
must never be passed in here; callers only pass lengths and status words.
"""
from __future__ import annotations

import itertools
import threading
from collections import deque
from datetime import datetime
from typing import Deque, Dict, List, Optional


class EventLog:
    def __init__(self, maxlen: int = 600) -> None:
        self._buf: Deque[Dict] = deque(maxlen=maxlen)
        self._ids = itertools.count(1)
        self._lock = threading.Lock()

    def add(self, message: str, level: str = "info", device: Optional[str] = None) -> None:
        from app.services.redaction import redact   # the console is shown in the browser: scrub first
        message = redact(message)
        entry = {
            "id": next(self._ids),
            "time": datetime.now().strftime("%H:%M:%S"),
            "level": level,  # info | ok | warn | error
            "device": device,
            "message": message,
        }
        with self._lock:
            self._buf.append(entry)

    def since(self, after: int = 0, limit: int = 300) -> List[Dict]:
        with self._lock:
            return [e for e in self._buf if e["id"] > after][-limit:]


# one console per process; the manager and API share it
console = EventLog()
