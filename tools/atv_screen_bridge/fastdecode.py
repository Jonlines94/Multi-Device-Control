"""Faster HEVC decoding for the Screen Bridge (GPL-3.0, part of the bridge).

pymobiledevice3 decodes every frame of the Apple TV's 4K stream to a full-size 4K BGRA picture (33 MB) and copies it
three times, even when the controller only wants a 640 or 1280 px picture. That is the expensive part. These
decoders keep the same surface (`feed`, `close`, `width`, `height`, `on_frame`, `on_decode_error`) but:

  * scale on the GPU / in the decoder:
      Mac      VideoToolbox decodes in hardware AND scales in hardware (destination pixel buffer width / height),
               so only the small picture ever reaches Python.
      Windows  libav with hardware decoding (d3d11va, then dxva2, qsv, cuda, amf - whichever this PC has; software
               if none), then ONE scale + colour conversion straight to the small size.
  * hand over at most `fps` pictures per second (every frame is still decoded - each depends on the one before - but
    the picture is only converted when it will be used), and always the newest one, so a slow moment never builds a
    queue of old pictures (no growing delay).
  * count what they do, so the bridge can report the decoder in use, decode time and frames.
"""
from __future__ import annotations

import contextlib
import ctypes
import logging
import queue
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional

log = logging.getLogger("bridge.decode")

HW_ORDER_WINDOWS = ("d3d11va", "dxva2", "qsv", "cuda", "amf", "d3d12va", "vulkan")
HW_ORDER_OTHER = ("cuda", "qsv", "vaapi", "amf", "vulkan")


def out_size(src_w: int, src_h: int, width: int) -> tuple[int, int]:
    if not width or src_w <= width:
        return src_w - (src_w % 2), src_h - (src_h % 2)
    h = round(src_h * width / src_w)
    return width - (width % 2), max(2, h - (h % 2))


class Stats:
    def __init__(self, decoder: str) -> None:
        self.decoder = decoder
        self.decoded = 0
        self.emitted = 0
        self.errors = 0
        self.decode_ms = 0.0
        self.convert_ms = 0.0
        self.backlog_max = 0

    def snapshot(self) -> Dict[str, Any]:
        d = max(1, self.decoded)
        e = max(1, self.emitted)
        return {"decoder": self.decoder, "decoded": self.decoded, "emitted": self.emitted, "errors": self.errors,
                "decode_ms": round(self.decode_ms / d, 2), "convert_ms": round(self.convert_ms / e, 2),
                "backlog_max": self.backlog_max}


class _Base:
    """Worker thread, newest-picture-only hand-over, fps limit."""

    name = "base"

    def __init__(self, on_frame: Callable[[bytes], None], on_decode_error: Optional[Callable[[], None]],
                 fps: float) -> None:
        self._on_frame = on_frame
        self._on_decode_error = on_decode_error
        self._period = 1.0 / max(0.5, fps)
        self._last_emit = 0.0
        self._pending: Any = None
        self._inq: "queue.Queue[Optional[bytes]]" = queue.Queue()
        self._stop = threading.Event()
        self.stats = Stats(self.name)
        self._thread = threading.Thread(target=self._run, name=f"fast-{self.name}", daemon=True)

    def _start(self) -> None:
        self._thread.start()

    def feed(self, annexb: bytes) -> None:
        self._inq.put(annexb)

    def close(self) -> None:
        self._stop.set()
        self._inq.put(None)
        self._thread.join(timeout=2.0)
        self._close_decoder()

    # subclass hooks
    def _decode(self, annexb: bytes) -> List[Any]:   # pragma: no cover - abstract
        raise NotImplementedError

    def _convert(self, picture: Any) -> bytes:        # pragma: no cover - abstract
        raise NotImplementedError

    def _release(self, picture: Any) -> None:
        pass

    def _close_decoder(self) -> None:
        pass

    def _error(self) -> None:
        self.stats.errors += 1
        if self._on_decode_error is not None:
            with contextlib.suppress(Exception):
                self._on_decode_error()

    def _set_pending(self, picture: Any) -> None:
        if self._pending is not None:
            self._release(self._pending)
        self._pending = picture

    def _maybe_emit(self, force: bool = False) -> None:
        if self._pending is None:
            return
        now = time.perf_counter()
        if not force and now - self._last_emit < self._period:
            return
        picture, self._pending = self._pending, None
        t0 = time.perf_counter()
        try:
            data = self._convert(picture)
        except Exception as exc:  # noqa: BLE001
            log.warning("%s convert failed: %r", self.name, exc)
            return
        finally:
            self._release(picture)
        self.stats.convert_ms += (time.perf_counter() - t0) * 1000
        self.stats.emitted += 1
        self._last_emit = now
        with contextlib.suppress(Exception):
            self._on_frame(data)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                item = self._inq.get(timeout=self._period / 2)
            except queue.Empty:
                self._maybe_emit(force=True)        # the screen went still: show its last picture now
                continue
            if item is None:
                break
            self.stats.backlog_max = max(self.stats.backlog_max, self._inq.qsize())
            t0 = time.perf_counter()
            try:
                pictures = self._decode(item)
            except Exception as exc:  # noqa: BLE001
                log.debug("%s decode failed: %r", self.name, exc)
                self._error()
                continue
            self.stats.decode_ms += (time.perf_counter() - t0) * 1000
            if not pictures:
                self._error()
                continue
            self.stats.decoded += len(pictures)
            for p in pictures[:-1]:
                self._release(p)
            self._set_pending(pictures[-1])
            if self._inq.empty():                    # behind? keep decoding, convert only the newest
                self._maybe_emit()
        if self._pending is not None:
            self._release(self._pending)
            self._pending = None


