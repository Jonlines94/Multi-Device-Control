"""Apple TV live screen through the Apple TV Screen Bridge (0.18.0).

PROVEN ON HARDWARE (Apple TV 4K, tvOS 27.2.1, across VLANs, from a Mac on Wi-Fi): pairing by IP with the PIN,
Apple's tvOS developer image from Xcode 27, screenshots, and live HEVC video at ~56 fps while moving.

The work is done by a SEPARATE helper program, `atv-screen-bridge` (tools/atv_screen_bridge, GPL-3.0 because it
bundles pymobiledevice3). This module never imports it: it starts it as a child process and exchanges one JSON
object per line over stdin / stdout. One helper process serves one Apple TV.

    pair   once per Apple TV: the helper finds the pairing port and asks for the PIN the Apple TV shows
    snap   the Screen Wall: a small JPEG still every few seconds (frames arrive base64 - never written to disk)
    video  the expanded view: the live picture, decoded by the helper and sent as JPEG frames (tvOS 27+). The
           controller re-serves them as MJPEG, which every window can show (no browser video codec needed)
    live   fallback only: the helper's own browser viewer at http://127.0.0.1:<port>/ (needs HEVC in the browser)

Apple's tvOS developer image must be on the Apple TV for pictures; it goes away when the Apple TV restarts and the
helper puts it back from the tvOS_DDI folder chosen once (DATA_DIR/atv_bridge.json). Protected video stays black.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import plistlib
import queue
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from app import config

log = logging.getLogger("atvfc.atv_bridge")
HELPER_NAME = "atv-screen-bridge"
MIN_DDI_MAJOR = 27            # screen capture / live video arrived with the Xcode 27 images
SNAP_INTERVAL_S = 15.0        # wall stills: a 4K screenshot is 9-23 MB over the network, so not too often
SNAP_WIDTH = 640
VIDEO_FPS = 15.0              # expanded view: decoded frames per second at most
VIDEO_WIDTH = 1280
TILE_WIDTH = 640              # live wall tiles
TILE_REQUEST_SIZE = (1280, 720)   # asked of the Apple TV for live tiles (falls back to its normal size)
DEFAULT_WALL = {"wall_live": True, "max_live_tiles": 9, "tile_fps": 6.0, "request_small": True}


class BridgeError(Exception):
    """A user-facing reason (already worded for the operator)."""


# ------------------------------------------------------------------------------------------- helper program
def helper_command() -> Optional[List[str]]:
    """How to start the helper: the bundled program, or (development) `python bridge.py` via ATVFC_BRIDGE_PY."""
    env = os.environ.get("ATVFC_BRIDGE")
    if env and Path(env).is_file():
        return [env]
    dev = os.environ.get("ATVFC_BRIDGE_PY")
    if dev:
        script = Path(__file__).resolve().parents[2] / "tools" / "atv_screen_bridge" / "bridge.py"
        return [dev, str(script)] if script.is_file() else None
    exe = HELPER_NAME + (".exe" if sys.platform == "win32" else "")
    places = []
    base = getattr(sys, "_MEIPASS", None)
    if base:
        places.append(Path(base) / HELPER_NAME / exe)
    places.append(Path(sys.executable).resolve().parent / HELPER_NAME / exe)            # Windows: next to the EXE
    places.append(Path(sys.executable).resolve().parent.parent / "Resources" / HELPER_NAME / exe)   # Mac .app
    places.append(Path(__file__).resolve().parents[2] / "tools" / "atv_screen_bridge" / "dist" / HELPER_NAME / exe)
    for p in places:
        if p.is_file() and (sys.platform == "win32" or os.access(p, os.X_OK)):
            return [str(p)]
    return None


def available() -> Tuple[bool, str]:
    if helper_command() is None:
        return False, "THE APPLE TV SCREEN BRIDGE IS MISSING FROM THIS INSTALL - REINSTALL THE CONTROLLER"
    return True, ""


def _spawn(args: List[str], log_name: str) -> subprocess.Popen:
    cmd = helper_command()
    if cmd is None:
        raise BridgeError(available()[1])
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    flags = 0x08000000 if sys.platform == "win32" else 0        # CREATE_NO_WINDOW: never a console window
    env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
    return subprocess.Popen([*cmd, *args, "--log", str(config.LOG_DIR / log_name)], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                            bufsize=1, creationflags=flags, env=env)


def _reader(proc: subprocess.Popen, q: "queue.Queue[Optional[Dict[str, Any]]]") -> threading.Thread:
    def run() -> None:
        try:
            for line in proc.stdout:  # type: ignore[union-attr]
                line = line.strip()
                if line.startswith("{"):
                    try:
                        q.put(json.loads(line))
                    except ValueError:
                        pass
        except Exception:  # noqa: BLE001
            pass
        q.put(None)                                              # end of stream
    t = threading.Thread(target=run, name="bridge-reader", daemon=True)
    t.start()
    return t


def _end(proc: Optional[subprocess.Popen]) -> None:
    if proc is None:
        return
    try:
        if proc.stdin:
            proc.stdin.close()                                   # the helper stops when its stdin closes
    except Exception:  # noqa: BLE001
        pass
    try:
        proc.wait(timeout=4)
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass


# ------------------------------------------------------------------------------------------- settings
_lock = threading.Lock()


def _settings_file() -> Path:
    return config.DATA_DIR / "atv_bridge.json"


def load_settings() -> Dict[str, Any]:
    with _lock:
        try:
            data = json.loads(_settings_file().read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("devices", {})
                return data
        except (OSError, ValueError):
            pass
    return {"ddi_path": "", "devices": {}}


def _save_settings(data: Dict[str, Any]) -> None:
    with _lock:
        f = _settings_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(tmp, f)


def device_pairing(device_id: int) -> Optional[Dict[str, Any]]:
    return load_settings()["devices"].get(str(device_id))


def pairing_replaced(device_id: int) -> bool:
    """Before 0.19.2 every pairing was saved as "unknown": a later pairing of another Apple TV replaced it. The
    newest device holding a shared record keeps it; the others must pair again."""
    devs = load_settings()["devices"]
    mine = devs.get(str(device_id)) or {}
    rec = mine.get("record")
    if not rec:
        return False
    sharers = [(v.get("paired_at") or "", k) for k, v in devs.items() if v.get("record") == rec]
    return len(sharers) > 1 and max(sharers)[1] != str(device_id)


def forget_pairing(device_id: int) -> bool:
    data = load_settings()
    gone = data["devices"].pop(str(device_id), None) is not None
    _save_settings(data)
    return gone


def _remember_pairing(device_id: int, record: str, host: str, name: str) -> None:
    data = load_settings()
    data["devices"][str(device_id)] = {"record": record, "host": host, "name": name,
                                       "paired_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    _save_settings(data)


# ------------------------------------------------------------------------------------------- developer image
def _restore_dir(folder: Path) -> Optional[Path]:
    if not folder.is_dir():
        return None
    for c in (folder, folder / "Restore", folder / "tvOS_DDI", folder / "tvOS_DDI" / "Restore"):
        if (c / "BuildManifest.plist").is_file():
            return c
    for m in list(folder.glob("*/BuildManifest.plist")) + list(folder.glob("*/*/BuildManifest.plist")):
        return m.parent
    return None


def ddi_info(path: str) -> Dict[str, Any]:
    """Is this a tvOS developer image new enough for screen capture? Never raises."""
    out: Dict[str, Any] = {"path": path or "", "ok": False, "build": "", "reason": ""}
    if not path:
        out["reason"] = "NO TVOS DEVELOPER IMAGE FOLDER CHOSEN"
        return out
    restore = _restore_dir(Path(path).expanduser())
    if restore is None:
        out["reason"] = "THAT FOLDER HAS NO BuildManifest.plist - CHOOSE THE tvOS_DDI FOLDER"
        return out
    try:
        manifest = plistlib.loads((restore / "BuildManifest.plist").read_bytes())
    except Exception:  # noqa: BLE001
        out["reason"] = "THE BuildManifest.plist COULD NOT BE READ"
        return out
    build = str(manifest.get("ProductBuildVersion") or "")
    ids = manifest.get("BuildIdentities") or []
    tv = any("tvos" in str(i.get("Info", {}).get("DeviceClass", "")).lower()
             or "tvos" in str(i.get("Info", {}).get("Variant", "")).lower() for i in ids)
    out.update(build=build, restore=str(restore))
    m = re.match(r"(\d+)", build)
    if not tv:
        out["reason"] = "THAT IS NOT A TVOS DEVELOPER IMAGE (IT LISTS NO APPLE TV MODELS)"
    elif not m or int(m.group(1)) < MIN_DDI_MAJOR:
        out["reason"] = f"IMAGE {build or '?'} IS TOO OLD - SCREEN CAPTURE NEEDS THE XCODE 27 IMAGE (27xxx) OR LATER"
    else:
        out["ok"] = True
    return out


def ddi_candidates() -> List[Dict[str, Any]]:
    home = Path.home()
    places = [config.DATA_DIR / "tvOS_DDI", home / "Downloads" / "tvOS_DDI", home / "Desktop" / "tvOS_DDI",
              home / "Desktop" / "Apple TV Screen Test" / "tvOS_DDI",
              Path("/Library/Developer/DeveloperDiskImages/tvOS_DDI")]
    return [ddi_info(str(p)) for p in places if p.is_dir()]


def current_ddi() -> Dict[str, Any]:
    chosen = ddi_info(load_settings().get("ddi_path") or "")
    if chosen["ok"]:
        return chosen
    best = next((c for c in ddi_candidates() if c["ok"]), None)     # found one on its own: use it
    return best or chosen


def set_ddi(path: str, import_copy: bool = True) -> Dict[str, Any]:
    info = ddi_info(path)
    if not info["ok"]:
        raise BridgeError(info["reason"])
    restore = Path(info["restore"])
    target = config.DATA_DIR / "tvOS_DDI"
    if import_copy and restore.resolve() != target.resolve() and target.resolve() not in restore.resolve().parents:
        tmp = config.DATA_DIR / "tvOS_DDI.importing"
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.copytree(restore, tmp)          # kept with the controller's data, so cleaning Downloads cannot break it
        shutil.rmtree(target, ignore_errors=True)
        os.replace(tmp, target)
        info = ddi_info(str(target))
    data = load_settings()
    data["ddi_path"] = info["restore"] if info.get("restore") else info["path"]
    _save_settings(data)
    return info


# ------------------------------------------------------------------------------------------- pairing
class PairSession:
    def __init__(self, device: Dict[str, Any]) -> None:
        self.id = uuid.uuid4().hex[:12]
        self.device_id = int(device["id"])
        self.host = str(device.get("ip") or "")
        self.state = "STARTING"          # STARTING SEARCHING NEED_PIN PAIRING PAIRED ERROR
        self.text = ""
        self.name = ""
        self.created = time.time()
        self._proc: Optional[subprocess.Popen] = None

    def start(self) -> None:
        if not self.host:
            raise BridgeError("THIS DEVICE HAS NO IP ADDRESS ON RECORD")
        self._proc = _spawn(["pair", "--host", self.host], f"bridge-pair-{self.device_id}.log")
        q: "queue.Queue[Optional[Dict[str, Any]]]" = queue.Queue()
        _reader(self._proc, q)
        self.state = "SEARCHING"
        threading.Thread(target=self._pump, args=(q,), name=f"bridge-pair-{self.device_id}", daemon=True).start()

    def _pump(self, q: "queue.Queue[Optional[Dict[str, Any]]]") -> None:
        while True:
            ev = q.get()
            if ev is None:
                break
            kind = ev.get("event")
            if kind == "status":
                self.text = str(ev.get("text") or "")
            elif kind == "need_pin":
                self.state, self.text = "NEED_PIN", "TYPE THE PIN SHOWN ON THE APPLE TV"
            elif kind == "paired":
                self.name = str(ev.get("name") or "")
                _remember_pairing(self.device_id, str(ev.get("record")), self.host, self.name)
                self.state, self.text = "PAIRED", "PAIRED"
            elif kind == "error":
                self.state, self.text = "ERROR", str(ev.get("message") or "PAIRING FAILED")
        if self.state not in ("PAIRED", "ERROR"):
            self.state, self.text = "ERROR", self.text or "THE SCREEN BRIDGE STOPPED"
        _end(self._proc)

    def send_pin(self, pin: str) -> None:
        pin = re.sub(r"\D", "", pin or "")
        if not pin:
            raise BridgeError("TYPE THE PIN SHOWN ON THE APPLE TV")
        if self.state != "NEED_PIN" or self._proc is None or self._proc.stdin is None:
            raise BridgeError("THE APPLE TV IS NOT WAITING FOR A PIN")
        self.state, self.text = "PAIRING", "CHECKING THE PIN"
        self._proc.stdin.write(pin + "\n")
        self._proc.stdin.flush()

    def cancel(self) -> None:
        if self.state not in ("PAIRED", "ERROR"):
            self.state, self.text = "ERROR", "PAIRING CANCELLED"
        p = self._proc
        if p is not None and p.poll() is None:
            try:
                p.kill()
            except Exception:  # noqa: BLE001
                pass

    def public(self) -> Dict[str, Any]:
        return {"session": self.id, "device_id": self.device_id, "state": self.state, "text": self.text,
                "name": self.name}


_pairs: Dict[str, PairSession] = {}


def start_pairing(device: Dict[str, Any]) -> PairSession:
    for s in list(_pairs.values()):          # one pairing per device at a time; forget old sessions
        if s.device_id == int(device["id"]) or time.time() - s.created > 900:
            s.cancel()
            _pairs.pop(s.id, None)
    s = PairSession(device)
    s.start()
    _pairs[s.id] = s
    return s


def pairing_session(session_id: str) -> Optional[PairSession]:
    return _pairs.get(session_id)


# ------------------------------------------------------------------------------------------- pictures
def ready(device: Dict[str, Any]) -> Tuple[bool, str]:
    """Can this device give pictures through the bridge right now? (why not, in operator words)"""
    ok, why = available()
    if not ok:
        return False, why
    mine = device_pairing(int(device["id"]))
    if not mine:
        return False, "PAIR THIS APPLE TV FOR SCREEN VIEW (SCREEN SETUP)"
    if pairing_replaced(int(device["id"])):
        return False, "PAIR THIS APPLE TV AGAIN FOR SCREEN VIEW - ITS PAIRING WAS REPLACED (SCREEN SETUP)"
    ddi = current_ddi()
    if not ddi["ok"]:
        return False, ddi["reason"]
    if not device.get("ip"):
        return False, "THIS DEVICE HAS NO IP ADDRESS ON RECORD"
    return True, ""


def _args(device: Dict[str, Any]) -> List[str]:
    p = device_pairing(int(device["id"])) or {}
    return ["--host", str(device.get("ip") or p.get("host") or ""), "--record", str(p.get("record") or ""),
            "--ddi", str(current_ddi().get("restore") or current_ddi().get("path") or "")]


def read_info(host: str, record: str, timeout: float = 45.0) -> Dict[str, Any]:
    """Read an Apple device's OS version, model and name through the bridge `info` command.

    Needs only a pairing - no developer image - so it works for an iPad as well as an Apple TV.
    Returns {"ok": True, "version", "model", "name"} or {"ok": False, "error": <operator message>}."""
    ok, why = available()
    if not ok:
        return {"ok": False, "error": why}
    if not host:
        return {"ok": False, "error": "THIS DEVICE HAS NO IP ADDRESS ON RECORD"}
    if not record:
        return {"ok": False, "error": "THIS DEVICE IS NOT PAIRED YET - PAIR IT FIRST"}
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", str(host)) or "host"
    proc = _spawn(["info", "--host", str(host), "--record", str(record)], f"bridge-info-{safe}.log")
    q: "queue.Queue[Optional[Dict[str, Any]]]" = queue.Queue()
    _reader(proc, q)
    out: Dict[str, Any] = {"ok": False, "error": "THE SCREEN HELPER STOPPED BEFORE IT ANSWERED"}
    deadline = time.time() + timeout
    try:
        while time.time() < deadline:
            try:
                ev = q.get(timeout=0.25)
            except queue.Empty:
                continue
            if ev is None:
                break
            kind = ev.get("event")
            if kind == "connected":
                out = {"ok": True, "version": str(ev.get("tvos") or ""),
                       "model": str(ev.get("model") or ""), "name": str(ev.get("name") or "")}
                break
            if kind == "error":
                out = {"ok": False, "error": str(ev.get("message") or "THE SCREEN HELPER FAILED")}
                break
    finally:
        _end(proc)
    return out


def run_snap(device: Dict[str, Any], publish: Callable[[bytes], None], stop: threading.Event,
             keep_going: Callable[[], bool], interval: float = SNAP_INTERVAL_S, width: int = SNAP_WIDTH,
             on_status: Optional[Callable[[str], None]] = None) -> None:
    """Wall stills until `stop` is set or keep_going() turns False. Raises BridgeError with the helper's reason."""
    proc = _spawn(["snap", *_args(device), "--interval", f"{interval:g}", "--width", str(width)],
                  f"bridge-{device['id']}.log")
    q: "queue.Queue[Optional[Dict[str, Any]]]" = queue.Queue()
    _reader(proc, q)
    try:
        while not stop.is_set() and keep_going():
            try:
                ev = q.get(timeout=0.25)
            except queue.Empty:
                continue
            if ev is None:
                raise BridgeError("THE SCREEN BRIDGE STOPPED")
            kind = ev.get("event")
            if kind == "frame":
                publish(base64.b64decode(ev.get("jpeg") or ""))
            elif kind == "error":
                raise BridgeError(str(ev.get("message") or "THE SCREEN BRIDGE FAILED"))
            elif kind == "status" and on_status:
                on_status(str(ev.get("text") or ""))
    finally:
        _end(proc)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def run_live(device: Dict[str, Any], on_url: Callable[[str], None], stop: threading.Event,
             keep_going: Callable[[], bool], on_status: Optional[Callable[[str], None]] = None) -> None:
    """The expanded view's live picture: the helper serves it on 127.0.0.1 while keep_going() stays True."""
    port = _free_port()
    proc = _spawn(["live", *_args(device), "--port", str(port)], f"bridge-live-{device['id']}.log")
    q: "queue.Queue[Optional[Dict[str, Any]]]" = queue.Queue()
    _reader(proc, q)
    try:
        while not stop.is_set() and keep_going():
            try:
                ev = q.get(timeout=0.25)
            except queue.Empty:
                continue
            if ev is None:
                raise BridgeError("THE LIVE PICTURE STOPPED")
            kind = ev.get("event")
            if kind == "live":
                on_url(str(ev.get("url") or f"http://127.0.0.1:{port}/"))
            elif kind == "error":
                raise BridgeError(str(ev.get("message") or "THE LIVE PICTURE FAILED"))
            elif kind == "status" and on_status:
                on_status(str(ev.get("text") or ""))
    finally:
        _end(proc)


