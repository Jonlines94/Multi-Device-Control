"""0.30.0 - the new look ships its own font and keeps the old look easy to restore."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "app" / "static"


def test_font_ships_with_licence():
    for f in ("manrope-latin-wght-normal.woff2", "manrope-latin-ext-wght-normal.woff2", "Manrope-OFL.txt"):
        assert (STATIC / "fonts" / f).is_file(), f
    assert "SIL Open Font License" in (STATIC / "fonts" / "Manrope-OFL.txt").read_text(encoding="utf-8")


def test_refresh_block_is_local_only():
    css = (STATIC / "css" / "app.css").read_text(encoding="utf-8")
    block = css[css.index("VISUAL REFRESH 0.30"):]
    assert 'url("/static/fonts/manrope-latin-wght-normal.woff2")' in block
    assert "http://" not in block and "https://" not in block      # nothing fetched from the internet
    assert "prefers-reduced-motion" in block and "focus-visible" in block


def test_theme_setting_0301(env):
    c = env.client
    assert c.get("/api/settings").json()["theme"] == "system"
    assert c.put("/api/settings", json={"theme": "light"}).status_code == 200
    assert c.get("/api/settings").json()["theme"] == "light"
    assert c.put("/api/settings", json={"theme": "purple"}).status_code == 422
    js = (STATIC / "js" / "theme.js").read_text(encoding="utf-8")
    assert "prefers-color-scheme: light" in js and "addEventListener" in js      # follows the computer, live
    main = (STATIC / "js" / "main.js").read_text(encoding="utf-8")
    assert main.startswith("import { applyTheme } from './theme.js';")          # colours set before drawing
    css = (STATIC / "css" / "app.css").read_text(encoding="utf-8")
    assert ":root.light {" in css and ":root.light .rail {" in css and ":root.light body.wall-mode" in css
    assert "Match system" in (STATIC / "js" / "settings.js").read_text(encoding="utf-8")
