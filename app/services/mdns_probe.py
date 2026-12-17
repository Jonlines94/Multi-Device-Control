"""Unicast mDNS probe: ask ONE device, directly, which Bonjour services it advertises.

Multicast Bonjour browsing only sees the local subnet. On a yacht (guest / crew / AV VLANs) the controller is usually on
a different subnet from the Apple TV, so the multicast browse finds nothing even though the device is reachable. Apple
devices also answer a DNS-SD query sent straight to their UDP port 5353 from an ordinary (non-5353) source port, which
works across subnets, so that is what this does (the same trick pyatv's unicast scan uses). It asks first for
`_services._dns-sd._udp.local.` (the list of every service TYPE the device advertises), then for the instances, ports and
TXT KEY NAMES of each type. TXT values are never returned.
"""
from __future__ import annotations

import socket
import time
from typing import Any, Dict, List, Optional

from zeroconf import DNSIncoming, DNSOutgoing, DNSQuestion

PTR, TXT, SRV = 12, 16, 33
META = "_services._dns-sd._udp.local."
CLASS_IN = 1


def _ask(sock: socket.socket, ip: str, port: int, questions: List[tuple]) -> None:
    out = DNSOutgoing(0)
    for name, qtype in questions:
        out.add_question(DNSQuestion(name, qtype, CLASS_IN))
    for pkt in out.packets():
        sock.sendto(pkt, (ip, port))


def _listen(sock: socket.socket, seconds: float) -> List[Any]:
    recs: List[Any] = []
    end = time.monotonic() + seconds
    while True:
        left = end - time.monotonic()
        if left <= 0:
            break
        sock.settimeout(left)
        try:
            data, _addr = sock.recvfrom(9000)
        except (socket.timeout, OSError):
            break
        try:
            recs.extend(DNSIncoming(data).answers())
        except Exception:  # noqa: BLE001  (a malformed packet is not an error for a diagnostic)
            continue
    return recs


def probe(ip: str, port: int = 5353, wait: float = 2.0) -> Dict[str, Any]:
    """Returns {answered, types, instances:[{type,name,port,txt_keys}]}."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind(("", 0))
        _ask(sock, ip, port, [(META, PTR)])
        meta = _listen(sock, wait)
        types = sorted({r.alias for r in meta if getattr(r, "key", "") == META and hasattr(r, "alias")})
        if not types:
            return {"answered": bool(meta), "types": [], "instances": []}
        _ask(sock, ip, port, [(t, PTR) for t in types])
        ptrs = _listen(sock, wait)
        inst: Dict[str, Dict[str, Any]] = {}
        for r in ptrs:
            if hasattr(r, "alias") and r.key in {t.lower() for t in types} | set(types):
                inst[r.alias] = {"type": r.name, "name": r.alias, "port": None, "txt_keys": []}
        if inst:
            _ask(sock, ip, port, [(n, q) for n in inst for q in (SRV, TXT)])
            for r in _listen(sock, wait):
                d = inst.get(getattr(r, "name", ""))
                if d is None:
                    continue
                if hasattr(r, "port"):
                    d["port"] = r.port
                elif hasattr(r, "text"):
                    d["txt_keys"] = sorted(_txt_keys(r.text))
        return {"answered": True, "types": [t.replace(".local.", "") for t in types],
                "instances": [{**v, "type": v["type"].replace(".local.", ""), "name": v["name"].split("._")[0]} for v in inst.values()]}
    finally:
        sock.close()


def _txt_keys(text: Optional[bytes]) -> List[str]:
    keys, i, text = [], 0, text or b""
    while i < len(text):
        n = text[i]
        item = text[i + 1:i + 1 + n]
        if item:
            keys.append(item.split(b"=", 1)[0].decode("utf-8", "replace"))
        i += 1 + n
    return keys
