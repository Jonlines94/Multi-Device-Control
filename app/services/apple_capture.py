"""Apple TV native capture through the paired RemotePairing tunnel (0.12.0).  *** NOT PROVEN ON HARDWARE ***

What the research found (docs/SCREEN_CAPTURE_RESEARCH.md): Xcode and the open-source `pymobiledevice3` reach an
Apple TV 4K over Wi-Fi with Bonjour (`_remotepairing._tcp`), a RemotePairing control channel paired once with the
PIN the Apple TV shows (Settings > Remotes and Devices > Remote App and Devices), an encrypted IPv6 tunnel, and an
RSD endpoint that lists RemoteXPC / CoreDevice services. Two of them can return one screenshot (PNG):
`com.apple.coredevice.screencaptureservice` and the DVT `screenshot` channel. Whether a tvOS device actually offers
them is exactly what the Screen Capture Lab is for.

LICENSING: pymobiledevice3 is GPL-3.0-or-later. It is NOT bundled, imported at run time only if the installer
(or the operator) installed it separately, and this module is the only place that names it. Decide the
distribution model before shipping it with a closed product.

The call chain below was written from the pymobiledevice3 11.23.0 SOURCE; it has never been executed against a
real Apple TV. Any API mismatch is reported as such, never hidden.
"""
from __future__ import annotations

import asyncio
import threading
import time
from contextlib import AsyncExitStack
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.services.network_video import SourceError

INSTALL_HINT = ("NOT BUILT INTO THE CONTROLLER (IT NEEDS PYMOBILEDEVICE3, GPLV3). USE THE SEPARATE 'APPLE TV SCREEN "
                "TEST' TOOL FROM THE GITHUB RELEASES PAGE TO MEASURE THIS APPLE TV'S SCREENSHOTS AND LIVE VIDEO.")


def available() -> Tuple[bool, str]:
    try:   # really import what we use: a half-installed package must not look available
        import pymobiledevice3.remote.tunnel_service  # noqa: F401
        import pymobiledevice3.remote.remote_service_discovery  # noqa: F401
    except Exception:  # noqa: BLE001
        return False, INSTALL_HINT
    return True, ""


async def _open(stack: AsyncExitStack, device: Dict[str, Any]):
    """Pick the paired Apple TV, bring the tunnel up and return the opened RSD."""
    try:
        from pymobiledevice3.remote.remote_service_discovery import RemoteServiceDiscoveryService
        from pymobiledevice3.remote.tunnel_service import get_remote_pairing_tunnel_services, start_tunnel
        try:
            from pymobiledevice3.remote.common import TunnelProtocol
        except ImportError:
            from pymobiledevice3.remote.tunnel_service import TunnelProtocol  # type: ignore
    except ImportError:
        raise SourceError(INSTALL_HINT) from None
    try:
        services = await get_remote_pairing_tunnel_services()
    except Exception as exc:  # noqa: BLE001
        raise SourceError(f"NO PAIRED APPLE TV WAS FOUND ({type(exc).__name__}). PAIR IT FIRST (REMOTE PAIRING PIN)") from None
    ip = device.get("ip")
    pick = [s for s in services if ip and ip in {str(getattr(s, "hostname", "")), str(getattr(s, "address", ""))}] or \
           (services if len(services) == 1 else [])
    if not pick:
        raise SourceError(f"{len(services)} PAIRED APPLE TV(S) FOUND - COULD NOT TELL WHICH ONE IS THIS DEVICE")
    try:
        tunnel = await stack.enter_async_context(start_tunnel(pick[0], protocol=TunnelProtocol.TCP))
        return await stack.enter_async_context(RemoteServiceDiscoveryService((tunnel.address, tunnel.port)))
    except PermissionError:
        raise SourceError("THE TUNNEL NEEDS AN ADMINISTRATOR / ELEVATED PROCESS ON THIS COMPUTER") from None
    except Exception as exc:  # noqa: BLE001
        raise SourceError(f"THE TUNNEL COULD NOT BE STARTED ({type(exc).__name__})") from None


async def rsd_services(device: Dict[str, Any]) -> List[str]:
    async with AsyncExitStack() as stack:
        rsd = await _open(stack, device)
        try:
            return sorted(getattr(rsd, "peer_info", {}).get("Services", {}).keys())
        except Exception:  # noqa: BLE001
            return []


async def screenshot_once(device: Dict[str, Any], route: str = "coredevice") -> bytes:
    async with AsyncExitStack() as stack:
        rsd = await _open(stack, device)
        return await _grab(stack, rsd, route)


async def _grab(stack: AsyncExitStack, rsd, route: str) -> bytes:
    try:
        if route == "dvt":
            from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
            from pymobiledevice3.services.dvt.instruments.screenshot import Screenshot
            dvt = await stack.enter_async_context(DvtProvider(rsd))
            shot = await stack.enter_async_context(Screenshot(dvt))
            return await shot.get_screenshot()
        from pymobiledevice3.remote.core_device.screen_capture_service import ScreenCaptureService
        svc = await stack.enter_async_context(ScreenCaptureService(rsd))
        return (await svc.capture_screenshot())["image"]
    except ImportError:
        raise SourceError("THE INSTALLED PYMOBILEDEVICE3 HAS NO " + ("DVT" if route == "dvt" else "CORE DEVICE SCREEN CAPTURE") + " SERVICE (API MISMATCH)") from None
    except Exception as exc:  # noqa: BLE001
        raise SourceError(f"THE APPLE TV REFUSED OR DOES NOT OFFER SCREENSHOTS ({type(exc).__name__})") from None


def run_snapshot_loop(device: Dict[str, Any], publish: Callable[[bytes], None], stop: threading.Event,
                      fps: Callable[[], float]) -> None:
    """Worker-thread body: keep ONE tunnel open and take a screenshot every 1/fps seconds."""
    async def go() -> None:
        async with AsyncExitStack() as stack:
            rsd = await _open(stack, device)
            from pymobiledevice3.remote.core_device.screen_capture_service import ScreenCaptureService
            svc = await stack.enter_async_context(ScreenCaptureService(rsd))
            while not stop.is_set():
                t0 = time.time()
                publish((await svc.capture_screenshot())["image"])
                await asyncio.sleep(max(0.0, 1.0 / fps() - (time.time() - t0)))
    try:
        asyncio.run(go())
    except SourceError:
        raise
    except ImportError:
        raise SourceError(INSTALL_HINT) from None
    except Exception as exc:  # noqa: BLE001
        raise SourceError(f"APPLE NATIVE CAPTURE STOPPED ({type(exc).__name__})") from None
