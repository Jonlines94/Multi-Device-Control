#!/usr/bin/env python3
"""
Destiny ATV Controller - Phase 1 bench-test utility.

Purpose: find out exactly which operations work on a real Apple TV / tvOS
version using pyatv. Nothing here is mocked. Every pyatv error is shown.

Usage (run from the project root, venv active; atv.bat wraps this):

    python tools/atv_test.py version
    python tools/atv_test.py discover
    python tools/atv_test.py pair      10.48.x.x --protocol companion
    python tools/atv_test.py info      10.48.x.x
    python tools/atv_test.py apps      10.48.x.x
    python tools/atv_test.py launch    10.48.x.x com.netflix.Netflix
    python tools/atv_test.py remote    10.48.x.x home
    python tools/atv_test.py remote-all 10.48.x.x
    python tools/atv_test.py text-get    10.48.x.x
    python tools/atv_test.py text-clear  10.48.x.x
    python tools/atv_test.py text-append 10.48.x.x "abc"
    python tools/atv_test.py text-set    10.48.x.x "TEST TEXT"
    python tools/atv_test.py probe     10.48.x.x      (read-only capability report)
    python tools/atv_test.py native    10.48.x.x      (cross-check with pyatv's atvremote)
    python tools/atv_test.py netflix-test 10.48.x.x   (interactive staged Netflix test)

About "by IP" connections (important):
    Every command that takes an <ip> first runs a TARGETED (unicast) mDNS scan
    of that one address -- pyatv.scan(loop, hosts=[ip]) -- and then connects
    using the service details that scan returned. This avoids dependence on
    *multicast* discovery (useful across VLANs), but it is NOT discovery-free:
    the Apple TV must still answer a unicast mDNS query. If it does not, we
    cannot connect. (pyatv also offers a fully manual mode with hand-supplied
    ports/properties; this tool deliberately does not use it.)

Architecture:
    This tool contains NO Apple TV logic of its own. It calls the same
    AppleTVManager / AppleTVDevice / CommandDispatcher services (app/services/)
    that the web GUI uses, so CLI and GUI behave identically. The CLI adds only
    printing and the raw pyatv diagnostics.

Security notes:
  * Pairing credentials live only in data/pyatv_storage.json (pyatv FileStorage).
  * Credentials are never printed and never written to the log.
  * Text sent to the keyboard is never logged (only its length).
  * pyatv DEBUG logging (--debug) goes to the console only, never to the log file.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import subprocess
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, List, Optional, Tuple

# Make "import app" work when run as `python tools/atv_test.py`
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    import pyatv  # noqa: F401  (fail early with a clear message if missing)
    from pyatv.const import FeatureName, FeatureState, KeyboardFocusState
    from app import config
    from app.config import DATA_DIR, LOG_DIR, NETFLIX_BUNDLE_ID, NETFLIX_TEST_TEXT, STORAGE_FILE
    from app.logging_setup import setup_logging
    from app.services import netflix_test as nt
    from app.services.apple_tv import (
        PROTOCOLS_BY_NAME,
        AppleTVManager,
        describe_config,
        environment_info,
        exc_chain,
        pkg_version,
        protect_file,
    )
    from app.services.errors import DeviceOfflineError, ProtocolNotAdvertisedError, redact
except ImportError as exc:  # pragma: no cover
    print(f"A required package is not installed in this Python environment: {exc}")
    print("Run setup.bat (or: pip install -r requirements.txt) first.")
    sys.exit(2)

LOG_FILE = LOG_DIR / "atv_test.log"

# Names we *look for* in the discovered app list. We do NOT guess bundle IDs:
# anything reported for these comes from the Apple TV itself.
APP_NAME_HINTS = ("netflix", "plex", "youtube")

REMOTE_COMMANDS = {
    "home": "home",
    "menu": "menu",
    "up": "up",
    "down": "down",
    "left": "left",
    "right": "right",
    "select": "select",
    "play_pause": "play_pause",
    "playpause": "play_pause",
    # extras that pyatv exposes
    "play": "play",
    "pause": "pause",
    "stop": "stop",
    "top_menu": "top_menu",
    "home_hold": "home_hold",
    "wakeup": "wakeup",
    "suspend": "suspend",
}
REMOTE_ALL_SEQUENCE = [
    "home", "menu", "up", "down", "left", "right", "select", "play_pause",
]

log = logging.getLogger("atv_test")


def pyatv_version() -> Optional[str]:
    return pkg_version("pyatv")


def pinned_pyatv_version() -> Optional[str]:
    return config.pinned_pyatv_version()


def hr(char: str = "-", width: int = 72) -> str:
    return char * width


# --------------------------------------------------------------------------- #
# Printing a failure with pyatv's raw error + the documented next step
# --------------------------------------------------------------------------- #
def alternatives_for(exc: BaseException, protocol_hint: str) -> List[str]:
    """Map an exception to the *documented* pyatv next step. No workarounds."""
    names = {c.__name__ for c in type(exc).__mro__}
    out: List[str] = []

    if names & {"NotSupportedError", "NoServiceError", "UnsupportedProtocolError"}:
        out.append(
            f"pyatv reports this operation is not available over the protocols "
            f"currently configured. Expected protocol: {protocol_hint}."
        )
        out.append("Run 'info' to see which protocols are present and paired.")
        out.append(
            "If Companion is missing or unpaired: 'pair <ip> --protocol companion'. "
            "If the device does not advertise Companion at all, pyatv has no "
            "supported route for this operation on this device."
        )
    if names & {"NoCredentialsError", "AuthenticationError", "InvalidCredentialsError"}:
        out.append(
            "Credentials are missing or rejected. Re-pair: "
            "'pair <ip> --protocol companion' (and --protocol airplay)."
        )
    if names & {
        "ConnectionFailedError", "ConnectionLostError", "OperationTimeoutError",
        "TimeoutError", "ConnectionRefusedError", "OSError",
    }:
        out.append(
            "Network/connection problem. Check the IP, routing/firewall between "
            "this PC and the Apple TV VLAN, and that the Apple TV is awake "
            "(a sleeping Apple TV may not answer). Retry after waking it with its "
            "physical remote."
        )
    if names & {"BackOffError"}:
        out.append(
            "The device asked pyatv to back off after repeated pairing/auth "
            "attempts. Wait a few minutes and retry."
        )
    if names & {"PairingError"}:
        out.append(
            "Pairing failed. Check the PIN shown on the TV was entered exactly, "
            "and retry. Unpair stale entries on the Apple TV if repeated."
        )
    if names & {"InvalidStateError", "BlockedStateError"}:
        out.append(
            "The device is in a state that blocks this command (e.g. no text "
            "field focused for keyboard input). Put the Apple TV on a screen "
            "with an active text field and retry."
        )
    if not out:
        out.append("No documented pyatv alternative mapped for this error.")
        out.append("Re-run with --trace for the full traceback, or --debug (console only).")
    return out


def print_failure(
    operation: str,
    exc: BaseException,
    protocol_hint: str,
    trace: bool,
    extra: Optional[List[str]] = None,
) -> None:
    print()
    print(hr("="))
    print("FAILED")
    print(hr("="))
    print(f"Operation attempted : {operation}")
    print(f"pyatv protocol      : {protocol_hint}")
    print("Exception chain     :")
    for line in exc_chain(exc):
        print(f"    {line}")
    if extra:
        for line in extra:
            print(f"Diagnostic          : {line}")
    print("Supported next steps:")
    for alt in alternatives_for(exc, protocol_hint):
        print(f"    - {alt}")
    if trace:
        print(hr())
        traceback.print_exception(type(exc), exc, exc.__traceback__)
    print(hr("="))


async def timed(
    name: str,
    ip: str,
    protocol_hint: str,
    fn: Callable[[], Awaitable[Any]],
    trace: bool,
    extra_on_fail: Optional[Callable[[], List[str]]] = None,
    detail: str = "",
    ok_label: str = " OK ",
) -> Tuple[bool, Any, float]:
    """Run one operation and print its result / full diagnostics.

    ok_label: use e.g. "SENT" for commands whose real effect can only be
    confirmed on the TV (launch, text): a clean return is NOT proof of effect.

    Logging happens inside the shared AppleTVDevice layer (one log line per
    operation), so nothing is logged here.
    """
    start = time.monotonic()
    try:
        result = await fn()
        ms = (time.monotonic() - start) * 1000
        print(f"[{ok_label}] {name:<28} {ms:7.0f} ms  ({protocol_hint})")
        return True, result, ms
    except Exception as exc:  # noqa: BLE001 - we intentionally show everything
        ms = (time.monotonic() - start) * 1000
        extra = extra_on_fail() if extra_on_fail else None
        print(f"[FAIL] {name:<28} {ms:7.0f} ms  ({protocol_hint})")
        print_failure(name, exc, protocol_hint, trace, extra)
        return False, exc, ms


# --------------------------------------------------------------------------- #
# Device description (printing only; data comes from the shared layer)
# --------------------------------------------------------------------------- #
def print_device(d: dict, index: Optional[int] = None) -> None:
    head = f"Device {index}" if index is not None else "Device"
    print(hr("="))
    print(f"{head}: {d['name']}")
    print(hr("="))
    print(f"  IP address     : {d['address']}")
    print(f"  Identifier     : {d['identifier']}")
    if len(d["all_identifiers"]) > 1:
        print(f"  All identifiers: {', '.join(d['all_identifiers'])}")
    print(f"  Model          : {d['model']}  ({d['model_str']})  raw={d['raw_model']}")
    print(f"  OS / version   : {d['os']} {d['version']}  build={d['build']}")
    print(f"  MAC            : {d['mac']}")
    print(f"  Deep sleep     : {d['deep_sleep']}")
    print("  Protocols discovered:")
    for s in d["services"]:
        print(
            f"    - {s['protocol']:<10} port={s['port']:<6} pairing={s['pairing']:<12} "
            f"credentials_stored={'yes' if s['has_credentials'] else 'no':<3} "
            f"password_required={'yes' if s['requires_password'] else 'no'}"
        )
    if d["companion_available"]:
        state = "PAIRED (credentials stored)" if d["companion_paired"] else "available, NOT paired"
        print(f"  Companion      : {state}")
    else:
        print("  Companion      : NOT advertised by this device")
        print(
            "                   (app list, app launch and keyboard text all need "
            "Companion in pyatv)"
        )


# --------------------------------------------------------------------------- #
# Session: targeted scan + connect + always close, via the SHARED device layer
# --------------------------------------------------------------------------- #
class Session:
    """Targeted (unicast) scan of one known IP, then connect, then always close.

    Not discovery-free: the Apple TV must answer the unicast mDNS query. All real
    work is done by app.services.apple_tv.AppleTVDevice - the same object the
    GUI uses.
    """

    def __init__(self, ip: str, timeout: int, trace: bool):
        self.ip = ip
        self.timeout = timeout
        self.trace = trace
        self.manager = AppleTVManager(strict_pairing=False, scan_timeout=timeout)
        self.device = self.manager.device(ip, label=ip)
        self.last_focus = "not checked"

    @property
    def conf(self):
        return self.device.conf

    @property
    def atv(self):
        return self.device.atv

    async def __aenter__(self) -> "Session":
        ok, conf, _ = await timed(
            f"scan(targeted unicast {self.ip})", self.ip, "mDNS unicast query",
            lambda: self.device.scan(self.timeout), self.trace,
        )
        if not ok:
            return self
        if conf is None:
            print_offline(self.ip)
            return self
        await timed(
            f"connect({self.ip})", self.ip, "all configured protocols",
            lambda: self.device.connect(conf), self.trace,
        )
        return self

    async def __aexit__(self, *_exc) -> None:
        await self.device.close()

    def feature_state(self, feature: FeatureName) -> str:
        return self.device.feature_state(feature)

    def diag_lines(self, features: List[FeatureName]) -> List[str]:
        lines = []
        if self.conf is not None:
            d = describe_config(self.conf)
            lines.append(f"Device: {d['name']} | {d['model']} | {d['os']} {d['version']}")
            lines.append(
                "Protocols: "
                + ", ".join(
                    f"{s['protocol']}({'paired' if s['has_credentials'] else 'unpaired'})"
                    for s in d["services"]
                )
            )
        if self.atv is not None:
            for f in features:
                lines.append(f"Feature {f.name}: {self.feature_state(f)}")
        return lines


def print_offline(ip: str) -> None:
    print()
    print(hr("="))
    print("FAILED")
    print(hr("="))
    print(f"Operation attempted : targeted (unicast) mDNS scan of {ip} (pyatv.scan hosts=[ip])")
    print("pyatv protocol      : mDNS (unicast query)")
    print("Result              : no Apple TV answered the unicast query")
    print("Note                : this tool needs that answer before it can "
          "connect; there is no discovery-free path here.")
    print("Supported next steps:")
    print("    - Check the IP address and that the Apple TV is awake.")
    print("    - Check routing/firewall between this PC and the Apple TV VLAN "
          "(UDP 5353 unicast must be allowed both ways).")
    print("    - Try 'discover' to see whether multicast discovery sees it.")
    print("    - Run 'native <ip>' to see whether pyatv's own atvremote, using "
          "the same targeted scan, behaves differently.")
    print(hr("="))


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #
async def cmd_discover(args) -> int:
    manager = AppleTVManager(strict_pairing=False)
    print(f"Scanning LAN via multicast mDNS for {args.timeout}s ...")
    print("(Multicast discovery often fails across VLANs. Commands that take an <ip> "
          "use a targeted unicast mDNS query instead - still discovery, just not multicast.)")
    ok, res, _ = await timed(
        "scan(multicast)", "-", "mDNS (multicast)", lambda: manager.discover(args.timeout), args.trace
    )
    if not ok:
        return 1
    if not res:
        print("No devices found via multicast.")
        print("  - Multicast mDNS often does not cross VLANs/WLC boundaries.")
        print("  - Try a known IP: 'info <ip>' (targeted unicast mDNS query, which the "
              "Apple TV must still answer).")
        return 1
    print(f"\nFound {len(res)} device(s).\n")
    for i, d in enumerate(res, 1):
        print_device(d, i)
        print()
    return 0


async def cmd_info(args) -> int:
    async with Session(args.ip, args.timeout, args.trace) as s:
        if s.conf is None:
            return 1
        print()
        print_device(describe_config(s.conf))
        if s.atv is None:
            return 1
        print("\n  Feature availability (as reported by pyatv after connect):")
        interesting = [
            FeatureName.Up, FeatureName.Down, FeatureName.Left, FeatureName.Right,
            FeatureName.Select, FeatureName.Menu, FeatureName.Home,
            FeatureName.PlayPause, FeatureName.AppList, FeatureName.LaunchApp,
            FeatureName.TextGet, FeatureName.TextClear, FeatureName.TextAppend,
            FeatureName.TextSet, FeatureName.TextFocusState, FeatureName.PowerState,
        ]
        for f in interesting:
            print(f"    {f.name:<16} {s.feature_state(f)}")
        return 0


async def cmd_pair(args) -> int:
    manager = AppleTVManager(strict_pairing=False, scan_timeout=args.timeout)
    ok, conf, _ = await timed(
        f"scan(targeted unicast {args.ip})", args.ip, "mDNS unicast query",
        lambda: manager.device(args.ip).scan(args.timeout), args.trace,
    )
    if not ok:
        return 1
    if conf is None:
        print_offline(args.ip)
        return 1
    print()
    print_device(describe_config(conf))

    chosen = ["companion", "airplay"] if args.protocol == "all" else [args.protocol]
    rc = 0
    for name in chosen:
        print()
        print(hr("-"))
        print(f"Pairing protocol: {PROTOCOLS_BY_NAME[name].name}")
        print(hr("-"))
        if not await pair_protocol(manager, name, args):
            rc = 1
    print()
    print("Next: python tools/atv_test.py info " + args.ip)
    return rc


async def pair_protocol(manager: AppleTVManager, name: str, args) -> bool:
    """Pairing via the shared AppleTVManager (same code path as the GUI)."""
    proto = PROTOCOLS_BY_NAME[name]
    session_id = None
    try:
        info = await manager.start_pairing(args.ip, name)
        session_id = info["session_id"]
        if info["device_provides_pin"]:
            print("The Apple TV is now showing a PIN on screen.")
            pin = input("Enter the PIN shown on the TV: ").strip()
        else:
            print("This protocol expects YOU to provide the PIN.")
            pin = input("Enter the PIN (check the TV / docs; 4 digits, e.g. 1234): ").strip()
        await manager.finish_pairing(session_id, pin)
        print(f"[ OK ] Paired {proto.name}. Credentials stored locally (not displayed).")
        return True
    except ProtocolNotAdvertisedError:
        print(f"{proto.name} is not advertised by this device - skipping.")
        print("(pyatv can only pair protocols the device advertises.)")
        return False
    except DeviceOfflineError:
        print_offline(args.ip)
        return False
    except Exception as exc:  # noqa: BLE001
        print_failure(f"pair {proto.name}", exc, proto.name, args.trace)
        return False
    finally:
        if session_id:
            await manager.cancel_pairing(session_id)  # no-op once finished


async def fetch_apps(s: Session):
    return await timed(
        "apps.app_list", s.ip, f"Apps via {s.device.serviced_by('apps', 'app_list')}",
        s.device.app_list, s.trace,
        extra_on_fail=lambda: s.diag_lines([FeatureName.AppList, FeatureName.LaunchApp]),
    )


async def cmd_apps(args) -> int:
    async with Session(args.ip, args.timeout, args.trace) as s:
        if s.atv is None:
            return 1
        ok, apps, _ = await fetch_apps(s)
        if not ok:
            return 1
        print(f"\n{len(apps)} launchable app(s) reported by the Apple TV:\n")
        print(f"  {'NAME':<34} BUNDLE ID")
        print(f"  {'-'*34} {'-'*40}")
        for a in apps:
            print(f"  {(a['name'] or '(no name)'):<34} {a['bundle_id']}")

        print("\nTargets of interest (from the device's own list, nothing guessed):")
        found, _near = nt.find_netflix(apps)
        print(f"  Netflix exact ID {NETFLIX_BUNDLE_ID}: "
              f"{'FOUND' if found else 'NOT in app list'}")
        discovered = {}
        for hint in APP_NAME_HINTS:
            hits = [a for a in apps if hint in (a["name"] or "").lower()
                    or hint in a["bundle_id"].lower()]
            if hits:
                for a in hits:
                    print(f"  {hint:<8}: {a['name']}  ->  {a['bundle_id']}")
                discovered[hint] = hits
            else:
                print(f"  {hint:<8}: not found on this device")
        if args.save:
            out = DATA_DIR / f"apps_{args.ip.replace('.', '_')}.json"
            payload = {
                "ip": args.ip,
                "captured_utc": datetime.now(timezone.utc).isoformat(),
                "apps": apps,
                "targets": discovered,
            }
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            print(f"\nSaved app list to {out}")
        return 0


async def cmd_launch(args) -> int:
    async with Session(args.ip, args.timeout, args.trace) as s:
        if s.atv is None:
            return 1
        ok, _, _ = await timed(
            f"apps.launch_app({args.bundle_id})", args.ip,
            f"Apps via {s.device.serviced_by('apps', 'launch_app')}",
            lambda: s.device.launch_app(args.bundle_id), args.trace,
            extra_on_fail=lambda: s.diag_lines([FeatureName.LaunchApp, FeatureName.AppList]),
            ok_label="SENT",
        )
        if ok:
            # A clean return is NOT proof the app opened.
            print("\nCommand accepted by pyatv. Confirm visually that "
                  f"{'Netflix' if args.bundle_id == NETFLIX_BUNDLE_ID else args.bundle_id} opened.")
        return 0 if ok else 1


async def send_remote(s: Session, cmd: str) -> bool:
    method = REMOTE_COMMANDS[cmd]
    feature_map = {
        "home": FeatureName.Home, "menu": FeatureName.Menu, "up": FeatureName.Up,
        "down": FeatureName.Down, "left": FeatureName.Left, "right": FeatureName.Right,
        "select": FeatureName.Select, "play_pause": FeatureName.PlayPause,
    }
    feats = [feature_map[method]] if method in feature_map else []
    ok, _, _ = await timed(
        f"remote.{method}", s.ip,
        f"RemoteControl via {s.device.serviced_by('remote_control', method)}",
        lambda: s.device.remote(method), s.trace,
        extra_on_fail=lambda: s.diag_lines(feats),
        ok_label="SENT",
    )
    return ok


async def cmd_remote(args) -> int:
    cmd = args.command.lower()
    if cmd not in REMOTE_COMMANDS:
        print(f"Unknown remote command '{cmd}'. Valid: {', '.join(sorted(REMOTE_COMMANDS))}")
        return 2
    async with Session(args.ip, args.timeout, args.trace) as s:
        if s.atv is None:
            return 1
        return 0 if await send_remote(s, cmd) else 1


async def cmd_remote_all(args) -> int:
    print("This sends: " + ", ".join(REMOTE_ALL_SEQUENCE))
    print("Watch the TV. Delay between commands: "
          f"{args.delay}s. It WILL change what is on screen.\n")
    async with Session(args.ip, args.timeout, args.trace) as s:
        if s.atv is None:
            return 1
        results = {}
        for cmd in REMOTE_ALL_SEQUENCE:
            results[cmd] = await send_remote(s, cmd)
            await asyncio.sleep(args.delay)
        print("\nSummary:")
        for cmd, ok in results.items():
            print(f"  {cmd:<12} {'OK' if ok else 'FAILED'}")
        print("\nNote: 'OK' means pyatv sent it without error. Confirm on screen that it had an effect.")
        return 0 if all(results.values()) else 1


async def focus_name(s: Session) -> str:
    try:
        s.last_focus = await s.device.text_focus_state()
    except Exception as exc:  # noqa: BLE001
        s.last_focus = f"unavailable ({type(exc).__name__}: {exc})"
    return s.last_focus


TEXT_FEATURES = [
    FeatureName.TextFocusState, FeatureName.TextGet, FeatureName.TextClear,
    FeatureName.TextAppend, FeatureName.TextSet,
]


def text_diag(s: Session) -> List[str]:
    lines = s.diag_lines(TEXT_FEATURES)
    lines.append(f"Keyboard focus state: {s.last_focus}")
    lines.append(
        "Companion keyboard input only works while a text field is focused on "
        "the Apple TV (an on-screen keyboard is showing)."
    )
    return lines


async def text_op(args, name: str, fn_factory) -> int:
    async with Session(args.ip, args.timeout, args.trace) as s:
        if s.atv is None:
            return 1
        state = await focus_name(s)
        print(f"Keyboard focus state: {state}")
        if state != KeyboardFocusState.Focused.name:
            print("  (No focused text field reported - the operation may fail. "
                  "Open a search/login field on the TV first.)")

        # NOTE: text content is deliberately never logged; only its length.
        method = name.split(".", 1)[1]
        ok, res, _ = await timed(
            name, args.ip,
            f"Keyboard via {s.device.serviced_by('keyboard', method)}",
            lambda: fn_factory(s.device), args.trace,
            extra_on_fail=lambda: text_diag(s),
            ok_label=" OK " if method == "text_get" else "SENT",
        )
        if ok and name == "keyboard.text_get":
            print(f"Current text: {res!r}")
        elif ok:
            print("Command accepted by pyatv. Confirm visually on the Apple TV.")
        return 0 if ok else 1


async def cmd_text_get(args) -> int:
    return await text_op(args, "keyboard.text_get", lambda d: d.text_get())


async def cmd_text_clear(args) -> int:
    return await text_op(args, "keyboard.text_clear", lambda d: d.text_clear())


async def cmd_text_append(args) -> int:
    return await text_op(args, "keyboard.text_append", lambda d: d.text_append(args.text))


async def cmd_text_set(args) -> int:
    return await text_op(args, "keyboard.text_set", lambda d: d.text_set(args.text))


async def cmd_probe(args) -> int:
    """Read-only capability report. Sends NO commands that change TV state."""
    async with Session(args.ip, args.timeout, args.trace) as s:
        if s.conf is None:
            return 1
        report: dict = {
            "captured_utc": datetime.now(timezone.utc).isoformat(),
            "pyatv_version": pyatv_version(),
            "environment": environment_info(),
            "device": describe_config(s.conf),
            "connected": s.atv is not None,
        }
        print()
        print_device(report["device"])
        if s.atv is not None:
            snap = await s.device.snapshot()
            feats = snap["feature_states"]
            report["features"] = feats
            report["interface_map"] = snap["interface_map"]
            report["feature_protocol"] = snap["feature_protocol"]
            report["feature_groups"] = snap["groups"]
            print("\n  pyatv interface -> protocols connected:")
            for iface, protos in report["interface_map"].items():
                print(f"    {iface:<16} {', '.join(protos) or '(none)'}")

            print("\n  Feature states:")
            for k in ("Up", "Down", "Left", "Right", "Select", "Menu", "Home",
                      "PlayPause", "AppList", "LaunchApp", "TextFocusState",
                      "TextGet", "TextClear", "TextAppend", "TextSet"):
                print(f"    {k:<16} {feats.get(k)}")

            ok, apps, _ = await fetch_apps(s)
            report["app_list_ok"] = ok
            if ok:
                found, _near = nt.find_netflix(apps)
                report["app_count"] = len(apps)
                report["netflix_in_app_list"] = found is not None
                print(f"\n  App list: {len(apps)} apps; Netflix ({NETFLIX_BUNDLE_ID}) "
                      f"{'present' if found else 'NOT present'}")
            else:
                report["app_list_error"] = "; ".join(exc_chain(apps))[:500]

            report["text_focus_state"] = await focus_name(s)
            print(f"  Keyboard focus state: {report['text_focus_state']}")
        out = DATA_DIR / f"probe_{args.ip.replace('.', '_')}.json"
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"\nReport saved: {out}  (contains no credentials)")
        print("Note: 'Available' means pyatv offers the feature; it does not prove "
              "it works. Use remote / launch / text-* to confirm.")
        return 0


async def cmd_version(args) -> int:
    env = environment_info()
    installed, pinned = env["pyatv_version"], env["pyatv_pinned_version"]
    match = installed is not None and installed == pinned
    print(hr("="))
    print("Destiny ATV Controller - environment")
    print(hr("="))
    print(f"  Project version  : {env['project_version']}")
    print(f"  Python           : {env['python_version']} ({env['python_implementation']})")
    print(f"  Python executable: {env['python_executable']}")
    print(f"  OS               : {env['os']}  [{env['machine']}]")
    print(f"  pyatv installed  : {installed}")
    print(f"  pyatv pinned     : {pinned}  (requirements.txt)")
    print(f"  Pin check        : {'MATCH' if match else 'MISMATCH - run setup.bat to reinstall the pinned version'}")
    for name, ver in env["key_dependencies"].items():
        print(f"  {name:<17}: {ver}")
    print(f"  Credential store : {STORAGE_FILE}  ({'exists' if STORAGE_FILE.exists() else 'not created yet'})")
    print(f"  Log file         : {LOG_FILE}")
    return 0 if match else 1


# --------------------------------------------------------------------------- #
# native (pyatv's own atvremote) cross-check
# --------------------------------------------------------------------------- #
def native_base(ip: str, timeout: int) -> List[str]:
    return [
        sys.executable, "-m", "pyatv.scripts.atvremote",
        "--storage-filename", str(STORAGE_FILE),
        "--scan-hosts", ip,
        "--scan-timeout", str(timeout),
    ]


def native_equivalents(ip: str) -> List[str]:
    sf = str(STORAGE_FILE)
    return [
        f'atvremote --scan-hosts {ip} scan',
        f'atvremote --storage-filename "{sf}" --scan-hosts {ip} --protocol companion pair',
        f'atvremote --storage-filename "{sf}" --scan-hosts {ip} wizard      (pairs EVERY protocol that needs it, incl. AirPlay)',
        f'atvremote --storage-filename "{sf}" --scan-hosts {ip} features',
        f'atvremote --storage-filename "{sf}" --scan-hosts {ip} app_list',
        f'atvremote --storage-filename "{sf}" --scan-hosts {ip} launch_app={NETFLIX_BUNDLE_ID}',
        f'atvremote --storage-filename "{sf}" --scan-hosts {ip} text_focus_state',
        f'atvremote --storage-filename "{sf}" --scan-hosts {ip} text_get',
        f'atvremote --storage-filename "{sf}" --scan-hosts {ip} text_set="{NETFLIX_TEST_TEXT}"',
    ]


async def cmd_native(args) -> int:
    """Run the equivalent checks through pyatv's own atvremote, same credential store."""
    checks: List[Tuple[str, str]] = [
        ("scan", "scan"),
        ("features", "features"),
        ("app_list", "app_list"),
        ("text_focus_state", "text_focus_state"),
        ("text_get", "text_get"),
    ]
    if args.launch:
        checks.append(("launch_app", f"launch_app={args.launch}"))
    if args.text_set is not None:
        checks.append(("text_set", f"text_set={args.text_set}"))

    print(hr("="))
    print("Native pyatv cross-check (atvremote), same credential store as this tool")
    print(hr("="))
    print("Purpose: if atvremote succeeds where our commands fail, the bug is in this")
    print("wrapper; if both fail the same way, it is the device / pyatv / network.")
    print("Output is REDACTED: pyatv prints stored credentials in full in 'scan' output.")
    print("Default checks are read-only. Add --launch BUNDLE and/or --text-set TEXT to")
    print("also exercise those. Pairing (pair/wizard) is interactive, so not run here.\n")

    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    results: List[Tuple[str, bool, int]] = []
    for label, command in checks:
        cmd = native_base(args.ip, args.timeout) + [command]
        shown = "atvremote " + " ".join(
            f'"{c}"' if " " in c else c for c in cmd[3:]
        )
        print(hr("-"))
        print(f"native: {label}")
        print(f"  $ {redact(shown)}")
        start = time.monotonic()

        def _run(c=cmd):
            return subprocess.run(
                c, capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=90, env=env,
            )

        try:
            proc = await asyncio.to_thread(_run)
            out = (proc.stdout or "") + (proc.stderr or "")
            rc = proc.returncode
        except subprocess.TimeoutExpired:
            out, rc = "atvremote timed out after 90s", 124
        except Exception as exc:  # noqa: BLE001
            out, rc = f"could not run atvremote: {type(exc).__name__}: {exc}", 127
        ms = (time.monotonic() - start) * 1000
        failed = rc != 0 or re.search(r"Traceback|\bERROR\b|Exception", out) is not None
        if label == "scan" and not re.search(r"^\s*Name:", out, re.M):
            failed = True  # exit code 0 but no device listed
            out += "\n(no device listed in scan results)"
        log.info("op=native.%s ip=%s ok=%s rc=%s duration_ms=%.0f",
                 label, args.ip, not failed, rc, ms)  # output deliberately not logged
        body = redact(out).strip() or "(no output)"
        for line in body.splitlines():
            print(f"  | {line}")
        print(f"  [{'FAIL' if failed else ' OK '}] exit code {rc}, {ms:.0f} ms")
        results.append((label, not failed, rc))

    if STORAGE_FILE.exists():
        protect_file(STORAGE_FILE)  # atvremote may have created it with default permissions
    print()
    print(hr("="))
    print("Native summary                          compare with this tool")
    print(hr("="))
    compare = {
        "scan": "info / discover", "features": "info / probe", "app_list": "apps",
        "text_focus_state": "text-get (focus line)", "text_get": "text-get",
        "launch_app": "launch", "text_set": "text-set",
    }
    for label, ok, rc in results:
        print(f"  {label:<18} {'OK ' if ok else 'FAIL'}   ->  atv.bat {compare.get(label, '')}")
    print("\nNote: text_focus_state / text_get fail or return empty unless a text field")
    print("is focused on the Apple TV. That is expected when run outside the keyboard test.")
    print("\nRun these by hand (from an activated venv) if you prefer; NEVER paste raw")
    print("'atvremote scan' output anywhere - it contains your credentials:")
    for line in native_equivalents(args.ip):
        print(f"  {line}")
    return 0 if all(ok for _, ok, _ in results) else 1


