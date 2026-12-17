# Android TV / Google TV identification (0.10.2)

Status: **IMPLEMENTED — REQUIRES REAL GOOGLE TV HARDWARE VALIDATION.** Tested against a simulated device only.

## What went wrong in 0.10.1 (real hardware: 10.48.52.40)
Ping PASS, TCP 6466 and 6467 OPEN, Apple ports TIMEOUT, "Android protocol identification FAIL: the certificate carried no usable
device address", final UNKNOWN HOST - for a real Google streaming device.

* **Where:** `AndroidTVProvider.identify_ex` in `app/providers/android.py` (0.10.1), the line that returned
  `FAIL, "the certificate carried no usable device address"` when `normalise_mac(mac)` was `None`.
* **What it expected:** that the *last segment of the certificate's common name* looks like a MAC address (`AA:BB:CC:DD:EE:FF`).
  It was never about an IP address or a SAN.
* **Why:** the stable identifier of an Android TV was defined as that MAC.
* **Does androidtvremote2 require it?** No. `_parse_name_and_mac` simply returns the last "/" segment of the CN as "mac" and the
  segment before it as the name; it validates nothing and never reads a SAN or an IP. The handshake had succeeded.
* **Who introduced it?** Our code: the wrapper turned "identity is not MAC-shaped" into "not an Android TV".
* **Valid for all devices?** Not established. The library's own examples (SHIELD, Nexus Player) carry a MAC, but nothing in the
  library or the protocol makes it mandatory, and the hardware report shows a device where the segment is not a MAC.

## What changed
Identification is now separate from identity (see `docs/DISCOVERY_PIPELINE.md`):

1. **Protocol evidence → confidence** (`classify_evidence`): CONFIRMED / HIGH / CANDIDATE / UNKNOWN. Open ports alone are never HIGH.
2. **Read-only inspection** (`peek_tls`): TLS handshake on 6467 and 6466, certificate facts (CN, dnQualifier, SAN, fingerprint). Nothing is
   sent. Discovery never starts pairing.
3. **Identity** is the strongest stable identifier available: the MAC when the certificate has one. Otherwise the candidate has **no**
   identifier (nothing is invented) and is shown as *identity pending*; the address is never the identity.
4. **Add before pairing** stores a marked placeholder identifier `PENDING:<ip>` so the device can be managed. It matches by address
   only against a still-pending row.
5. **Pairing settles the identity in place**: MAC when present, else `CERT:<20 hex of the SHA-256 of the server certificate>`
   (`identity_kind` `CERT_FINGERPRINT`). The same fleet row is updated (groups, location, tags stay), audit entry `device_identity_settled`.
   Discovery also carries that certificate hash as a *match alias*, so a paired device is recognised again by stable ID.
6. **Limitation:** the certificate fingerprint changes if the device regenerates its certificate (e.g. factory reset); such a device
   would have to be paired again. A MAC identity does not have this limit.

## What the evidence can and cannot prove without pairing
Can: a TLS service on the remote-v2 ports, and whether its certificate follows the `atvremote/...` convention.
Cannot: that the device speaks the Remote v2 *messages* - that needs pairing (the TV would display a code). It is reported as
HIGH CONFIDENCE, not "verified".

## Unverified assumptions (check on hardware)
* That the Google TV Streamer / Chromecast with Google TV certificates use the `atvremote` common name. If a device does not,
  it still reaches HIGH when both 6466 and 6467 complete TLS; if only one port does, it stays a CANDIDATE.
* What the TLS endpoint on 6466 presents to an unpaired client. If its handshake is refused, a device with only 6467 evidence still
  reaches HIGH through the `atvremote` convention.
Test IP now prints the certificate's common name and each handshake result so these can be settled quickly.
