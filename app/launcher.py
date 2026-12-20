"""Start Streaming Device Fleet Controller: server -> wait until ready -> open browser.

Run via "START APPLE TV FLEET CONTROLLER.bat". Prints useful errors instead of
tracebacks, and keeps the server running until the window is closed / Ctrl+C.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser

MIN_PYTHON = (3, 10)


PRODUCT = "STREAMING DEVICE FLEET CONTROLLER"   # = config.PRODUCT_NAME; the app covers Apple TV, Google TV and later platforms


def fail(message: str, hint: str = "") -> int:
    print()
    print("=" * 66)
    print(f" {PRODUCT} could not start")
    print("=" * 66)
    print(f" {message}")
    if hint:
        print(f"\n {hint}")
    print("\n Details are in the logs folder (fleet-controller.log).")
    return 1


def health(host: str, port: int, timeout: float = 1.5) -> dict | None:
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/api/health", timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
            from app import config

            return data if data.get("app") in (config.PRODUCT_SLUG, *config.LEGACY_SLUGS) else None
    except (urllib.error.URLError, OSError, ValueError):
        return None


def port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def open_when_ready(url: str, host: str, port: int, open_browser: bool, stop: threading.Event) -> None:
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline and not stop.is_set():
        if health(host, port):
            print(f"\n Server ready:  {url}")
            if open_browser:
                print(" Opening your browser...")
                try:
                    webbrowser.open(url)
                except Exception as exc:  # noqa: BLE001
                    print(f" Could not open the browser automatically ({exc}).\n Open {url} yourself.")
            else:
                print(" (Automatic browser start is switched off in Settings.)")
            print("\n Keep this window open while you use the controller.")
            print(" Close this window (or press Ctrl+C) to stop it.\n")
            return
        time.sleep(0.4)
    if not stop.is_set():
        print("\n The server did not become ready within 40 seconds. See logs\\fleet-controller.log.")


def main() -> int:
    from app.services.winproc import hide_child_windows
    hide_child_windows()          # Windows: no console window from anything this app starts
    parser = argparse.ArgumentParser(description="Streaming Device Fleet Controller launcher")
    parser.add_argument("--no-browser", action="store_true", help="do not open the browser")
    parser.add_argument("--demo", action="store_true",
                        help="demo mode: simulated devices in a separate temporary data folder (never real data)")
    args = parser.parse_args()
    if args.demo:
        import os
        os.environ["ATVFC_DEMO"] = "1"   # must be set before app.config is imported

    print("=" * 66)
    print(f" {PRODUCT}")
    print("=" * 66)

    if sys.version_info < MIN_PYTHON:
        return fail(f"Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+ is required "
                    f"(this is {sys.version.split()[0]}).",
                    "Install a newer Python from python.org and run setup.bat again.")
    try:
        import fastapi  # noqa: F401
        import pyatv  # noqa: F401
        import uvicorn
        import app.main  # noqa: F401  (imports every service: a missing package is reported here, by name)
    except ImportError as exc:
        return fail(f"A required package is missing: {exc.name}",
                    "Run setup.bat once to install the dependencies, then start again. "
                    "If this is an installed copy, reinstall it and report this message.")

    from app import config
    from app.database.db import Database
    from app.logging_setup import setup_logging

    setup_logging("fleet-controller")
    try:
        db = Database()
        db.init()
        settings = db.get_settings()
        auto_open = settings.get("auto_open_browser", "true") == "true"
        if db.migrated_from:
            print(f"\n Your fleet database was upgraded (backup kept: {db.backup_path.name}).")
        if settings.get("site_name"):
            print(f" {settings['site_name']}")
    except Exception as exc:  # noqa: BLE001
        return fail(f"The database could not be opened: {exc}",
                    f"Check that the folder is writable: {config.DB_FILE.parent}")

    host, port = config.HOST, config.PORT
    url = f"http://{'127.0.0.1' if host in ('0.0.0.0', '::') else host}:{port}"

    if host not in ("127.0.0.1", "localhost", "::1"):
        print(f"\n WARNING: bound to {host} - other computers on the network can reach this")
        print(" controller and control the Apple TVs. Use 127.0.0.1 unless you mean it.")

    if not port_free(host, port):
        if health(url.split("//")[1].split(":")[0], port):
            print(f"\n {PRODUCT.title()} is already running at {url}")
            if auto_open and not args.no_browser:
                webbrowser.open(url)
            return 0
        return fail(f"Port {port} is already in use by another program.",
                    "Close that program, or set ATVFC_PORT to a different number.")

    print(f"\n Starting server on {host}:{port} ...")
    stop = threading.Event()
    threading.Thread(
        target=open_when_ready,
        args=(url, url.split("//")[1].split(":")[0], port, auto_open and not args.no_browser, stop),
        daemon=True,
    ).start()

    async def serve() -> None:
        from app.main import create_app

        server = uvicorn.Server(uvicorn.Config(
            create_app(), host=host, port=port, log_config=None, access_log=False,
        ))
        await server.serve()

    try:
        if sys.platform == "win32":
            # uvicorn defaults to the Proactor loop on Windows; pyatv/zeroconf (UDP mDNS)
            # need the Selector loop - same as the CLI tool.
            _run_selector(serve())
        else:
            asyncio.run(serve())
    except KeyboardInterrupt:
        pass
    except OSError as exc:
        stop.set()
        return fail(f"The server could not start: {exc}")
    except Exception as exc:  # noqa: BLE001
        stop.set()
        import logging

        logging.getLogger("atvfc.main").exception("server crashed")
        return fail(f"The server stopped unexpectedly: {type(exc).__name__}: {exc}")
    finally:
        stop.set()
    print("\n Server stopped.")
    return 0


def _run_selector(coro) -> None:
    """Run `coro` on a SelectorEventLoop (works on every supported Python version)."""
    loop = asyncio.SelectorEventLoop()
    try:
        asyncio.set_event_loop(loop)
        loop.run_until_complete(coro)
    finally:
        try:
            loop.run_until_complete(loop.shutdown_asyncgens())
        finally:
            asyncio.set_event_loop(None)
            loop.close()


def run() -> int:
    """Entry point for the packaged EXE: keep the window open on a start-up error so it can be read."""
    rc = main()
    if rc and getattr(sys, "frozen", False):
        try:
            input("\n Press Enter to close this window.")
        except (EOFError, KeyboardInterrupt):
            pass
    return rc


if __name__ == "__main__":
    sys.exit(main())
