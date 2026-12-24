"""Desktop program entry point (0.15.0): StreamingDeviceFleetController.exe.

The controller opens in its OWN application window (Microsoft Edge WebView2, built into Windows 10/11) - no console
window, no browser tab. The engine that talks to the Apple TVs and Google TVs runs inside the same process on
127.0.0.1 only, and stops when the window is closed. Closing the window quits the program.

    StreamingDeviceFleetController.exe            normal start
    StreamingDeviceFleetController.exe --demo     simulated devices, separate temporary data
    --headless-check                              start the engine, verify /api/health, exit (used by the build)

`python -m app.launcher` (browser mode) is still available for development.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import sys
import threading
import time
import urllib.request

PRODUCT = "Streaming Device Fleet Controller"


def _fix_streams() -> None:
    # A windowed (no-console) EXE has no stdout/stderr; libraries that print must not crash.
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115


def message(text: str, title: str = PRODUCT, error: bool = True) -> None:
    """Show a message box (there is no console to print to): Windows MessageBox or a macOS alert."""
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, text, title, 0x10 if error else 0x40)
    elif sys.platform == "darwin":            # 0.16.0: native Mac alert
        import subprocess

        def q(v: str) -> str:
            return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'
        icon = "stop" if error else "note"
        script = f"display dialog {q(text)} with title {q(title)} buttons {{\"OK\"}} default button 1 with icon {icon}"
        try:
            subprocess.run(["/usr/bin/osascript", "-e", script], timeout=600, check=False)
        except Exception:  # noqa: BLE001
            print(f"{title}: {text}", file=sys.stderr)
    else:
        print(f"{title}: {text}", file=sys.stderr)


def _health(port: int) -> dict | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1.5) as r:
            return json.loads(r.read().decode())
    except Exception:  # noqa: BLE001
        return None


def _ask_to_quit(port: int) -> None:
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/app/quit", data=b"{}", method="POST",
                                     headers={"X-ATVFC-Request": "1", "Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=3).read()
    except Exception:  # noqa: BLE001 - an old copy without this endpoint: fall back to another port
        pass


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if sys.platform != "win32":
            # Same rule as the engine's own socket: a port the previous copy just released (TIME_WAIT, e.g. right
            # after an update restart) counts as free, so the app keeps its usual address.
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _any_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _serve(server) -> None:
    from app.launcher import _run_selector

    if sys.platform == "win32":
        _run_selector(server.serve())      # pyatv / zeroconf need the Selector loop on Windows
    else:
        asyncio.run(server.serve())


def main(argv: list[str] | None = None) -> int:
    from app.services.winproc import hide_child_windows
    hide_child_windows()          # Windows: no console window from anything this app starts
    parser = argparse.ArgumentParser(description=PRODUCT)
    parser.add_argument("--demo", action="store_true", help="simulated devices in a separate temporary data folder")
    parser.add_argument("--headless-check", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--no-browser", action="store_true", help=argparse.SUPPRESS)   # accepted for old shortcuts
    parser.add_argument("--minimized", action="store_true", help="start with the window minimised (start with the computer)")
    args, _unknown = parser.parse_known_args(argv)
    if args.demo:
        os.environ["ATVFC_DEMO"] = "1"     # must be set before app.config is imported
    _fix_streams()

    try:
        import uvicorn

        import app.main  # noqa: F401  (imports every service: a missing package is reported here, by name)
    except ImportError as exc:
        message(f"A required component is missing: {exc.name}\n\nReinstall the program. If this keeps happening, "
                "report this message.")
        return 1

    from app import config
    from app.database.db import Database
    from app.logging_setup import setup_logging

    setup_logging("fleet-controller")
    import logging

    log = logging.getLogger("atvfc.desktop")
    try:
        db = Database()
        db.init()
    except Exception as exc:  # noqa: BLE001
        log.exception("database could not be opened")
        message(f"The fleet database could not be opened:\n{exc}\n\nCheck that this folder is writable:\n"
                f"{config.DB_FILE.parent}")
        return 1

    # Engine port: the usual one if it is free (keeps saved views), any free one otherwise. Local only.
    port = config.PORT
    if not _port_free(port):
        running = _health(port)
        if running and not args.headless_check:
            if running.get("version") and running.get("version") != config.PROJECT_VERSION:
                # 0.17.1: an OLDER (or different) copy is still running, e.g. left behind by an interrupted update.
                # Ask it to close and take over, instead of quietly giving up.
                log.info("version %s is still running - asking it to close", running.get("version"))
                _ask_to_quit(port)
                for _ in range(40):
                    if _port_free(port):
                        break
                    time.sleep(0.25)
            else:
                message(f"{PRODUCT} is already open. Look for its window (it may be behind other windows), or "
                        "quit it and open it again.", error=False)
                return 0
        if not _port_free(port):
            port = _any_free_port()

    from app.main import create_app

    server = uvicorn.Server(uvicorn.Config(create_app(), host="127.0.0.1", port=port,
                                           log_config=None, access_log=False))
    errors: list[BaseException] = []

    def run_engine() -> None:
        try:
            _serve(server)
        except BaseException as exc:  # noqa: BLE001
            log.exception("engine stopped")
            errors.append(exc)

    engine = threading.Thread(target=run_engine, name="engine", daemon=True)
    engine.start()
    deadline = time.time() + 60
    while not server.started and engine.is_alive() and time.time() < deadline:
        time.sleep(0.1)
    if not server.started:
        detail = f"{type(errors[0]).__name__}: {errors[0]}" if errors else "it did not start in time"
        message(f"{PRODUCT} could not start ({detail}).\n\nThe log is in:\n{config.LOG_DIR}")
        return 1
    url = f"http://127.0.0.1:{port}/"
    log.info("engine running on %s", url)

    if args.headless_check:
        h = _health(port)
        print(json.dumps(h))
        if sys.platform == "darwin":       # the Mac window code (WebKit via PyObjC) must be inside the app
            try:
                import webview.platforms.cocoa  # noqa: F401
                print("window component: ok")
            except Exception as exc:  # noqa: BLE001
                print(f"window component missing: {exc!r}")
                server.should_exit = True
                engine.join(15)
                return 2
        if os.environ.get("ATVFC_REQUIRE_BRIDGE"):   # the build checks the Apple TV Screen Bridge is found
            from app.services import atv_bridge
            ok, why = atv_bridge.available()
            print(f"screen bridge: {'ok ' + ' '.join(atv_bridge.helper_command() or []) if ok else why}")
            if not ok:
                server.should_exit = True
                engine.join(15)
                return 3
        server.should_exit = True
        engine.join(15)
        return 0 if h and h.get("ok") else 1

    try:
        import webview
    except ImportError:
        message("The window component is missing. Reinstall the program.")
        server.should_exit = True
        return 1
    try:
        webview.settings["ALLOW_DOWNLOADS"] = True       # backups, CSV exports, support bundles
        webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
    except Exception:  # noqa: BLE001 - older pywebview
        pass

    title = PRODUCT + (" - DEMO (simulated devices)" if config.DEMO_MODE else "")
    try:                                                   # 0.31.0: keep "start with the computer" pointing here
        from app.services import autostart
        autostart.refresh()
    except Exception:  # noqa: BLE001
        pass
    webview.create_window(title, url, width=1440, height=900, min_size=(1100, 700),
                          background_color="#0A111B", text_select=True, minimized=bool(getattr(args, "minimized", False)))
    storage = config.DATA_DIR / "window"
    storage.mkdir(parents=True, exist_ok=True)
    try:
        webview.start(private_mode=False, storage_path=str(storage))   # keeps saved views between runs
    except Exception as exc:  # noqa: BLE001
        log.exception("window could not open")
        hint = ("Microsoft Edge WebView2 Runtime is required; it is part of Windows 10 and 11 and can be installed "
                "from microsoft.com/edge/webview2." if sys.platform == "win32" else "Reinstall the program.")
        message(f"The program window could not open ({exc}).\n\n{hint}")
        server.should_exit = True
        return 1

    # Window closed: stop the engine and quit.
    log.info("window closed - stopping")
    server.should_exit = True
    engine.join(10)
    return 0


if __name__ == "__main__":
    sys.exit(main())
