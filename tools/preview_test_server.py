"""LOCAL TEST PREVIEW SOURCE (development tool, not part of the product).

Serves a SIMULATED screen over HTTP so the Fleet Controller picture pipeline can be exercised without hardware:
  GET /snapshot.jpg   one JPEG        GET /stream.mjpg   multipart MJPEG
  GET /scene?n=2      change what the simulated screen shows (like pressing a button on a device)
Every frame carries the words LOCAL TEST SOURCE - SIMULATED. It is NOT a device capture and proves only the
pipeline. Needs Pillow (development only): pip install pillow.   Usage: python tools/preview_test_server.py [port]
"""
import io
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from PIL import Image, ImageDraw

SCENES = [("HOME", (24, 52, 96)), ("SETTINGS", (70, 40, 90)), ("PLAYING", (20, 80, 60)), ("SEARCH", (96, 60, 20))]
STATE = {"scene": 0}
LOCK = threading.Lock()


def render(w=640, h=360):
    name, col = SCENES[STATE["scene"] % len(SCENES)]
    im = Image.new("RGB", (w, h), col)
    d = ImageDraw.Draw(im)
    for i in range(4):
        d.rectangle([30 + i * 150, 120, 150 + i * 150, 220], outline=(235, 235, 235), width=3)
    d.text((30, 30), f"SCENE {STATE['scene'] % len(SCENES) + 1}: {name}", fill=(255, 255, 255))
    d.text((30, 60), time.strftime("%H:%M:%S"), fill=(255, 255, 255))
    d.text((30, h - 30), "LOCAL TEST SOURCE - SIMULATED, NOT A DEVICE CAPTURE", fill=(255, 220, 80))
    b = io.BytesIO()
    im.save(b, "JPEG", quality=80)
    return b.getvalue()


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/scene":
            with LOCK:
                STATE["scene"] = int(parse_qs(u.query).get("n", [STATE["scene"] + 1])[0])
            self.send_response(200); self.end_headers(); self.wfile.write(b"ok"); return
        if u.path == "/snapshot.jpg":
            data = render()
            self.send_response(200); self.send_header("Content-Type", "image/jpeg"); self.send_header("Content-Length", str(len(data)))
            self.end_headers(); self.wfile.write(data); return
        if u.path == "/stream.mjpg":
            self.send_response(200); self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame"); self.end_headers()
            try:
                while True:
                    data = render()
                    self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(data) + data + b"\r\n")
                    time.sleep(0.2)
            except OSError:
                return
        self.send_response(404); self.end_headers()


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
