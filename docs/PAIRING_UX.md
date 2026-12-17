# Pairing from the Devices page (0.10.5)

One pairing dialog (`static/js/pairing.js`, entry `pairstate.js: pairDevice`) and one backend (`/api/pair/start`, `/api/pair/finish`, credential persistence,
verification, single `pairing_state`) serve the Devices table, the device drawer, Discovery, Commissioning, the Wizard, Diagnostics, the Keyboard panel and the pairing queue.

* **Devices table:** Pairing column — `Paired`, or a `Pair` button (plus the failure label for CREDENTIAL_MISSING / INVALID / PAIRING_FAILED). Filter: Any / Paired / Not paired / Pairing failed. Updates live after pairing (device list reloaded; no page refresh).
* **Drawer:** Pairing is the first block; `Pair device` when needed. When paired, a small ⋯ menu offers Re-pair and Forget pairing — both ask for confirmation (`POST /api/devices/{id}/forget-pairing` also requires `confirm: true`).
* **Discovery:** `Add & pair` (add the device, then open the same dialog) and `Add only`.
* **Pairing queue:** several unpaired devices selected → “N devices require pairing” → a list paired one at a time (never in bulk or unattended).
* **Dialog:** Start pairing → code shown on the TV → enter code → Verifying credential and connecting → `PAIRED ✓`. Failures are plain reasons (Incorrect code, Pairing timed out, Credential could not be saved, Authenticated connection failed) with Try again; technical detail stays in Diagnostics.
* Persistence, verification and restart behaviour are unchanged from 0.10.3 (`docs/ANDROID_PAIRING.md`).

Not hardware verified.
