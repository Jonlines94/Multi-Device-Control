"""Network video preview frames for the Screen Wall (0.12.0).

A device can be associated with a legitimate network preview - for example the preview / monitor output of an AV
distribution system, an IP encoder or a multiviewer. No manufacturer is hard-coded; only the transport matters:

    HTTP_SNAPSHOT   a URL that returns one JPEG / PNG per request            (pure Python, nothing to install)
    MJPEG           multipart/x-mixed-replace or a raw concatenated JPEG stream (pure Python, nothing to install)
    RTSP / HLS / SRT  decoded by FFmpeg when an `ffmpeg` binary is available (NOT bundled in this build)
    UDP             0.25.0: an MPEG transport stream sent by UDP (or RTP), multicast or unicast - what IPTV / RF
                    encoder-modulators such as the ZeeVee HDb2880i send (one programme per input, MPEG-2 or H.264,
                    about 20 Mbps for 1080). Decoded by FFmpeg. The computer joins the multicast group on the
                    network card chosen with `?localaddr=<this computer's IP on that VLAN>`.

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

SOURCE_TYPES = ("HTTP_SNAPSHOT", "MJPEG", "RTSP", "HLS", "SRT", "UDP")
FFMPEG_TYPES = ("RTSP", "HLS", "SRT", "UDP")
SCHEMES = {"HTTP_SNAPSHOT": ("http", "https"), "MJPEG": ("http", "https"), "RTSP": ("rtsp", "rtsps"),
           "HLS": ("http", "https"), "SRT": ("srt",), "UDP": ("udp", "rtp")}
TYPE_LABELS = {"HTTP_SNAPSHOT": "HTTP snapshot (one picture per request)", "MJPEG": "MJPEG stream",
               "RTSP": "RTSP stream (cameras, encoders)", "HLS": "HLS stream", "SRT": "SRT stream",
               "UDP": "UDP / RTP multicast (IPTV encoders, ZeeVee)"}
# The only options a UDP / RTP address may carry (FFmpeg udp protocol options): which network card to join the
# group on, source-specific multicast, and receive buffering. Anything else is refused.
UDP_OPTIONS = {"localaddr", "sources", "block", "fifo_size", "buffer_size", "overrun_nonfatal", "timeout", "reuse"}
UDP_DEFAULTS = {"fifo_size": "1000000", "overrun_nonfatal": "1", "buffer_size": "8388608", "timeout": "8000000"}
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
    if source_type == "UDP":
        return _validate_udp(a, u)
    if not u.hostname:
        raise SourceError("STREAM ADDRESS HAS NO HOST")
    if u.username or u.password:
        raise SourceError("DO NOT PUT A USER NAME OR PASSWORD IN THE ADDRESS - ENTER THEM IN THE AUTHENTICATION FIELDS")
    return a


def _validate_udp(a: str, u) -> str:
    """udp://239.1.2.3:5000 (or VLC's udp://@239.1.2.3:5000) with an optional ?localaddr=<this computer's IP>.
    Returned in the plain form, without the '@'."""
    import ipaddress
    from urllib.parse import parse_qsl, urlencode
    host = u.hostname or ""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        raise SourceError("A UDP / RTP STREAM NEEDS AN IP ADDRESS, FOR EXAMPLE udp://239.1.1.1:5000") from None
    if ip.version != 4:
        raise SourceError("ONLY IPV4 STREAM ADDRESSES ARE SUPPORTED")
    if ip.is_multicast and ip in ipaddress.ip_network("224.0.0.0/24"):
        raise SourceError("224.0.0.x IS RESERVED FOR NETWORK PROTOCOLS - USE THE ENCODER'S STREAM ADDRESS")
    try:
        port = u.port
    except ValueError:
        port = None
    if not port:
        raise SourceError("A UDP / RTP STREAM NEEDS A PORT, FOR EXAMPLE udp://239.1.1.1:5000")
    q = []
    for k, v in parse_qsl(u.query, keep_blank_values=True):
        if k not in UDP_OPTIONS:
            raise SourceError(f"'{k}' IS NOT ALLOWED IN A UDP ADDRESS (ALLOWED: {', '.join(sorted(UDP_OPTIONS))})")
        if k == "localaddr":
            try:
                ipaddress.IPv4Address(v)
            except ValueError:
                raise SourceError("THE NETWORK CARD (localaddr) MUST BE THIS COMPUTER'S IPV4 ADDRESS") from None
        q.append((k, v))
    return f"{u.scheme.lower()}://{host}:{port}" + (f"?{urlencode(q)}" if q else "")


def udp_input_url(url: str) -> str:
    """The address FFmpeg opens: receive buffering and an 8 s no-data timeout added unless already given."""
    from urllib.parse import parse_qsl, urlencode
    u = urlsplit(url)
    q = dict(parse_qsl(u.query, keep_blank_values=True))
    for k, v in UDP_DEFAULTS.items():
        q.setdefault(k, v)
    if u.scheme == "rtp":     # the rtp protocol takes a smaller option set
        q = {k: v for k, v in q.items() if k in ("localaddr", "sources", "buffer_size", "timeout", "fifo_size", "overrun_nonfatal")}
    return urlunsplit((u.scheme, f"{u.hostname}:{u.port}", "", urlencode(q), ""))


def local_interfaces() -> list:
    """This computer's IPv4 addresses (for choosing the network card a multicast is joined on)."""
    out = []
    try:
        import psutil
        stats = psutil.net_if_stats()
        for name, addrs in psutil.net_if_addrs().items():
            up = stats.get(name).isup if stats.get(name) else True
            for a in addrs:
                if getattr(a.family, "name", str(a.family)) == "AF_INET" and not a.address.startswith("127."):
                    out.append({"name": name, "address": a.address, "netmask": a.netmask, "up": bool(up)})
    except Exception:  # noqa: BLE001 - psutil missing or an odd adapter: offer none rather than fail
        return []
    return sorted(out, key=lambda x: (not x["up"], x["name"].lower(), x["address"]))


