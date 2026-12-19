"""Mac AirPlay screen - "the QuickTime method" (0.17.0, macOS only).

macOS can show an Apple TV's screen as a video source; QuickTime Player uses it (File > New Movie Recording, choose
the Apple TV, type the AirPlay code once). The bundled native helper `atv-capture` (packaging/mac/atvcapture) does
the same from code. This module finds the helper, lists sources, matches the source to a fleet device by the
Apple TV's own name, captures a measured sample for Screen Capture Lab, and streams JPEG frames for the wall.

Needs: a Mac, the Apple TV reachable on the same network (AirPlay discovery), Camera permission for the app
(macOS counts an external video source as a camera), and possibly the AirPlay code the first time.
Protected video arrives black - expected.
"""
from __future__ import annotations

import json
import logging
import os
import re
import struct
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

log = logging.getLogger("atvfc.mac_airplay")
HELPER_NAME = "atv-capture"


class AirPlayError(Exception):
    """A user-facing reason (already worded for the operator)."""


def helper_path() -> Optional[Path]:
    env = os.environ.get("ATVFC_ATVCAPTURE")
    candidates = [Path(env)] if env else []
    base = getattr(sys, "_MEIPASS", None)
    if base:
        candidates.append(Path(base) / HELPER_NAME)
    candidates.append(Path(__file__).resolve().parents[2] / "packaging" / "mac" / "build" / HELPER_NAME)
    return next((p for p in candidates if p.is_file() and os.access(p, os.X_OK)), None)


def available() -> Tuple[bool, str]:
    if sys.platform != "darwin" and not os.environ.get("ATVFC_ATVCAPTURE"):
        return False, "THE QUICKTIME METHOD NEEDS THE MAC VERSION OF THE CONTROLLER"
    if helper_path() is None:
        return False, "THE MAC CAPTURE HELPER IS MISSING FROM THIS INSTALL - REINSTALL THE MAC APP"
    return True, ""


def _run(args: List[str], timeout: float) -> Dict[str, Any]:
    exe = helper_path()
    if exe is None:
        raise AirPlayError(available()[1])
    try:
        p = subprocess.run([str(exe), *args], capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise AirPlayError("THE MAC CAPTURE HELPER DID NOT ANSWER IN TIME") from exc
    line = next((ln for ln in reversed((p.stdout or "").splitlines()) if ln.startswith("{")), "")
    try:
        data = json.loads(line) if line else {}
    except ValueError:
        data = {}
    if not data:
        raise AirPlayError(f"THE MAC CAPTURE HELPER FAILED (exit {p.returncode})")
    if not data.get("ok"):
        raise AirPlayError(str(data.get("message") or data.get("error") or "UNKNOWN ERROR"))
    return data


def list_sources(wait: float = 6.0) -> List[Dict[str, Any]]:
    return list(_run(["list", "--wait", str(wait)], timeout=wait + 20).get("devices") or [])


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def match_source(sources: List[Dict[str, Any]], device: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The video source for this fleet device: its Apple TV name first, then its room name; if exactly one Apple TV
    source exists and nothing matched by name, that one (stated in the result so the operator can check)."""
    names = [n for n in (device.get("atv_name"), device.get("room_name")) if n]
    for n in names:
        hit = next((s for s in sources if _norm(s.get("name", "")) == _norm(n)), None)
        if hit:
            return dict(hit, matched_by="name")
    atvs = [s for s in sources if s.get("apple_tv_like")]
    if len(atvs) == 1 and not any(_norm(s.get("name", "")) in {_norm(x) for x in names} for s in sources):
        return dict(atvs[0], matched_by="only_apple_tv")
    return None


def capture_sample(source_id: str, seconds: float = 3.0, width: int = 0) -> Tuple[Dict[str, Any], Optional[bytes]]:
    """Open the source, wait for the first picture, measure frames for `seconds`. Returns (stats, last JPEG)."""
    out = Path(tempfile.gettempdir()) / f"atvfc-airplay-{os.getpid()}.jpg"
    try:
        stats = _run(["capture", source_id, "--seconds", str(seconds), "--out", str(out), "--width", str(width)],
                     timeout=seconds + 45)
        data = out.read_bytes() if out.exists() else None
        return stats, data
    finally:
        out.unlink(missing_ok=True)


def read_frames(stream, limit: int = 8 * 1024 * 1024) -> Iterator[bytes]:
    """Frames of `atv-capture stream`: [4-byte big-endian length][JPEG]..."""
    while True:
        head = stream.read(4)
        if len(head) < 4:
            return
        (n,) = struct.unpack(">I", head)
        if n == 0 or n > limit:
            raise AirPlayError("THE MAC CAPTURE STREAM IS DAMAGED")
        body = stream.read(n)
        if len(body) < n:
            return
        yield body


def stream(source_id: str, fps: float, width: int, publish: Callable[[bytes], None], stop: threading.Event) -> None:
    """Run the helper's stream until `stop` is set; every JPEG goes to publish(). Raises AirPlayError on failure."""
    exe = helper_path()
    if exe is None:
        raise AirPlayError(available()[1])
    p = subprocess.Popen([str(exe), "stream", source_id, "--fps", str(fps), "--width", str(width)],  # noqa: S603
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    watcher = threading.Thread(target=lambda: (stop.wait(), p.poll() is None and p.terminate()), daemon=True)
    watcher.start()
    got = 0
    try:
        for jpeg in read_frames(p.stdout):
            got += 1
            publish(jpeg)
            if stop.is_set():
                break
    finally:
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                p.kill()
    if not stop.is_set():
        err = (p.stderr.read() or b"").decode("utf-8", "replace") if p.stderr else ""
        msg = next((json.loads(ln).get("message") for ln in err.splitlines()
                    if ln.startswith("{") and '"ok":false' in ln.replace(" ", "")), None)
        raise AirPlayError(msg or ("THE APPLE TV PICTURE STOPPED" if got else "NO PICTURE FROM THE APPLE TV"))