def run_video(device: Dict[str, Any], publish: Callable[[bytes], None], stop: threading.Event,
              keep_going: Callable[[], bool], on_status: Optional[Callable[[str], None]] = None,
              fps: float = VIDEO_FPS, width: int = VIDEO_WIDTH, request_size: Optional[Tuple[int, int]] = None,
              log_tag: str = "video", on_live: Optional[Callable[[Dict[str, Any]], None]] = None,
              on_info: Optional[Callable[[Dict[str, Any]], None]] = None) -> int:
    """Live picture as JPEG frames (decoded by the helper): the expanded view, or a live wall tile (smaller, fewer
    frames). Returns how many frames arrived; raises BridgeError with the helper's reason."""
    extra = ["--request-size", f"{request_size[0]}x{request_size[1]}"] if request_size else []
    proc = _spawn(["video", *_args(device), "--fps", f"{fps:g}", "--width", str(width), *extra],
                  f"bridge-{log_tag}-{device['id']}.log")
    q: "queue.Queue[Optional[Dict[str, Any]]]" = queue.Queue()
    _reader(proc, q)
    frames = 0
    try:
        while not stop.is_set() and keep_going():
            try:
                ev = q.get(timeout=0.25)
            except queue.Empty:
                continue
            if ev is None:
                raise BridgeError("THE LIVE PICTURE STOPPED")
            kind = ev.get("event")
            if kind == "frame":
                publish(base64.b64decode(ev.get("jpeg") or ""))
                frames += 1
            elif kind == "live" and on_live:
                on_live(ev)
            elif kind in ("decoder", "stats") and on_info:
                on_info(ev)
            elif kind == "error":
                raise BridgeError(str(ev.get("message") or "THE LIVE PICTURE FAILED"))
            elif kind == "status" and on_status:
                on_status(str(ev.get("text") or ""))
    finally:
        _end(proc)
    return frames


