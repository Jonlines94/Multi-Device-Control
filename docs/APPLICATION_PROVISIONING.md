# Application provisioning (0.9.0 framework, 0.13.0 accounts and readiness)

> **0.13.0 update.** Accounts are now named and provider independent (`docs/APPLICATION_ACCOUNTS.md`), readiness is derived per
> device and application (`docs/APPLICATION_READINESS.md`), secrets are described in `docs/SECRET_STORAGE.md`. The engine,
> state machine and worker pool below are unchanged. What changed in behaviour:
>
> * Every catalogue application (Netflix, Plex, YouTube, Prime Video, Disney+, Hulu) runs through one **generic assisted
>   provisioner**. Netflix-specific logic stays in `NetflixProvisioner` only. The ids of everything except Netflix are
>   **unverified defaults**; the UI says so.
> * **Typing credentials exists but is closed by default.** It happens only when ALL of these are true: the account is assigned
>   to the device, its credentials are readable on this computer, its method is TEXT_CREDENTIALS, secure storage is available,
>   the switch "Allow the controller to type credentials" is ON, **and** text entry has been confirmed on a real device of that
>   platform (evidence HARDWARE_TESTED). Each field is typed only after the operator says the field is ready. The same keyboard
>   service as the Keyboard page is used (Apple: `text_set` after keyboard focus is reported; Google TV: `text_append`, focus not
>   observable, so the operator confirms it). The record says `PASSWORD SENT - 14 CHARACTERS`, never the value.
> * **Google TV text entry is still the P0 blocker.** Until "GOOGLE TV TEST" has been seen in a real text field on the
>   Google TV Streamer and recorded as hardware tested, the gate stays shut for Google TV and nothing is ever typed there.
> * Sign-in outcomes feed readiness facts; verification is by a person.
> * New checkpoint answers: `USERNAME_FIELD_READY`, `PASSWORD_FIELD_READY`; activation codes accept a validity in minutes.
>
> Hardware status of 0.13.0: **nothing has been tested on a physical television.** No development hardware was available.

**Status: research build.** The framework, the security layer, the operator workflow and the diagnostics exist.
**Nothing signs in to any service. No e-mail, password or token is ever sent to a television.** Everything marked
IMPLEMENTED or SIMULATED below is code that has run only against the test simulators; only items in section 10 have
been seen on real hardware, and that is a single operator-reported fact.

## 1. Architecture

```
GUI (Application accounts, Provision dialog, operation drawer, Provisioning diagnostics)
        |  /api/provisioning/*                      app/api/provisioning.py
ProvisioningService (wiring)                         app/provisioning/service.py
        |
ProvisioningEngine  worker pool, pause/cancel/retry  app/provisioning/engine.py
        |   one DeviceRun (state machine) per device app/provisioning/statemachine.py, model.py
ApplicationProvisioner  --  NetflixProvisioner       app/provisioning/netflix.py   (Plex/Disney+/Prime: not implemented)
        |   platform strategies
NetflixAppleStrategy / NetflixAndroidStrategy
        |   DeviceHandle primitives                  app/provisioning/handle.py
manager.command(...) -> dispatcher -> device.execute (unchanged public command path)
```

* **Device providers expose capabilities; provisioners orchestrate.** No Netflix or provisioning logic exists in
  `AppleTVDevice`, `AndroidTVDevice`, the connection manager or discovery (asserted by a test that greps those files).
* `DeviceHandle` offers `send_key`, `wait`, `launch_app`, `set_text`, `append_text`, `clear_text`, `get_text`,
  `get_text_focus`, `current_app`, `wait_for_focus`. State-aware where the platform can report state; where it cannot, the
  primitive raises `ObservationUnavailable` and the strategy parks the device for the operator. There are no
  "sleep, right, right, down" helpers and no D-pad character entry.
* The engine runs at most `concurrency` devices at once (default 4, clamped 1-8, plus an engine-wide cap of 8), separate
  from the remote-command limit. A device that needs a person is **parked** (REQUIRES_USER_ACTION) and releases its slot.
* Methods (`DEVICE_CODE`, `TEXT_CREDENTIALS`, `ACCOUNT_LINK`, `MANUAL_ASSISTED`, `UNSUPPORTED`) are reported per
  provisioner and platform with AVAILABLE / UNAVAILABLE / UNKNOWN and an evidence level. For Netflix today:
  DEVICE_CODE, TEXT_CREDENTIALS, ACCOUNT_LINK are **UNKNOWN**; MANUAL_ASSISTED is AVAILABLE (SIMULATED).
