"""Apple TV Screen Test - how fast can the Fleet Controller see an Apple TV's screen?

A separate diagnostic program (GPL-3.0, because it bundles pymobiledevice3). It:

  1. pairs with ONE Apple TV using the PIN the Apple TV shows (once; the pairing is remembered),
  2. connects to it over the network with a userspace tunnel (no administrator rights, no drivers),
  3. measures SCREENSHOTS: frames per second, time per frame, image size and resolution,
  4. measures LIVE VIDEO (the stream Xcode's Device Hub uses, tvOS 27+): frames per second and data rate,
     and shows it in the browser so you can judge it by eye,
  5. writes everything to "Apple TV Screen Test" on the Desktop (results.txt, sample screenshots, debug log).

Protected video (Netflix, Apple TV app films...) is expected to be BLACK in both tests. That is correct.
"""
from __future__ import annotations

import asyncio
import logging
import os
import platform
import socket
import statistics
import sys
import time
import traceback
import webbrowser
from datetime import datetime
from pathlib import Path

TOOL_VERSION = "1.0.0"
SCREENSHOT_SECONDS = 20
VIDEO_SECONDS = 30

# ------------------------------------------------------------------ output helpers

OUT_DIR: Path
REPORT: list[str] = []


def out_dir() -> Path:
    for base in (Path.home() / "OneDrive" / "Desktop", Path.home() / "Desktop", Path.home()):
        if base.is_dir():
            d = base / "Apple TV Screen Test"
            d.mkdir(parents=True, exist_ok=True)
            return d
    return Path.cwd()


def say(text: str = "") -> None:
    print(text, flush=True)


def note(text: str) -> None:
    """Print AND keep for results.txt."""
    say(text)
    REPORT.append(text)


def heading(text: str) -> None:
    say()
    say("=" * 64)
    say(" " + text)
    say("=" * 64)
    REPORT.append("")
    REPORT.append("## " + text)


async def ask(prompt: str) -> str:
    loop = asyncio.get_running_loop()
    return (await loop.run_in_executor(None, input, prompt)).strip()


def png_size(data: bytes) -> tuple[int, int] | None:
    if len(data) > 24 and data[:8] == b"\x89PNG\r\n\x1a\n":
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    return None


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def write_report() -> Path:
    p = OUT_DIR / "results.txt"
    p.write_text("\n".join(REPORT) + "\n", encoding="utf-8")
    return p


# ------------------------------------------------------------------ step 1: pairing

async def choose_or_pair() -> str:
    from pymobiledevice3.pair_records import iter_remote_paired_identifiers

    existing = sorted(set(iter_remote_paired_identifiers()))
    if existing:
        say(f"This computer is already paired with {len(existing)} Apple TV(s) from an earlier run.")
        a = await ask("Use that pairing? Press Enter for YES, or type N to pair a different Apple TV: ")
        if a.lower() not in ("n", "no"):
            if len(existing) == 1:
                return existing[0]
            for i, ident in enumerate(existing, 1):
                say(f"  {i}. {ident}")
            while True:
                a = await ask("Type the number of the Apple TV to test: ")
                if a.isdigit() and 1 <= int(a) <= len(existing):
                    return existing[int(a) - 1]
    return await pair_new(set(existing))


async def pair_new(before: set[str]) -> str:
    from pymobiledevice3.bonjour import browse_remotepairing_manual_pairing
    from pymobiledevice3.cli.remote import _group_manual_pairing_devices
    from pymobiledevice3.exceptions import RemotePairingCompletedError
    from pymobiledevice3.pair_records import iter_remote_paired_identifiers
    from pymobiledevice3.remote.tunnel_service import RemotePairingManualPairingService

    heading("STEP 1 - PAIR WITH THE APPLE TV")
    say("On the Apple TV you want to test:")
    say("  Settings  >  Remotes and Devices  >  Remote App and Devices")
    say("Stay on that screen (the Apple TV is now looking for devices).")
    await ask("Press Enter when the Apple TV is on that screen... ")

    devices = []
    for attempt in range(12):
        say("Looking for Apple TVs on the network..." if attempt == 0 else "  still looking...")
        devices = _group_manual_pairing_devices(await browse_remotepairing_manual_pairing(timeout=5), None, None)
        if devices:
            break
    if not devices:
        raise SystemExit(
            "No Apple TV was found in pairing mode.\n"
            "Check: the Apple TV is on 'Remote App and Devices', and this PC is on the same network/VLAN\n"
            "(Bonjour/mDNS must reach this PC).")

    if len(devices) == 1:
        device = devices[0]
        say(f"Found: {device.device_name}")
    else:
        for i, d in enumerate(devices, 1):
            say(f"  {i}. {d.device_name}   ({', '.join(d.addresses[:2])})")
        while True:
            a = await ask("Type the number of the Apple TV to pair: ")
            if a.isdigit() and 1 <= int(a) <= len(devices):
                device = devices[int(a) - 1]
                break

    say()
    say("A 6-digit PIN will now appear on the TV. Type it here and press Enter.")
    for address in device.addresses:
        service = RemotePairingManualPairingService(device.identifier, address, device.port)
        try:
            await service.open_stream()
        except (OSError, asyncio.TimeoutError) as e:
            logging.warning("could not reach %s at %s: %r", device.device_name, address, e)
            continue
        async with service:
            try:
                await service.connect(autopair=True)
            except RemotePairingCompletedError:
                pass
        break
    else:
        raise SystemExit(f"Could not reach {device.device_name} at any of its addresses.")

    after = set(iter_remote_paired_identifiers())
    new = sorted(after - before) or ([device.identifier] if device.identifier in after else [])
    if not new:
        raise SystemExit("Pairing did not complete. Run the test again and type the PIN shown on the TV.")
    note(f"Paired with: {device.device_name}")
    return new[0]


