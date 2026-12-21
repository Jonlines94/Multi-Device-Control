"""0.25.0 UDP / RTP multicast screen source (IPTV encoder-modulators such as the ZeeVee HDb2880i send each input as
an MPEG transport stream over UDP, multicast or unicast, ~20 Mbps for 1080 MPEG-2)."""
import shutil
import subprocess
import time

import pytest

from app.services import network_video as nv
from test_screensource0120 import S, dev, put

FF = shutil.which("ffmpeg")


# ------------------------------------------------------------------------------------ address ---- #
def test_vlc_style_address_is_normalised_and_card_kept():
    assert nv.validate_address("UDP", "udp://@239.1.1.1:5000") == "udp://239.1.1.1:5000"
    assert nv.validate_address("UDP", "udp://239.1.1.1:5000?localaddr=10.48.10.5") == "udp://239.1.1.1:5000?localaddr=10.48.10.5"
    assert nv.validate_address("UDP", "rtp://239.2.2.2:6000") == "rtp://239.2.2.2:6000"
    assert nv.validate_address("UDP", "udp://10.48.10.20:1234") == "udp://10.48.10.20:1234"         # unicast too


@pytest.mark.parametrize("bad,why", [
    ("udp://239.1.1.1", "PORT"), ("udp://encoder.local:5000", "IP ADDRESS"), ("udp://224.0.0.5:5000", "RESERVED"),
    ("udp://[ff02::1]:5000", "IPV4"), ("udp://239.1.1.1:5000?pkt_size=1&f=file:/etc/passwd", "NOT ALLOWED"),
    ("udp://239.1.1.1:5000?localaddr=eth0", "NETWORK CARD"), ("http://239.1.1.1:5000", "UDP://"),
])
def test_bad_udp_addresses_are_refused(bad, why):
    with pytest.raises(nv.SourceError) as e:
        nv.validate_address("UDP", bad)
    assert why in str(e.value).upper()


def test_ffmpeg_opens_it_with_buffering_timeout_and_first_video_only():
    url = nv.udp_input_url("udp://239.1.1.1:5000?localaddr=10.0.0.2")
    assert "localaddr=10.0.0.2" in url and "timeout=8000000" in url and "overrun_nonfatal=1" in url
    assert "buffer_size=4096" in nv.udp_input_url("udp://239.1.1.1:5000?buffer_size=4096")       # given values win
    cmd = nv.ffmpeg_command("ffmpeg", "UDP", "udp://239.1.1.1:5000", 4, 640)
    assert cmd[cmd.index("-map") + 1] == "0:v:0" and any(a.startswith("yadif=deint=interlaced") for a in cmd)
    assert "file" not in cmd[cmd.index("-protocol_whitelist") + 1].split(",")


def test_udp_never_carries_credentials_and_errors_are_explained():
    assert "UDP" in nv.FFMPEG_TYPES and "ZeeVee" in nv.TYPE_LABELS["UDP"]
    msg = nv.explain_ffmpeg_error("UDP", "Error opening input files: Input/output error", "udp://239.1.1.1:5000")
    assert "NOTHING ARRIVED ON udp://239.1.1.1:5000" in msg and "IGMP" in msg and "FIREWALL" in msg
    assert "NETWORK CARD" in nv.explain_ffmpeg_error("UDP", "bind: Cannot assign requested address")
    assert nv.explain_ffmpeg_error("RTSP", "Input/output error") == ""


def test_api_offers_the_type_its_label_and_this_computers_cards(env):
    a = dev(env)
    r = put(env, a, source_type="UDP", address="udp://@239.1.1.1:5000", fps=2)
    assert r.status_code == 200, r.text
    g = env.client.get(f"{S}/{a['id']}").json()
    assert g["source"]["address"] == "udp://239.1.1.1:5000" and "UDP" in g["types"]
    assert g["type_labels"]["UDP"].startswith("UDP / RTP") and isinstance(g["interfaces"], list)


# --------------------------------------------------------------------- real stream end to end ---- #
@pytest.mark.skipif(not FF, reason="ffmpeg not installed")
def test_an_encoder_style_mpeg2_udp_stream_reaches_the_wall(env):
    port = 5300 + int(time.time()) % 200
    sender = subprocess.Popen([FF, "-hide_banner", "-loglevel", "error", "-re", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=25",
                               "-c:v", "mpeg2video", "-b:v", "8M", "-g", "16", "-f", "mpegts", f"udp://127.0.0.1:{port}?pkt_size=1316"])
    try:
        a = dev(env)
        assert put(env, a, source_type="UDP", address=f"udp://@127.0.0.1:{port}", fps=3).status_code == 200
        r = env.client.post(f"{S}/{a['id']}/test").json()["result"]
        assert r["status"] == "FRAME_RECEIVED", r
        assert r["resolution"].startswith("320x") and r["first_frame_ms"] < 8000
    finally:
        sender.kill(); sender.wait(5)


@pytest.mark.skipif(not FF, reason="ffmpeg not installed")
def test_a_silent_address_says_what_to_check(env):
    a = dev(env)
    assert put(env, a, source_type="UDP", address="udp://127.0.0.1:5999", fps=2).status_code == 200
    r = env.client.post(f"{S}/{a['id']}/test").json()["result"]
    assert r["status"] != "FRAME_RECEIVED" and "NOTHING ARRIVED" in r["detail"]
