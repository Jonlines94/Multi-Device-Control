# Screen capture: engineering investigation (0.12.0)

**What is proven and what is not.** The development environment for this release had **no Apple TV or Google TV
hardware**. Nothing in this document was run against a physical Apple TV or Google TV Streamer. The Apple native route
is **implemented and UNVERIFIED on hardware**. The Google native route is **not implemented**, because no route that
needs no developer mode exists and the only ones that remain need a helper app that has not been built. The network
video route **is implemented and tested**, but only against a local simulated source (which proves the pipeline,
not a device). The **Screen Capture Lab** (`#/screenlab`) is how the physical Apple TV 4K and Google TV Streamer 4K
get tried: run it, then send back the exported JSON report.

Labels used below: **KNOWN** (from open-source code read in this work or Apple documentation), **LIKELY**
(consistent with the code, not confirmed), **UNVERIFIED** (not confirmed anywhere, needs hardware).

## Apple TV 4K (priority 1)

Mechanism, from the open-source `pymobiledevice3` project (GPLv3) and Apple's public developer documentation:

```
Bonjour _remotepairing._tcp / _remotepairing-manual-pairing._tcp       (the Apple TV advertises it)
   -> RemotePairing: PIN shown on the Apple TV, entered once; a pairing record is kept on the controller
   -> encrypted tunnel (QUIC or TCP, over the network, not USB)       -> a tunnel IPv6 address and port
   -> RemoteServiceDiscovery (RSD) over the tunnel                    -> list of RemoteXPC services
   -> com.apple.coredevice.screencaptureservice  (single screenshot)  or  instruments dtservicehub (DVT) screenshot
```

| # | Question | Finding |
|---|---|---|
| 1 | Network service / protocol | RemotePairing, then a tunnel carrying RemoteXPC (XPC over HTTP/2). KNOWN from the open-source implementation. |
| 2 | Pairing relationship | One-time PIN pairing from "Remote App and Devices" on the Apple TV. A record is stored; later connections reuse it. KNOWN. |
| 3 | Advertised service | `_remotepairing._tcp` (and the manual pairing variant). Probed by the Lab method "Services the Apple TV advertises". LIKELY visible on tvOS 17+. |
| 4 | Negotiation | Pair-verify handshake, then a tunnel is opened, then RSD lists services. KNOWN. |
| 5 | CoreMediaIO | Not the transport. QuickTime on macOS exposes wired (USB-C) Apple TVs as a CoreMediaIO device; that is a macOS framework with no equivalent on Windows. KNOWN for QuickTime; the network relationship is UNVERIFIED. |
| 6 | DeviceDiscovery / MobileDevice / CoreDevice / RemoteXPC / DVT | CoreDevice and RemoteXPC are the modern (Xcode 15+) path. DVT (Instruments, `dtservicehub`) is the older developer service that offers a screenshot. KNOWN. |
| 7 | Is the video network transported? | The **screenshot** is returned over the network tunnel. A continuous video feed over the network was **not** found. UNVERIFIED for any video service. |
| 8 | Codec / container | Screenshot services return an image (PNG). No video codec is used on this route. Wired QuickTime capture is a CoreMediaIO H.264 stream; not network. |
| 9 | Developer Mode | tvOS 17+ may require Developer Mode for the developer services. UNVERIFIED for the screenshot service. This would make the route rank C or D. |
| 10 | Permission prompt | The PIN prompt at pairing. Whether a further prompt appears at capture is UNVERIFIED. |
| 11 | Apple ID | Not needed for RemotePairing itself. Xcode device registration uses an Apple ID; the open-source route does not. LIKELY. |
| 12 | Windows | The tunnel needs a virtual network adapter (Wintun) and an **elevated** process. `pymobiledevice3` is documented to run on Windows. UNVERIFIED on this product. |
| 13 | Open-source implementations | `pymobiledevice3` (GPLv3). Not bundled, because the licence would bind the product. It is an optional separate install; the Lab says so. |
| 14 | Single screenshot | Yes, that is exactly what the route offers (CoreDevice `ScreenCaptureService`, DVT screenshot). |
| 15 | Multiple Apple TVs | One tunnel per device. Screenshots are cheap, so 25 devices at about 1 fps is plausible, but tunnels are heavier than HTTP and this is UNVERIFIED. |

