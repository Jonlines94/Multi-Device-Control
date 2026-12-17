# Replacing a device (0.10.0)

A unit fails and a new one takes its place. **Replace device** moves the *organisational* identity of the old unit
to the new one so the installation keeps its structure, without ever copying anything that belongs to a physical
device.

## What moves

Friendly name, location, groups, tags, notes, deck, application settings (as provisioning records) and saved
fleet actions that targeted the old device (retargeted to the new one).

## What never moves

Pairing credentials and certificates, the device identifier, MAC address and serial number, IP address, provider
authentication state. The audit history stays with the old device.

## After the replacement

* The old device becomes **REPLACED** and is renamed `<name> (replaced)`. Its history is kept. The default Devices
  view hides replaced devices; tick **Show retired / replaced devices** to see them.
* The new device takes the friendly name and the old device's place.
* Application provisioning on the new device shows **RE-PROVISION REQUIRED** until it has been provisioned
  again. Nothing is provisioned automatically.
* The new device must be paired on its own (Pair). Its own credentials are never taken from the old one.
* Live control sessions to the old unit are dropped; its stored credentials are **not** deleted.
* A configuration snapshot is taken first, and the whole change is one database transaction: if any step fails,
  nothing changes.

## Using it

Device drawer -> **Replace** -> choose the new device (it must already be in the fleet: add or discover it first)
-> read the preview (what moves, what never moves, what will be true afterwards, any problems) -> **Replace
device**. Replacing across platforms is allowed but the preview warns that application settings may not map across.

API: `POST /api/replace/preview`, `POST /api/replace` (`confirm: true` required).

## Status

IMPLEMENTED, covered by transaction-rollback tests. SIMULATED; NOT HARDWARE TESTED.
