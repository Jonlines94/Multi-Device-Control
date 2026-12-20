"""Apple TV Screen Test - how fast can the Fleet Controller see an Apple TV's screen?

A separate diagnostic program with its own window (no console). GPL-3.0, because it bundles pymobiledevice3. It:

  1. pairs with ONE Apple TV using the PIN the Apple TV shows (once; the pairing is remembered),
  2. connects to it over the network with a userspace tunnel (no administrator rights, no drivers),
  3. measures SCREENSHOTS: frames per second, time per frame, image size and resolution,
  4. measures LIVE VIDEO (the stream Xcode's Device Hub uses, tvOS 27+): frames per second, and shows it in the
     browser so it can be judged by eye,
  5. Mac only: checks whether the Apple TV appears as a video source to our own code (as it does in QuickTime),
  6. writes everything to "Apple TV Screen Test" on the Desktop (results.txt, sample screenshots, debug.log).

Protected video (Netflix, Apple TV app films...) is expected to be BLACK in both tests. That is correct.

Threads: the window (tkinter) runs on the main thread; the test runs in an asyncio loop on a worker thread.
Questions to the user are asked with modal dialogs on the window thread (TkUi.modal) while the worker waits.
"""
from __future__ import annotations

import asyncio
import builtins
import logging
import os
import platform
import queue
import socket
import statistics
import sys
import threading
import time
import traceback
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

TOOL_VERSION = "1.4.4"
TITLE = "Apple TV Screen Test"
SCREENSHOT_SECONDS = 20
N = 5 if sys.platform == "darwin" else 4      # number of steps shown
VIDEO_SECONDS = 30

OUT_DIR = Path.cwd()
REPORT: list[str] = []


# ================================================================== user interface

class Ui:
    """Facade the test steps talk to. This base class is the headless version (used by tests)."""

    def log(self, text: str = "", bold: bool = False) -> None:
        print(text, flush=True)

    def status(self, text: str) -> None:
        print(f"[{text}]", flush=True)

    # Blocking questions - called from the worker thread.
    def info(self, title: str, text: str) -> None:
        print(f"{title}: {text}")

    def yes_no(self, title: str, text: str) -> bool:
        return True

    def choose(self, title: str, text: str, options: list[str]) -> Optional[int]:
        return 0

    def ask_pin(self) -> str:
        return ""

    def ask_text(self, title: str, text: str, initial: str = "") -> str:
        return initial

    def ask_folder(self, title: str) -> str:
        return ""

    def finished(self, ok: bool) -> None:
        pass


UI: Ui = Ui()


