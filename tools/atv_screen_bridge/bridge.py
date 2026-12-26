"""Apple TV Screen Bridge - the Fleet Controller's helper for Apple TV screen pictures (GPL-3.0).

A separate program (it bundles pymobiledevice3, which is GPL-3.0). The controller starts it, talks to it over
stdin / stdout with one JSON object per line, and never links to it. Each run serves ONE Apple TV (the userspace
network stack is one tunnel per process).

    bridge pair  --host IP                      find the pairing port, ask for the PIN, pair (once per Apple TV)
    bridge snap  --host IP --record ID --ddi DIR [--interval S] [--width W]
                                                keep a connection open, send a small JPEG still every S seconds
    bridge video --host IP --record ID --ddi DIR [--fps F] [--width W]
                                                live picture (tvOS 27+), decoded HERE and sent as JPEG frames - plays
                                                in any window (no browser video codec needed)
    bridge live  --host IP --record ID --ddi DIR --port N
                                                fallback: the browser viewer at http://127.0.0.1:N/ (needs HEVC in
                                                the browser)
    bridge --selftest FILE                      used by the build

Events on stdout (one per line): {"event": "status"|"need_pin"|"paired"|"connected"|"frame"|"live"|"error", ...}
A "frame" carries the JPEG as base64 ("jpeg") - pictures are never written to disk. The bridge exits when its
stdin closes, so it never outlives the controller. Protected video arrives black (never bypassed).
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import base64
import builtins
import io
import json
import logging
import os
import sys
import threading
import time
import traceback
import uuid
from pathlib import Path
from typing import Any, Optional

import atvlink as L
import fastdecode

BRIDGE_VERSION = "1.5.0"
_out_lock = threading.Lock()


def emit(event: str, **fields: Any) -> None:
    line = json.dumps({"event": event, **fields}, separators=(",", ":"))
    with _out_lock:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()


def _status(text: str = "") -> None:
    if text:
        logging.info("status: %s", text)
        emit("status", text=text)


L.say = _status
L.note = _status


class Stop(Exception):
    """Ends the run with a message for the operator."""


def watch_stdin(on_eof) -> None:
    """The controller closing our stdin means: stop now."""
    def run() -> None:
        try:
            for _ in sys.stdin:
                pass
        except Exception:  # noqa: BLE001
            pass
        on_eof()
    threading.Thread(target=run, name="stdin-watch", daemon=True).start()


# ------------------------------------------------------------------------------------------------ pair
async def pair(host: str) -> None:
    from pymobiledevice3.exceptions import RemotePairingCompletedError
    from pymobiledevice3.pair_records import iter_remote_paired_identifiers

    before = set(iter_remote_paired_identifiers())
    ports = await L.remotepairing_ports(host)
    if not ports:
        raise Stop("THE APPLE TV HAS NO PAIRING PORT OPEN - OPEN SETTINGS > REMOTES AND DEVICES > REMOTE APP AND "
                   "DEVICES ON IT, THEN TRY AGAIN")

    def ask_pin(prompt: str = "") -> str:
        emit("need_pin")
        line = sys.stdin.readline()
        if not line:
            raise Stop("PAIRING CANCELLED")
        return line.strip()

    builtins.input = ask_pin  # type: ignore[assignment]   (pymobiledevice3 asks for the PIN with input())
    cls = L._manual_pairing_service_class()
    identifier, name, last = "", "", ""
    # The pairing record is saved under the Apple TV's identifier - but on the pairing screen tvOS does not send
    # one, so give every pairing its own name (two Apple TVs once shared "unknown" and the second overwrote the
    # first, 0.19.2).
    own_id = f"atv-{uuid.uuid4().hex[:16]}"
    for port, peer in ports:
        service = cls(peer.get("identifier") or own_id, host, port, connect_timeout=5)
        try:
            await service.open_stream()
            async with service:
                try:
                    await service.connect(autopair=True)
                except RemotePairingCompletedError:
                    pass
            identifier = service.remote_identifier
            name = str((getattr(service, "handshake_info", None) or {}).get("peerDeviceInfo", {}).get("name") or "")
            break
        except Stop:
            raise
        except Exception as exc:  # noqa: BLE001
            last = f"{type(exc).__name__}: {exc}"
            logging.warning("pairing on %s:%s failed: %s", host, port, last)
    after = set(iter_remote_paired_identifiers())
    new = sorted(after - before) or ([identifier] if identifier in after else [])
    if not new:
        raise Stop("PAIRING DID NOT COMPLETE - CHECK THE PIN AND TRY AGAIN" + (f" ({last})" if last else ""))
    L.save_address(new[0], host, [49152] + [p for p, _ in ports], name)
    emit("paired", record=new[0], name=name)


# ------------------------------------------------------------------------------------------------ connect
async def connect(host: str, record: str):
    from pymobiledevice3.pair_records import iter_remote_paired_identifiers
    if record not in set(iter_remote_paired_identifiers()):
        raise Stop("THIS COMPUTER IS NOT PAIRED WITH THE APPLE TV FOR SCREEN VIEW - PAIR IT FIRST")
    saved = L.load_addresses().get(record) or {}
    first = [49152] + [p for p in (saved.get("ports") or []) if p != 49152]
    opened = await L._tunnel_by_address(record, host, first)
    if opened is None and await L.tcp_open(host, 49152, 2) and await L.remotepairing_peer(host, 49152) is not None:
        # The Apple TV answers on its usual port but refused this pairing: searching ports cannot help.
        raise Stop("THE APPLE TV REFUSED THIS COMPUTER'S PAIRING - PAIR IT AGAIN IN SCREEN CAPTURE LAB")
    if opened is None:      # the ports change when the Apple TV restarts: search again
        found = [p for p, _ in await L.remotepairing_ports(host)]
        opened = await L._tunnel_by_address(record, host, sorted(found, key=lambda p: p != 49152))
        if opened is not None:
            L.save_address(record, host, found, saved.get("name", ""))
    if opened is None:
        raise Stop("THE APPLE TV DID NOT ANSWER - CHECK IT IS ON AND THAT THIS COMPUTER CAN REACH IT "
                   "(TCP 49152-65535)")
    tunnel, rsd = opened
    props = (rsd.peer_info or {}).get("Properties", {})
    emit("connected", tvos=str(rsd.product_version), model=str(props.get("ProductType", "")),
         name=str(props.get("DeviceName") or ""))
    return tunnel, rsd


async def ensure_image(rsd, ddi: str) -> None:
    """Put Apple's tvOS developer image on the Apple TV if it is not there (it goes away when the TV restarts)."""
    if L.DDI_SERVICES & L.services(rsd):
        return
    restore = L._restore_dir(Path(ddi)) if ddi else None
    if restore is None:
        raise Stop("THE TVOS DEVELOPER IMAGE FOLDER IS NOT SET OR NOT VALID (CHOOSE THE tvOS_DDI FOLDER IN THE "
                   "SCREEN CAPTURE LAB)")
    _status(f"Installing Apple's tvOS developer image {L._ddi_build(restore)}...")
    try:
        await L.mount_from_folder(rsd, restore)
    except Exception as exc:  # noqa: BLE001
        if "AlreadyMounted" not in type(exc).__name__ and "already" not in str(exc).lower():
            raise
        from pymobiledevice3.services.mobile_image_mounter import remove_personalized_ddi
        _status("Replacing an older developer image...")
        await remove_personalized_ddi(rsd)
        await L.mount_from_folder(rsd, restore)
    await L.refresh_services(rsd)
    if not L.DDI_SERVICES & L.services(rsd):
        raise Stop(f"THE DEVELOPER IMAGE {L._ddi_build(restore)} DOES NOT PROVIDE SCREEN CAPTURE - USE THE IMAGE "
                   "FROM XCODE 27 OR LATER")


