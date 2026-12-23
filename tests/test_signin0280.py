"""0.28.0 - sign-in status: deciding what a screen means, the parallel check, the schedule and the API."""
import asyncio
import io
import time
import types

import pytest

from app.services import screen_read, signin

NFX = {"id": "netflix", "name": "Netflix"}


# ------------------------------------------------------------------------------------------ deciding ------
@pytest.mark.parametrize("lines,app,state,code,url", [
    (["Sign in to Netflix", "1. Visit netflix.com/tv8 on your phone or computer", "2. Enter this code:", "8471 2093"], NFX,
     "NEEDS_CODE", "8471 2093", "netflix.com/tv8"),
    (["Who's watching?", "Jon", "Kids", "Add Profile"], NFX, "SIGNED_IN", None, None),
    (["Activate your device", "Go to disneyplus.com/begin", "Enter code", "12345678"], {"id": "disney"}, "NEEDS_CODE", "12345678", "disneyplus.com/begin"),
    (["Sign in to YouTube", "Go to youtube.com/activate", "and enter", "KQX-PDW-LMT"], {"id": "youtube"}, "NEEDS_CODE", "KQX-PDW-LMT", "youtube.com/activate"),
    (["Welcome to Peacock", "Sign In", "Sign Up"], {"id": "peacock"}, "SIGNED_OUT", None, "peacocktv.com/tv"),
    (["Continue watching", "Trending now"], {"id": "unknown_app"}, "SIGNED_IN", None, None),
    (["Loading"], NFX, "UNKNOWN", None, None),
    ([], NFX, "UNKNOWN", None, None),
])
def test_classify(lines, app, state, code, url):
    r = signin.classify(lines, app)
    assert r["state"] == state and r["code"] == code and r["url"] == url


@pytest.mark.parametrize("seen", ["8471.2093", "8471·2093", "847I 2O93", "84712093"])
def test_code_as_the_reader_may_see_it(seen):
    r = signin.classify(["Sign in to Netflix", "Visit netflix.com/tv8", "Enter this code:", seen], NFX)
    assert r["state"] == "NEEDS_CODE" and r["code"].replace(" ", "") == "84712093"


def test_signed_out_wins_and_numbers_are_not_codes():
    # a profile word on a sign-in screen does not make it signed in; a year / an episode count is not a code
    r = signin.classify(["Sign in", "Who's watching? Sign in to choose"], NFX)
    assert r["state"] == "SIGNED_OUT"
    r = signin.classify(["Continue watching", "Season 2 2024", "Episode 10"], NFX)
    assert r["state"] == "SIGNED_IN" and r["code"] is None


def test_every_library_app_can_be_checked():
    from app.services import app_library
    for a in app_library.LIBRARY:
        rule = signin.rule_for(a)
        assert rule["code"] in ("digits", "alnum")
    assert set(signin.APP_RULES) <= {a["id"] for a in app_library.LIBRARY} | {"bbciplayer", "itvx", "max"}


# ------------------------------------------------------------------------------------------ real reading --
def _screen(lines):
    cairo = pytest.importorskip("cairocffi")
    s = cairo.ImageSurface(cairo.FORMAT_RGB24, 1280, 720)
    c = cairo.Context(s)
    c.set_source_rgb(0.05, 0.05, 0.05); c.paint(); c.set_source_rgb(1, 1, 1)
    c.select_font_face("DejaVu Sans"); y = 160
    for text, size in lines:
        c.set_font_size(size); c.move_to(120, y); c.show_text(text); y += size * 2
    b = io.BytesIO(); s.write_to_png(b)
    return b.getvalue()


def test_real_reader_finds_netflix_code():
    ok, why = screen_read.available()
    if not ok:
        pytest.skip(why)
    from pathlib import Path
    img = (Path(__file__).parent / "fixtures" / "signin_netflix.png").read_bytes()
    lines = screen_read.lines_of(screen_read.read_words(img))
    r = signin.classify(lines, NFX)
    assert r["state"] == "NEEDS_CODE" and r["code"].replace(" ", "") == "84712093" and r["url"] == "netflix.com/tv8"