# --------------------------------------------------------------------------------------------- libav (Windows)
class AvTranscoder(_Base):
    """libav HEVC decode (hardware when the PC has it) + one scale/convert to the small size."""

    name = "libav"

    def __init__(self, vps: bytes, sps: bytes, pps: bytes, *, on_frame: Callable[[bytes], None],
                 on_decode_error: Optional[Callable[[], None]] = None, width: int = 1280, fps: float = 15.0,
                 hw: Optional[List[str]] = None) -> None:
        import av
        from pymobiledevice3.remote.core_device.hevc_rps import parse_sps, remove_emulation_prevention
        st = parse_sps(remove_emulation_prevention(sps[2:]))
        self.src_width, self.src_height = st.pic_width_in_luma_samples, st.pic_height_in_luma_samples
        self.width, self.height = out_size(self.src_width, self.src_height, width)
        self.hw_type = "software"
        self._codec = None
        order = hw if hw is not None else list(HW_ORDER_WINDOWS if sys.platform == "win32" else HW_ORDER_OTHER)
        available = set(_hw_available())
        for kind in [k for k in order if k in available]:
            try:
                from av.codec.hwaccel import HWAccel
                c = av.codec.CodecContext.create("hevc", "r", hwaccel=HWAccel(device_type=kind,
                                                                               allow_software_fallback=True))
                if not getattr(c, "is_hwaccel", False):      # the device could not be opened: silently software
                    log.info("hardware decoder %s: no such device on this computer", kind)
                    continue
                self._codec, self.hw_type = c, kind
                break
            except Exception as exc:  # noqa: BLE001
                log.info("hardware decoder %s not usable: %r", kind, exc)
        if self._codec is None:
            self._codec = av.codec.CodecContext.create("hevc", "r")
            with contextlib.suppress(Exception):
                self._codec.thread_type = "SLICE"         # low-latency threading (no frame delay)
        super().__init__(on_frame, on_decode_error, fps)
        self.stats.decoder = f"libav-{self.hw_type}"
        self._av = av
        ps = b"".join(b"\x00\x00\x00\x01" + n for n in (vps, sps, pps))
        with contextlib.suppress(Exception):
            list(self._codec.decode(av.Packet(ps)))
        self._start()

    def _decode(self, annexb: bytes) -> List[Any]:
        return list(self._codec.decode(self._av.Packet(annexb)))

    def _convert(self, frame: Any) -> bytes:
        out = frame.reformat(width=self.width, height=self.height, format="bgra")
        plane = out.planes[0]
        if plane.line_size == self.width * 4:
            return bytes(plane)
        raw = bytes(plane)
        ls = plane.line_size
        return b"".join(raw[y * ls:y * ls + self.width * 4] for y in range(self.height))

    def _close_decoder(self) -> None:
        with contextlib.suppress(Exception):
            self._codec.close()  # type: ignore[union-attr]


def _hw_available() -> List[str]:
    try:
        from av.codec.hwaccel import hwdevices_available
        return list(hwdevices_available())
    except Exception:  # noqa: BLE001
        return []