async def close_tunnel(tunnel) -> None:
    try:
        await asyncio.wait_for(tunnel.aclose(), timeout=5)
    except BaseException:  # noqa: BLE001
        pass


# ------------------------------------------------------------------------------------------------ info
async def info(host: str, record: str) -> None:
    """Connect just long enough to read the device's OS version, model and name, then leave.

    `connect` already emits the `connected` event carrying those fields. No developer image is
    needed - the values come from the tunnel's peer info, so this works on any paired Apple device
    (Apple TV or iPad) without Developer Mode or a mounted DDI."""
    tunnel, _rsd = await connect(host, record)
    await close_tunnel(tunnel)


# ------------------------------------------------------------------------------------------------ snap
def to_jpeg(png: bytes, width: int) -> tuple[bytes, int, int]:
    from PIL import Image
    with Image.open(io.BytesIO(png)) as im:
        im = im.convert("RGB")
        if width and im.width > width:
            im = im.resize((width, max(1, round(im.height * width / im.width))), Image.Resampling.BILINEAR)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=78)
        return buf.getvalue(), im.width, im.height


async def snap(host: str, record: str, ddi: str, interval: float, width: int, stop: threading.Event) -> None:
    from pymobiledevice3.remote.core_device.screen_capture_service import ScreenCaptureService
    tunnel, rsd = await connect(host, record)
    try:
        await ensure_image(rsd, ddi)
        async with ScreenCaptureService(rsd) as svc:
            while not stop.is_set():
                t0 = time.perf_counter()
                png = (await svc.capture_screenshot())["image"]
                ms = round((time.perf_counter() - t0) * 1000)
                jpeg, w, h = await asyncio.to_thread(to_jpeg, png, width)
                emit("frame", jpeg=base64.b64encode(jpeg).decode(), width=w, height=h, ms=ms, png_bytes=len(png))
                wait = max(0.5, interval - (time.perf_counter() - t0))
                end = time.monotonic() + wait
                while not stop.is_set() and time.monotonic() < end:
                    await asyncio.sleep(0.25)
    finally:
        await close_tunnel(tunnel)