class TkUi(Ui):
    def __init__(self) -> None:
        import tkinter as tk
        from tkinter import font, ttk

        if sys.platform == "win32":
            try:   # sharp text on high-DPI screens
                import ctypes
                ctypes.windll.shcore.SetProcessDpiAwareness(1)
            except Exception:  # noqa: BLE001
                pass
        self.tk = tk
        self.root = tk.Tk()
        self.root.title(f"{TITLE} {TOOL_VERSION}")
        self.root.geometry("860x620")
        self.root.minsize(640, 420)
        try:
            ico = Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / "lines-dev.ico"
            if ico.exists():
                self.root.iconbitmap(default=str(ico))
        except Exception:  # noqa: BLE001
            pass
        self._q: "queue.Queue[Callable[[], None]]" = queue.Queue()

        base = font.nametofont("TkDefaultFont").actual()["family"]
        mono = "Consolas" if sys.platform == "win32" else "Courier"
        head = ttk.Frame(self.root, padding=(16, 14, 16, 6))
        head.pack(fill="x")
        ttk.Label(head, text=TITLE, font=(base, 15, "bold")).pack(anchor="w")
        ttk.Label(head, text="Measures how fast the Fleet Controller can see an Apple TV's screen.",
                  foreground="#555").pack(anchor="w")
        self.status_var = tk.StringVar(value="Ready")
        ttk.Label(head, textvariable=self.status_var, font=(base, 11, "bold"), foreground="#1f5fbf").pack(
            anchor="w", pady=(10, 0))

        body = ttk.Frame(self.root, padding=(16, 4, 16, 4))
        body.pack(fill="both", expand=True)
        self.text = tk.Text(body, wrap="word", relief="solid", borderwidth=1, padx=10, pady=8,
                            font=(mono, 10), state="disabled")
        sb = ttk.Scrollbar(body, command=self.text.yview)
        self.text.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        self.text.tag_configure("bold", font=(mono, 10, "bold"))

        foot = ttk.Frame(self.root, padding=(16, 8, 16, 14))
        foot.pack(fill="x")
        self.start_btn = ttk.Button(foot, text="Start test", command=self._start)
        self.start_btn.pack(side="right")
        self.folder_btn = ttk.Button(foot, text="Open results folder", command=self._open_folder, state="disabled")
        self.folder_btn.pack(side="right", padx=(0, 8))
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self._on_start: Optional[Callable[[], None]] = None
        self.root.after(50, self._pump)

    # ---- window-thread plumbing
    def _pump(self) -> None:
        try:
            while True:
                self._q.get_nowait()()
        except queue.Empty:
            pass
        self.root.after(50, self._pump)

    def _post(self, fn: Callable[[], None]) -> None:
        self._q.put(fn)

    def modal(self, fn: Callable[[], Any]) -> Any:
        """Run fn on the window thread and wait for its answer (worker thread only)."""
        done = threading.Event()
        box: dict[str, Any] = {}

        def run() -> None:
            try:
                box["v"] = fn()
            finally:
                done.set()
        self._post(run)
        done.wait()
        return box.get("v")

    # ---- facade
    def log(self, text: str = "", bold: bool = False) -> None:
        def add() -> None:
            self.text.configure(state="normal")
            self.text.insert("end", text + "\n", ("bold",) if bold else ())
            self.text.see("end")
            self.text.configure(state="disabled")
        self._post(add)

    def status(self, text: str) -> None:
        self._post(lambda: self.status_var.set(text))

    def info(self, title: str, text: str) -> None:
        from tkinter import messagebox
        self.modal(lambda: messagebox.showinfo(title, text, parent=self.root))

    def yes_no(self, title: str, text: str) -> bool:
        from tkinter import messagebox
        return bool(self.modal(lambda: messagebox.askyesno(title, text, parent=self.root)))

    def choose(self, title: str, text: str, options: list[str]) -> Optional[int]:
        def dialog() -> Optional[int]:
            tk = self.tk
            from tkinter import ttk
            win = tk.Toplevel(self.root)
            win.title(title)
            win.transient(self.root)
            win.grab_set()
            ttk.Label(win, text=text, padding=(14, 12, 14, 6), wraplength=420).pack(anchor="w")
            lb = tk.Listbox(win, height=min(12, max(3, len(options))), width=60, activestyle="dotbox")
            for o in options:
                lb.insert("end", o)
            lb.selection_set(0)
            lb.pack(padx=14, fill="both", expand=True)
            picked: dict[str, Optional[int]] = {"i": None}

            def ok(_e: Any = None) -> None:
                sel = lb.curselection()
                picked["i"] = sel[0] if sel else None
                win.destroy()
            lb.bind("<Double-Button-1>", ok)
            ttk.Button(win, text="OK", command=ok).pack(pady=12)
            win.bind("<Return>", ok)
            win.update_idletasks()   # centre over the main window and take the keyboard
            x = self.root.winfo_rootx() + (self.root.winfo_width() - win.winfo_width()) // 2
            y = self.root.winfo_rooty() + (self.root.winfo_height() - win.winfo_height()) // 3
            win.geometry(f"+{max(x, 0)}+{max(y, 0)}")
            win.focus_force()
            lb.focus_set()
            lb.activate(0)
            self.root.wait_window(win)
            return picked["i"]
        return self.modal(dialog)

    def ask_pin(self) -> str:
        from tkinter import simpledialog
        pin = self.modal(lambda: simpledialog.askstring(
            "Apple TV PIN", "Type the PIN shown on the TV:", parent=self.root))
        return (pin or "").strip()

    def ask_text(self, title: str, text: str, initial: str = "") -> str:
        from tkinter import simpledialog
        value = self.modal(lambda: simpledialog.askstring(title, text, initialvalue=initial, parent=self.root))
        return (value or "").strip()

    def ask_folder(self, title: str) -> str:
        from tkinter import filedialog
        return self.modal(lambda: filedialog.askdirectory(title=title, parent=self.root, mustexist=True)) or ""

    def finished(self, ok: bool) -> None:
        def done() -> None:
            self.folder_btn.configure(state="normal")
            self.start_btn.configure(text="Close", state="normal", command=self._close)
        self._post(done)

    # ---- buttons
    def _start(self) -> None:
        self.start_btn.configure(state="disabled")
        if self._on_start:
            self._on_start()

    def _open_folder(self) -> None:
        try:
            if sys.platform == "win32":
                os.startfile(OUT_DIR)  # noqa: S606
            elif sys.platform == "darwin":
                import subprocess
                subprocess.run(["/usr/bin/open", str(OUT_DIR)], check=False)
            else:
                webbrowser.open(OUT_DIR.as_uri())
        except Exception:  # noqa: BLE001
            pass

    def _close(self) -> None:
        try:
            write_report()
        finally:
            self.root.destroy()
            os._exit(0)   # stop the test thread and any live stream at once


# ================================================================== helpers

def out_dir() -> Path:
    for base in (Path.home() / "OneDrive" / "Desktop", Path.home() / "Desktop", Path.home()):
        if base.is_dir():
            d = base / "Apple TV Screen Test"
            d.mkdir(parents=True, exist_ok=True)
            return d
    return Path.cwd()


def say(text: str = "") -> None:
    UI.log(text)
    logging.info("ui: %s", text)


def note(text: str) -> None:
    """Show AND keep for results.txt."""
    say(text)
    REPORT.append(text)


