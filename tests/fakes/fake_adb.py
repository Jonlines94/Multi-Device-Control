#!/usr/bin/env python3
"""A stand-in for Google's adb (0.27.0 tests). State in $FAKE_ADB_STATE (JSON):
   code: the 6-digit pairing code; tls: {"ip:port": true} wireless-debugging endpoints; classic: [ips with 5555 open];
   paired: bool; log: commands seen; tcpip_ok: bool."""
import json, os, subprocess, sys

S = os.environ["FAKE_ADB_STATE"]
st = json.load(open(S))
a = sys.argv[1:]
st.setdefault("log", []).append(" ".join(a))
serial = None
if a[:1] == ["-s"]:
    serial, a = a[1], a[2:]


def save():
    json.dump(st, open(S, "w"))


def reachable(t):
    ip, port = t.rsplit(":", 1)
    return (port == "5555" and ip in st.get("classic", [])) or st.get("tls", {}).get(t)


cmd = a[0] if a else ""
if cmd == "version":
    print("Android Debug Bridge version 1.0.41\nVersion 37.0.0-fake")
elif cmd == "pair":
    if a[2] == st.get("code"):
        st["paired"] = True
        print(f"Successfully paired to {a[1]} [guid=adb-FAKE]")
    else:
        print("Failed: Unable to start pairing client.\nerror: protocol fault (couldn't read status message): Success")
elif cmd == "connect":
    if st.get("paired") and reachable(a[1]):
        st.setdefault("connected", []).append(a[1])
        print(f"connected to {a[1]}")
    else:
        print(f"failed to connect to {a[1]}")
elif cmd == "get-state":
    if serial in st.get("connected", []) and reachable(serial):
        print("device")
    else:
        print("error: device not found", file=sys.stderr); save(); sys.exit(1)
elif cmd == "tcpip":
    if st.get("tcpip_ok", True) and serial in st.get("connected", []):
        ip = serial.rsplit(":", 1)[0]
        st.setdefault("classic", []).append(st.get("eth_ip", ip))
        print("restarting in TCP mode port: 5555")
    else:
        print("error: closed")
elif cmd == "mdns":
    print("List of discovered mdns services")
elif cmd == "disconnect":
    print("disconnected")
elif cmd == "push":
    st["pushed"] = a[2]
    st["on_tv"] = True
    print(f"{a[1]}: 1 file pushed.")
elif cmd == "forward":
    if a[1] == "--remove":
        print("")
    else:
        st.setdefault("forwards", {})[a[2].split("scrcpy_")[-1]] = int(a[1].split(":")[1])
elif cmd == "shell" and len(a) == 1:
    # a long-lived shell (the typing link): every command line it is given is recorded
    save()
    for line in sys.stdin:
        cur = json.load(open(S))
        cur.setdefault("shell_lines", []).append(line.rstrip("\n"))
        json.dump(cur, open(S, "w"))
    sys.exit(0)
elif cmd == "logcat":
    print("12-21 15:20:01.000  4660  4660 F DEBUG   : pid: 4660, name: main  >>> app_process <<<")
    print("12-21 15:20:01.000  4660  4660 F DEBUG   : signal 6 (SIGABRT), code -1 (SI_QUEUE)")
    print("12-21 15:20:01.000  1000  1000 I SomethingElse: unrelated")
elif cmd == "shell" and a[1:2] == ["getprop"]:
    print({"ro.product.model": "Google TV Streamer", "ro.build.version.release": "14"}.get(a[2], ""))
elif cmd == "shell" and a[1:2] == ["ls"]:
    if st.get("on_tv"):
        print("-rw-rw-rw- 1 shell shell 90788 2026-12-21 15:20 " + a[-1])
    else:
        print(f"ls: {a[-1]}: No such file or directory"); save(); sys.exit(1)
