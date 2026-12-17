# Backup, snapshots and restore (0.10.0)

Settings -> **Backup & recovery**. Two different tools, for two different jobs.

## Configuration snapshots (quick, local)

A snapshot is an SQLite copy of the fleet database (devices, locations, tags, groups, views, settings, history)
kept in `data/snapshots/`. They are taken automatically before risky changes: a bulk edit touching 5 or more
devices, a device replacement, a CSV import of 20 or more rows, a restore (`pre-restore`) and an upgrade
(`migration`). You can also create one yourself with a note. The newest 20 are kept (`snapshot_retention`); the
newest pre-restore one is always kept. **Restore** puts a snapshot back (with a safety snapshot first and rollback
on failure).

## Backup packages (`.linesdevbackup`)

A zip with a `manifest.json` (product, app version, schema version, backup format, creation time, machine id, device
count, and every file with its category, SHA-256, size, and whether it is portable). Contents:

| Category | Portable to another computer? |
|---|---|
| database (`database/fleet.db`) | **Yes** |
| branding / settings | **Yes** |
| pairing credentials (optional) | Yes (they are files) |
| application account secrets (`machine/secrets.dpapi.json`, optional) | **No: machine-bound** |

**Machine-bound data is not pretended to be portable.** Application account passwords are encrypted with Windows
DPAPI for one Windows user on one computer. A package carries them only if you tick the box, and they are restored
only on the computer that made them. Restoring on another computer restores everything else and says plainly that
the accounts must be entered again; accounts without a stored secret are removed after the restore so the product
never claims a login it cannot use.

Pairing credentials and secrets are **off by default**. If included, treat the package as sensitive.

## Restore

1. Choose a stored package (Validate and restore) or **Restore from file...**.
2. The package is **validated first without changing anything**: ZIP integrity, manifest present and readable, this
   product, supported format, schema not newer than this build, safe file paths only, every file present, every
   checksum correct, a database present. A precise reason is shown if any check fails.
3. You see the manifest (what is inside, which parts are machine-bound), warnings (another computer, upgrade
   needed) and choose whether to restore credentials.
4. The database is migrated **on a copy**, a **safety snapshot** of the current state is taken, live device
   sessions are closed, the files are swapped under the database lock and a health check runs. If anything fails
   the previous state is put back (**rollback**). Other requests that change data get a clear "restore in progress".

## Recovery screen

If start-up checks fail the application opens **DATABASE REQUIRES ATTENTION** and does nothing destructive. From
there you can restore a snapshot or a backup package, or explicitly "keep the damaged file and start empty"; the
damaged file is renamed beside the new one and never deleted.

## API

`GET /api/database/health`, `GET/POST /api/snapshots`, `POST /api/snapshots/restore`, `DELETE /api/snapshots/{name}`,
`GET/POST /api/backups`, `GET /api/backups/{name}/download`, `POST /api/backups/inspect|restore`,
`POST /api/database/recover`.

## Status

IMPLEMENTED; migration, validation, checksum, rollback and machine-binding covered by `tests/test_ops0100.py`.
**DPAPI itself is NOT verified on real Windows in this build** (tests use a fake DPAPI and a fake machine id).
Restoring a package made on one Windows PC onto another has not been tried on real machines.

## Screen Wall data (0.11.0)

`screen_walls` and `screen_wall_slots` live in the database file, so backup packages, snapshots and restore include
them without special handling. Restoring brings the walls and their slot assignments back; a package from an older
schema is migrated on restore and gets the default "Main Wall".