# --------------------------------------------------------------------------------------------- VideoToolbox (Mac)
class VtTranscoder(_Base):
    """VideoToolbox: hardware HEVC decode with the output pixel buffer scaled by the GPU to the small size."""

    name = "videotoolbox"

    def __init__(self, vps: bytes, sps: bytes, pps: bytes, *, on_frame: Callable[[bytes], None],
                 on_decode_error: Optional[Callable[[], None]] = None, width: int = 1280, fps: float = 15.0,
                 gpu_scale: bool = True) -> None:
        from pymobiledevice3.remote.core_device import vt_jpeg as vt
        self.gpu_scale = gpu_scale
        if not getattr(vt, "_IS_DARWIN", False):
            raise RuntimeError("VideoToolbox needs macOS")
        self._vt = vt
        self._ps = [ctypes.create_string_buffer(b, len(b)) for b in (vps, sps, pps)]
        ptrs = (ctypes.c_void_p * 3)(*[ctypes.cast(b, ctypes.c_void_p) for b in self._ps])
        sizes = (ctypes.c_size_t * 3)(*[len(b) for b in (vps, sps, pps)])
        self._fmt = ctypes.c_void_p(0)
        st = vt.cm.CMVideoFormatDescriptionCreateFromHEVCParameterSets(None, 3, ptrs, sizes, 4, None,
                                                                         ctypes.byref(self._fmt))
        if st != 0:
            raise RuntimeError(f"CMVideoFormatDescriptionCreateFromHEVCParameterSets: OSStatus={st}")
        dims = vt.cm.CMVideoFormatDescriptionGetDimensions(self._fmt)
        self.src_width, self.src_height = int(dims.width), int(dims.height)
        self.width, self.height = out_size(self.src_width, self.src_height, width) if gpu_scale else \
            (self.src_width, self.src_height)
        self._outputs: "queue.Queue[tuple[int, Any]]" = queue.Queue()
        self._cb = vt.VTDecompressionOutputCallback(self._on_output)
        rec = vt._VTDecompressionOutputCallbackRecord(self._cb, None)
        self._session = ctypes.c_void_p(0)
        attrs = self._dest_attrs()
        st = vt.vt.VTDecompressionSessionCreate(None, self._fmt, None, attrs, ctypes.byref(rec),
                                                ctypes.byref(self._session))
        vt.cf.CFRelease(attrs)
        if st != 0:
            vt.cf.CFRelease(self._fmt)
            raise RuntimeError(f"VTDecompressionSessionCreate (scaled): OSStatus={st}")
        super().__init__(on_frame, on_decode_error, fps)
        self.stats.decoder = f"videotoolbox-{self.width}x{self.height}" + ("" if gpu_scale else "-full")
        self._start()

    def _dest_attrs(self) -> ctypes.c_void_p:
        vt = self._vt
        cv, cf = vt.cv, vt.cf
        keys = [vt.kCVPixelBufferPixelFormatTypeKey]
        vals = [vt._cfnumber_i32(vt.kCVPixelFormatType_32BGRA)]
        if self.gpu_scale:                                   # the GPU scaler (missing in virtual Macs: see probe)
            keys += [ctypes.c_void_p.in_dll(cv, "kCVPixelBufferWidthKey"),
                     ctypes.c_void_p.in_dll(cv, "kCVPixelBufferHeightKey")]
            vals += [vt._cfnumber_i32(self.width), vt._cfnumber_i32(self.height)]
        n = len(keys)
        k = (ctypes.c_void_p * n)(*keys)
        v = (ctypes.c_void_p * n)(*vals)
        d = cf.CFDictionaryCreate(None, k, v, n, vt.kCFTypeDictionaryKeyCallBacks, vt.kCFTypeDictionaryValueCallBacks)
        for x in vals:
            cf.CFRelease(x)
        return ctypes.c_void_p(d)

    def _on_output(self, refcon, src_ref, status, info_flags, image_buf, pts, dur) -> None:  # noqa: ANN001
        vt = self._vt
        if status != 0 or not image_buf or (info_flags & vt.kVTDecodeInfo_FrameDropped):
            self._outputs.put((status if status != 0 else -1, None))
            return
        vt.cf.CFRetain(image_buf)
        self._outputs.put((0, image_buf))

    def _decode(self, annexb: bytes) -> List[Any]:
        vt = self._vt
        avcc = vt._annexb_to_avcc(annexb)
        if not avcc:
            return []
        bb = ctypes.c_void_p(0)
        if vt.cm.CMBlockBufferCreateWithMemoryBlock(None, None, len(avcc), None, None, 0, len(avcc), 0,
                                                    ctypes.byref(bb)) != 0:
            raise RuntimeError("CMBlockBufferCreateWithMemoryBlock")
        scratch = ctypes.create_string_buffer(avcc, len(avcc))
        vt.cm.CMBlockBufferReplaceDataBytes(scratch, bb, 0, len(avcc))
        sizes = (ctypes.c_size_t * 1)(len(avcc))
        sb = ctypes.c_void_p(0)
        if vt.cm.CMSampleBufferCreateReady(None, bb, self._fmt, 1, 0, None, 1, sizes, ctypes.byref(sb)) != 0:
            vt.cf.CFRelease(bb)
            raise RuntimeError("CMSampleBufferCreateReady")
        info = ctypes.c_uint32(0)
        st = vt.vt.VTDecompressionSessionDecodeFrame(self._session, sb, 0, None, ctypes.byref(info))   # synchronous
        vt.cf.CFRelease(sb)
        vt.cf.CFRelease(bb)
        if st != 0:
            raise RuntimeError(f"VTDecompressionSessionDecodeFrame: OSStatus={st}")
        out: List[Any] = []
        while True:
            try:
                status, buf = self._outputs.get_nowait()
            except queue.Empty:
                break
            if status == 0 and buf:
                out.append(buf)
            else:
                self.stats.errors += 1
        return out

    def _release(self, picture: Any) -> None:
        self._vt.cf.CFRelease(picture)

    def _convert(self, image_buf: Any) -> bytes:
        vt = self._vt
        cv = vt.cv
        if cv.CVPixelBufferLockBaseAddress(image_buf, vt.kCVPixelBufferLock_ReadOnly) != 0:
            raise RuntimeError("CVPixelBufferLockBaseAddress")
        try:
            w, h = int(cv.CVPixelBufferGetWidth(image_buf)), int(cv.CVPixelBufferGetHeight(image_buf))
            bpr = int(cv.CVPixelBufferGetBytesPerRow(image_buf))
            base = cv.CVPixelBufferGetBaseAddress(image_buf)
            if (w, h) != (self.width, self.height):
                self.width, self.height = w, h
            if bpr == w * 4:
                return ctypes.string_at(base, h * bpr)
            return b"".join(ctypes.string_at(base + y * bpr, w * 4) for y in range(h))
        finally:
            cv.CVPixelBufferUnlockBaseAddress(image_buf, vt.kCVPixelBufferLock_ReadOnly)

    def _close_decoder(self) -> None:
        vt = self._vt
        if self._session.value:
            vt.vt.VTDecompressionSessionInvalidate(self._session)
            vt.cf.CFRelease(self._session)
            self._session = ctypes.c_void_p(0)
        if self._fmt.value:
            vt.cf.CFRelease(self._fmt)
            self._fmt = ctypes.c_void_p(0)


