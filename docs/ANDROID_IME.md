# Google TV text input: Android TV Remote v2 IME (0.10.6)

**Status: IMPLEMENTED, REQUIRES HARDWARE VALIDATION. Nothing here has been run on a real Google TV Streamer 4K.**
Google Cast is not used, not required and not referenced. Cast stays OFF.

## The old Settings toggle
`android_ime` (Provisioning settings, default off) decided only whether OUR provider built `AndroidTVRemote(..., enable_ime=...)` with IME on. It was an
application-level flag introduced in 0.9.0, not a protocol requirement and nothing to do with Cast. The library documents `enable_ime` as "Needed for getting
current_app. Disable for devices that show 'Use keyboard on mobile device screen'", and `send_text` warns it may not work while a virtual keyboard is on screen;
the flag was a caution against those. With IME not requested the TV never negotiates the IME feature, so text sent to it had no effect: the probable reason
for "TEXT SENT" with nothing on screen. Removed in 0.10.6; the provider always passes `enable_ime=True`.

## Installed library (androidtvremote2 0.3.2)
* Text API: `AndroidTVRemote.send_text(text)` (append; builds a `RemoteImeBatchEdit` from the TV's last `ime_counter` / `ime_field_counter`). `send_key_command("DEL")` is used for backspace.
* Negotiation: the requested `Feature` flags are intersected with what the TV advertises; IME = bit 4 of `_remote_message_protocol._active_features`.
* `RemoteImeKeyInject`: only updates `current_app`. `RemoteImeBatchEdit`: stores the counters. `RemoteImeShowRequest` (carries `RemoteTextFieldStatus`): NOT handled
  by the library (dropped as "Unhandled").
* There is no message meaning "field closed", so INACTIVE cannot be derived.

## What we expose
`app/providers/android_ime.py` wraps `RemoteProtocol._handle_message` (read-only, idempotent) and records counts/counters/times:
ACTIVE after a show request carrying a field status; back to UNKNOWN when a different foreground app is reported; otherwise UNKNOWN. INACTIVE is reserved and never produced.
UNKNOWN never blocks sending. A send is refused only when the TV positively did not negotiate IME (`IME_NOT_NEGOTIATED`).

Readiness: NOT PAIRED / DISCONNECTED (connects on demand) / IME NOT NEGOTIATED / READY. Diagnostics: Diagnostics > Google TV keyboard channel (`GET /api/diagnostics/{id}/ime`).

## Unvalidated (needs the real device)
* That the Streamer negotiates IME and that `send_text` appears in native Search; whether the 'Use keyboard on mobile device screen' behaviour appears with IME on.
* That a show request really arrives when a field opens, and when ACTIVE/UNKNOWN appear in practice.
* Accepted characters, Unicode, punctuation, Backspace behaviour; per-application compatibility (Netflix, YouTube, Plex) - record each separately.
* Fragility: relies on a private method and `_active_features`; re-check on a library upgrade (tests exercise the real classes).

# 0.10.7 - source trace and hardware tooling (androidtvremote2 0.3.2, read from the installed package)

**Nothing below has been run against the real Google TV Streamer 4K. The questions "is a show request received", "is a text-field status received" and
"why did the earlier send fail" can only be answered from the timeline captured on that device.**

## Trace
1. `AndroidTVRemote(client_name, certfile, keyfile, host, api_port=6466, pair_port=6467, loop=None, enable_ime=True, enable_voice=False)`.
2. `enable_ime` becomes `Feature.IME` (bit 4) in `RemoteProtocol._active_features`. The controller always passes `True` (the only construction site is `AndroidTVProvider.make_remote`; pairing in `PairingSession` uses the same factory but never reaches the control channel).
3. `send_text(text)`: raises ValueError on empty text; builds `RemoteImeBatchEdit(ime_counter=self.ime_counter, field_counter=self.ime_field_counter, edit_info=[RemoteEditInfo(insert=1, text_field_status=RemoteImeObject(start=len-1, end=len-1, value=text))])` and queues it. It returns immediately; the protocol has no acknowledgement.
4. `RemoteImeShowRequest` (message 22, carries `RemoteTextFieldStatus{counter_field, value, start, end, int5, label}`): NOT handled by the library ("Unhandled" debug line only).
5. `RemoteTextFieldStatus`: never read by the library, in a show request or in a key inject.
6. `RemoteImeBatchEdit` construction: only in `send_text`, as above.
7. `field_counter` (`ime_field_counter`): initial 0; set only from a RemoteImeBatchEdit received from the TV.
8. `ime_counter`: initial 0; set only from a RemoteImeBatchEdit received from the TV.
9. Session: authenticated TLS on 6466, `remote_configure` exchange (our features AND the TV's), `remote_start`. A client that stays silent is dropped after 16 s unless the TV's pings arrive (they do, every 5 s).
10. State needed before `send_text` can be correct: a `RemoteImeBatchEdit` from the TV for the field that is focused. Without one both counters are still 0. Whether the Streamer sends one when Search opens (or only after the first edit), and whether a show request alone is enough, is the open hardware question.

## Open hypothesis (not product behaviour)
If the Streamer announces a field with a show request only, `send_text()` goes out with field_counter 0 and the TV may ignore it. Library reports success; the screen stays empty
(cause D/E, then I). `tools/ime_direct_test.py --seed-field-counter` tests exactly this by copying the show request's counter into the library before sending.
The controller does not do this by itself until the hardware shows it is needed.

Another candidate: a session opened only at SEND time never sees the field announcement. `Connect and listen` in the IME Test keeps a session open beforehand.

## Tools
* Diagnostics > Google TV IME Test: Connect and listen, event timeline (message types, counters, lengths, never field or typed text), SEND TEST TEXT (always `GOOGLE TV TEST`), operator confirmation, A-J cause table.
* `imetest.bat <ip>` / `python tools/ime_direct_test.py <ip>`: androidtvremote2 used directly with the stored credential, bypassing the controller's keyboard layer.
* The library's own debug log is NOT enabled anywhere: it prints on-screen field text and the text we send.
* Result levels: TEXT COMMAND SENT (handed to the library) / TV RESPONDED WITH IME TRAFFIC (not proof) / TEXT VISUALLY VERIFIED (operator answered on the TV). "Confirmed by protocol" does not exist because the protocol has no acknowledgement.

# 0.10.8 - "TEXT SENT" was misleading: readiness gate, honest states, trace

**Status: IMPLEMENTED, REQUIRES HARDWARE VALIDATION. The pass condition is the text appearing on the physical Google TV Streamer 4K. No hardware result exists yet.**

## What was wrong in the product (provable from the source, independent of the TV)
* `send_text()` only queues a message. Our API turned "no exception" into SUCCESS / "TEXT SENT". That claim was false by construction.
* The library fills `ime_counter` / `ime_field_counter` only from a RemoteImeBatchEdit sent BY THE TV. We called `send_text` on a session that might never have received one, so the message could go out with counters 0/0.
* Sessions are persistent, but a session opened at send time had no chance to receive the TV's IME state before we sent.

## Changes
* **Readiness gate.** IME READY = IME negotiated AND a RemoteImeBatchEdit received in THIS session. `send_text` first waits (bounded, 5 s, `AndroidTVProvider.ime_wait`) for that state; if it never arrives nothing is sent and the result is `IME_NOT_READY` ("KEYBOARD NOT READY - OPEN A TEXT FIELD ON THE TV, THEN TRY AGAIN"). A show request alone is reported as SHOW_REQUEST_ONLY and also does not pass the gate.
* **Same session.** The wait and the send use the one persistent managed `AndroidTVRemote` (the only construction site is `AndroidTVProvider.make_remote`, `enable_ime=True`; a test asserts one connection serves status, listen, send, backspace and diagnostics).
* **Send states.** Normal API: `COMMAND_QUEUED` + `visual_confirmation_required`, message "TEXT COMMAND SENT" / "PASTE COMMAND SENT" (never "entered"). Diagnostics add `PROTOCOL_SENT` (watched 2 s: no RemoteError, connection still open), `PROTOCOL_ERROR` (RemoteError or closed connection after the send), `IME_NOT_READY`. Every one of them still needs VISUAL CONFIRMATION.
* **Fields change.** Counters are never cached by us: the library's values follow every RemoteImeBatchEdit; a show request with a different counter than the library holds is flagged ("TV announced a different field counter"). A new session starts with no IME state.
* **Trace (Diagnostics > Google TV IME Trace).** START IME TRACE, live timeline, REMOTE CONFIGURE / REMOTE START received, features requested / TV supports / ACTIVE features sent (and whether IME is among them), IME READY / IME COUNTER / FIELD COUNTER / TEXT FIELD SIGNAL before the send, counters used and text length at send, counters afterwards, RemoteError (only the TYPES of the message it refers to: the TV echoes the rejected message, which holds our text), CONNECTION CLOSED. SEND GOOGLE TV TEST; "Send using show-request counter (experiment)"; operator observations ("Use keyboard on mobile device screen", normal TV keyboard still shown).
* **Direct tool** `tools/ime_direct_test.py` / `imetest.bat`: same gate (prints IME READY / counters / TEXT FIELD SIGNAL, "IME SESSION NOT READY" and sends nothing), `--force-send` (send anyway with uninitialised counters), `--seed-field-counter` (experiment), `--delete N` (KEYCODE_DEL presses).
* **Apple TV keyboard trace** (Diagnostics > Keyboard diagnostics > Apple TV keyboard trace): Companion connected, TextFocusState, TextGet / TextSet / TextAppend / TextClear availability. Apple TV sending code is unchanged.

## Physical test order (Cast stays OFF)
1. Pair, START IME TRACE, HOME works.
2. Open native Google TV Search. Read the timeline: did RemoteImeShowRequest / RemoteImeBatchEdit arrive, with which counters? Did the TV show "Use keyboard on mobile device screen"?
3. SEND GOOGLE TV TEST. If IME SESSION NOT READY: run again with the experiment button, then `imetest.bat 10.48.52.40 --force-send`, and send the three timelines back.
4. Only after text appears: Live Keyboard, paste, backspace (`--delete 3`), field change, reconnect, controller restart; then Netflix / YouTube / Plex one at a time.

## 0.10.9 — text transport investigation
See `GOOGLE_TV_TEXT_RESEARCH.md`. New: full-structure observation of inbound and outbound `RemoteImeBatchEdit` (zero values shown), IME target tracking from
`RemoteImeKeyInject`, stale-target warning, and the engineering **Google TV Text Transport Test** (methods A, B1–B5, C) with protocol status and visible result recorded separately.
Only the engineering texts (GOOGLE TV TEST, ABCDEF, abcdef, 123456, hello world, test@linesdev.com) can be sent from it; user text is never logged.

## 0.10.11 — GoogleTVImeSession
Readiness is now per *generation* of the TV's text target (see `GOOGLE_TV_TEXT_RESEARCH.md` §15–§18). READY = IME negotiated AND the TV described its current target (batch edit and/or text-field status);
an app or field change ends the generation (STALE until described again). The default transport is `session`; `native` and `reference` remain for comparison in the Text Lab. UNVERIFIED on hardware.