# ------------------------------------------------------------------------------------------------ decoder probe
def _self_cmd() -> list:
    """How to start this program again (frozen helper or `python bridge.py`)."""
    if getattr(sys, "frozen", False):
        return [sys.executable]
    return [sys.executable, str(Path(__file__).resolve())]


# This helper runs with no console window; a console program it starts would get a NEW visible window on Windows.
NO_WINDOW = {"creationflags": 0x08000000} if sys.platform == "win32" else {}


def _clip() -> bytes:
    here = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
    return (here / "bench" / "sample_4k.hevc").read_bytes()


def probe_cmd(argv: list) -> int:
    """Decode the test clip with one decoder mode in THIS process; prints 'probe ok' when it worked. Run in a child
    process by vt_plan(): a native crash there cannot take the real stream down."""
    mode = argv[0] if argv else "vt"
    r = fastdecode.bench(_clip(), 640, 6, [mode])[0]
    print(json.dumps(r))
    ok = "error" not in r and r.get("decoded", 0) >= 100
    print("probe ok" if ok else "probe failed")
    return 0 if ok else 1


def av_plan() -> str:
    """Windows / Linux (0.32.0): 'keep' when this computer's graphics chip can keep decoded pictures and copy down
    only the ones shown (far less work for a live wall), else 'copy' (every picture copied - the old way). Tried once
    in a child process on the bundled 4K clip (a driver crash there cannot hurt a real stream) and remembered per
    bridge version, PyAV version and computer."""
    if sys.platform == "darwin":
        return "copy"
    import platform
    try:
        import av
        avv = av.__version__
    except Exception:  # noqa: BLE001
        return "copy"
    key = f"{BRIDGE_VERSION}|{avv}|{platform.platform()}|{platform.machine()}"
    cache = L.address_book_path().with_name("atv_bridge_decoder_av.json")
    try:
        saved = json.loads(cache.read_text(encoding="utf-8"))
        if saved.get("key") == key and saved.get("plan") in ("keep", "copy"):
            return saved["plan"]
    except (OSError, ValueError):
        pass
    import subprocess
    plan = "copy"
    try:
        p = subprocess.run([*_self_cmd(), "probe-decoder", "av-keep"], capture_output=True, text=True, timeout=90,
                           check=False, **NO_WINDOW)
        logging.info("decoder probe av-keep: exit %s %s", p.returncode, (p.stdout or "")[-300:])
        if p.returncode == 0 and "probe ok" in (p.stdout or ""):
            r = json.loads(next(x for x in p.stdout.splitlines() if x.startswith("{")))
            if str(r.get("decoder", "")).endswith("-keep") and int(r.get("pictures") or 0) >= 3:
                plan = "keep"
    except Exception as exc:  # noqa: BLE001
        logging.warning("decoder probe av-keep failed: %r", exc)
    logging.info("decoder plan (libav) %s", plan)
    try:
        cache.write_text(json.dumps({"key": key, "plan": plan}), encoding="utf-8")
    except OSError:
        pass
    return plan