* Database (schema v6, additive): `app_accounts` (secret reference + masked hint), `provisioning_status`,
  `profile_mappings`, `device_code_challenges`, `provisioning_observations`, `capability_evidence`, `provisioning_reports`.

## 2. Security model

See `docs/SECURITY_REVIEW.md` (0.9.0 section). In short: the password is accepted once, encrypted with Windows DPAPI,
and never stored in SQLite/JSON, logged, put in an exception, returned by the API or sent to the browser again; saving is
refused when DPAPI is unavailable; plaintext exists only inside `vault.reveal()` and nothing calls it in this phase;
`services/redaction.py` scrubs logs, events and error text (patterns + live secret values); there is no "test account"
button; credentials are CONFIGURED, never VERIFIED. The real `CryptProtectData` call has **not** run on Windows yet.

Out of scope and deliberately not done: OCR, TLS interception, proxying, private Netflix endpoints, scraping, ADB,
coordinate/D-pad password typing, automatic authorisation of codes, browser automation of an account login.

## 3. State machine

QUEUED, LAUNCHING_APP, WAITING_FOR_APP, DETECTING_AUTH_STATE, ALREADY_AUTHENTICATED, LOGIN_REQUIRED,
DETECTING_LOGIN_METHOD, WAITING_FOR_TEXT_FIELD, ENTERING_USERNAME, ENTERING_PASSWORD, WAITING_FOR_DEVICE_CODE,
DEVICE_CODE_AVAILABLE, WAITING_FOR_AUTHORIZATION, AUTHORIZING, WAITING_FOR_PROFILE, SELECTING_PROFILE, VERIFYING,
SUCCESS, REQUIRES_USER_ACTION, FAILED, CANCELLED.

Moves are validated against an allowed-edge table (`model.TRANSITIONS`); an illegal move raises `InvalidTransition`, so a
strategy cannot jump to SUCCESS because "the command did not throw". SUCCESS is reachable only through
VERIFYING/ALREADY_AUTHENTICATED. In Phase 1 the only SUCCESS is **operator-confirmed** ("Netflix home is showing") and is
recorded as `confirmed_by = operator`; the account itself is not verified. FAILED/CANCELLED leave only through an explicit
retry (bounded to 5 attempts); SUCCESS is never re-queued.

Persisted per device and application: UNKNOWN, NOT_CONFIGURED, LOGIN_REQUIRED, PROVISIONING, AUTHENTICATED,
PROFILE_REQUIRED, PROVISIONED, REQUIRES_ACTION, FAILED, with `last_attempt`, `last_success`, `last_error_code`,
`confirmed_by`. The UI always labels it **last known**: nothing can read whether an app is still signed in.

## 4. Apple TV capabilities discovered (pyatv 0.18.0, read from the installed package)

* `Apps`: `app_list`, `launch_app` (Companion). Acceptance of the command is not proof the app opened.
* `Keyboard`: `text_focus_state`, `text_get`, `text_set`, `text_append`, `text_clear` (Companion text-input session).
  They act on the field that currently has keyboard focus; pyatv returns `None`/no-ops when none does (so the product's
  tests read first and never claim success on an unfocused screen).
* `Metadata.app` names only an app that is playing media; **tvOS does not report the foreground app** over Companion.
* No interface for screen text, accessibility data, QR codes or another app's UI exists in the library.
* Operator-reported (earlier bench tests): Netflix launch works on a real Apple TV. Nothing else is hardware tested.

## 5. Android / Google TV capabilities discovered (androidtvremote2 0.3.2, read from the installed package)

* `send_key_command`, `send_launch_app_command(app_link_or_app_id)` (a bare package becomes `market://launch?id=...`),
  `send_text(text)`, `current_app`, `is_on`, `device_info`, `volume_info`, voice session (microphone to TV).
* `current_app` is populated from the TV's IME messages and the library documents `enable_ime` as "needed for getting
  current_app"; `send_text` carries the library's warning that it may not work while a virtual keyboard is on screen.
* No text-focus state, no read-back of field text, no clear/replace, no screen text, QR or accessibility access.
* **0.9.0 seam (the only change to protocol code):** `providers/android.py` now implements `launch_app` (was a stub),
  `send_text` (append only), `get_current_app`. (0.10.6: the opt-in setting that gated `enable_ime` was removed; IME is always
  requested. See `docs/ANDROID_IME.md`.) Existing key presses, pairing, discovery,
  connection lifecycle are untouched.

## 6. Activation-code research findings

* **A device code cannot be read from either platform through a supported interface.** The code is rendered by the
  Netflix app; neither library exposes other-app screen contents. `DeviceCodeChallenge` therefore exists as a model whose
  fields may all be `NULL`; nothing is invented.
