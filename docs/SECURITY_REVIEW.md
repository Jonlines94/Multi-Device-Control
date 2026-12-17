# Security review: credentials and secrets (0.9.0)

Scope: where this product keeps anything that could control a device or be misused, what protects it today,
and what is **not** encrypted.

## 0.9.0 update: streaming-service credentials (the first secrets this product creates itself)
0.9.0 can store ONE e-mail/password per streaming service (Application accounts page). Rules, all enforced in code
and covered by `tests/test_secrets.py` / `tests/test_provisioning090.py`:
- The password is **never** written to SQLite, JSON, a log, an exception or an API response. SQLite holds a secret
  *reference* (`app:netflix`) and a masked hint (`j***@example.com`). The API says `credentials_configured: true`.
- It is accepted once (`PUT /api/provisioning/accounts/<app>`), encrypted with **Windows DPAPI** (`CryptProtectData`,
  current-user scope, app-specific entropy, UI forbidden, buffers wiped) and dropped. **If DPAPI is not available the
  save is refused** (`VAULT_UNAVAILABLE`); there is no plaintext fallback (`services/vault.py`).
- Plaintext exists only inside `with vault.reveal(app):` (bytearray, wiped afterwards, `repr()` redacted, not
  picklable). **Nothing in 0.9.0 calls `reveal()`**: credential entry on a television is switched off
  (`CREDENTIAL_ENTRY_ENABLED = False`), so no credential is ever sent to a device.
- Central redaction (`services/redaction.py`): pattern rules (password=, JSON password, Authorization, Cookie,
  e-mail:password, activation codes, tokens) plus a live registry of the secret values currently in use. It is attached
  to the log file handler, the debug console handler, the in-app event console and error translation.
- Credentials are **configured, not verified** until a supported workflow actually succeeds. There is no "test
  account" button and no call to any service API.
- Activation codes the operator types are stored per device for at most 24 h (purged), never logged, never exported.
- The diagnostic report excludes passwords, usernames, activation codes, tokens, pairing secrets, certificates, cookies
  and device addresses (key-drop list + redaction; tested).
- **Not yet verified on real Windows:** the `ctypes` DPAPI call itself. Unit tests use an injected backend; the
  Windows-only round-trip test must be run on the bench (listed in `docs/APPLICATION_PROVISIONING.md` §12).
- Apple TV pairing credentials and Google TV keys are **unchanged and still unencrypted** (see below).
- In-process limit: Python may keep copies of `str` objects created while decoding; wiping the bytearray reduces, not
  eliminates, the exposure window.


## Inventory

| What | Where | Format | Protection today | Encrypted at rest |
|---|---|---|---|---|
| Apple TV pairing credentials (Companion, AirPlay, RAOP …) | `data/pyatv_storage.json` (pyatv `FileStorage`) | JSON, credentials as strings | file mode `0600` on POSIX; on Windows `icacls` removes inheritance and grants only the current user (`protect_file`) | **No** |
| Google TV / Android TV client certificate + private key | `data/credentials/android_tv/<MAC>/cert.pem`, `key.pem` | PEM, self-signed per device | directory `0700`, files protected with `protect_file` (as above) | **No** (the private key is plain PEM) |
| Android probe identity (used only to identify devices) | `data/credentials/android_tv/_probe/` | PEM | same | **No** |
| Pairing in progress (Android) | `…/android_tv/_pending/<id>/` | PEM | same; moved to `<MAC>/` on success, deleted on failure | **No** |
| Fleet database | `data/fleet.db` (SQLite) | rooms, IPs, device identifiers/MACs, groups, favourites, saved quick actions, settings | normal user file permissions | **No**, but it holds **no credentials**: only a derived `companion_paired` yes/no |
| Database backups | `data/fleet.db.bak-v<N>-<time>` | same as above | same | No (no credentials) |
| Installation logo | `data/branding/logo.*` | image | none needed | n/a |
| Logs | `logs/` | text | credential patterns are redacted (`services/errors.py`: `--*-credentials`, `"credentials": …`) | n/a |

