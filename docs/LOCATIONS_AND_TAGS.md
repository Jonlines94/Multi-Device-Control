# Locations and tags (0.10.0)

## Locations

A generic hierarchy under the installation (the "site"): **Site -> location -> location -> ...**. Each node has a
name, a type and optional notes. Types are labels only: `AREA`, `FLOOR`, `DECK`, `ZONE`, `ROOM`, `CUSTOM`. The
product contains no site-specific vocabulary; a yacht, a hotel and an office all use the same model
(for example `Main deck / Lounge`, `Floor 2 / Room 5`, `Building B / Reception`).

* The full path is derived (`Main deck / Lounge`) and shown in tables, the drawer, exports and the palette.
* A location can be renamed, retyped, annotated, and moved under another location (never under itself or one of
  its own descendants).
* **Deleting is protected.** A location with sub-locations cannot be deleted. A location that has devices cannot be
  deleted until you choose where those devices go (another location, or unassigned) **and** confirm. Empty
  locations delete after a simple confirmation.
* Older free-text locations (and the old "Locations, one per line" list) are converted into nodes on upgrade; the
  legacy text is kept in step with the path.

API: `GET/POST /api/locations`, `PATCH/DELETE /api/locations/{id}` (`reassign_to`, `confirm`),
`POST /api/locations/assign`, `PUT /api/sites/{id}`.

## Tags

User-defined plain-text labels, unique ignoring case. Tags are not colourful chips: they show as plain text in the
Devices table and the drawer. Create them in the device edit dialog or the selection bar's Tags action; filter by
tag in Devices; add or remove them in bulk. Deleting a tag removes it from devices and never touches the devices.

API: `GET/POST /api/tags`, `PATCH/DELETE /api/tags/{id}`.

## Bulk editing and renaming

Select devices in Devices, then **Location**, **Tags** (add or remove), **Maintenance**, **Add to group** or
**Rename**. A configuration snapshot is taken automatically before a bulk change that touches 5 or more devices
(Settings -> Backup & recovery to undo). **Rename** builds names as prefix + number + suffix, shows the exact
`old -> new` list, refuses clashes and empty names, and only renames after you have previewed it.

## Saved views

A view stores Devices **filters only** (search, platform, state, health, location, group, tag, maintenance, sort).
Never devices or selections. Views can be renamed, deleted and one can be the default, which applies when the
Devices page first opens.

## Status

IMPLEMENTED and covered by `tests/test_fleet0100.py` and the browser checks. Not hardware dependent.
