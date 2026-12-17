# Support bundle (0.10.0)

Settings -> **Support bundle**. A sanitised zip you can send to Lines Dev for diagnosis. It is generated only when
you ask, downloaded to your computer, and **never sent anywhere by the application**.

## Flow

1. Review the categories (all on by default; untick any).
2. **Inspect manifest** shows exactly what would be in the zip, with sizes, without downloading.
3. **Download support bundle**.

## Contents

Versions (application, schema, Python, Windows, libraries) - non-sensitive configuration - device inventory (name,
platform, model, serial, MAC, IP, OS, location, groups, tags, status) - calculated health and reasons - database
health and background-task status - recent command errors (device, command, safe error code, duration) -
configured networks - capability matrix - recent log lines. A `manifest.json` lists every file.

## Never included

Passwords, pairing credentials and certificates, private keys, the encrypted vault / DPAPI data, cookies, session
tokens, activation tokens, the database file.

## How that is enforced

Every text is passed through the central redaction policy (`app/services/redaction.py`) before packaging, and the
finished files are scanned again for secret-looking patterns; if anything still matches, the bundle is **not
produced** and an error is shown. Tests plant known secrets in the data and in the logs and assert none reach the
zip.

API: `GET /api/support-bundle/preview`, `POST /api/support-bundle/manifest`, `POST /api/support-bundle`.

## Status

IMPLEMENTED; covered by `tests/test_ops0100.py`. Redaction is pattern based: it is a strong safety net, not a
proof. Read the manifest before sending a bundle outside your organisation.