Neither the API nor the browser ever receives a credential: `/api/*` returns only `has_credentials` / `paired`
booleans, and the browser never sends one (pairing PINs are entered once and discarded).

## What is unencrypted today (the honest list)
1. **Apple TV credentials**: readable by anyone who can read the Windows user's profile folder or a backup of it.
2. **Android TV private keys**: same. With `key.pem` + `cert.pem` another machine could impersonate this
   controller to a paired TV on the LAN.
3. Both depend on **file permissions only**. They protect against other Windows users, not against malware
   running as the same user, disk theft without full-disk encryption, or an unprotected backup.

## Network exposure
Binds `127.0.0.1` only; every request needs the `X-ATVFC-Request` header (CSRF) and a loopback `Host`
(DNS-rebinding guard); a strict Content-Security-Policy; no external requests. The risk is local, not network.

## Windows storage layer (prepared in 0.8.0, rewritten and used for service credentials in 0.9.0)
`app/services/secrets.py` defines `SecretStore` with two implementations:
- `PlainFileStore`: equals today's trust level (owner-only file, not encrypted).
- `WindowsDpapiStore`: Windows Data Protection API (`CryptProtectData`) scoped to the **current Windows user**.
  No key for us to manage or lose; only that user on that machine can decrypt. `ctypes` only, no new dependency.
  **Unverified on real Windows in this build**: `tests/test_secrets.py` contains a Windows-only round trip that
  must be run on the bench before anything depends on it.
Selected by `ATVFC_SECRET_STORE` (default `dpapi` on Windows, `plain` elsewhere). Only the **vault** uses it, and the vault refuses non-encrypted stores. Pairing credentials are still not moved.

## Why it is not wired in
Both libraries read credentials **from files themselves**: pyatv's `FileStorage` opens its JSON, and
`androidtvremote2` is handed `cert.pem` / `key.pem` paths. Encrypting at rest therefore needs an
"unwrap to a short-lived private file, hand the path over, shred" step (or a custom pyatv storage backend),
and a migration of existing pairings. That touches pairing and connection code, which the 0.8.0 rule forbids
changing for a UI phase.

## Recommended next steps (in order)
1. Bench-test `WindowsDpapiStore` on Windows 10/11 (round trip, different user cannot decrypt).
2. Android first (simplest): store `key.pem` / `cert.pem` as DPAPI blobs; materialise to a per-session temp
   directory (`0700`, on a path outside backups) when a connection is opened, remove on close/exit.
   Fallback to plain files if DPAPI fails, with a visible warning in Diagnostics.
