# How onboarding works across routed networks

Apple TVs normally announce themselves with **mDNS / Bonjour**: multicast UDP 5353, which routers do
not forward by default. On a network where the Apple TVs and the controller sit on different routed
networks, automatic discovery therefore finds nothing even though everything else works.

This product does not assume anything about that: not which VLAN, which router or firewall, whether an
mDNS gateway exists, or whether multicast crosses. It uses ordinary **unicast** traffic (which routers
do forward) in a fixed order and tells you which step worked.

## What the application sends

| Traffic | To | Purpose |
|---|---|---|
| ICMP echo (OS `ping`) | an address you entered/saved | is it there |
| TCP connect to **7000** (AirPlay) | each address in an IP / range scan | is something listening |
| `GET http://<ip>:7000/info` | addresses where 7000 answered | **identify** the device: name, model, device ID (MAC), tvOS build |
| Unicast mDNS query (UDP 5353 *to that address*) | one address | pyatv "targeted discovery" (full service list) |
| TCP connect to candidate Companion ports (49152-49215) | one address, only when pairing/connecting | find the Companion port |
| Multicast mDNS | local network | only for SCAN NETWORK, and as an optional last check |

Nothing is sent to an address you did not enter, save, or include in a range.

## The ladder: how a device is identified

For an address, in order (`app/services/apple_tv.py`, `app/services/onboarding.py`):

1. **Targeted unicast mDNS** (`pyatv.scan(hosts=[ip])`). If the Apple TV answers, pyatv returns its
   complete services and everything works exactly as on a flat network. Method shown: *Direct query to the IP*.
2. **Saved services.** If the device was seen before, its non-secret service data is cached in SQLite
   (IP, identifier, name, model, tvOS, protocols, service ports, last successful connection, method).
   The application rebuilds the pyatv configuration from that cache.
3. **IP identification.** If neither answers, the AirPlay `/info` request identifies the Apple TV
   (an AirPlay speaker or a printer is recognised and rejected). Method shown: *IP address check (no mDNS)*.
   The device ID from `/info` becomes the identifier.
4. From 2 or 3 the application builds a pyatv configuration with **`pyatv.conf.AppleTV` +
   `pyatv.conf.ManualService`** - pyatv's supported way to describe a device without mDNS - and
   uses the normal `pyatv.pair` / `pyatv.connect` calls with it. No unsupported direct-connect is invented.

If the device identifier on a later contact does not match the saved one (the IP was reassigned),
the saved configuration is **not** used and the console logs that the address now belongs to a different device, so a command is never sent to the wrong Apple TV.

### The Companion port

mDNS is also how the Companion port is normally learned, and Apple TVs choose it dynamically. So it
is **never hard-coded**. When pairing/connecting through a manual configuration, the application tries
the *open* ports in 49152-49215 (the stage-1 scan itself only probes 7000, because Windows hosts answer on
49152 for unrelated reasons), 8 seconds each when more than one is open, and **caches the one that
works** (also used to recognise the device again later). If the cached port stops working (tvOS
changed it) it searches again automatically.

### Staying "online"

The periodic status check first asks every fleet address by unicast mDNS, then TCP-checks the saved
service ports of any that did not answer. A routed Apple TV that never answers mDNS therefore shows
**ONLINE** (method: Saved service information) instead of falling off the list.

## The four states

| State | Meaning | Evidence |
|---|---|---|
| NETWORK REACHABLE | this computer can talk to the address | ping or TCP answers |
| APPLE TV IDENTIFIED | it is an Apple TV, we know which one | `/info` or an mDNS answer |
| APPLE TV PAIRED | Companion credentials are stored | pyatv storage has them (never shown) |
| APPLE TV CONTROLLABLE | a control connection actually succeeded | last connect test / command |

## Using it for the reference case

Controller `10.48.10.156`, Apple TV `10.48.52.122` on another routed network, ICMP and TCP 7000/49152/49153
reachable, normal discovery finds nothing:

- **ADD BY IP `10.48.52.122`** -> CHECKING DEVICE... -> `/info` answers -> **APPLE TV FOUND (IP address check)**.
  NETWORK CHECK shows IP REACHABILITY pass, APPLE TV IDENTITY pass, TARGETED DISCOVERY fail, BONJOUR
  DISCOVERY unavailable, with the cause "reachable and recognised, but its mDNS advertisements are not
  visible from this network" and what to try (nothing is required to use it by IP; or allow UDP 5353 /
  mDNS forwarding if you want it to appear in automatic discovery).
- **SCAN IP RANGE `10.48.52.1 - 10.48.52.254`** (or save `10.48.52.0/24` under ADVANCED NETWORKS) finds it the same way.
- **PAIR** tries the open Companion candidates (49153 here) and stores the working one.

None of these addresses or VLAN numbers are coded anywhere; they are only used in the tests as data.

## What the network needs to allow

Only what any control would need: ICMP (optional, used for diagnosis), TCP **7000** and the Apple TV's
Companion port (dynamic, 49152-49215 range) **from the controller to the Apple TV**. mDNS forwarding is optional.
The firewall rule is "controller -> Apple TV, TCP", not a specific port number.

## Scan engine limits

Probe concurrency defaults to 128 (adjustable in SETTINGS; hard cap 256, because Windows `select()`
event loops fail above 512 sockets); per-address wait 0.8 s; `/info` identification 24 at a time; pyatv
scans of the survivors in batches of 24, 3 at a time; at most 3 scans run at once; a scan is capped at
65,536 addresses and can be cancelled at any point; the GUI polls progress and never blocks.

## Limitations and assumptions to confirm on real hardware

1. **Not yet tested on a physical Apple TV.** The behaviour above was exercised against a simulated
   pyatv and simulated network (`tests/fake_pyatv.py`).
2. **Assumption A:** `GET :7000/info` returns an unauthenticated binary plist with `name`, `model`,
   `deviceID`, `osBuildVersion` on current tvOS. If a tvOS version restricts it, the device is still
   shown as *reachable* but not identified, and the diagnosis says so.
3. **Assumption B:** pyatv will pair/connect with a `ManualService` Companion configuration and match
   stored credentials by identifier. The code follows pyatv 0.18.0's API, but this is the first thing to check
   on hardware (use DIAGNOSTICS -> NETWORK CHECK + CONNECT TEST).
4. IPv4 only (pyatv limitation). IPv6 addresses are rejected with an explanation.
5. A device that never answers mDNS cannot supply its Companion identifier (`rpmrtid`); the AirPlay
   device ID is used instead.
6. ICMP can be blocked while everything else works; if TCP answers, IP REACHABILITY still passes and its detail notes "no ICMP reply".
