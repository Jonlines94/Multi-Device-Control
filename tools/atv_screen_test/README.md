# Apple TV Screen Test

A separate diagnostic program that measures how fast the Fleet Controller can see an Apple TV's screen:

* **Screenshots** (any recent tvOS): frames per second, time per frame, image size, resolution.
* **Live video** (tvOS 27+): the HEVC stream Xcode's Device Hub uses - frames per second, shown in the browser.

It pairs once with the PIN the Apple TV shows, connects with a userspace tunnel (no administrator rights,
no drivers) and saves `results.txt`, two sample screenshots and `debug.log` to **Apple TV Screen Test** on the Desktop.

Protected video (FairPlay) is expected to be black in both tests.

**Another VLAN?** Automatic search uses Bonjour, which does not cross VLANs unless the mDNS gateway forwards
`_remotepairing._tcp` and `_remotepairing-manual-pairing._tcp`. Choose *Type an IP address or VLAN range*
(`10.48.52.162`, `10.48.52.0/24`, `10.48.52.100-180`): the tool finds Apple TVs in the range over AirPlay (TCP 7000,
with their names), searches the chosen one's ports 49152-65535 for RemotePairing, pairs there, and remembers the
address (the ports are searched again if the Apple TV restarted). The network must allow this computer to reach the
Apple TV on TCP 7000 and 49152-65535.

**Developer image (Apple TVs).** Screenshots and video need Apple's developer image on the Apple TV. The image
pymobiledevice3 downloads is the iPhone/iPad one (its manifest lists no Apple TV boards; tvOS 27 rejects it with
`invalid asset: ginf`). The tvOS image comes with Xcode: `/Library/Developer/DeveloperDiskImages/tvOS_DDI`. On a Mac
with Xcode it is found automatically; elsewhere copy that folder next to the EXE, into the results folder, or pick it
when asked. It stays on the Apple TV until it restarts.

## Licence

This tool bundles [pymobiledevice3](https://github.com/doronz88/pymobiledevice3), which is GPL-3.0-or-later, so this
tool (`tools/atv_screen_test/`) is distributed under GPL-3.0-or-later as a separate program. It is not part of, and
is not linked into, the Fleet Controller EXE.

## Build

`.github/workflows/atv-screen-test.yml` builds `AppleTV-Screen-Test.exe` on Windows and publishes it as the
**pre-release** `atv-screen-test-v<version>` (a pre-release, so the controller's auto-update never offers it).