def heading(text: str) -> None:
    UI.log("")
    UI.log(text, bold=True)
    UI.status(text)
    REPORT.append("")
    REPORT.append("## " + text)


async def in_thread(fn: Callable[..., Any], *args: Any) -> Any:
    """Ask the user without blocking the asyncio loop (the live stream keeps running)."""
    return await asyncio.get_running_loop().run_in_executor(None, fn, *args)


def png_size(data: bytes) -> Optional[tuple[int, int]]:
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


class Stop(Exception):
    """Ends the test with a message for the user."""


# ================================================================== step 1: pairing

async def choose_or_pair() -> str:
    from pymobiledevice3.pair_records import iter_remote_paired_identifiers

    existing = sorted(set(iter_remote_paired_identifiers()))
    if existing:
        use = await in_thread(UI.yes_no, TITLE,
                              f"This computer is already paired with {len(existing)} Apple TV(s) from an earlier "
                              "test.\n\nYes = use that pairing\nNo = pair a different Apple TV")
        if use:
            if len(existing) == 1:
                return existing[0]
            i = await in_thread(UI.choose, TITLE, "Which paired Apple TV should be tested?", existing)
            if i is None:
                raise Stop("No Apple TV was chosen.")
            return existing[i]
    return await pair_new(set(existing))


async def pair_new(before: set[str]) -> str:
    from pymobiledevice3.bonjour import browse_remotepairing_manual_pairing
    from pymobiledevice3.cli.remote import _group_manual_pairing_devices
    from pymobiledevice3.exceptions import RemotePairingCompletedError
    from pymobiledevice3.pair_records import iter_remote_paired_identifiers
    from pymobiledevice3.remote.tunnel_service import RemotePairingManualPairingService

    heading(f"Step 1 of {N} - Pair with the Apple TV")
    await in_thread(UI.info, "Pair with the Apple TV",
                    "On the Apple TV you want to test, open:\n\n"
                    "Settings  >  Remotes and Devices  >  Remote App and Devices\n\n"
                    "Stay on that screen, then click OK here.")
    how = await in_thread(UI.choose, "How should the Apple TV be found?",
                          "If this computer is on a different VLAN from the Apple TVs, choose the second option "
                          "and type the Apple TV's IP address or its VLAN's range.",
                          ["Search automatically (this computer is on the same VLAN as the Apple TV)",
                           "Type an IP address or VLAN range (e.g. 10.48.52.162 or 10.48.52.0/24)"])
    if how is None:
        raise Stop("No search method was chosen.")
    devices = []
    if how == 0:
        for attempt in range(4):
            say("Looking for Apple TVs on the network..." if attempt == 0 else "  still looking...")
            devices = _group_manual_pairing_devices(await browse_remotepairing_manual_pairing(timeout=5), None, None)
            if devices:
                break
        if not devices:
            say("No Apple TV answered automatically. That is normal when it is on another VLAN.")
    if not devices:
        return await pair_by_address(before)
    if len(devices) == 1:
        device = devices[0]
    else:
        i = await in_thread(UI.choose, "Choose the Apple TV", "Several Apple TVs are in pairing mode. Which one?",
                            [f"{d.device_name}   ({', '.join(d.addresses[:1])})" for d in devices])
        if i is None:
            raise Stop("No Apple TV was chosen.")
        device = devices[i]
    say(f"Pairing with {device.device_name}. A PIN appears on the TV - type it in the box that opens.")

    # pymobiledevice3 asks for the PIN with input(); answer it from a dialog instead (there is no console).
    builtins.input = lambda prompt="": UI.ask_pin()  # type: ignore[assignment]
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
        raise Stop(f"Could not reach {device.device_name} at any of its addresses.")

    after = set(iter_remote_paired_identifiers())
    new = sorted(after - before) or ([device.identifier] if device.identifier in after else [])
    if not new:
        raise Stop("Pairing did not complete. Start the test again and type the PIN shown on the TV.")
    note(f"Paired with: {device.device_name}")
    return new[0]


# ================================================================== reaching an Apple TV by IP address
#
# Automatic search uses Bonjour (multicast), which does not cross VLANs unless the network's mDNS gateway
# forwards the "_remotepairing" services. Typing an address skips Bonjour: an AirPlay check (TCP 7000) finds the
# Apple TVs in a range and reads their names, then a port search over 49152-65535 finds the ports that speak
# Apple's RemotePairing protocol (the ports change, so they are searched for, then remembered).

AIRPLAY_PORT = 7000
DYNAMIC_PORTS = range(49152, 65536)
MAX_RANGE_HOSTS = 1024


def address_book_path() -> Path:
    from pymobiledevice3.common import get_home_folder
    return Path(get_home_folder()) / "atv_screen_test_addresses.json"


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


