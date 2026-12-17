# Google TV / Android TV provider (phase 1)

Status: **implemented and tested against a simulated device only.** It has not yet been run against a real
Google TV. Phase 1 stops at: discovery, manual add by IP, PIN pairing, a persistent session, and the keys
UP DOWN LEFT RIGHT SELECT BACK HOME, with diagnostics. App launch, text input, power and group mass
commands are *not* enabled (the GUI shows them as NOT SUPPORTED).

## Architecture

```
BaseStreamingDevice (app/providers/base.py)
  |- AppleTVDevice    (app/services/apple_tv.py)   unchanged behaviour; now an adapter over pyatv
  `- AndroidTVDevice  (app/providers/android.py)   Android TV Remote v2
```

* Common vocabulary: `connect / close / disconnect / ensure_connected / send_key / send_text / launch_app /
  get_current_app / get_device_info / get_connection_state`, plus `execute(command, params)`, which the
  dispatcher calls. The dispatcher, API and GUI know nothing about either protocol.
* Generic keys (`UP DOWN LEFT RIGHT SELECT BACK HOME PLAY PAUSE PLAY_PAUSE VOLUME_UP VOLUME_DOWN MUTE POWER`)
  are translated by the provider. The frontend only sends e.g. `home`/`back`. Apple: `BACK` -> `menu`.
  Android: `HOME` -> `KEYCODE_HOME` and so on. Keys a platform has no mapping for answer
  **NOT SUPPORTED ON THIS DEVICE** (Apple: VOLUME_*, MUTE, POWER are unmapped as well; Android: only the 7
  navigation keys are mapped).
* Capability model (`REMOTE_CONTROL, APP_LIST, APP_LAUNCH, TEXT_INPUT, POWER_CONTROL, CURRENT_APP`) is static
  per platform and sent with every device; the GUI greys out / hides what is unsupported.
* Groups are platform-agnostic; one group may contain both platforms and a command reports per device.

## Database

Schema v4 adds `devices.provider` (default `APPLE_TV`) and `devices.provider_data`. The migration takes a backup
first; existing devices become `APPLE_TV` and keep names, groups, identifiers, IPs, pairing state and service
cache. Apple credentials are untouched (no re-pairing). `companion_paired` remains the historic "control paired"
column for both platforms and is exposed as `paired`.

## Library choice: androidtvremote2

| | |
|---|---|
| Package | `androidtvremote2` 0.3.2 (pinned), with `aiofiles` 25.1.0 |
| Licence | Apache-2.0 - compatible with using it as an unmodified dependency; **no source was copied** |
| What it does | Android TV Remote v2: TLS + protobuf, PIN pairing (port 6467), command channel (6466), keys, app links, IME text, power, device info, automatic reconnect |
| Windows | pure Python (asyncio, cryptography, protobuf, aiofiles): no native build beyond wheels |
| Used here | pairing, connect, `send_key_command`, `device_info`, reconnect callbacks |
| Deliberately off | power control (later phase). `enable_ime` is always requested (0.10.6) |

We use it behind our own provider layer, so replacing it later affects one file. Maintenance status and
issue history should be re-checked before this ships to production; this build only pins a version that
installs and passes the tests.

## Discovery

* FIND DEVICES runs Apple and Android discovery together; the result list can be filtered ALL / APPLE TV /
  GOOGLE / ANDROID TV.
* Range scans probe TCP 7000 (AirPlay) and TCP 6467 (Android pairing). An open port only makes an address a
  **candidate**: a device is listed as Google/Android TV only after a TLS handshake on 6467 returns the device
  identity (name and MAC from the certificate). A printer with 6467 open is not listed.
* Local mDNS also browses `_androidtvremote2._tcp.local.`; every hit is confirmed by the same identification.
* ADD BY IP tries Android and Apple at once.

## Hiding managed devices

The default result list shows only devices **not already in the managed fleet**. A found device is matched to
a fleet row by stable identifier (any identifier either side knows), per platform. The address is used only
when the found device reported no identifier; an address now answering with a different identifier is a
different device and is shown as new. A device found at a new address keeps its identity and the fleet row's
IP is updated. Whether a pairing credential exists is irrelevant to this filter: DISCOVERED, MANAGED, PAIRED
and CONNECTED are separate facts, and managed rows show MANAGED + VIEW DEVICE (never ADD).

## Pairing and credentials

PAIR DEVICE -> "Connecting..." -> a 6-character code appears on the TV -> enter it -> PAIRED. Keys are created
in `data/credentials/android_tv/_pending/<id>` and moved to `<MAC>/` only when the TV accepts the code, so a
cancelled or wrong-code attempt leaves nothing behind. Files are mode 0600 where the OS supports it. Removing a
device from the fleet keeps its pairing, so re-adding needs no new code. Credentials are never returned by the
API and never logged. They are stored as files rather than in the Apple credential file so the two platforms'
secrets stay separate.

## Persistent connection

One session per device (the library answers the TV's heartbeat), one command at a time per device, bounded
timeouts, library-driven reconnect, one retry only when the session was found dead *before* the key was handed
over, idle close using the existing idle-timeout setting. Diagnostics show state, age, reconnects and latency.

## Honest limits

* No real Google TV has been tested. Behaviour of real mDNS, the TLS identification handshake and pairing
  against real firmware is unverified.
* "Latency" for a key is the local hand-off time: the protocol has no per-key acknowledgement, so a key
  reported SENT means "handed to the open socket", not "the TV acted on it".
* Dead-connection detection relies on the library's rule (the TV pings about every 5 s; no traffic for 16 s
  closes the socket).
* Some TVs (certain vendor builds) may not expose the remote service or may need the Google TV remote app
  setting enabled; those would not be identified.
* Not implemented in phase 1: app launch / deep links, text injection, power, volume/mute, group mass
  commands, per-provider application mapping (NETFLIX -> package/deep link).
