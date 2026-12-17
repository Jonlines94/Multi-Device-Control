"""0.14.0 in-app updater: version logic, release parsing, checksum safety, API wiring. No network is used."""
import asyncio
import hashlib

import httpx
import pytest

from app import config
from app.services import updater as up


def test_version_compare():
    assert up.parse_version("v0.14.1") == (0, 14, 1)
    assert up.parse_version("1.0") == (1, 0, 0)
    assert up.parse_version("0.14.1-beta") is None
    assert up.is_newer("v0.14.1", "0.14.0")
    assert up.is_newer("0.15", "0.14.9")
    assert not up.is_newer("0.14.0", "0.14.0")
    assert not up.is_newer("0.13.9", "0.14.0")
    assert not up.is_newer("garbage", "0.14.0")


def _release(tag="v9.9.9", sha=True, **kw):
    assets = [{"name": f"StreamingDeviceFleetController-Setup-{tag[1:]}.exe", "size": 10,
               "browser_download_url": "https://example.invalid/setup.exe"}]
    if sha:
        assets.append({"name": assets[0]["name"] + ".sha256", "browser_download_url": "https://example.invalid/setup.sha"})
    return {"tag_name": tag, "body": "notes", "assets": assets, "html_url": "https://example.invalid/r", **kw}


def test_parse_release_requires_installer_and_checksum():
    assert up.Updater._parse_release(_release())["version"] == "9.9.9"
    assert up.Updater._parse_release(_release(sha=False)) is None
    assert up.Updater._parse_release(_release(prerelease=True)) is None
    assert up.Updater._parse_release(_release(draft=True)) is None
    assert up.Updater._parse_release(_release(tag="nightly")) is None


def _patch_transport(monkeypatch, handler):
    real = httpx.AsyncClient

    def factory(*a, **kw):
        kw["transport"] = httpx.MockTransport(handler)
        return real(*a, **kw)
    monkeypatch.setattr(up.httpx, "AsyncClient", factory)


def test_check_offers_newer_release(monkeypatch):
    _patch_transport(monkeypatch, lambda req: httpx.Response(200, json=_release("v99.0.0")))
    u = up.Updater(repo="x/y", current="0.14.0")
    u.enabled = True
    res = asyncio.run(u.check())
    assert res["state"] == "AVAILABLE" and res["available"] and res["latest"] == "99.0.0"


def test_check_same_version_is_up_to_date(monkeypatch):
    _patch_transport(monkeypatch, lambda req: httpx.Response(200, json=_release("v0.14.0")))
    u = up.Updater(repo="x/y", current="0.14.0")
    u.enabled = True
    assert asyncio.run(u.check())["state"] == "UP_TO_DATE"


def test_check_offline_is_a_soft_error(monkeypatch):
    def boom(req):
        raise httpx.ConnectError("offline")
    _patch_transport(monkeypatch, boom)
    u = up.Updater(repo="x/y", current="0.14.0")
    u.enabled = True
    res = asyncio.run(u.check())
    assert res["state"] == "ERROR" and not res["available"]


def test_install_refused_on_source_install():
    u = up.Updater(repo="x/y", current="0.14.0")
    with pytest.raises(up.UpdateError) as e:
        asyncio.run(u.install())
    assert e.value.code == "NOT_PACKAGED"


def test_download_rejects_bad_checksum(monkeypatch, tmp_path):
    payload = b"installer-bytes"
    monkeypatch.setattr(up.tempfile, "gettempdir", lambda: str(tmp_path))

    def handler(req):
        if str(req.url).endswith(".sha"):
            return httpx.Response(200, text="0" * 64 + "  setup.exe")
        return httpx.Response(200, content=payload)
    _patch_transport(monkeypatch, handler)
    u = up.Updater(repo="x/y", current="0.14.0")
    lt = {"exe_name": "setup.exe", "exe_url": "https://example.invalid/setup.exe", "exe_size": len(payload),
          "sha_url": "https://example.invalid/setup.sha"}
    with pytest.raises(up.UpdateError) as e:
        asyncio.run(u._download(lt))
    assert e.value.code == "CHECKSUM_MISMATCH"
    assert not (tmp_path / "SDFC-update" / "setup.exe").exists()


def test_download_accepts_good_checksum(monkeypatch, tmp_path):
    payload = b"installer-bytes"
    monkeypatch.setattr(up.tempfile, "gettempdir", lambda: str(tmp_path))
    good = hashlib.sha256(payload).hexdigest()

    def handler(req):
        if str(req.url).endswith(".sha"):
            return httpx.Response(200, text=f"{good}  setup.exe")
        return httpx.Response(200, content=payload)
    _patch_transport(monkeypatch, handler)
    u = up.Updater(repo="x/y", current="0.14.0")
    lt = {"exe_name": "setup.exe", "exe_url": "https://example.invalid/setup.exe", "exe_size": len(payload),
          "sha_url": "https://example.invalid/setup.sha"}
    path = asyncio.run(u._download(lt))
    assert path.read_bytes() == payload


def test_update_endpoints(env):
    c = env.client
    r = c.get("/api/update")
    assert r.status_code == 200 and r.json()["current"] == config.PROJECT_VERSION
    assert r.json()["can_install"] is False
    assert c.post("/api/update/install", headers={"X-ATVFC-Request": "0"}).status_code == 403   # CSRF guard
    r = c.post("/api/update/install")
    assert r.status_code == 409 and r.json()["code"] == "NOT_PACKAGED"
