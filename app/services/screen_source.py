"""ScreenSource: where a screen wall tile gets PICTURES from - and the honest state of each source.

The Screen Wall never fakes a picture. A tile shows only what a ScreenSource genuinely delivers.

  NetworkVideoScreenSource   WORKING (0.12.0). A legitimate network preview (HTTP snapshot, MJPEG, RTSP, HLS, SRT)
                             associated with a device - e.g. the preview output of an AV distribution system.
  AppleLiveScreenSource      PROVEN (0.18.0). Apple TV Screen Bridge helper: wall stills + live view, tvOS 27+.
  AppleTVScreenSource        IMPLEMENTED, NOT PROVEN ON HARDWARE. Opt-in (APPLE_NATIVE): paired RemotePairing tunnel +
                             CoreDevice screenshot, via an EXTERNALLY installed pymobiledevice3 (GPLv3, not bundled).
  GoogleTVScreenSource       no native route compatible with the product rules exists; reports that and why.
  HDMICaptureScreenSource    placeholder for a local capture input (the network source already covers capture
                             devices that publish MJPEG / RTSP).

Which source serves a device is the per-device SCREEN SOURCE mapping (AUTO / APPLE NATIVE / GOOGLE NATIVE /
NETWORK VIDEO / EXTERNAL AV / NONE). AUTO never switches on an unproven route. Protected content (DRM / HDCP /
FairPlay / Widevine / FLAG_SECURE) is never bypassed: a protected region simply arrives black.

    SourceMode          what a source can deliver, best first
    ScreenCapabilities  what THIS source instance genuinely supports right now
    BaseScreenSource    get_capabilities / start / stop / get_snapshot / get_stream_info / get_state
    ScreenStreamManager lifecycle: nothing runs unless a wall (or an expanded tile) is visible
"""
from __future__ import annotations

import logging
import threading
import collections
import time
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Sequence

from app.providers.base import ANDROID_TV, APPLE_TV
from app.services import network_video as nv

log = logging.getLogger("atvfc.screen")


class SourceMode(str, Enum):
    LIVE_STREAM = "LIVE_STREAM"        # continuous video
    SNAPSHOT = "SNAPSHOT"              # periodic still images
    APP_PREVIEW = "APP_PREVIEW"        # a rendering of the app UI the platform itself provides (not artwork)
    METADATA_ONLY = "METADATA_ONLY"    # name / status / current app only
    UNAVAILABLE = "UNAVAILABLE"        # nothing, not even metadata (device unreachable / unsupported)


# best first: the wall picks the best mode a source reports
MODE_ORDER = (SourceMode.LIVE_STREAM, SourceMode.SNAPSHOT, SourceMode.APP_PREVIEW,
              SourceMode.METADATA_ONLY, SourceMode.UNAVAILABLE)


class StreamQuality(str, Enum):
    TILE = "TILE"            # 25 small tiles: low resolution / frame rate / bitrate
    EXPANDED = "EXPANDED"    # one device in the expanded view may ask for more


# Architecture only: the budget a source should respect for each use. Nothing consumes it yet.
QUALITY_PROFILES: Dict[str, Dict[str, int]] = {
    StreamQuality.TILE.value: {"max_width": 320, "max_fps": 5, "max_kbps": 300},
    StreamQuality.EXPANDED.value: {"max_width": 1280, "max_fps": 15, "max_kbps": 3000},
}


@dataclass
class ScreenCapabilities:
    mode: SourceMode = SourceMode.METADATA_ONLY
    live_stream: bool = False
    snapshot: bool = False
    app_preview: bool = False
    metadata: bool = True
    protected_content_blocked: bool = True     # DRM / HDCP content is never bypassed
    reason: str = ""                           # why there is no picture (operator wording)
    source: str = "metadata"                   # which source answered

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["mode"] = self.mode.value
        d["has_picture"] = self.has_picture
        return d

    @property
    def has_picture(self) -> bool:
        return self.live_stream or self.snapshot or self.app_preview


class BaseScreenSource:
    """One source for one device. Implement only what is genuinely supportable; the defaults say "no"."""

    name = "base"

    def __init__(self, device: Dict[str, Any]) -> None:
        self.device = device
        self._running = False
        self._quality = StreamQuality.TILE

    # -- what is possible
    def get_capabilities(self) -> ScreenCapabilities:
        return ScreenCapabilities(mode=SourceMode.UNAVAILABLE, metadata=False, source=self.name,
                                  reason="NO SCREEN SOURCE")

    # -- lifecycle (a no-op for sources without pictures)
    def start(self, quality: StreamQuality = StreamQuality.TILE) -> bool:
        """Begin delivering pictures. Returns True only if something is now actually being delivered."""
        self._quality = quality
        self._running = self.get_capabilities().has_picture
        return self._running

    def stop(self) -> None:
        self._running = False

    # -- pictures: None means "there is no picture" - never a placeholder image
    def get_snapshot(self) -> Optional[bytes]:
        return None

    def get_stream_info(self) -> Optional[Dict[str, Any]]:
        return None

    def latest_frame(self):
        """The newest frame (nv.Frame) or None. Never a placeholder."""
        return None

    def get_state(self) -> Dict[str, Any]:
        caps = self.get_capabilities()
        return {"running": self._running, "mode": caps.mode.value, "quality": self._quality.value,
                "source": self.name}


