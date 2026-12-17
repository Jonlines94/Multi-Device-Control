# Google TV Streamer text entry — Remote v2 research (0.10.9 / 0.10.10)

Status: **ROOT CAUSE NOT PROVEN.** `send_text()` is protocol-sent on the Google TV Streamer 4K but no text appeared on the television. Nothing in this
document is hardware proof; the display of text on the physical TV is the only pass condition. Cast is disabled by policy and is not used.

## 1. What is exactly known (source, androidtvremote2 0.3.2 — the newest release on PyPI)
* `AndroidTVRemote(..., enable_ime=True)`; the library requests features PING, KEY, IME, (POWER, VOLUME, APP_LINK); active features = requested AND TV support.
  The TV in the trace supports PING, KEY, IME, VOICE, UNKNOWN_1, POWER, VOLUME, APP_LINK; IME was negotiated.
* `send_text(text)` builds `RemoteImeBatchEdit{ ime_counter = self.ime_counter, field_counter = self.ime_field_counter,
  edit_info = [ RemoteEditInfo{ insert = 1, text_field_status = RemoteImeObject{ start = len-1, end = len-1, value = text } } ] }`, queues it with
  `_send_message` and returns. There is **no acknowledgement**; return means *queued*.
* The two counters are set **only** when the TV sends a `RemoteImeBatchEdit` (they start at 0). `RemoteImeKeyInject` only updates `current_app`;
  `RemoteImeShowRequest` is not handled by the library.
* Installed schema: `RemoteImeBatchEdit{ime_counter=1, field_counter=2, edit_info=3}`, `RemoteEditInfo{insert=1, text_field_status=2}`,
  `RemoteImeObject{start=1, end=2, value=3}`, `RemoteImeKeyInject{app_info=1, text_field_status=2}`,
  `RemoteAppInfo{counter=1, … label=10, app_package=12}`, `RemoteTextFieldStatus{counter_field=1, value=2, start=3, end=4, int5=5, label=6}`.
  This schema decodes the real traffic from the Streamer correctly (the trace parsed). Third-party (Go) projects number some fields differently.
* `RemoteImeKeyInject` is **TV → client metadata**: which app owns the IME target (`app_info.app_package`, `label`) and the target field's state
  (`text_field_status`). It is not a command and the controller never sends it.
* Key injection (`RemoteKeyInject`, KEYCODE + direction SHORT / START_LONG / END_LONG) is a separate, working channel: D-pad, SELECT/ENTER and DEL work on the Streamer.

## 2. What the hardware trace shows
* Incoming batch edits `(ime,field)`: (1,1) → (0,1) → (1,1). Our sends used counters 1/1 with 6, 5, 1, 14, 14, 14 characters. No text appeared.
* The TV shows "USE KEYBOARD ON MOBILE DEVICE SCREEN" and the normal on-TV keyboard stays visible.
* The IME target packages reported: `com.google.android.tv.remote.service`, `ar.tvplayer.tv`, `com.google.android.apps.tv.launcherx`.
  **The field events in the trace belonged to `ar.tvplayer.tv` (a third-party app), not to the native launcher.** The test must be repeated in the native Google TV Search field.