def parse_targets(text: str) -> list[str]:
    """'10.48.52.162', '10.48.52.0/24', '10.48.52.10-60', '10.48.52.10-10.48.52.60', or several, comma-separated."""
    import ipaddress
    hosts: list[str] = []
    for part in text.replace(";", ",").replace(" ", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if "/" in part:
            net = ipaddress.ip_network(part, strict=False)
            if net.num_addresses > MAX_RANGE_HOSTS + 2:
                raise ValueError(f"{part} is too big - use a range of at most {MAX_RANGE_HOSTS} addresses (/22).")
            hosts += [str(h) for h in (net.hosts() if net.num_addresses > 2 else net)]
        elif "-" in part:
            a, b = (s.strip() for s in part.split("-", 1))
            start = ipaddress.ip_address(a)
            end = ipaddress.ip_address(b) if "." in b or ":" in b else ipaddress.ip_address(
                a.rsplit(".", 1)[0] + "." + b)
            if int(end) < int(start) or int(end) - int(start) >= MAX_RANGE_HOSTS:
                raise ValueError(f"{part} is not a usable range (at most {MAX_RANGE_HOSTS} addresses).")
            hosts += [str(ipaddress.ip_address(i)) for i in range(int(start), int(end) + 1)]
        else:
            hosts.append(str(ipaddress.ip_address(part)))
    seen: set[str] = set()
    return [h for h in hosts if not (h in seen or seen.add(h))]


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


async def airplay_name(host: str, timeout: float = 3.0) -> str:
    """The Apple TV's name from its AirPlay /info page ('' if it does not say)."""
    import plistlib
    try:
        r, w = await asyncio.wait_for(asyncio.open_connection(host, AIRPLAY_PORT), timeout=timeout)
    except (OSError, asyncio.TimeoutError):
        return ""
    try:
        w.write(f"GET /info HTTP/1.1\r\nHost: {host}:{AIRPLAY_PORT}\r\nUser-Agent: AirPlay/690.7.1\r\n"
                "Connection: close\r\n\r\n".encode())
        await w.drain()
        head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), timeout=timeout)
        length = 0
        for line in head.decode("latin-1").split("\r\n"):
            if line.lower().startswith("content-length:"):
                length = int(line.split(":", 1)[1])
        body = await asyncio.wait_for(r.readexactly(length) if length else r.read(65536), timeout=timeout)
        info = plistlib.loads(body)
        return str(info.get("name") or info.get("model") or "")
    except Exception as exc:  # noqa: BLE001
        logging.debug("AirPlay /info from %s failed: %r", host, exc)
        return ""
    finally:
        w.close()


async def find_apple_tvs(hosts: list[str]) -> list[tuple[str, str]]:
    """(address, name) of every host in the list that answers on AirPlay."""
    sem = asyncio.Semaphore(128)

    async def check(h: str) -> Optional[tuple[str, str]]:
        async with sem:
            if not await tcp_open(h, AIRPLAY_PORT, 1.5):
                return None
            return h, await airplay_name(h)
    found = [x for x in await asyncio.gather(*(check(h) for h in hosts)) if x]
    return sorted(found, key=lambda x: tuple(int(p) for p in x[0].split(".")) if "." in x[0] else (0,))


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


async def ask_for_host(prompt_extra: str = "") -> tuple[str, str]:
    """Ask for an address or range; returns (address, name) of the chosen Apple TV."""
    last = load_addresses()
    initial = next((v.get("host", "") for v in last.values()), "")
    initial = initial.rsplit(".", 1)[0] + ".0/24" if initial.count(".") == 3 else ""
    while True:
        text = await in_thread(UI.ask_text, "Apple TV address",
                               (prompt_extra + "\n\n" if prompt_extra else "") +
                               "Type the Apple TV's IP address, or its VLAN range to search:\n\n"
                               "   10.48.52.162          one Apple TV\n"
                               "   10.48.52.0/24         the whole VLAN\n"
                               "   10.48.52.100-180      part of it", initial)
        if not text:
            raise Stop("No address was typed.")
        try:
            hosts = parse_targets(text)
        except ValueError as exc:
            await in_thread(UI.info, TITLE, f"That address was not understood:\n\n{exc}")
            continue
        if not hosts:
            continue
        if len(hosts) == 1:
            name = await airplay_name(hosts[0])
            return hosts[0], name
        say(f"Checking {len(hosts)} addresses for Apple TVs (AirPlay)...")
        found = await find_apple_tvs(hosts)
        note(f"Range {text}: {len(found)} Apple TV(s) answered on AirPlay")
        if not found:
            await in_thread(UI.info, TITLE,
                            f"No Apple TV answered in {text}.\n\nCheck the range, and that this computer can reach "
                            "that VLAN (routing and firewall rules between the VLANs).")
            continue
        i = await in_thread(UI.choose, "Choose the Apple TV",
                            f"{len(found)} Apple TV(s) found. Pick the one showing 'Remote App and Devices':",
                            [f"{n or '(name not shared)'}   ({h})" for h, n in found])
        if i is None:
            raise Stop("No Apple TV was chosen.")
        return found[i]