# ------------------------------------------------------------------------------------------ the check -----
class FakeDB:
    def __init__(self, rows):
        import sqlite3, contextlib
        self.rows = {r["id"]: r for r in rows}
        self.c = sqlite3.connect(":memory:", check_same_thread=False)
        self.c.row_factory = sqlite3.Row
        self.settings = {}

        @contextlib.contextmanager
        def conn():
            yield self.c
            self.c.commit()
        self._conn = conn

    def get_device(self, i):
        return self.rows.get(i)

    def get_settings(self):
        return dict(self.settings)

    def set_setting(self, k, v):
        self.settings[k] = v


class FakeManager:
    def __init__(self, missing=()):
        self.calls, self.missing, self.open_now = [], set(missing), {}
        self.active = 0
        self.peak = 0

    async def command(self, device, cmd, params=None):
        self.calls.append((device["id"], cmd, (params or {}).get("bundle_id")))
        if cmd == "launch_app":
            ok = params["bundle_id"] not in self.missing
            if ok:
                self.open_now[device["id"]] = params["bundle_id"]
            return types.SimpleNamespace(ok=ok, message="" if ok else "APP NOT INSTALLED")
        return types.SimpleNamespace(ok=True, message="")


SCREENS = {"com.netflix.ninja": ["Sign in to Netflix", "Visit netflix.com/tv8", "Enter this code:", "1111 2222"],
           "com.disney.disneyplus": ["Who's watching?", "Jon"]}


@pytest.fixture()
def fast(monkeypatch):
    monkeypatch.setattr(signin, "WAIT_AFTER_OPEN_S", 0.01)
    monkeypatch.setattr(signin, "RETRY_READ_S", 0.01)
    import app.services.fleet as fleet
    monkeypatch.setattr(fleet, "device_for_row", lambda m, row: row)


def rows(n, provider="ANDROID_TV"):
    return [{"id": i, "room_name": f"Cabin {i}", "provider": provider, "power_state": "ON", "status": "online", "app_id": ""} for i in range(1, n + 1)]


def run(db, mgr, dev, apps, read, **kw):
    async def go():
        job = await signin.run_check(db, mgr, dev, apps, read=read, **kw)
        await job.task
        return job
    return asyncio.run(go())


def test_check_opens_reads_and_goes_home(fast):
    db, mgr = FakeDB(rows(2)), FakeManager()
    read = lambda row: {"lines": SCREENS.get(mgr.open_now.get(row["id"]), []), "words": []}
    job = run(db, mgr, [1, 2], ["netflix", "disney"], read)
    assert job.done == job.total == 4 and job.finished
    st = {(r["device_id"], r["app_id"]): r for r in signin.status(db)}
    assert st[(1, "netflix")]["state"] == "NEEDS_CODE" and st[(1, "netflix")]["code"] == "1111 2222"
    assert st[(2, "disney")]["state"] == "SIGNED_IN"
    assert [c for c in mgr.calls if c[0] == 1][-1][1] == "home"


def test_several_tvs_at_once_and_limit(fast):
    db, mgr = FakeDB(rows(8)), FakeManager()
    live = {"now": 0, "peak": 0}

    def read(row):
        live["now"] += 1; live["peak"] = max(live["peak"], live["now"])
        time.sleep(0.05); live["now"] -= 1
        return {"lines": ["Who's watching?"], "words": []}
    t = time.time()
    run(db, mgr, list(range(1, 9)), ["netflix"], read, concurrency=4)
    assert 2 <= live["peak"] <= 4
    assert time.time() - t < 8 * 0.05 * 0.9          # quicker than one TV after another


def test_missing_app_off_busy_unreadable(fast):
    r = rows(4)
    r[1]["power_state"] = "OFF"
    r[2]["app_id"] = "com.netflix.ninja"            # someone is watching
    db, mgr = FakeDB(r), FakeManager(missing={"com.disney.disneyplus"})

    def read(row):
        if row["id"] == 4:
            raise screen_read.ReadError("this Apple TV is not paired for screen view")
        return {"lines": ["Who's watching?"], "words": []}
    run(db, mgr, [1, 2, 3, 4], ["netflix", "disney"], read)
    st = {(x["device_id"], x["app_id"]): x["state"] for x in signin.status(db)}
    assert st[(1, "disney")] == "NOT_OPENED" and st[(1, "netflix")] == "SIGNED_IN"
    assert st[(2, "netflix")] == "OFF" and st[(3, "netflix")] == "BUSY" and st[(4, "netflix")] == "NOT_READABLE"
    assert not any(c[0] in (2, 3) for c in mgr.calls)   # off / in-use TVs are not touched
    assert st[(4, "disney")] == "NOT_READABLE"
    assert [c for c in mgr.calls if c[0] == 4 and c[1] == "launch_app"] == [(4, "launch_app", "com.netflix.ninja")]