# --------------------------------------------------------------------------------------------- choice
def factory(width: int, fps: float, report: Optional[Callable[[Dict[str, Any]], None]] = None,
            prefer: str = "auto", vt_mode: str = "scaled"):
    """A class-like callable for VncStreamServer._transcoder_cls: VideoToolbox on a Mac (`vt_mode` from the probe:
    scaled = decode + GPU scaling, full = decode only, none = not usable here), libav elsewhere (hardware if
    possible). On Windows / Linux pymobiledevice3's own decoder is the last resort; on a Mac it is not used (it is
    slow there and crashed on Apple Silicon test machines) - failing lets the controller use its browser viewer."""
    made: List[Any] = []

    def make(vps: bytes, sps: bytes, pps: bytes, *, on_frame, on_decode_error=None):  # noqa: ANN001
        errors = []
        if prefer in ("vt", "av"):
            kinds = [prefer]
        elif sys.platform == "darwin":
            kinds = ["vt"] if vt_mode != "none" else []
        else:
            kinds = ["av"]
        for kind in kinds:
            try:
                if kind == "vt":
                    t = VtTranscoder(vps, sps, pps, on_frame=on_frame, on_decode_error=on_decode_error, width=width,
                                     fps=fps, gpu_scale=vt_mode != "full")
                else:
                    t = AvTranscoder(vps, sps, pps, on_frame=on_frame, on_decode_error=on_decode_error,
                                     width=width, fps=fps)
                made.append(t)
                if report:
                    report({"decoder": t.stats.decoder, "source": f"{t.src_width}x{t.src_height}",
                            "output": f"{t.width}x{t.height}"})
                return t
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{kind}: {exc!r}")
                log.warning("fast decoder %s failed: %r", kind, exc)
        if sys.platform == "darwin":
            if report:
                report({"decoder": "none", "errors": errors or ["VideoToolbox is not usable on this Mac"]})
            raise RuntimeError("NO USABLE VIDEO DECODER ON THIS MAC")
        from pymobiledevice3.remote.core_device import vnc_server
        log.warning("using pymobiledevice3's own decoder (%s)", "; ".join(errors))
        if report:
            report({"decoder": "pymobiledevice3-default", "errors": errors})
        return vnc_server._resolve_decoder("auto")(vps, sps, pps, on_frame=on_frame, on_decode_error=on_decode_error)

    make.made = made  # type: ignore[attr-defined]
    return make