class MetadataScreenSource(BaseScreenSource):
    """Today's source for every device: no pixels, only what the controller already knows."""

    name = "metadata"
    REASON = "SCREEN PREVIEW NOT AVAILABLE"

    def get_capabilities(self) -> ScreenCapabilities:
        return ScreenCapabilities(mode=SourceMode.METADATA_ONLY, source=self.name, reason=self.REASON)


# ---- credential lookup (set by the application; sources never touch the vault themselves) ------------- #
_credential_resolver: Optional[Callable[[int], Optional[tuple]]] = None


def set_credential_resolver(fn: Optional[Callable[[int], Optional[tuple]]]) -> None:
    """fn(device_id) -> (username, password) or None. Called from a worker thread, only while a source runs."""
    global _credential_resolver
    _credential_resolver = fn


def _cfg(device: Dict[str, Any]) -> Dict[str, Any]:
    return device.get("screen_config") or {}


class FrameSource(BaseScreenSource):
    """A source that runs a worker thread and keeps the LATEST frame in memory (never on disk)."""

    name = "frames"

    def __init__(self, device: Dict[str, Any]) -> None:
        super().__init__(device)
        self._frame: Optional[nv.Frame] = None
        self._seq = 0
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._error = ""
        self._status = "STOPPED"
        self._stamps: list = []
        self._lock = threading.Lock()

    # subclasses implement _run(); they call _publish(bytes) for every frame and raise nv.SourceError to retry
    def _run(self) -> None:  # pragma: no cover - abstract
        raise NotImplementedError

    def start(self, quality: StreamQuality = StreamQuality.TILE) -> bool:
        self._quality = quality
        if not self.get_capabilities().has_picture:
            self._running = False
            return False
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._status = "CONNECTING"
            self._thread = threading.Thread(target=self._guard, name=f"screen-{self.device.get('id')}", daemon=True)
            self._thread.start()
        self._running = True
        return True

    def stop(self) -> None:
        self._stop.set()
        self._running = False
        self._status = "STOPPED"
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout=2.0)
        self._thread = None

    def _guard(self) -> None:
        delay = 1.0
        while not self._stop.is_set():
            try:
                self._run()
                delay = 1.0
            except nv.SourceError as exc:
                self._error, self._status = str(exc), "ERROR"
            except Exception as exc:  # noqa: BLE001 - a source bug must never take the app down
                log.warning("screen source %s failed: %s", self.name, type(exc).__name__)
                self._error, self._status = f"SOURCE ERROR ({type(exc).__name__})", "ERROR"
            if self._stop.wait(delay):
                break
            delay = min(delay * 2, 8.0)
            self._status = "CONNECTING"

    def _publish(self, data: bytes) -> None:
        f = nv.make_frame(data, self._seq + 1)
        with self._lock:
            self._seq, self._frame = f.seq, f
            now = f.ts
            self._stamps = [t for t in self._stamps if now - t < 5.0] + [now]
        self._status, self._error = "STREAMING", ""

    def latest_frame(self) -> Optional[nv.Frame]:
        return self._frame

    def get_snapshot(self) -> Optional[bytes]:
        return self._frame.data if self._frame else None

    def measured_fps(self) -> float:
        with self._lock:
            st = list(self._stamps)
        if len(st) < 2:
            return 0.0
        span = max(st[-1] - st[0], 0.001)
        return round((len(st) - 1) / span, 1)

    def get_stream_info(self) -> Optional[Dict[str, Any]]:
        f = self._frame
        return {"state": self._status, "error": self._error, "fps": self.measured_fps(), "frames": self._seq,
                "width": f.width if f else None, "height": f.height if f else None,
                "age_s": round(time.time() - f.ts, 1) if f else None, "mime": f.mime if f else None}

    def get_state(self) -> Dict[str, Any]:
        d = super().get_state()
        d.update(self.get_stream_info() or {})
        return d


