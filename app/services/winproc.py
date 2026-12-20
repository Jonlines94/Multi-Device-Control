"""Windows: no program this app starts may ever show a console window.

The app runs as a windowed EXE, so it has no console. On Windows any console program it starts (ping, icacls, the
Apple TV screen helper, or something a library starts on its own) then gets a NEW console window that flashes up.
`hide_child_windows()` makes CREATE_NO_WINDOW the default for every child process. A call that deliberately asks
for its own console or a detached process (the updater's installer) keeps its own flags.
"""
from __future__ import annotations

import subprocess
import sys

CREATE_NO_WINDOW = 0x08000000
_EXPLICIT = 0x00000008 | 0x00000010        # DETACHED_PROCESS | CREATE_NEW_CONSOLE: a deliberate choice, left alone


def hide_child_windows() -> bool:
    """Install once (Windows only). Returns True if it is active."""
    if sys.platform != "win32":
        return False
    if getattr(subprocess.Popen, "_atvfc_no_window", False):
        return True
    original = subprocess.Popen.__init__

    def __init__(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        flags = kwargs.get("creationflags", 0) or 0
        if not flags & _EXPLICIT:
            kwargs["creationflags"] = flags | CREATE_NO_WINDOW
        original(self, *args, **kwargs)

    subprocess.Popen.__init__ = __init__  # type: ignore[method-assign]
    subprocess.Popen._atvfc_no_window = True  # type: ignore[attr-defined]
    return True