# ------------------------------------------------------------------ step 2: connect

async def connect(record: str):
    from pymobiledevice3.remote.userspace_tunnel import UserspaceRsdTunnel

    heading("STEP 2 - CONNECT")
    say("Opening a secure tunnel to the Apple TV (no administrator rights needed)...")
    t0 = time.perf_counter()
    tunnel = UserspaceRsdTunnel(serial=record, remotepairing=True)
    rsd = await tunnel.aopen()
    props = (rsd.peer_info or {}).get("Properties", {})
    note(f"Connected in {time.perf_counter() - t0:.1f} s")
    note(f"Device: {props.get('DeviceName') or props.get('ProductType', '?')}  "
         f"model {props.get('ProductType', '?')}  tvOS {rsd.product_version}  build {props.get('BuildVersion', '?')}")
    return tunnel, rsd


def services(rsd) -> set[str]:
    return set(((rsd.peer_info or {}).get("Services") or {}).keys())


async def ensure_developer_image(rsd) -> None:
    """Screen capture / video need Apple's Developer Disk Image mounted (downloaded automatically)."""
    need = {"com.apple.coredevice.screencaptureservice", "com.apple.coredevice.displayservice"}
    if need & services(rsd):
        return
    say("Mounting Apple's developer image on the Apple TV (downloads once, about a minute)...")
    try:
        from pymobiledevice3.services.mobile_image_mounter import auto_mount
        await auto_mount(rsd)
        note("Developer image: mounted")
    except Exception as exc:  # noqa: BLE001
        note(f"Developer image: could not be mounted automatically ({type(exc).__name__}: {exc})")


# ------------------------------------------------------------------ step 3: screenshots

async def screenshot_test(rsd) -> None:
    from pymobiledevice3.remote.core_device.screen_capture_service import ScreenCaptureService

    heading(f"STEP 3 - SCREENSHOT SPEED ({SCREENSHOT_SECONDS} seconds)")
    say("Leave the Apple TV on the home screen or a menu (not a film) for this test.")
    times: list[float] = []
    sizes: list[int] = []
    res = None
    first = last = None
    try:
        async with ScreenCaptureService(rsd) as svc:
            t_end = time.perf_counter() + SCREENSHOT_SECONDS
            while time.perf_counter() < t_end:
                t0 = time.perf_counter()
                img = (await svc.capture_screenshot())["image"]
                dt = time.perf_counter() - t0
                times.append(dt)
                sizes.append(len(img))
                res = res or png_size(img)
                first = first or img
                last = img
                say(f"  frame {len(times):3d}: {dt * 1000:6.0f} ms   {len(img) / 1e6:5.2f} MB")
    except Exception as exc:  # noqa: BLE001
        note(f"Screenshots FAILED: {type(exc).__name__}: {exc}")
        logging.exception("screenshot test failed")
        if not times:
            return
    if first:
        (OUT_DIR / "screenshot_first.png").write_bytes(first)
        (OUT_DIR / "screenshot_last.png").write_bytes(last)
    total = sum(times)
    note(f"Screenshots: {len(times)} in {total:.1f} s  =  {len(times) / total:.2f} frames per second")
    note(f"Time per screenshot: average {statistics.mean(times) * 1000:.0f} ms, "
         f"fastest {min(times) * 1000:.0f} ms, slowest {max(times) * 1000:.0f} ms")
    note(f"Image: {res[0]} x {res[1]}" if res else "Image: size unknown")
    note(f"Size per screenshot: average {statistics.mean(sizes) / 1e6:.2f} MB  "
         f"(= {statistics.mean(sizes) * len(times) / total * 8 / 1e6:.0f} Mbit/s while running)")


# ------------------------------------------------------------------ step 4: live video