class NetworkVideoScreenSource(FrameSource):
    """A legitimate network preview associated with a device. WORKING: HTTP snapshot and MJPEG need nothing
    installed; RTSP / HLS / SRT need an FFmpeg binary. No manufacturer is assumed."""

    name = "network_video"

    def __init__(self, device: Dict[str, Any]) -> None:
        super().__init__(device)
        c = _cfg(device)
        self.kind = c.get("source_type") or ""
        self.address = c.get("address") or ""
        self.cfg_fps = float(c.get("fps") or 2.0)

    def get_capabilities(self) -> ScreenCapabilities:
        label = "EXTERNAL AV" if _cfg(self.device).get("mode") == "EXTERNAL_AV" else "NETWORK VIDEO"
        if not self.kind or not self.address:
            return ScreenCapabilities(mode=SourceMode.METADATA_ONLY, source=self.name, reason=f"{label}: NO STREAM ADDRESS")
        if self.kind in nv.FFMPEG_TYPES and not nv.find_ffmpeg():
            return ScreenCapabilities(mode=SourceMode.UNAVAILABLE, source=self.name,
                                      reason=f"{label}: FFMPEG IS NOT INSTALLED (NEEDED FOR {self.kind})")
        snap = self.kind == "HTTP_SNAPSHOT"
        return ScreenCapabilities(mode=SourceMode.SNAPSHOT if snap else SourceMode.LIVE_STREAM, live_stream=not snap,
                                  snapshot=snap, source=self.name, reason="")

    # -- tile / expanded budgets
    def _fps(self) -> float:
        prof = QUALITY_PROFILES[self._quality.value]
        want = self.cfg_fps if self._quality is StreamQuality.TILE else max(self.cfg_fps, 5.0)
        return max(0.2, min(want, prof["max_fps"]))

    def _width(self) -> int:
        return QUALITY_PROFILES[self._quality.value]["max_width"]

    def _auth(self):
        if _credential_resolver is None or not _cfg(self.device).get("has_credentials"):
            return None
        try:
            return _credential_resolver(self.device["id"])
        except Exception:  # noqa: BLE001
            raise nv.SourceError("THE STORED PASSWORD COULD NOT BE READ") from None

    def _run(self) -> None:
        auth = self._auth()
        if self.kind == "HTTP_SNAPSHOT":
            while not self._stop.is_set():
                t0 = time.time()
                self._publish(nv.fetch_snapshot(self.address, auth))
                if self._stop.wait(max(0.0, 1.0 / self._fps() - (time.time() - t0))):
                    return
        elif self.kind == "MJPEG":
            for data in nv.iter_mjpeg(self.address, auth, self._stop):
                self._publish(data)
        else:
            params = (self._fps(), self._width())
            gen = nv.iter_ffmpeg(self.kind, self.address, auth, params[0], params[1], self._stop)
            try:
                for data in gen:
                    self._publish(data)
                    if (self._fps(), self._width()) != params:      # quality changed: restart with the new budget
                        return
            finally:
                gen.close()


class AppleTVScreenSource(FrameSource):
    """Apple TV native capture. IMPLEMENTED BUT NOT PROVEN ON HARDWARE (docs/SCREEN_CAPTURE_RESEARCH.md).
    Opt-in only (mode APPLE_NATIVE): AUTO never switches it on. Uses the paired RemotePairing tunnel and the
    CoreDevice screenshot service through an externally installed pymobiledevice3 (GPLv3: not bundled)."""

    name = "appletv"

    def _selected(self) -> bool:
        return _cfg(self.device).get("mode") == "APPLE_NATIVE"

    def get_capabilities(self) -> ScreenCapabilities:
        if not self._selected():
            return ScreenCapabilities(mode=SourceMode.METADATA_ONLY, source=self.name,
                                      reason="NATIVE CAPTURE NOT PROVEN ON HARDWARE - USE SCREEN SETUP")
        from app.services import apple_capture
        ok, why = apple_capture.available()
        if not ok:
            return ScreenCapabilities(mode=SourceMode.UNAVAILABLE, source=self.name, reason=why)
        return ScreenCapabilities(mode=SourceMode.SNAPSHOT, snapshot=True, source=self.name,
                                  reason="UNVERIFIED ON HARDWARE")

    def _run(self) -> None:
        from app.services import apple_capture
        apple_capture.run_snapshot_loop(self.device, self._publish, self._stop,
                                        lambda: max(0.2, min(float(_cfg(self.device).get("fps") or 1.0), 2.0)))


