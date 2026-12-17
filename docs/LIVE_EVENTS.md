# Live events: migration design (0.8.0)

**Decision for 0.8.0: polling stays operational. Nothing was changed.** The design below is ready to build in a
later phase. Moving to push now would touch the connection layer and every page's refresh path in the same build
as a large UI change, and the existing polling is not what limits the product today.

## What polls today
| Where | Interval | What it reads |
|---|---|---|
| `main.js` refresh | 6 s | `/api/status`, `/api/devices` (+ groups), favourites, settings, branding |
| Overview | 4 s | `/api/console?after=N` (activity lines) |
| Diagnostics page | 1.5 s | `/api/console`, `/api/connections` |
| Device drawer | 3 s | `/api/connections?ids=` |
| Remote panel | 2 s | `/api/connections` (power / connection state) |
| Network scan | per job | `/api/scan/{id}` progress |

Cost: a handful of small local requests per second while the app is open. On `127.0.0.1` that is not a load
problem. The real costs are **latency** (a device that drops is shown up to 6 s late) and **granularity** (a
40-device operation is shown by the browser fanning out calls, not by the server telling us what happened).

Bulk operations (0.8.0) are already event-shaped on the client: `operations.js` updates one row per finished
device. When the server can push operation progress, only the source of those updates changes.

## Target: Server-Sent Events (SSE), one stream
SSE rather than WebSocket, because every flow is **server → browser**; commands still go over the existing
POST endpoints (which already carry the CSRF header and host check). SSE is plain HTTP, reconnects by itself,
needs no new dependency (Starlette `StreamingResponse`) and passes the existing security middleware.

`GET /api/events?after=<last_id>` (`text/event-stream`), one connection per browser tab.

Every event: `id` (monotonic, shared with `EventLog`), `type`, `data` (JSON). Types:

| type | payload | replaces |
|---|---|---|
| `device.state` | `{id, status, paired, current_app, last_seen}` | 6 s `/devices` poll |
| `device.connection` | `{id, state, latency_ms, last_error}` | 1.5–3 s `/connections` polls |
| `device.changed` | `{id}` (added / edited / removed; the client refetches that device) | full list refetch |
| `groups.changed` | `{}` | groups refetch |
| `discovery.progress` | `{job, stage, done, total, found}` | scan polling |
| `operation.progress` | `{op, device_id, status, detail, done, total}` | client fan-out bookkeeping |
| `diagnostic.step` | `{device_id, key, status, summary}` | health check steps |
| `console.line` | the existing activity line | `/console` polling |
| `hello` / `ping` | `{server_version}` every 20 s | liveness |

## Server side (additive)
1. `services/events.py` already owns a ring buffer (`EventLog`). Generalise it to a small `EventBus`:
   `publish(type, data)` assigns an id, appends to the ring (last ~500) and wakes subscribers
   (`asyncio.Queue` per subscriber, bounded; a slow client is dropped, never blocks the publisher).
2. Publish from the places that already mutate state: `apply_results` / `apply_conf` (device state),
   `ConnectionManager` state changes (connection), group/device CRUD endpoints, the discovery job loop.
   These are one-line `bus.publish(...)` calls after the existing DB write. **No protocol code changes.**
3. `GET /api/events` streams from the subscriber queue; `Last-Event-ID` / `after` replays missed events from
   the ring so a reconnect does not lose state; if the gap is larger than the ring, send `resync` and the
   client does one full refetch (today's behaviour).
4. Server-side operations (optional, later): `POST /api/operations` runs the fan-out on the server and
   publishes `operation.progress`, so a bulk run survives a page reload. Until then the browser fans out.

## Client side
1. `live.js`: one `EventSource('/api/events')`, mapped onto the existing `state.js` bus
   (`emit('devices')`, `emit('status')` …). Pages already render from that bus, so **pages do not change**.
2. Keep polling as the fallback: while the stream is down (or not yet connected) the existing 6 s refresh
   runs; when the stream is up, the interval is stretched to 60 s as a safety net. The UI must work with the
   stream blocked (proxies, antivirus) exactly as it does today.
3. Per-feature cut-over, each behind a setting that defaults to polling: device state → connections →
   console → discovery → operations → diagnostics. Each step can be reverted by turning the flag off.

## Risks and how they are contained
- **Hidden coupling**: some pages assume `devices` events arrive every 6 s (keyed row cache, filter signature).
  Event bursts must be coalesced client-side (one `requestAnimationFrame` per type).
- **Runaway streams**: bounded queues, one stream per tab, heartbeat, server closes on shutdown.
- **Windows firewall / AV buffering** of `text/event-stream`: send a 2 KB comment preamble and flush on every event.
- **Security**: GET-only, same host check as the rest of the API, no secrets in any payload (the same redaction as
  `/api/devices`).

## Test plan (when built)
Unit: bus ordering, ring replay, slow-subscriber drop. API: stream yields `hello`, a state change produces
`device.state`, `after=` replays. Browser: block `/api/events` and confirm the app behaves exactly as 0.8.0;
kill/restart the server and confirm resync.
