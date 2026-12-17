"""0.10.0 front-end contracts that can be verified without a browser (the browser checks were run separately with
Playwright: keyboard safety, palette, dialogs, display sizes). These guard the rules that must never regress."""
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

JS = Path(__file__).resolve().parent.parent / "app" / "static" / "js"
CSS = Path(__file__).resolve().parent.parent / "app" / "static" / "css" / "app.css"
NEW = ["textinput.js", "discdiag.js", "fm.js", "locations.js", "commissioning.js", "replace.js", "recovery.js", "palette.js", "notifications.js",
       "activity.js", "views.js", "netinv.js"]


def test_new_modules_exist_and_never_use_innerhtml():
    for name in NEW:
        src = (JS / name).read_text(encoding="utf-8")
        assert "innerHTML" not in src and "insertAdjacentHTML" not in src and "document.write" not in src, name


def test_every_script_parses():
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    with tempfile.TemporaryDirectory() as d:
        for f in sorted(JS.glob("*.js")):
            tmp = Path(d) / "chk.mjs"
            tmp.write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
            r = subprocess.run([node, "--check", str(tmp)], capture_output=True, text=True)
            assert r.returncode == 0, f"{f.name}: {r.stderr[:300]}"


def test_remote_keyboard_requires_explicit_remote_focus():
    src = (JS / "remote.js").read_text(encoding="utf-8")
    assert "el.contains(a)" in src                      # only while the remote itself has focus
    assert "palette-back" in src                        # never while the palette / a dialog is open
    keymap = re.search(r"const KEYMAP = \{([^}]*)\}", src).group(1)
    assert "Escape" not in keymap                       # Esc closes UI; it is never sent to a TV
    assert "tabindex: 0" in src


def test_ctrl_k_opens_palette_not_a_device_action():
    pal = (JS / "palette.js").read_text(encoding="utf-8")
    assert "key.toLowerCase() === 'k'" in pal and "openPalette" in pal
    assert "/command" not in pal and "/remote" not in pal   # the palette finds things; it never controls a device
    assert "Ctrl+K" in (JS / "notifications.js").read_text(encoding="utf-8")


def test_unsupported_controls_use_the_standard_sentence():
    fm = (JS / "fm.js").read_text(encoding="utf-8")
    assert "Not supported by this provider." in fm
    assert "capNote" in (JS / "drawer.js").read_text(encoding="utf-8")


def test_unknown_is_shown_for_missing_metadata_in_drawer_and_edit_dialog():
    assert "UNKNOWN" in (JS / "drawer.js").read_text(encoding="utf-8")
    assert "UNKNOWN" in (JS / "devicemodal.js").read_text(encoding="utf-8")


def test_dialogs_cannot_outgrow_the_window():
    css = CSS.read_text(encoding="utf-8")
    assert ".modal-body { flex: 1 1 auto; min-height: 0; overflow-y: auto; }" in css
    assert "@media (max-height: 800px)" in css


def test_destructive_actions_ask_first():
    assert "confirmDialog" in (JS / "recovery.js").read_text(encoding="utf-8")
    assert "confirm=true" in (JS / "locations.js").read_text(encoding="utf-8")
    assert "confirm: true" in (JS / "replace.js").read_text(encoding="utf-8")
    bulk = (JS / "bulk.js").read_text(encoding="utf-8")
    assert "Preview" in bulk and "bulk-rename/preview" in bulk      # bulk rename always previews first
