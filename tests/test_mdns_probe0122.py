"""0.12.2 direct (unicast) mDNS probe: works against a local UDP responder standing in for a device on another subnet."""
import socket
import threading

from zeroconf import DNSIncoming, DNSOutgoing, DNSPointer, DNSService, DNSText

from app.services import mdns_probe

FLAGS = 0x8400
TYPES = ["_airplay._tcp.local.", "_remotepairing._tcp.local."]
INST = {"_airplay._tcp.local.": "Cabin._airplay._tcp.local.", "_remotepairing._tcp.local.": "ABCD._remotepairing._tcp.local."}


def responder(stop, ready, answer=True):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0)); ready.append(s.getsockname()[1]); s.settimeout(0.2)
    while not stop.is_set():
        try:
            data, addr = s.recvfrom(9000)
        except socket.timeout:
            continue
        if not answer:
            continue
        for q in DNSIncoming(data).questions:
            out = DNSOutgoing(FLAGS, False)
            name = q.name
            if name == mdns_probe.META:
                for t in TYPES:
                    out.add_answer_at_time(DNSPointer(name, 12, 1, 120, t), 0)
            elif name in INST:
                out.add_answer_at_time(DNSPointer(name, 12, 1, 120, INST[name]), 0)
            elif name in INST.values():
                if q.type == 33:
                    out.add_answer_at_time(DNSService(name, 33, 1, 120, 0, 0, 7000 if "airplay" in name else 49152, "atv.local."), 0)
                else:
                    out.add_answer_at_time(DNSText(name, 16, 1, 120, b"\x09model=ATV\x06secret"), 0)
            for pkt in out.packets():
                s.sendto(pkt, addr)
    s.close()


def run(answer=True):
    stop, ready = threading.Event(), []
    t = threading.Thread(target=responder, args=(stop, ready, answer), daemon=True); t.start()
    while not ready:
        pass
    try:
        return mdns_probe.probe("127.0.0.1", port=ready[0], wait=0.6)
    finally:
        stop.set(); t.join()


def test_lists_service_types_instances_ports_and_txt_keys_only():
    r = run()
    assert r["answered"] and r["types"] == ["_airplay._tcp", "_remotepairing._tcp"]
    by = {i["type"]: i for i in r["instances"]}
    assert by["_airplay._tcp"]["port"] == 7000 and by["_remotepairing._tcp"]["port"] == 49152
    assert by["_airplay._tcp"]["txt_keys"] == ["model", "secret"]            # keys only, never values
    assert "ATV" not in str(r)


def test_silent_device_is_reported_as_not_answering():
    r = run(answer=False)
    assert r == {"answered": False, "types": [], "instances": []}


def test_txt_key_parser():
    assert mdns_probe._txt_keys(b"\x05a=b=c\x03xyz\x00") == ["a", "xyz"]