def vt_plan() -> str:
    """Mac only: which VideoToolbox mode is safe here - 'scaled' (GPU decode + GPU scaling), 'full' (GPU decode,
    scaled in software) or 'none'. Each mode is tried once in a child process and the answer is remembered per
    bridge version and macOS version. Virtual Macs without the GPU scaler crash in 'scaled'; real Macs pass."""
    if sys.platform != "darwin":
        return "none"
    import platform
    key = f"{BRIDGE_VERSION}|{platform.mac_ver()[0]}|{platform.machine()}"
    cache = L.address_book_path().with_name("atv_bridge_decoder.json")
    try:
        saved = json.loads(cache.read_text(encoding="utf-8"))
        if saved.get("key") == key and saved.get("plan") in ("scaled", "full", "none"):
            return saved["plan"]
    except (OSError, ValueError):
        pass
    import subprocess
    plan, costs = "none", {}
    for mode, kind in (("scaled", "vt"), ("full", "vt-full")):
        try:
            p = subprocess.run([*_self_cmd(), "probe-decoder", kind], capture_output=True, text=True, timeout=90,
                               check=False, **NO_WINDOW)
            logging.info("decoder probe %s: exit %s %s", kind, p.returncode, (p.stdout or "")[-300:])
            if p.returncode == 0 and "probe ok" in (p.stdout or ""):
                r = json.loads(next(x for x in p.stdout.splitlines() if x.startswith("{")))
                # work per second for a moving picture: every frame decoded (up to 60/s), ~15 pictures/s handed
                # over; 'full' pictures still need scaling in software (~35 ms each at 4K)
                extra = 35.0 if mode == "full" else 2.0
                costs[mode] = float(r.get("decode_ms") or 99) * 60 + (float(r.get("convert_ms") or 0) + extra) * 15
        except Exception as exc:  # noqa: BLE001
            logging.warning("decoder probe %s failed: %r", kind, exc)
    if costs:
        plan = min(costs, key=costs.get)
    logging.info("decoder plan %s (costs %s)", plan, costs)
    try:
        cache.write_text(json.dumps({"key": key, "plan": plan}), encoding="utf-8")
    except OSError:
        pass
    _status(f"Video decoder on this Mac: {plan}")
    return plan


# ------------------------------------------------------------------------------------------------ video
def bgra_to_jpeg(bgra: bytes, w: int, h: int, width: int) -> tuple[bytes, int, int]:
    from PIL import Image
    im = Image.frombuffer("RGBA", (w, h), bgra, "raw", "BGRA", 0, 1).convert("RGB")
    if width and w > width:
        factor = w // width
        if factor > 1:
            im = im.reduce(factor)             # box average: fast (~30 ms for 4K) and keeps text readable
        if im.width > width * 1.15:
            im = im.resize((width, max(1, round(im.height * width / im.width))), Image.Resampling.BILINEAR)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=80)
    return buf.getvalue(), im.width, im.height


def _free_port() -> int:
    import socket
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


_ORIG_VIDEO_BLOB = None


def request_video_size(size: Optional[tuple[int, int]]) -> None:
    """Ask the Apple TV's encoder for a smaller picture (VideoSettings f4/f5 = customVideoWidth/Height, field
    numbers from pymobiledevice3's own notes). NOT PROVEN on tvOS: the caller falls back to the default size when the
    stream does not start. None restores the original offer."""
    global _ORIG_VIDEO_BLOB
    import inspect
    from pymobiledevice3.remote.core_device import media_stream_offer as mso
    if _ORIG_VIDEO_BLOB is None:
        _ORIG_VIDEO_BLOB = mso.build_media_blob_video
    if size is None:
        mso.build_media_blob_video = _ORIG_VIDEO_BLOB
        return
    w, h = size
    orig = _ORIG_VIDEO_BLOB
    sig = inspect.signature(orig)

    def sized(*args: Any, **kwargs: Any) -> bytes:
        b = sig.bind(*args, **kwargs)
        b.apply_defaults()
        a = b.arguments
        settings = (
            mso._tag(1, 0) + mso._varint_padded(a["session_id"], 5)
            + mso._f_varint(2, 1 if a["allow_rtcp_fb"] else 0)
            + mso._f_bytes(3, mso._codec_bank(a["hevc_payload_type"], a["hevc_features"], 1, res_pair_count=4))
            + mso._f_bytes(3, mso._codec_bank(a["avc_payload_type"], a["avc_features"], 14, res_pair_count=2))
            + mso._f_varint(4, w) + mso._f_varint(5, h)
            + (mso._f_varint(6, a["tiles_per_frame"]) if a["tiles_per_frame"] != 1 else b"")
            + mso._f_varint(7, 1 if a["ltrp_enabled"] else 0)
            + mso._f_varint(8, 63)
            + (mso._f_varint(10, 1) if a["fec_enabled"] else b"")
            + (mso._f_varint(11, 1) if a["rtx_enabled"] else b"")
            + mso._f_varint(12, 1))
        return mso._build_top_level(settings_field=5, settings_body=settings, decoder_name=a["decoder_name"],
                                    timestamp=a["timestamp"], bitrate_tiers=a["bitrate_tiers"])
    mso.build_media_blob_video = sized