class AppleLiveScreenSource(FrameSource):
    """Apple TV through the Apple TV Screen Bridge (0.18.0) - PROVEN ON HARDWARE (tvOS 27.2.1, across VLANs).
    TILE quality: a small JPEG still every few seconds (Apple's screenshot service). EXPANDED quality: the live
    HEVC picture, served by the helper on 127.0.0.1 and shown by the expanded view (`live_url`)."""

    name = "apple_live"

    def __init__(self, device: Dict[str, Any]) -> None:
        super().__init__(device)
        self._live_url = ""          # only for the browser-viewer fallback
        self._live = False           # True while decoded live frames are arriving
        self._use_viewer = False     # the decoded route failed before any frame: use the helper's viewer instead
        self._live_count = 0
        self._tile_stills = False    # a live tile that failed before its first picture shows stills instead
        self._source_size = ""
        self._decoder = ""
        self._decode = {}
        self._decode_at = 0.0
        self._last_reset = 0.0
        self._tv_size = ""
        self._target_fps = 0.0
        self._note = ""
        self._frame_times: "collections.deque[float]" = collections.deque(maxlen=200)   # measured tile fps

    def get_capabilities(self) -> ScreenCapabilities:
        from app.services import atv_bridge
        ok, why = atv_bridge.ready(self.device)
        if not ok:
            mode = SourceMode.METADATA_ONLY if "PAIR" in why else SourceMode.UNAVAILABLE
            return ScreenCapabilities(mode=mode, source=self.name, reason=why)
        return ScreenCapabilities(mode=SourceMode.LIVE_STREAM, live_stream=True, snapshot=True, source=self.name,
                                  reason="APPLE TV LIVE (SCREEN BRIDGE)")

    def _status_note(self, text: str) -> None:
        self._note = text

    def _publish_live(self, data: bytes) -> None:
        self._live = True
        self._live_count += 1
        self._frame_times.append(time.monotonic())
        self._publish(data)

    def measured_fps(self, window: float = 5.0) -> Optional[float]:
        """Frames actually delivered per second over the last `window` seconds (None when not live)."""
        if not self._live:
            return None
        now = time.monotonic()
        n = sum(1 for t in self._frame_times if now - t <= window)
        return round(n / window, 1)

    def _run(self) -> None:
        from app.services import atv_bridge
        quality = self._quality
        same = lambda: self._quality is quality   # noqa: E731 - a quality change restarts in the other mode
        try:
            if quality is StreamQuality.EXPANDED and not self._use_viewer:
                self._live_count = 0
                self._target_fps = atv_bridge.VIDEO_FPS
                try:
                    atv_bridge.run_video(self.device, self._publish_live, self._stop, same, self._status_note,
                                         on_live=self._on_live, on_info=self._on_info)
                except atv_bridge.BridgeError as exc:
                    if self._live_count or "PAIR" in str(exc) or "IMAGE" in str(exc) or "TVOS 27" in str(exc):
                        raise                # a real reason the viewer would hit too: report it
                    log.warning("decoded live picture failed (%s) - using the browser viewer", exc)
                    self._use_viewer = True
                    self._note = "USING THE BROWSER VIEWER"
                    return                   # the guard restarts _run, now in viewer mode
                finally:
                    self._live = False
            elif quality is StreamQuality.EXPANDED:
                def got(url: str) -> None:
                    self._live_url, self._status, self._error = url, "STREAMING", ""
                try:
                    atv_bridge.run_live(self.device, got, self._stop, same, self._status_note)
                finally:
                    self._live_url = ""
            elif not self._tile_stills and atv_bridge.take_live_slot(self.device["id"]):
                self._run_live_tile(same)        # LIVE WALL: this tile is live
            else:
                # stills; as soon as a live place frees up (or the limit is raised) restart as a live tile
                keep = lambda: same() and (self._tile_stills or not atv_bridge.live_slot_free())   # noqa: E731
                atv_bridge.run_snap(self.device, self._publish, self._stop, keep, on_status=self._status_note)
        except atv_bridge.BridgeError as exc:
            raise nv.SourceError(str(exc)) from exc

    def _run_live_tile(self, same) -> None:
        from app.services import atv_bridge
        w = atv_bridge.wall_settings()
        self._live_count = 0
        self._target_fps = float(w["tile_fps"])
        try:
            # keep going while this tile is still inside the limit: lowering it steps the newest live tiles down
            atv_bridge.run_video(self.device, self._publish_live, self._stop,
                                 lambda: same() and atv_bridge.keep_live_slot(self.device["id"]), self._status_note,
                                 fps=w["tile_fps"], width=atv_bridge.TILE_WIDTH, log_tag="tile",
                                 request_size=atv_bridge.TILE_REQUEST_SIZE if w["request_small"] else None,
                                 on_live=self._on_live, on_info=self._on_info)
        except atv_bridge.BridgeError as exc:
            if self._live_count or "PAIR" in str(exc) or "IMAGE" in str(exc):
                raise
            log.warning("live tile failed before its first picture (%s) - stills for this tile", exc)
            self._tile_stills = True
            self._note = "LIVE NOT AVAILABLE - STILLS"
        finally:
            self._live = False
            atv_bridge.free_live_slot(self.device["id"])

    def _on_live(self, ev: Dict[str, Any]) -> None:
        self._source_size = f"{ev.get('source_width')}x{ev.get('source_height')}"

    def _on_info(self, ev: Dict[str, Any]) -> None:
        if ev.get("event") == "decoder":
            self._decoder = str(ev.get("decoder") or "")
            if ev.get("source"):
                self._tv_size = str(ev.get("source"))      # what the Apple TV really sends (e.g. 1280x720 / 3840x2160)
        else:
            prev = self._decode.get("resets") or 0
            self._decode = {k: ev.get(k) for k in ("fed", "decoded", "emitted", "errors", "decode_ms", "convert_ms",
                                                   "backlog_max", "backlog_s", "incoming_fps", "dropped", "resets",
                                                   "light")}
            self._decode_at = time.monotonic()
            if (ev.get("resets") or 0) > prev:
                self._last_reset = time.monotonic()

    def tv_fps(self) -> Optional[float]:
        """Pictures per second the Apple TV is sending right now (None when not known or stale)."""
        if not self._live or time.monotonic() - self._decode_at > 7:
            return None
        v = self._decode.get("incoming_fps")
        return float(v) if v is not None else None

    def picture_state(self) -> str:
        """'still' - the Apple TV's screen is not changing, so it sends (almost) nothing: the tile is up to date;
        'busy' - the screen is moving but this computer cannot show it at the target rate; 'ok'; '' - not live."""
        if not self._live:
            return ""
        tv = self.tv_fps()
        shown = self.measured_fps() or 0.0
        if tv is not None and tv < 0.5:
            return "still"
        target = float(self._target_fps or 0) or 6.0
        recent_reset = time.monotonic() - self._last_reset < 30
        if tv is not None and tv >= 1.0 and (shown < min(target, tv) * 0.6 or self._decode.get("light") or recent_reset):
            return "busy"
        if tv is None and shown < 0.5:
            return "still"                                 # no figures yet: the Apple TV sends only on change
        return "ok"

    def get_stream_info(self) -> Optional[Dict[str, Any]]:
        from app.services import atv_bridge
        info = super().get_stream_info() or {}
        info.update(decoder=self._decoder, gpu=atv_bridge.hardware_decoder(self._decoder), decode=self._decode)
        info.update(live=self._live, live_url=self._live_url, note=self._note,
                    source_size=self._tv_size or self._source_size, tv_size=self._tv_size,
                    fps_measured=self.measured_fps(), tv_fps=self.tv_fps(), picture=self.picture_state(),
                    target_fps=self._target_fps or None,
                    tile_live=self._live and self._quality is StreamQuality.TILE,
                    still_every_s=atv_bridge.SNAP_INTERVAL_S, stale_after_s=atv_bridge.SNAP_INTERVAL_S * 3)
        if self._live_url or self._live:
            info["state"] = "STREAMING"
        return info



