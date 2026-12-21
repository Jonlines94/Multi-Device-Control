"""0.11.0 Screen Wall front end: static guarantees that do not need a browser (the browser run is in the report)."""
import re
import subprocess
import shutil
from pathlib import Path

import pytest

JS = Path(__file__).resolve().parent.parent / "app" / "static" / "js"
CSS = (JS.parent / "css" / "app.css").read_text(encoding="utf-8")
WALL = ["screenwall.js", "wallselect.js", "wallexpand.js", "wallcommon.js", "screenlab.js"]


def src(n):
    return (JS / n).read_text(encoding="utf-8")


def test_nav_item_and_icon_from_the_existing_family():
    assert "screenWallPage, 'Screen Wall', 'screenwall'" in src("main.js")
    assert re.search(r"^\s*screenwall: \[", src("icons.js"), re.M)
    assert "createElementNS" in src("icons.js")                 # same hand-built SVG family, no emoji / images


@pytest.mark.parametrize("name", WALL)
def test_no_emoji_no_browser_storage_for_assignments_no_live_claims(name):
    s = src(name)
    assert not re.search("[\U0001F300-\U0001FAFF☀-➿]", s)           # no emoji
    assert "localStorage" not in s                                              # assignments live in the database
    # never claims live or mirroring - except the Apple TV live picture (0.18.0), which is real and proven on hardware
    assert not re.search(r"\bLIVE\b|MIRROR", re.sub(r"APPLE TV LIVE|Apple TV live|GOOGLE TV LIVE", "", s))
    if name not in ("screenwall.js", "wallexpand.js"):                          # only these two poll frames, one timer each
        assert "setInterval" not in s


def test_wall_reuses_existing_remote_keyboard_and_launch():
    x = src("wallexpand.js")
    assert "createRemote" in x and "createTextPanel" in x and "launchApp" in x
    assert "api.post('/command'" not in x                          # no second command path
    assert "SCREEN PREVIEW NOT AVAILABLE".lower() in src("screenwall.js").lower()
    assert "Screen preview not available" in x


def test_tiles_never_show_network_identifiers():
    s = src("screenwall.js")
    assert not re.search(r"\.(ip|mac|serial|identifier|protocols|provider_data)\b", s)


def test_wall_mode_and_edit_features_present():
    s = src("screenwall.js")
    for needle in ("wall-mode", "'Escape'", "SELECT DEVICE", "CHANGE DEVICE", "CLEAR SLOT", "MOVE TO SLOT", "SWAP WITH",
                   "DEVICE REMOVED", "SELECT REPLACEMENT", "draggable", "dragstart"):
        assert needle in s, needle
    assert "ALREADY ON THIS WALL" in src("wallselect.js")
    for sel in (".wall-grid", "repeat(var(--cols), var(--tw))", "body.wall-mode .rail", "16 / 9"):
        assert sel in CSS, sel


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
@pytest.mark.parametrize("name", WALL)
def test_javascript_parses(name):
    r = subprocess.run(["node", "--check", str(JS / name)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