* Supported path in Phase 1: the **operator reads the code off the television and types it** (`retrieval_method =
  MANUAL_ENTRY`). It is validated (3-16 letters/digits/hyphens), associated with that device, kept 24 h, never logged or
  exported. The controller does **not** authorise it anywhere.
* QR payloads: not available (UNSUPPORTED); no OCR is used.
* Whether Netflix on these TVs offers an activation-code screen at all is **UNKNOWN** until the operator maps it with the
  Netflix provisioning test.

## 7. Text-input findings

* Apple TV: native tvOS search and Netflix search use `text_focus_state -> text_get -> text_clear -> text_set ->
  text_get`. Test strings only (`APPLE TV TEST`, then `NETFLIX TEST`). The Netflix test is **refused until the native test
  was confirmed on a real television**. The read-back is a check; the **operator's visual confirmation** is what records
  HARDWARE_TESTED.
* Google TV: append only (`GOOGLE TV TEST`); no setting needed since 0.10.6. Focus is ACTIVE only when the TV sent a text-field request, otherwise UNKNOWN, read-back UNSUPPORTED, so
  the test can only be confirmed visually.
* D-pad character entry is not used anywhere.
* Whether Netflix's own login fields accept either text channel is **UNKNOWN**. Credential entry code does not exist in
  this build.

## 8. IMPLEMENTED (code exists)

Engine, worker pool, pause/resume/cancel/retry-failed, state machine, `DeviceHandle`, Netflix research provisioner (launch
+ operator checkpoints + manual code association), capability matrix and evidence recording, profile-name mapping
(stored only), text-input test (native + Netflix), Netflix provisioning test (8 stages), diagnostic report export,
Application accounts page, Provision dialog and drawer, Provisioning diagnostics, DPAPI store/vault/redaction, schema v6
migration, Google TV launch/append-text/current-app seam.

## 9. SIMULATED (exercised only against the fake pyatv / fake Android TV worlds and unit doubles)

Everything in section 8, plus the DPAPI file layer through an injected fake backend. 237 automated tests; none touches a
television or Windows.

## 10. HARDWARE TESTED

* Apple TV application launch (Netflix) - operator-reported during the earlier bench tests, recorded as seed evidence.

That is the complete list. No text-entry, current-app, Google TV launch, DPAPI, or provisioning workflow result has been
seen on hardware.

## 11. UNKNOWN

Netflix activation-code / e-mail-password / QR / account-link availability on tvOS and Google TV; whether Netflix's search
and login fields accept the Companion keyboard or the Android IME channel; what the Netflix screens look like after launch
(the operator tells us); whether Google TV reports Netflix as `current_app`; whether `send_launch_app_command` with
`com.netflix.ninja` opens the app on the target Google TV models; real DPAPI behaviour on Windows (round trip, other user).

## 12. Exact next real-hardware tests

1. **Windows DPAPI**: run `python -m pytest tests/test_secrets.py::test_real_dpapi_roundtrip_windows_only` on the Windows
   machine; then save a Netflix account, confirm `data\\secrets.dpapi.json` has no readable password and the Application
   accounts page shows Configured. Sign in as another Windows user: the file must not decrypt.
2. **Apple TV native text**: open tvOS Search, put the cursor in the field, Diagnostics -> Provisioning diagnostics ->
   Text input test (Native). Expect focus PASS, read-back PASS, then answer Yes; the matrix row becomes Hardware tested.
3. **Apple TV Netflix text**: same inside Netflix search ("NETFLIX TEST").
4. **Google TV launch**: Provisioning diagnostics -> Netflix provisioning test on a Google TV; answer what is shown.
5. **Google TV IME**: open a native search field, run the text
   test (`GOOGLE TV TEST`), confirm visually; then Read live state to see whether `current_app` is reported.
6. **Map Netflix screens** on 1 Apple TV and 1 Google TV that are signed out: run the Netflix provisioning test, answer
   Sign in / Activation code / etc., and export the diagnostic report for each. This decides whether DEVICE_CODE or
   TEXT_CREDENTIALS is worth building.
7. **Pilot run**: Provision devices on 3-5 devices; use the checkpoints; confirm Pause, Cancel and Retry failed behave on
   real devices and that the concurrency indicator never exceeds the chosen number.
8. **Regression**: remote keys, app launch, Reconnect, health check on a few Apple TVs and Google TVs; confirm no Apple TV
   needs re-pairing after the upgrade.