class GoogleAdbScreenSource(FrameSource):
    """Google TV through ADB wireless debugging (0.27.0, opt-in per TV). TILE: live when a live place is free (the
    same limit as Apple TV live tiles), else a still every few seconds. EXPANDED: live at full size.
    screenrecord stops every 3 minutes (Android's limit) and is started again at once."""

    name = "google_adb"

    def __init__(self, device: Dict[str, Any]) -> None:
        super().__init__(device)
        self._live = False
        self._note = ""
        self._restarts = 0
        self._tile_stills = False
        self._frame_times: "collections.deque[float]" = collections.deque(maxlen=200)

    def get_capabilities(self) -> ScreenCapabilities:
        from app.services import google_adb
        ok, why = google_adb.ready(self.device)
        if not ok:
            mode = SourceMode.METADATA_ONLY if "PAIR" in why else SourceMode.UNAVAILABLE
            return ScreenCapabilities(mode=mode, source=self.name, reason=why)
        return ScreenCapabilities(mode=SourceMode.LIVE_STREAM, live_stream=True, snapshot=True, source=self.name,
                                  reason="GOOGLE TV SCREEN VIEW (ADB)")

    def _publish_live(self, data: bytes) -> None:
        self._live = True
        self._last_data, self._last_at = data, time.monotonic()
        self._frame_times.append(self._last_at)
        self._publish(data)

    def _keepalive(self, done: threading.Event, gate) -> None:
        """Shows a held (too-soon) frame when its turn comes, and repeats the last frame every second while the picture
        is still (the TV sends nothing then), so the feed stays continuous and never looks paused or stale."""
        while not done.wait(0.03):
            with self._gate_lock:
                f = gate.due(time.monotonic())
            if f is not None:
                self._publish_live(f)
            elif self._live and getattr(self, "_last_data", None) and time.monotonic() - self._last_at > 1:
                self._last_at = time.monotonic()
                self._publish(self._last_data)

    def _live_frames(self, gen, fps: float) -> int:
        from app.services import google_adb
        gate = google_adb.LatestFrame(fps)
        self._gate_lock = threading.Lock()
        done = threading.Event()
        threading.Thread(target=self._keepalive, args=(done, gate), daemon=True).start()
        n = 0
        try:
            for data in gen:
                n += 1
                with self._gate_lock:
                    f = gate.feed(data, time.monotonic())
                if f is not None:
                    self._publish_live(f)
        finally:
            done.set()
        return n

    def measured_fps(self, window: float = 5.0) -> Optional[float]:
        if not self._live:
            return None
        now = time.monotonic()
        return round(sum(1 for t in self._frame_times if now - t <= window) / window, 1)

    def _restarted(self, n: int) -> None:
        self._restarts = n - 1

    def _set_method(self, m: str) -> None:
        self._method, _, why = m.partition(":")
        self._method_why = why or None

    def _run(self) -> None:
        from app.services import atv_bridge, google_adb
        quality = self._quality
        same = lambda: self._quality is quality   # noqa: E731
        did = self.device["id"]
        try:
            if quality is StreamQuality.EXPANDED:
                try:
                    self._live_frames(google_adb.iter_live_best(self.device, 30.0, 1280, self._stop, same, expanded=True,
                                                                on_restart=self._restarted, on_method=self._set_method), 30.0)
                finally:
                    self._live = False
            elif not self._tile_stills and atv_bridge.take_live_slot(did):
                w = atv_bridge.wall_settings()
                got = 0
                gen = google_adb.iter_live_best(self.device, float(w["tile_fps"]), atv_bridge.TILE_WIDTH, self._stop,
                                                lambda: same() and atv_bridge.keep_live_slot(did), on_restart=self._restarted,
                                                on_method=self._set_method)

                def counted():
                    nonlocal got
                    for data in gen:
                        got += 1
                        yield data
                try:
                    self._live_frames(counted(), float(w["tile_fps"]))
                except google_adb.AdbError as exc:
                    if got or "PAIR" in str(exc) or "INSTALLED" in str(exc):
                        raise
                    log.warning("google tv live tile failed before its first picture (%s) - stills", exc)
                    self._tile_stills = True
                    self._note = "LIVE NOT AVAILABLE - STILLS"
                finally:
                    self._live = False
                    atv_bridge.free_live_slot(did)
            else:
                keep = lambda: same() and (self._tile_stills or not atv_bridge.live_slot_free())   # noqa: E731
                while not self._stop.is_set() and keep():
                    t0 = time.time()
                    self._publish(google_adb.snap(self.device, atv_bridge.TILE_WIDTH))
                    if self._stop.wait(max(0.5, google_adb.SNAP_INTERVAL_S - (time.time() - t0))):
                        return
        except google_adb.AdbError as exc:
            raise nv.SourceError(str(exc)) from exc

    def get_stream_info(self) -> Optional[Dict[str, Any]]:
        from app.services import google_adb
        info = super().get_stream_info() or {}
        info.update(live=self._live, note=self._note, fps_measured=self.measured_fps(), restarts=self._restarts,
                    method=getattr(self, "_method", None), method_why=getattr(self, "_method_why", None), platform="google",
                    tile_live=self._live and self._quality is StreamQuality.TILE,
                    still_every_s=google_adb.SNAP_INTERVAL_S, stale_after_s=google_adb.SNAP_INTERVAL_S * 3)
        if self._live:
            info["state"] = "STREAMING"
        return info