**Prototype built:** `app/services/apple_capture.py` (call chain checked against the real `pymobiledevice3` symbol
names) and the Lab methods `apple.bonjour`, `apple.rsd_services`, `apple.coredevice`, `apple.dvt`. When the
Apple native source is selected for a device it keeps one tunnel open and takes a screenshot per frame.
**Result on physical hardware: none yet.** The first thing to learn from the Lab is which step fails (no advertised
service, pairing, elevation, Developer Mode, or the service itself).

## Google TV Streamer 4K (priority 2)

| Route | Rank | Finding |
|---|---|---|
| Android TV Remote v2 (what the controller uses) | none | Protocol has key, text, IME and app messages. **No image message.** KNOWN. Lab method states this. |
| MediaProjection + VirtualDisplay in a helper app | B/C | Needs an app installed on the unit and a one-time screen-capture consent dialog. The app could push JPEGs to the controller. Android TV has historically restricted or hidden the consent UI. UNVERIFIED. Not built, since it conflicts with "no customer-installed helper" unless Jon decides otherwise. |
| Android TV Remote Service | none | It is the input service; it has no capture function. KNOWN. |
| Companion device services | none found | None that expose a screen. |
| Device management (DPC / Android Enterprise) | C | Needs a device owner set up at provisioning. Not a screenshot API for a remote controller. Impractical. |
| Accessibility screenshot | B | `AccessibilityService.takeScreenshot` (Android 11+) needs a helper app with the accessibility permission. Excluded by "accessibility-independent". |
| Remote key screenshot | none | Reported disabled on the Google TV Streamer. |
| ADB `screencap` | D | Works only with developer options and network debugging. Provided **as a Lab-only probe**, never a product feature. |
| HDMI capture / AV-over-IP | E | See below. |

**Result on physical hardware: none yet.** Lab methods `google.remote_v2`, `google.ports` (6466, 6467, 5555 and 9551;
Cast is deliberately not probed) and `google.adb` record what the unit actually offers.

## External AV (priority 3), scalable to 25

```
streaming device HDMI -> existing AV distribution (matrix / splitter) -> preview or multiviewer output
   -> IP encoder -> RTSP / SRT / HLS / MJPEG stream -> Fleet Controller (NETWORK VIDEO source)
```

Options a professional install already tends to have: matrix preview outputs, AV-over-IP systems with a preview
stream, multiviewer outputs, and small HDMI-to-IP encoders. The Fleet Controller does not care which brand: it takes a
stream address. This is the only route that is **device-independent and scalable**: 25 devices means 25 stream
addresses on the network, not 25 USB dongles. HDCP is respected: protected content is black or absent.

## DRM behaviour

HDCP, FairPlay, Widevine and `FLAG_SECURE` are never bypassed. Protected video appears black (or the capture device
refuses it). Menus and unprotected UI remain visible. The Lab marks a very dark frame "possibly blank" and says so.

## Licensing and packaging notes

* `pymobiledevice3` is GPLv3 and is **not bundled**. Apple native capture needs a separate install. Jon should decide
  whether the product may ship or depend on it.
* FFmpeg is **not bundled**. RTSP, HLS and SRT need it on PATH, in `tools/ffmpeg/`, or via `ATVFC_FFMPEG`. HTTP
  snapshot and MJPEG need nothing.
* A stream password is stored in the encrypted vault. For FFmpeg it must be placed in the address handed to the child
  process, so it can show in that process's command line on the same computer. Use a low-privilege preview account.

## First hardware run (0.12.1 on the yacht PC, Guest Cabin 1)

| Method | Result |
|---|---|
| Configured network video source | FAIL as expected: none configured |
| Apple RSD services / CoreDevice / DVT | FAIL: `pymobiledevice3` not installed (optional, GPLv3, not bundled) |
| Multicast Bonjour | nothing seen from the device within 3.5 s (PC and Apple TV are probably on different subnets) |
| FFmpeg | found (WinGet) |

No frame, no PASS. Next runs: (1) "direct (unicast) mDNS query" to see which services the Apple TV really advertises;
(2) install `pymobiledevice3` into `.venv` and re-run the three tunnel methods from an administrator window.
