"""0.24.0 streaming app library: tick apps onto the remote, confirm Apple TV bundle IDs from real Apple TVs, test
Google TV launch ids by reading back what the TV reports."""
import re
from pathlib import Path

from app.services import app_library as lib
from conftest import add_to_fleet
from test_android import IP as GIP, add_tv

JS = Path(__file__).resolve().parent.parent / "app" / "static" / "js"
A = "/api/app-library"
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


# ----------------------------------------------------------------------------------- data ---- #
def test_library_is_well_formed():
    ids = [e["id"] for e in lib.LIBRARY]
    assert len(ids) == len(set(ids)) and len(lib.LIBRARY) >= 50
    for e in lib.LIBRARY:
        assert e["category"] in lib.CATEGORIES, e
        assert e["apple_id"] or e["android_id"], e
        if e["apple_id"]:
            assert ID_RE.match(e["apple_id"]), e
        if e["android_id"]:
            a = e["android_id"]
            assert ID_RE.match(a) or "://" in a, e
            assert " " not in a and len(a) <= 200
        assert e["apple_src"] in (None, "apple-docs", "published", "built-in")
        assert e["android_src"] in (None, "published")


def test_apples_own_list_is_only_claimed_for_apple_apps():
    for e in lib.LIBRARY:
        if e["apple_src"] == "apple-docs":
            assert e["apple_id"].startswith("com.apple."), e


def test_name_matching_uses_aliases_and_ids():
    hbo = lib.BY_ID["hbomax"]
    assert lib.match(hbo, "Max", "x.y") and lib.match(hbo, "HBO Max", None) and lib.match(hbo, None, "com.wbd.stream")
    assert lib.match(lib.BY_ID["disney"], "Disney+", "whatever")
    assert not lib.match(lib.BY_ID["netflix"], "Plex", "com.plexapp.plex")


# ------------------------------------------------------------------------------------ api ---- #
def test_list_and_tick_onto_the_remote(env):
    apps = env.client.get(A).json()["apps"]
    nf = next(a for a in apps if a["id"] == "netflix")
    assert nf["on_remote"] is True and nf["apple_confirmed"]          # Netflix is pre-set
    r = env.client.post(f"{A}/youtube/remote", json={"on": True}).json()
    assert r["app"]["on_remote"]
    fav = next(f for f in r["favourites"] if f["name"] == "YouTube")
    assert fav["bundle_id"] == "com.google.ios.youtube" and fav["android_id"] == "com.google.android.youtube.tv"
    r = env.client.post(f"{A}/youtube/remote", json={"on": False}).json()
    assert not r["app"]["on_remote"] and all(f["name"] != "YouTube" for f in r["favourites"])


def test_google_only_app_gets_a_button_keyed_by_its_google_id(env):
    r = env.client.post(f"{A}/kodi/remote", json={"on": True}).json()
    fav = next(f for f in r["favourites"] if f["name"] == "Kodi")
    assert fav["bundle_id"] == "org.xbmc.kodi" and fav["android_id"] == "org.xbmc.kodi"


def test_read_from_apple_tv_confirms_and_corrects_bundle_ids(env):
    env.world.add("10.48.1.9", "Crew 9", "ID9", apps=[("Netflix", "com.netflix.Netflix"), ("Max", "com.example.realmax"),
                                                       ("Peacock", "com.peacocktv.peacock"), ("Some Game", "com.game.one")])
    d = add_to_fleet(env, "10.48.1.9")
    env.client.post(f"{A}/hbomax/remote", json={"on": True})            # a button with the usual id
    r = env.client.post(f"{A}/read-apple", json={"device_ids": [d["id"]]}).json()
    assert r["answered"] == 1 and set(r["confirmed"]) >= {"netflix", "hbomax", "peacock"}
    assert {"id": "hbomax", "name": "HBO Max", "was": "com.wbd.stream", "now": "com.example.realmax"} in r["changed"]
    assert [o["bundle_id"] for o in r["others"]] == ["com.game.one"]
    by = {a["id"]: a for a in r["apps"]}
    assert by["hbomax"]["apple_id"] == "com.example.realmax" and by["hbomax"]["apple_src"] == "your-apple-tv"
    assert by["peacock"]["apple_confirmed"] and by["hbomax"]["on_remote"]
    favs = env.client.get("/api/favourites").json()["favourites"]
    assert any(f["bundle_id"] == "com.example.realmax" for f in favs) and not any(f["bundle_id"] == "com.wbd.stream" for f in favs)
    # remembered
    again = {a["id"]: a for a in env.client.get(A).json()["apps"]}
    assert again["peacock"]["apple_src"] == "your-apple-tv"


def test_read_needs_an_apple_tv(env):
    assert env.client.post(f"{A}/read-apple", json={"device_ids": [999]}).status_code == 422


def test_google_tv_test_confirms_from_what_the_tv_reports(env, monkeypatch):
    import fake_androidtv
    d = add_tv(env)
    env.aw.foreground[GIP] = "com.google.android.apps.tv.launcherx"

    def launched(self, link):          # the fake TV "opens" the app: its foreground package changes
        fake_androidtv._fake_launch_m(self, link)
        env.aw.foreground[GIP] = "com.plexapp.android"
    monkeypatch.setattr(fake_androidtv.FakeRemote, "send_launch_app_command", launched)
    r = env.client.post(f"{A}/plex/test-google", json={"device_id": d["id"], "wait": 3}).json()
    assert r["ok"] and r["package"] == "com.plexapp.android", r
    assert r["app"]["android_src"] == "your-google-tv"
    assert any("com.plexapp.android" in link for _h, link in env.aw.launched)       # the TV was told to open Plex


def test_google_tv_test_reports_when_nothing_opened(env):
    d = add_tv(env)
    env.aw.foreground[GIP] = "com.google.android.apps.tv.launcherx"
    r = env.client.post(f"{A}/tubi/test-google", json={"device_id": d["id"], "wait": 1}).json()
    assert r["ok"] is False and r["code"] == "NOT_CONFIRMED"


# ------------------------------------------------------------------------------- front end ---- #
def test_applications_page_has_the_library_and_no_stale_notes():
    s = (JS / "apps.js").read_text(encoding="utf-8")
    assert "Apple TV only in this build" not in s and "Launching is not available on Google TV" not in s
    a = (JS / "applications.js").read_text(encoding="utf-8")
    assert "['library', 'App library']" in a and "libraryPanel(" in a
    t = (JS / "applibrary.js").read_text(encoding="utf-8")
    assert "Read from Apple TV" in t and "/read-apple" in t and "/test-google" in t and "Ticked only" in t
