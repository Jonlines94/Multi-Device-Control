# Secret storage (0.13.0)

Application account passwords are the most sensitive thing this product handles. This is what is true today, what is not
proven, and the limits.

## Rules

1. A password is **never** written to SQLite, a JSON file, a log, an exception message, an API response, the browser (including
   local/session storage), a support bundle, a diagnostic report or a backup, in plain text.
2. Passwords are stored only through the **Windows Data Protection API (DPAPI)**, bound to the current Windows user and to this
   product's entropy. If DPAPI is not available the product **refuses to save** a credential. There is no plain-text fallback.
3. A password is decrypted only inside `vault.reveal_ref(...)`, only for the moment a typed sign-in needs it, and the buffer is
   overwritten afterwards. The database holds a *reference* (`app:acct-{id}`) and a masked hint.
4. The browser sends a password once (`POST/PUT /api/apps/accounts`), clears its form at once, and is never sent one back.
5. Typing credentials into a television is closed unless every gate is open (accounts doc, "Typed credentials"). The log says
   `PASSWORD SENT - 14 CHARACTERS`.

## Central redaction (`app/services/redaction.py`)

Applied to log lines, the activity console, error text, audit entries, notifications, support-bundle files and diagnostic reports:
passwords, e-mail:password pairs, tokens (access, refresh, id, session), activation and device codes, `Authorization` headers,
cookies, API keys, PEM keys, long key material, any value currently revealed, and **bare e-mail addresses (masked as `j***@domain`)**.
Pattern matching is a safety net; the primary defence is that a secret is never put into a message in the first place. The support
bundle is scanned again after redaction and is refused if anything secret-like remains. Its new `applications.json` holds names,
states, codes and timestamps only.

## Self-test

Applications, Accounts, **Test secure storage** (`POST /api/apps/secret-test`): stores a random throw-away value, reads it back,
confirms the file on disk contains no readable copy, deletes it. No real credential is touched.

## Backup, restore, portability

* DPAPI ciphertext decrypts **only for the same Windows user on the same computer**. That is the point, and also the limit.
* A backup contains the encrypted file in a clearly separate "machine-bound" part. Restored on the same computer and user, passwords work.
  Restored elsewhere the file is **not** restored, accounts keep their names and assignments, show "Stored, cannot be read on this
  computer", and the restore result states how many passwords must be entered again.
* Backups never contain a readable password. There is no export of passwords.
* Reinstalling Windows, changing the Windows user, or cloning the disk to another PC loses the passwords. Keep the passwords in the
  yacht's own password manager as well.

## What is not proven

* `CryptProtectData` / `CryptUnprotectData` have **not been run on a real Windows machine** by the developers of this build; tests
  use an injected fake DPAPI backend (no real encryption) and the real call is covered only by a Windows-only test to be run once.
  Run steps 1 and 2 of the physical tests before storing any real service password.
* Python may keep copies of text it decoded; wiping the byte buffer reduces, not eliminates, memory exposure (documented limit).
* No real service credentials were used in development or tests. Use throw-away accounts first.
