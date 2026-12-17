# Known-IP discovery test (0.10.1)

Purpose: for addresses you **know** are physical Apple TVs or Google TVs, find out where discovery stops.
Read-only: nothing is added, paired or changed by any step here.

## Before you start
1. Start the controller on a PC that is on the same routed network path the site will use (the real VLAN/subnet
   layout, not a lab bench), and open it in the browser.
2. Write down 4–8 addresses you know are streaming devices (Apple TV: Settings → General → About / Network;
   Google TV: Settings → Network & Internet). Include at least one on **each** network that matters.
3. Note which are already in the fleet.

## Test A – one address
1. Discovery → **Diagnostics** → *Test IP*. Enter the address, press **Test device**.
2. Read the report from top to bottom:
   * **Network** – Ping PASS/FAIL (informational), TCP 7000 / 49152 / 49153 / 6466 / 6467 as OPEN / CLOSED / TIMEOUT.
   * **Apple TV** – AirPlay info, pyatv identification, Companion / MRP / AirPlay YES/NO, stable ID, name.
   * **Android TV** – Remote v2 candidate YES/NO, TLS handshake on 6467 and 6466, certificate present and its name, certificate IP identity (not required), protocol identification, confidence (CONFIRMED / HIGH CONFIDENCE / CANDIDATE ONLY), identity, pairing state.
   * **Fleet** – already managed YES/NO, matched device, match method (Stable ID / IP / None).
   * **Final result** – APPLE TV / GOOGLE TV / UNKNOWN HOST / NO RESPONSE, then **Why**.
3. Expected for a healthy Apple TV: TCP 7000 OPEN, AirPlay info PASS, Final result APPLE TV.
   Expected for a healthy Google TV: TCP 6466 OPEN, protocol identification PASS, Final result GOOGLE TV.

### How to read the failures
| What you see | Meaning | Next step |
|---|---|---|
| All ports TIMEOUT, ping PASS | A firewall/ACL drops the service ports | Allow TCP 7000, 49152-49153, 6466-6467 from the controller |
| All ports TIMEOUT, ping FAIL | Wrong address, device off/asleep with network down, or no route | Wake the device with its remote, check the address, check routing |
| Ports CLOSED (refused) | Host is up, nothing listens there | Wrong device, or the service is off (Apple TV: AirPlay settings) |
| 7000 OPEN, AirPlay info FAIL/TIMEOUT | Something listens but is not answering as an Apple TV (or is slow/asleep) | Run the test again; note the detail text |
| 6466 OPEN, identification FAIL | Not an Android TV Remote service, or TLS refused | Note the detail; try again after waking the device |
| 6466/6467 OPEN, Final GOOGLE TV, *Identity PENDING* | Normal for a Google TV whose certificate has no MAC. Pair it; the identity is settled then | Press Pair device |
| 6466/6467 OPEN, Final UNKNOWN HOST, confidence CANDIDATE ONLY | Ports open but TLS or the Remote v2 convention is missing | Send the Test IP screenshot (includes certificate name) |
| Final UNKNOWN HOST with 49152/49153 only | Weak evidence; not classified from a port | Normal for many non-streaming hosts |
| Ping FAIL but Final APPLE TV/GOOGLE TV | ICMP is blocked; the device is still found | Expected; ping never decides |

## Test B – several addresses at once
1. Discovery → Diagnostics → *Compare known addresses*. Paste the addresses, one per line (commas also work, max 64).
2. Press **Compare these addresses**. The table shows ping, each port, Apple/Google identification, fleet match,
   Final result and the first reason. **Details** opens the full report for a row.
3. Save a screenshot of the table.

## Test C – a real scan
1. Make sure the network containing your known addresses is listed under Discovery networks (CIDR as configured).
2. Press **Scan** on that network (or **Scan all**). Watch the live line: addresses checked, Apple TV, Google TV,
   Unknown candidates. Results appear while it runs.
3. When it finishes, read **Scan complete**: addresses checked, responding hosts, Apple TVs, Google TVs, already
   managed, unknown candidates, timeouts, duration.
4. Pick each known address:
   * In the list → good.
   * Not in the list because it is managed → press **Show managed devices**.
   * Not in the list at all → Diagnostics → *Last scan, address by address*, filter by IP. The row shows ping, open
     ports, provider probes, duration and **why it was not listed**. Press **Test IP** on it and compare with Test A.
5. Check *Show unknown candidates*: hosts with a streaming port open that could not be identified. If a known device
   is there, that is a false negative worth reporting.

## What to send back
For every known address that is **not** found as the right type, please send:
* the Test IP screenshot (or the Compare table),
* the Scan complete block and the row from the address-by-address view,
* whether the device was awake (screen on) or in standby, and its model/tvOS or Android version,
* the firewall/VLAN path between controller and device if you know it.

Also report: any known device that appears **twice**, any device whose address changed, any scan that felt too
slow (note duration and network size), and any CPU or memory spike on the controller during a /23 or larger scan.

## Pass criteria for this release
* Every known, awake, reachable device is classified correctly in Tests A, B and C, **or** the report gives a clear
  reason (blocked port, closed service, no route) that matches the network.
* No known managed device is duplicated or lost; devices stay paired.
* Ping FAIL with service success still yields the device.

Until this has been done on the real network, the status of the discovery fix is **IMPLEMENTED — REQUIRES REAL
NETWORK VALIDATION.**