async def pair_by_address(before: set[str]) -> str:
    from pymobiledevice3.exceptions import RemotePairingCompletedError
    from pymobiledevice3.pair_records import iter_remote_paired_identifiers

    host, name = await ask_for_host()
    label = f"{name} ({host})" if name else host
    if not await tcp_open(host, AIRPLAY_PORT, 3) and not await tcp_open(host, 49152, 3):
        note(f"{host} did not answer on AirPlay (7000) - continuing with the port search anyway")
    ports = await remotepairing_ports(host)
    if not ports:
        raise Stop(f"{label} has no pairing port open.\n\nCheck that the Apple TV is still on 'Remote App and "
                   "Devices', then start the test again. If it still fails, the network between this computer and "
                   "the Apple TV is blocking TCP ports 49152-65535.")
    say(f"Pairing with {label}. A PIN appears on the TV - type it in the box that opens.")
    builtins.input = lambda prompt="": UI.ask_pin()  # type: ignore[assignment]
    cls = _manual_pairing_service_class()
    identifier = ""
    import uuid
    own_id = f"atv-{uuid.uuid4().hex[:16]}"   # tvOS sends no identifier on the pairing screen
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
            break
        except Exception as exc:  # noqa: BLE001
            logging.warning("pairing on %s:%s failed: %r", host, port, exc)
            say(f"  port {port} did not pair ({type(exc).__name__}) - trying the next one")
    after = set(iter_remote_paired_identifiers())
    new = sorted(after - before) or ([identifier] if identifier in after else [])
    if not new:
        raise Stop("Pairing did not complete. Start the test again and type the PIN shown on the TV.")
    save_address(new[0], host, [49152] + [p for p, _ in ports], name)
    note(f"Paired with: {label}")
    return new[0]


# ================================================================== step 2: connect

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


async def connect(record: str):
    heading(f"Step 2 of {N} - Connect")
    say("Opening a secure connection to the Apple TV (no administrator rights needed)...")
    t0 = time.perf_counter()
    saved = load_addresses().get(record)
    opened = None
    if saved and saved.get("host"):
        host = saved["host"]
        first = [49152] + [p for p in (saved.get("ports") or []) if p != 49152]   # 49152 is the usual one
        opened = await _tunnel_by_address(record, host, first)
        if opened is None:   # the ports change when the Apple TV restarts: search again
            found = [p for p, _ in await remotepairing_ports(host)]
            opened = await _tunnel_by_address(record, host, [p for p in found if p not in (saved.get("ports") or [])]
                                              or found)
            if opened is not None:
                save_address(record, host, found, saved.get("name", ""))
    if opened is None and not saved:
        try:
            opened = await _open_tunnel(record, None)    # Bonjour (same VLAN)
        except Exception as exc:  # noqa: BLE001
            logging.info("Bonjour connect failed: %r", exc)
            say("The Apple TV did not answer automatically (normal on another VLAN).")
            host, name = await ask_for_host("The Apple TV did not answer automatically.")
            found = [p for p, _ in await remotepairing_ports(host)]
            opened = await _tunnel_by_address(record, host, sorted(found, key=lambda p: p != 49152))
            if opened is not None:
                save_address(record, host, found, name)
    if opened is None:
        raise Stop("Could not connect to the paired Apple TV. Check it is switched on and that this computer can "
                   "reach it (TCP ports 49152-65535), then start the test again.")
    tunnel, rsd = opened
    props = (rsd.peer_info or {}).get("Properties", {})
    note(f"Connected in {time.perf_counter() - t0:.1f} s")
    note(f"Device: {props.get('DeviceName') or props.get('ProductType', '?')}   model {props.get('ProductType', '?')}"
         f"   tvOS {rsd.product_version}   build {props.get('BuildVersion', '?')}")
    return tunnel, rsd


def services(rsd) -> set[str]:
    return set(((rsd.peer_info or {}).get("Services") or {}).keys())


DDI_SERVICES = {"com.apple.coredevice.screencaptureservice", "com.apple.coredevice.displayservice"}
TVOS_DDI_FOLDER = "tvOS_DDI"


def _is_apple_tv(rsd) -> bool:
    return str(getattr(rsd, "product_type", "") or "").startswith("AppleTV")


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


def find_tvos_ddi() -> Optional[Path]:
    """Apple's tvOS developer image, from Xcode on a Mac or a copied 'tvOS_DDI' folder near the test."""
    places = [Path(os.environ["ATV_TVOS_DDI"])] if os.environ.get("ATV_TVOS_DDI") else []
    places += [Path("/Library/Developer/DeveloperDiskImages/tvOS_DDI"),
               Path(sys.executable).resolve().parent / TVOS_DDI_FOLDER, OUT_DIR / TVOS_DDI_FOLDER, OUT_DIR,
               Path.home() / "Downloads" / TVOS_DDI_FOLDER, Path.home() / "Desktop" / TVOS_DDI_FOLDER]
    xcode = Path("/Library/Developer/DeveloperDiskImages")
    if xcode.is_dir():
        places += [d for d in xcode.iterdir() if "tv" in d.name.lower()]
    found = []
    for place in places:
        r = _restore_dir(place)
        if r and r not in found:
            found.append(r)
    if not found:
        return None
    return max(found, key=_ddi_build_key)   # the newest image wins (an old Xcode's image lacks screen capture)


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


