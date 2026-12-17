# Application readiness (0.13.0)

Readiness answers one question per device and application: **is this television ready to play this service, and how do we know?**
It is computed, never stored, from three inputs: what is configured (the expected account), what has been observed
(installed, sign-in condition, who said so, when), and whether an operation is running right now.

## States

| State | Meaning |
|---|---|
| UNKNOWN | Nothing known. |
| NOT_INSTALLED | The device reported the application is not installed. Never shown as "sign-in required". The controller does not buy, install or bypass anything in a store. |
| INSTALLED | Installed, nothing else established. |
| SIGN_IN_REQUIRED | A person saw a sign-in screen, or the device is signed in as a different account than expected. |
| ACTIVATION_REQUIRED | The television shows an activation code. |
| MFA_REQUIRED | Extra verification waits for a person. |
| USER_ACTION_REQUIRED | Something else needs a person (profile choice, terms, payment problem). |
| PROVISIONING / VERIFYING | An operation is working on it now. |
| READY_EXPECTED | The controller completed a provisioning run but nobody has verified the result. |
| READY_VERIFIED | A person (or, later, a screen source) confirmed it. Stale after 7 days (setting) and then drawn as expected. |
| ERROR | The last attempt failed. |
| UNSUPPORTED | The application is not available on this platform. |

**EXPECTED is not VERIFIED.** A launched application is never READY. Sending credentials does not make a device READY_VERIFIED;
a person has to look at the screen and say so, and the record says "operator". The controller cannot read the sign-in state of an
application on either platform.

## The matrix

Applications, Readiness: one row per device, one column per application in use.

| Glyph | Meaning |
|---|---|
| ● | verified |
| ◐ | expected, needs verification (or verification is stale) |
| ! | attention (sign-in, activation, verification, action, error, conflict) |
| — | not installed / not available |
| ? | unknown |

Filters: application, account, group, location (including everything below it), platform, readiness, needs attention.
Clicking a cell shows the reason, the expected account, who verified and when, and offers "What does it show?" and Sign in.
Each column ends with a total (`verified/assigned`) and **Provision missing**. API: `GET /api/apps/readiness`.

## Central sign-in and PROVISION MISSING

* **Sign in** on one device starts the same engine as the bulk run. A device that is not paired shows **Pair device to
  continue**, uses the shared pairing dialog, and returns to the sign-in when pairing finishes (API answer `NEEDS_PAIRING`).
* **Provision missing** targets only devices that have an assigned account, are paired, support the application and are not
  already verified, not installed, not in conflict. Concurrency 3 to 5 (default automatic 4, hard cap 8). Each device has its own
  state machine; one failure never stops the others; Pause, Cancel, Retry failed and the per-device checkpoints are in the
  progress panel. A restart marks anything still running as INTERRUPTED in the history.
* Installed detection: Apple TV lists its applications (Check installed). **Google TV cannot list installed applications**,
  so its cells stay UNKNOWN until a person records what they see. An application whose technical id is not confirmed is recorded
  as installed when found, never as missing.

## Notifications

One summary ("N devices require streaming account attention") plus one per device only when an activation code has expired.
They resolve themselves. Devices in maintenance never raise one.

## Diagnostics

Diagnostics, Application provisioning (and `GET /api/apps/devices/{id}/{app}/diagnostics`): device connected, paired, application
installed, launch, keyboard service, text focus detection, authentication method, screen source, provisioning capability,
credential typing (and why it is blocked), verification (operator only). **Run safe test** launches the application and reads what
the device will say; it uses no credentials and types nothing.