# ------------------------------------------------------------------------------------------- live wall
MAX_LIVE_TILES = 40          # the setting's ceiling (more than any wall shows): testing to breaking point is allowed
_wall_cache: Dict[str, Any] = {"t": 0.0, "v": None}


def wall_settings() -> Dict[str, Any]:
    now = time.monotonic()
    if _wall_cache["v"] is not None and now - _wall_cache["t"] < 1.0:      # read often by every tile: cache 1 s
        return dict(_wall_cache["v"])
    out = dict(DEFAULT_WALL)
    out.update({k: v for k, v in (load_settings().get("wall") or {}).items() if k in DEFAULT_WALL})
    out["max_live_tiles"] = max(0, min(int(out["max_live_tiles"]), MAX_LIVE_TILES))
    out["tile_fps"] = max(1.0, min(float(out["tile_fps"]), 15.0))
    _wall_cache.update(t=now, v=dict(out))
    return out


def set_wall_settings(**changes: Any) -> Dict[str, Any]:
    data = load_settings()
    wall = dict(data.get("wall") or {})
    wall.update({k: v for k, v in changes.items() if k in DEFAULT_WALL and v is not None})
    data["wall"] = wall
    _save_settings(data)
    _wall_cache["v"] = None          # applies at once: still tiles promote, surplus live tiles step down
    return wall_settings()