async def ensure_developer_image(rsd) -> None:
    """Screen capture and video need Apple's developer image on the Apple TV (it stays until the TV restarts)."""
    if DDI_SERVICES & services(rsd):
        note("Developer image: already on the Apple TV")
        return
    errors = []
    if _is_apple_tv(rsd):
        # The image pymobiledevice3 downloads is the iPhone/iPad one: Apple TVs need the tvOS image from Xcode.
        restore = find_tvos_ddi()
        if restore is None:
            pick = await in_thread(
                UI.yes_no, "Apple's tvOS developer image",
                "Screenshots and video need Apple's tvOS developer image on the Apple TV. It comes with Xcode on a "
                "Mac (folder /Library/Developer/DeveloperDiskImages/tvOS_DDI).\n\n"
                "Yes = choose the copied tvOS_DDI folder now\nNo = carry on without it")
            if pick:
                chosen = await in_thread(UI.ask_folder, "Choose the tvOS_DDI folder")
                restore = _restore_dir(Path(chosen)) if chosen else None
                if chosen and restore is None:
                    note(f"Developer image: {chosen} does not contain a BuildManifest.plist")
        if restore is not None:
            say(f"Installing Apple's tvOS developer image from {restore} (about a minute)...")
            try:
                try:
                    await mount_from_folder(rsd, restore)
                except Exception as exc:  # noqa: BLE001
                    if "AlreadyMounted" not in type(exc).__name__ and "already" not in str(exc).lower():
                        raise
                    say("An older developer image is on the Apple TV - replacing it...")
                    from pymobiledevice3.services.mobile_image_mounter import remove_personalized_ddi
                    await remove_personalized_ddi(rsd)
                    await mount_from_folder(rsd, restore)
                note(f"Developer image: installed from {restore}")
            except Exception as exc:  # noqa: BLE001
                logging.error("tvOS image install failed\n%s", traceback.format_exc())
                errors.append(f"tvOS image from {restore}: {type(exc).__name__}: {exc}")
        else:
            errors.append("no tvOS developer image (the downloaded iPhone/iPad image does not fit Apple TVs)")
    else:
        say("Preparing the device (downloads Apple's developer image once, about a minute)...")
        try:
            from pymobiledevice3.services.mobile_image_mounter import auto_mount
            await auto_mount(rsd)
            note("Developer image: mounted (downloaded image)")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"downloaded image: {type(exc).__name__}: {exc}")
    for e in errors:
        note(f"Developer image: could not be installed ({e})")
    try:
        await refresh_services(rsd)
    except Exception as exc:  # noqa: BLE001
        logging.warning("could not refresh the service list: %r", exc)
    note("Developer image services: " + ("available" if DDI_SERVICES & services(rsd) else "NOT available"))


# ================================================================== step 3: screenshots

async def screenshot_test(rsd) -> None:
    from pymobiledevice3.remote.core_device.screen_capture_service import ScreenCaptureService

    heading(f"Step 3 of {N} - Screenshot speed ({SCREENSHOT_SECONDS} seconds)")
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
                say(f"  screenshot {len(times):3d}: {dt * 1000:6.0f} ms   {len(img) / 1e6:5.2f} MB")
    except Exception as exc:  # noqa: BLE001
        note(f"Screenshots FAILED: {type(exc).__name__}: {exc}")
        logging.exception("screenshot test failed")
        if not times:
            return
    if first:
        (OUT_DIR / "screenshot_first.png").write_bytes(first)
        (OUT_DIR / "screenshot_last.png").write_bytes(last)
    total = sum(times)
    note(f"Screenshots: {len(times)} in {total:.1f} s  =  {len(times) / total:.2f} per second")
    note(f"Time per screenshot: average {statistics.mean(times) * 1000:.0f} ms, "
         f"fastest {min(times) * 1000:.0f} ms, slowest {max(times) * 1000:.0f} ms")
    note(f"Image: {res[0]} x {res[1]}" if res else "Image: size unknown")
    note(f"Size per screenshot: average {statistics.mean(sizes) / 1e6:.2f} MB  "
         f"(= {statistics.mean(sizes) * len(times) / total * 8 / 1e6:.0f} Mbit/s while running)")


# ================================================================== step 4: live video

