# Discovery pipeline (0.10.1)

Status: **IMPLEMENTED — REQUIRES REAL NETWORK VALIDATION.** Everything below is tested against simulated devices only.

Discovery is four separate stages. A device must not disappear because one technique failed, so each stage records
what it saw and nothing later depends on a stage that is only informational.

```
CONFIGURED NETWORK -> ENUMERATE ADDRESSES -> PROBE CANDIDATES -> IDENTIFY PROTOCOL -> MATCH FLEET -> SHOW RESULT
   (stage 1)             (stage 1)             (stage 2)           (stage 3)          (stage 4)
```

All code is in `app/services/identify.py` (`IdentifyEngine`). The same engine serves the network scanner, ADD BY IP,
ADD DEVICE, known-device refresh, commissioning checks and TEST IP, through `identify_device(ip)` and `scan(hosts)`.
There is no second detection implementation.

## 1. Network scanning

* The configured CIDR is used exactly as written (/24, /23, /22 …). Usable host addresses are enumerated from the
  mask (network and broadcast addresses are excluded for masks shorter than /31). Nothing assumes /24.
* **Every usable address is tested.** Each one gets a record, even if it never answers.
* Networks over **1,024 addresses** (`network.MAX_AUTO_HOSTS`) are never scanned silently. FIND DEVICES skips them
  ("too large for automatic scanning") unless you select that network explicitly, and an explicit scan needs a
  confirmation (HTTP 409 `CONFIRM_LARGE_SCAN`; the UI shows a dialog with the address count and an estimate).
* Several networks are scanned **one unit each**: SCAN (one network) and SCAN ALL (all enabled networks). Counts and
  summaries are kept per network and also combined; a device is attributed to the network it was found in.
* Interface detection (Settings/Discovery → networks, "Detected on this computer") ignores loopback, link-local
  (APIPA 169.254/16) and adapters without an IPv4 address, and marks VPN, VM, Docker, WSL and Hyper-V adapters as
  unsuitable so they are never added automatically. (Unchanged in 0.10.1; reviewed.)

## 2. Candidate detection (fast probe)

* Ports probed on every address: **7000** (AirPlay), **49152, 49153** (Apple dynamic Companion/MRP), **6466**
  (Android TV Remote), **6467** (Android TV pairing). Saved service ports of a known device are added for refresh.
* Pass 1: all ports of all addresses, concurrently, with a short bounded timeout (`scan_timeout_ms`, floor 1.0 s).
  Port states: OPEN, CLOSED (refused – the host is up), TIMEOUT (filtered/silent), UNREACHABLE, ERROR.
* Pass 2: addresses that were **completely silent** get one retry with twice the timeout (at least 2 s). Hosts that
  answer in pass 1 never wait for it.
* **Ping is diagnostic only.** It runs for candidates and during the silent-address pass (never before probing), and its result (PASS/FAIL/UNAVAILABLE) is recorded, but it never
  gates probing, identification or classification. ICMP FAIL + service success stays a candidate.
* A host is a *candidate* when a probe port is OPEN. 7000, 6466 and 6467 are *strong* evidence. 49152/49153 are
  *weak*, because many non-streaming systems use that dynamic range; a host with only weak ports is still examined
  but is never classified from the port.

## 3. Device identification

A port is never enough. Classification needs protocol evidence.

### Apple TV
1. **AirPlay `/info`** on port 7000 (HTTP, short timeout, one retry on a transient failure). It reports model, name,
   device ID. Models that are HomePod / AirPort / music-only devices are excluded.
2. **pyatv targeted unicast scan** of the host (batched, a few hosts per scan). This finds Companion, MRP, AirPlay and
   the stable identifier without needing multicast. pyatv cannot tell "timed out" from "nothing answered"; the report
   says which it can prove.
3. If `/info` says Apple TV but pyatv returns no services, the AirPlay description is used (`describe_identified`).
4. Single-address flows (ADD BY IP, TEST IP) additionally ask pyatv over unicast Bonjour when no Apple port is open.
   Subnet scans do not do this by default (it is slow); `unicast_sweep` exists for engineering.

### Android / Google TV (rewritten in 0.10.2)
An Android TV Remote v2 device is recognised from **protocol evidence**, in a confidence model. It is decided separately
from *which* device it is (identity) and from whether it is paired.

Evidence gathered (all read-only; only a TLS handshake, nothing is sent over it - never a pairing request, PIN or protocol message):
* TLS handshake on **6467** (the pairing service) and on **6466** (the remote service), with the controller's probe client certificate.
* The library's own read of the 6467 certificate (`async_get_name_and_mac`).
* Whether the server certificate follows the `atvremote/...` common-name convention that the library documents.
* A MAC-style identity at the end of that common name, when there is one.

| Level | Meaning | Becomes |
|---|---|---|
| `ANDROID_TV_CONFIRMED` | TLS handshake + `atvremote` certificate + MAC-style identity | listed as **Google TV / Android TV** |
| `ANDROID_TV_HIGH_CONFIDENCE` | TLS handshake + (`atvremote` certificate, or TLS on **both** 6466 and 6467, or a MAC identity) but no MAC | listed as Google TV / Android TV, *identity pending*, **Pair** offered |
| `ANDROID_TV_CANDIDATE` | open port(s), but no TLS handshake, or only one TLS endpoint with nothing marking it as Remote v2 | **Unknown candidate** (engineering view). Never listed, never pairable |
| `UNKNOWN_HOST` | nothing relevant answered | unknown / no response |