_slots_lock = threading.Lock()
_live_tiles: List[int] = []     # in the order they went live: lowering the limit steps the NEWEST ones down first


def take_live_slot(device_id: int) -> bool:
    """A live wall tile may start only while fewer than max_live_tiles are live (the rest show stills)."""
    w = wall_settings()
    with _slots_lock:
        if device_id in _live_tiles:
            return True
        if not w["wall_live"] or len(_live_tiles) >= w["max_live_tiles"]:
            return False
        _live_tiles.append(device_id)
        return True


def keep_live_slot(device_id: int) -> bool:
    """Still within the limit? (False once the limit is lowered below this tile's place, or live tiles are off.)"""
    w = wall_settings()
    with _slots_lock:
        return bool(w["wall_live"]) and device_id in _live_tiles and _live_tiles.index(device_id) < w["max_live_tiles"]


def free_live_slot(device_id: int) -> None:
    with _slots_lock:
        if device_id in _live_tiles:
            _live_tiles.remove(device_id)


def live_slot_free() -> bool:
    w = wall_settings()
    with _slots_lock:
        return bool(w["wall_live"]) and len(_live_tiles) < w["max_live_tiles"]


def live_tiles() -> List[int]:
    with _slots_lock:
        return sorted(_live_tiles)


# ------------------------------------------------------------------------------------------- load readout
def computer_load() -> Dict[str, Any]:
    """This computer's CPU / memory and what the running screen helpers use (0.23.0 load readout).
    Measured, not estimated; empty fields when psutil is not available."""
    out: Dict[str, Any] = {"cpu_percent": None, "memory_percent": None, "cpus": os.cpu_count(),
                           "helpers": {"count": 0, "cpu_percent": None, "memory_mb": None}}
    try:
        import psutil
    except ImportError:
        return out
    out["cpu_percent"] = psutil.cpu_percent(interval=None)        # since the previous call (the readout polls)
    out["memory_percent"] = psutil.virtual_memory().percent
    cpu = mem = 0.0
    n = 0
    me = psutil.Process()
    try:
        kids = me.children(recursive=True)
    except psutil.Error:
        kids = []
    for k in kids:
        try:
            if "bridge" not in " ".join(k.cmdline()[:2]).lower():
                continue
            pct = _cpu_seen.get(k.pid)
            if pct is None:            # psutil needs two samples per process
                _cpu_seen[k.pid] = k
                k.cpu_percent(None)
            else:
                cpu += pct.cpu_percent(None)
            mem += k.memory_info().rss / 1_048_576
            n += 1
        except psutil.Error:
            continue
    for pid in [p for p in _cpu_seen if p not in {k.pid for k in kids}]:
        _cpu_seen.pop(pid, None)
    out["helpers"] = {"count": n, "cpu_percent": round(cpu / max(1, os.cpu_count() or 1), 1), "memory_mb": round(mem)}
    return out