class MacAirPlayScreenSource(FrameSource):
    """The QuickTime method (0.17.0): the Mac's AirPlay screen source for an Apple TV, through the bundled
    atv-capture helper. Mac app only. Live JPEG frames; protected video arrives black (expected)."""

    name = "mac_airplay"

    def get_capabilities(self) -> ScreenCapabilities:
        from app.services import mac_airplay
        ok, why = mac_airplay.available()
        if not ok:
            return ScreenCapabilities(mode=SourceMode.UNAVAILABLE, source=self.name, reason=why)
        return ScreenCapabilities(mode=SourceMode.LIVE_STREAM, live_stream=True, source=self.name,
                                  reason="MAC AIRPLAY SCREEN (QUICKTIME METHOD)")

    def _run(self) -> None:
        from app.services import mac_airplay as ma
        cfg = _cfg(self.device)
        fps = max(1.0, min(float(cfg.get("fps") or (12 if self._quality != StreamQuality.TILE else 4)), 30.0))
        width = 1920 if self._quality != StreamQuality.TILE else 640
        try:
            src = ma.match_source(ma.list_sources(wait=8), self.device)
            if src is None:
                raise nv.SourceError("THIS APPLE TV IS NOT LISTED AS A VIDEO SOURCE ON THIS MAC")
            ma.stream(src["id"], fps, width, self._publish, self._stop)
        except ma.AirPlayError as exc:
            raise nv.SourceError(str(exc)) from exc