async def video_test(rsd) -> None:
    from packaging.version import Version

    heading(f"STEP 4 - LIVE VIDEO ({VIDEO_SECONDS} seconds)")
    if Version(rsd.product_version) < Version("27.0"):
        note(f"Live video: NOT AVAILABLE - needs tvOS 27 or later (this Apple TV runs {rsd.product_version}).")
        return
    if "com.apple.coredevice.displayservice" not in services(rsd):
        note("Live video: NOT AVAILABLE - the Apple TV does not offer the display service.")
        return

    from pymobiledevice3.remote.core_device.screen_stream import ScreenStreamServer

    port = free_port()
    server = ScreenStreamServer(rsd, bind="127.0.0.1", http_port=port, audio_default_on=False)
    task = asyncio.create_task(server.serve())
    say("Starting the live video stream...")
    started = time.perf_counter()
    while time.perf_counter() - started < 30 and not task.done():
        if getattr(server, "_rtp_frames_received", 0) > 0:
            break
        await asyncio.sleep(0.25)
    if task.done():
        exc = task.exception()
        note(f"Live video FAILED to start: {type(exc).__name__}: {exc}")
        logging.error("video start failed", exc_info=exc)
        return
    if getattr(server, "_rtp_frames_received", 0) == 0:
        note("Live video: the stream did not deliver a picture within 30 seconds.")
        task.cancel()
        return
    note(f"Live video started in {time.perf_counter() - started:.1f} s")

    url = f"http://127.0.0.1:{port}/"
    webbrowser.open(url)
    say(f"The live picture is opening in your browser: {url}")
    say("NOW: use the Apple TV remote to move around the menus, so there is motion to measure.")
    per_second: list[int] = []
    prev = server._rtp_frames_received
    for s in range(VIDEO_SECONDS):
        await asyncio.sleep(1)
        if task.done():
            break
        cur = server._rtp_frames_received
        per_second.append(cur - prev)
        prev = cur
        say(f"  second {s + 1:2d}: {per_second[-1]:3d} frames")
    if per_second:
        moving = [n for n in per_second if n > 2] or per_second
        note(f"Live video: average {statistics.mean(per_second):.1f} frames/s over {len(per_second)} s, "
             f"peak {max(per_second)} frames/s, average while moving {statistics.mean(moving):.1f} frames/s")
        note("(A still screen sends very few frames on purpose - that is normal.)")
    say()
    await ask("The live picture keeps running so you can judge it by eye. Press Enter to stop it... ")
    task.cancel()
    try:
        await task
    except BaseException:  # noqa: BLE001
        pass


# ------------------------------------------------------------------ main

async def run() -> None:
    record = await choose_or_pair()
    tunnel, rsd = await connect(record)
    try:
        await ensure_developer_image(rsd)
        await screenshot_test(rsd)
        await video_test(rsd)
    finally:
        try:
            await asyncio.wait_for(tunnel.aclose(), timeout=5)
        except BaseException:  # noqa: BLE001
            pass


def main() -> int:
    global OUT_DIR
    if "--selftest" in sys.argv:          # used by the build: everything imports
        import pymobiledevice3.cli.remote  # noqa: F401
        import pymobiledevice3.remote.core_device.screen_capture_service  # noqa: F401
        import pymobiledevice3.remote.core_device.screen_stream  # noqa: F401
        import pymobiledevice3.remote.userspace_tunnel  # noqa: F401
        import pymobiledevice3.services.mobile_image_mounter  # noqa: F401
        import importlib.resources

        import packaging.version  # noqa: F401
        import pmd_pytcp  # noqa: F401  (the no-admin userspace network stack)
        from pymobiledevice3.bonjour import browse_remotepairing_manual_pairing
        from pymobiledevice3.pair_records import iter_remote_paired_identifiers

        res = [f.name for f in importlib.resources.files("pymobiledevice3.resources").iterdir()]
        print("viewer resources:", len(res))
        assert "serve_web" in res, f"the live viewer files are missing from pymobiledevice3 resources: {res}"
        list(iter_remote_paired_identifiers())
        try:   # exercises the Bonjour stack; a host without IPv6 networking is not a packaging fault
            found = asyncio.run(browse_remotepairing_manual_pairing(timeout=1))
            print("bonjour browse ok:", len(found), "pairing-mode devices")
        except OSError as exc:
            print("bonjour browse skipped (network):", exc)
        print("selftest ok")
        return 0

    OUT_DIR = out_dir()
    logging.basicConfig(filename=OUT_DIR / "debug.log", level=logging.DEBUG,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", force=True)
    say(f"Apple TV Screen Test {TOOL_VERSION}")
    say("Measures how fast the Fleet Controller can see an Apple TV's screen.")
    REPORT.extend([f"Apple TV Screen Test {TOOL_VERSION}", f"Run: {datetime.now():%Y-%m-%d %H:%M}",
                   f"PC: {platform.platform()}"])
    code = 0
    try:
        asyncio.run(run())
    except SystemExit as exc:
        note(f"STOPPED: {exc}")
        code = 1
    except KeyboardInterrupt:
        note("STOPPED by the user.")
        code = 1
    except Exception as exc:  # noqa: BLE001
        note(f"ERROR: {type(exc).__name__}: {exc}")
        logging.error("unhandled error\n%s", traceback.format_exc())
        code = 1
    path = write_report()
    heading("DONE")
    say(f"Results saved in: {OUT_DIR}")
    say("Please send results.txt (and debug.log if anything failed) back in the chat.")
    if sys.platform == "win32":
        try:
            os.startfile(OUT_DIR)  # noqa: S606
        except OSError:
            pass
    try:
        input("\nPress Enter to close this window.")
    except (EOFError, KeyboardInterrupt):
        pass
    return code if path else 1


if __name__ == "__main__":
    sys.exit(main())
