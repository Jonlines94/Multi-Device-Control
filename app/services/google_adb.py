"""GOOGLE TV SCREEN VIEW over ADB wireless debugging (0.27.0) - the Google TV counterpart of the Apple TV Screen
Bridge. OPT-IN PER TV: the engineer turns on Developer options + Wireless debugging on the TV and pairs it here
once with the 6-digit code the TV shows. Control still goes over Android TV Remote v2; ADB is used ONLY to read the
screen (screencap for stills, screenrecord -> FFmpeg for live). Nothing is installed on or changed on the TV.

ADB itself is Google's Android SDK Platform-Tools. Since 0.27.1 the release builds carry it (platform-tools next to
the EXE / inside the .app, fetched from dl.google.com at build time, as scrcpy does); a system adb, winget /
Homebrew or ATVFC_ADB still work. Our adb runs its own server on port ADB_SERVER_PORT (not 5037), so another adb on
the same computer never fights it, and that server is stopped when the app closes (so an update can replace it).

Route 1 (simplest, where the TV supports it): USB debugging on -> adb answers on 5555 over the cable; the TV asks
'Allow USB debugging?' once. Route 2: cabled Google TVs only allow Wireless debugging on Wi-Fi: pair once on Wi-Fi, the controller switches the TV to
the fixed port 5555 (adb tcpip), which then works over Ethernet until the TV restarts.
Ports (all TCP, from this computer to the TV): 5555 (fixed, after pairing), the pairing port the TV shows in "Pair device with pairing code"
(used once), and the wireless-debugging connect port (random; changes when the TV restarts or debugging is turned
off and on - found again by mDNS where it reaches, else a scan of the TV's high ports, then remembered).
Protected video (Netflix, Disney+...) is black in a screen capture, as on Apple TV: expected, never worked round.
"""
from __future__ import annotations

import asyncio
import collections
import glob
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from app import config
from app.services import network_video as nv

log = logging.getLogger("atvfc.google_adb")

SETTINGS_FILE = "google_adb.json"
WINGET_ID = "Google.PlatformTools"
BREW_NAME = "android-platform-tools"
NO_WINDOW = {"creationflags": 0x08000000} if os.name == "nt" else {}
SCREENRECORD_LIMIT_S = 180            # Android's own limit per screenrecord run: the live view restarts it
SNAP_INTERVAL_S = 10                  # a still tile's refresh
SCAN_PORTS = (30000, 65535)           # where Android puts the wireless-debugging connect port
SKIP_PORTS = {6466, 6467}                # Android TV Remote v2: never ADB
ADB_SERVER_PORT = "5039"
_lock = threading.Lock()
_server_started = False


class AdbError(Exception):
    pass


# ------------------------------------------------------------------------------------------ settings --
def _path() -> Path:
    return Path(config.DATA_DIR) / SETTINGS_FILE