class GoogleTVScreenSource(MetadataScreenSource):
    """Google TV native capture: NO route compatible with the product rules (no ADB / Developer Mode / Cast) was
    found. Remote v2 has no image message; MediaProjection needs a helper app and a consent dialog that is
    unproven on the Google TV Streamer; ADB is developer configuration (rank D) and exists only as a Screen
    Capture Lab probe. This source says so instead of pretending."""

    name = "googletv"

    def get_capabilities(self) -> ScreenCapabilities:
        if _cfg(self.device).get("mode") == "GOOGLE_NATIVE":
            return ScreenCapabilities(mode=SourceMode.UNAVAILABLE, source=self.name,
                                      reason="NO GOOGLE TV NATIVE SOURCE IS AVAILABLE - USE NETWORK VIDEO OR THE LAB")
        return ScreenCapabilities(mode=SourceMode.METADATA_ONLY, source=self.name, reason=self.REASON)


class HDMICaptureScreenSource(MetadataScreenSource):
    """Placeholder for a LOCAL capture input. Capture devices that publish MJPEG / RTSP are already covered by
    NetworkVideoScreenSource; no hardware-specific integration exists."""

    name = "hdmi_capture"


# ----------------------------------------------------------------------------------------------- #
# registry: provider -> factory. An external source plugs in with register_source().
_FACTORIES: Dict[str, Callable[[Dict[str, Any]], BaseScreenSource]] = {
    APPLE_TV: AppleTVScreenSource,
    ANDROID_TV: GoogleTVScreenSource,
}


def register_source(provider: str, factory: Callable[[Dict[str, Any]], BaseScreenSource]) -> None:
    _FACTORIES[provider] = factory


def unregister_source(provider: str, default: Optional[Callable] = None) -> None:
    if default is not None:
        _FACTORIES[provider] = default
    else:
        _FACTORIES.pop(provider, None)


def source_for_device(device: Dict[str, Any]) -> BaseScreenSource:
    """The per-device SCREEN SOURCE mapping decides; AUTO (or no mapping) means the platform's own source - for an
    Apple TV paired with the Screen Bridge that is Apple TV live."""
    mode = _cfg(device).get("mode", "AUTO")
    if mode in ("NETWORK_VIDEO", "EXTERNAL_AV"):
        return NetworkVideoScreenSource(device)
    if mode == "NONE":
        src = MetadataScreenSource(device)
        src.REASON = "SCREEN SOURCE: NONE"
        return src
    factory = _FACTORIES.get(device.get("provider") or APPLE_TV)
    if mode == "MAC_AIRPLAY":
        if (device.get("provider") or APPLE_TV) != APPLE_TV:
            src = MetadataScreenSource(device)
            src.REASON = "THE QUICKTIME METHOD IS FOR APPLE TV DEVICES ONLY"
            return src
        return MacAirPlayScreenSource(device)
    if mode == "APPLE_LIVE":
        if (device.get("provider") or APPLE_TV) != APPLE_TV:
            src = MetadataScreenSource(device)
            src.REASON = "APPLE TV LIVE IS FOR APPLE TV DEVICES ONLY"
            return src
        return AppleLiveScreenSource(device)
    if mode == "APPLE_NATIVE":
        if (device.get("provider") or APPLE_TV) != APPLE_TV:
            src = MetadataScreenSource(device)
            src.REASON = "APPLE NATIVE IS FOR APPLE TV DEVICES ONLY"
            return src
        return AppleTVScreenSource(device)
    if mode == "GOOGLE_ADB":
        if (device.get("provider") or APPLE_TV) != "ANDROID_TV":
            src = MetadataScreenSource(device)
            src.REASON = "GOOGLE TV SCREEN VIEW IS FOR GOOGLE TV DEVICES ONLY"
            return src
        return GoogleAdbScreenSource(device)
    if mode == "AUTO" and device.get("provider") == "ANDROID_TV":
        # 0.27.0: a Google TV paired for screen view (ADB wireless debugging) shows its screen; others unchanged
        from app.services import google_adb
        if (google_adb.device_pairing(int(device["id"])) or {}).get("paired_at"):
            return GoogleAdbScreenSource(device)
    if mode == "AUTO" and (device.get("provider") or APPLE_TV) == APPLE_TV:
        # 0.26.0: AUTO uses the proven Apple TV live route as soon as this Apple TV is paired for screen view
        # (no per-device "Apple TV live" setting needed); until then the wall shows its name card as before
        from app.services import atv_bridge
        if atv_bridge.ready(device)[0]:
            return AppleLiveScreenSource(device)
    if factory is None:
        return BaseScreenSource(device)
    return factory(device)


def get_screen_capabilities(device: Dict[str, Any]) -> Dict[str, Any]:
    """What the wall may show for this device: always honest. Never raises."""
    try:
        caps = source_for_device(device).get_capabilities()
    except Exception:  # noqa: BLE001 - a broken source must not break the wall
        caps = ScreenCapabilities(mode=SourceMode.UNAVAILABLE, metadata=False, source="error",
                                  reason="SCREEN SOURCE ERROR")
    return caps.to_dict()


