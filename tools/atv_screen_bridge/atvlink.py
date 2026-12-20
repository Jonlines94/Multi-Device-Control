"""Shared Apple TV link code for the Screen Bridge (GPL-3.0, bundles pymobiledevice3).

Taken from the Apple TV Screen Test (tools/atv_screen_test), where every step was proven on a real Apple TV 4K
running tvOS 27.2.1 across VLANs: pairing by IP, the userspace tunnel, the tvOS developer image from Xcode 27, and
screenshots / live video. `say` and `note` report progress; the bridge sets them to JSON events.
"""
from __future__ import annotations

import asyncio
import logging
import sys
import time
from pathlib import Path
from typing import Any, Callable, Optional

AIRPLAY_PORT = 7000
DYNAMIC_PORTS = range(49152, 65536)
DDI_SERVICES = {"com.apple.coredevice.screencaptureservice", "com.apple.coredevice.displayservice"}
TVOS_DDI_FOLDER = "tvOS_DDI"

say: Callable[[str], None] = lambda text="": None    # noqa: E731  (replaced by the bridge)
note: Callable[[str], None] = lambda text: None       # noqa: E731


def address_book_path() -> Path:
    from pymobiledevice3.common import get_home_folder
    return Path(get_home_folder()) / "atv_screen_bridge_addresses.json"


def load_addresses() -> dict[str, dict[str, Any]]:
    import json
    try:
        data = json.loads(address_book_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_address(identifier: str, host: str, ports: list[int], name: str = "") -> None:
    import json
    book = load_addresses()
    book[identifier] = {"host": host, "ports": sorted(set(ports)), "name": name}
    try:
        address_book_path().write_text(json.dumps(book, indent=2), encoding="utf-8")
    except OSError as exc:
        logging.warning("could not save the address book: %r", exc)


async def tcp_open(host: str, port: int, timeout: float) -> bool:
    try:
        _r, w = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=timeout)
    except (OSError, asyncio.TimeoutError):
        return False
    w.close()
    try:
        await asyncio.wait_for(w.wait_closed(), timeout=1)
    except BaseException:  # noqa: BLE001
        pass
    return True


async def open_dynamic_ports(host: str) -> list[int]:
    sem = asyncio.Semaphore(400 if sys.platform == "win32" else 600)
    done = 0
    total = len(DYNAMIC_PORTS)

    async def probe(p: int) -> Optional[int]:
        nonlocal done
        async with sem:
            ok = await tcp_open(host, p, 1.2)
            done += 1
            if done % 4096 == 0:
                say(f"  checked {done:,} of {total:,} ports...")
            return p if ok else None
    return [p for p in await asyncio.gather(*(probe(p) for p in DYNAMIC_PORTS)) if p]


async def remotepairing_peer(host: str, port: int) -> Optional[dict[str, Any]]:
    """peerDeviceInfo if this port speaks RemotePairing (the handshake only - nothing is paired or changed)."""
    from pymobiledevice3.remote.tunnel_service import RemotePairingManualPairingService
    svc = RemotePairingManualPairingService("probe", host, port, connect_timeout=3)
    try:
        await svc.open_stream()
        await asyncio.wait_for(svc._attempt_pair_verify(), timeout=4)
        return dict((svc.handshake_info or {}).get("peerDeviceInfo") or {}) or {"identifier": ""}
    except Exception as exc:  # noqa: BLE001
        logging.debug("port %s:%s is not RemotePairing: %r", host, port, exc)
        return None
    finally:
        try:
            await asyncio.wait_for(svc.close(), timeout=2)
        except BaseException:  # noqa: BLE001
            pass


async def remotepairing_ports(host: str) -> list[tuple[int, dict[str, Any]]]:
    say(f"Searching {host} for its pairing ports (49152-65535, up to about a minute)...")
    t0 = time.perf_counter()
    open_ports = await open_dynamic_ports(host)
    logging.info("open dynamic ports on %s: %s", host, open_ports)
    found = []
    for p, peer in zip(open_ports, await asyncio.gather(*(remotepairing_peer(host, p) for p in open_ports))):
        if peer is not None:
            found.append((p, peer))
    note(f"Port search on {host}: {len(open_ports)} open, RemotePairing on "
         f"{', '.join(str(p) for p, _ in found) or 'none'} ({time.perf_counter() - t0:.0f} s)")
    return found


def _manual_pairing_service_class():
    from pymobiledevice3.remote.tunnel_service import RemotePairingManualPairingService

    class AddressPairing(RemotePairingManualPairingService):
        """Pairs by address alone: the identifier comes from the Apple TV's own handshake, not from Bonjour."""

        @property
        def remote_identifier(self) -> str:
            info = getattr(self, "handshake_info", None) or {}
            return (info.get("peerDeviceInfo") or {}).get("identifier") or self._remote_identifier
    return AddressPairing