async def video(host: str, record: str, ddi: str, fps: float, width: int, stop: threading.Event,
                size: Optional[tuple[int, int]] = None) -> None:
    """The live picture decoded in this process: the device's HEVC stream -> VideoToolbox (Mac) or libav (Windows)
    -> newest frame -> JPEG at up to `fps`. Uses pymobiledevice3's VNC server for the stream and decoder; its VNC
    port only listens on 127.0.0.1 and nothing connects to it. `size` asks the Apple TV for a smaller picture (less
    decoding for a live wall); if the stream does not start that way it is started again at the default size."""
    from packaging.version import Version
    tunnel, rsd = await connect(host, record)
    try:
        if Version(str(rsd.product_version)) < Version("27.0"):
            raise Stop(f"LIVE VIDEO NEEDS TVOS 27 OR LATER (THIS APPLE TV RUNS {rsd.product_version})")
        await ensure_image(rsd, ddi)
        if "com.apple.coredevice.displayservice" not in L.services(rsd):
            raise Stop("THE APPLE TV DOES NOT OFFER LIVE VIDEO (DISPLAY SERVICE MISSING)")
        loop = asyncio.get_running_loop()

        def _no_signals(*_a: Any, **_k: Any) -> None:
            raise NotImplementedError
        loop.add_signal_handler = _no_signals  # type: ignore[method-assign]
        if size:
            request_video_size(size)
            try:
                if await _stream(rsd, fps, width, stop, first_frame_timeout=20, requested=size):
                    return
            except Stop:
                raise
            except Exception as exc:  # noqa: BLE001
                logging.warning("smaller video size %sx%s refused: %r", size[0], size[1], exc)
            finally:
                request_video_size(None)
            if stop.is_set():
                return
            _status("The Apple TV did not accept the smaller size - using its normal size")
        await _stream(rsd, fps, width, stop, first_frame_timeout=45, requested=None)
    finally:
        await close_tunnel(tunnel)