async def video_test(rsd) -> None:
    from packaging.version import Version

    heading(f"Step 4 of {N} - Live video ({VIDEO_SECONDS} seconds)")
    if Version(rsd.product_version) < Version("27.0"):
        note(f"Live video: NOT AVAILABLE - needs tvOS 27 or later (this Apple TV runs {rsd.product_version}).")
        return
    if "com.apple.coredevice.displayservice" not in services(rsd):
        note("Live video: NOT AVAILABLE - the Apple TV does not offer the display service.")
        return

    from pymobiledevice3.remote.core_device.screen_stream import ScreenStreamServer

    # The stream server installs Ctrl+C handlers, which only the main thread may do; the test runs on a worker
    # thread (the window owns the main thread), so tell it signals are not available here.
    loop = asyncio.get_running_loop()

    def _no_signals(*_a: Any, **_k: Any) -> None:
        raise NotImplementedError
    loop.add_signal_handler = _no_signals  # type: ignore[method-assign]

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

    webbrowser.open(f"http://127.0.0.1:{port}/")
    say("The live picture is opening in your browser.")
    say("NOW: use the Apple TV remote to move around the menus, so there is motion to measure.")
    UI.status("Live video - move around the Apple TV menus with the remote")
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
    write_report()
    await in_thread(UI.info, "Live picture",
                    "The measurement is done. The live picture keeps running in your browser so you can judge it "
                    "by eye.\n\nClick OK to stop it.")
    task.cancel()
    try:
        await task
    except BaseException:  # noqa: BLE001
        pass


# ================================================================== step 5 (Mac only): QuickTime-style source

def _allow_screen_capture_devices() -> str:
    """Ask CoreMediaIO to publish screen-capture devices (the switch QuickTime flips for iPhones/Apple TVs)."""
    import ctypes
    import ctypes.util

    path = ctypes.util.find_library("CoreMediaIO") or "/System/Library/Frameworks/CoreMediaIO.framework/CoreMediaIO"
    cmio = ctypes.CDLL(path)

    class Address(ctypes.Structure):
        _fields_ = [("selector", ctypes.c_uint32), ("scope", ctypes.c_uint32), ("element", ctypes.c_uint32)]

    def fourcc(code: str) -> int:
        return int.from_bytes(code.encode("ascii"), "big")

    addr = Address(fourcc("yes "), fourcc("glob"), 0)   # kCMIOHardwarePropertyAllowScreenCaptureDevices
    allow = ctypes.c_uint32(1)
    cmio.CMIOObjectSetPropertyData.argtypes = [ctypes.c_uint32, ctypes.POINTER(Address), ctypes.c_uint32,
                                               ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p]
    rc = cmio.CMIOObjectSetPropertyData(1, ctypes.byref(addr), 0, None, ctypes.sizeof(allow), ctypes.byref(allow))
    return "on" if rc == 0 else f"error {rc}"


def _capture_devices() -> list[str]:
    """List video sources through the Objective-C runtime directly (no CoreMedia bindings needed)."""
    import ctypes

    import objc  # pyobjc-core

    ctypes.CDLL("/System/Library/Frameworks/AVFoundation.framework/AVFoundation")
    device_class = objc.lookUpClass("AVCaptureDevice")
    names = []
    for media in ("vide", "muxx"):            # AVMediaTypeVideo, AVMediaTypeMuxed
        try:
            for d in device_class.devicesWithMediaType_(media) or []:
                n = f"{d.localizedName()}  [{d.modelID() or '?'}]"
                if n not in names:
                    names.append(n)
        except Exception as exc:  # noqa: BLE001
            logging.warning("listing %s devices failed: %r", media, exc)
    return names


async def mac_capture_check() -> None:
    heading("Step 5 of 5 - Mac: can our own code see the Apple TV like QuickTime does?")
    if sys.platform != "darwin":
        return
    say("This checks whether the Apple TV appears as a video source to apps other than QuickTime.")
    say("Tip: if QuickTime Player has shown this Apple TV before (with the AirPlay code), it is more likely to appear.")
    try:
        note(f"Screen-capture devices switch: {_allow_screen_capture_devices()}")
    except Exception as exc:  # noqa: BLE001
        note(f"Screen-capture devices switch: could not be set ({type(exc).__name__}: {exc})")
    found: list[str] = []
    for i in range(10):                       # devices can take a few seconds to appear
        await asyncio.sleep(1.5)
        try:
            found = await in_thread(_capture_devices)
        except Exception as exc:  # noqa: BLE001
            note(f"Video sources could not be listed ({type(exc).__name__}: {exc})")
            return
        if any("apple tv" in n.lower() or "appletv" in n.lower() for n in found):
            break
        if i == 0:
            say("Looking for video sources...")
    note("Video sources seen by this app: " + (", ".join(found) if found else "none"))
    if any("apple tv" in n.lower() or "appletv" in n.lower() for n in found):
        note("RESULT: the Apple TV IS visible to our own code - a Mac capture box is possible.")
    else:
        note("RESULT: the Apple TV did not appear to our own code (QuickTime may still show it).")


# ================================================================== orchestration

async def run_steps() -> None:
    record = await choose_or_pair()
    tunnel, rsd = await connect(record)
    try:
        await ensure_developer_image(rsd)
        await screenshot_test(rsd)
        await video_test(rsd)
        if sys.platform == "darwin":
            await mac_capture_check()
    finally:
        try:
            await asyncio.wait_for(tunnel.aclose(), timeout=5)
        except BaseException:  # noqa: BLE001
            pass