# --------------------------------------------------------------------------------------------- benchmark
def split_annexb(data: bytes) -> List[bytes]:
    """Split an Annex-B HEVC stream into NAL units (without start codes)."""
    out, i, n = [], 0, len(data)
    starts = []
    while True:
        j = data.find(b"\x00\x00\x01", i)
        if j < 0:
            break
        starts.append(j + 3)
        i = j + 3
    for k, s in enumerate(starts):
        e = starts[k + 1] - 3 if k + 1 < len(starts) else n
        nal = data[s:e]
        if nal.endswith(b"\x00"):
            nal = nal.rstrip(b"\x00")
        if nal:
            out.append(nal)
    return out


def access_units(data: bytes) -> tuple[bytes, bytes, bytes, List[bytes]]:
    """(vps, sps, pps, [annex-b access units]) - one AU per picture (first-slice flag)."""
    vps = sps = pps = b""
    aus: List[bytes] = []
    cur: List[bytes] = []
    for nal in split_annexb(data):
        t = (nal[0] >> 1) & 0x3F
        if t == 32:
            vps = nal
        elif t == 33:
            sps = nal
        elif t == 34:
            pps = nal
        if t < 32:                                       # a slice
            first = bool(nal[2] & 0x80)
            if first and cur:
                aus.append(b"".join(b"\x00\x00\x00\x01" + x for x in cur))
                cur = []
            cur.append(nal)
        elif t in (32, 33, 34, 35, 39) and cur and any(((x[0] >> 1) & 0x3F) < 32 for x in cur):
            aus.append(b"".join(b"\x00\x00\x00\x01" + x for x in cur))
            cur = [nal]
        else:
            cur.append(nal)
    if cur:
        aus.append(b"".join(b"\x00\x00\x00\x01" + x for x in cur))
    return vps, sps, pps, aus


def bench(clip: bytes, width: int, fps: float, kinds: List[str]) -> List[Dict[str, Any]]:
    """Decode the clip as fast as it goes with each decoder; report decode time per frame and pictures handed
    over. 'pmd3' is pymobiledevice3's own decoder (full-size BGRA) for comparison."""
    vps, sps, pps, aus = access_units(clip)
    results = []
    for kind in kinds:
        got = []
        try:
            if kind == "pmd3":
                from pymobiledevice3.remote.core_device import vnc_server
                t = vnc_server._resolve_decoder("auto")(vps, sps, pps, on_frame=got.append)
                name = t.__class__.__module__.rsplit(".", 1)[-1] + "-fullsize"
            elif kind.startswith("av"):
                hw = None if kind == "av" else ([] if kind == "av-sw" else [kind[3:]])
                t = AvTranscoder(vps, sps, pps, on_frame=got.append, width=width, fps=fps, hw=hw)
                name = t.stats.decoder + ("" if kind in ("av", "av-sw") or t.hw_type != "software"
                                          else f" ({kind[3:]} not available here)")
            else:
                t = VtTranscoder(vps, sps, pps, on_frame=got.append, width=width, fps=fps,
                                 gpu_scale=kind != "vt-full")
                name = t.stats.decoder
        except Exception as exc:  # noqa: BLE001
            results.append({"decoder": kind, "error": repr(exc)[:300]})
            continue
        t0 = time.perf_counter()
        for au in aus:
            t.feed(au)
        deadline = time.perf_counter() + 120
        while time.perf_counter() < deadline:
            q = getattr(t, "_inq", None)
            if q is not None and q.empty() and (getattr(t, "_pending", None) is None):
                time.sleep(0.3)
                if q.empty():
                    break
            time.sleep(0.02)
        wall = time.perf_counter() - t0
        stats = t.stats.snapshot() if hasattr(t, "stats") else {}
        t.close()
        size = len(got[-1]) if got else 0
        results.append({"decoder": name, "frames": len(aus), "seconds": round(wall, 2),
                        "fps_achieved": round(len(aus) / wall, 1) if wall else 0, "pictures": len(got),
                        "picture_bytes": size, **{k: v for k, v in stats.items() if k != "decoder"}})
    return results
