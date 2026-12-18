# Apple TV Screen Test

A separate diagnostic program that measures how fast the Fleet Controller can see an Apple TV's screen:

* **Screenshots** (any recent tvOS): frames per second, time per frame, image size, resolution.
* **Live video** (tvOS 27+): the HEVC stream Xcode's Device Hub uses - frames per second, shown in the browser.

It pairs once with the PIN the Apple TV shows, connects with a userspace tunnel (no administrator rights,
no drivers) and saves `results.txt`, two sample screenshots and `debug.log` to **Apple TV Screen Test** on the Desktop.

Protected video (FairPlay) is expected to be black in both tests.

## Licence

This tool bundles [pymobiledevice3](https://github.com/doronz88/pymobiledevice3), which is GPL-3.0-or-later, so this
tool (`tools/atv_screen_test/`) is distributed under GPL-3.0-or-later as a separate program. It is not part of, and
is not linked into, the Fleet Controller EXE.

## Build

`.github/workflows/atv-screen-test.yml` builds `AppleTV-Screen-Test.exe` on Windows and publishes it as the
**pre-release** `atv-screen-test-v<version>` (a pre-release, so the controller's auto-update never offers it).