elif cmd == "shell" and any("app_process" in x for x in a):
    a = cmd_parts = " ".join(a).split()
    # a stand-in for scrcpy's server: listens where `adb forward` would and streams raw H.264 to the first client
    import socket
    variant = ("minimal" if "log_level=info" in a else "quoted" if "nohup" in a
               else "framed" if "send_frame_meta=true" in a else "args")
    st.setdefault("variants_tried", []).append(variant)
    if not st.get("on_tv"):
        save(); print("Aborted"); sys.exit(134)          # app_process with a missing class path file
    if "cleanup=true" in a:
        st["on_tv"] = False                             # scrcpy's clean-up removes the file when it ends
    if st.get("scrcpy_fail") or variant in st.get("abort_variants", []):
        save(); print("Aborted"); sys.exit(134)
    scid = next(x.split("=", 1)[1] for x in a if x.startswith("scid="))
    st["scrcpy_args"] = a
    port = st["forwards"][scid]
    save()
    srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", port)); srv.listen(1)
    conn, _ = srv.accept()
    import time as _time
    _time.sleep(float(os.environ.get("FAKE_SCRCPY_DELAY", "0")))   # a real TV's encoder takes a moment to start
    ff = os.environ["FAKE_ADB_FFMPEG"]
    p = subprocess.Popen([ff, "-hide_banner", "-loglevel", "error", "-re", "-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=" + os.environ.get("FAKE_RATE", "30"),
                          "-t", os.environ.get("FAKE_ADB_SECONDS", "2"), "-c:v", "libx264", "-preset", "ultrafast",
                          "-tune", "zerolatency", "-b:v", "8M", "-g", "60", "-f", "h264", "-"], stdout=subprocess.PIPE)
    class Framer:                                   # splits raw H.264 into frames like a real encoder's packets
        def __init__(self):
            self.buf, self.cur, self.vcl = b"", b"", False

        def feed(self, data):
            self.buf += data
            idx, i = [], 0
            while True:
                j = self.buf.find(b"\x00\x00\x01", i)
                if j < 0:
                    break
                idx.append(j - 1 if j > 0 and self.buf[j - 1] == 0 else j)
                i = j + 3
            out = []
            for x, y in zip(idx, idx[1:]):
                nal = self.buf[x:y]
                k = nal.find(b"\x00\x00\x01") + 3
                t = nal[k] & 0x1F
                if t in (1, 5) and (nal[k + 1] & 0x80) and self.vcl:
                    out.append((b"\x00\x00\x00\x01\x65" in self.cur or b"\x00\x00\x01\x65" in self.cur, self.cur))
                    self.cur, self.vcl = b"", False
                elif t not in (1, 5) and self.vcl:
                    out.append((b"\x00\x00\x00\x01\x65" in self.cur or b"\x00\x00\x01\x65" in self.cur, self.cur))
                    self.cur, self.vcl = b"", False
                self.cur += nal
                self.vcl = self.vcl or t in (1, 5)
            if idx:
                self.buf = self.buf[idx[-1]:]
            return out
    framer = Framer() if "send_frame_meta=true" in a and not st.get("framed_unsupported") else None

    def framed(key, data):
        out = b""
        if key:                                     # codec config (SPS/PPS) goes first as its own packet, flagged
            k = data.find(b"\x00\x00\x00\x01\x65") if b"\x00\x00\x00\x01\x65" in data else 0
            if k > 0:
                cfg, data = data[:k], data[k:]
                out += ((1 << 63).to_bytes(8, "big") + len(cfg).to_bytes(4, "big") + cfg)
        return out + (((1 << 62) if key else 0).to_bytes(8, "big") + len(data).to_bytes(4, "big") + data)
    try:
        first = True
        while True:
            b = p.stdout.read(4096)
            if not b:
                break
            if first and os.environ.get("FAKE_FIRST_BYTE_FILE"):
                open(os.environ["FAKE_FIRST_BYTE_FILE"], "w").write(repr(_time.time())); first = False
            if framer is not None:
                b = b"".join(framed(k, d) for k, d in framer.feed(b))
                if not b:
                    continue
            conn.sendall(b)
    except OSError:
        pass
    conn.close(); sys.exit(0)
elif cmd == "exec-out" and a[1] == "screencap":
    save()
    sys.stdout.buffer.write(open(os.environ["FAKE_ADB_PNG"], "rb").read()); sys.exit(0)
elif cmd == "exec-out" and a[1] == "screenrecord":
    save()
    ff = os.environ["FAKE_ADB_FFMPEG"]
    subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=10",
                    "-t", os.environ.get("FAKE_ADB_SECONDS", "2"), "-c:v", "libx264", "-preset", "ultrafast",
                    "-tune", "zerolatency", "-f", "h264", "-"], stdout=sys.stdout.buffer)
    sys.exit(0)
save()