def explain_ffmpeg_error(source_type: str, text: str, url: str = "") -> str:
    """Turn FFmpeg's last error line into something an engineer can act on."""
    t = (text or "").lower()
    if source_type == "UDP":
        where = safe_label(url) if url else "THE STREAM ADDRESS"
        if not t or "timed out" in t or "end of file" in t or "no output" in t or "input/output error" in t:
            return (f"NOTHING ARRIVED ON {where} IN 8 SECONDS. CHECK THE ENCODER SENDS TO THIS ADDRESS AND PORT, THAT THIS "
                    "COMPUTER IS ON THE STREAM'S VLAN (OR MULTICAST IS ROUTED TO IT, IGMP), THE RIGHT NETWORK CARD IS "
                    "CHOSEN, AND WINDOWS FIREWALL ALLOWS FFMPEG TO RECEIVE (INBOUND UDP)")
        if "cannot assign requested address" in t or "invalid argument" in t:
            return "THE CHOSEN NETWORK CARD CANNOT JOIN THIS STREAM - CHOOSE THE CARD ON THE STREAM'S VLAN"
        if "address already in use" in t or "only one usage" in t:
            return "ANOTHER PROGRAM ON THIS COMPUTER IS ALREADY RECEIVING ON THIS PORT WITHOUT SHARING IT"
        if "could not find codec parameters" in t or "invalid data" in t:
            return "PACKETS ARRIVED BUT THEY ARE NOT A VIDEO TRANSPORT STREAM FFMPEG CAN READ - CHECK THE ENCODER'S OUTPUT FORMAT"
    return ""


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
    vf = f"fps={fps:g},scale={int(width)}:-2"
    if source_type == "UDP":
        # an encoder's transport stream: give FFmpeg enough to find the programme (MPEG-2 1080 at ~20 Mbps), take
        # the first video track, and deinterlace only frames the encoder marks as interlaced (1080i inputs)
        cmd += ["-fflags", "+discardcorrupt", "-analyzeduration", "1500000", "-probesize", "6000000"]
        url = udp_input_url(url)
        vf = f"yadif=deint=interlaced,{vf}"
        cmd += ["-i", url, "-map", "0:v:0", "-an", "-sn", "-vf", vf, "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "6", "-"]
        return cmd
    cmd += ["-i", url, "-an", "-vf", vf, "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "6", "-"]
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
        raise SourceError("FFMPEG IS NOT INSTALLED - RTSP, HLS, SRT AND UDP NEED IT")
    cmd = ffmpeg_command(ff, source_type, url if source_type == "UDP" else with_credentials(url, auth), fps, width)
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
        plain = explain_ffmpeg_error(source_type, "\n".join(msg[-4:]) if msg else "", url)
        if plain:
            raise SourceError(plain)
        from app.services.redaction import redact
        raise SourceError(f"FFMPEG STOPPED: {redact(hint)}")