**Stop point.** Do not enable credential entry (`CREDENTIAL_ENTRY_ENABLED`) or any automatic login until steps 1-6 have been
reviewed.

## 13. Capability matrix by application and platform (0.13.0)

Labels: IMPLEMENTED (code exists) / SIMULATED (run against test doubles) / CODE TESTED (automated tests) / PHYSICAL HARDWARE TESTED /
VERIFIED WORKING (a real device signed in from Fleet Controller). **Nothing is yet PHYSICAL HARDWARE TESTED except Netflix launch on
Apple TV (operator-reported earlier), and nothing is VERIFIED WORKING.** Live matrix: `GET /api/apps/catalogue`.

| Capability | Apple TV 4K | Google TV Streamer 4K |
|---|---|---|
| Launch application | Netflix: PHYSICAL HARDWARE TESTED (operator-reported). Others: IMPLEMENTED, ids unverified | IMPLEMENTED, CODE TESTED, not hardware tested |
| Installed detection | IMPLEMENTED (app list), CODE TESTED. Only ids confirmed on a device count as "missing" | **Not possible**: Remote v2 cannot list apps. Operator records it |
| Foreground application | Not reported by tvOS | Reported only if the TV sends it. Unverified |
| Text entry (keyboard service) | IMPLEMENTED, CODE TESTED. Hardware: **not confirmed** | IMPLEMENTED (append only), CODE TESTED. Hardware: **not confirmed (P0 blocker)** |
| Text focus detection | IMPLEMENTED (pyatv keyboard focus) | Not observable. Operator confirms the field |
| Typed credentials (any application) | IMPLEMENTED, closed until text entry is hardware confirmed. Not hardware tested | Same. Not hardware tested |
| Device code / activation | Operator types the code shown on the TV. Never read from the screen. Not hardware tested | Same |
| Account link / QR | UNKNOWN, not researched | UNKNOWN, not researched |
| Profile selection | Stored only, not automated | Stored only, not automated |
| Sign-in verification | Operator only | Operator only |
| Bulk provision missing | IMPLEMENTED, SIMULATED | IMPLEMENTED, SIMULATED |
| Screen source assisted verification | Optional (network video, Apple native prototype unverified) | Optional (network video only) |

Netflix-specific research is still open: which screens Netflix shows after launch on each platform, whether its sign-in fields
accept the Companion keyboard (Apple) or the Remote v2 IME (Google), and whether an activation-code or link flow is offered.
Phase 1 of the work is therefore observation on real devices, not guessing.

## 14. Next physical tests (0.13.0), in this order

1. **Packaged Windows start.** Install from the zip with `setup.bat`, start, open Applications. Expected: the page loads, "Secure storage ready".
2. **Secure storage.** Accounts, Test secure storage on the yacht PC: all four steps ok. Create an account with a throw-away
   password, open `data\\secrets.dpapi.json` in a text editor: the password must not be readable. Run
   `python -m pytest tests/test_secrets.py -k real_dpapi` once on Windows.
3. **Apple TV keyboard acceptance (P0).** Open a tvOS text field, Keyboard panel: `APPLE TV TEST`, then `test@linesdev.com`,
   backspace, clear, replace, append, spaces, numbers, symbols, paste. Then Diagnostics, Application provisioning, text test, answer Yes.
4. **Google TV keyboard acceptance (P0).** No ADB, developer mode, Cast or external keyboard. Open a native search field,
   send `GOOGLE TV TEST`. It must appear in the real field. Only then record the evidence. If it does not, Google TV stays closed.
5. **Launch and observe (no credentials).** Applications, Readiness, click a Netflix cell, Run safe test, then "What does it show?".
   Record every screen Netflix shows on each platform (home, profile picker, sign in, activation, error). Export the diagnostic report.
6. **Controlled sign-in with a test account** (not the real one): create "Test Netflix", assign it to one Apple TV, switch ON "Allow the
   controller to type credentials" **only after step 3**, choose Sign in, move to the e-mail field, press Username field ready,
   then Password field ready. Expected log wording: `USERNAME SENT - n CHARACTERS`, never the value. Select Sign In on the television
   with the remote, answer "Signed in, home screen", then Verify. Repeat on Google TV only after step 4.
7. **Persistence.** Restart the controller: the account, assignment and verified state are still there; a run left open shows INTERRUPTED.
8. **Fleet test.** Assign one account to a group of several devices where some are already verified, one is not paired and one has no
   Netflix installed. Provision missing must target only the devices that need it, with 3 to 5 at once, and one failure must not stop the rest.
9. **Backup and restore on another computer.** Names and assignments return; the report says how many accounts need a password again.
