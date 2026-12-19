"""0.16.0 macOS support: Keychain vault, data folder, Mac update asset selection and app swap script.

The Keychain round trip only runs on a real Mac (the release pipeline runs this file on macOS runners);
everything else runs everywhere with fakes.
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.services import secrets as sec
from app.services import updater as up


class FakeKeys:
    def __init__(self):
        self.key = None
        self.puts = 0

    def get(self):
        return self.key

    def put(self, key):
        self.key = key
        self.puts += 1


def test_keychain_store_encrypts_and_round_trips(tmp_path):
    keys = FakeKeys()
    s = sec.MacKeychainStore(tmp_path / "v.json", backend=keys)
    s.put("netflix.guest", b"hunter2-secret")
    assert keys.puts == 1 and len(keys.key) == 32
    raw = (tmp_path / "v.json").read_bytes()
    assert b"hunter2-secret" not in raw                       # encrypted at rest
    assert sec.MacKeychainStore(tmp_path / "v.json", backend=keys).get("netflix.guest") == b"hunter2-secret"
    assert s.encrypted_at_rest and s.kind == "keychain"


def test_keychain_store_refuses_without_the_key(tmp_path):
    keys = FakeKeys()
    sec.MacKeychainStore(tmp_path / "v.json", backend=keys).put("a", b"x")
    other = FakeKeys()                                         # another Mac / user: no key in its Keychain
    with pytest.raises(sec.SecretStoreError):
        sec.MacKeychainStore(tmp_path / "v.json", backend=other).get("a")
    assert other.puts == 0                                     # reading never creates a new key


def test_keychain_store_detects_tampering(tmp_path):
    keys = FakeKeys()
    s = sec.MacKeychainStore(tmp_path / "v.json", backend=keys)
    s.put("a", b"x")
    wrong = FakeKeys()
    wrong.key = os.urandom(32)
    with pytest.raises(sec.SecretStoreError):
        sec.MacKeychainStore(tmp_path / "v.json", backend=wrong).get("a")


def test_mac_asset_pattern_picks_this_chip(monkeypatch):
    import platform
    monkeypatch.setattr(platform, "machine", lambda: "arm64")
    pat = up.asset_pattern("darwin")
    assert pat.search("StreamingDeviceFleetController-macos-arm64-0.16.0.zip")
    assert not pat.search("StreamingDeviceFleetController-macos-x86_64-0.16.0.zip")
    assert not pat.search("StreamingDeviceFleetController-macos-arm64-0.16.0.dmg")
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    assert up.asset_pattern("darwin").search("StreamingDeviceFleetController-macos-x86_64-0.16.0.zip")
    assert up.asset_pattern("win32").search("StreamingDeviceFleetController-Setup-0.16.0.exe")


def test_mac_swap_script_replaces_app_and_rolls_back(tmp_path):
    """Run the real shell script against folders standing in for the .app bundles."""
    if sys.platform == "win32":
        pytest.skip("POSIX shell")
    app = tmp_path / "Apps" / "Fleet Controller.app"
    new = tmp_path / "unpacked" / "Fleet Controller.app"
    (app / "Contents").mkdir(parents=True)
    (app / "Contents" / "v").write_text("old")
    (new / "Contents").mkdir(parents=True)
    (new / "Contents" / "v").write_text("new")
    script = up._MAC_SCRIPT.format(pid=999999, app=up._sh(str(app)), new=up._sh(str(new)))
    script = script.replace('open "$APP"', 'echo opened')       # no `open` on test machines
    r = subprocess.run(["/bin/sh", "-c", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert (app / "Contents" / "v").read_text() == "new"
    assert not Path(str(app) + ".old").exists() and not new.exists()


@pytest.mark.skipif(sys.platform != "darwin", reason="real macOS Keychain")
def test_real_keychain_round_trip(tmp_path):
    store = sec.get_store(tmp_path / "secrets.dpapi.json", require_encrypted=True)
    assert store is not None and store.kind == "keychain"
    store.put("ci.check", b"value-123")
    assert sec.get_store(tmp_path / "secrets.dpapi.json", require_encrypted=True).get("ci.check") == b"value-123"


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS data folder")
def test_mac_data_folder_is_application_support():
    from app import config
    assert "Library/Application Support/AppleTVFleetController" in str(config._default_user_dir())
