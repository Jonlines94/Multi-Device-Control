"""0.31.0 - start with the computer, and automatic nightly backups."""
import os
import plistlib
import sys
import time
import types
from pathlib import Path

import pytest

from app import config
from app.services import autobackup, autostart


# ------------------------------------------------------------------ start with the computer
class FakeKey:
    def __enter__(self): return self
    def __exit__(self, *a): return False


def fake_winreg(store):
    m = types.SimpleNamespace(HKEY_CURRENT_USER=1, KEY_READ=1, KEY_SET_VALUE=2, REG_SZ=1)
    m.OpenKey = lambda *a: FakeKey()
    m.CreateKeyEx = lambda *a: FakeKey()

    def q(k, name):
        if name not in store: raise OSError("none")
        return (store[name], 1)
    m.QueryValueEx = q
    m.SetValueEx = lambda k, name, _r, _t, v: store.__setitem__(name, v)

    def d(k, name):
        if name not in store: raise OSError("none")
        del store[name]
    m.DeleteValue = d
    return m


def test_not_offered_when_run_from_source(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(config, "FROZEN", False)
    st = autostart.status()
    assert not st["supported"] and not st["enabled"] and "SOURCE" in st["reason"]
    with pytest.raises(RuntimeError):
        autostart.set_enabled(True)


def test_windows_run_key(monkeypatch):
    store = {}
    monkeypatch.setitem(sys.modules, "winreg", fake_winreg(store))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(config, "FROZEN", True)
    monkeypatch.setattr(sys, "executable", r"C:\Program Files\Fleet\Fleet.exe")
    assert autostart.set_enabled(True)["enabled"]
    assert store[autostart.RUN_NAME] == r'"C:\Program Files\Fleet\Fleet.exe" --minimized'
    monkeypatch.setattr(sys, "executable", r"C:\New place\Fleet.exe")       # an update moved the program
    autostart.refresh()
    assert store[autostart.RUN_NAME].startswith(r'"C:\New place\Fleet.exe"')
    assert not autostart.set_enabled(False)["enabled"] and autostart.RUN_NAME not in store


def test_mac_launch_agent(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(config, "FROZEN", True)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(sys, "executable", "/Applications/Fleet.app/Contents/MacOS/Fleet")
    assert autostart.set_enabled(True)["enabled"]
    p = tmp_path / "Library" / "LaunchAgents" / f"{autostart.AGENT_LABEL}.plist"
    d = plistlib.loads(p.read_bytes())
    assert d["RunAtLoad"] and d["ProgramArguments"] == ["/Applications/Fleet.app/Contents/MacOS/Fleet", "--minimized"]
    assert not autostart.set_enabled(False)["enabled"] and not p.exists()


def test_window_can_start_minimised():
    src = (Path(__file__).resolve().parent.parent / "app" / "desktop.py").read_text(encoding="utf-8")
    assert '"--minimized"' in src and "minimized=bool(" in src and "autostart.refresh()" in src


# ------------------------------------------------------------------ automatic backups
def test_backup_settings_and_validation(env, tmp_path):
    s = autobackup.get(env.db)
    assert not s["enabled"] and s["time"] == "03:30" and s["keep_days"] == 30 and not s["pairings"]
    s = autobackup.update(env.db, {"enabled": True, "time": "02:15", "folder": str(tmp_path / "nas"), "keep_days": 14})
    assert s["enabled"] and s["time"] == "02:15" and (tmp_path / "nas").is_dir()
    with pytest.raises(ValueError): autobackup.update(env.db, {"time": "25:00"})
    with pytest.raises(ValueError): autobackup.update(env.db, {"keep_days": 0})
    bad = tmp_path / "afile"; bad.write_text("x")
    with pytest.raises(ValueError): autobackup.update(env.db, {"folder": str(bad / "sub")})


def test_backup_runs_copies_and_prunes(env, tmp_path):
    nas = tmp_path / "nas"
    autobackup.update(env.db, {"enabled": True, "folder": str(nas), "keep_days": 7})
    old = nas / "fleet-20240101T000000Z.linesdevbackup"; old.write_bytes(b"old")
    os.utime(old, (time.time() - 30 * 86400,) * 2)
    other = nas / "holiday-photos.zip"; other.write_bytes(b"keep me")
    r = autobackup.run_now(env.db)
    copies = sorted(nas.glob("fleet-*.linesdevbackup"))
    assert len(copies) == 1 and copies[0].name != old.name and other.exists()      # only our old files go
    assert r["last_ok"] and r["last_error"] is None and r["removed"] == 1
    import zipfile, json
    man = json.loads(zipfile.ZipFile(copies[0]).read("manifest.json"))
    assert man["includes_credentials"] is False


def test_due_once_a_day_and_catches_up():
    base = dict(autobackup.DEFAULTS, enabled=True, time="03:30")
    t = lambda hm: time.strptime(f"2026-12-24 {hm}", "%Y-%m-%d %H:%M")
    assert not autobackup.due(base, t("03:00"))
    assert autobackup.due(base, t("09:00"))                     # computer was off at 03:30: catches up
    assert not autobackup.due(dict(base, last_ok="2026-12-24T03:30:05"), t("09:00"))
    assert not autobackup.due(dict(base, last_run="2026-12-24T03:30", last_error="disk full"), t("09:00"))
    assert not autobackup.due(dict(base, enabled=False), t("09:00"))


def test_api(env, tmp_path):
    c = env.client
    assert c.get("/api/autostart").json()["supported"] is False          # tests run from source
    assert c.put("/api/autostart", json={"enabled": True}).status_code == 409
    r = c.put("/api/auto-backup", json={"enabled": True, "folder": str(tmp_path / "b")}).json()
    assert r["enabled"]
    assert c.put("/api/auto-backup", json={"time": "nope"}).status_code == 422
    r = c.post("/api/auto-backup/run").json()
    assert r["last_ok"] and list((tmp_path / "b").glob("fleet-*.linesdevbackup"))
