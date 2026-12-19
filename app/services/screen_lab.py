"""SCREEN CAPTURE LAB: engineering tool that tries every legitimate way to obtain a picture from a managed device
and records, per method: connection, pairing requirement, permission, first frame, resolution, fps, latency.

A method that returns a frame reports FRAME RECEIVED. It becomes PASS only when the engineer confirms that the
picture matches what is visibly on the physical device (change something on the TV, see it change here) - the
same rule as the Google TV Text Lab. Test patterns, artwork and metadata never count.

Nothing is recorded to disk except the final JSON report the engineer exports. Frames live in memory (last 24).
The ADB probe exists ONLY here (rank D, developer configuration); it is never used by the Screen Wall.
"""
from __future__ import annotations

import asyncio
import shutil
import socket
import subprocess
import threading
import time
import uuid
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional

from app.services import apple_capture
from app.services import network_video as nv
from app.services import screen_source as ss

RANKS = {"A": "automatic after normal pairing", "B": "one-time permission", "C": "one-time device configuration",
         "D": "developer configuration", "E": "external hardware"}

METHODS: List[Dict[str, Any]] = [
    {"id": "network.configured", "platform": "ANY", "label": "Configured network video source", "rank": "E",
     "connection": "HTTP snapshot / MJPEG / RTSP / HLS / SRT (from the AV system's preview output)",
     "pairing": "none", "permission": "stream user name / password if the source needs them", "frame": True},
    {"id": "apple.mdns_unicast", "platform": "APPLE_TV", "label": "Services the Apple TV advertises (direct query, works across subnets)", "rank": "-",
     "connection": "unicast DNS-SD to UDP 5353 on the device", "pairing": "none", "permission": "none", "frame": False},
    {"id": "apple.bonjour", "platform": "APPLE_TV", "label": "Services the Apple TV advertises (Bonjour)", "rank": "-",
     "connection": "mDNS", "pairing": "none", "permission": "none", "frame": False},
    {"id": "apple.rsd_services", "platform": "APPLE_TV", "label": "RemoteXPC service list over the paired tunnel", "rank": "C",
     "connection": "RemotePairing + encrypted tunnel + RSD", "pairing": "PIN shown by the Apple TV (Remote App and Devices)",
     "permission": "elevated process for the tunnel adapter; pymobiledevice3 installed separately", "frame": False},
    {"id": "apple.coredevice", "platform": "APPLE_TV", "label": "CoreDevice screenshot service", "rank": "C",
     "connection": "RemotePairing tunnel -> com.apple.coredevice.screencaptureservice", "pairing": "PIN shown by the Apple TV",
     "permission": "elevated process; pymobiledevice3 installed separately", "frame": True},
    {"id": "apple.dvt", "platform": "APPLE_TV", "label": "DVT screenshot channel", "rank": "C",
     "connection": "RemotePairing tunnel -> instruments dtservicehub screenshot", "pairing": "PIN shown by the Apple TV",
     "permission": "elevated process; may need a developer disk image; pymobiledevice3 installed separately", "frame": True},
    {"id": "apple.mac_airplay", "platform": "APPLE_TV", "label": "Mac AirPlay screen (the QuickTime method)", "rank": "B",
     "connection": "AirPlay screen source on this Mac (same as QuickTime Player > New Movie Recording)",
     "pairing": "AirPlay code shown by the Apple TV (first time only)",
     "permission": "Mac only; Camera permission for this app (asked once)", "frame": True},
    {"id": "google.remote_v2", "platform": "ANDROID_TV", "label": "Android TV Remote v2 screenshot message", "rank": "A",
     "connection": "TLS 6466 / 6467", "pairing": "normal pairing", "permission": "none", "frame": False},
    {"id": "google.ports", "platform": "ANDROID_TV", "label": "Open local service ports", "rank": "-",
     "connection": "TCP", "pairing": "none", "permission": "none", "frame": False},
    {"id": "google.adb", "platform": "ANDROID_TV", "label": "ADB screencap (lab only)", "rank": "D",
     "connection": "ADB over network (TLS, wireless debugging)", "pairing": "6-digit ADB pairing code",
     "permission": "Developer options + Wireless debugging on the TV; adb on this computer", "frame": True},
]


def methods_for(provider: str) -> List[Dict[str, Any]]:
    return [dict(m, rank_text=RANKS.get(m["rank"], "")) for m in METHODS if m["platform"] in ("ANY", provider)]


