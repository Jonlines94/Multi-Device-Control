# Role model (0.10.0): documented, not enforced

The controller is a single-operator, local application. **Roles are not enforced in 0.10.0**: every request is
treated as ADMINISTRATOR and nothing is ever refused for role reasons. What exists is the permission map the API is
written against (`app/services/roles.py`), so enforcement can be switched on later by setting `ENFORCED` and
supplying a real identity, without touching endpoints.

| Role | Intended scope |
|---|---|
| OPERATOR | Remote control, launch applications, run saved actions, view devices, search, manage notifications |
| ENGINEER | Adds discovery, pairing, commissioning, diagnostics, maintenance mode, device editing, locations, tags, groups, views, bulk edits, snapshots, support bundle, CSV export |
| ADMINISTRATOR | Adds networks, credentials and provisioning accounts, backup and restore, snapshot restore, security settings, CSV import, device replacement and removal, database recovery |

`GET /api/system/roles` returns the role list, whether enforcement is on, and every action with its minimum role.
Settings -> General shows the three roles and states plainly that they are not enforced.

Why it is not enforced yet: there is no sign-in. Enforcing roles without an identity would be theatre. A real
implementation needs authentication first (a later phase), then enforcement of this same map.

Status: IMPLEMENTED as a permission map and a read-only description. **NOT enforced.**

## Screen Wall (0.11.0)

`screenwall.view` and `screenwall.control` are OPERATOR; `screenwall.edit` (slot assignment, move, clear) is ENGINEER;
`screenwall.manage` (create, rename, duplicate, delete, default) is ADMINISTRATOR. Documented and checked by the
endpoints, enforced only when `roles.ENFORCED` is switched on.