3. Apple: a pyatv `StorageBackend` that reads/writes through `SecretStore` (pyatv's storage interface is small),
   with a one-time, backed-up import of `pyatv_storage.json`.
4. A Settings line: "Credential storage: Windows-protected / File permissions only".
5. Backup guidance: back up `data/` only to encrypted media until step 2–3 are done.
6. **Future service credentials** (streaming service logins, if ever added): never in SQLite or JSON; only through
   `SecretStore` with DPAPI required (refuse to save when only `plain` is available), never returned by the API,
   never logged. Not started and not in scope.

---

# 0.10.0 review (fleet management, commissioning, backup and recovery)

Scope: the new endpoints, the audit log, backup / restore, the support bundle, CSV import / export, the commissioning
report and the front-end keyboard handling. No new device protocol, credential or network code was added.

| Area | Finding | Status |
|---|---|---|
| Secrets in logs and audit | One central redaction policy (`services/redaction.py`) is applied to audit details, notification text, stage results, support-bundle text and log output. Values stored under secret-looking keys (password, activation token, pairing secret, private key, DPAPI plaintext, cookie, session token) are dropped, not masked. | IMPLEMENTED, tested |
| Support bundle | Redacted, then re-scanned; a bundle that still matches a secret pattern is refused. Never contains the database, vault, credentials or keys. | IMPLEMENTED, tested |
| Backup packages | Credentials and DPAPI data are opt-in. Restore validates path safety (no absolute paths, no `..`, allowed prefixes only), checksums, size cap (600 MB uncompressed) and schema version before touching anything. | IMPLEMENTED, tested |
| Machine-bound secrets | DPAPI data is flagged non-portable and refused on another computer (machine id check); accounts without a secret are removed after a restore. | IMPLEMENTED; **real DPAPI not tested on Windows** |
| Restore safety | Candidate migrated on a copy, safety snapshot, files swapped under the database lock, health check, rollback on failure; mutating API calls are refused while a restore runs. | IMPLEMENTED, tested |
| Database damage | Start-up checks; on failure the application enters recovery mode (503 `DB_ATTENTION` except for the recovery endpoints) and never deletes or recreates the file by itself. | IMPLEMENTED, tested |
| CSV import | Never pairs, connects or probes; rows are validated (IPv4, platform, length); size and row caps. Imported devices are UNPAIRED / UNVERIFIED. | IMPLEMENTED, tested |
| CSV export | Safe fields only; spreadsheet formula injection guarded; never reads credentials or provider data. | IMPLEMENTED, tested |
| Commissioning report | HTML built with escaping; served with a strict CSP; contains no credentials, keys, tokens or DPAPI data. | IMPLEMENTED, tested |
| Front end | New code builds the DOM with `textContent` only (no `innerHTML`), enforced by a test. Typing in forms or the palette can never press a TV key; ESC is never sent to a device. | IMPLEMENTED, browser tested |
| Request protection | Existing loopback binding, Host allow-list, required `X-ATVFC-Request` header and CSP apply to every new route. Upload size is bounded. | unchanged, tested |
| Roles | Defined as a map, **not enforced**. Anyone who can reach the local server is an administrator, as before. | documented limitation |
| Demo mode | Separate ephemeral data folder; simulated devices never contact a network and are always labelled. Populating is refused unless demo mode was started on purpose. | IMPLEMENTED, tested |

Residual risks and honest limits: the redaction is pattern based; the local server has no authentication (loopback
only); a backup package made with credentials included is sensitive and unencrypted apart from DPAPI-bound parts;
nothing in this release has been tested on physical devices or on real Windows DPAPI.


# 0.10.1 review (discovery reliability)

* New endpoints `POST /api/discovery/test-ip`, `POST /api/discovery/test-ips`, `GET /api/discovery/diagnostics` sit behind
  the same loopback guard and CSRF header as every other route. They are read-only: nothing is added, paired or changed.
* Probing is limited to the five fixed ports (7000, 49152, 49153, 6466, 6467) plus a known device's saved service
  ports; timeouts are bounded and retries are single. Test IP accepts one parsed IP address (no hostnames, no ranges);
  the comparison takes at most 64 parsed addresses.
* Scan size is bounded: more than 1,024 addresses needs explicit confirmation (HTTP 409). Per-address records are capped
  (4,096) and workers/sockets are capped (64 / 256), so a scan cannot exhaust memory or file descriptors.
* Diagnostics contain addresses, port states and public identifiers (name, model, stable ID). No credentials, pairing
  material or tokens are ever read into a record. The new UI module builds DOM with textContent only (no innerHTML).
* Automatic address following (`device_ip_updated`) happens only for an unambiguous stable-ID match, never onto an
  address another fleet row holds, and is written to the audit log.


# 0.10.2 review (Android TV identification)

* Discovery performs a TLS handshake on 6467 and 6466 and reads the server certificate; it sends nothing over the connection,
  starts no pairing, sends no PIN and creates no credentials. A pairing request is sent only when the person presses Pair device,
  and only after the evidence reaches HIGH confidence.
* Certificate details shown in Test IP (common name, SAN, fingerprint hash) are public device data. No private key or token is read.
* Certificate verification stays disabled for these self-signed device certificates (as in the library); identification therefore
  proves protocol shape, not authenticity, and is reported as a confidence level.
* A placeholder identifier `PENDING:<ip>` is settled in place at pairing and audited (`device_identity_settled`).

## 0.10.3 - Android pairing lifecycle
Client key/cert stay in 0600 files under the credential store; the device row holds only a reference; the registry is non-secret;
no key, certificate body, PIN (after submission) or token is logged or returned by the API. Tests assert this.

## 0.10.4 - clipboard paste
Clipboard text is read by the browser only on explicit action, sent to one device, and never stored, logged, audited or bundled (tests scan responses,
console, audit, logs, data directory and the support bundle for a marker string). Sensitive mode adds masking and no preview. See `docs/CLIPBOARD_PASTE.md`.

## 0.10.5 - keyboard / pairing UX
Removing the Google TV focus checkbox changes no data handling: text is still never logged, stored or audited (only counts). Live Keyboard listens only on its own focused
surface (no global key capture). Forget pairing requires explicit confirmation in both UI and API. Pairing is still one-at-a-time and operator-driven.

## 0.10.6 - Google TV IME without an opt-in
The IME observer keeps counts, counter values, message TYPES and times only. The field's current text (`RemoteTextFieldStatus.value`) and label are parsed
and discarded; a test feeds real protobuf messages containing a marker and asserts it never appears in state or diagnostics. The observer wraps a private
library method read-only and always calls the original. Diagnostics (`/api/diagnostics/{id}/ime`) contain yes/no flags and counters, never typed or field text.
No Google Cast code or port is used.

## 0.10.7 - Google TV IME investigation tooling
The IME timeline records message types, counter values, character COUNTS and package names; test asserts a marker placed in the TV's field text and in typed text appears in no
response, console or timeline. The direct tool never enables the library debug log (it prints field text) and reads the stored credential read-only without printing it.
`SEND TEST TEXT` can only send the fixed string `GOOGLE TV TEST`.

## 0.10.8 - IME readiness gate and RemoteError handling
A RemoteError echoes the message the TV rejected, which can contain the text we typed. The observer therefore records only the field NAMES of that nested message; a test injects an error carrying a marker string and asserts it appears in no response. The readiness gate sends nothing when no IME state exists. Success wording for Google TV is "text command sent" and never claims the text was entered.

## 0.10.9 — Google TV text transport investigation
* New engineering endpoints `GET /api/diagnostics/{id}/ime/transport`, `POST .../ime/transport/run`, `POST .../ime/transport/visible` (loopback guard + `X-ATVFC-Request` header as all POSTs).
* The run endpoint accepts only an allow-listed set of engineering test strings and a fixed set of methods; any other text is rejected with 422 before anything is sent. Method C refuses characters with no plain key.
* Outbound/inbound IME structure is logged as field names, numbers and lengths; strings are shown only when they are an exact engineering test text, an app package or an app label. Typed text, clipboard contents and field text are never logged.
* Uses the same persistent Remote v2 session; no ADB, no Developer Mode, no Cast, no traffic interception, no new dependency, no library upgrade.
* Visible results are operator-entered and stored apart from protocol status; nothing infers a visible success.

## 0.10.10 — Google TV Text Lab / reference transport
* New engineering endpoints under `/api/diagnostics/{id}/ime/transport/`: `external`, `default`, `profile`. Same loopback guard and `X-ATVFC-Request` header as every POST.
* `default` (product text transport) is refused (409) unless that method has a recorded operator VISIBLE PASS in the session; `profile` rebuilds the session with a different Remote v2 feature set. Choice is kept in `android_text.json` beside the credential store; it is not a Settings option and holds no secrets.
* `tools/reference_remote_test/` is a development-only Node tool (`@kud/androidtv-remote` 0.1.2, MIT). It reads the stored PEM credential by path, sends only allow-listed test strings, never enables the library's debug log (which prints field text) and is excluded from the customer install.
* Still no ADB, Developer Mode, Cast, interception, private APIs or text logging.

## 0.10.11 — GoogleTVImeSession
* The session keeps only counters, selection positions, field-content LENGTH, app package/label and a caret; field content, typed text and clipboard text are never kept or logged (tests inject markers).
* Live typing sends with no wait and is refused immediately while no text field is ready, so nothing queues behind a missing field; no global keyboard hook exists (a test checks the browser code); Escape stops the Live Keyboard locally and is never sent to the TV.
* No new endpoint besides the Lab method B6; no ADB, Developer Mode, Cast or interception.