def load() -> Dict[str, Any]:
    try:
        d = json.loads(_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(d: Dict[str, Any]) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def device_pairing(device_id: int) -> Optional[Dict[str, Any]]:
    return (load().get("devices") or {}).get(str(device_id))


def _remember(device_id: int, **fields) -> None:
    with _lock:
        d = load()
        devs = d.setdefault("devices", {})
        cur = devs.setdefault(str(device_id), {})
        cur.update({k: v for k, v in fields.items() if v is not None})
        _save(d)


def forget(device_id: int) -> None:
    with _lock:
        d = load()
        old = (d.get("devices") or {}).pop(str(device_id), None)
        _save(d)
    if find_adb() and old:
        for serial in {f"{old.get('host')}:{CLASSIC_PORT}", f"{old.get('tls_host') or old.get('host')}:{old.get('port')}"}:
            try:
                run(["disconnect", serial], timeout=5)
            except AdbError:
                pass


# ------------------------------------------------------------------------------------------- adb -------
def find_adb() -> Optional[str]:
    """Google's adb: ATVFC_ADB, next to the app (tools/platform-tools), PATH, then where winget / Homebrew / the
    Android SDK put it (the app may have been started before winget added it to PATH)."""
    env = os.environ.get("ATVFC_ADB")
    if env and os.path.isfile(env):
        return env
    exe = "adb.exe" if os.name == "nt" else "adb"
    here = os.path.dirname(os.path.abspath(__file__))
    cands = []
    if getattr(sys, "frozen", False):
        base = getattr(sys, "_MEIPASS", None)
        if base:
            cands.append(os.path.join(base, "platform-tools", exe))
        ed = os.path.dirname(os.path.realpath(sys.executable))
        cands += [os.path.join(ed, "platform-tools", exe),                                  # Windows: next to the EXE
                  os.path.join(os.path.dirname(ed), "Resources", "platform-tools", exe)]   # Mac: inside the .app
    cands.append(os.path.normpath(os.path.join(here, "..", "..", "tools", "platform-tools", exe)))
    for c in cands:
        if os.path.isfile(c):
            return c
    w = shutil.which("adb")
    if w:
        return w
    more: List[str] = []
    if os.name == "nt":
        la = os.environ.get("LOCALAPPDATA", "")
        if la:
            more += [os.path.join(la, "Microsoft", "WinGet", "Links", "adb.exe")]
            more += glob.glob(os.path.join(la, "Microsoft", "WinGet", "Packages", "Google.PlatformTools*", "platform-tools", "adb.exe"))
            more += [os.path.join(la, "Android", "Sdk", "platform-tools", "adb.exe")]
    else:
        more += ["/opt/homebrew/bin/adb", "/usr/local/bin/adb",
                 os.path.expanduser("~/Library/Android/sdk/platform-tools/adb"), os.path.expanduser("~/Android/Sdk/platform-tools/adb")]
    for c in more:
        if os.path.isfile(c):
            return c
    return None


def bundled() -> bool:
    p = find_adb() or ""
    return "platform-tools" in p.replace("\\", "/") and "WinGet" not in p and "Sdk" not in p


def adb_env() -> Dict[str, str]:
    return dict(os.environ, ADB_MDNS_AUTO_CONNECT="0", ANDROID_ADB_SERVER_PORT=ADB_SERVER_PORT)


def stop_server() -> None:
    """Stop our adb server (app closing): nothing keeps adb.exe locked for the next update."""
    try:
        stop_typers()
    except Exception:  # noqa: BLE001
        pass
    adb = find_adb()
    if not adb or not _server_started:
        return
    try:
        subprocess.run([adb, "kill-server"], capture_output=True, timeout=5, stdin=subprocess.DEVNULL, env=adb_env(), **NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        pass


def adb_status() -> Dict[str, Any]:
    p = find_adb()
    out: Dict[str, Any] = {"available": bool(p), "path": p, "version": None, "bundled": bundled(),
                           "install": "winget" if os.name == "nt" else ("brew" if sys.platform == "darwin" else "manual")}
    if p:
        try:
            r = run(["version"], timeout=8)
            m = re.search(r"version\s+([\d.]+)", r.stdout)
            out["version"] = m.group(1) if m else None
        except AdbError:
            pass
    return out


def run(args: List[str], timeout: float = 20, binary: bool = False) -> subprocess.CompletedProcess:
    adb = find_adb()
    if not adb:
        raise AdbError("ADB IS NOT INSTALLED ON THIS COMPUTER - INSTALL IT FROM SCREEN SETUP (GOOGLE TV SCREEN VIEW)")
    global _server_started
    if not _server_started:
        _server_started = True
        import atexit
        atexit.register(stop_server)
    env = adb_env()                                         # our own server port; no automatic mDNS connections
    try:
        return subprocess.run([adb, *args], capture_output=True, timeout=timeout, text=not binary, check=False,
                              stdin=subprocess.DEVNULL, env=env, **NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise AdbError(f"ADB {args[0].upper()} TIMED OUT") from None
    except OSError as exc:
        raise AdbError(f"ADB COULD NOT START: {exc}") from None


def install_adb() -> Dict[str, Any]:
    """Install Google's Platform-Tools (Windows: winget; Mac: Homebrew). Returns {ok, message}."""
    if find_adb():
        return {"ok": True, "message": "ADB IS ALREADY INSTALLED"}
    if os.name == "nt":
        cmd = ["winget", "install", "-e", "--id", WINGET_ID, "--accept-source-agreements", "--accept-package-agreements",
               "--disable-interactivity"]
    elif sys.platform == "darwin":
        brew = shutil.which("brew") or next((b for b in ("/opt/homebrew/bin/brew", "/usr/local/bin/brew") if os.path.isfile(b)), None)
        if not brew:
            return {"ok": False, "message": "HOMEBREW IS NOT INSTALLED - INSTALL ADB WITH: brew install android-platform-tools"}
        cmd = [brew, "install", BREW_NAME]
    else:
        return {"ok": False, "message": "INSTALL ADB WITH YOUR PACKAGE MANAGER (android-tools-adb / android-platform-tools)"}
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600, stdin=subprocess.DEVNULL, **NO_WINDOW)
    except FileNotFoundError:
        return {"ok": False, "message": "WINGET IS NOT AVAILABLE - INSTALL 'APP INSTALLER' FROM THE MICROSOFT STORE, OR RUN: winget install -e --id Google.PlatformTools"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "message": "THE INSTALL TOOK MORE THAN 10 MINUTES - TRY AGAIN"}
    if find_adb():
        return {"ok": True, "message": "ADB INSTALLED"}
    tail = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()[-1:] or ["NO OUTPUT"]
    return {"ok": False, "message": f"THE INSTALL DID NOT FINISH: {tail[0][:160]}"}


# ------------------------------------------------------------------------------------- pair / connect --
def _host(device: Dict[str, Any]) -> str:
    h = (device.get("ip") or "").strip()
    if not h:
        raise AdbError("THIS GOOGLE TV HAS NO IP ADDRESS")
    return h


CLASSIC_PORT = 5555


def pair(device: Dict[str, Any], pair_port: int, code: str, connect_port: Optional[int] = None,
         wifi_ip: Optional[str] = None) -> Dict[str, Any]:
    """`adb pair ip:port code` (the IP, port and code the TV shows under Wireless debugging > Pair device with pairing
    code). A cabled Google TV only allows Wireless debugging on Wi-Fi, so it is paired while on Wi-Fi (`wifi_ip` =
    the address the TV shows there); the controller then switches it to the fixed port 5555 (`adb tcpip 5555`), which
    keeps working over the cable until the TV restarts."""
    eth = _host(device)
    host = (wifi_ip or "").strip() or eth
    code = re.sub(r"\s+", "", str(code or ""))
    if not re.fullmatch(r"\d{6}", code):
        raise AdbError("THE PAIRING CODE IS THE 6 DIGITS THE TV SHOWS")
    if not 1 <= int(pair_port) <= 65535:
        raise AdbError("THE PAIRING PORT IS THE NUMBER AFTER THE COLON UNDER THE CODE ON THE TV")
    r = run(["pair", f"{host}:{int(pair_port)}", code], timeout=30)
    text = (r.stdout or "") + (r.stderr or "")
    if "Successfully paired" not in text:
        low = text.lower()
        if "wrong password" in low or "failed to pair" in low or "protocol fault" in low:
            raise AdbError("THE TV REFUSED THE CODE - OPEN 'PAIR DEVICE WITH PAIRING CODE' AGAIN AND TYPE THE NEW CODE AND PORT")
        if "connection refused" in low or "unable to connect" in low or "no route" in low:
            raise AdbError("NOTHING ANSWERED ON THAT PAIRING PORT - KEEP THE PAIRING CODE SCREEN OPEN ON THE TV AND CHECK THE IP AND PORT")
        raise AdbError(f"PAIRING FAILED: {text.strip().splitlines()[-1][:140] if text.strip() else 'NO ANSWER'}")
    _remember(int(device["id"]), host=eth, wifi_ip=(wifi_ip or None), paired_at=time.strftime("%Y-%m-%dT%H:%M:%S"),
              name=device.get("room_name"))
    serial = connect(device, connect_port)
    return {"ok": True, "serial": serial, "fixed_port": serial.endswith(f":{CLASSIC_PORT}")}


def to_fixed_port(serial: str) -> bool:
    """`adb tcpip 5555` through a connected (paired) Wireless-debugging session. True when adbd agreed."""
    try:
        r = run(["-s", serial, "tcpip", str(CLASSIC_PORT)], timeout=12)
    except AdbError:
        return False
    return "restarting in tcp mode" in ((r.stdout or "") + (r.stderr or "")).lower()


class NeedsApproval(AdbError):
    """The TV answered on 5555 but this computer is not allowed yet ("Allow USB debugging?" on the TV)."""


def _try_connect(host: str, port: int) -> bool:
    try:
        r = run(["connect", f"{host}:{port}"], timeout=8)
    except AdbError:
        return False
    out = ((r.stdout or "") + (r.stderr or "")).lower()
    if "connected to" not in out:
        if "authenticate" in out or "unauthorized" in out:
            raise NeedsApproval(APPROVE)
        return False
    for _ in range(3):
        try:
            s = run(["-s", f"{host}:{port}", "get-state"], timeout=6)
        except AdbError:
            return False
        text = ((s.stdout or "") + (s.stderr or "")).lower()
        if (s.stdout or "").strip() == "device":
            return True
        if "unauthorized" in text or "authoriz" in text:
            if port == CLASSIC_PORT:
                raise NeedsApproval(APPROVE)
            return False
        time.sleep(1.0)
    return False


APPROVE = ("THE TV IS ASKING 'ALLOW USB DEBUGGING?' - TICK 'ALWAYS ALLOW FROM THIS COMPUTER', PRESS OK, THEN PRESS CONNECT AGAIN")


def mdns_ports(host: str) -> List[int]:
    """Connect ports the TV announces over mDNS (_adb-tls-connect._tcp) - only on its own subnet."""
    try:
        r = run(["mdns", "services"], timeout=8)
    except AdbError:
        return []
    ports = []
    for line in (r.stdout or "").splitlines():
        if "_adb-tls-connect" in line:
            m = re.search(re.escape(host) + r":(\d+)", line)
            if m:
                ports.append(int(m.group(1)))
    return ports


async def _scan(host: str, lo: int, hi: int, concurrency: int = 800, timeout: float = 0.6) -> List[int]:
    sem = asyncio.Semaphore(concurrency)
    found: List[int] = []

    async def one(p: int) -> None:
        async with sem:
            try:
                _r, w = await asyncio.wait_for(asyncio.open_connection(host, p), timeout)
                found.append(p)
                w.close()
            except Exception:  # noqa: BLE001
                pass

    await asyncio.gather(*(one(p) for p in range(lo, hi + 1) if p not in SKIP_PORTS))
    return sorted(found)


def scan_ports(host: str) -> List[int]:
    return asyncio.run(_scan(host, *SCAN_PORTS))


def connect(device: Dict[str, Any], port: Optional[int] = None) -> str:
    """Connected serial "host:port". Order: the fixed port 5555 on the TV's (cable) address; then a Wireless-debugging
    port (given, remembered, mDNS, or a scan of the TV's high ports on its cable and Wi-Fi addresses). A
    Wireless-debugging connection is switched to 5555 at once, so the next connection works over the cable."""
    host = _host(device)
    did = int(device["id"])
    rec = device_pairing(did) or {}
    now = lambda: time.strftime("%Y-%m-%dT%H:%M:%S")   # noqa: E731
    if _try_connect(host, CLASSIC_PORT):                # USB debugging on (or after adb tcpip 5555): over the cable
        _remember(did, host=host, fixed_port=True, connected_at=now(), paired_at=rec.get("paired_at") or now(),
                  name=device.get("room_name"))
        return f"{host}:{CLASSIC_PORT}"
    if not rec.get("paired_at") and not port:        # never paired: only the USB debugging route applies
        raise AdbError("NOTHING ANSWERED ON PORT 5555 - TURN ON USB DEBUGGING IN DEVELOPER OPTIONS (OR PAIR WITH WIRELESS DEBUGGING ON WI-FI)")
    addrs = [a for a in dict.fromkeys([host, rec.get("wifi_ip")]) if a]
    tried = set()

    def tls(a: str, p: int) -> Optional[str]:
        if (a, p) in tried or not _try_connect(a, p):
            tried.add((a, p))
            return None
        _remember(did, port=p, tls_host=a, host=host, connected_at=now())
        serial = f"{a}:{p}"
        if to_fixed_port(serial):
            time.sleep(1.5)                                    # adbd restarts on 5555
            for a2 in addrs:
                if _try_connect(a2, CLASSIC_PORT):
                    _remember(did, fixed_port=True, connected_at=now())
                    return f"{a2}:{CLASSIC_PORT}"
        return serial

    for a in addrs:
        for p in [port, rec.get("port") if rec.get("tls_host", host) == a else None, *mdns_ports(a)]:
            if p:
                got = tls(a, int(p))
                if got:
                    return got
    for a in addrs:
        for p in scan_ports(a):
            got = tls(a, p)
            if got:
                return got
    if not rec.get("paired_at"):
        raise AdbError("NOTHING ANSWERED ON PORT 5555 - TURN ON USB DEBUGGING IN DEVELOPER OPTIONS (OR PAIR WITH WIRELESS DEBUGGING ON WI-FI)")
    raise AdbError("THE TV DID NOT ACCEPT AN ADB CONNECTION - AFTER A RESTART THE FIXED PORT CLOSES: TURN WIRELESS DEBUGGING "
                   "BACK ON (THE TV MUST BE ON WI-FI FOR THAT), OR INSTALL THE KEEP-ALIVE HELPER")


def ready(device: Dict[str, Any]) -> Tuple[bool, str]:
    """Can this Google TV show its screen? (Cheap: no network traffic.)"""
    if (device.get("provider") or "") != "ANDROID_TV":
        return False, "NOT A GOOGLE TV"
    if not find_adb():
        return False, "ADB IS NOT INSTALLED - SCREEN SETUP > GOOGLE TV SCREEN VIEW > INSTALL ADB"
    if not (device_pairing(int(device["id"])) or {}).get("paired_at"):
        return False, "PAIR THIS GOOGLE TV FOR SCREEN VIEW (SCREEN SETUP)"
    if not nv.find_ffmpeg():
        return False, "FFMPEG IS NOT INSTALLED (NEEDED TO SHOW THE GOOGLE TV PICTURE)"
    return True, ""


def serial_for(device: Dict[str, Any]) -> str:
    """Connected serial, reconnecting when the remembered one has gone."""
    if not find_adb():
        raise AdbError("ADB IS NOT INSTALLED ON THIS COMPUTER - INSTALL IT FROM SCREEN SETUP (GOOGLE TV SCREEN VIEW)")
    rec = device_pairing(int(device["id"])) or {}
    cands = [f"{_host(device)}:{CLASSIC_PORT}"] if rec.get("fixed_port") else []
    if rec.get("port"):
        cands.append(f"{rec.get('tls_host') or _host(device)}:{rec['port']}")
    for s in cands:
        try:
            st = run(["-s", s, "get-state"], timeout=6)
            if (st.stdout or "").strip() == "device":
                return s
        except AdbError:
            pass
    return connect(device)


# --------------------------------------------------------------------------------------- pictures -----
def _to_jpeg(png: bytes, width: int) -> bytes:
    """PNG from screencap -> a JPEG of `width` (FFmpeg; the same tool the live picture needs)."""
    ff = nv.find_ffmpeg()
    if not ff:
        return png
    try:
        r = subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-f", "png_pipe", "-i", "-",
                            "-vf", f"scale={int(width)}:-2", "-frames:v", "1", "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "5", "-"],
                           input=png, capture_output=True, timeout=20, check=False, **NO_WINDOW)
        return r.stdout if r.stdout[:2] == nv.SOI else png
    except (OSError, subprocess.TimeoutExpired):
        return png


def snap(device: Dict[str, Any], width: int = 640) -> bytes:
    serial = serial_for(device)
    r = run(["-s", serial, "exec-out", "screencap", "-p"], timeout=20, binary=True)
    data = r.stdout or b""
    if not data.startswith(b"\x89PNG"):
        raise AdbError("THE TV ANSWERED BUT SENT NO PICTURE (SCREENCAP)")
    return _to_jpeg(data, width)


def live_commands(adb: str, ff: str, serial: str, fps: float, width: int, rec_size: Tuple[int, int], bitrate: int) -> Tuple[List[str], List[str]]:
    """screenrecord streams raw H.264 to stdout; FFmpeg turns every frame into a JPEG straight away.
    LOW LATENCY (0.27.2): Android only sends a frame when the picture changes, so nothing may wait for "the next
    frame" - no fps filter (it holds each frame until a later one arrives), a single decoding thread (frame threads
    hold several frames back), packets flushed at once. The frame rate is capped by LatestFrame in the app,
    which always ends on the newest picture. `fps` is kept for the caller's throttle."""
    rec = [adb, "-s", serial, "exec-out", "screenrecord", "--output-format=h264", f"--size={rec_size[0]}x{rec_size[1]}",
           f"--bit-rate={int(bitrate)}", f"--time-limit={SCREENRECORD_LIMIT_S}", "-"]
    dec = [ff, "-hide_banner", "-loglevel", "error", "-fflags", "+discardcorrupt", "-flags", "low_delay", "-threads", "1",
           "-probesize", "32768", "-analyzeduration", "0", "-f", "h264", "-i", "-",
           "-an", "-vf", f"scale={int(width)}:-2", "-fps_mode", "passthrough", "-flush_packets", "1",
           "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "6", "-"]
    return rec, dec


class LatestFrame:
    """Caps the frame rate without ever leaving an old picture on screen: a frame that comes too soon is held and
    shown when its turn comes (`due`), replaced by any newer frame meanwhile."""

    def __init__(self, fps: float) -> None:
        self.gap = 1.0 / max(0.5, float(fps))
        self.last = -1e9
        self.pending: Optional[bytes] = None

    def feed(self, frame: bytes, now: float) -> Optional[bytes]:
        if now - self.last >= self.gap:
            self.last, self.pending = now, None
            return frame
        self.pending = frame
        return None

    def due(self, now: float) -> Optional[bytes]:
        if self.pending is not None and now - self.last >= self.gap:
            f, self.pending, self.last = self.pending, None, now
            return f
        return None


def iter_live(device: Dict[str, Any], fps: float, width: int, stop: threading.Event,
              keep: Callable[[], bool] = lambda: True, expanded: bool = False,
              on_restart: Optional[Callable[[int], None]] = None) -> Iterator[bytes]:
    """Live JPEG frames until `stop` / not keep(). screenrecord ends every SCREENRECORD_LIMIT_S: started again."""
    adb, ff = find_adb(), nv.find_ffmpeg()
    if not adb:
        raise AdbError("ADB IS NOT INSTALLED ON THIS COMPUTER")
    if not ff:
        raise AdbError("FFMPEG IS NOT INSTALLED (NEEDED TO SHOW THE GOOGLE TV PICTURE)")
    serial = serial_for(device)
    size, bitrate = ((1920, 1080), 8_000_000) if expanded else ((1280, 720), 2_000_000)
    runs, frames_total = 0, 0
    while not stop.is_set() and keep():
        runs += 1
        if on_restart and runs > 1:
            on_restart(runs)
        rec_cmd, dec_cmd = live_commands(adb, ff, serial, fps, width, size, bitrate)
        env = adb_env()
        rec = subprocess.Popen(rec_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, env=env, **NO_WINDOW)
        dec = subprocess.Popen(dec_cmd, stdin=rec.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **NO_WINDOW)
        rec.stdout.close()          # the decoder owns the pipe now
        rec_err: list = []
        threading.Thread(target=lambda: rec_err.append(rec.stderr.read(2000)), daemon=True).start()
        buf, got = bytearray(), 0
        t0 = time.monotonic()
        try:
            while not stop.is_set() and keep():
                chunk = dec.stdout.read1(65536) if hasattr(dec.stdout, "read1") else dec.stdout.read(65536)
                if not chunk:
                    break
                buf += chunk
                while True:
                    s = buf.find(nv.SOI)
                    e = buf.find(nv.EOI, s + 2) if s >= 0 else -1
                    if s < 0 or e < 0:
                        break
                    got += 1
                    frames_total += 1
                    yield bytes(buf[s:e + 2])
                    del buf[:e + 2]
        finally:
            for p in (rec, dec):
                if p.poll() is None:
                    p.kill()
                try:
                    p.wait(timeout=3)
                except Exception:  # noqa: BLE001
                    pass
        if stop.is_set() or not keep():
            return
        if got == 0:
            why = (rec_err[0].decode("utf-8", "replace") if rec_err and rec_err[0] else "").strip()
            if frames_total == 0 or time.monotonic() - t0 < 5:
                low = why.lower()
                if "not found" in low or "offline" in low or "unauthorized" in low:
                    raise AdbError("THE TV DROPPED THE ADB CONNECTION - CHECK WIRELESS DEBUGGING IS ON")
                raise AdbError(f"THE TV DID NOT SEND A LIVE PICTURE{(' (' + why.splitlines()[-1][:100] + ')') if why else ''}")
        # a normal end (Android's 3 minute limit): go round again (never faster than once a second)
        if stop.wait(max(0.0, 1.0 - (time.monotonic() - t0))):
            return


# ------------------------------------------------------------------ scrcpy server (0.27.3, the main live route) --
# scrcpy's server (Genymobile, Apache-2.0) is the standard way to stream an Android screen over ADB: pushed to the
# TV's temp folder (/data/local/tmp - no app is installed), started with app_process, it encodes the display with
# the TV's hardware encoder at a steady rate (repeating the last frame when the picture is still, so nothing is held
# back) and sends raw H.264 down an ADB tunnel. No 3-minute limit. Release builds carry the server next to adb
# (platform-tools/scrcpy-server + scrcpy-server.version, fetched from the scrcpy release at build time).
SCRCPY_REMOTE = "/data/local/tmp/linesdev-scrcpy-server.jar"
_pushed: Dict[str, str] = {}          # serial -> server version pushed this session


def scrcpy_server() -> Optional[Tuple[str, str]]:
    """(path, version) of the bundled scrcpy server, or None. ATVFC_SCRCPY_SERVER + ATVFC_SCRCPY_VERSION override."""
    env = os.environ.get("ATVFC_SCRCPY_SERVER")
    if env and os.path.isfile(env):
        return env, os.environ.get("ATVFC_SCRCPY_VERSION", "")
    adb = find_adb()
    if not adb:
        return None
    d = os.path.dirname(adb)
    jar, ver = os.path.join(d, "scrcpy-server"), os.path.join(d, "scrcpy-server.version")
    if os.path.isfile(jar) and os.path.isfile(ver):
        try:
            v = open(ver, encoding="utf-8").read().strip()
        except OSError:
            return None
        if re.fullmatch(r"\d+(\.\d+)*", v):
            return jar, v
    return None


def _free_port() -> int:
    import socket
    with socket.socket() as so:
        so.bind(("127.0.0.1", 0))
        return so.getsockname()[1]


LIVE_VARIANTS = ("framed", "args", "quoted", "minimal")
ENCODER_PROFILES = ("tuned", "plain", "software")      # tried by Live test; the quickest is kept per TV
SOFTWARE_ENCODER = "c2.android.avc.encoder"            # Android's own software H.264 encoder (on every Android 10+ TV)
AUD = b"\x00\x00\x00\x01\x09\xf0"                   # H.264 access-unit delimiter: tells the decoder a frame is complete NOW


def scrcpy_commands(adb: str, serial: str, version: str, scid: str, max_size: int, max_fps: int, bitrate: int,
                    variant: str = "args", profile: str = "tuned") -> List[str]:
    """How the server is started.
    "framed": scrcpy marks where every frame ends (frame headers) - nothing is held back waiting for the next frame;
    "args": raw stream, each part its own argument; "quoted": one quoted shell line with nohup (the fix reported for
    'Aborted' over network ADB); "minimal": quoted, scrcpy's defaults.
    profile: "tuned" = a full picture every second + real-time priority, "plain" = the TV encoder's own defaults,
    "software" = Android's software encoder (some TV hardware encoders hold several seconds of video)."""
    base = [f"CLASSPATH={SCRCPY_REMOTE}", "app_process", "/", "com.genymobile.scrcpy.Server", version, f"scid={scid}",
            "tunnel_forward=true", "audio=false", "control=false"]
    stream = (["send_device_meta=false", "send_dummy_byte=false", "send_stream_meta=false", "send_frame_meta=true"]
              if variant == "framed" else ["raw_stream=true"])
    tuned = ["log_level=warn", "cleanup=false", "video_codec=h264", f"max_size={int(max_size)}", f"video_bit_rate={int(bitrate)}"]
    if profile == "tuned":
        tuned += [f"max_fps={int(max_fps)}", "video_codec_options=i-frame-interval:int=1,priority:int=0"]
    elif profile == "software":
        tuned += [f"max_fps={int(max_fps)}", f"video_encoder={SOFTWARE_ENCODER}", "video_codec_options=i-frame-interval:int=1"]
    if variant in ("framed", "args"):
        return [adb, "-s", serial, "shell", *base, *stream, *tuned]
    if variant == "quoted":
        line = " ".join([base[0], "nohup", *base[1:], *stream, *tuned])
    else:
        line = " ".join([base[0], "nohup", *base[1:], *stream, "log_level=info", "cleanup=false"])
    return [adb, "-s", serial, "shell", line]


class FramedPackets:
    """Reads scrcpy's framed stream: a 12-byte header (8-byte big-endian PTS with flags - bit 63 = codec config,
    bit 62 = key frame - then a 4-byte size) before each packet. Yields (key_frame, data) with the codec config
    joined to the frame after it. Raises ValueError if the bytes are not framed (so the caller can fall back)."""

    def __init__(self) -> None:
        self.buf = bytearray()
        self.config = b""

    def feed(self, data: bytes) -> List[Tuple[bool, bytes]]:
        self.buf += data
        out: List[Tuple[bool, bytes]] = []
        while len(self.buf) >= 12:
            flags = int.from_bytes(self.buf[0:8], "big")
            size = int.from_bytes(self.buf[8:12], "big")
            if size <= 0 or size > 16 * 1024 * 1024:
                raise ValueError("not a framed stream")
            if len(self.buf) < 12 + size:
                break
            pkt = bytes(self.buf[12:12 + size])
            del self.buf[:12 + size]
            if flags & (1 << 63):
                self.config += pkt
                continue
            key = bool(flags & (1 << 62))
            if self.config:
                pkt, self.config = self.config + pkt, b""
            out.append((key, pkt))
        return out


class LiveStartError(AdbError):
    def __init__(self, msg: str, output: str = "") -> None:
        super().__init__(msg)
        self.output = output


def _connect_stream(port: int, stop: threading.Event, server: subprocess.Popen, wait_s: float = 15.0):
    """Connect to the forwarded tunnel and wait for the first video bytes.
    Until the server listens, adb accepts and closes AT ONCE (recv -> b""): reconnect. Once connected, STAY connected
    while the TV's encoder starts (it can take seconds) - the server takes only one video connection, so hanging up
    on a slow first frame would kill it (the 0.27.3 bug)."""
    import socket
    end = time.monotonic() + wait_s
    while time.monotonic() < end and not stop.is_set():
        if server.poll() is not None:
            return None, b""
        so = socket.socket()
        so.settimeout(1.0)
        try:
            so.connect(("127.0.0.1", port))
        except OSError:
            so.close()
            time.sleep(0.15)
            continue
        while time.monotonic() < end and not stop.is_set():
            try:
                first = so.recv(65536)
            except socket.timeout:
                if server.poll() is not None:
                    so.close()
                    return None, b""
                continue                                   # connected: the encoder is still starting
            except OSError:
                first = b""
            if first:
                so.settimeout(None)
                return so, first
            break                                          # closed straight away: the server is not listening yet
        so.close()
        time.sleep(0.15)
    return None, b""


class AnnexBFrames:
    """Splits a raw H.264 (Annex B) byte stream into whole frames. A frame starts at a picture slice whose
    first_mb_in_slice is 0; parameter sets / SEI / delimiters go with the frame that follows them."""

    def __init__(self) -> None:
        self.buf = bytearray()
        self.cur = bytearray()
        self.cur_has_vcl = False
        self.cur_idr = False
        self.pre = bytearray()            # non-picture NAL units waiting for the next frame

    @staticmethod
    def _starts(b: bytes) -> List[int]:
        out, i = [], 0
        while True:
            j = b.find(b"\x00\x00\x01", i)
            if j < 0:
                return out
            out.append(j - 1 if j > 0 and b[j - 1] == 0 else j)
            i = j + 3

    def feed(self, data: bytes) -> List[Tuple[bool, bytes]]:
        self.buf += data
        starts = self._starts(bytes(self.buf))
        frames: List[Tuple[bool, bytes]] = []
        if len(starts) < 2:
            return frames
        for a, b in zip(starts, starts[1:]):
            self._nal(bytes(self.buf[a:b]), frames)
        del self.buf[:starts[-1]]
        return frames

    def _nal(self, nal: bytes, frames: List[Tuple[bool, bytes]]) -> None:
        k = nal.find(b"\x00\x00\x01") + 3
        if k >= len(nal):
            return
        t = nal[k] & 0x1F
        if t in (1, 5):
            first_mb_zero = k + 1 < len(nal) and (nal[k + 1] & 0x80) != 0
            if first_mb_zero and self.cur_has_vcl:
                frames.append((self.cur_idr, bytes(self.cur)))
                self.cur, self.cur_has_vcl, self.cur_idr = bytearray(), False, False
            if not self.cur_has_vcl and self.pre:
                self.cur += self.pre
                self.pre = bytearray()
            self.cur += nal
            self.cur_has_vcl = True
            self.cur_idr = self.cur_idr or t == 5
        else:
            if self.cur_has_vcl:           # a parameter set / SEI after a picture belongs to the NEXT frame
                frames.append((self.cur_idr, bytes(self.cur)))
                self.cur, self.cur_has_vcl, self.cur_idr = bytearray(), False, False
            self.pre += nal


class LiveQueue:
    """Frames waiting for the decoder. Stays LIVE: when frames wait longer than `max_wait` seconds, everything
    before the newest full picture (IDR) is skipped - the frames after it build on it and are kept. With the TV
    sending a full picture every second, the delay can never build up beyond about a second."""

    def __init__(self, max_wait: float = 0.35) -> None:
        self.q: "collections.deque[Tuple[float, bool, bytes]]" = collections.deque()
        self.cv = threading.Condition()
        self.max_wait = max_wait
        self.skipped = 0
        self.closed = False

    def put(self, idr: bool, data: bytes, now: Optional[float] = None) -> None:
        with self.cv:
            self.q.append((time.monotonic() if now is None else now, idr, data))
            self.cv.notify()

    def close(self) -> None:
        with self.cv:
            self.closed = True
            self.cv.notify_all()

    def get(self, now: Optional[float] = None, timeout: float = 1.0) -> Optional[bytes]:
        with self.cv:
            end = time.monotonic() + timeout
            while not self.q and not self.closed:
                left = end - time.monotonic()
                if left <= 0:
                    return None
                self.cv.wait(left)
            if not self.q:
                return None
            t = time.monotonic() if now is None else now
            if t - self.q[0][0] > self.max_wait:            # behind: jump to the newest full picture, if one is waiting
                last_idr = max((i for i, (_ts, idr, _d) in enumerate(self.q) if idr), default=0)
                for _ in range(last_idr):                   # (frames after it are kept: they build on it)
                    self.q.popleft()
                    self.skipped += 1
            return self.q.popleft()[2]


def iter_live_scrcpy(device: Dict[str, Any], width: int, stop: threading.Event, keep: Callable[[], bool] = lambda: True,
                     expanded: bool = False, max_fps: int = 30, variant: str = "args",
                     stats: Optional[Dict[str, Any]] = None, profile: Optional[str] = None,
                     small: bool = False) -> Iterator[bytes]:
    """Live JPEG frames through scrcpy's server: steady, low latency. Raises AdbError when it cannot start."""
    import random
    adb, ff, srv = find_adb(), nv.find_ffmpeg(), scrcpy_server()
    if not adb or not ff or not srv:
        raise AdbError("SCRCPY SERVER NOT AVAILABLE")
    jar, version = srv
    serial = serial_for(device)
    if _pushed.get(serial) == version:                    # make sure it is really still there (cheap)
        try:
            chk = run(["-s", serial, "shell", "ls", SCRCPY_REMOTE], timeout=8)
            if "No such file" in ((chk.stdout or "") + (chk.stderr or "")) or chk.returncode != 0:
                _pushed.pop(serial, None)
        except AdbError:
            _pushed.pop(serial, None)
    if _pushed.get(serial) != version:
        r = run(["-s", serial, "push", jar, SCRCPY_REMOTE], timeout=30)
        if r.returncode != 0:
            raise AdbError(f"COULD NOT COPY THE SCREEN SERVER TO THE TV: {((r.stderr or r.stdout or '').strip().splitlines() or ['?'])[-1][:120]}")
        _pushed[serial] = version
    scid = f"{random.randint(1, 0x7FFFFFFF):08x}"
    port = _free_port()
    fr = run(["-s", serial, "forward", f"tcp:{port}", f"localabstract:scrcpy_{scid}"], timeout=10)
    if fr.returncode != 0:
        raise AdbError("COULD NOT OPEN THE SCREEN TUNNEL TO THE TV")
    # encode at the size that is shown: the big view is 1280 wide, tiles 640 (less to send, decode and convert)
    max_size, bitrate = (1280, 6_000_000) if expanded else (960, 2_500_000)
    if small:
        max_size, bitrate = (640, 1_500_000)
    if profile is None:
        profile = (device_pairing(int(device["id"])) or {}).get("live_profile") or "tuned"
        if profile not in ENCODER_PROFILES:
            profile = "tuned"
    env = adb_env()
    # stdin stays OPEN (a pipe we never write to): an input that ends at once can end the remote session
    server = subprocess.Popen(scrcpy_commands(adb, serial, version, scid, max_size, max_fps, bitrate, variant, profile),
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.PIPE, env=env, **NO_WINDOW)
    srv_out: List[bytes] = []

    def read_out() -> None:
        try:
            for line in iter(server.stdout.readline, b""):
                if sum(len(x) for x in srv_out) < 20000:
                    srv_out.append(line)
        except (OSError, ValueError):
            pass
    threading.Thread(target=read_out, daemon=True).start()
    dec_cmd = [ff, "-hide_banner", "-loglevel", "error", "-fflags", "+discardcorrupt", "-flags", "low_delay", "-threads", "1",
               "-probesize", "32768", "-analyzeduration", "0", "-f", "h264", "-i", "-", "-an", "-vf", f"scale={int(width)}:-2",
               "-fps_mode", "passthrough", "-flush_packets", "1", "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "5", "-"]
    so = dec = None
    try:
        so, first = _connect_stream(port, stop, server)
        if so is None:
            if stop.is_set():
                return
            try:
                server.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
            time.sleep(0.3)
            why = b"".join(srv_out).decode("utf-8", "replace").strip()
            _pushed.pop(serial, None)
            raise LiveStartError("THE SCREEN SERVER DID NOT START ON THE TV" + (f" ({why.splitlines()[-1][:140]})" if why else ""), why)
        dec = subprocess.Popen(dec_cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **NO_WINDOW)

        splitter = FramedPackets() if variant == "framed" else AnnexBFrames()
        live = LiveQueue()

        def reader() -> None:          # the TV's stream is read AT ONCE, so nothing waits in the network buffers
            try:
                for idr, fr in splitter.feed(first):
                    live.put(idr, fr)
                while not stop.is_set():
                    b = so.recv(262144)
                    if not b:
                        break
                    for idr, fr in splitter.feed(b):
                        live.put(idr, fr)
            except ValueError:
                if stats is not None:
                    stats["not_framed"] = True
            except OSError:
                pass
            finally:
                live.close()

        def writer() -> None:          # frames go to the decoder; if they queue up, LiveQueue skips ahead
            try:
                while not stop.is_set():
                    fr = live.get()
                    if fr is None:
                        if live.closed:
                            break
                        continue
                    dec.stdin.write(fr + AUD)      # the delimiter makes the decoder finish this frame NOW, not when the next arrives
                    dec.stdin.flush()
            except (OSError, ValueError):
                pass
            finally:
                try:
                    dec.stdin.close()
                except OSError:
                    pass
        threading.Thread(target=reader, daemon=True).start()
        threading.Thread(target=writer, daemon=True).start()
        if stats is not None:
            stats["queue"] = live
        # the decoder's pictures are read continuously and only the NEWEST is handed on (as the Apple TV decoder
        # does), so nothing queues between the decoder and the screen either
        newest: Dict[str, Any] = {"jpg": None, "n": 0, "done": False}
        cv = threading.Condition()

        def out_reader() -> None:
            buf = bytearray()
            try:
                while True:
                    chunk = dec.stdout.read1(65536) if hasattr(dec.stdout, "read1") else dec.stdout.read(65536)
                    if not chunk:
                        break
                    buf += chunk
                    while True:
                        a = buf.find(nv.SOI)
                        b = buf.find(nv.EOI, a + 2) if a >= 0 else -1
                        if a < 0 or b < 0:
                            break
                        with cv:
                            newest["jpg"] = bytes(buf[a:b + 2])
                            newest["n"] += 1
                            cv.notify()
                        del buf[:b + 2]
            except (OSError, ValueError):
                pass
            finally:
                with cv:
                    newest["done"] = True
                    cv.notify()
        threading.Thread(target=out_reader, daemon=True).start()
        seen = 0
        while not stop.is_set() and keep():
            with cv:
                while newest["n"] == seen and not newest["done"] and not stop.is_set():
                    cv.wait(0.5)
                if newest["n"] == seen:
                    if newest["done"]:
                        break
                    continue
                if stats is not None:
                    stats["skipped_out"] = stats.get("skipped_out", 0) + (newest["n"] - seen - 1)
                seen, jpg = newest["n"], newest["jpg"]
            yield jpg
    finally:
        if so is not None:
            try:
                so.close()
            except OSError:
                pass
        try:
            server.stdin.close()
        except OSError:
            pass
        for p in (dec, server):
            if p is not None and p.poll() is None:
                p.kill()
            if p is not None:
                try:
                    p.wait(timeout=3)
                except Exception:  # noqa: BLE001
                    pass
        try:
            run(["-s", serial, "forward", "--remove", f"tcp:{port}"], timeout=5)
        except AdbError:
            pass


def tv_log(serial: str, lines: int = 400) -> str:
    """The TV's recent system log lines about the screen server (why Android aborted it)."""
    try:
        r = run(["-s", serial, "logcat", "-d", "-t", str(lines)], timeout=15)
    except AdbError as exc:
        return f"(could not read the TV log: {exc})"
    keep = re.compile(r"app_process|scrcpy|AndroidRuntime|DEBUG\s*:|libc\s*:|Abort|FATAL|SIGABRT|art\s*:|dex2oat|linker", re.I)
    out = [ln for ln in (r.stdout or "").splitlines() if keep.search(ln)]
    return "\n".join(out[-60:]) or "(nothing about the screen server in the TV log)"


def _variant_order(device: Dict[str, Any]) -> List[str]:
    good = (device_pairing(int(device["id"])) or {}).get("live_variant")
    return ([good] if good in LIVE_VARIANTS else []) + [v for v in LIVE_VARIANTS if v != good]


def iter_live_best(device: Dict[str, Any], fps: float, width: int, stop: threading.Event,
                   keep: Callable[[], bool] = lambda: True, expanded: bool = False,
                   on_restart: Optional[Callable[[int], None]] = None, on_method: Optional[Callable[[str], None]] = None) -> Iterator[bytes]:
    """scrcpy's server when it is bundled and starts (each start method tried in turn, the one that works is
    remembered for this TV); Android's screenrecord otherwise. A scrcpy stream that ends is started again."""
    max_fps = 30 if expanded else int(max(10, min(30, fps * 2)))
    if scrcpy_server():
        order = _variant_order(device)
        variant: Optional[str] = None
        errors: List[str] = []
        if on_method:
            on_method("scrcpy")
        for v in order:
            if stop.is_set() or not keep():
                return
            got = 0
            try:
                for f in iter_live_scrcpy(device, width, stop, keep, expanded, max_fps, v):
                    if got == 0:
                        variant = v
                        if (device_pairing(int(device["id"])) or {}).get("live_variant") != v:
                            _remember(int(device["id"]), live_variant=v)
                    got += 1
                    yield f
            except AdbError as exc:
                if got:
                    raise
                errors.append(f"{v}: {exc}")
                log.warning("scrcpy start method '%s' failed: %s %s", v, exc, getattr(exc, "output", "")[-600:])
                continue
            if got == 0 and not stop.is_set() and keep():      # connected but no picture came: try the next method
                errors.append(f"{v}: NO PICTURE")
                log.warning("scrcpy start method '%s' gave no picture", v)
                continue
            break
        if variant:
            runs = 1
            while not stop.is_set() and keep():
                stop.wait(1.0)
                if stop.is_set() or not keep():
                    return
                runs += 1
                if on_restart:
                    on_restart(runs)
                got, t0 = 0, time.monotonic()
                for f in iter_live_scrcpy(device, width, stop, keep, expanded, max_fps, variant):
                    got += 1
                    yield f
                if got == 0 and time.monotonic() - t0 < 5:
                    raise AdbError("THE TV STOPPED SENDING ITS SCREEN")
            return
        if stop.is_set() or not keep():
            return
        try:
            tail = tv_log(serial_for(device))
            log.warning("google tv %s: every scrcpy start method failed (%s). TV log:\n%s", device.get("id"), "; ".join(errors), tail)
        except AdbError:
            pass
        if on_method:
            on_method("screenrecord:" + (errors[-1].split(": ", 1)[-1] if errors else "SCREEN SERVER FAILED")[:150]
                      + " - USE SCREEN SETUP > LIVE TEST")
    elif on_method:
        on_method("screenrecord:SCRCPY SERVER IS NOT IN THIS INSTALL")
    yield from iter_live(device, fps, width, stop, keep, expanded, on_restart)


def _tiny_gray(ff: str, data: bytes, fmt: str, count: int) -> List[bytes]:
    """Images -> 32x18 greyscale thumbnails (one FFmpeg run for a whole batch)."""
    r = subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-f", "image2pipe", "-c:v", fmt, "-i", "-",
                        "-vf", "scale=32:18:flags=area,format=gray", "-f", "rawvideo", "-"],
                       input=data, capture_output=True, timeout=60, check=False, **NO_WINDOW)
    raw = r.stdout or b""
    return [raw[i * 576:(i + 1) * 576] for i in range(min(count, len(raw) // 576))]


def match_delay(ff: str, t_cap: float, frames: List[Tuple[float, bytes]], png: bytes) -> Tuple[Optional[float], Optional[str]]:
    """When did the picture in `png` (taken on the TV at t_cap) arrive among the live `frames` [(arrival, jpeg)]?"""
    cand = [(t, f) for t, f in frames if t >= t_cap - 0.5]
    thumbs = _tiny_gray(ff, b"".join(f for _t, f in cand), "mjpeg", len(cand))
    ref = (_tiny_gray(ff, png, "png", 1) or [b""])[0]
    if not thumbs or len(ref) != 576:
        return None, "COULD NOT COMPARE THE PICTURES"
    sads = [sum(abs(a - b) for a, b in zip(ref, th)) for th in thumbs]
    best = min(range(len(sads)), key=sads.__getitem__)
    median = sorted(sads)[len(sads) // 2]
    if median == 0 or sads[best] > 0.6 * median:
        return None, "THE SCREEN IS TOO STILL TO TIME - PLAY LIVE TV OR A VIDEO AND RUN IT AGAIN"
    return round(max(0.0, cand[best][0] - t_cap), 2), None


def measure_delay(device: Dict[str, Any], variant: str, profile: str, watch_s: float = 7.0) -> Dict[str, Any]:
    """The REAL delay on this TV: a still taken on the TV itself (adb screencap = what is on screen at that moment)
    is matched against the live stream; the delay is when that picture arrived in the stream. Needs something
    moving on screen (live TV or a video) - a still menu cannot be timed."""
    ff = nv.find_ffmpeg()
    serial = serial_for(device)
    stop = threading.Event()
    frames: List[Tuple[float, bytes]] = []
    out: Dict[str, Any] = {"method": variant, "encoder": profile}
    stats: Dict[str, Any] = {}
    t_cap: Optional[float] = None
    png: Optional[bytes] = None
    t0 = time.monotonic()

    def shoot() -> None:
        nonlocal t_cap, png
        t_cap = time.monotonic()
        try:
            r = run(["-s", serial, "exec-out", "screencap", "-p"], timeout=15, binary=True)
            png = r.stdout if (r.stdout or b"").startswith(b"\x89PNG") else None
        except AdbError:
            png = None
    shooter: Optional[threading.Thread] = None
    try:
        for f in iter_live_scrcpy(device, 320, stop, lambda: True, False, 30, variant, stats, profile, small=True):
            now = time.monotonic()
            frames.append((now, f))
            if shooter is None and now - t0 > 3.0 and len(frames) > 3:      # let the stream settle first
                shooter = threading.Thread(target=shoot, daemon=True)
                shooter.start()
            if t_cap is not None and now - t_cap > watch_s:
                break
            if now - t0 > watch_s + 12:
                break
    except AdbError as exc:
        out.update(ok=False, error=str(exc))
        return out
    finally:
        stop.set()
    if shooter is not None:
        shooter.join(timeout=15)
    out["pictures"] = len(frames)
    span = (frames[-1][0] - frames[0][0]) if len(frames) > 1 else 0
    out["fps"] = round((len(frames) - 1) / span, 1) if span > 0 else 0
    if stats.get("not_framed"):
        out.update(ok=False, error="THE SERVER DID NOT SEND A FRAMED STREAM")
        return out
    if not frames or png is None or t_cap is None or not ff:
        out.update(ok=bool(frames), delay_s=None, note="COULD NOT TAKE A STILL ON THE TV TO TIME AGAINST")
        return out
    delay, note = match_delay(ff, t_cap, frames, png)
    out.update(ok=True, delay_s=delay, **({"note": note} if note else {}))
    return out


def tune_live(device: Dict[str, Any], variant: str) -> Dict[str, Any]:
    """Time each encoder profile on this TV and keep the quickest (with something moving on screen)."""
    results = [measure_delay(device, variant, p) for p in ENCODER_PROFILES]
    timed = [r for r in results if r.get("ok") and r.get("delay_s") is not None]
    best = min(timed, key=lambda r: r["delay_s"]) if timed else None
    if best:
        _remember(int(device["id"]), live_profile=best["encoder"])
    return {"timings": results, "chosen": best["encoder"] if best else None,
            "delay_s": best["delay_s"] if best else None}


def live_test(device: Dict[str, Any]) -> Dict[str, Any]:
    """Screen setup > Live test: every scrcpy start method in turn, with its output, plus the facts and TV log
    needed to tell why a TV refuses. Nothing is changed on the TV except the temporary server file."""
    out: Dict[str, Any] = {"adb": adb_status(), "server": None, "attempts": []}
    srv = scrcpy_server()
    out["server"] = {"version": srv[1], "bytes": os.path.getsize(srv[0])} if srv else None
    serial = serial_for(device)
    out["serial"] = serial
    for prop in ("ro.product.model", "ro.build.version.release", "ro.build.version.sdk", "ro.build.fingerprint"):
        try:
            out[prop] = (run(["-s", serial, "shell", "getprop", prop], timeout=8).stdout or "").strip()
        except AdbError:
            out[prop] = None
    if not srv:
        out["result"] = "THE SCRCPY SERVER IS NOT IN THIS INSTALL"
        return out
    _pushed.pop(serial, None)
    for v in LIVE_VARIANTS:
        stop = threading.Event()
        t0 = time.monotonic()
        rec: Dict[str, Any] = {"method": v}
        try:
            n = 0
            for _f in iter_live_scrcpy(device, 320, stop, lambda: True, False, 15, v):
                n += 1
                if n == 1:
                    rec["first_picture_s"] = round(time.monotonic() - t0, 2)
                if time.monotonic() - t0 > rec["first_picture_s"] + 3:
                    break
            stop.set()
            span = time.monotonic() - t0 - rec.get("first_picture_s", 0)
            rec.update(ok=n > 0, pictures=n, fps=round((n - 1) / span, 1) if n > 1 and span > 0 else 0)
        except AdbError as exc:
            stop.set()
            rec.update(ok=False, error=str(exc), output=getattr(exc, "output", "")[-3000:])
        out["attempts"].append(rec)
        try:
            jar = run(["-s", serial, "shell", "ls", "-l", SCRCPY_REMOTE], timeout=8)
            rec["file_on_tv"] = (jar.stdout or jar.stderr or "").strip()
        except AdbError:
            pass
        if rec.get("ok"):
            _remember(int(device["id"]), live_variant=v)
            break
    ok = next((a for a in out["attempts"] if a.get("ok")), None)
    if not ok:
        out["result"] = "THE SCREEN SERVER DID NOT START"
        out["tv_log"] = tv_log(serial)
        return out
    out["delay"] = tune_live(device, ok["method"])
    d = out["delay"]
    if d["chosen"]:
        out["result"] = (f"WORKS ({ok['method']}, first picture in {ok['first_picture_s']} s). Delay behind the TV: "
                         f"{d['delay_s']} s with the '{d['chosen']}' encoder - now used for this TV")
    else:
        why = next((t.get("note") or t.get("error") for t in d["timings"] if t.get("note") or t.get("error")), "")
        out["result"] = f"WORKS ({ok['method']}, first picture in {ok['first_picture_s']} s). Delay not measured: {why}"
    return out


# ------------------------------------------------------------------------- typing over ADB (0.27.10) --------
# The Remote v2 keyboard only works while the TV offers its text field to the remote; on the Streamer it stopped
# delivering anything (every method, Google's own included). A Google TV set up for screen view already has an ADB
# link, and Android's own `input` command types into whatever field has focus, like a USB keyboard - it does not
# depend on the TV's remote-keyboard link at all. One shell is kept open per TV, so a batch of letters arrives
# without starting a new command each time. Android's `input text` takes plain ASCII only: anything else falls
# back to the Remote v2 keyboard. Text is never logged - only its length.
KEY_DEL, KEY_ENTER, KEY_CTRL_LEFT, KEY_A, KEY_MOVE_END, KEY_FORWARD_DEL = 67, 66, 113, 29, 123, 112
KEY_APOSTROPHE, KEY_SHIFT_LEFT = 75, 59
CLEAR_PRESSES = 120
_typers: Dict[str, "AdbTyper"] = {}
_typers_lock = threading.Lock()


def adb_typeable(text: str) -> bool:
    """Android's `input text` handles printable ASCII (plus the space)."""
    return bool(text) and all(32 <= ord(c) < 127 for c in text)


def input_text_arg(text: str) -> str:
    """One shell-safe argument for `input text`: spaces become %s (Android's `input text` turns %s into a space and
    leaves any other % as it is), and the whole thing is single-quoted so the shell leaves every other character
    alone."""
    t = text.replace(" ", "%s")
    return "'" + t.replace("'", "'\\''") + "'"


class AdbTyper:
    """A long-lived `adb shell` for one TV; commands are written to it, one per line."""

    def __init__(self, serial: str) -> None:
        self.serial = serial
        self.proc: Optional[subprocess.Popen] = None
        self.lock = threading.Lock()

    def _ensure(self) -> subprocess.Popen:
        if self.proc is None or self.proc.poll() is not None:
            adb = find_adb()
            if not adb:
                raise AdbError("ADB IS NOT INSTALLED ON THIS COMPUTER")
            self.proc = subprocess.Popen([adb, "-s", self.serial, "shell"], stdin=subprocess.PIPE,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                         env=adb_env(), **NO_WINDOW)
        return self.proc

    def send(self, line: str) -> None:
        with self.lock:
            for attempt in (1, 2):
                p = self._ensure()
                try:
                    p.stdin.write((line + "\n").encode("ascii"))
                    p.stdin.flush()
                    return
                except (OSError, ValueError):
                    self.close()
                    if attempt == 2:
                        raise AdbError("THE TV CLOSED THE TYPING LINK (ADB) - CHECK IT IS STILL CONNECTED")

    def close(self) -> None:
        p, self.proc = self.proc, None
        if p is not None:
            try:
                p.stdin.close()
            except OSError:
                pass
            if p.poll() is None:
                p.kill()


def typer_for(device: Dict[str, Any]) -> AdbTyper:
    serial = serial_for(device)
    with _typers_lock:
        t = _typers.get(serial)
        if t is None:
            t = _typers[serial] = AdbTyper(serial)
        return t


def typing_commands(text: str) -> List[str]:
    """Shell lines that type `text`. Android's `input text` finds each character in the TV's virtual keyboard map and
    types NOTHING when one is missing - on the Streamer the apostrophe and double quote are missing, so "it's"
    vanished whole (0.27.11). Those two are sent as real key presses instead (apostrophe key; Shift + apostrophe),
    the rest as `input text` in between."""
    out: List[str] = []
    run = ""
    for ch in text:
        if ch in "'\"":
            if run:
                out.append("input text " + input_text_arg(run))
                run = ""
            out.append(f"input keyevent {KEY_APOSTROPHE}" if ch == "'" else f"input keycombination {KEY_SHIFT_LEFT} {KEY_APOSTROPHE}")
        else:
            run += ch
    if run:
        out.append("input text " + input_text_arg(run))
    return out


PACKAGE_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9_]*(\.[a-zA-Z0-9_]+)+")   # e.g. com.netflix.ninja
# TV apps register a LEANBACK launcher activity; sideloaded phone apps a normal one. Try the TV one first.
LAUNCH_CATEGORIES = ("android.intent.category.LEANBACK_LAUNCHER", "android.intent.category.LAUNCHER")


def launch_app(device: Dict[str, Any], app_id: str) -> None:
    """Open an app on a Google TV over ADB. `app_id` is either a package name (com.netflix.ninja) or a deep link
    (https://…, scheme://…). Raises AdbError with a plain reason if it cannot be opened.

    The Android TV Remote v2 "launch" sends a link for the TV to open, so a bare package name (which is what most of
    the app ids are) opens nothing. ADB launches a package by its own launcher activity with `monkey`, so we do not
    need to know the activity; a deep link is opened with `am start … VIEW`."""
    app_id = (app_id or "").strip()
    serial = serial_for(device)
    if "://" in app_id:
        if len(app_id) > 400 or any(c in app_id for c in " \t\r\n\"'"):
            raise AdbError("NOT A VALID APP LINK")
        r = run(["-s", serial, "shell", "am", "start", "-a", "android.intent.action.VIEW", "-d", app_id], timeout=15)
        out = (r.stdout or "") + (r.stderr or "")
        if "Error:" in out or "Exception" in out or "does not exist" in out:
            raise AdbError("THE TV COULD NOT OPEN THAT APP")
        return
    if not PACKAGE_RE.fullmatch(app_id):
        raise AdbError("NOT A VALID APPLICATION ID")
    last = ""
    for category in LAUNCH_CATEGORIES:
        r = run(["-s", serial, "shell", "monkey", "-p", app_id, "-c", category, "1"], timeout=15)
        out = (r.stdout or "") + (r.stderr or "")
        if "Events injected: 1" in out:
            return
        last = out
        if "No activities found" not in out and "monkey aborted" not in out and "Error:" not in out:
            return                                    # older monkey builds print less but still launched
    if "not found" in last.lower() or "No activities found" in last or "monkey aborted" in last:
        raise AdbError("THAT APP IS NOT INSTALLED ON THIS GOOGLE TV")
    raise AdbError("THE TV DID NOT OPEN THAT APP")


def type_text(device: Dict[str, Any], text: str) -> None:
    if not adb_typeable(text):
        raise AdbError("NOT PLAIN TEXT")
    t = typer_for(device)
    for line in typing_commands(text):
        t.send(line)


def press_keys(device: Dict[str, Any], keycode: int, count: int = 1) -> None:
    count = max(1, min(int(count), 50))
    typer_for(device).send("input keyevent " + " ".join([str(int(keycode))] * count))


def clear_field(device: Dict[str, Any]) -> None:
    """Empty the open text box: jump to the end of its text, then Delete until it is empty. (0.27.10 used Ctrl+A,
    which many TV text boxes do not support - the Streamer's did nothing.) Works in any box; one shell line."""
    typer_for(device).send(f"input keyevent {KEY_MOVE_END} " + " ".join([str(KEY_DEL)] * CLEAR_PRESSES))


def can_type(device: Dict[str, Any]) -> bool:
    """A Google TV whose screen view is set up (paired over ADB). Cheap: no network traffic."""
    return (device.get("provider") == "ANDROID_TV" and bool(find_adb())
            and bool((device_pairing(int(device["id"])) or {}).get("paired_at")))


def stop_typers() -> None:
    with _typers_lock:
        for t in _typers.values():
            t.close()
        _typers.clear()