async def _stream(rsd, fps: float, width: int, stop: threading.Event, first_frame_timeout: float,
                  requested: Optional[tuple[int, int]]) -> bool:
    """Run one stream until stop. Returns False if no picture arrived within first_frame_timeout (caller may retry)."""
    from pymobiledevice3.remote.core_device.vnc_server import VncStreamServer
    server = VncStreamServer(rsd, bind="127.0.0.1", port=_free_port(), audio=False)
    # our decoder: hardware where possible, scaled to `width` on the GPU / in the decoder, newest picture only
    make = fastdecode.factory(width, fps, report=lambda d: emit("decoder", **d),
                              prefer=os.environ.get("ATV_BRIDGE_DECODER", "auto"),
                              vt_mode=await asyncio.to_thread(vt_plan) if sys.platform == "darwin" else "none",
                              av_mode=await asyncio.to_thread(av_plan) if sys.platform != "darwin" else "copy")
    server._transcoder_cls = make
    task = asyncio.create_task(server.serve())
    last_stats = time.perf_counter()
    last_restart = 0.0
    t0 = time.perf_counter()
    last, announced = -1, False
    period = 1.0 / max(0.5, min(fps, 30.0))
    try:
        while not stop.is_set() and not task.done():
            tick = time.perf_counter()
            n = getattr(server, "_frames_emitted", 0)
            frame = getattr(server, "_latest_frame", None)
            if frame is not None and n != last:
                last = n
                w, h = server._fb_width, server._fb_height
                jpeg, jw, jh = await asyncio.to_thread(bgra_to_jpeg, frame, w, h, width)
                if not announced:
                    emit("live", url="", started_s=round(time.perf_counter() - t0, 1), source_width=w,
                         source_height=h, requested=f"{requested[0]}x{requested[1]}" if requested else "")
                    logging.info("first frame %sx%s after %.1f s (requested %s)", w, h, time.perf_counter() - t0,
                                 requested)
                    announced = True
                emit("frame", jpeg=base64.b64encode(jpeg).decode(), width=jw, height=jh, live=True,
                     source_width=w, source_height=h)
            elif not announced and time.perf_counter() - t0 > first_frame_timeout:
                if requested:
                    return False
                raise Stop(f"THE LIVE PICTURE DID NOT START WITHIN {first_frame_timeout:.0f} SECONDS")
            d = make.made[-1] if make.made else None
            # 0.32.0: what the decoder is doing, every 2 s whatever else happens (before: only between frames, so a
            # busy stream never reported) - with the rate the Apple TV is actually sending
            if d is not None and hasattr(d, "stats") and time.perf_counter() - last_stats > 2:
                last_stats = time.perf_counter()
                snap = d.stats.snapshot()
                with contextlib.suppress(Exception):
                    snap["incoming_fps"] = round(d.incoming_fps(), 1)
                    snap["backlog_s"] = round(d.backlog_s(), 2)
                emit("stats", **snap)
            # 0.32.0: the decoder fell too far behind and dropped its backlog: restart the stream so it begins again
            # from a keyframe (the Apple TV ignores keyframe requests; a new stream always starts with one)
            if d is not None and getattr(d, "needs_restart", False) and time.perf_counter() - last_restart > 8 \
                    and hasattr(server, "_switch_video"):
                d.needs_restart = False
                last_restart = time.perf_counter()
                logging.info("restarting the stream to catch up")
                try:
                    await server._switch_video()
                except Exception as exc:  # noqa: BLE001 - the decoder also resumes at the next keyframe by itself
                    logging.warning("stream restart failed: %r", exc)
            await asyncio.sleep(max(0.01, period - (time.perf_counter() - tick)))
        if task.done() and task.exception() is not None:
            if requested and not announced:
                return False
            raise task.exception()  # type: ignore[misc]
        return True
    finally:
        if not task.done():
            task.cancel()
            try:
                await asyncio.wait_for(task, timeout=6)
            except BaseException:  # noqa: BLE001
                pass


# ------------------------------------------------------------------------------------------------ live
async def live(host: str, record: str, ddi: str, port: int, stop: threading.Event) -> None:
    from packaging.version import Version
    from pymobiledevice3.remote.core_device.screen_stream import ScreenStreamServer
    tunnel, rsd = await connect(host, record)
    try:
        if Version(str(rsd.product_version)) < Version("27.0"):
            raise Stop(f"LIVE VIDEO NEEDS TVOS 27 OR LATER (THIS APPLE TV RUNS {rsd.product_version})")
        await ensure_image(rsd, ddi)
        if "com.apple.coredevice.displayservice" not in L.services(rsd):
            raise Stop("THE APPLE TV DOES NOT OFFER LIVE VIDEO (DISPLAY SERVICE MISSING)")
        loop = asyncio.get_running_loop()

        def _no_signals(*_a: Any, **_k: Any) -> None:   # the server's Ctrl+C handlers are not wanted here
            raise NotImplementedError
        loop.add_signal_handler = _no_signals  # type: ignore[method-assign]
        server = ScreenStreamServer(rsd, bind="127.0.0.1", http_port=port, audio_default_on=False)
        task = asyncio.create_task(server.serve())
        t0 = time.perf_counter()
        announced = False
        while not stop.is_set() and not task.done():
            if not announced and (getattr(server, "_rtp_frames_received", 0) > 0 or time.perf_counter() - t0 > 3):
                emit("live", url=f"http://127.0.0.1:{port}/", started_s=round(time.perf_counter() - t0, 1))
                announced = True
            await asyncio.sleep(0.25)
        if task.done() and task.exception() is not None:
            raise task.exception()  # type: ignore[misc]
        task.cancel()
        try:
            await asyncio.wait_for(task, timeout=6)
        except BaseException:  # noqa: BLE001
            pass
    finally:
        await close_tunnel(tunnel)


