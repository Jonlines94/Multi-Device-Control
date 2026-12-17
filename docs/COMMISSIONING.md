# Commissioning (0.10.0)

Commissioning takes a new device from "found" to "commissioned" through checked steps, for any platform. It never
commissions anything automatically: **[Complete commissioning] is always the operator's decision**, and it is only
available when every required stage has passed.

## Workflow

`DISCOVER -> SELECT NEW -> IDENTIFY -> NAME -> ASSIGN LOCATION -> GROUPS -> TAGS -> PAIR -> CONNECTION TEST ->
REMOTE TEST -> APP LAUNCH TEST -> TEXT INPUT TEST -> PROVISIONING STATUS -> HEALTH CHECK -> COMMISSIONED`

| Stage | What it checks | Required |
|---|---|---|
| Discover, Select new | Recorded when the device joins a session (it was found and chosen) | no |
| Identify | Platform, identifier and model are known | **yes** |
| Name | A friendly name other than the default | no |
| Assign location | A location node is assigned | no |
| Groups, Tags | Organisational | no |
| Pair | Control credentials exist | **yes** |
| Connection test | A real read-only command succeeds | **yes** |
| Remote test | A HOME key is accepted | **yes** (Not supported is acceptable) |
| App launch test | The test application launch is accepted | **yes** (Not supported is acceptable) |
| Text input test | Capability driven | no |
| Provisioning status | From the provisioning records | no |
| Health check | The calculated health | **yes** |

Stage states: `NOT_RUN`, `PASS`, `WARNING`, `FAIL`, `NOT_SUPPORTED`, `REQUIRES_ACTION`.
`NOT_SUPPORTED` is **never** a failure (a Google TV without text input does not fail the text test).

"Accepted" is not "seen". A key or launch the device *accepted* is a PASS carrying the note that it was not
visually confirmed. The operator can use **Confirm visually**, which records an override with a mandatory note and
marks it as operator-confirmed in the report.

Overall result per device: **READY**, **READY WITH WARNINGS** (a stage finished with a warning, fail or action
needed but every required stage is OK), or **NOT READY** (a required stage has not passed).

## Using it

1. Devices -> select devices -> **Commission**, or Commissioning -> **New session**, or **Commission** in the drawer.
2. **Pair** and **Name, location, groups** are shortcuts to the normal dialogs, then **Run checks** (or a single
   test). **Run checks on all** runs four devices at a time; one failing never stops the others.
3. Pick which application the launch test uses (default: the product's test application).
4. Add notes, open or download the **report**, then **Complete commissioning**.

## Sessions are saved

Every step is written to the database as it happens. Closing the browser or restarting the application loses
nothing; open Commissioning and continue the session.

## Report

An HTML report per device, opened in a new tab or downloaded: Lines Dev logo, the installation logo (if set),
device facts (anything unknown shown as UNKNOWN), every stage with its state, message and time, warnings, notes and
the footer "(c) 2026 Lines Dev Ltd. All rights reserved." The report is served with a strict CSP and **never
contains** passwords, pairing credentials, private keys, activation tokens or DPAPI data. Stage results pass
through the central redaction before they are saved.

## API

`GET /api/commissioning/meta`, `GET/POST /api/commissioning/sessions`, `GET/DELETE .../sessions/{id}`,
`POST .../sessions/{id}/devices`, `POST .../sessions/{id}/run`, `POST .../devices/{device_id}/run|confirm|complete`,
`PUT .../devices/{device_id}/notes`, `GET .../devices/{device_id}/report[?download=true]`.

## Status

IMPLEMENTED. Verified against the simulated Apple TV and Google TV worlds and demo devices.
**NOT HARDWARE TESTED:** the connection, remote, launch and text tests send real commands through the existing
dispatcher, so on hardware they behave exactly as the same commands do on the Control page, but this has not been
observed on a physical device. Whether a launch was *seen* can only be confirmed by a person.