class Lab:
    def __init__(self) -> None:
        self._frames: "OrderedDict[str, nv.Frame]" = OrderedDict()
        self.runs: List[Dict[str, Any]] = []
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="screenlab")

    # ---- frames
    def keep(self, f: nv.Frame) -> str:
        fid = uuid.uuid4().hex[:12]
        with self._lock:
            self._frames[fid] = f
            while len(self._frames) > 24:
                self._frames.popitem(last=False)
        return fid

    def frame(self, fid: str) -> Optional[nv.Frame]:
        with self._lock:
            return self._frames.get(fid)

    # ---- running
    def run(self, device: Dict[str, Any], method_id: str, options: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        meta = next((m for m in METHODS if m["id"] == method_id), None)
        if meta is None or meta["platform"] not in ("ANY", device.get("provider")):
            raise KeyError(method_id)
        t0 = time.time()
        res: Dict[str, Any] = {"run_id": uuid.uuid4().hex[:10], "method": method_id, "label": meta["label"],
                               "rank": meta["rank"], "connection": meta["connection"], "pairing": meta["pairing"],
                               "permission": meta["permission"], "device_id": device["id"], "device": device["room_name"],
                               "platform": device.get("platform"), "status": "FAIL", "first_frame": False,
                               "first_frame_ms": None, "resolution": None, "fps": None, "latency_ms": None,
                               "detail": "", "frame_id": None, "frame_bytes": None, "possibly_blank": None,
                               "confirmed": None, "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
        try:
            getattr(self, "_" + method_id.replace(".", "_"))(device, res, options or {})
        except nv.SourceError as exc:
            res.update(status="FAIL", detail=str(exc))
        except Exception as exc:  # noqa: BLE001 - a lab probe must report, never crash the app
            res.update(status="FAIL", detail=f"PROBE ERROR ({type(exc).__name__})")
        res["total_ms"] = int((time.time() - t0) * 1000)
        with self._lock:
            self.runs.append(res)
            del self.runs[:-200]
        return res

    def _set_frame(self, res: Dict[str, Any], data: bytes, t0: float) -> nv.Frame:
        f = nv.make_frame(data)
        res.update(first_frame=True, first_frame_ms=int((time.time() - t0) * 1000), resolution=f"{f.width}x{f.height}",
                   frame_id=self.keep(f), frame_bytes=len(f.data), possibly_blank=nv.likely_blank(f),
                   status="FRAME_RECEIVED")
        res["detail"] = "A picture was received. Change something visibly on the device and confirm that this picture changes (CONFIRM)."
        return f

    # ---- methods
    def _network_configured(self, device, res, opts) -> None:
        cfg = device.get("screen_config") or {}
        if cfg.get("mode") not in ("NETWORK_VIDEO", "EXTERNAL_AV"):
            raise nv.SourceError("NO NETWORK VIDEO SOURCE IS CONFIGURED FOR THIS DEVICE")
        src = ss.NetworkVideoScreenSource(device)
        caps = src.get_capabilities()
        if not caps.has_picture:
            raise nv.SourceError(caps.reason or "THE SOURCE IS NOT AVAILABLE")
        t0 = time.time()
        src.start(ss.StreamQuality.TILE)
        try:
            deadline = t0 + 12
            while time.time() < deadline and src.latest_frame() is None:
                time.sleep(0.05)
            f = src.latest_frame()
            if f is None:
                info = src.get_stream_info() or {}
                raise nv.SourceError(info.get("error") or "NO PICTURE ARRIVED WITHIN 12 SECONDS")
            self._set_frame(res, f.data, t0)
            res["first_frame_ms"] = int((f.ts - t0) * 1000)
            time.sleep(3.0)                                      # measure the real frame rate for three seconds
            info = src.get_stream_info() or {}
            res["fps"] = info.get("fps")
            latest = src.latest_frame()
            if latest is not None and latest.seq != f.seq:
                res["frame_id"] = self.keep(latest)
            res["latency_ms"] = res["first_frame_ms"]
        finally:
            src.stop()
        res["detail"] += f" Source: {cfg.get('source_type')} {nv.safe_label(cfg.get('address') or '')}."

    def _apple_mdns_unicast(self, device, res, opts) -> None:
        from app.services import mdns_probe
        r = mdns_probe.probe(device.get("ip"))
        types = r["types"]
        key = [t for t in types if "remotepairing" in t or "mobdev2" in t or t.startswith("_remoted")]
        res["connection"] = "unicast DNS-SD to UDP 5353 on the device"
        if not r["answered"]:
            res.update(status="INFO", services=[], detail="The device did not answer a direct mDNS query on UDP 5353 within 2 s. "
                       "A firewall or VLAN rule between the controller and the Apple TV may block UDP 5353, or the device is unreachable.")
            return
        res.update(status="INFO", services=r["instances"] or [{"type": t} for t in types],
                   detail=f"{len(types)} service types advertised: {', '.join(types) or 'none'}. "
                          + ("Remote-pairing / device-service types present: " + ", ".join(key) + "."
                             if key else "No _remotepairing / _apple-mobdev2 / _remoted service is advertised, so the "
                                         "tunnel route has nothing to connect to in the device's current state "
                                         "(open Settings > Remotes and Devices > Remote App and Devices on the Apple TV and run this again)."))

    def _apple_bonjour(self, device, res, opts) -> None:
        from zeroconf import ServiceBrowser, Zeroconf
        types = ["_remotepairing._tcp.local.", "_remotepairing-manual-pairing._tcp.local.", "_remoted._tcp.local.",
                 "_apple-mobdev2._tcp.local.", "_airplay._tcp.local.", "_companion-link._tcp.local.", "_mediaremotetv._tcp.local."]
        found: List[Dict[str, Any]] = []
        seen_all: list = []
        zc = Zeroconf()
        try:
            class L:
                def add_service(self, z, t, n): self.seen.append((t, n))
                def update_service(self, *a): pass
                def remove_service(self, *a): pass
            listener = L(); listener.seen = []
            browsers = [ServiceBrowser(zc, t, listener) for t in types]
            time.sleep(3.0)
            seen_all = list(listener.seen)
            for t, n in seen_all[:60]:
                info = zc.get_service_info(t, n, timeout=400)
                if info and device.get("ip") in info.parsed_addresses():
                    found.append({"type": t.replace(".local.", ""), "port": info.port,
                                  "properties": sorted(k.decode("utf-8", "replace") for k in (info.properties or {}))})
            for b in browsers:
                b.cancel()
        finally:
            zc.close()
        res["connection"] = "mDNS"
        types_found = sorted({f["type"] for f in found})
        res.update(status="INFO", detail=("ADVERTISED: " + ", ".join(types_found)) if types_found else
                   (f"Multicast Bonjour saw {len(seen_all)} relevant service(s) on this controller's own subnet, none from this device. "
                    "If the Apple TV is on another VLAN that is expected: use the direct (unicast) query method instead."
                    if seen_all else "Multicast Bonjour saw no Apple services at all from this PC, so the Apple TV is probably on a different "
                    "subnet. That does not mean it is unreachable: use the direct (unicast) query method."),
                   services=found)

    def _apple_mac_airplay(self, device, res, opts) -> None:
        from app.services import mac_airplay as ma
        ok, why = ma.available()
        if not ok:
            res.update(status="INFO", detail=why)
            return
        try:
            sources = ma.list_sources(wait=float(opts.get("wait", 8)))
        except ma.AirPlayError as exc:
            raise nv.SourceError(str(exc)) from exc
        res["sources"] = [{"name": s.get("name"), "model": s.get("model"), "apple_tv_like": s.get("apple_tv_like")}
                          for s in sources]
        src = ma.match_source(sources, device)
        if src is None:
            seen = ", ".join(s.get("name", "?") for s in sources) or "none"
            raise nv.SourceError(
                f"THIS APPLE TV IS NOT LISTED AS A VIDEO SOURCE ON THIS MAC (SOURCES SEEN: {seen}). Check it is on and on the "
                "same network as this Mac, and that it appears in QuickTime Player > File > New Movie Recording.")
        t0 = time.time()
        try:
            stats, jpeg = ma.capture_sample(src["id"], seconds=float(opts.get("seconds", 3)))
        except ma.AirPlayError as exc:
            raise nv.SourceError(str(exc)) from exc
        if not jpeg:
            raise nv.SourceError("THE SOURCE OPENED BUT NO PICTURE WAS SAVED")
        self._set_frame(res, jpeg, t0)
        res["first_frame_ms"] = stats.get("first_frame_ms")
        res["latency_ms"] = stats.get("first_frame_ms")
        res["fps"] = round(float(stats.get("fps") or 0), 1)
        res["detail"] += (f" Source: '{src.get('name')}'"
                          + (" (the only Apple TV listed - check it is the right one)" if src.get("matched_by") == "only_apple_tv" else "")
                          + f". {stats.get('frames', 0)} frames in {opts.get('seconds', 3)} s.")

    def _run_async(self, coro):
        return asyncio.run(coro)

    def _apple_rsd_services(self, device, res, opts) -> None:
        ok, why = apple_capture.available()
        if not ok:
            raise nv.SourceError(why)
        names = self._run_async(apple_capture.rsd_services(device))
        want = [n for n in names if "screen" in n.lower() or "display" in n.lower() or "capture" in n.lower()]
        res.update(status="INFO", services=names, detail=f"{len(names)} services over the tunnel. Capture-related: "
                   + (", ".join(want) if want else "none"))

    def _apple_shot(self, device, res, route) -> None:
        ok, why = apple_capture.available()
        if not ok:
            raise nv.SourceError(why)
        t0 = time.time()
        self._set_frame(res, self._run_async(apple_capture.screenshot_once(device, route)), t0)
        res["latency_ms"] = res["first_frame_ms"]

    def _apple_coredevice(self, device, res, opts) -> None:
        self._apple_shot(device, res, "coredevice")

    def _apple_dvt(self, device, res, opts) -> None:
        self._apple_shot(device, res, "dvt")

    def _google_remote_v2(self, device, res, opts) -> None:
        res.update(status="NOT_SUPPORTED", detail="The Remote v2 protocol (androidtvremote2 0.3.2 remotemessage.proto) has no screenshot, "
                   "preview or image message: only keys, app links, text/IME, volume, voice and device info.")

    def _google_ports(self, device, res, opts) -> None:
        ports = {6466: "Remote v2", 6467: "Remote v2 pairing", 5555: "ADB (classic)", 9551: "Android TV Remote (v1)"}
        ip = device.get("ip")
        out: Dict[int, bool] = {}

        def probe(p: int) -> None:
            try:
                with socket.create_connection((ip, p), timeout=1.2):
                    out[p] = True
            except OSError:
                out[p] = False
        ts = [threading.Thread(target=probe, args=(p,)) for p in ports]
        [t.start() for t in ts]; [t.join() for t in ts]
        open_ = [f"{p} {ports[p]}" for p in sorted(out) if out[p]]
        res.update(status="INFO", services=[{"port": p, "name": ports[p], "open": out[p]} for p in sorted(ports)],
                   detail="Open: " + (", ".join(open_) if open_ else "none of the probed ports") +
                   ". Cast ports are listed for information only; Cast stays OFF.")

    def _google_adb(self, device, res, opts) -> None:
        adb = shutil.which("adb")
        if not adb:
            raise nv.SourceError("ADB IS NOT INSTALLED ON THIS COMPUTER (THIS PROBE IS ENGINEERING-ONLY, RANK D)")
        port = int(opts.get("adb_port") or 5555)
        target = f"{device['ip']}:{port}"
        t0 = time.time()
        kw = {"creationflags": 0x08000000} if hasattr(subprocess, "CREATE_NO_WINDOW") else {}
        c = subprocess.run([adb, "connect", target], capture_output=True, timeout=12, **kw)
        if b"connected" not in c.stdout.lower():
            raise nv.SourceError("ADB COULD NOT CONNECT - DEVELOPER OPTIONS / WIRELESS DEBUGGING MUST BE ON AND PAIRED")
        r = subprocess.run([adb, "-s", target, "exec-out", "screencap", "-p"], capture_output=True, timeout=20, **kw)
        if r.returncode or not r.stdout:
            raise nv.SourceError("ADB CONNECTED BUT SCREENCAP RETURNED NOTHING")
        self._set_frame(res, r.stdout, t0)
        res["latency_ms"] = res["first_frame_ms"]

    # ---- engineer confirmation / report
    def confirm(self, run_id: str, passed: bool) -> Optional[Dict[str, Any]]:
        with self._lock:
            for r in self.runs:
                if r["run_id"] == run_id:
                    r["confirmed"] = bool(passed)
                    if r["status"] == "FRAME_RECEIVED":
                        r["status"] = "PASS" if passed else "FAIL_NOT_MATCHING"
                    return r
        return None

    def report(self) -> Dict[str, Any]:
        with self._lock:
            return {"kind": "screen-capture-lab", "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                    "note": "PASS only when the engineer confirmed the picture matched the physical device.",
                    "ffmpeg": nv.ffmpeg_status(), "runs": [dict(r) for r in self.runs]}


lab = Lab()
