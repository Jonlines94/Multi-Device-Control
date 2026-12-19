"""In-app updates from GitHub Releases (0.14.0).

How it works
------------
* The installed app asks GitHub for the LATEST published release of ``config.UPDATE_REPO``
  (drafts and pre-releases are never offered).
* A release is offered only when its tag (``v0.14.1``) is newer than ``config.PROJECT_VERSION`` and it carries
  a Windows installer asset (``...Setup...exe``) plus its ``.sha256`` checksum file.
* "Install update" downloads the installer to the temp folder, VERIFIES the SHA-256 (a missing or wrong checksum
  is refused - nothing is run), starts it silently (``/VERYSILENT /RELAUNCH``) and then stops this app so the
  installer can replace the files. The installer starts the new version when it is done.
* Data and pairings live in ``%LOCALAPPDATA%\\AppleTVFleetController`` (Windows) or
  ``~/Library/Application Support/AppleTVFleetController`` (Mac) and are never touched by an update.
* Mac (0.16.0): the release carries ``...-macos-arm64-<v>.zip`` and ``...-macos-x86_64-<v>.zip`` (+ ``.sha256``);
  the app picks the one for its chip, unpacks it, quits, swaps the .app and opens the new version.

Only a packaged (PyInstaller) build on Windows or macOS can install. A source install can still CHECK, and is told to
update with ``git pull``. Turn update checks off with ``ATVFC_UPDATES=0``.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Optional

import httpx

from app import config

log = logging.getLogger("atvfc.updater")

API = "https://api.github.com/repos/{repo}/releases/latest"
INSTALLER_RE = re.compile(r"setup.*\.exe$", re.IGNORECASE)
CHECK_INTERVAL = 6 * 3600          # background check every 6 hours
FIRST_CHECK_DELAY = 20             # seconds after start-up
MAX_INSTALLER_BYTES = 600 * 1024 * 1024


def parse_version(text: str) -> Optional[tuple[int, ...]]:
    """'v0.14.1' / '0.14.1' -> (0, 14, 1). Anything else (e.g. '0.14.1-beta') -> None (never offered)."""
    m = re.fullmatch(r"v?(\d+(?:\.\d+){0,3})", (text or "").strip())
    if not m:
        return None
    parts = tuple(int(p) for p in m.group(1).split("."))
    return parts + (0,) * (3 - len(parts)) if len(parts) < 3 else parts


def is_newer(candidate: str, current: str) -> bool:
    a, b = parse_version(candidate), parse_version(current)
    return a is not None and b is not None and a > b


def can_install() -> bool:
    return config.FROZEN and sys.platform in ("win32", "darwin")


def mac_arch() -> str:
    """The Mac build that matches this Mac's chip: 'arm64' (Apple Silicon) or 'x86_64' (Intel)."""
    import platform
    return "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x86_64"


def asset_pattern(plat: Optional[str] = None) -> "re.Pattern[str]":
    """Which release file is the update for this computer (0.16.0: Windows installer or Mac zip)."""
    plat = plat or sys.platform
    if plat == "darwin":
        return re.compile(rf"macos-{mac_arch()}.*\.zip$", re.IGNORECASE)
    return INSTALLER_RE