## 3. Hypotheses (each testable with the transport test; none confirmed)
| # | Hypothesis | Test |
|---|---|---|
| H1 | The counters we hold belong to a different IME target than the focused field (stale / wrong target) | matrix shows CURRENT IME TARGET and warns when the target changed after the counters |
| H2 | The caret convention is wrong (`start=end=len-1` is the library's choice; a caret after the text, or 0, may be what the TV applies) | B2, B3 |
| H3 | The TV expects the field counter of the key-inject target (`text_field_status.counter_field`), not the batch-edit's | B4 |
| H4 | The TV expects the *next* IME counter (client increments after each edit) | B5 |
| H5 | The Google Virtual Remote Keyboard IME (`com.google.android.tv.remote.service`) is not the active IME of the focused field, so batch edits go to a service that is not attached (Home Assistant issue #94063 reports the same symptom and workaround of disabling that IME on the TV) | operator observation of the message + keyboard; then C |
| H6 | The Streamer accepts printable input only as key events | C |

B1 is a control (must equal A byte-for-byte). A hypothesis is only rejected by a VISIBLE FAIL on the television with a verified target and fresh counters.

## 4. Research limits
* GitHub history, releases, issues and PRs of `tronikos/androidtvremote2` could not be read from this environment (requests unanswered). 0.3.2 is the newest PyPI release.
* Public reports found (wiki / Home Assistant) say insertion at the end uses `start=end=len-1`, that text may replace/not work when an on-TV keyboard is open,
  and that disabling the "Virtual Remote Keyboard" IME fixes the "Use keyboard on mobile device screen" message. No public report of `send_text` working on a Google TV Streamer was found.
* No traffic was intercepted and no private Google interface is used.

## 5. How to test (hardware)
Diagnostics → Google TV device → **Google TV Text Transport Test**, or `python tools/ime_direct_test.py <ip> --method A|B1|B2|B3|B4|B5|C`.
Open the **native Google TV Search** field, confirm CURRENT IME TARGET is the launcher, run ONE method, look at the television and press TEXT APPEARED / NO TEXT.
Protocol status (SENT / PROTOCOL ERROR / REFUSED) and visible result (VISIBLE PASS / VISIBLE FAIL) are stored separately.


---
# 0.10.10 — reference implementation comparison, Text Lab, routes C–F

Still **NOT hardware verified**: this environment cannot reach 10.48.52.40, so none of the methods below has been run on the physical Streamer from here.
PASS means characters physically appeared in the intended text box.

## 6. Independent implementations read (source, not hearsay)
* `@kud/androidtv-remote` 0.1.2 (MIT, TypeScript, derived from `louis49/androidtv-remote` 1.0.10, MIT) — full source of `dist/index.js` and `remotemessage.proto` read from the npm tarballs.
* `louis49/androidtv-remote` 1.0.10 — the parent project; it parses IME messages but has **no text-sending method**.
* `drosoCode/atvremote` (Go) — README documents key emulation only; nothing about text input.
* `tronikos/androidtvremote2` 0.3.2 (the library we use) — installed source.

## 7. Technical comparison (androidtvremote2 vs kud/androidtv-remote)
| | androidtvremote2 0.3.2 | kud/androidtv-remote 0.1.2 |
|---|---|---|
| IME negotiation | requests `IME` bit in `remote_configure` (`code1` = requested & TV-supported) | always answers `code1 = 622` regardless of what the TV advertised |
| Feature set offered | PING, KEY, IME, POWER, VOLUME, APP_LINK (VOICE only if `enable_voice`) = 615 | KEY, IME, **VOICE**, POWER, VOLUME, APP_LINK = 622 (no PING) |
| `remote_set_active` | `active = _active_features` | `active = 622` |
| `device_info` in configure | `unknown1=1, unknown2="1", package_name="atvremote", app_version="1.0.0"` — no model/vendor | adds `model` and `vendor` |
| IME show request | not handled | logged only |
| IME key inject | stores `current_app` | emits `current_app` |
| Field status | not tracked | not tracked |
| IME counter / field counter | copied from the TV's latest `RemoteImeBatchEdit`; start at 0 | the same; start at 0 |
| Counter update after our send | none | none |
| Acknowledgement / waiting | none | none |
| Selection start / end | **len − 1** (both) | **len** (both) |
| Insert flag | `insert = 1` | `insert = 1` |
| Batch edit construction | `RemoteImeBatchEdit{ime_counter, field_counter, edit_info[RemoteEditInfo{insert=1, text_field_status=RemoteImeObject{start,end,value}}]}` | identical structure |
| Timing / field-change handling | none (no gating) | none |
| Replace semantics | none (append only) | none |

**Material differences for text delivery: (1) the caret position (len−1 vs len) and (2) the feature bitmask offered at configure (kud offers VOICE).**
Everything else in the text path is identical, including the (lack of) counter updates and acknowledgements. Neither library does any IME-target tracking.

Wire check (automated test, runs when `npm install` was done in `tools/reference_remote_test`): kud's encoder output for `("GOOGLE TV TEST", 3, 2)` is byte-identical to our
`android_text.batch_edit_message(3, 2, text, caret=len)` (hex `21aa011e080310021a1808011214080e100e1a0e…`). So the reference transport sends exactly what kud sends.

## 8. What was implemented (and what was not)
* `AndroidTextTransport` interface (`app/providers/android_text.py`): `native` (library `send_text`, current default) and `reference` (kud-equivalent message). `device.send_text()` does not know which is underneath.
* A separate **feature profile** (`default` | `reference` = offer VOICE as kud/louis49 do), applied on a new session.
* **Google TV Text Lab** (Diagnostics, Google TV only): A (native), B1–B5 (explicit batch-edit variants; **B2 = the reference message**), C (key events), **REF** (record the result of the independent Node tool), feature profile switch, product-transport switch.
  The product transport can only be switched to one that has a recorded VISIBLE PASS on that TV in the session; protocol success never counts.
* `tools/reference_remote_test/kud_text_test.mjs` runs `@kud/androidtv-remote` against the SAME TV using the credential the controller already stored (`python tools/ime_direct_test.py <ip> --print-paths`). Development only; the library's debug logging (which prints field text) is never enabled.
* Not done: vendoring or patching androidtvremote2 (no evidence it is needed: the override is a 10-line transport that uses the library's own protocol object; see §9), a Bluetooth implementation, any default change.

## 9. Library patch or override?
An override is appropriate and already in place: the transport builds the message with the library's own protobuf classes and sends it through the library's own `_send_message` on the library's own session
(keeps pairing, ping handling, reconnect, TLS and the observers). It depends on two private names (`_remote_message_protocol`, `_send_message`) that the library itself uses internally; both are pinned by tests and by
`androidtvremote2==0.3.2`. Forking/vendoring the whole library is not justified unless the lab shows something beyond caret/feature differences.
If a later upstream release fixes the caret (or exposes a public method) the `native` transport simply becomes correct again.

## 10. Route D — what public knowledge says
The Remote v2 protocol is only documented by open-source reverse-engineering (the projects above and the protobuf files in them). No Google specification describes the IME sequence. The official remote types because the TV shows
its own "Use keyboard on mobile device screen" mode, which means the TV enables a remote-IME path; the open-source clients reproduce the same message types, but their text path has only ever been reported working on some devices.
No MITM, TLS interception or private credential was used or is proposed.

## 11. Route E — Bluetooth HID feasibility (research only, nothing implemented)
* **Possible in principle on Windows**: the open-source project `abhishek-raj/windows-ble-hid` turns a Windows 10 2004+ PC into a BLE HID keyboard (HID-over-GATT) using WinRT `GattServiceProvider`, with no driver on the target. It needs a Bluetooth radio that supports the LE **peripheral** role.
* **Caveats reported by that project**: a Windows host sees two identities (LE and Classic) and must bond to the right one; after an app restart a Windows host may reconnect to the Classic identity and need re-pairing. Google TV behaviour with such a peripheral is untested here.
* **One-time TV interaction**: pairing an accessory needs the TV's Remotes & Accessories → Pair accessory screen and a person at the TV (for each TV).
* **Scale (inference, not measured)**: a single PC radio cannot be expected to hold 40+ simultaneous bonds, and Bluetooth range through a 100 m yacht's cabins is not a design basis. A controller PC would need one radio per few TVs and be in range of each. This makes it a poor fit for "DOWNLOAD / INSTALL / PAIR / USE" across a fleet.
* **Verdict**: not preferred. Keep only as a documented fallback for a single TV that cannot do Remote v2 text.

## 12. Route F — other local, supported mechanisms
| Mechanism | Local | Needs no ADB/DevMode/Cast | Verdict |
|---|---|---|---|
| Remote v2 IME (this work) | yes | yes | preferred, being qualified |
| Remote v2 key events (KEYCODE + Shift) — Lab method C | yes | yes | legitimate; slow-ish; layout-independent for ASCII only; good emergency path for short strings |
| Bluetooth HID keyboard | yes | yes | feasibility in §11; not preferred |
| USB keyboard / HID dongle on the TV | yes | yes | needs hardware at every TV; not zero-config |
| HDMI-CEC | yes | yes | no text channel |
| Google Cast / Google Home APIs | cloud/Cast | **no** (Cast disabled by policy) | rejected |
| ADB / Developer Mode | yes | no | rejected |
| On-screen-keyboard D-pad traversal | yes | yes | emergency fallback only, rejected as the normal method |

## 13. Recommended production architecture
Persistent Remote v2 session (androidtvremote2: pairing, TLS, keys, reconnect) → `AndroidTextTransport` chosen per device/firmware → **primary**: the transport the Lab proves with a VISIBLE PASS on the physical TV
(`reference` caret first, with feature profile `reference` if required) → fallback chain only if the Lab shows a firmware where IME text cannot work: Remote v2 key events (method C) for short ASCII strings.
Bundling: the Windows installer must embed Python and the dependencies; the Node reference tool is **never** part of the customer install (if Node ever proved to be required, port the proven message into the backend instead — it is only a protobuf message).
No Settings toggle: the transport is negotiated/selected without operator interaction; the Lab choice is stored in a small engineering file, not exposed as a setting.

## 14. Next hardware steps (in this order, one at a time, native Google TV Search focused, CURRENT IME TARGET = launcher)
1. Lab **B2** (the reference message) → record TEXT APPEARED / NO TEXT. 2. `node kud_text_test.mjs` (REF) → record. 3. If B2 and REF both fail: switch feature profile to **reference**, reopen the field, repeat B2. 4. Lab **C**.
Interpretation: B2 pass ⇒ the caret was the cause (set Product transport = reference). REF pass but B2 fail ⇒ something outside the message (feature offer / device_info / connection behaviour) — compare with the profile switch. Both fail and C passes ⇒ Remote v2 IME text is not accepted by this firmware; use C as the transport.

---
# 0.10.11 — GoogleTVImeSession (full keyboard session) and Live Keyboard behaviour

Still **NOT hardware verified**. Nothing below was run on the physical Streamer; the Lab results for each transport are *unknown*. Root cause: **not proven**.

## 15. Did the library "drop RemoteImeShowRequest", and does it matter?
* androidtvremote2 0.3.2 has no handler for `remote_ime_show_request`; it is ignored. Its `RemoteTextFieldStatus` (counter_field, start, end, value, label) never reaches the library's counters, and `RemoteImeKeyInject.text_field_status` is ignored too (only `app_info.app_package` is used).
* **The real trace contains no RemoteImeShowRequest at all** — only `RemoteImeKeyInject` (several packages) and `RemoteImeBatchEdit` (1,1)→(0,1)→(1,1). So in that run a dropped show request cannot have been the cause. It *can* matter on other firmware/fields, so the controller now consumes it.
* What was incomplete before 0.10.11 (our own layer, not only the library): the observer logged these messages but did not use them. Readiness was "any batch edit ever received this session", counters were never invalidated when the app/field changed, and the caret was a constant.

## 16. What a "compliant" client does — what is and is not known
Google publishes no specification. Public sources (kud/androidtv-remote, louis49/androidtv-remote, tronikos/androidtvremote2, drosoCode/atvremote, Home Assistant docs) agree on message shapes only. **None of them implements an IME session**:
all three libraries that send text just copy `ime_counter` / `field_counter` from the latest TV batch edit and send an insert; none responds to a show request, none reads the field status, none notices an app/field change, none tracks a caret, none waits for an acknowledgement (there is none).
Therefore the session rules below are *derived*, not copied from a working implementation, and are labelled UNVERIFIED:
1. A text target is described by the TV through `RemoteImeKeyInject` (app + field status), `RemoteImeShowRequest` (field status) and `RemoteImeBatchEdit` (counters, caret).
2. A different app or a different `counter_field` is a different target → the counters of the old target must not be used (new *generation*).
3. READY = IME negotiated AND the TV described the current target in this generation (batch edit and/or field status).
4. An insert uses the newest field counter the TV announced in the generation, the batch edit's `ime_counter` (0 if only a field status arrived), `insert=1`, and `start=end` = caret after the insert; the caret starts at the TV's reported selection end and is advanced by our own inserts and moved back by our own DEL presses.
Rule 4's counter choice and caret arithmetic are guesses supported only by the message structure; the Lab (B1–B6) tests the alternatives one at a time.

## 17. Changes (0.10.11)
* `app/providers/android_ime_session.py` — `GoogleTVImeSession` (state façade + `plan()`/`commit()`/`note_delete()`); the observer (`android_ime.py`) keeps generation, field counter, selection, caret, last incoming message, invalidation reason; show request and key-inject status are first-class events; `bump()` ends a generation on app/field change.
* New transport `session` (`android_text.py`), now the default; `native` and `reference` stay selectable for comparison. Every send is numbered (EDIT SENT in the timeline: length, generation, counters, caret — never text).
* Readiness changed: a field status alone is READY; a target change is STALE until the TV describes the new target; typed (live) sends do not wait (immediate "WAITING FOR TEXT FIELD", nothing queued).
* Keyboard panel: "● TEXT FIELD READY" / "○ WAITING FOR TEXT FIELD" (no Remote v2 detail), live re-read every 0.7 s while the Live Keyboard is armed, so a new TV text box turns READY and typing works at once. The send box and PASTE use the same transport.
* Live Keyboard (unchanged behaviour, verified by tests): only while its own surface has focus (no global hook); printable keys buffered 50 ms in order; Backspace → Remote v2 DEL; Enter → SELECT; arrows → D-pad; Escape stops locally and is never sent; Ctrl+V reads the clipboard once and uses the same transport. Both focuses are required: the TV's text field (READY) and the operator's explicit Live Keyboard.
* Lab: method **B6** = the session edit; the product transport can only be set to a method with a recorded VISIBLE PASS.
* Decision: build on the library (option 3: our own small session layer using its protobufs and connection) rather than vendor it — the connection, pairing and key handling are fine, the missing part is purely session state. Dependency update: not available (0.3.2 is the newest release).

## 18. APP MODE
* "Apps Only" mode of Google TV (Settings → Accounts & Sign In → profile → Apps Only) is described by TechRadar as disabling **search**, Assistant and watchlist. If the Streamer is in that mode, **native Google TV Search does not exist to test**; text fields are those of installed apps. That matches the real trace, where the IME target was `ar.tvplayer.tv`.
* Whether Apps Only changes the IME service, show requests or foreground package is **unknown** (no source found; not testable here). The controller does not assume a launcher: any package can be the target, and the Lab records which one. The new session treats every app the same.
* Home Assistant's docs say that on devices showing "Use keyboard on mobile device screen" the on-TV keyboard cannot be used together with the IME path, and recommend Gboard / disabling third-party keyboards. The Streamer shows that message and the normal keyboard together; this is recorded as an operator observation in the IME Trace.
* **Next hardware test, in Apps Only mode:** open a text field in the app that owns the target (CURRENT IME TARGET in the Lab), run **B6**, then B2, then REF, then C; record VISIBLE PASS/FAIL. Repeat once with Apps Only switched off and native Search (if a pass only occurs there, the cause is mode/target related).

## 19. Alternatives (unchanged from §11–§13) and ranking
A. Complete/fixed Remote v2 IME (this work) — preferred, unverified. B. Another open-source Remote v2 implementation — read, same text path, nothing different to port. C. Bluetooth HID — feasible on Windows with LE-peripheral hardware, per-TV pairing, poor scale (research only). D. USB HID — one device per TV, not zero-config. E. Other local Google mechanism — none found beyond Remote v2 key events (Lab C, ASCII-only) which is the practical fallback.

## 20. Zero-config
Nothing added by this work needs customer setup: no setting, no checkbox, no script. Open item: bundling Python and the dependencies into the Windows installer is a packaging task outside this repository's tests; the Node reference tool is development-only and must not ship.
