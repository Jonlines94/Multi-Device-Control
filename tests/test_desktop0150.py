"""0.15.0 desktop program: the EXE entry starts the engine inside its own process (no console, no browser)."""
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_headless_check_starts_engine_and_exits(tmp_path):
    env = dict(os.environ, ATVFC_DATA_DIR=str(tmp_path / "d"), ATVFC_LOG_DIR=str(tmp_path / "l"),
               ATVFC_PORT=str(_free_port()), ATVFC_UPDATES="0")
    r = subprocess.run([sys.executable, "-m", "app.desktop", "--headless-check"], cwd=ROOT, env=env,
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    h = json.loads(r.stdout.strip().splitlines()[-1])
    assert h["ok"] is True


def test_exe_is_built_from_the_desktop_entry_without_console():
    spec = (ROOT / "packaging" / "fleet_controller.spec").read_text()
    assert "console=False" in spec and '"webview"' in spec
    assert "from app.desktop import main" in (ROOT / "packaging" / "entry.py").read_text()


def test_desktop_accepts_the_installer_relaunch_flag(tmp_path):
    env = dict(os.environ, ATVFC_DATA_DIR=str(tmp_path / "d"), ATVFC_LOG_DIR=str(tmp_path / "l"),
               ATVFC_PORT=str(_free_port()), ATVFC_UPDATES="0")
    r = subprocess.run([sys.executable, "-m", "app.desktop", "--headless-check", "--no-browser"], cwd=ROOT, env=env,
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]


def test_app_quit_endpoint_closes_this_copy(env, monkeypatch):
    """0.17.1: a newer copy can ask an older running copy to close (local only, header required)."""
    import threading
    calls = []

    class FakeTimer:
        def __init__(self, delay, fn):
            calls.append(delay)

        def start(self):
            pass
    monkeypatch.setattr(threading, "Timer", FakeTimer)
    assert env.client.post("/api/app/quit", headers={"X-ATVFC-Request": "0"}).status_code == 403
    r = env.client.post("/api/app/quit")
    assert r.status_code == 200 and r.json()["closing"] is True and calls == [0.5]


def test_ask_to_quit_tolerates_old_copies_without_the_endpoint():
    from app import desktop
    desktop._ask_to_quit(_free_port())      # nothing listening: must not raise
