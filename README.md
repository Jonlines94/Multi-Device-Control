# Streaming Device Fleet Controller

A local application for finding, pairing and controlling many streaming devices - Apple TV 4K and (phase 1) Google TV / Android TV -  (a yacht, a hotel,
a house, an office - 1 to 100+ devices) from one screen. Nothing leaves your network: no cloud, no
telemetry, no CDN. It makes **no assumptions** about your network (VLANs, subnets, switches,
firewalls or mDNS forwarding).

> **Status: 0.16.0** (Mac app; 0.15.0 desktop program window; 0.14.0 Windows installer and in-app updates; 0.13.0 application accounts and readiness; see CHANGELOG) - 0.12.1 (startup fix: httpx runtime dependency; see CHANGELOG) - 0.12.0: (not 1.0; **Screen acquisition**: network video sources feed real pictures into the 5x5 Screen Wall, plus the Screen Capture Lab; native Apple capture is an UNVERIFIED prototype and Google TV native capture is unavailable, see `docs/SCREEN_SOURCES.md` and `docs/SCREEN_CAPTURE_RESEARCH.md`; 0.11.0 added the **Screen Wall** 5x5 multiviewer, see `docs/SCREEN_WALL.md`; on top of 0.10.x discovery reliability fixes - **IMPLEMENTED, REQUIRES REAL NETWORK VALIDATION**, see `docs/DISCOVERY_PIPELINE.md`) - fleet management, commissioning and product infrastructure on top of 0.9.0: hierarchical
> locations, tags, saved views, health and maintenance, a commissioning workflow with reports, device replacement,
> backup packages / snapshots / restore, a sanitised support bundle, CSV import and export, an audit log, a
> notification centre, a CTRL+K command palette and a demo mode. See `docs/FLEET_MANAGEMENT.md`.
>
> **Honest status:** everything is IMPLEMENTED and tested against **simulated** devices (the test-only pyatv and
> androidtvremote2 worlds, demo devices) and a real browser. **Nothing in 0.12.x has been hardware tested.** Each
> document under `docs/` states what is implemented, simulated and not hardware tested.
>
> Earlier phases (unchanged and still passing their tests): 0.9.0 application provisioning engine, 0.8.0 product
> polish and saved quick actions, 0.7.0 visual system, 0.6.0 Google TV / Android TV provider, 0.5.0 groups and unified
> discovery, 0.4.1 cross-subnet onboarding and persistent connections.

## Install (Windows)

Download the latest `StreamingDeviceFleetController-Setup-<version>.exe` from the repository's
[Releases](https://github.com/Jonlines94/Multi-Device-Control/releases/latest) page, run it, and start the controller from the
Start menu. It opens in its own window like any other program, and closing the window quits it. No administrator
rights, Python or setup scripts are needed.

**Updates are automatic.** The installed app checks for a new release shortly after it starts and every 6 hours. When
one is available, "Update available" appears in the sidebar: one click downloads it, checks it, installs it and restarts
the app. Devices, pairings and settings are kept. About -> Check for updates checks at once. Releasing is described in
`PACKAGING.md`.

The first install is unsigned, so Windows may show "Windows protected your PC": choose More info -> Run anyway.

## Install (Mac)

Download `StreamingDeviceFleetController-macos-arm64-<version>.dmg` (Apple Silicon: M1 and later) or
`...-macos-x86_64-<version>.dmg` (Intel Macs) from the same Releases page, open it and drag the app to Applications.
It is not yet signed by Apple, so the first time: open it, then System Settings -> Privacy & Security -> Open Anyway.
When macOS asks to allow **Local Network** access, choose Allow - without it no TVs can be found. Updates then
arrive in the app, as on Windows.

## Apple TV live screen (0.18.0)
Screen Capture Lab -> choose the Apple TV -> source **Apple TV live (tvOS 27, Screen Bridge)**:
1. **Apple's tvOS developer image**: choose the `tvOS_DDI` folder taken from Xcode 27 (build 27xxx or later). On an
   Intel Mac, which cannot run Xcode 27, extract it from the Xcode 27 download without installing:
   `pkgutil --expand-full Xcode.app/Contents/Resources/Packages/XcodeSystemResources.pkg xsr`, open
   `xsr/Payload/Library/Developer/CoreDevice/CandidateDDIs/tvOS_DDI.dmg` and copy its contents to a `tvOS_DDI` folder.
2. **Pair this Apple TV**: on the Apple TV open Settings > Remotes and Devices > Remote App and Devices, press Pair,
   type the PIN it shows.
The Screen Wall then shows live tiles (0.19.0: up to "Most tiles live at once", default 9, at 640 px / 6 fps; the
rest show a still every 15 s and turn live when a place frees up); the expanded view is always live.

**Network ports (Apple TV live).** Each Apple TV gets its own helper process and its own connection - they never
share one socket:
* controller -> each Apple TV: **one TCP connection to port 49152** (the RemotePairing tunnel; if the Apple TV has
  restarted onto another port the helper searches 49152-65535 again), from its own random local port. Everything -
  control, screenshots, video, audio - travels inside that one encrypted connection (the video's RTP/UDP runs inside
  the tunnel, so no UDP ports are needed on the network).
* pairing only: TCP to the Apple TV's pairing port (random, 49152-65535, found by a one-off port search while the
  Apple TV shows Remote App and Devices).
