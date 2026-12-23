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
