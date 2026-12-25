"""0.33.0 - Google TV app buttons. The Android TV Remote v2 "launch" opens a LINK, so a bare package name (what most
app ids are) opened nothing. Launch over ADB instead when the Google TV is set up for screen view."""
import re

import pytest

from app.services import google_adb as ga


class R:
    def __init__(self, out=""):
        self.stdout, self.stderr, self.returncode = out, "", 0


@pytest.fixture()
def stub(monkeypatch):
    calls = []
    monkeypatch.setattr(ga, "serial_for", lambda d: "10.0.0.5:5555")

    def installed(packages):
        def run(args, timeout=20, binary=False):
            calls.append(args)
            if "monkey" in args:
                pkg = args[args.index("-p") + 1]
                cat = args[args.index("-c") + 1]
                if pkg in packages and cat.endswith(packages[pkg]):
                    return R("Events injected: 1\n## Network stats: elapsed time=5ms\n")
                return R("** No activities found to run, monkey aborted.")
            if "am" in args:
                return R("Starting: Intent { act=android.intent.action.VIEW }")
            return R()
        monkeypatch.setattr(ga, "run", run)
        return calls
    return installed


DEV = {"id": 1, "provider": "ANDROID_TV", "ip": "10.0.0.5"}


def test_tv_app_launches_by_package(stub):
    calls = stub({"com.netflix.ninja": "LEANBACK_LAUNCHER"})
    ga.launch_app(DEV, "com.netflix.ninja")
    cats = [a[a.index("-c") + 1] for a in calls if "monkey" in a]
    assert cats == ["android.intent.category.LEANBACK_LAUNCHER"]        # TV activity tried first, succeeded


def test_sideloaded_phone_app_falls_back_to_normal_launcher(stub):
    calls = stub({"com.example.phoneapp": "category.LAUNCHER"})
    ga.launch_app(DEV, "com.example.phoneapp")
    cats = [a[a.index("-c") + 1].split(".")[-1] for a in calls if "monkey" in a]
    assert cats == ["LEANBACK_LAUNCHER", "LAUNCHER"]                    # TV one missed, normal one worked


def test_deep_link_uses_am_start(stub):
    calls = stub({})
    ga.launch_app(DEV, "https://play.hbomax.com")
    am = [a for a in calls if "am" in a]
    assert am and "android.intent.action.VIEW" in am[0] and "https://play.hbomax.com" in am[0]
    assert not any("monkey" in a for a in calls)


def test_not_installed_is_explained(stub):
    stub({})                                                           # nothing installed
    with pytest.raises(ga.AdbError, match="NOT INSTALLED"):
        ga.launch_app(DEV, "com.netflix.ninja")


def test_bad_ids_are_refused(stub):
    stub({})
    for bad in ("not a package", "", "no-dot", "com.evil;rm -rf"):
        with pytest.raises(ga.AdbError):
            ga.launch_app(DEV, bad)
    with pytest.raises(ga.AdbError, match="LINK"):
        ga.launch_app(DEV, "https://bad link.com/ x")


def test_package_regex_matches_real_ids():
    for ok in ("com.netflix.ninja", "com.google.android.youtube.tv", "tv.twitch.android.app", "uk.co.bbc.iplayer"):
        assert ga.PACKAGE_RE.fullmatch(ok)
    for no in ("netflix", "com", "", "a b"):
        assert not ga.PACKAGE_RE.fullmatch(no)


# ---- the Android provider routes launches through ADB when the TV is set up for it ----
def test_provider_prefers_adb(monkeypatch):
    import asyncio
    from app.providers import android

    launched = {}
    monkeypatch.setattr(android, "log", android.log)

    class FakeGA:
        AdbError = ga.AdbError
        @staticmethod
        def can_type(dev):
            return True
        @staticmethod
        def launch_app(dev, app_id):
            launched["adb"] = (dev["id"], app_id)

    import app.services.google_adb as real
    monkeypatch.setattr(real, "can_type", FakeGA.can_type)
    monkeypatch.setattr(real, "launch_app", FakeGA.launch_app)

    # a minimal session object with just what launch_app touches
    sess = android.AndroidTVDevice.__new__(android.AndroidTVDevice)
    sess.device_id = 7
    sess.ip = "10.0.0.5"
    remote_called = {"n": 0}
    sess.require = lambda cap, what: None
    async def _call(op, fn, retry=True):
        remote_called["n"] += 1
    sess._call = _call

    asyncio.run(sess.launch_app("com.netflix.ninja"))
    assert launched["adb"] == (7, "com.netflix.ninja") and remote_called["n"] == 0


def test_provider_falls_back_without_adb(monkeypatch):
    import asyncio
    from app.providers import android
    import app.services.google_adb as real
    monkeypatch.setattr(real, "can_type", lambda dev: False)

    sess = android.AndroidTVDevice.__new__(android.AndroidTVDevice)
    sess.device_id = 7
    sess.ip = "10.0.0.5"
    sess.require = lambda cap, what: None
    remote = {"app": None}
    async def _call(op, fn, retry=True):
        class Remote:
            def send_launch_app_command(self, a): remote["app"] = a
        fn(Remote())
    sess._call = _call
    asyncio.run(sess.launch_app("https://play.hbomax.com"))
    assert remote["app"] == "https://play.hbomax.com"
