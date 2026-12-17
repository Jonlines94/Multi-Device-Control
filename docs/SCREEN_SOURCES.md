# Screen sources (0.12.0)

Each device has a **Screen source** setting: AUTO, APPLE NATIVE, GOOGLE NATIVE, NETWORK VIDEO, EXTERNAL AV, NONE.
Normal installs use AUTO. Set it in the Screen Capture Lab (`#/screenlab`), or `PUT /api/screen-sources/{device_id}`.

| Mode | Result |
|---|---|
| AUTO | Metadata only. Native capture is not proven on hardware, so AUTO never starts it. |
| APPLE NATIVE | Apple TV only. Experimental screenshot loop (`apple_capture.py`), UNVERIFIED on hardware. Needs `pymobiledevice3` installed separately and an elevated process. |
| GOOGLE NATIVE | Reports "no Google TV native source is available". |
| NETWORK VIDEO / EXTERNAL AV | Generic `NetworkVideoScreenSource`. Types: HTTP snapshot, MJPEG, RTSP, HLS, SRT. |
| NONE | No picture, by choice. |

## Network video

Configuration: source type, stream address, optional user name and password, expected device label, frames per second.
No manufacturer is assumed. HTTP snapshot and MJPEG are handled in the product. RTSP, HLS and SRT use FFmpeg, which is
not bundled (PATH, `tools/ffmpeg/` or `ATVFC_FFMPEG`); without it the source says so. FFmpeg may only read network
protocols, never local files. Passwords live in the encrypted vault; addresses must not contain credentials.

Quality: wall tiles up to 320 px wide, 5 fps; the expanded view up to 1280 px, 15 fps. A source only runs while the wall
or an expanded view is on screen, and stops when it leaves.

## Scalability to 25

One worker per visible device, one polling timer for the whole wall. Stream sources should be sub-streams at about
320x180. HTTP snapshot at 1-2 fps is the lightest. Many FFmpeg decodes cost CPU; check the controller PC with 25 sub-streams
before relying on it. Native Apple capture at 25 devices is untested.

## DRM

Protected video is never bypassed. It is black or missing; that is expected and acceptable.

## Proof

PASS in the Lab needs the engineer to change something on the physical device and confirm the picture followed.
The screenshots in `docs/img/*-simulated.png` come from `tools/preview_test_server.py`, a **simulated** source that
proves the pipeline only. They are not device captures.
