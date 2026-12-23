"""Paths, versions and server settings shared by the GUI and the CLI.

The PRODUCT is generic ("Streaming Device Fleet Controller"). Installation-specific
branding (site name, logo, groups, locations) lives in the database, never here.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

PRODUCT_NAME = "Streaming Device Fleet Controller"
PRODUCT_SLUG = "apple-tv-fleet-controller"
LEGACY_SLUGS = ("destiny-atv-controller",)  # accepted by the launcher's "already running" check
PROJECT_VERSION = "0.27.12"

# --- in-app updates (0.14.0): GitHub Releases of this repository ------------- #
# The installed EXE checks the latest release here and can install it in place (app/services/updater.py).
UPDATE_REPO = os.environ.get("ATVFC_UPDATE_REPO", "Jonlines94/Multi-Device-Control")
UPDATES_ENABLED = os.environ.get("ATVFC_UPDATES", "1").strip().lower() not in ("0", "false", "no", "off")

# --- packaging awareness (PyInstaller sets sys.frozen / sys._MEIPASS) -------- #
FROZEN = bool(getattr(sys, "frozen", False))
# Read-only application resources (templates, static files, requirements pin).
RESOURCE_ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
ROOT = RESOURCE_ROOT


def _env(name: str, legacy: str, default: str) -> str:
    """Environment override. ATVFC_* is current; DESTINY_* still honoured."""
    return os.environ.get(name) or os.environ.get(legacy) or default


def _default_user_dir() -> Path:
    """Where a *packaged* install keeps its data (never inside Program Files)."""
    if sys.platform == "darwin" and not os.environ.get("LOCALAPPDATA"):      # 0.16.0: the Mac app
        return Path.home() / "Library" / "Application Support" / "AppleTVFleetController"
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_DATA_HOME") or str(Path.home())
    return Path(base) / "AppleTVFleetController"


_default_data = _default_user_dir() / "data" if FROZEN else ROOT / "data"
_default_logs = _default_user_dir() / "logs" if FROZEN else ROOT / "logs"

# Demo / developer mode (0.10.0): simulated devices for demonstrations and scale testing. It uses its OWN
# ephemeral data directory under the system temp folder, so a demo can never touch (or be saved into) the real
# fleet database, pairing credentials or backups. Start with `--demo` or ATVFC_DEMO=1.
DEMO_MODE = os.environ.get("ATVFC_DEMO", "").strip().lower() in ("1", "true", "yes", "on")
DEMO_DIR_NAME = "ATVFC-demo-data"
if DEMO_MODE:
    import tempfile
    _demo_root = Path(tempfile.gettempdir()) / DEMO_DIR_NAME
    _default_data, _default_logs = _demo_root / "data", _demo_root / "logs"

DATA_DIR = Path(_env("ATVFC_DATA_DIR", "DESTINY_DATA_DIR", str(_default_data)))
LOG_DIR = Path(_env("ATVFC_LOG_DIR", "DESTINY_LOG_DIR", str(_default_logs)))

# pyatv FileStorage: the ONLY place pairing credentials are kept.
STORAGE_FILE = DATA_DIR / "pyatv_storage.json"
# Android TV / Google TV pairing identities (client certificate + key per device). Provider-specific
# and kept apart from the Apple credentials; owner-only permissions; never in SQLite, the API or logs.
ANDROID_CREDENTIALS_DIR = DATA_DIR / "credentials" / "android_tv"
# SQLite: fleet records, non-secret service cache, branding, networks (never credentials).
DB_FILE = DATA_DIR / "fleet.db"
LEGACY_DB_FILE = DATA_DIR / "destiny.db"  # 0.3.x name; adopted automatically
BRANDING_DIR = DATA_DIR / "branding"

# Local-only by default. 0.0.0.0 (LAN) must be a deliberate choice.
HOST = _env("ATVFC_HOST", "DESTINY_HOST", "127.0.0.1")
PORT = int(_env("ATVFC_PORT", "DESTINY_PORT", "8765"))

# Development mode (ATVFC_DEV=1): one INFO log line per command with its stage timings, and
# browser-side timing diagnostics on the remote. Never changes behaviour, only what is reported.
DEV_MODE = os.environ.get("ATVFC_DEV", "").strip().lower() in ("1", "true", "yes", "on")

NETFLIX_BUNDLE_ID = "com.netflix.Netflix"
NETFLIX_ANDROID_PACKAGE = "com.netflix.ninja"  # Netflix on Google TV / Android TV (mapping only; launch is not enabled yet)
NETFLIX_TEST_TEXT = "DESTINY TEST"  # harmless test string; never a credential

STATIC_DIR = RESOURCE_ROOT / "app" / "static"
TEMPLATES_DIR = RESOURCE_ROOT / "app" / "templates"

# --- network scanning limits ------------------------------------------------ #
MAX_SCAN_HOSTS = 65536      # hard cap for one range/CIDR scan (a /16)
DEFAULT_SCAN_CONCURRENCY = 128   # < 512: Windows select() loops cap at 512 sockets
MAX_SCAN_CONCURRENCY = 256
DEFAULT_SCAN_TIMEOUT_MS = 1000   # 0.10.1: the fast probe never goes below 1 s (see identify.MIN_PROBE_TIMEOUT)


def pinned_pyatv_version() -> str | None:
    """Exact pyatv pin from requirements.txt (pyatv==X.Y.Z)."""
    try:
        for line in (RESOURCE_ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
            m = re.match(r"\s*pyatv\s*==\s*([^\s#]+)", line)
            if m:
                return m.group(1)
    except OSError:
        pass
    return PYATV_PIN_FALLBACK  # packaged builds do not ship requirements.txt


PYATV_PIN_FALLBACK = "0.18.0"