class Updater:
    def __init__(self, repo: Optional[str] = None, current: Optional[str] = None) -> None:
        self.repo = repo or config.UPDATE_REPO
        self.current = current or config.PROJECT_VERSION
        self.enabled = config.UPDATES_ENABLED and bool(self.repo)
        self._lock = asyncio.Lock()
        self.state = "IDLE"            # IDLE | CHECKING | UP_TO_DATE | AVAILABLE | DOWNLOADING | INSTALLING | ERROR
        self.message = ""
        self.latest: Optional[dict] = None
        self.checked_at: Optional[float] = None
        self.progress = 0.0            # 0..1 while downloading
        self._task: Optional[asyncio.Task] = None

    # ------------------------------------------------------------------ status
    def public(self) -> dict:
        lt = self.latest or {}
        return {
            "enabled": self.enabled,
            "repo": self.repo,
            "current": self.current,
            "state": self.state,
            "message": self.message,
            "available": self.state in ("AVAILABLE", "DOWNLOADING", "INSTALLING"),
            "latest": lt.get("version"),
            "notes": lt.get("notes", ""),
            "published": lt.get("published"),
            "release_url": lt.get("html_url"),
            "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.checked_at)) if self.checked_at else None,
            "progress": round(self.progress, 3),
            "can_install": can_install(),
            "install_hint": None if can_install() else
            "This is a source install. Update it with 'git pull' (the installed app updates itself).",
        }

    # ------------------------------------------------------------------ check
    async def check(self) -> dict:
        if not self.enabled:
            self.state, self.message = "IDLE", "Update checks are switched off."
            return self.public()
        if self.state in ("DOWNLOADING", "INSTALLING"):
            return self.public()
        async with self._lock:
            self.state, self.message = "CHECKING", ""
            try:
                async with httpx.AsyncClient(timeout=15, follow_redirects=True,
                                             headers={"Accept": "application/vnd.github+json",
                                                      "User-Agent": f"{config.PRODUCT_SLUG}/{self.current}"}) as c:
                    r = await c.get(API.format(repo=self.repo))
                if r.status_code == 404:
                    self.latest, self.state, self.message = None, "UP_TO_DATE", "No release has been published yet."
                elif r.status_code != 200:
                    raise RuntimeError(f"GitHub answered HTTP {r.status_code}")
                else:
                    self.latest = self._parse_release(r.json())
                    if self.latest and is_newer(self.latest["version"], self.current):
                        self.state = "AVAILABLE"
                        self.message = f"Version {self.latest['version']} is available."
                    else:
                        self.state, self.message = "UP_TO_DATE", "You have the latest version."
            except Exception as exc:  # noqa: BLE001 - offline yachts are normal; never crash on this
                log.info("update check failed: %s", exc)
                self.state, self.message = "ERROR", "Could not reach GitHub to check for updates."
            self.checked_at = time.time()
        return self.public()

    @staticmethod
    def _parse_release(data: dict) -> Optional[dict]:
        if data.get("draft") or data.get("prerelease"):
            return None
        version = (data.get("tag_name") or "").lstrip("vV")
        if parse_version(version) is None:
            return None
        assets = data.get("assets") or []
        pattern = asset_pattern()
        exe = next((a for a in assets if pattern.search(a.get("name", ""))), None)
        sha = next((a for a in assets if exe and a.get("name", "").lower() == exe["name"].lower() + ".sha256"), None)
        if not exe or not sha:
            return None          # incomplete release: never offered
        return {"version": version, "notes": (data.get("body") or "")[:4000], "published": data.get("published_at"),
                "html_url": data.get("html_url"), "exe_name": exe["name"], "exe_url": exe["browser_download_url"],
                "exe_size": exe.get("size") or 0, "sha_url": sha["browser_download_url"]}

    # ------------------------------------------------------------------ install
    async def install(self) -> dict:
        if not can_install():
            raise UpdateError("NOT_PACKAGED", "Only the installed Windows or Mac app can update itself. Use 'git pull' here.")
        if self.state != "AVAILABLE" or not self.latest:
            raise UpdateError("NO_UPDATE", "No update is available. Check for updates first.")
        lt = self.latest
        if lt["exe_size"] > MAX_INSTALLER_BYTES:
            raise UpdateError("TOO_LARGE", "The update file is unexpectedly large and was refused.")
        self.state, self.progress, self.message = "DOWNLOADING", 0.0, f"Downloading {lt['version']}..."
        try:
            path = await self._download(lt)
        except UpdateError as exc:
            self.state, self.message = "AVAILABLE", exc.message
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("update download failed: %s", exc)
            self.state, self.message = "AVAILABLE", "The download failed. Try again."
            raise UpdateError("DOWNLOAD_FAILED", self.message) from exc
        if sys.platform == "darwin":
            try:
                _install_mac(path)          # checks it can replace the app BEFORE we stop
            except UpdateError as exc:
                self.state, self.message = "AVAILABLE", exc.message
                raise
        else:
            log.info("starting installer %s for version %s", path.name, lt["version"])
            _launch_installer(path)
        self.state, self.message = "INSTALLING", "Installing - the app restarts by itself in a moment."
        # Let the HTTP response reach the browser, then stop so the installer can replace our files.
        threading.Timer(1.5, lambda: os._exit(0)).start()
        return self.public()

    async def _download(self, lt: dict) -> Path:
        folder = Path(tempfile.gettempdir()) / "SDFC-update"
        folder.mkdir(parents=True, exist_ok=True)
        safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", lt["exe_name"])
        dest = folder / safe_name
        headers = {"User-Agent": f"{config.PRODUCT_SLUG}/{self.current}"}
        async with httpx.AsyncClient(timeout=60, follow_redirects=True, headers=headers) as c:
            r = await c.get(lt["sha_url"])
            r.raise_for_status()
            m = re.search(r"\b([0-9a-fA-F]{64})\b", r.text)
            if not m:
                raise UpdateError("NO_CHECKSUM", "The update has no valid checksum and was refused.")
            expected = m.group(1).lower()
            h = hashlib.sha256()
            done = 0
            total = lt["exe_size"] or 1
            async with c.stream("GET", lt["exe_url"]) as resp:
                resp.raise_for_status()
                with open(dest, "wb") as f:
                    async for chunk in resp.aiter_bytes(256 * 1024):
                        done += len(chunk)
                        if done > MAX_INSTALLER_BYTES:
                            raise UpdateError("TOO_LARGE", "The update file is unexpectedly large and was refused.")
                        h.update(chunk)
                        f.write(chunk)
                        self.progress = min(done / total, 1.0)
        if h.hexdigest() != expected:
            dest.unlink(missing_ok=True)
            raise UpdateError("CHECKSUM_MISMATCH", "The downloaded update failed its checksum and was deleted.")
        return dest

    # ------------------------------------------------------------------ background
    def start_background(self) -> None:
        if self.enabled and self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def _loop(self) -> None:
        await asyncio.sleep(FIRST_CHECK_DELAY)
        while True:
            try:
                await self.check()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("background update check failed")
            await asyncio.sleep(CHECK_INTERVAL)

    def stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None