async def _open_tunnel(record: str, address: Optional[tuple[str, int]]):
    from pymobiledevice3.remote.userspace_tunnel import UserspaceRsdTunnel
    tunnel = UserspaceRsdTunnel(serial=record, remotepairing=True, remotepairing_address=address)
    try:
        return tunnel, await tunnel.aopen()
    except BaseException:
        try:
            await asyncio.wait_for(tunnel.aclose(), timeout=5)
        except BaseException:  # noqa: BLE001
            pass
        raise


async def _tunnel_by_address(record: str, host: str, ports: list[int]):
    for port in ports:
        say(f"  trying {host} port {port}...")
        try:
            return await _open_tunnel(record, (host, port))
        except Exception as exc:  # noqa: BLE001
            logging.info("tunnel via %s:%s failed: %r", host, port, exc)
    return None


def services(rsd) -> set[str]:
    return set(((rsd.peer_info or {}).get("Services") or {}).keys())


def _restore_dir(folder: Path) -> Optional[Path]:
    """The DDI 'Restore' folder (the one holding BuildManifest.plist) at or under `folder`, if it is there."""
    if not folder.is_dir():
        return None
    for candidate in (folder, folder / "Restore", folder / TVOS_DDI_FOLDER, folder / TVOS_DDI_FOLDER / "Restore"):
        if (candidate / "BuildManifest.plist").is_file():
            return candidate
    for manifest in list(folder.glob("*/BuildManifest.plist")) + list(folder.glob("*/*/BuildManifest.plist")):
        return manifest.parent
    return None


def _ddi_build(restore: Path) -> str:
    import plistlib
    try:
        return str(plistlib.loads((restore / "BuildManifest.plist").read_bytes()).get("ProductBuildVersion") or "")
    except Exception:  # noqa: BLE001
        return ""


def _ddi_build_key(restore: Path) -> tuple:
    """'27B52' -> (27, 'B', 52): Apple build ids sort by major number, letter, then number."""
    import re
    m = re.match(r"(\d+)([A-Z])(\d+)", _ddi_build(restore))
    return (int(m.group(1)), m.group(2), int(m.group(3))) if m else (0, "", 0)


async def refresh_services(rsd) -> None:
    """A mounted image adds services; the RSD only lists what it saw at connect time, so ask again."""
    from pymobiledevice3.remote.remote_service_discovery import RemoteServiceDiscoveryService
    fresh = RemoteServiceDiscoveryService(rsd.service.address, open_connection=rsd.open_connection,
                                          handshake_uuid=rsd.handshake_uuid)
    try:
        await asyncio.wait_for(fresh.connect(), timeout=20)
        rsd.peer_info = fresh.peer_info
    finally:
        try:
            await asyncio.wait_for(fresh.close(), timeout=5)
        except BaseException:  # noqa: BLE001
            pass


async def mount_from_folder(rsd, restore: Path) -> None:
    """Install the developer image from an Xcode 'Restore' folder (cryptex on tvOS 27+, image mounter below)."""
    import plistlib
    from packaging.version import Version
    manifest = plistlib.loads((restore / "BuildManifest.plist").read_bytes())
    identities = manifest.get("BuildIdentities") or []
    variants = sorted({i.get("Info", {}).get("Variant", "?") for i in identities})
    boards = sorted({i.get("Info", {}).get("DeviceClass", "?") for i in identities})
    note(f"tvOS image: build {manifest.get('ProductBuildVersion', '?')}, {len(identities)} entries, "
         f"variants {', '.join(variants)}; boards {', '.join(boards)}")
    pdmg = [i for i in identities if "PersonalizedDMG" in i.get("Manifest", {})]
    if pdmg:
        # The route that already worked on tvOS 27 (Apple signed it and the Apple TV mounted it).
        from pymobiledevice3.services.mobile_image_mounter import PersonalizedImageMounter
        say("Using Apple's personalised image route (the one Xcode uses for this image)...")
        ident = pdmg[0]
        dmg = restore / ident["Manifest"]["PersonalizedDMG"]["Info"]["Path"]
        trust = restore / ident["Manifest"]["LoadableTrustCache"]["Info"]["Path"]
        async with PersonalizedImageMounter(lockdown=rsd) as mounter:
            await mounter.mount(dmg, restore / "BuildManifest.plist", trust)
        return
    if Version(rsd.product_version) < Version("26.4"):
        raise RuntimeError("this image has no PersonalizedDMG entry and the device is too old for a cryptex")
    from pymobiledevice3.services.cryptexd import CryptexdService
    say("Using the cryptex route...")
    await CryptexdService(rsd).auto_install_ddi(restore)