# --------------------------------------------------------------------------- #
# netflix-test (interactive, staged) - same primitives and result file as the GUI
# --------------------------------------------------------------------------- #
async def _prompt(loop: asyncio.AbstractEventLoop, text: str) -> str:
    # input() runs in a thread so the pyatv connection keeps being serviced.
    return (await loop.run_in_executor(None, input, text)).strip()


async def _ask_yn(loop, text: str, default: Optional[bool]) -> bool:
    suffix = {False: " [y/N] ", True: " [Y/n] ", None: " [y/n] "}[default]
    while True:
        ans = (await _prompt(loop, text + suffix)).lower()
        if not ans and default is not None:
            return default
        if ans in ("y", "yes"):
            return True
        if ans in ("n", "no"):
            return False
        print("Please answer y or n.")


def _stage(title: str) -> None:
    print()
    print(hr("="))
    print(title)
    print(hr("="))


def _verdict(value: Optional[bool]) -> str:
    return {True: "YES", False: "NO", None: "not tested"}[value]


async def cmd_netflix_test(args) -> int:
    loop = asyncio.get_running_loop()
    r = nt.new_record(args.ip, environment_info())
    out_path = nt.record_path(args.ip, r)

    def stop(where: str) -> int:
        r["stopped_at"] = where
        print(f"\nStopping at: {where}")
        return 1

    def note_error(stage: str, exc: BaseException) -> None:
        r["errors"].append({"stage": stage, "exception_chain": exc_chain(exc)})

    print(hr("="))
    print("Netflix provisioning feasibility test (interactive, staged)")
    print(hr("="))
    print("Uses ONLY harmless text. No Netflix credentials are entered, stored or logged.")
    print("Every step that changes the TV asks first. Ctrl+C stops at any time.")
    rc = 1
    try:
        async with Session(args.ip, args.timeout, args.trace) as s:
            # ---- A. Connect ------------------------------------------------ #
            _stage("STAGE A - Connect")
            if s.conf is None or s.atv is None:
                return stop("A: connect failed (see diagnostics above)")
            d = describe_config(s.conf)
            print(f"  Device: {d['name']} | {d['model']} | {d['os']} {d['version']} (build {d['build']})")
            print("  Protocols: " + ", ".join(
                f"{x['protocol']}({'paired' if x['has_credentials'] else 'unpaired'})"
                for x in d["services"]))
            if not d["companion_available"]:
                r["device"] = {k: v for k, v in d.items() if k not in ("mac", "services")}
                r["protocols"] = d["services"]
                return stop("A: Companion is not advertised by this device")
            if not d["companion_paired"]:
                r["device"] = {k: v for k, v in d.items() if k not in ("mac", "services")}
                r["protocols"] = d["services"]
                r["companion_credentials_loaded"] = False
                print("  Companion is not paired. Run: atv.bat pair " + args.ip + " --protocol companion")
                return stop("A: Companion not paired")
            print("  Companion credentials loaded from local storage: YES")

            snap = await s.device.snapshot()
            nt.apply_snapshot(r, snap)
            print("  pyatv interface -> protocols connected:")
            for iface, protos in r["interface_map"].items():
                print(f"    {iface:<16} {', '.join(protos) or '(none)'}")

            # ---- B / C. Feature checks ------------------------------------- #
            _stage("STAGE B - FeatureName.LaunchApp")
            print(f"  LaunchApp: {r['launch_app_feature_state']}"
                  f"   (reported by: {r['feature_protocol'].get('LaunchApp', 'unknown')})")
            _stage("STAGE C - FeatureName.AppList")
            print(f"  AppList  : {r['app_list_feature_state']}"
                  f"   (reported by: {r['feature_protocol'].get('AppList', 'unknown')})")
            for fname, st in (("LaunchApp", r["launch_app_feature_state"]),
                              ("AppList", r["app_list_feature_state"])):
                if st != FeatureState.Available.name:
                    print(f"  ! {fname} is '{st}', not 'Available'. Continuing so we can see what "
                          "actually happens; treat results with caution.")

            # ---- D. App list ------------------------------------------------ #
            _stage("STAGE D - Request app list")
            ok, apps, _ = await fetch_apps(s)
            r["app_list_ok"] = ok
            if ok:
                r["app_count"] = len(apps)
                print(f"  {len(apps)} apps returned by the Apple TV.")
            else:
                note_error("D: app_list", apps)
                if not await _ask_yn(loop, "App list failed. Attempt the Netflix launch anyway?", False):
                    return stop("D: app list failed")

            # ---- E. Find exact bundle id ----------------------------------- #
            _stage(f"STAGE E - Search app list for exact bundle ID {NETFLIX_BUNDLE_ID}")
            found = None
            if ok:
                found, near = nt.find_netflix(apps)
                r["netflix_bundle_found"] = found is not None
                if found:
                    r["netflix_entry"] = found
                    print("  Apple TV returned this entry:")
                    print(f"    name      : {found['name']}")
                    print(f"    bundle id : {found['bundle_id']}")
                else:
                    r["netflix_near_matches"] = near
                    print(f"  Exact bundle ID {NETFLIX_BUNDLE_ID} is NOT in the app list.")
                    for a in near:
                        print(f"    similar entry from the device: {a['name']} -> {a['bundle_id']}")
                    if not near:
                        print("    (no app with 'netflix' in its name or id)")

            question = "Launch Netflix now?" if found else (
                "Netflix was not confirmed in the app list. Attempt the launch anyway?")
            if not await _ask_yn(loop, question, False):
                return stop("launch declined by user")

            # ---- Launch ---------------------------------------------------- #
            _stage("LAUNCH")
            lok, lres, _ = await timed(
                f"apps.launch_app({NETFLIX_BUNDLE_ID})", args.ip,
                f"Apps via {s.device.serviced_by('apps', 'launch_app')}",
                lambda: s.device.launch_app(NETFLIX_BUNDLE_ID), args.trace,
                extra_on_fail=lambda: s.diag_lines([FeatureName.LaunchApp, FeatureName.AppList]),
                ok_label="SENT",
            )
            r["launch_command_returned_successfully"] = lok
            r["launch_serviced_by"] = s.device.serviced_by("apps", "launch_app")
            if lok:
                # A clean return is NOT evidence that Netflix opened.
                print("\\nCommand accepted by pyatv. Confirm visually that Netflix opened.")
                r["user_confirmed_netflix_launch"] = await _ask_yn(
                    loop, "Did Netflix actually open?", None)
            else:
                note_error("launch_app", lres)
            if not r["user_confirmed_netflix_launch"]:
                if not await _ask_yn(loop, "Netflix is not confirmed open. Continue to the keyboard stage anyway?", False):
                    return stop("Netflix launch not confirmed")

            # ---- Keyboard --------------------------------------------------- #
            _stage("KEYBOARD - harmless text only")
            print("Navigate Netflix to a harmless text field such as Search.")
            print("Do NOT test credentials yet.")
            print("When the on-screen keyboard is visible press ENTER.")
            await _prompt(loop, "> ")
            while True:
                state = await focus_name(s)
                r["keyboard_focus_state"] = state
                print(f"  keyboard.text_focus_state = {state}"
                      f"   (Keyboard via {s.device.serviced_by('keyboard', 'text_focus_state')})")
                if state == KeyboardFocusState.Focused.name:
                    r["keyboard_focus_detected"] = True
                    break
                r["keyboard_focus_detected"] = False
                print("  Not focused. The Companion keyboard only works while a text field is active.")
                if not await _ask_yn(loop, "Open the keyboard and re-check focus?", True):
                    return stop("keyboard focus not detected")
                await _prompt(loop, "Press ENTER to re-check... ")

            if not await _ask_yn(loop, f"Inject harmless test text '{NETFLIX_TEST_TEXT}'?", False):
                return stop("text injection declined by user")

            tok, tres, _ = await timed(
                "keyboard.text_set", args.ip,
                f"Keyboard via {s.device.serviced_by('keyboard', 'text_set')}",
                lambda: s.device.text_set(NETFLIX_TEST_TEXT), args.trace,
                extra_on_fail=lambda: text_diag(s), ok_label="SENT",
            )
            r["text_set_returned_successfully"] = tok
            r["text_set_serviced_by"] = s.device.serviced_by("keyboard", "text_set")
            if tok:
                print("\\nCommand accepted by pyatv. Confirm visually on the Apple TV.")
                r["user_confirmed_text_appeared"] = await _ask_yn(
                    loop, f"Did {NETFLIX_TEST_TEXT} appear on the Apple TV?", None)
                try:  # read-only cross-check of what the device reports
                    current = await s.device.text_get()
                    r["text_get_after_set_matches"] = (current == NETFLIX_TEST_TEXT)
                    print(f"  text_get read-back matches test text: "
                          f"{_verdict(r['text_get_after_set_matches'])}")
                except Exception as exc:  # noqa: BLE001
                    note_error("text_get read-back", exc)
                    print(f"  text_get read-back failed: {type(exc).__name__}: {exc}")
            else:
                note_error("text_set", tres)
            r["completed"] = True  # ran through every stage; see the summary for outcomes
            rc = 0 if tok else 1
    except (KeyboardInterrupt, EOFError):
        r["stopped_at"] = r["stopped_at"] or "interrupted by user / no interactive input"
        print("\\nInterrupted.")
        rc = 130
    finally:
        nt.save_record(r, out_path)
        _print_netflix_summary(r, out_path)
    return rc


