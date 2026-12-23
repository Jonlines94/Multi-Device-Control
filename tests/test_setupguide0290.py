"""0.29.0 - the Overview's setup guide, grouped menu and friendlier first run."""
from pathlib import Path

from conftest import add_to_fleet

ROOT = Path(__file__).resolve().parent.parent
JS = ROOT / "app" / "static" / "js"


def test_fresh_install_guide(env):
    g = env.client.get("/api/setup-guide").json()
    keys = [s["key"] for s in g["steps"]]
    assert keys == ["tvs", "control", "groups", "screen", "wall", "apps", "signin"]
    st = {s["key"]: s for s in g["steps"]}
    assert not st["tvs"]["done"] and g["next"] == "tvs" and not g["complete"] and not g["hidden"]
    assert st["tvs"]["go"] == "#/setup" and st["groups"]["optional"] and st["signin"]["optional"]
    assert all(s["title"] and s["why"] and s["button"] for s in g["steps"])


def test_guide_ticks_as_things_get_done(env):
    env.world.add("10.62.0.1", "Salon", "ID29-1")          # a fake Apple TV that answers
    d = add_to_fleet(env, "10.62.0.1", room="Salon")
    g = env.client.get("/api/setup-guide").json()
    st = {s["key"]: s for s in g["steps"]}
    assert st["tvs"]["done"] and "1 TV" in st["tvs"]["detail"]
    w = env.client.get("/api/screen-walls").json()["walls"][0]
    env.client.put(f"/api/screen-walls/{w['id']}/slots/1", json={"device_id": d["id"]})
    st = {s["key"]: s for s in env.client.get("/api/setup-guide").json()["steps"]}
    assert st["wall"]["done"]


def test_guide_can_be_hidden_and_shown(env):
    assert env.client.put("/api/setup-guide/hidden", json={"hidden": True}).json()["hidden"]
    assert env.client.get("/api/setup-guide").json()["hidden"]
    assert not env.client.put("/api/setup-guide/hidden", json={"hidden": False}).json()["hidden"]


def test_menu_is_grouped_and_has_no_duplicate_pages():
    main = (JS / "main.js").read_text(encoding="utf-8")
    for head in ("Watch & control", "TVs", "Set up", "Apps"):
        assert f"{{ head: '{head}' }}" in main
    nav = main[main.index("const NAV = ["):main.index("const pages")]
    assert "accountsPage" not in nav and "'Find TVs'" in nav
    assert "accountsPage, wizardPage" in main          # #/accounts still opens


def test_first_screens_point_to_setup():
    assert "setupGuide()" in (JS / "dashboard.js").read_text(encoding="utf-8")
    assert "Continue setting up" in (JS / "wizard.js").read_text(encoding="utf-8")
    assert "showSetupGuide" in (JS / "settings.js").read_text(encoding="utf-8")
    apps = (JS / "applications.js").read_text(encoding="utf-8")
    assert "const TABS = [['library'" in apps          # App library is the first tab
    sw = (JS / "screenwall.js").read_text(encoding="utf-8")
    assert "wall-empty" in sw and "gridTemplateColumns = ''" in sw
