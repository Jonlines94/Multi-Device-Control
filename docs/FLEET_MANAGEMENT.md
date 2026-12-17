# Fleet management (0.10.0)

Version 0.10.0 turns the controller from "a list of devices you can control" into something an installer and an
operator can run an installation with: locations, tags, health, commissioning, replacement, backup and recovery.
It is **platform independent** (Apple TV and Google TV / Android TV share every feature here) and adds no new
device protocol code. Nothing in discovery, pairing, persistent connections, remote control, application launch
or the provisioning engine was changed beyond the three small hooks listed at the end.

## Status legend

| Tag | Meaning |
|---|---|
| IMPLEMENTED | The code exists and is covered by automated tests |
| SIMULATED | Verified only against the simulated pyatv / androidtvremote2 worlds in `tests/` or against demo (simulated) devices |
| HARDWARE TESTED | Run against a physical device. **Nothing in 0.10.0 has been hardware tested.** |
| NOT HARDWARE TESTED | Everything below; see each document |

## What is in it

| Area | Where in the interface | Status |
|---|---|---|
| Overview as an operational health screen | Overview | IMPLEMENTED, SIMULATED, NOT HARDWARE TESTED |
| Calculated health (Healthy / Warning / Critical / Maintenance / Unknown) | Devices, Overview, drawer | IMPLEMENTED, SIMULATED |
| Hierarchical locations | Locations; `docs/LOCATIONS_AND_TAGS.md` | IMPLEMENTED |
| Tags, bulk edit, bulk rename (preview mandatory) | Devices selection bar | IMPLEMENTED |
| Saved views (filters only) | Devices -> Views | IMPLEMENTED |
| Maintenance mode | Device drawer, selection bar | IMPLEMENTED |
| Commissioning workflow | Commissioning; `docs/COMMISSIONING.md` | IMPLEMENTED, SIMULATED, NOT HARDWARE TESTED |
| Replace device | Device drawer; `docs/DEVICE_REPLACEMENT.md` | IMPLEMENTED, SIMULATED |
| Duplicate prevention (never auto-merge) | Add device | IMPLEMENTED |
| Network inventory | Devices -> Network inventory, device drawer | IMPLEMENTED |
| Audit log with central redaction | Activity | IMPLEMENTED |
| Command metrics (latency, failures) | Device drawer | IMPLEMENTED, SIMULATED |
| Notification centre | Bell in the command bar | IMPLEMENTED |
| CSV import / export | Settings -> Import & export | IMPLEMENTED |
| Backup packages, snapshots, restore | Settings -> Backup & recovery; `docs/BACKUP_RESTORE.md` | IMPLEMENTED, SIMULATED (DPAPI faked on Linux) |
| Support bundle | Settings -> Support bundle; `docs/SUPPORT_BUNDLE.md` | IMPLEMENTED |
| Start-up database health checks and recovery screen | Automatic | IMPLEMENTED |
| Command palette (CTRL+K) | Anywhere | IMPLEMENTED |
| Role foundation | Settings -> General; `docs/ROLE_MODEL.md` | IMPLEMENTED as documentation + permission map, **not enforced** |
| Demo mode (simulated devices) | `--demo` / `ATVFC_DEMO=1` | IMPLEMENTED |

## Health

Health is calculated, never stored. Inputs: last seen, connection state, consecutive failed commands, pairing,
maintenance, whether the device was imported and not verified yet. Thresholds are settings
(`offline_warning_minutes` 10, `offline_critical_minutes` 60, `connection_failure_threshold` 3).

| State | Rule |
|---|---|
| MAINTENANCE | The operator put the device in maintenance. It stays controllable, raises no alerts. |
| CRITICAL | Offline for at least the critical threshold |
| WARNING | Offline, not seen within the warning threshold, repeated command failures, or pairing missing |
| UNKNOWN | Never seen, or imported and not verified |
| HEALTHY | None of the above |

"Last seen" is shown as plain text ("Seen 17 minutes ago"). Anything the product does not know is shown as
**UNKNOWN**; it is never guessed, blank or invented.

## Notifications

Raised from the current state, deduplicated by condition (one notification per offline device, one per
provisioning problem), stored on the server, so they do not depend on a toast having been seen. Types: device
offline, provisioning needs attention, bulk command partly failed, backup completed, device replaced. Unread / All,
acknowledge, clear acknowledged.

## Reliability

* Every multi-table change (replace device, bulk edit, import commit, restore) is one SQLite transaction.
* Background work (status refresh, notification evaluation, metric pruning) runs supervised: a failure is logged,
  retried with exponential back-off (max 300 s) and never stops the application.
* Start-up runs database checks (readable, schema version, foreign keys, integrity). If they fail the application
  shows **DATABASE REQUIRES ATTENTION**; it never deletes or recreates the database by itself.
* Schema changes are forward only and non-destructive (`SCHEMA_VERSION` 7). See the migration summary in the
  release notes.

## Capability driven interface

Controls follow the device's capability set (remote control, app list, app launch, text input, power, current app,
pairing, reconnect, volume, device code read). An unavailable control says **"Not supported by this provider."**
plus the provider's reason; NOT_SUPPORTED is never reported as a failure.

## Keyboard

CTRL+K opens the command palette; ESC closes the palette, dialogs and drawers; arrow keys and Enter move through
results and device rows. **Typing in a search box or a form never presses a key on a TV.** The optional remote
keyboard mapping only works while the remote itself has keyboard focus, never while a dialog or the palette is
open, never maps ESC, and leaves Enter / Space to a focused button.

## Not built (by design)

Netflix login automation, credential submission, ADB, OCR, QR scanning, MITM, firmware updates, cloud
management, auto-update, an installer, scheduling, an AI assistant, speculative device functionality.

## Small hooks outside the new code

Only three existing files carry deliberate small changes to shared code: `services/dispatcher.py` (an optional
observer called after every command, exceptions swallowed), `services/fleet.py` (simulated device lookup, status
refresh skips retired/simulated devices, CSV-imported rows adopt the real identifier on first contact) and
`providers/base.py` (four additional capability names). The Apple TV and Google TV provider implementations,
discovery, pairing and connection code are byte-for-byte unchanged from 0.9.0.
