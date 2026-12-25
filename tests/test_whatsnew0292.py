"""0.29.2 - What's new is shown once after an update, never on a brand-new install."""
from pathlib import Path

from app import config
from app.api import whatsnew

ROOT = Path(__file__).resolve().parent.parent


def test_changelog_sections_parse():
    secs = whatsnew.sections((ROOT / "CHANGELOG.md").read_text(encoding="utf-8"))
    assert secs[0]["version"] == config.PROJECT_VERSION          # a release always has its changelog entry
    assert all(s["lines"] for s in secs[:5])


def test_new_install_shows_nothing_then_update_shows_once(env):
    c = env.client
    assert c.get("/api/whats-new").json()["sections"] == []      # first run: remembers the version only
    env.db.set_setting("last_seen_version", "0.28.0")            # as if it was just updated from 0.28.0
    r = c.get("/api/whats-new").json()
    vs = [s["version"] for s in r["sections"]]
    assert vs[0] == config.PROJECT_VERSION and "0.28.0" not in vs  # newest first; the seen version is not shown
    assert 1 <= len(vs) <= 8                                       # at most the eight most recent sections
    assert vs == sorted(vs, key=lambda v: [int(x) for x in v.split(".")], reverse=True)
    assert c.post("/api/whats-new/seen").json()["version"] == config.PROJECT_VERSION
    assert c.get("/api/whats-new").json()["sections"] == []


def test_changelog_ships_inside_the_app():
    assert '"CHANGELOG.md"' in (ROOT / "packaging" / "fleet_controller.spec").read_text(encoding="utf-8")
    js = (ROOT / "app" / "static" / "js" / "whatsnew.js").read_text(encoding="utf-8")
    assert "innerHTML" not in js                                 # changelog text is shown as text only


def test_popups_close_when_changing_page_0293():
    js = ROOT / "app" / "static" / "js"
    ui = (js / "ui.js").read_text(encoding="utf-8")
    assert "export function closeAllModals" in ui and "OPEN_MODALS.add(api)" in ui and "OPEN_MODALS.delete(api)" in ui
    assert "if (page !== current) closeAllModals();" in (js / "main.js").read_text(encoding="utf-8")
