# Packaging, releases and in-app updates

Since 0.15.0 the EXE is a desktop program (`app/desktop.py`): one process, its own window (Edge WebView2 via pywebview),
no console, no browser tab. The engine runs inside it on 127.0.0.1 and stops when the window closes.

The end user downloads `StreamingDeviceFleetController-Setup-<version>.exe`, installs it, and runs it. They never install Python,
run `setup.bat` or learn that pyatv exists. After that, the app keeps itself up to date.

## How a release happens (automatic)

`.github/workflows/release.yml` runs on every push to `main`:

1. **Tests** (`pytest`, Ubuntu). A failing test stops the release.
2. If `PROJECT_VERSION` in `app/config.py` has **no tag yet**, on Windows it:
   * installs the runtime dependencies only (`requirements.txt` + `requirements-lock.txt`) and PyInstaller,
   * builds `dist/StreamingDeviceFleetController/` from `packaging/fleet_controller.spec`,
   * **starts the built EXE with `--headless-check`** (engine must start and answer `/api/health`) and checks the window
     component (WebView2 loader, pythonnet) is bundled,
   * wraps it with Inno Setup (`packaging/installer.iss`),
   * writes `<installer>.sha256`,
   * publishes GitHub Release `v<version>` with both files and the matching `CHANGELOG.md` section as notes.

If the version already has a tag, the push only runs the tests.

### To ship a change

1. Make the change.
2. Bump `PROJECT_VERSION` in `app/config.py` (e.g. `0.14.0` -> `0.14.1`).
3. Add a `## 0.14.1 - ...` section at the top of `CHANGELOG.md` (it becomes the release notes shown in the app).
4. Push to `main`. Watch it under the repository's **Actions** tab.

## How the app updates itself

`app/services/updater.py`, API `/api/update`, UI `app/static/js/updates.js`.

* Checks `https://api.github.com/repos/Jonlines94/Multi-Device-Control/releases/latest` 20 seconds after start-up and every
  6 hours (About -> Check for updates does it at once). The repository is public, so no token is needed.
* Offers a release only if its tag is newer than the running version and it has both the `...Setup...exe` and its `.sha256`.
  Drafts and pre-releases are never offered.
* Install and restart: downloads to `%TEMP%\SDFC-update`, verifies SHA-256 (refuses on mismatch or missing checksum), runs
  `Setup.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS /RELAUNCH`, then the app exits. The installer replaces the
  program files and opens the program again.
* The install is per-user (`%LOCALAPPDATA%\Programs\StreamingDeviceFleetController`), so no administrator prompt interrupts it.
* Data stays in `%LOCALAPPDATA%\AppleTVFleetController` (database, pairings, credentials, logs, backups).
* `ATVFC_UPDATES=0` switches checks off; `ATVFC_UPDATE_REPO=owner/repo` points at another repository.
* Never change `AppId` in `installer.iss`: it is how an update finds the existing installation.

## Building locally (optional)

```bat
pip install -r requirements.txt -c requirements-lock.txt
pip install pyinstaller
pyinstaller --noconfirm --clean packaging\fleet_controller.spec
"C:\Program Files (x86)\Inno Setup 6\ISCC.exe" /DMyAppVersion=0.14.0 packaging\installer.iss
```

## macOS (0.16.0)

* `packaging/fleet_controller.spec` builds `Streaming Device Fleet Controller.app` on a Mac (BUNDLE step): bundle id
  `uk.co.linesdevltd.fleetcontroller`, icon `packaging/mac/AppIcon.icns`, `NSLocalNetworkUsageDescription` and
  `NSBonjourServices` (every service the discovery code browses - add new ones there, or macOS hides them).
* The release workflow builds on `macos-15` (Apple Silicon) and `macos-15-intel`, runs `tests/test_mac0160.py`
  (incl. a real Keychain round trip), smoke-tests the app with `--headless-check`, and publishes
  `...-macos-<arch>-<v>.dmg` (first install) and `...-macos-<arch>-<v>.zip` (in-app updates), each with `.sha256`.
* In-app update on Mac: download zip -> verify SHA-256 -> unpack with `ditto` -> a small script waits for the app
  to quit, swaps the .app (rolls back if the swap fails), clears quarantine and opens it. The app must be in a
  folder the user can write to (Applications is fine for an admin user).
* Vault: AES-256-GCM, key in the login Keychain (`uk.co.linesdevltd.fleetcontroller.vault`).

## Mac signing and notarisation

`packaging/mac/sign_and_notarize.sh` (run by the release workflow) signs every program and library in the app with
the **Developer ID Application** certificate (hardened runtime, `packaging/mac/entitlements.plist`: camera/sound for
the QuickTime method, and the two exceptions a bundled Python app needs), notarises it with Apple, staples the
ticket, and builds a signed, notarised, stapled `.dmg`. Repository secrets (Settings -> Secrets and variables ->
Actions):

| Secret | What |
| --- | --- |
| `MACOS_CERTIFICATE` | the Developer ID Application certificate + private key exported as `.p12`, base64 |
| `MACOS_CERTIFICATE_PASSWORD` | the password chosen when exporting the `.p12` |
| `APPLE_API_KEY` | contents of the App Store Connect API key file `AuthKey_XXXX.p8` |
| `APPLE_API_KEY_ID` | that key's Key ID |
| `APPLE_API_ISSUER_ID` | the Issuer ID shown above the keys list |

Without them the build still works and warns that the Mac app is unsigned.

## Still to do

* Mac signing and notarisation is built in (see below) and switches on when the repository secrets exist.
* **Code signing.** Builds are unsigned, so Windows SmartScreen shows "Windows protected your PC" on the first install
  (More info -> Run anyway). Silent in-app updates are not blocked by this. A code-signing certificate removes the warning.

## Runtime dependencies (rule)

`requirements.txt` is the canonical RUNTIME list; `requirements-lock.txt` pins everything it pulls in;
`requirements-dev.txt` is test-only and includes `-r requirements.txt`. A package imported by code under `app/` MUST be in
`requirements.txt` (and its dependencies in the lock) in the same change. Enforced by `tests/test_dependencies0121.py`.
The release workflow builds from those files only, and starts the built EXE before publishing, so a missing runtime
dependency stops the release instead of reaching a customer. If a new package loads modules dynamically, add it to
`collect_all(...)` in `packaging/fleet_controller.spec`.