# ------------------------------------------------------------------------------------------------ main
def selftest(result_file: Optional[str]) -> int:
    lines = []
    try:
        import importlib.resources

        import PIL  # noqa: F401
        import pmd_pytcp  # noqa: F401
        import pymobiledevice3.remote.core_device.screen_capture_service  # noqa: F401
        import pymobiledevice3.remote.core_device.screen_stream  # noqa: F401
        import pymobiledevice3.remote.userspace_tunnel  # noqa: F401
        import pymobiledevice3.services.cryptexd  # noqa: F401
        from pymobiledevice3.pair_records import iter_remote_paired_identifiers
        res = [f.name for f in importlib.resources.files("pymobiledevice3.resources").iterdir()]
        assert "serve_web" in res, f"live viewer files missing: {res}"
        list(iter_remote_paired_identifiers())
        L.address_book_path()
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (3840, 2160), (10, 20, 30)).save(buf, "PNG")
        jpeg, w, h = to_jpeg(buf.getvalue(), 640)
        assert (w, h) == (640, 360) and jpeg[:2] == b"\xff\xd8", (w, h)
        import pymobiledevice3.remote.core_device.vnc_server as vnc
        dec = vnc._resolve_decoder("auto")
        bj, bw, bh = bgra_to_jpeg(bytes(3840 * 2160 * 4), 3840, 2160, 1280)
        assert (bw, bh) == (1280, 720) and bj[:2] == b"\xff\xd8"
        from pymobiledevice3.remote.core_device import media_stream_offer as mso
        plain = mso.build_media_blob_video(123)
        request_video_size((1280, 720))
        sized = mso.build_media_blob_video(123)
        request_video_size(None)
        assert sized != plain and len(sized) > len(plain) and mso.build_media_blob_video(123) == plain
        lines += [f"decoder: {dec.__module__}", "sized offer ok"]
        import subprocess
        modes = ["vt", "vt-full"] if sys.platform == "darwin" else ["av"]
        passed = []
        for m in modes:
            p = subprocess.run([*_self_cmd(), "probe-decoder", m], capture_output=True, text=True, timeout=120,
                               check=False, **NO_WINDOW)
            res = next((x for x in (p.stdout or "").splitlines() if x.startswith("{")), f"(exit {p.returncode})")
            lines.append(f"fast decode {m}: exit {p.returncode} {res}")
            if p.returncode == 0:
                passed.append(m)
        lines.append(f"decoders usable here: {passed or 'none'}")
        if sys.platform != "darwin":          # build Macs are virtual (no GPU scaler); Windows must decode
            assert passed, "the fast decoder failed on this build machine"
        lines += [f"bridge {BRIDGE_VERSION}", f"viewer resources: {len(res)}", "jpeg ok", "selftest ok"]
        code = 0
    except Exception:  # noqa: BLE001
        lines.append("selftest FAILED\n" + traceback.format_exc())
        code = 1
    text = "\n".join(lines)
    if result_file:
        Path(result_file).write_text(text, encoding="utf-8")
    else:
        print(text)
    return code


def bench_cmd(argv: list) -> int:
    """How fast this computer decodes the Apple TV's 4K stream with each decoder (a 2-second 60 fps 4K test clip
    shipped with the bridge). Prints one JSON line per decoder."""
    p = argparse.ArgumentParser(prog="atv-screen-bridge bench")
    p.add_argument("--width", type=int, default=640)
    p.add_argument("--fps", type=float, default=6.0)
    p.add_argument("--clip", default="")
    a = p.parse_args(argv)
    here = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
    clip = Path(a.clip) if a.clip else here / "bench" / "sample_4k.hevc"
    if not clip.is_file():
        emit("error", message=f"test clip missing: {clip}")
        return 1
    kinds = (["vt", "vt-full"] if sys.platform == "darwin" else ["av-sw"] + [f"av-{k}" for k in fastdecode._hw_available()]) \
        + ["pmd3"]
    emit("bench_start", clip=str(clip), cpus=os.cpu_count(), platform=sys.platform, hw=fastdecode._hw_available())
    import subprocess
    for kind in kinds:            # each in its own process: a decoder that crashes cannot stop the others
        try:
            p = subprocess.run([*_self_cmd(), "bench-one", kind, str(a.width), f"{a.fps:g}", str(clip)],
                               capture_output=True, text=True, timeout=180, check=False, **NO_WINDOW)
            line = next((x for x in reversed((p.stdout or "").splitlines()) if x.startswith("{")), "")
            emit("bench", **(json.loads(line) if line else {"decoder": kind, "error": f"crashed (exit {p.returncode})"}))
        except Exception as exc:  # noqa: BLE001
            emit("bench", decoder=kind, error=repr(exc)[:200])
    return 0


