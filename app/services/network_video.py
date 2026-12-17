"""Network video preview frames for the Screen Wall (0.12.0).

A device can be associated with a legitimate network preview - for example the preview / monitor output of an AV
distribution system, an IP encoder or a multiviewer. No manufacturer is hard-coded; only the transport matters:

    HTTP_SNAPSHOT   a URL that returns one JPEG / PNG per request            (pure Python, nothing to install)
    MJPEG           multipart/x-mixed-replace or a raw concatenated JPEG stream (pure Python, nothing to install)
    RTSP / HLS / SRT  decoded by FFmpeg when an `ffmpeg` binary is available (NOT bundled in this build)

Frames are kept in memory only (latest one); nothing is written to disk and nothing is recorded. HDCP / DRM
content is never bypassed here: if the source shows black, the wall shows black.

Credentials: HTTP Basic / Digest are sent as headers and never put in a URL we store or log. For FFmpeg the URL
must carry them (an FFmpeg limitation) - they exist only in the argument list of the child process.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Callable, Iterator, Optional, Tuple
from urllib.parse import quote, urlsplit, urlunsplit

import httpx

SOURCE_TYPES = ("HTTP_SNAPSHOT", "MJPEG", "RTSP", "HLS", "SRT")
FFMPEG_TYPES = ("RTSP", "HLS", "SRT")
SCHEMES = {"HTTP_SNAPSHOT": ("http", "https"), "MJPEG": ("http", "https"), "RTSP": ("rtsp", "rtsps"),
           "HLS": ("http", "https"), "SRT": ("srt",)}
MAX_FRAME_BYTES = 8 * 1024 * 1024
CONNECT_TIMEOUT = 6.0
SOI, EOI = b"\xff\xd8", b"\xff\xd9"
PNG_SIG = b"\x89PNG\r\n\x1a\n"


class SourceError(Exception):
    """Operator-readable reason a frame could not be obtained (never carries credentials)."""


@dataclass
class Frame:
    data: bytes
    mime: str
    width: int
    height: int
    ts: float
    seq: int = 0


# ------------------------------------------------------------------------------ image helpers -- #
def image_size(data: bytes) -> Tuple[int, int, str]:
    """(width, height, mime) from the header of a JPEG or PNG. Raises SourceError for anything else."""
    if data.startswith(PNG_SIG) and len(data) > 24:
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big"), "image/png"
    if data.startswith(SOI):
        i, n = 2, len(data)
        while i + 9 < n:
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7 or marker == 0xFF:
                i += 1 if marker == 0xFF else 2
                continue
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                return int.from_bytes(data[i + 7:i + 9], "big"), int.from_bytes(data[i + 5:i + 7], "big"), "image/jpeg"
            i += 2 + int.from_bytes(data[i + 2:i + 4], "big")
        raise SourceError("THE IMAGE HAS NO READABLE SIZE")
    raise SourceError("THE SOURCE DID NOT RETURN A JPEG OR PNG IMAGE")


def make_frame(data: bytes, seq: int = 0) -> Frame:
    if len(data) > MAX_FRAME_BYTES:
        raise SourceError("THE IMAGE IS TOO LARGE")
    w, h, mime = image_size(data)
    return Frame(data, mime, w, h, time.time(), seq)


def likely_blank(frame: Frame) -> bool:
    """Heuristic only (no decoder in the product): a uniform picture compresses to almost nothing. Used to
    flag a possibly black / protected region in the lab - never to alter or 'fix' a picture."""
    return frame.mime == "image/jpeg" and frame.width * frame.height > 20000 and len(frame.data) < frame.width * frame.height / 120


# ------------------------------------------------------------------------------ address rules -- #
def validate_address(source_type: str, address: str) -> str:
    """Normalise and check a stream address. Credentials do not belong in it (they are stored separately)."""
    if source_type not in SOURCE_TYPES:
        raise SourceError("UNKNOWN SOURCE TYPE")
    a = (address or "").strip()
    if not a or len(a) > 500:
        raise SourceError("STREAM ADDRESS IS REQUIRED")
    try:
        u = urlsplit(a)
    except ValueError:
        raise SourceError("STREAM ADDRESS IS NOT A VALID URL") from None
    if (u.scheme or "").lower() not in SCHEMES[source_type]:
        raise SourceError(f"{source_type.replace('_', ' ')} NEEDS AN ADDRESS STARTING WITH {' OR '.join(s + '://' for s in SCHEMES[source_type])}")
    if not u.hostname:
        raise SourceError("STREAM ADDRESS HAS NO HOST")
    if u.username or u.password:
        raise SourceError("DO NOT PUT A USER NAME OR PASSWORD IN THE ADDRESS - ENTER THEM IN THE AUTHENTICATION FIELDS")
    return a


def safe_label(address: str) -> str:
    """Host + path only (no query string, no credentials) - what may appear in logs and the activity log."""
    try:
        u = urlsplit(address)
        return f"{u.scheme}://{u.hostname}{':' + str(u.port) if u.port else ''}{u.path}"
    except ValueError:
        return "(invalid address)"


# ------------------------------------------------------------------------------ ffmpeg -- #
def find_ffmpeg() -> Optional[str]:
    env = os.environ.get("ATVFC_FFMPEG")
    if env and os.path.isfile(env):
        return env
    here = os.path.dirname(os.path.abspath(__file__))
    for rel in (("..", "..", "tools", "ffmpeg", "ffmpeg.exe"), ("..", "..", "tools", "ffmpeg", "ffmpeg")):
        p = os.path.normpath(os.path.join(here, *rel))
        if os.path.isfile(p):
            return p
    return shutil.which("ffmpeg")


def ffmpeg_status() -> dict:
    p = find_ffmpeg()
    return {"available": bool(p), "path": p or None,
            "note": "RTSP, HLS and SRT sources are decoded by FFmpeg. FFmpeg is not bundled; install it or set ATVFC_FFMPEG."
            if not p else "FFmpeg found."}


# ------------------------------------------------------------------------------ readers -- #
Auth = Optional[Tuple[str, str]]


def _client_auth(auth: Auth, www: str = ""):
    if not auth:
        return None
    if "digest" in www.lower():
        return httpx.DigestAuth(*auth)
    return httpx.BasicAuth(*auth)


def fetch_snapshot(url: str, auth: Auth = None, timeout: float = CONNECT_TIMEOUT) -> bytes:
    """One image over HTTP(S). Tries Basic first, switches to Digest when the server asks for it."""
    try:
        with httpx.Client(timeout=timeout, follow_redirects=False, verify=False) as c:   # AV gear: self-signed certs are normal
            r = c.get(url, auth=_client_auth(auth))
            if r.status_code == 401 and auth:
                r = c.get(url, auth=_client_auth(auth, r.headers.get("www-authenticate", "")))
    except httpx.HTTPError as exc:
        raise SourceError(f"COULD NOT REACH THE SOURCE ({type(exc).__name__})") from None
    if r.status_code in (401, 403):
        raise SourceError("THE SOURCE REFUSED THE USER NAME / PASSWORD" if auth else "THE SOURCE NEEDS A USER NAME AND PASSWORD")
    if r.status_code != 200:
        raise SourceError(f"THE SOURCE ANSWERED HTTP {r.status_code}")
    return r.content


def iter_mjpeg(url: str, auth: Auth, stop: threading.Event) -> Iterator[bytes]:
    """Yield JPEG frames from an MJPEG stream by scanning for JPEG start / end markers (independent of the
    multipart boundary text, which vendors format differently)."""
    try:
        with httpx.Client(timeout=httpx.Timeout(CONNECT_TIMEOUT, read=10.0), follow_redirects=False, verify=False) as c:
            www = ""
            for attempt in (0, 1):
                with c.stream("GET", url, auth=_client_auth(auth, www)) as r:
                    if r.status_code == 401 and auth and attempt == 0:
                        www = r.headers.get("www-authenticate", "")
                        continue
                    if r.status_code in (401, 403):
                        raise SourceError("THE SOURCE REFUSED THE USER NAME / PASSWORD" if auth else "THE SOURCE NEEDS A USER NAME AND PASSWORD")
                    if r.status_code != 200:
                        raise SourceError(f"THE SOURCE ANSWERED HTTP {r.status_code}")
                    buf = bytearray()
                    for chunk in r.iter_bytes(16384):
                        if stop.is_set():
                            return
                        buf += chunk
                        while True:
                            s = buf.find(SOI)
                            if s < 0:
                                del buf[:max(0, len(buf) - 1)]
                                break
                            e = buf.find(EOI, s + 2)
                            if e < 0:
                                if s > 0:
                                    del buf[:s]
                                if len(buf) > MAX_FRAME_BYTES:
                                    raise SourceError("THE STREAM IS NOT MJPEG (NO FRAME BOUNDARIES)")
                                break
                            yield bytes(buf[s:e + 2])
                            del buf[:e + 2]
                    return
    except httpx.HTTPError as exc:
        raise SourceError(f"THE STREAM STOPPED ({type(exc).__name__})") from None


def ffmpeg_command(ffmpeg: str, source_type: str, url: str, fps: float, width: int) -> list:
    # Only network protocols are whitelisted: a hostile address can never make FFmpeg read a local file.
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
           "-protocol_whitelist", "tcp,udp,rtp,rtsp,rtsps,tls,http,https,srt,crypto,hls"]
    if source_type == "RTSP":
        cmd += ["-rtsp_transport", "tcp"]
    cmd += ["-i", url, "-an", "-vf", f"fps={fps:g},scale={int(width)}:-2", "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "6", "-"]
    return cmd


def with_credentials(url: str, auth: Auth) -> str:
    if not auth:
        return url
    u = urlsplit(url)
    host = f"{u.hostname}:{u.port}" if u.port else (u.hostname or "")
    return urlunsplit((u.scheme, f"{quote(auth[0], safe='')}:{quote(auth[1], safe='')}@{host}", u.path, u.query, u.fragment))


def iter_ffmpeg(source_type: str, url: str, auth: Auth, fps: float, width: int, stop: threading.Event,
                holder: Optional[list] = None) -> Iterator[bytes]:
    ff = find_ffmpeg()
    if not ff:
        raise SourceError("FFMPEG IS NOT INSTALLED - RTSP, HLS AND SRT NEED IT")
    cmd = ffmpeg_command(ff, source_type, with_credentials(url, auth), fps, width)
    kw = {"creationflags": 0x08000000} if os.name == "nt" else {}      # CREATE_NO_WINDOW
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, **kw)
    if holder is not None:
        holder.append(p)
    err: list = []
    threading.Thread(target=lambda: err.append(p.stderr.read(2000)), daemon=True).start()
    buf = bytearray()
    try:
        while not stop.is_set():
            chunk = p.stdout.read1(65536) if hasattr(p.stdout, "read1") else p.stdout.read(65536)
            if not chunk:
                break
            buf += chunk
            while True:
                s = buf.find(SOI)
                e = buf.find(EOI, s + 2) if s >= 0 else -1
                if s < 0 or e < 0:
                    break
                yield bytes(buf[s:e + 2])
                del buf[:e + 2]
    finally:
        if p.poll() is None:
            p.kill()
        try:
            p.wait(timeout=3)
        except Exception:  # noqa: BLE001
            pass
    if not stop.is_set():
        msg = (err[0].decode("utf-8", "replace") if err else "").strip().splitlines()
        hint = msg[-1][:120] if msg else "NO OUTPUT"
        from app.services.redaction import redact
        raise SourceError(f"FFMPEG STOPPED: {redact(hint)}")
