# Discovery, groups and keyboard diagnostics (0.5.0)

## Discovery strategies (`app/services/discovery.py`)

| Strategy | What it does | Tag |
|---|---|---|
| Local discovery | pyatv multicast mDNS (Bonjour), ~4 s | `mdns` |
| Known networks | every enabled AUTO/MANUAL network scanned with `onboarding.run_range` (TCP 7000 -> AirPlay `/info` -> pyatv details): the **same** method as ADD BY IP | `network_scan` |
| Learned networks | networks added from the "search this network?" offer (same scan, shown as its own row) | `network_scan` |
| Known devices | direct check of each fleet Apple TV's saved IP | `cached` |

They run concurrently (`gather`); a failure in one never stops the others. Concurrency and per-address timeout come from
Settings (scan speed / per-address wait). Cancel stops all of them. Results are merged by Apple TV identifier (same IP
when an identifier is missing) so each device appears once, with all of its sources.

API: `POST /api/find` (optionally `network_ids`), poll `GET /api/scan/{id}`, cancel `POST /api/scan/{id}/cancel`,
`GET /api/discovery/status[?firewall=1]`, `POST /api/discovery/test`, `GET /api/networks/detected`,
`POST /api/networks/detect`, `GET /api/networks/suggestions`.

## Network detection

`network.local_interfaces()` reads adapters with `ifaddr` and classifies each (lan / vpn / virtual / loopback / link-local).
Only suitable LAN adapters become AUTO networks, using the real prefix length. Networks larger than 1024 hosts are
shown but not auto-added. A removed AUTO network is remembered and not re-added until RE-DETECT.
Nothing is hardcoded to any site or VLAN.

## Windows Firewall

The check (`network.firewall_report`) only **reads** `netsh advfirewall` and reports `ok` / `unknown` / `likely_blocking`.
It never changes the firewall. If Bonjour is blocked, the narrowest rule is shown as text for an administrator to run:
inbound UDP 5353 for this program on the Private profile only. No allow-all rules. Routed scans use outbound TCP
and need no inbound rule. An installer could offer that single rule with consent later.

## Groups

Schema v3: `groups(id, name NOCASE-unique, description, kind, rule, created_at)` and
`device_groups(device_id, group_id)` (PK both, cascade delete). Migration 2->3 converts the old single `grp` column
and the old settings list into groups and memberships. `kind='smart'` + `rule` are reserved; smart groups currently have
no members and refuse manual add.

## Keyboard diagnostics

From the pyatv 0.18.0 source: with no focused text field `text_get` returns `None` and `text_set` / `text_append` /
`text_clear` silently do nothing (no exception), and `text_focus_state` is event-driven and may be stale. The test
endpoint `POST /api/diagnostics/{id}/keyboard/{focus|get|append|set|clear}` therefore reads the field first, reports
`NO_FIELD` instead of a false success, and verifies writes by read-back (length and match only). Only the fixed
string `DESTINY TEST` is ever written; field content is never returned or logged.