* internet: **gs.apple.com TCP 80** (Apple signs the developer image each time it is put on an Apple TV).
* on the controller computer only: each helper listens on its own free 127.0.0.1 port (local, never on the network).
Bandwidth: a live tile or the live view is about 2-6 Mbit/s while the picture moves (almost nothing when still); a
wall still is a 4K screenshot (9-23 MB) every 15 s per Apple TV. Needs tvOS 27+, and TCP
49152-65535 from the controller to the Apple TVs. The helper is `tools/atv_screen_bridge` (GPL-3.0).

## Using it

1. **Install and open** the application (today: double-click `START APPLE TV FLEET CONTROLLER.bat`;
   a packaged installer is planned - see `PACKAGING.md`). Your browser opens at `http://127.0.0.1:8765`.
2. **First run wizard** (shown automatically):
   1. WELCOME - optionally name your property.
   2. FIND APPLE TVs - pick any method, as many times as you like:
      - **SCAN NETWORK** - automatic discovery of Apple TVs on this computer's own network.
      - **ADD BY IP** - one address; shows CHECKING DEVICE... then APPLE TV FOUND, or a plain-language diagnosis.
      - **SCAN IP RANGE** - `192.168.1.1 - 192.168.1.254` or `192.168.1.0/24`; works across routed networks.
      - **ADVANCED NETWORKS** - save ranges (a building, a floor, a cabin network) and re-scan them with one click.
   3. FOUND DEVICES - tick the ones to manage (Ready / Needs pairing) and press ADD SELECTED.
   4. PAIR DEVICES - press PAIR; a 4-digit code appears on the TV; type it.
   5. ORGANISE (optional) - room, group, location, notes.
   6. READY - "N Apple TVs configured." -> OPEN FLEET.
3. **Control**: FLEET (cards, select by group), CONTROL (mass remote), APPLICATIONS, NETFLIX (staged test),
   DIAGNOSTICS, SETTINGS. Mass commands report SUCCESS/FAILED per Apple TV.

No PowerShell, Command Prompt, Python or networking knowledge is needed for any of this.

### When an Apple TV is not found

ADD BY IP never just says "not found". It runs a **NETWORK CHECK** and shows, with PASS/FAIL per check:
IP REACHABILITY, APPLE TV IDENTITY, SERVICE PORTS, TARGETED DISCOVERY, BONJOUR DISCOVERY, COMPANION,
PAIRING, CONTROL - plus a LIKELY CAUSE and what to try. The result is placed on a four-step ladder so
the cause is obvious:

`NETWORK REACHABLE` -> `APPLE TV IDENTIFIED` -> `APPLE TV PAIRED` -> `APPLE TV CONTROLLABLE`