def _print_netflix_summary(r: dict, out_path: Path) -> None:
    print()
    print(hr("="))
    print("RESULT SUMMARY")
    print(hr("="))
    rows = [
        ("Companion credentials loaded from storage", r["companion_credentials_loaded"]),
        ("Netflix exact bundle ID in app_list", r["netflix_bundle_found"]),
        ("launch_app returned without error", r["launch_command_returned_successfully"]),
        ("Netflix launch VISUALLY confirmed", r["user_confirmed_netflix_launch"]),
        ("Keyboard focus detected", r["keyboard_focus_detected"]),
        ("text_set returned without error", r["text_set_returned_successfully"]),
        (f"'{NETFLIX_TEST_TEXT}' VISUALLY confirmed", r["user_confirmed_text_appeared"]),
    ]
    for label, val in rows:
        print(f"  {label:<46} {_verdict(val)}")
    print("\n  Not covered here (run separately): pairing itself, basic remote keys.")
    if r["stopped_at"]:
        print(f"  Stopped early at: {r['stopped_at']}")
    print(f"\nFull result saved to: {out_path}")
    print("(contains no credentials; safe to share after a glance)")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="atv_test.py",
        description="Destiny ATV Controller - Phase 1 Apple TV bench-test utility.",
    )
    p.add_argument("--timeout", type=int, default=8, help="scan timeout seconds (default 8)")
    p.add_argument("--trace", action="store_true", help="print full Python tracebacks on failure")
    p.add_argument("--debug", action="store_true",
                   help="pyatv DEBUG output to console only (may be sensitive)")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("version", help="show Python / pyatv / OS / project versions and pin check")
    sub.add_parser("discover", help="multicast scan for Apple TVs")

    def with_ip(name: str, help_: str):
        sp = sub.add_parser(name, help=help_)
        sp.add_argument("ip", help="Apple TV IP address")
        return sp

    with_ip("info", "show device details, protocols and feature availability")
    sp = with_ip("pair", "pair and store credentials locally")
    sp.add_argument("--protocol", default="companion",
                    choices=["companion", "airplay", "mrp", "raop", "dmap", "all"],
                    help="protocol to pair (default: companion only; 'all' = companion "
                         "then airplay; AirPlay is only paired if you ask for it)")
    sp = with_ip("apps", "list launchable apps and bundle IDs")
    sp.add_argument("--save", action="store_true", help="save app list JSON to data/")
    sp = with_ip("launch", "launch an app by bundle id")
    sp.add_argument("bundle_id", help=f"e.g. {NETFLIX_BUNDLE_ID}")
    sp = with_ip("remote", "send one remote command")
    sp.add_argument("command", help=", ".join(sorted(REMOTE_COMMANDS)))
    sp = with_ip("remote-all", "send home/menu/up/down/left/right/select/play_pause in turn")
    sp.add_argument("--delay", type=float, default=1.5, help="seconds between commands")
    with_ip("text-get", "read current text field contents")
    with_ip("text-clear", "clear the focused text field")
    sp = with_ip("text-append", "append text to the focused field")
    sp.add_argument("text")
    sp = with_ip("text-set", "replace the focused field's text")
    sp.add_argument("text")
    with_ip("probe", "read-only capability report saved to data/")
    sp = with_ip("native", "cross-check using pyatv's own atvremote (read-only by default)")
    sp.add_argument("--launch", metavar="BUNDLE_ID", help="also run native launch_app=BUNDLE_ID")
    sp.add_argument("--text-set", metavar="TEXT", dest="text_set",
                    help="also run native text_set=TEXT (a text field must be focused)")
    with_ip("netflix-test", "interactive staged Netflix launch + Companion text test")
    return p


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

COMMANDS = {
    "version": cmd_version,
    "discover": cmd_discover,
    "info": cmd_info,
    "pair": cmd_pair,
    "apps": cmd_apps,
    "launch": cmd_launch,
    "remote": cmd_remote,
    "remote-all": cmd_remote_all,
    "text-get": cmd_text_get,
    "text-clear": cmd_text_clear,
    "text-append": cmd_text_append,
    "text-set": cmd_text_set,
    "probe": cmd_probe,
    "native": cmd_native,
    "netflix-test": cmd_netflix_test,
}


def main() -> int:
    args = build_parser().parse_args()
    setup_logging("atv_test", debug_console=args.debug)
    if sys.platform == "win32":
        # pyatv uses UDP/mDNS sockets; the selector loop is the well-supported
        # choice on Windows (Proactor lacks some datagram features).
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    log.info("cmd=%s", args.cmd)  # never log args (may contain text)
    try:
        return asyncio.run(COMMANDS[args.cmd](args))
    except KeyboardInterrupt:
        print("\nInterrupted.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
