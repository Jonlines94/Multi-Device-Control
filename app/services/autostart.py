"""START WITH THE COMPUTER (0.31.0): open the controller by itself, minimised, when this user logs in.

    Windows  a value in HKEY_CURRENT_USER\\Software\\Microsoft\\Windows\\CurrentVersion\\Run (this user only, no admin)
    Mac      ~/Library/LaunchAgents/uk.co.linesdevltd.fleetcontroller.plist (RunAtLoad)

Only for the installed program (the EXE / .app): a copy run from source has no fixed program to start.
The entry always points at the program that is running now, and is refreshed at every start, so an update that
moves the program keeps working.
"""
from __future__ import annotations

import logging
import os
import plistlib
import sys
from pathlib import Path
from typing import Any, Dict, List

from app import config

log = logging.getLogger("atvfc.autostart")

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "LinesDevFleetController"
AGENT_LABEL = "uk.co.linesdevltd.fleetcontroller"
ARG = "--minimized"


def _agent_path() -> Path:
    return Path(os.path.expanduser("~")) / "Library" / "LaunchAgents" / f"{AGENT_LABEL}.plist"


def command() -> List[str]:
    return [sys.executable, ARG]


def supported() -> Dict[str, Any]:
    if sys.platform not in ("win32", "darwin"):
        return {"supported": False, "reason": "ONLY ON WINDOWS AND MAC"}
    if not config.FROZEN:
        return {"supported": False, "reason": "ONLY IN THE INSTALLED PROGRAM (NOT WHEN RUN FROM SOURCE)"}
    return {"supported": True, "reason": ""}


def _win_get() -> str:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ) as k:
            return str(winreg.QueryValueEx(k, RUN_NAME)[0])
    except OSError:
        return ""


def _win_set(on: bool) -> None:
    import winreg
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            exe, arg = command()
            winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, f'"{exe}" {arg}')
        else:
            try:
                winreg.DeleteValue(k, RUN_NAME)
            except OSError:
                pass


def _mac_set(on: bool) -> None:
    p = _agent_path()
    if on:
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("wb") as f:
            plistlib.dump({"Label": AGENT_LABEL, "ProgramArguments": command(), "RunAtLoad": True,
                           "ProcessType": "Interactive"}, f)
    else:
        p.unlink(missing_ok=True)


def enabled() -> bool:
    if sys.platform == "win32":
        return bool(_win_get())
    if sys.platform == "darwin":
        return _agent_path().exists()
    return False


def status() -> Dict[str, Any]:
    s = supported()
    return {**s, "enabled": bool(s["supported"] and enabled()), "minimised": True}


def set_enabled(on: bool) -> Dict[str, Any]:
    s = supported()
    if not s["supported"]:
        raise RuntimeError(s["reason"])
    if sys.platform == "win32":
        _win_set(on)
    else:
        _mac_set(on)
    log.info("start with the computer: %s", "on" if on else "off")
    return status()


def refresh() -> None:
    """At start-up: if it is on, point it at the program running now (an update may have moved it)."""
    try:
        if supported()["supported"] and enabled():
            set_enabled(True)
    except Exception as exc:  # noqa: BLE001 - never stop the app starting over this
        log.warning("start-with-computer entry could not be refreshed: %s", type(exc).__name__)