The same check is on the DIAGNOSTICS page for any address.

### Branding (this installation vs. the product)

The product is always "Apple TV Fleet Controller". Each installation sets its own **system/site name,
subtitle, logo, groups and locations** in SETTINGS (no file editing). Examples: `DESTINY / APPLE TV FLEET
MANAGEMENT`, `HARBOUR HOTEL / APPLE TV MANAGEMENT`.

### Upgrading from 0.3.x ("Destiny ATV Controller")

Automatic. On first start the old `destiny.db` is adopted as `fleet.db`, a backup
(`fleet.db.bak-v1-<time>`) is written first, existing devices are kept, the site name becomes DESTINY,
and the setup wizard is not shown. Pairings in `pyatv_storage.json` are untouched.
`DESTINY_*` environment variables are still honoured; `ATVFC_*` is preferred.

## Discovery reliability (0.10.1)

Discovery is now four separate stages (scan, candidate detection, identification, fleet matching) run by one shared
engine. Ping is informational only; a device is classified from protocol evidence, never from a port alone. Every
scanned address keeps a record with a reason when it is not listed. New on the Discovery page: a live
"addresses checked / Apple TV / Google TV / Unknown candidates" line, a Scan complete summary, per-network SCAN and
SCAN ALL, Show managed devices, Show unknown candidates, and **Diagnostics** (Test IP, compare known addresses,
address-by-address records). See `docs/DISCOVERY_PIPELINE.md` and `DISCOVERY_KNOWN_IP_TEST.md`.

**Upgrading from 0.10.0:** replace the application folder; keep `data`. No database change. The default
`scan_timeout_ms` is now 1000 (probes never go below 1 s); an existing `scan_concurrency` of 128 means 64 IP workers
and a 128-socket cap. Scans over 1,024 addresses now ask for confirmation.

## Fleet management (0.10.0)

| Guide | Covers |
|---|---|
| `docs/FLEET_MANAGEMENT.md` | Overview, health, notifications, reliability, keyboard, what was deliberately not built |
| `docs/LOCATIONS_AND_TAGS.md` | Location hierarchy, tags, bulk editing and renaming, saved views |
| `docs/COMMISSIONING.md` | The commissioning workflow, stage rules, sessions, the HTML report |
| `docs/DEVICE_REPLACEMENT.md` | What moves and what never moves when a unit is replaced |
| `docs/BACKUP_RESTORE.md` | Snapshots, `.linesdevbackup` packages, portable vs machine-bound data, restore and rollback, the recovery screen |
| `docs/SUPPORT_BUNDLE.md` | The sanitised support bundle and its redaction |
| `docs/ROLE_MODEL.md` | OPERATOR / ENGINEER / ADMINISTRATOR - documented, **not enforced** |

**Upgrading from 0.9.0:** close the application, replace the application folder with the 0.10.0 one (keep your
`data` folder), start it. The database is upgraded automatically (schema 6 -> 7, additive only) after a
`fleet.db.bak-v6-<time>` copy, which also appears under Settings -> Backup & recovery as a "Before upgrade"
snapshot. Existing devices, groups, pairings, applications, accounts and quick actions are untouched; free-text
locations become location nodes. To go back, stop the application and put the `.bak-v6` file back as `fleet.db`.

**Demo mode:** start with `--demo` (or `ATVFC_DEMO=1`). It uses a separate temporary data folder, shows a Demo mode
marker, and fills the fleet with **simulated** devices that are always labelled SIMULATED and never touch the
network. Never mix it with a real fleet.

## Where things live

