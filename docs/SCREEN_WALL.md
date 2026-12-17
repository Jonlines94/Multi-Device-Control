# Screen Wall (0.11.0)

A 5 column x 5 row multiviewer inside the controller: 25 positions (1-25, row by row, 1 top-left), each showing one
managed device chosen by the operator. The fleet can be larger than 25. **It is a status and control wall, not a
screen-mirroring wall: no device offers a screen source today, so tiles show metadata and say
SCREEN PREVIEW NOT AVAILABLE.** See `docs/SCREEN_CAPTURE_RESEARCH.md`.

Status: IMPLEMENTED and tested against simulated devices and a real browser (Chromium, 1366x768, 1920x1080 at
100% and 125%, 2560x1440). **Not hardware tested. No live screen viewing exists.**

## Using it

* Nav item **Screen Wall**. A fresh install has one wall, **Main Wall**, with 25 empty slots (`+ SELECT DEVICE`).
* Click an empty slot to choose a device (search by name; filter Apple TV / Google TV / group / location / online).
  The choice **saves immediately** - there is no Save or Apply. A device already on the wall is shown as
  `ALREADY ON THIS WALL - SLOT n` with a jump to that slot.
* Click a populated tile for the **expanded device view** (over the wall, no navigation): the same REMOTE, the same
  KEYBOARD component (Apple TV and Google TV alike) and the application shortcuts as the Control page, plus a large
  screen area that honestly says the preview is unavailable.
* **Edit wall** shows slot numbers 01-25 and per tile CHANGE DEVICE, CLEAR SLOT, MOVE TO SLOT... and SWAP WITH...
  Drag and drop does the same. Moving onto an occupied slot swaps; nothing is ever overwritten by a move.
* **Wall mode** hides the navigation rail and command bar for a clean 5x5; `Esc` leaves it. It is an application
  level mode (no browser fullscreen permission). Slot numbers and editing are not shown in it.
* Wall menu: new, rename, duplicate, delete, set default. The last wall cannot be deleted; the default wall asks for a
  second confirmation and another wall then becomes the default.

## Tiles

Populated: 16:9 screen area (neutral surface with name, platform, `ONLINE / OFFLINE / CONNECTING / WARNING`,
current application where the platform reports it, `SCREEN PREVIEW NOT AVAILABLE`) and a compact strip (name,
location, platform, status, application). **No IP, MAC, serial, pairing or protocol details** appear on a tile.
The current application is shown only for platforms with the CURRENT_APP capability (`APP UNKNOWN` if none is known).

Tiles are drawn from the central device state the app already refreshes every few seconds. **The wall adds no
polling loops**; connection, application, health, name and location changes update tiles without a reload.

A deleted device leaves the slot in place as **DEVICE REMOVED** with a SELECT REPLACEMENT button. A retired or
replaced device is treated the same way. The device **replacement** workflow moves wall assignments to the
replacement device (all walls, no duplicates).

## Layout

The grid is sized from the available area with CSS container units so all 25 tiles are visible with no vertical
scrolling and the 16:9 ratio is kept (checked at 1366x768, 1920x1080, 2560x1440 and 125% scaling).

## Storage

SQLite schema **v8** (additive; a backup is taken before the migration like every upgrade):

* `screen_walls(id, name, is_default, created_at, updated_at)`
* `screen_wall_slots(slot_id, wall_id, position, device_id, removed_name, display_options, created_at, updated_at)`
  with `CHECK position BETWEEN 1 AND 25`, `UNIQUE(wall_id, position)`, a partial `UNIQUE(wall_id, device_id)` where
  the device is not null, `wall_id -> screen_walls ON DELETE CASCADE`, `device_id -> devices ON DELETE SET NULL`.
* trigger `trg_wall_device_removed` records the name of a deleted device in the slot (`removed_name`).

The main wall is created when no wall exists. Walls live in the one database file, so **backup, snapshot and restore
include them** with no extra code; restore brings the walls back (and an older backup is migrated).

## API (`/api/screen-walls`, same conventions as the rest of the API)

| Call | Purpose |
|---|---|
| `GET /` / `POST /` | list walls / create |
| `GET /{id}` / `GET /{id}/state` | wall with its 25 slots / hydrated with device tiles and screen capabilities |
| `PATCH /{id}` / `POST /{id}/duplicate` / `POST /{id}/default` / `DELETE /{id}?confirm=true` | rename / duplicate / make default / delete |
| `PUT /{id}/slots/{pos}` / `DELETE /{id}/slots/{pos}` | assign a device / clear |
| `POST /{id}/slots/{pos}/move` `{to_position}` | move to an empty slot or swap with an occupied one |
| `POST /{id}/view` `{visible}` | the wall became visible / hidden (stream lifecycle) |
| `GET /capabilities[?device_id=]` | honest per-device screen capability and stream budgets |

Errors use the usual `{ok:false, code, message}` shape: `BAD_POSITION` (422, outside 1-25), `DUPLICATE` (409, with
`position`), `CONFIRM_DEFAULT`, `LAST_WALL`, `NOT_FOUND`.

## Roles (documented, not enforced - as for the rest of the product)

OPERATOR: view and control (`screenwall.view`, `screenwall.control`). ENGINEER: edit slot assignments
(`screenwall.edit`). ADMINISTRATOR: create / rename / duplicate / delete walls (`screenwall.manage`). Enforcement
switches on with `roles.ENFORCED`; the endpoints already call the check.

## Activity log

Written: wall created, renamed, deleted, device assigned, slot moved or swapped, slot cleared. **Not** written: wall
opened, tile refreshed, state updated.

## ScreenSource architecture (`app/services/screen_source.py`)

`SourceMode` = LIVE_STREAM | SNAPSHOT | APP_PREVIEW | METADATA_ONLY | UNAVAILABLE.
`BaseScreenSource`: `get_capabilities`, `start`, `stop`, `get_snapshot`, `get_stream_info`, `get_state`.
`get_screen_capabilities(device)` never raises. Every device is served by a metadata-only source
(`AppleTVScreenSource`, `GoogleTVScreenSource`, `HDMICaptureScreenSource` are placeholders that claim nothing).
`register_source(provider, factory)` plugs in a future legitimate source without touching the wall.

`ScreenStreamManager` is the lifecycle: opening a wall starts only the previews that exist (none today), leaving it
or hiding the app releases them all, a hidden wall never holds streams, reference counting lets an expanded tile
request EXPANDED quality (`QUALITY_PROFILES`: TILE about 480 px / 5 fps / 400 kbit/s, EXPANDED about 1280 px / 15 fps /
3 Mbit/s). This is architecture only and is tested with a fake source.

## Not done / limits

No picture of any device, no snapshot, no LIVE or MIRRORING wording, no hardware-specific capture integration. The
Google TV text-entry problem is a separate **release blocker** and is not changed or solved by this feature.