_cpu_seen: Dict[int, Any] = {}


# ------------------------------------------------------------------------------------------- speed test
def hardware_decoder(name: str) -> bool:
    n = (name or "").lower()
    return "videotoolbox" in n or (n.startswith("libav-") and "software" not in n)


def bench(width: int = TILE_WIDTH, fps: float = 6.0, timeout: float = 240) -> Dict[str, Any]:
    """Run the helper's decoding speed test (a 2-second 60 fps 4K clip) and suggest how many live tiles this computer
    can carry. The suggestion is an estimate from the measurement, labelled as such."""
    cmd = helper_command()
    if cmd is None:
        raise BridgeError(available()[1])
    flags = 0x08000000 if sys.platform == "win32" else 0
    try:
        p = subprocess.run([*cmd, "bench", "--width", str(width), "--fps", f"{fps:g}"], capture_output=True, text=True,
                           encoding="utf-8", timeout=timeout, creationflags=flags, check=False)
    except subprocess.TimeoutExpired:
        raise BridgeError("THE SPEED TEST DID NOT FINISH IN TIME") from None
    start: Dict[str, Any] = {}
    results: List[Dict[str, Any]] = []
    for line in (p.stdout or "").splitlines():
        if line.startswith("{"):
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get("event") == "bench_start":
                start = ev
            elif ev.get("event") == "bench":
                results.append(ev)
    ok = [r for r in results if "error" not in r and r.get("decoded")]
    if not ok:
        raise BridgeError("THE SPEED TEST GAVE NO RESULT")
    best = min(ok, key=lambda r: (not hardware_decoder(r["decoder"]), r.get("decode_ms", 999)))
    cpus = int(start.get("cpus") or os.cpu_count() or 4)
    # A live Apple TV sends up to 60 frames a second while the picture moves (almost none while still): assume an
    # average of 30 while moving. Leave 40 % of the computer free for everything else.
    per_stream_ms = float(best.get("decode_ms") or 10) * 30 + float(best.get("convert_ms") or 5) * fps
    hw = hardware_decoder(best["decoder"])
    estimate = int((cpus * 1000 * 0.6) / max(per_stream_ms, 1))
    if hw:
        estimate = max(estimate, 12)       # the decoding itself is on the graphics hardware
    return {"cpus": cpus, "platform": start.get("platform"), "hardware_types": start.get("hw") or [],
            "results": results, "best": best["decoder"], "hardware": hw,
            "suggested_live_tiles": max(1, min(estimate, 40)), "per_stream_ms_per_s": round(per_stream_ms)}
