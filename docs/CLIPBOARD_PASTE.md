# Keyboard, clipboard paste and live keyboard (0.10.4, refined in 0.10.5)

Status: **IMPLEMENTED — REQUIRES HARDWARE VALIDATION.** Tested against the fake Apple TV / Google TV worlds and a headless Chromium only.

## What exists
`Control` page and the device drawer have a **Keyboard** panel for ONE device: text box + **Send**, **Paste to device**, **Clear TV field**,
**Sensitive input**, and **Enable live keyboard**. (Before 0.10.4 there was no text box or Live Keyboard — only keyboard diagnostics —
so a minimal version of both was built on the same pipeline.)

## Flow
Operator action → browser reads text (paste event, or the Paste button) → `POST /api/text/send` → sanitise → provider text command:
* Apple TV: Companion `text_append` (the command the diagnostics use). Focus is checked first with `text_get`; no field → nothing is sent ("PASTE FAILED").
* Google TV: Remote v2 IME `send_text` (no setting: the IME channel is requested automatically once the device is paired; append-only, max 200 characters). Remote v2 reports no
  focus, so nothing is invented and nothing is demanded (0.10.5 removed the “text field is open” checkbox): the panel shows Ready plus one line of small print, and
  results say TEXT SENT, never “appeared on the TV”. No ADB.

## 0.10.5 refinement
* `GET /api/text/{id}/status`: capability vs readiness (blocked by pairing / text input off / offline) and Apple TV focus ACTIVE / NOT ACTIVE / UNKNOWN (UNKNOWN is never treated as NOT ACTIVE); the panel polls it for Apple TV only, while visible.
* Not paired → “PAIR DEVICE TO USE KEYBOARD” with a button that opens the same pairing dialog.
* Live Keyboard (only while its surface has focus): printable → provider text input (50 ms batching on the open session), Ctrl+V → clipboard text,
  Backspace → `POST /api/text/key` (Apple TV rewrites the field via Companion `text_set`; Google TV sends a real Delete key), Enter → SELECT, arrows → remote navigation, Escape → stop.
* Typed characters skip the per-send focus read so typing stays immediate (Apple TV ignores text without a field).

Ctrl+V is **never** forwarded as a key. It is handled only on the Live Keyboard surface while it has focus; the text box keeps native Ctrl+C/X/V.

## Rules enforced server-side
* The server never reads the clipboard; no polling, no history, nothing sent without an operator action.
* One device: body `{device_id, expected_ip, text, ...}` with unknown fields forbidden (`device_ids` → 422). `expected_ip` must match the device record, else `TARGET_CHANGED`, nothing sent.
* Multi-line text: line breaks become one space (leading/trailing dropped); a newline is never Enter. Invisible control characters are removed and counted; lone surrogates are refused.
* Limits: 500 characters (Apple TV), 200 (Google TV), 5,000 raw; over → “Clipboard text is too large to send.”
* Unicode is passed through unchanged; nothing is silently altered beyond the sanitising above, which is reported in `sanitized`.
* The text is not in responses, console, audit trail, metrics, logs, the database, browser storage or the support bundle. Only counts are recorded
  (“Sensitive text sent - 12 characters - SUCCESS”). Sensitive mode additionally masks the box, never previews, and discards the payload (also on failure; no automatic retry).
* **Copy from device** is not offered: Google TV cannot read text, and Apple TV read-back is used only to compare lengths.

## Not verified on hardware
Apple TV search field accepting appended text and `text_get` focus detection (including secure/password fields, which may report no field);
Google TV IME delivery, Unicode handling, and behaviour when an on-screen keyboard is showing; clipboard permission prompts for **Paste to device** in the engineer's browser.
Python cannot guarantee that a string is wiped from memory; the payload is simply not retained.
