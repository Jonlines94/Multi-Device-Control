"""Release check (0.28.0): the screen reader works on this build machine.

Reads tests/fixtures/signin_netflix.png with this system's engine (Apple Vision on a Mac, RapidOCR on Windows) and
checks the sign-in decision, code and address. Run by the release workflow before PyInstaller.
"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.services import screen_read, signin  # noqa: E402

ok, why = screen_read.available()
print("engine:", screen_read.engine_name(), "available:", ok, why)
if not ok:
    sys.exit(1)
img = (ROOT / "tests" / "fixtures" / "signin_netflix.png").read_bytes()
t = time.time()
lines = screen_read.lines_of(screen_read.read_words(img))
print(f"read {len(lines)} lines in {time.time() - t:.1f} s")
r = signin.classify(lines, {"id": "netflix", "name": "Netflix"})
print("decision:", r["state"], "| url:", r["url"], "| code digits:", len((r["code"] or "").replace(" ", "")))
good = r["state"] == "NEEDS_CODE" and (r["code"] or "").replace(" ", "").replace("-", "") == "84712093" and r["url"] == "netflix.com/tv8"
if not good:
    print("lines:", lines)
sys.exit(0 if good else 1)