| What | Where |
|---|---|
| Fleet database (devices, **non-secret** service cache, networks, branding) | `data\fleet.db` |
| Google / Android TV pairing identities | `data\credentials\android_tv\<MAC>\` (certificate + key, owner-only; separate from Apple's; never sent to the browser) |
| Apple TV pairing credentials | `data\pyatv_storage.json` (pyatv FileStorage only; never copied into SQLite, never sent to the browser) |
| Logo | `data\branding\` |
| Configuration snapshots / backup packages | `data\snapshots\`, `data\backups\` |
| Logs | `logs\` |

## Security

- Binds to `127.0.0.1` only. No telemetry, analytics, CDN or cloud calls; every asset is local.
- Host header allow-list (anti DNS-rebinding); state-changing requests need the app's own header; strict CSP.
- Credentials are never returned by any API call, never logged, never stored in SQLite; typed text is never logged.
- The UI shows short messages; stack traces go to the log only.
- Network scanning sends only: ICMP echo, TCP connects, one `GET /info` to the AirPlay port, and mDNS
  queries - and only to addresses *you* entered or saved. Scans are bounded (default 128 at a time),
  cancellable, and capped at 65,536 addresses.

## Fast, persistent control (0.4.1)

Each Apple TV you control keeps one managed session; button presses reuse it (no discovery, no reconnect,
no database access), are ordered per Apple TV, and a stale session is replaced once automatically.
Control shows a connection indicator; Diagnostics has CONNECTION DIAGNOSTICS and an interactive REMOTE
RESPONSE TEST; Settings has the idle timeout; `ATVFC_DEV=1` logs per-command timings.
Details, root causes found and limits: `docs/CONNECTION_LIFECYCLE.md`.

## Groups and discovery (0.5.0)

- **Groups** are fully user-defined (GROUPS page: create with name/description, rename, delete, view/add/remove
  devices; "+ CREATE NEW GROUP" wherever a group is asked for). Membership is many-to-many
  (`devices` / `groups` / `device_groups`). Selecting several groups gives the de-duplicated union; remote
  broadcast and LAUNCH APPLICATION run on a group with per-device SUCCESS / OFFLINE results. Deleting a group never
  deletes devices. `groups.kind` / `groups.rule` are reserved for future smart groups (not implemented).
- **FIND APPLE TVs** runs four strategies together: local Bonjour/mDNS, configured networks, learned networks,
  and known-device refresh, with live per-strategy progress, cancel, and results shown as they arrive. Devices are
  de-duplicated by Apple TV identifier and tagged mdns / network_scan / cached / manual. Nothing is added until you
  tick it and press ADD SELECTED. Network scans use the same cross-subnet identification as ADD BY IP.
- **Networks**: this computer's own IPv4 networks are detected on first launch with the real subnet mask (loopback,
  link-local, VPN/virtual adapters are skipped or flagged). Settings -> DISCOVERY NETWORKS lists AUTO / MANUAL /
  LEARNED networks (ADD NETWORK by CIDR, REMOVE, SCAN NOW). After ADD BY IP identifies an Apple TV on another
  network the app offers to search that network; if the mask is unknown it suggests an editable /24 and says so.
- **Background discovery** (default ON) only refreshes known devices and listens for Bonjour; it never sweeps networks.
- **Discovery page** shows method status, advanced counts, a Windows Firewall check (report only - nothing is
  changed) and a DISCOVERY TEST with timings. See `docs/DISCOVERY_AND_GROUPS.md`.
- **Keyboard diagnostics** (Diagnostics page): focus pill plus separate text_get / text_append / text_set /
  text_clear tests, each verified by read-back (length and match only; text is never shown or logged).

## Google TV / Android TV and discovery filtering (0.6.0)

- **FIND DEVICES** looks for Apple TVs and Google / Android TVs together (type filter: ALL / APPLE TV / GOOGLE / ANDROID TV).
  By default only **new** devices are listed; "Already managed: N hidden" and SHOW MANAGED DEVICES reveal the rest
  (shown as MANAGED with VIEW DEVICE, never ADD).
- Google/Android TV: Android TV Remote v2 (no ADB, no developer mode), PIN pairing, navigation keys UP DOWN LEFT RIGHT SELECT
  BACK HOME. Application launch, text input, power and group mass commands are later phases and show as NOT SUPPORTED.
- Existing databases migrate in place (schema v4, backup first); Apple TVs keep names, groups and pairing.

## Honest limits

- Google / Android TV: simulated device only; see `docs/ANDROID_TV_PROVIDER.md` for its limits.

- Verified with a simulated pyatv (`tests/fake_pyatv.py`, test-only) and a real browser; **not yet on real
  Apple TV hardware.** Cross-subnet onboarding relies on behaviour documented in
  `docs/CROSS_SUBNET_ONBOARDING.md`, including two assumptions to confirm on the first real unit.
- pyatv only handles IPv4 for scanning/config; IPv6 addresses are rejected with a clear message.
- The causes of the "works once" lag/failure were found by code and pyatv-source analysis, not from device logs; confirm with the new timings on the real unit.
- Launch and text commands report *accepted*, not *worked*.
- 0.5.0 discovery, groups and keyboard diagnostics are verified against the simulated pyatv only. The Windows Firewall
  check was not run on Windows (parser is unit-tested on sample `netsh` output). Whether Bonjour is blocked on a
  given PC, and whether the real tvOS text field behaves like the simulation, need confirming on hardware.
- The subnet mask of a remote network cannot be learned from a single device, so the learn-network offer suggests a
  /24 (clearly marked, editable).

## One control layer

The GUI and the CLI both use `app/services`: `AppleTVManager`, `AppleTVDevice`, `CommandDispatcher`
(plus `netflix_test`). Onboarding adds `services/network.py` (probing) and `services/onboarding.py`
(scan jobs + diagnostics) on top of it; there is no second Apple TV backend.

## Tests (developers)

```
.venv\Scripts\pip install -r requirements-dev.txt
cd tests
..\.venv\Scripts\python -m pytest
```

---

# Developer / Advanced Diagnostics: command-line tools

Normal operation never needs these. They are kept for engineering diagnostics and support. `atv.bat version` prints Python/pyatv/OS versions and the pin check.

## Command reference

| Command | Purpose |
|---|---|
| `atv.bat version` | Python / pyatv / OS / project versions + pin check |
| `atv.bat discover` | **Multicast** mDNS scan (often fails across VLANs) |
| `atv.bat pair <ip> [--protocol companion\|airplay\|...]` | Pair (PIN shown on TV); credentials stored locally. Default: Companion |
| `atv.bat info <ip>` | Device details, protocols, feature availability |
| `atv.bat apps <ip> [--save]` | Launchable apps + bundle IDs; checks Netflix |
| `atv.bat launch <ip> <bundle id>` | Launch an app |
| `atv.bat remote <ip> <key>` | home, menu, up, down, left, right, select, play_pause |
| `atv.bat remote-all <ip>` | Sends the eight keys in turn |
| `atv.bat text-get/-clear <ip>` | Companion keyboard text |
| `atv.bat text-append/-set <ip> "text"` | Companion keyboard text |
| `atv.bat probe <ip>` | Read-only capability report -> `data\probe_<ip>.json` |
| `atv.bat native <ip>` | Cross-check with pyatv's own `atvremote` (see below) |
| `atv.bat netflix-test <ip>` | Interactive staged Netflix launch + text test |

Global flags (before the command): `--timeout N`, `--trace` (full traceback), `--debug`
(pyatv debug output, console only).

### What "by IP" means here

Every command that takes an `<ip>` first runs a **targeted (unicast) mDNS scan** of that
address (`pyatv.scan(loop, hosts=[ip])`) and then connects using what that scan returned.
This avoids *multicast* discovery, which often does not cross VLANs, but it is **not**
discovery-free: the Apple TV must still answer a unicast mDNS query (UDP 5353). If it does
not, this tool cannot connect. The GUI goes further for networks where mDNS never arrives (see `docs/CROSS_SUBNET_ONBOARDING.md`); the CLI is unchanged and is not the route for routed-network onboarding.

### Reported results: "SENT" is not "worked"

For `launch`, `remote`, and `text-*`, a clean return shows `[SENT]` and
"Command accepted by pyatv. Confirm visually...". pyatv returning without an exception does
**not** prove the Apple TV acted on it; some tvOS versions can accept a command silently.
`netflix-test` asks you to confirm on screen and records your answer.

### Which protocol serviced an operation

Output lines show e.g. `(Apps via Companion)` or `(RemoteControl via MRP)`. This comes from
pyatv's own routing (its facade picks a protocol per call by priority
MRP > DMAP > Companion > AirPlay > RAOP), read via introspection. It is pyatv's routing
decision, not a packet capture. `info`/`probe`/`netflix-test` also record which protocols
registered an implementation for each interface (`interface_map`).

### netflix-test (interactive, staged)

1. Connect → 2. `FeatureName.LaunchApp` → 3. `FeatureName.AppList` → 4. request app list →
5. look for the exact bundle ID `com.netflix.Netflix` and show the entry the TV returned →
ask `Launch Netflix now? [y/N]` → launch → "Command accepted by pyatv. Confirm visually that
Netflix opened." → `Did Netflix actually open? [y/n]` → you open Netflix **Search** and press
ENTER when the keyboard shows → `keyboard.text_focus_state` is displayed → if Focused, asks
before injecting the harmless text `DESTINY TEST` via `keyboard.text_set` → `Did DESTINY TEST
appear on the Apple TV? [y/n]`.

**No credentials are tested.** Only `DESTINY TEST` is ever sent. Login fields come only after
TextSet is proven reliable.

The result is saved to `data\netflix_test_<ip>_<timestamp>.json` (Python/pyatv versions,
model, tvOS version/build, protocols, all feature states, Netflix bundle found, launch
returned, launch visually confirmed, focus detected, TextSet returned, text visually
confirmed, which protocol serviced each call). It never contains credentials.

### Native cross-check (pyatv's own tooling)

`atv.bat native <ip>` runs pyatv's `atvremote` with the **same credential store**:
`scan`, `features`, `app_list`, `text_focus_state`, `text_get` (read-only). Add
`--launch com.netflix.Netflix` and/or `--text-set "DESTINY TEST"` to also run those.
If atvremote succeeds where our command fails, the fault is in this wrapper; if both fail
identically, it is the device, pyatv, or the network.

Equivalent native commands (run from an activated venv; `STORE` = `data\pyatv_storage.json`):

| Purpose | Native command |
|---|---|
| scan | `atvremote --scan-hosts <ip> scan` |
| pair (Companion only) | `atvremote --storage-filename STORE --scan-hosts <ip> --protocol companion pair` |
| pairing wizard | `atvremote --storage-filename STORE --scan-hosts <ip> wizard` |
| features | `atvremote --storage-filename STORE --scan-hosts <ip> features` |
| app_list | `atvremote --storage-filename STORE --scan-hosts <ip> app_list` |
| launch_app | `atvremote --storage-filename STORE --scan-hosts <ip> launch_app=com.netflix.Netflix` |
| text_focus_state | `atvremote --storage-filename STORE --scan-hosts <ip> text_focus_state` |
| text_get | `atvremote --storage-filename STORE --scan-hosts <ip> text_get` |
| text_set | `atvremote --storage-filename STORE --scan-hosts <ip> text_set="DESTINY TEST"` |

Two warnings about pyatv's own tooling:

- **`wizard` pairs every protocol that needs pairing, including AirPlay.** To stay
  Companion-only use `pair` with `--protocol companion`.
- **`atvremote scan` prints stored credentials in full** (pyatv's service `__str__`
  includes `Credentials:` and `Password:`). Never paste raw `atvremote scan` output anywhere.
  `atv.bat native` redacts it.

### Security notes for the CLI

- Credentials live only in `data\pyatv_storage.json` (pyatv FileStorage), restricted to the
  current Windows user where possible. They are never printed or logged by this tool.
- Keyboard text is never logged (length only). `--debug` output is console-only.
- `data/`, `logs/`, `.env` are git-ignored. No telemetry, no cloud calls.

## Logs

`logs\atv_test.log` (rotating): timestamp, operation, IP, success, duration, error.

## 0.7.0 - visual redesign
New application shell, design system and pages; see docs/VISUAL_SYSTEM.md. Backend behaviour unchanged (one additive field: per-network scan progress).


## 0.8.0 - product polish
- **Branding**: the real Lines Dev Ltd logo ships in `app/static/brand/` (master kept untouched; rail, compact rail and favicon/app icons derived from it). The site logo is the customer/installation and never replaces it. About screen (click the version in the rail): "Developed by Lines Dev Ltd". © 2026 Lines Dev Ltd. All rights reserved.
- **Devices**: tick rows for a contextual bar (Launch application, Send command, Add to group, Reconnect, Diagnostics, Select all visible); combinable filters (platform, group, state, pairing, search).
- **Operation drawer**: every multi-device action shows "N / M complete", a result per device (Success, Offline, Not paired, Not supported, Failed), Retry failed and Stop.
- **Device drawer**: identity, state, connection, address, groups, current app, pairing (Pair / Re-pair), remote, application shortcuts, **Run health check** (network, provider, pairing, connection, command response, latency, application and text-input capability), Reconnect, Connection, Edit.
- **Logical applications**: pick "Netflix", each device launches its own platform's version; technical identifiers are under Advanced (Google TV package mapping is stored; Google TV launch itself is still not enabled in this build).
- **Quick actions** (Overview): saved target + action, e.g. Guest group -> Launch Netflix. No scheduling.
- Database schema v5 (additive: `favourites.android_id`, `fleet_actions`); automatic backup on upgrade.
- Fixed: the hidden attribute was overridden by component styles (a "Not paired" tag showed on paired devices).
- Design/preparation documents: `docs/LIVE_EVENTS.md` (SSE migration; polling unchanged), `docs/SECURITY_REVIEW.md` (what is stored unencrypted; Windows credential storage prepared in `app/services/secrets.py`, **not wired in**).
- No protocol code was changed.


## 0.13.0 - application accounts, readiness and central provisioning
Named streaming accounts (Guest Netflix), assigned to devices, groups or locations, a readiness matrix (verified / expected / attention / not installed / unknown), one-click sign-in per device and **Provision missing** for the fleet. Passwords go only into Windows DPAPI, never into the database, logs or support bundles, and the controller types them only when every safety gate is open. **Not hardware tested**: read `docs/APPLICATION_PROVISIONING.md` (capability matrix and the exact physical tests), `docs/APPLICATION_ACCOUNTS.md`, `docs/APPLICATION_READINESS.md` and `docs/SECRET_STORAGE.md`.

## 0.9.0 - application provisioning, phase 1 (research build)
Foundation for signing many Apple TV and Google/Android TV devices in to one streaming-service account. **Nothing logs in anywhere in this build.**
- **Application accounts** page: Netflix (research) with e-mail + password saved **only** through Windows DPAPI (refused if unavailable); Plex, Disney+ and Prime Video are listed as *Not implemented*. Credentials are *configured*, never *verified*.
- **Provision devices**: Selected / Group / All compatible, per-platform counts, controlled worker pool (default 4, 1-8, independent of remote-command concurrency). A right-hand operation drawer shows Device / Platform / State, Successful / In progress / Requires attention / Failed, Pause, Cancel, Retry failed.
- The Netflix provisioner launches the app and **asks the operator what the television shows** (Netflix home / Profile picker / Sign in / Activation code / Error / Other); an activation code can be typed by hand and is associated with that device. No credential is sent to a TV; no automatic authorisation.
- **Diagnostics -> Provisioning diagnostics**: per-device Available / Unavailable / Unknown report, native and Netflix text-input tests (operator-confirmed), Netflix provisioning test (8 stages), capability matrix with evidence levels (Implemented / Simulated / Hardware tested / Unsupported / Unknown), export of a redacted diagnostic report.
- **Google TV**: app launch implemented (androidtvremote2); text input (append only) and current-app reporting are an opt-in setting (library IME channel). Not hardware tested.
- Database schema v6 (additive; automatic backup; nothing re-paired). Central secret redaction for logs and events.
- Read `docs/APPLICATION_PROVISIONING.md` first: it lists what is implemented, simulated, hardware tested (only Apple TV launch, operator-reported), unknown, and the exact real-hardware tests to run next.
