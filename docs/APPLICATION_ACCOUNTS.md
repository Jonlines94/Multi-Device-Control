# Application accounts and assignments (0.13.0)

An **application account** is a named streaming-service login that Fleet Controller can put on many televisions:
"Guest Netflix", "Crew Plex", "Owner Disney+". The operator works with those names. Bundle ids, package ids, Companion,
Remote v2, IME, protobuf, DPAPI and the rest stay inside the product.

**Honest status.** Nothing in this build has been run against a physical Apple TV or Google TV Streamer. Every item below is
IMPLEMENTED and covered by automated tests against simulated devices. Signing in on real hardware is the open acceptance
test; see `docs/APPLICATION_PROVISIONING.md`, section "Next physical tests".

## What an account is

| Field | Notes |
|---|---|
| Name | Friendly, 1 to 60 characters, unique per application (case-insensitive). **An e-mail address is refused as a name**, so an address never appears in a table, a log line or a notification. |
| Application | netflix, plex, youtube, prime, disney, hulu (catalogue, `app/provisioning/catalogue.py`). |
| Sign-in method | TEXT_CREDENTIALS, DEVICE_CODE, ACCOUNT_LINK, QR_ACTIVATION, USER_ACTION_REQUIRED, UNSUPPORTED. |
| Credentials | User name and password, accepted once, encrypted by Windows (see `docs/SECRET_STORAGE.md`). The database keeps only a secret reference and a masked hint (`g***@example.com`). |
| Notes / profile | Free text. The expected profile name is stored; selecting a profile on a television is not automated and does not block anything. |

API: `GET/POST /api/apps/accounts`, `PUT/DELETE /api/apps/accounts/{id}`. Responses never contain a user name, a password or a
secret reference. A credential state is reported instead: `NONE`, `OK`, `UNREADABLE_HERE` (the secret was made on another
computer or Windows user), `VAULT_UNAVAILABLE`.

## Assignment and inheritance

An assignment says "this application, on this device / group / location, uses this account". It stores configuration only.
Whether the television is actually signed in is a separate fact (`docs/APPLICATION_READINESS.md`).

Resolution for one device and one application, first match wins:

1. an assignment on the **device** (a device override),
2. an assignment on one of its **groups**,
3. an assignment on the nearest **location** up the tree (room, deck, site).

Two groups that give the same device different accounts are a **conflict**: the device is flagged and cannot be provisioned
until an assignment is placed on the device itself. An assignment is only allowed for an account that belongs to the same
application. API: `GET/PUT/DELETE /api/apps/assignments` (`PUT` accepts several `scope_ids`).

## Database (schema v10, additive, backed up before migration)

* `application_accounts` - names, secret reference, hint, method, profile, notes.
* `application_assignments` - application, scope (DEVICE / GROUP / LOCATION), scope id, account, expected profile; one row per application and scope.
* `device_application_state` - observed facts per device and application (installed, observed sign-in condition and who observed it, provisioned account, last verified, activation expiry, last error).
* `provisioning_history` - one row per attempt: device, application, account name, method, result, verified-by, error code. No secrets.

The legacy single-account-per-application table (`app_accounts`, 0.9.0) is left untouched. On start-up each legacy account is
copied into a named account ("Netflix account") that points at the same stored secret, so nothing has to be re-entered.

## Backup and restore

Accounts, assignments and facts live in the database and travel in every backup. The encrypted secrets file is **machine-bound**
(Windows DPAPI): a restore on the same computer and Windows user brings the passwords back; a restore anywhere else restores the
names and assignments and reports how many accounts need their password entered again. It never writes a password in plain text
to make a restore "work". See `docs/BACKUP_RESTORE.md` and `docs/SECRET_STORAGE.md`.

## Roles

`apps.view` (operator), `apps.signin` and `apps.assign` (engineer), `apps.accounts.manage` (administrator). Enforced only when
role enforcement is switched on, like every other action.