Behaviour by port: only 6466 open - HIGH if its certificate has the `atvremote` convention, otherwise CANDIDATE. Only 6467 open - the
same. Both open - HIGH if both complete TLS (even without the convention), CONFIRMED when the convention and a MAC are present.
Open but no TLS - CANDIDATE. TLS succeeds but the certificate has no IP/SAN - irrelevant, the level is unchanged.

**The certificate's address is not used.** The address being connected to is the network address. Whether the certificate
contains that address, another address or none says nothing about whether the endpoint speaks Remote v2, and the library
itself never reads it. (The 0.10.1 message "the certificate carried no usable device address" was about the **last common-name
segment not looking like a MAC**, which our own code required; see `docs/ANDROID_IDENTIFICATION.md`.)

Safe protocol check on an unpaired device: the pairing protocol (6467) cannot be exchanged any further without starting a
pairing, which makes the television display a code - so discovery stops at the TLS handshake and reports that honestly.

### Classification
`APPLE_TV`, `GOOGLE_TV` (Android TV Remote v2 at HIGH or CONFIRMED confidence), `UNKNOWN_HOST` (answers, supported-looking port or none, but not identified),
`NO_RESPONSE` (nothing answered), `NOT_CHECKED` (scan cancelled first).

## 4. Fleet matching

`fleet.match_managed_ex` returns the managed row and the method: **STABLE_ID**, **IP** or **NONE**.

* The stable identifier wins. IP is only a fallback for devices that expose no identifier.
* If a managed device is found at a **new address** (same stable ID), `apply_findings` updates its address and writes
  an audit entry `device_ip_updated`. It does nothing if the old address still answers, or if the same ID answers at
  several addresses. It never moves a device onto an address another fleet row holds (audit entry `device_ip_conflict`).
  No duplicate is created.
* The same ID at two addresses in one scan lists the first and marks the second `DUPLICATE_STABLE_ID`.
* Managed devices are hidden from the default results (reason `ALREADY_MANAGED`); SHOW MANAGED DEVICES reveals them.
  A managed device is counted in the summary so it is never mistaken for a discovery failure.
* **Known-device refresh does not depend on rediscovery.** It calls `identify_device(deep=False)` straight at the saved
  address and saved service ports (no pyatv, no scan). A different device answering there is reported as a miss.

## 5. reason_not_shown

Every record that is not in the normal results has a reason: `ALREADY_MANAGED`, `NO_SUPPORTED_PROTOCOL`,
`ALL_PROBES_TIMEOUT`, `PROVIDER_IDENTIFICATION_FAILED`, `HOST_UNREACHABLE`, `SCAN_CANCELLED`, `INVALID_ADDRESS`,
`DUPLICATE_STABLE_ID`, `FILTERED_BY_USER`. Plus plain-language `why` lines and, for TEST IP, a millisecond timeline.
Discovery → Diagnostics shows them per address. For scans over 4,096 addresses, silent records are counted but not
listed (the screen says so).

## 6. Timeouts, retries, concurrency

| Stage | Default | Notes |
|---|---|---|
| Port probe | `scan_timeout_ms` (default 1000 ms, floor 1 s) | fast; refusals return at once |
| Silent-address retry | 2× probe, at least 2 s | once, only for fully silent addresses |
| AirPlay `/info`, Android TLS | 4 s | one retry at 8 s after a TIMEOUT |
| pyatv unicast | 4 s | one retry at 8 s; batches of 16 hosts, 4 batches at once |

* IP workers = `scan_concurrency` ÷ 2, clamped 4–64 (default setting 128 → 64 workers). The same setting caps
  simultaneous sockets (8–256). Identification runs behind the probe in spawned tasks (24 at once), so results appear
  while the scan continues.
* Retries are bounded: one per stage, never open-ended.

## 7. mDNS behaviour

mDNS (Bonjour) is one source among several, never a requirement. It is link-local multicast and generally does **not**
cross VLANs/routers. FIND DEVICES still runs it for the controller's own network, merges it with the routed scan by
stable ID, and labels the source on each device ("Bonjour / mDNS", "Network scan", "Known device", "Added by IP").

## 8. Cross-subnet behaviour

For a routed network the scanner never needs multicast: it uses TCP probes to the Apple/Android service ports, AirPlay
`/info`, **unicast** pyatv scans, and the Android TLS identity. The routed firewall/ACL must allow the controller to
reach TCP 7000, 49152–49153 (Apple TV) and 6466–6467 (Google TV). TEST IP shows exactly which of these is blocked.

## 9. What is NOT claimed

* Real Apple TV / Google TV behaviour on your network has not been observed by this software. See
  `DISCOVERY_KNOWN_IP_TEST.md`.
* A device that listens on none of the probe ports (some Apple TV states, such as deep standby with the network
  interface off) cannot be found by any TCP-based method. It will show as NO RESPONSE with the reason.
* Windows adapter enumeration is tested by unit tests with sample data, not on a Windows host.