def _hide_child_windows() -> None:
    """Windows: this helper runs without a console, so any console program started from inside it (by us or by a
    library) would get a NEW visible window. Make CREATE_NO_WINDOW the default for every child process."""
    if sys.platform != "win32":
        return
    import subprocess
    if getattr(subprocess.Popen, "_bridge_no_window", False):
        return
    original = subprocess.Popen.__init__

    def __init__(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        flags = kwargs.get("creationflags", 0) or 0
        if not flags & (0x00000008 | 0x00000010):
            kwargs["creationflags"] = flags | 0x08000000
        original(self, *args, **kwargs)

    subprocess.Popen.__init__ = __init__  # type: ignore[method-assign]
    subprocess.Popen._bridge_no_window = True  # type: ignore[attr-defined]


def main(argv: Optional[list] = None) -> int:
    _hide_child_windows()
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["--selftest"]:
        return selftest(argv[1] if len(argv) > 1 else None)
    if argv[:1] == ["bench"]:
        return bench_cmd(argv[1:])
    if argv[:1] == ["bench-one"]:            # bench-one KIND WIDTH FPS CLIP
        kind, width, fps, clip = argv[1], int(argv[2]), float(argv[3]), argv[4]
        print(json.dumps(fastdecode.bench(Path(clip).read_bytes(), width, fps, [kind])[0]))
        return 0
    if argv[:1] == ["probe-decoder"]:
        return probe_cmd(argv[1:])
    if argv[:1] == ["--version"]:
        print(BRIDGE_VERSION)
        return 0
    p = argparse.ArgumentParser(prog="atv-screen-bridge")
    p.add_argument("command", choices=["pair", "snap", "video", "live", "info"])
    p.add_argument("--host", required=True)
    p.add_argument("--record", default="")
    p.add_argument("--ddi", default="")
    p.add_argument("--interval", type=float, default=15.0)
    p.add_argument("--width", type=int, default=640)
    p.add_argument("--port", type=int, default=0)
    p.add_argument("--fps", type=float, default=15.0)
    p.add_argument("--request-size", default="", help="WxH: ask the Apple TV for a smaller video (falls back)")
    p.add_argument("--log", default="")
    a = p.parse_args(argv)
    if a.log:
        logging.basicConfig(filename=a.log, level=logging.INFO, force=True,
                            format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    stop = threading.Event()
    if a.command != "pair":
        watch_stdin(stop.set)
    try:
        if a.command == "pair":
            asyncio.run(pair(a.host))
        elif a.command == "info":
            asyncio.run(info(a.host, a.record))
        elif a.command == "snap":
            asyncio.run(snap(a.host, a.record, a.ddi, max(2.0, a.interval), a.width, stop))
        elif a.command == "video":
            req = tuple(int(x) for x in a.request_size.lower().split("x")) if a.request_size else None
            asyncio.run(video(a.host, a.record, a.ddi, a.fps, a.width or 1280, stop, req))  # type: ignore[arg-type]
        else:
            asyncio.run(live(a.host, a.record, a.ddi, a.port, stop))
        return 0
    except Stop as exc:
        emit("error", message=str(exc))
        return 2
    except Exception as exc:  # noqa: BLE001
        logging.error("bridge failed\n%s", traceback.format_exc())
        emit("error", message=f"{type(exc).__name__}: {exc}"[:400])
        return 1


if __name__ == "__main__":
    if os.environ.get("PYTHONUNBUFFERED") is None:
        try:
            sys.stdout.reconfigure(line_buffering=True)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass
    sys.exit(main())
