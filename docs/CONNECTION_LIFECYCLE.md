# Connection lifecycle (0.4.1, unchanged in 0.5.0)

Bench result that triggered this work: with a real Apple TV on a different routed network, onboarding,
pairing, one remote command and Netflix launch worked, but control was laggy and later commands
failed. Cross-subnet onboarding (add by IP, port search, pairing) was **not changed**.

## What was found (code and pyatv-source analysis)

No device logs were available, so these causes come from reading our code and pyatv 0.18.0, and from
reproducing each one against the simulated pyatv (`tests/test_connection.py`). They are **not yet proven
on hardware** - the new timing output will show quickly whether they were the whole story.

| # | Finding | Effect |
|---|---------|--------|
| a | A timed-out key press was not treated as a stale session. | A dead Companion session stayed "connected" and every later press timed out. This matches "works once, then stops". |
| b | pyatv `close()` tasks were awaited with no bound while the device lock was held. On a dead socket each goodbye step waits 5 s. | Every queued press waited behind a slow close. |
| c | The connection-lost callback did not check which pyatv instance called it and did not close the old instance. | A late callback from an old session could mark a fresh session dead, and old sessions leaked. |
| d | Every reconnect repeated the full discovery (mDNS 5 s, `/info`, port probe). | Multi-second recovery on routed networks, where mDNS finds nothing. |
| e | The status refresh probed devices that were being controlled. | Extra load and false "offline" during use. |

pyatv facts that shaped the design: the Companion socket has no keepalive; every exchange has a 5 s
timeout; a single tap is **two** round trips (press, release); after `close()` any call raises
`BlockedStateError` (a closed instance is never reused - a new one is built).

## What it does now

- **One managed connection per Apple TV** (`AppleTVDevice`), states
  `DISCONNECTED / CONNECTING / CONNECTED / RECONNECTING / FAILED`, `ensure_connected()` reuses a healthy one.
- **Per-device `asyncio.Lock`**: presses to one TV keep their order; different TVs run concurrently.
- **Fast route** `POST /api/remote/{device_id}/{key}`: existing session -> pyatv call. No database writes,
  discovery, diagnostics, app queries or metadata refresh. Not queued behind mass control.
- **Reconnect without discovery**: from the previous pyatv configuration, or one rebuilt from the saved
  service cache. Full discovery is used only if that fails (for example the Companion port moved).
- **Stale session** (timeout, reset, "not connected", `BlockedStateError`): mark it unhealthy, close it in the
  background with a 2 s bound, reconnect, **retry once**, never loop. The retry is not used for
  `double_tap`, `hold` or text appends, which must not be sent twice. A single tap that timed out may in
  rare cases have reached the TV before the timeout, so the retry can repeat one key.
- **Idle close**: default 300 s, configurable in Settings (30-3600 s). At most 64 open sessions; the least
  recently used idle one is closed first.
- **Netflix launch / app list / text** use the same session.
- **Press types** (pyatv `InputAction`): SINGLE_TAP (default), DOUBLE_TAP, HOLD - for the arrows, OK, BACK and HOME.
  `home_hold` is its own pyatv call. Hold takes about 1 s by design.

## Seeing it

- **Control page**: `● CONNECTED`, `○ DISCONNECTED`, `◐ CONNECTING`, `◐ RECONNECTING`, `● ERROR`.
- **Diagnostics -> CONNECTION DIAGNOSTICS**: state, age, last command, last and average latency, reconnect
  count, last error, plus CONNECT / DISCONNECT / RECONNECT.
- **Diagnostics -> REMOTE RESPONSE TEST**: you press RIGHT five times, then LEFT five times; each press
  records SUCCESS/FAILED and latency. It never sends anything by itself.
- **Developer mode** (`ATVFC_DEV=1` before starting): the log gets one line per command, for example
  `COMMAND RIGHT device=3 ok=True connection=reused command_latency=31ms total_latency=32ms` or, after a
  reconnect, `connection=new connect_latency=640ms command_latency=...`. Stages are `queue`, `config`, `discovery`, `connect`, `command`;
  `discovery` should read 0 in normal use. The browser shows its own round-trip time beside each press.
  Credentials are never logged.

## Limits

- A single tap needs two round trips to the Apple TV; on a routed link the floor is about two network
  round-trip times. Whether it "feels like a physical remote" depends on that link.
- Reconnect speed and the half-open-socket explanation need confirming on the real unit.
- There is no application-level keepalive: pyatv has none for Companion and none was invented. A dead
  session is noticed on the next press (or by the listener) and replaced then.