class UpdateError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


def _launch_installer(path: Path) -> None:
    """Start the Inno Setup installer detached from this process (it must outlive us)."""
    args = [str(path), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS", "/RELAUNCH"]
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
    subprocess.Popen(args, creationflags=flags, close_fds=True)  # noqa: S603 - verified installer


def _mac_app_bundle() -> Path:
    """The running .app: <X>.app/Contents/MacOS/<exe>."""
    app = Path(sys.executable).resolve().parents[2]
    if app.suffix != ".app":
        raise UpdateError("NOT_PACKAGED", "This copy is not running from a Mac .app, so it cannot update itself.")
    return app


def _install_mac(zip_path: Path) -> None:
    """Unpack the verified zip, then hand over to a small script that waits for this app to quit, swaps the .app
    (keeping the old one until the new one is in place), and opens the new version. Data is never touched."""
    app = _mac_app_bundle()
    if not os.access(app.parent, os.W_OK):
        raise UpdateError("NOT_WRITABLE", f"The app cannot be replaced in {app.parent}. Move it to the Applications "
                                          "folder (or install the update from the download page).")
    staging = zip_path.parent / "unpacked"
    if staging.exists():
        subprocess.run(["/bin/rm", "-rf", str(staging)], check=False)
    staging.mkdir(parents=True)
    r = subprocess.run(["/usr/bin/ditto", "-x", "-k", str(zip_path), str(staging)], capture_output=True, text=True,
                       check=False)
    new_app = next(iter(sorted(staging.glob("*.app"))), None)
    if r.returncode != 0 or new_app is None:
        raise UpdateError("BAD_PACKAGE", "The update could not be unpacked. Try again, or install it from the "
                                         "download page.")
    script = zip_path.parent / "apply-update.sh"
    script.write_text(_MAC_SCRIPT.format(pid=os.getpid(), app=_sh(str(app)), new=_sh(str(new_app))), encoding="utf-8")
    log.info("handing over to %s to replace %s", script, app)
    subprocess.Popen(["/bin/sh", str(script)], start_new_session=True, close_fds=True,  # noqa: S603
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _sh(value: str) -> str:
    return "'" + value.replace("'", "'\\''") + "'"


_MAC_SCRIPT = """#!/bin/sh
# Streaming Device Fleet Controller - apply a verified update (written by the app, run once).
APP={app}
NEW={new}
while kill -0 {pid} 2>/dev/null; do sleep 0.5; done
rm -rf "$APP.old"
if mv "$APP" "$APP.old" && mv "$NEW" "$APP"; then
  rm -rf "$APP.old"
else
  [ -d "$APP.old" ] && [ ! -d "$APP" ] && mv "$APP.old" "$APP"
fi
xattr -dr com.apple.quarantine "$APP" 2>/dev/null
open "$APP"
"""