def worker() -> None:
    ok = False
    try:
        asyncio.run(run_steps())
        ok = True
    except Stop as exc:
        note(f"STOPPED: {exc}")
        UI.info(TITLE, str(exc))
    except Exception as exc:  # noqa: BLE001
        note(f"ERROR: {type(exc).__name__}: {exc}")
        logging.error("unhandled error\n%s", traceback.format_exc())
    write_report()
    heading("Done" if ok else "Stopped")
    say(f"Results are saved in: {OUT_DIR}")
    say("Please send results.txt (and debug.log if anything failed) back in the chat.")
    UI.status("Done - click 'Open results folder'" if ok else "Stopped - see the messages above")
    UI.finished(ok)


def selftest(result_file: Optional[str]) -> int:
    """Used by the build: everything the test needs is inside the EXE. Writes to a file (no console)."""
    lines = []
    try:
        import importlib.resources

        import packaging.version  # noqa: F401
        import pmd_pytcp  # noqa: F401  (the no-admin userspace network stack)
        import pymobiledevice3.cli.remote  # noqa: F401
        import pymobiledevice3.remote.core_device.screen_capture_service  # noqa: F401
        import pymobiledevice3.remote.core_device.screen_stream  # noqa: F401
        import pymobiledevice3.remote.userspace_tunnel  # noqa: F401
        import pymobiledevice3.services.mobile_image_mounter  # noqa: F401
        import tkinter  # noqa: F401
        if sys.platform == "darwin":
            import objc  # noqa: F401  (Step 5: video sources)
            lines.append(f"mac video sources listable: {len(_capture_devices())}")
        from pymobiledevice3.bonjour import browse_remotepairing_manual_pairing
        from pymobiledevice3.pair_records import iter_remote_paired_identifiers

        res = [f.name for f in importlib.resources.files("pymobiledevice3.resources").iterdir()]
        assert "serve_web" in res, f"the live viewer files are missing from pymobiledevice3 resources: {res}"
        lines.append(f"viewer resources: {len(res)}")
        assert parse_targets("10.48.52.162") == ["10.48.52.162"]
        assert len(parse_targets("10.48.52.0/24")) == 254
        assert parse_targets("10.48.52.10-12") == ["10.48.52.10", "10.48.52.11", "10.48.52.12"]
        assert _manual_pairing_service_class().__name__ == "AddressPairing"
        address_book_path()
        lines.append("address entry ok")
        import pymobiledevice3.services.cryptexd  # noqa: F401
        from pymobiledevice3.remote.remote_service_discovery import RemoteServiceDiscoveryService  # noqa: F401
        from pymobiledevice3.services.mobile_image_mounter import PersonalizedImageMounter  # noqa: F401
        assert _restore_dir(Path(sys.executable).parent / "no-such-folder") is None
        lines.append("tvOS image loader ok")
        list(iter_remote_paired_identifiers())
        try:   # exercises the Bonjour stack; a host without IPv6 networking is not a packaging fault
            found = asyncio.run(browse_remotepairing_manual_pairing(timeout=1))
            lines.append(f"bonjour browse ok: {len(found)} pairing-mode devices")
        except OSError as exc:
            lines.append(f"bonjour browse skipped (network): {exc}")
        lines.append("selftest ok")
        code = 0
    except Exception:  # noqa: BLE001
        lines.append("selftest FAILED\n" + traceback.format_exc())
        code = 1
    text = "\n".join(lines)
    if result_file:
        Path(result_file).write_text(text, encoding="utf-8")
    elif sys.stdout:
        print(text)
    return code


def main() -> int:
    global OUT_DIR, UI
    if "--selftest" in sys.argv:
        i = sys.argv.index("--selftest")
        return selftest(sys.argv[i + 1] if len(sys.argv) > i + 1 else None)

    for name in ("stdout", "stderr"):      # a windowed EXE has no console streams
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115
    OUT_DIR = out_dir()
    logging.basicConfig(filename=OUT_DIR / "debug.log", level=logging.DEBUG,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", force=True)
    REPORT.extend([f"{TITLE} {TOOL_VERSION}", f"Run: {datetime.now():%Y-%m-%d %H:%M}", f"PC: {platform.platform()}"])

    ui = TkUi()
    UI = ui
    ui.log("This test pairs with one Apple TV and measures:", bold=True)
    ui.log("  - how fast screenshots of its screen can be taken")
    ui.log("  - whether live video of its screen works (tvOS 27 or later), and how smooth it is")
    ui.log("")
    ui.log("Before you start:")
    ui.log("  - this computer must be able to reach the Apple TV (wired is best)")
    ui.log("  - on a different VLAN? You can type the Apple TV's IP address or VLAN range (e.g. 10.48.52.0/24)")
    ui.log("  - have the Apple TV remote to hand")
    ui.log("  - films and protected video show as black - that is expected")
    ui.log("")
    ui.log("Click 'Start test' when ready.")
    ui._on_start = lambda: threading.Thread(target=worker, name="test", daemon=True).start()
    ui.root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
