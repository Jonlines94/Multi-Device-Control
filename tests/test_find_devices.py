"""FIND DEVICES: Apple TV + Google/Android TV together, and the managed-fleet filter
(DISCOVERED / MANAGED / PAIRED / CONNECTED are different facts)."""
import time

from test_android import MAC, add_tv, pair, tv
from conftest import add_to_fleet

NET = "10.48.52.0/24"


def wait_job(client, job_id, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"/api/scan/{job_id}").json()["job"]
        if j["state"] != "running":
            return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def find(env, **body):
    r = env.client.post("/api/find", json=body)
    assert r.status_code == 200, r.text
    return wait_job(env.client, r.json()["job"]["id"])


def scan_net(env):
    n = env.client.post("/api/networks", json={"name": "Guest", "cidr": NET}).json()
    nid = (n.get("network") or n)["id"]
    return find(env, network_ids=[nid])


def routed_apple(env, ip="10.48.52.21", name="Cabin Apple", ident="APL1"):
    return env.world.add(ip, name, ident, paired=False, mdns=False, tcp_open={7000, 49160}, companion_port=49160)


def by_ip(job):
    return {c["ip"]: c for c in job["found"]}


def test_scan_finds_both_platforms_and_identifies_by_protocol(env):
    routed_apple(env)
    tv(env, "10.48.52.22", mac=MAC, name="Cabin Google")
    tv(env, "10.48.52.99", mac="AA:BB:CC:00:00:99", name="Not a TV", tls_identity=False)   # open ports only
    j = scan_net(env)
    found = by_ip(j)
    assert set(found) == {"10.48.52.21", "10.48.52.22"}              # the port-only device is NOT listed
    assert found["10.48.52.21"]["provider"] == "APPLE_TV"
    g = found["10.48.52.22"]
    assert g["provider"] == "ANDROID_TV" and g["identifier"] == MAC and g["name"] == "Cabin Google"
    assert g["platform_label"] == "Google TV / Android TV"
    assert j["counts"] == {"total": 2, "managed": 0, "new": 2}


def test_managed_devices_are_flagged_and_counted(env):
    routed_apple(env)
    tv(env, "10.48.52.22", mac=MAC)
    a = add_to_fleet(env, "10.48.52.21")
    g = add_tv(env, "10.48.52.22", paired=False)
    j = scan_net(env)
    found = by_ip(j)
    assert all(c["managed"] and c["in_fleet"] for c in found.values())
    assert found["10.48.52.21"]["device_id"] == a["id"] and found["10.48.52.22"]["device_id"] == g["id"]
    assert j["counts"] == {"total": 2, "managed": 2, "new": 0}
    # managed is not paired and not connected - these are separate facts
    assert found["10.48.52.22"]["managed_paired"] is False and found["10.48.52.22"]["paired"] is False


def test_pairing_credential_alone_does_not_hide_a_device(env):
    tv(env, "10.48.52.22", mac=MAC)
    pair(env, "10.48.52.22")                     # a credential now exists, but the device is not in the fleet
    j = scan_net(env)
    c = by_ip(j)["10.48.52.22"]
    assert c["paired"] is True and c["managed"] is False
    assert j["counts"]["new"] == 1 and j["counts"]["managed"] == 0


def test_device_that_changed_ip_is_still_managed_and_the_row_follows_it(env):
    tv(env, "10.48.52.22", mac=MAC)
    g = add_tv(env, "10.48.52.22", paired=False)
    env.aw.devices.pop("10.48.52.22")
    tv(env, "10.48.52.150", mac=MAC)             # DHCP moved it
    j = scan_net(env)
    c = by_ip(j)["10.48.52.150"]
    assert c["managed"] and c["device_id"] == g["id"]
    assert j["counts"]["new"] == 0
    assert env.db.get_device(g["id"])["ip"] == "10.48.52.150"


def test_a_different_device_on_a_managed_address_is_new(env):
    tv(env, "10.48.52.22", mac=MAC)
    add_tv(env, "10.48.52.22", paired=False)
    env.aw.devices.pop("10.48.52.22")
    tv(env, "10.48.52.22", mac="AA:BB:CC:99:99:99", name="Other TV")      # address reused by another device
    c = by_ip(scan_net(env))["10.48.52.22"]
    assert c["managed"] is False and c["identifier"] == "AA:BB:CC:99:99:99"


def test_local_mdns_finds_android_tv_too(env):
    tv(env, "10.48.52.22", mac=MAC, name="Lounge TV")
    env.aw.mdns.append({"name": "Lounge TV", "ip": "10.48.52.22", "port": 6466})
    j = find(env)
    c = by_ip(j)["10.48.52.22"]
    assert c["provider"] == "ANDROID_TV" and "mdns" in c["sources"] and c["identifier"] == MAC
    mdns = next(s for s in j["strategies"] if s["key"] == "local_mdns")
    assert mdns["found"] >= 1


def test_known_android_devices_checked_by_find(env):
    tv(env, "10.48.52.22", mac=MAC)
    g = add_tv(env, "10.48.52.22", paired=False)
    j = find(env)
    c = by_ip(j)["10.48.52.22"]
    assert c["provider"] == "ANDROID_TV" and c["managed"] and "cached" in c["sources"] and c["device_id"] == g["id"]