def test_loading_screen_is_read_again(fast):
    db, mgr = FakeDB(rows(1)), FakeManager()
    seen = iter([[], ["Loading"], ["Who's watching?"]])
    run(db, mgr, [1], ["netflix"], lambda row: {"lines": next(seen), "words": []})
    assert signin.status(db)[0]["state"] == "SIGNED_IN"


def test_apple_ids_used_for_apple_tvs(fast):
    db, mgr = FakeDB(rows(1, "APPLE_TV")), FakeManager()
    run(db, mgr, [1], ["netflix"], lambda row: {"lines": [], "words": []})
    from app.services import app_library
    nfx = next(a for a in app_library.LIBRARY if a["id"] == "netflix")
    assert (1, "launch_app", nfx["apple_id"]) in mgr.calls


# ------------------------------------------------------------------------------------------ schedule ------
def test_schedule_runs_once_a_day(fast, monkeypatch):
    db, mgr = FakeDB(rows(1)), FakeManager()
    signin.set_schedule(db, {"enabled": True, "time": "00:00", "device_ids": [1], "app_ids": ["netflix"]})
    started = []

    async def fake_run(*a, **kw):
        started.append(kw.get("origin"))
    monkeypatch.setattr(signin, "run_check", fake_run)
    asyncio.run(signin.schedule_tick(db, mgr))
    asyncio.run(signin.schedule_tick(db, mgr))
    assert started == ["schedule"]
    assert signin.get_schedule(db)["last_run"] == time.strftime("%Y-%m-%d")
    with pytest.raises(ValueError):
        signin.set_schedule(db, {"time": "25:00"})


def test_schedule_waits_for_its_time(fast, monkeypatch):
    db = FakeDB(rows(1))
    signin.set_schedule(db, {"enabled": True, "time": "23:59", "device_ids": [1], "app_ids": ["netflix"]})
    if time.strftime("%H:%M") >= "23:59":
        pytest.skip("run at 23:59")
    assert asyncio.run(signin.schedule_tick(db, FakeManager())) is None


# ------------------------------------------------------------------------------------------ API ----------
def test_api(env, monkeypatch):
    c = env.client
    a = c.get("/api/signin/apps").json()
    assert any(x["id"] == "netflix" and x["known"] for x in a["apps"])
    assert c.get("/api/signin/status").json()["results"] == []
    assert c.post("/api/signin/check", json={"device_ids": [], "app_ids": ["netflix"]}).status_code == 422
    s = c.put("/api/signin/schedule", json={"enabled": True, "time": "04:30", "device_ids": [1], "app_ids": ["netflix"]}).json()
    assert s["enabled"] and s["time"] == "04:30"
    assert c.put("/api/signin/schedule", json={"time": "4pm"}).status_code == 422
    opened = []
    import webbrowser
    monkeypatch.setattr(webbrowser, "open", lambda u: opened.append(u))
    assert c.post("/api/signin/open", json={"url": "netflix.com/tv8"}).json()["opened"] == "https://netflix.com/tv8"
    assert c.post("/api/signin/open", json={"url": "evil.example/phish"}).status_code == 422
    assert opened == ["https://netflix.com/tv8"]
    assert c.get("/api/signin/jobs/nope").status_code == 404


def test_nothing_read_is_logged(fast, caplog):
    db, mgr = FakeDB(rows(1)), FakeManager()
    caplog.set_level("DEBUG")
    run(db, mgr, [1], ["netflix"], lambda row: {"lines": ["Sign in", "Enter this code:", "9999 8888"], "words": []})
    assert "9999" not in caplog.text
