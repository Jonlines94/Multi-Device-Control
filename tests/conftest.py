import os
import sys
import tempfile
from pathlib import Path

# Isolated data/log dirs MUST be set before the app is imported (config reads them at import).
_TMP = tempfile.mkdtemp(prefix="destiny-test-")
os.environ["ATVFC_DATA_DIR"] = str(Path(_TMP) / "data")
os.environ["ATVFC_LOG_DIR"] = str(Path(_TMP) / "logs")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pytest  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import fake_pyatv  # noqa: E402
from app import config  # noqa: E402
from app.api import netflix as netflix_api  # noqa: E402
from app.database.db import Database  # noqa: E402
from app.main import create_app  # noqa: E402
from app.services import events  # noqa: E402
from app.services.apple_tv import AppleTVManager  # noqa: E402

H = {"X-ATVFC-Request": "1"}


@pytest.fixture()
def world():
    return fake_pyatv.install()


@pytest.fixture()
def awworld(world):
    """The fake Android TV world (installed on top of the fake Apple world)."""
    import fake_androidtv
    return fake_androidtv.install(world)



@pytest.fixture()
def env(world, awworld):
    """A fresh app + DB + manager wired to the fake pyatv and the fake Android TV world."""
    import shutil
    for f in config.DATA_DIR.glob("*"):
        shutil.rmtree(f, ignore_errors=True) if f.is_dir() else f.unlink()
    netflix_api._tests.clear()
    events.console._buf.clear()
    db = Database()
    manager = AppleTVManager(strict_pairing=True, scan_timeout=1, connect_timeout=3, op_timeout=3)
    manager.dispatcher.timeout = 2.0
    from app.services.secrets import WindowsDpapiStore
    from app.services.vault import SecretVault
    from fake_secrets import FakeDpapi
    vault = SecretVault(WindowsDpapiStore(config.DATA_DIR / "test.dpapi.json", FakeDpapi()))
    app = create_app(manager=manager, db=db, background=False, vault=vault)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        client.headers.update(H)
        yield type("Env", (), {"client": client, "world": world, "aw": awworld, "db": db, "manager": manager, "app": app, "vault": vault})


def add_to_fleet(env, ip, room=None, group="GUEST"):
    r = env.client.post("/api/devices", json={"ip": ip, "room_name": room, "group": group})
    assert r.status_code == 200, r.text
    return r.json()["device"]
