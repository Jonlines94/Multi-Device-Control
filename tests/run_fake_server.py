"""TEST ONLY: run the real app on port 8799 against the fake pyatv world.
Used to exercise the browser UI without Apple TV hardware. Not a demo mode."""
import os, sys, tempfile
from pathlib import Path
_t = tempfile.mkdtemp(prefix="destiny-fake-")
os.environ.setdefault("ATVFC_DATA_DIR", str(Path(_t) / "data"))
os.environ.setdefault("ATVFC_LOG_DIR", str(Path(_t) / "logs"))
os.environ["ATVFC_PORT"] = "8799"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import fake_pyatv, uvicorn
w = fake_pyatv.install()
w.add("10.48.1.1", "ATV 1", "ID1")
w.add("10.48.1.2", "ATV 2", "ID2")
w.add("10.48.1.3", "ATV 3", "ID3", fail={"remote"})
w.add("10.48.1.9", "New Apple TV", "ID9", paired=False)
# routed devices: reachable by IP, invisible to mDNS (the reference cross-subnet scenario)
w.add("10.48.52.122", "Routed Lounge", "AA:BB:CC:00:52:22", paired=False, mdns=False)
w.add("10.48.52.130", "Routed Cabin", "AA:BB:CC:00:52:30", paired=False, mdns=False, tcp_open={7000, 49160}, companion_port=49160)
w.devices["10.48.1.1"]["focus"] = "Focused"
w.add_interface("Ethernet", "10.48.1.50", 24)
import fake_androidtv
aw = fake_androidtv.install(w)
aw.add("10.48.52.140", "Cabin Google TV", "AA:BB:CC:AD:52:40")                   # routed, unpaired (code A1B2C3)
aw.add("10.48.52.141", "Crew Android TV", "AA:BB:CC:AD:52:41", model="Chromecast with Google TV")
aw.add("10.48.52.199", "Printer, not a TV", "AA:BB:CC:00:00:99", tls_identity=False)   # open ports, no identity
aw.add("10.48.1.60", "Lounge Google TV", "AA:BB:CC:AD:01:60")
aw.mdns.append({"name": "Lounge Google TV", "ip": "10.48.1.60", "port": 6466})
if os.environ.get("ATVFC_FAKE_VAULT"):      # screenshots only: lets the Application accounts page show its 'secure storage available' state
    from app.main import create_app
    from app.services.secrets import WindowsDpapiStore
    from app.services.vault import SecretVault
    from fake_secrets import FakeDpapi
    from app import config
    app = create_app(vault=SecretVault(WindowsDpapiStore(config.DATA_DIR / "fake.dpapi.json", FakeDpapi())))
else:
    from app.main import app
uvicorn.run(app, host="127.0.0.1", port=8799, log_level="warning")