# ----------------------------------------------------------------------------------------------- #
class ScreenStreamManager:
    """Stream lifecycle. Requirements: opening a wall starts only the previews that exist; leaving it (or
    hiding the app) stops and releases every one; 25 streams are never started just because a wall exists.

    Reference counted per device so the wall and an expanded view can both hold the same source; the
    EXPANDED quality wins while the expanded view holds it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sources: Dict[int, BaseScreenSource] = {}
        self._holders: Dict[int, Dict[str, StreamQuality]] = {}   # device_id -> {holder: quality}
        self._sigs: Dict[int, str] = {}
        self.started_total = 0

    def _quality_for(self, device_id: int) -> StreamQuality:
        held = self._holders.get(device_id, {}).values()
        return StreamQuality.EXPANDED if StreamQuality.EXPANDED in held else StreamQuality.TILE

    def acquire(self, holder: str, device: Dict[str, Any],
                quality: StreamQuality = StreamQuality.TILE) -> Dict[str, Any]:
        did = device["id"]
        with self._lock:
            src = self._sources.get(did)
            sig = repr(_cfg(device))
            if src is not None and self._sigs.get(did) != sig:        # the mapping was edited: start over
                src.stop()
                src = None
            if src is None:
                src = self._sources[did] = source_for_device(device)
                self._sigs[did] = sig
            self._holders.setdefault(did, {})[holder] = quality
            caps = src.get_capabilities()
            if not caps.has_picture:
                return {"device_id": did, "running": False, **caps.to_dict()}   # nothing to start, nothing held
            if not src._running:
                self.started_total += 1
            src.start(self._quality_for(did))
            return {"device_id": did, "running": src._running, **caps.to_dict()}

    def release(self, holder: str, device_id: int) -> None:
        with self._lock:
            held = self._holders.get(device_id)
            if held is not None:
                held.pop(holder, None)
            src = self._sources.get(device_id)
            if src is not None and not held:
                src.stop()
                self._sources.pop(device_id, None)
                self._holders.pop(device_id, None)
            elif src is not None and src._running:
                src.start(self._quality_for(device_id))   # downgrade back to TILE

    def open_wall(self, wall_id: int, devices: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """The wall became visible: acquire the previews it needs (only devices on the wall)."""
        holder = f"wall:{wall_id}"
        wanted = {d["id"] for d in devices}
        self._release_holder(holder, keep=wanted)
        return [self.acquire(holder, d) for d in devices]

    def close_wall(self, wall_id: int) -> None:
        self._release_holder(f"wall:{wall_id}", keep=set())

    def _release_holder(self, holder: str, keep: set) -> None:
        with self._lock:
            ids = [i for i, h in self._holders.items() if holder in h and i not in keep]
        for i in ids:
            self.release(holder, i)

    def invalidate(self, device_id: int) -> None:
        """The device's screen source mapping changed or was removed: stop whatever is running for it."""
        with self._lock:
            src = self._sources.pop(device_id, None)
            self._sigs.pop(device_id, None)
        if src is not None:
            src.stop()

    def frame(self, device_id: int):
        with self._lock:
            src = self._sources.get(device_id)
        return src.latest_frame() if src is not None else None

    def info(self, device_id: int) -> Optional[Dict[str, Any]]:
        with self._lock:
            src = self._sources.get(device_id)
        return src.get_stream_info() if src is not None else None

    def meta(self) -> Dict[str, Dict[str, Any]]:
        """Per device with a running frame source: frame sequence, size, fps, state. One call feeds the whole wall."""
        with self._lock:
            items = list(self._sources.items())
        out: Dict[str, Dict[str, Any]] = {}
        for did, src in items:
            info = src.get_stream_info()
            f = src.latest_frame()
            if info is not None:
                out[str(did)] = {**info, "seq": f.seq if f else 0, "source": src.name,
                                 "mode": src.get_capabilities().mode.value}
        return out

    def held_by(self, device_id: int) -> List[str]:
        with self._lock:
            return sorted(self._holders.get(device_id, {}))

    def sources(self) -> Dict[int, "BaseScreenSource"]:
        """Running sources by device id (a copy: the load readout reads their stream info)."""
        with self._lock:
            return {i: s for i, s in self._sources.items() if s._running}

    def active(self) -> List[int]:
        with self._lock:
            return sorted(i for i, s in self._sources.items() if s._running)

    def summary(self) -> Dict[str, Any]:
        with self._lock:
            return {"running": sorted(i for i, s in self._sources.items() if s._running),
                    "held": {str(i): sorted(h) for i, h in self._holders.items() if h},
                    "started_total": self.started_total}


manager = ScreenStreamManager()
