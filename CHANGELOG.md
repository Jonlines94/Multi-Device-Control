# Changelog

## 0.35.0 - Rename tiles on the screen wall

- **Name a tile whatever you like** - handy when you've set a channel on a device. In Edit mode each tile now has a **Name tile…** button; type a name (e.g. "Sky Sports", "BBC One") and the tile shows it instead of the device name. The device's real name stays underneath in small text and in the tooltip, so you always know which unit it is.
- The custom name belongs to that tile on that wall only - it never renames the device anywhere else, and it travels with the device if you move or swap the tile.
- Clear it any time with **Use device name**, and the tile goes back to showing the device's own name.

## 0.34.0 - iPad version dashboard

- **New: an iPads page.** See every iPad's installed iPadOS version alongside the latest Apple has released for that exact model, and get a clear **"Update available"** warning on the ones that are behind. The latest-version list comes straight from Apple's own public update feed, so it stays correct without any account or key.
- Add an iPad by its IP address and pair with it once (the same quick trust/PIN step the Apple TV screen view uses). After that, "Check all" reads every paired iPad's version in the background, and an optional daily check keeps the warnings up to date on its own.
- This is **version visibility only** - it never changes an iPad. Pushing an iPadOS update to a fleet needs MDM, which Apple requires for over-the-air OS updates; that is a separate project and not something this controller pretends to do.
- Works offline: if the yacht can't reach Apple, versions still show and the page says plainly that the "latest" check may be out of date until it's back online.

## 0.33.0 - Google TV app buttons work

- **Fixed: app buttons did nothing on Google TV.** The buttons open an app by sending a link to the TV, and most app ids are package names, not links - so nothing happened. Google TVs now open apps over the same ADB link used for screen view and typing: a package name opens by the app's own launcher (TV apps and sideloaded apps both), and a deep-link id is opened directly. Apple TVs are unchanged. If a Google TV is not set up for screen view, it still tries the old link method.
- A clear message now when an app is not installed on that Google TV, instead of a silent no-op.

## 0.32.0 - Live wall stays live with many screens

- **Fixed: Apple TV live tiles froze as more were added.** A tile whose decoder fell behind stopped showing pictures altogether and drifted further and further behind. Measured on a deliberately slow test computer with moving 4K pictures: 4 tiles went from 0 fps (6 s behind and growing) to about 5 fps; 10 tiles from 0 fps (10 s behind) to over 3 fps each, never more than about 2 s behind.
- Tiles now always show their newest picture on time, lighten the decoding when they fall behind (skipping frames nothing else depends on), and if still too far behind restart their stream to catch up instead of drifting.
- **Windows:** when this computer's graphics chip can do it, decoded pictures stay on the graphics chip and only the ones shown are copied down (before: every picture, up to 60 a second per Apple TV, most never shown). Tested once on each computer with a built-in clip; if the test fails nothing changes.
- **Honest labels:** an Apple TV only sends pictures when its screen changes, so a home screen used to read "0.2 FPS" although it was up to date. Tiles now say **SCREEN STILL**, the real rate, or **PC BUSY** (moving faster than this computer can show).
- Screen Wall > Live tiles panel: still screens no longer count as slow (no more false "OVERLOADED"); each tile shows pictures shown / sent, the size the Apple TV really sends, and how often it had to catch up.

## 0.31.0 - Ready for an always-on PC

- **Start with the computer** (Settings > Getting started): the controller opens by itself, minimised, when you log in - so the Screen Wall, the daily sign-in check and the nightly backup keep running after a restart. Windows and Mac, installed program only.
- **Automatic backups** (Settings > Backup & recovery): a backup every night at the time you choose, copied to a folder you choose (a NAS or file share works), old copies removed after 7-180 days. If the computer was off at backup time it backs up as soon as it is on again. Optionally includes the TV pairings, so a restore needs no re-pairing. **Back up now** makes one straight away; the last result (or failure) is shown.

## 0.30.1 - Light mode

- **Settings > Appearance > Theme:** **Match system** (the default - follows your computer's light or dark mode and changes with it), **Dark** or **Light**.
- The light look keeps the navy menu down the side (where the Lines Dev logo sits); Wall mode stays dark in both, like a real monitor wall.

## 0.30.0 - New look

- **Night-bridge look:** deep navy surfaces instead of flat grey, so live screens and status colours stand out like lit instruments.
- **Manrope typeface**, shipped inside the app (works offline): crisper text and even-width numbers for readouts.
- The Lines Dev cyan-to-magenta gradient now marks the main action on each page, the selected menu item and progress bars - used sparingly.
- Panels, the Overview counters, dialogs and the setup guide sit on raised surfaces with softer corners; tables and fields are tidier.
- Menu and section labels are in normal case instead of capitals (the Screen Wall keeps its monitor-style labels).
- Screen Wall tiles look like monitors on a dark rack; empty screens are dashed and light up when you point at them.
- Keyboard focus is clearly outlined; animations are turned off when the computer asks for reduced motion.

## 0.29.3 - Pop-ups close when you change page

- A pop-up window (for example choosing a TV for a wall screen) now closes when you move to another page, instead of staying on top of the new page.

## 0.29.2 - What's new

- After an update, a short **What's new** window lists what changed since the version you last used. It shows once; **Got it** closes it. A brand-new install does not show it.

## 0.29.1 - Getting started guide

- **Getting started guide** (docs/GETTING-STARTED.md, linked at the top of the README): download, install on Windows and Mac (including the first-open security prompts), find and pair TVs, screen view for Apple TV and Google TV, Screen Wall, apps, sign-in status, and a short "if something does not work" table. Easy to send to a new user.
- README now opens with what the app does and where to download it; the technical detail follows below.
- **Screen setup:** when Apple's tvOS developer image is missing, the folder box is right in the Apple TV section (no need to open a TV first). It is still found by itself in Downloads or on the Desktop.
- **Get set up:** "Pair TVs" opens Devices showing only the TVs that still need pairing. Screen view counts as set up once any TV shows its screen (some TVs cannot).
- Settings: the Per-address wait box showed nothing at its default (1 second); fixed.

## 0.29.0 - Easier to set up

- **Get set up (Overview):** a step-by-step guide - add TVs, pair them, groups, screen view, a Screen Wall, apps, sign-in check. Each step says why it matters, has one button to do it, and ticks itself when it is done. Hide it when you are finished; Settings > Getting started brings it back.
- **Tidier menu:** grouped into Watch & control, TVs, Set up and Apps. Discovery is now called **Find TVs**. Accounts lives inside Applications (one less menu item).
- **First run:** the setup wizard now hands over to the guide ("Continue setting up") so screen view, the wall and apps are not missed.
- **Screen Wall:** a new install's wall starts automatic (one screen, grows as you add TVs). With no TVs yet it says what to do instead of showing empty boxes. Existing walls are unchanged.
- **Screen setup:** plain steps for Apple TV and Google TV at the top; the Google TV how-to opens by itself until one is set up; the advanced screen-source option moved to the bottom.
- **Applications:** opens on the App library (tick your apps) instead of the provisioning summary.
- **Sign-in status:** opens instantly, starts with the apps you chose in the App library, and says what to do when there are no TVs yet.
- Search fields and time boxes match the rest of the app; the Ctrl+K search knows every page.

## 0.28.1 - Delete a screen wall

- The selected wall tab now has a small **×** to delete it (not shown when it is the only wall).
- **Right-click** any wall tab for its options: rename, duplicate, screens and group, delete.
- **Screens and group** (wall settings) has a **Delete wall** button.
- Deleting still asks first; the devices on the wall are not affected.

## 0.28.0 - Sign-in status

- **New page: Sign-in status.** Tick the TVs and apps to check and press **Check now**. Each TV opens each app, the controller reads the screen and decides: *Signed in*, *Signed out*, *Needs code* (with the code and the web address), *Not sure*, *Not installed?*, *Off*, *In use* or *Can't read screen*, then the TV goes back to Home. Several TVs are checked at the same time (1-8 at once, 4 by default); TVs someone is using are skipped unless you untick that.
- **Codes waiting:** every code a TV is showing, with **Copy code** and **Open page** (opens that service's activation page in your browser). Codes expire after a few minutes - check again for a fresh one.
- **Results grid:** TVs down the side, apps across the top, with totals.
- **Automatic daily check:** tick, pick a time, Save. It checks the TVs and apps ticked on the page once a day while the controller is open.
- Screens are read on the computer, offline: Apple's own text recognition on a Mac (Intel and Apple silicon), RapidOCR on Windows. What a screen says is never logged or saved - only the decision, the code and the address.
- Google TVs are read over the ADB link (USB debugging, as for screen view). Apple TVs need to be paired for screen view (Screen setup).
- Works in Google TV *apps only* mode: each app is opened and read on its own; nothing relies on Google sign-in or Search.
- Any app in the app library can be checked; Netflix, Disney+, Prime Video, YouTube, Max, Paramount+, Peacock, Plex, Spotify, Twitch, BBC iPlayer and ITVX have their own screen rules for surer answers.

## 0.27.12 - Quote marks and Clear on Google TV; walls grow by themselves and are tabs
**Google TV keyboard (typing over ADB)**
* **Apostrophes and double quotes now type.** Android's `input text` types nothing at all when one character is
  missing from the TV's key map, and on the Streamer these two are - so "it's" vanished whole. They are now sent
  as real key presses (the apostrophe key; Shift + apostrophe), the rest of the text as before.
* **Clear TV field works.** The button showed for Google TVs in 0.27.10 but an old guard on the page stopped it
  sending anything.

**Screen Wall**
* **Automatic size** (the default for new walls): the wall starts with one screen and adds a space each time a
  device is put on it. Or choose **Fixed number** in Screens and group for an exact count and a clean finish.
* **Walls are tabs** across the top (Crew ATV, Guest ATV, Owner ATV...) instead of a drop-down; + makes a new wall.

## 0.27.11 - Google TV Clear TV field works
* **Clear TV field** on a Google TV (typing over ADB) now jumps to the end of the text and deletes back to empty.
  0.27.10 used Ctrl+A, which many TV text boxes (the Streamer's included) do not support.

## 0.27.10 - Google TV keyboard types over ADB
* **Google TVs set up for screen view now type through their ADB link** - Android's own `input text`, like a USB
  keyboard plugged into the TV. Typing, paste, Backspace and the new **Clear TV field** work in any app's text box.
  This does not depend on the TV's remote-keyboard link (Remote v2), which delivered no text on the Google TV
  Streamer by any method, Google's own included. It also works in **apps-only mode** (no Google search, Assistant
  or Google account needed). The keyboard panel says "Typing over ADB".
* One shell stays open per TV, so letters arrive without starting a new command each time. Characters
  `input text` cannot type (letters with accents, emoji) still go over Remote v2. Typed text is never logged -
  only its length.
* Google TVs not set up for screen view are unchanged.

## 0.27.9 - The Screen Wall fills the window
* **A smaller wall now makes bigger tiles.** The wall's shape is chosen for the space it has: the number of
  columns that gives the biggest tiles in this window (10 screens on a 1920 screen: 4 x 3 at full size; 3 screens:
  much bigger tiles instead of small ones in a large frame). It reflows when the window is resized and in Wall mode.

## 0.27.8 - Google TV delay measured on the TV itself; Diagnostics device picker fixed
* **Live test now measures the real delay.** It takes a still on the TV itself (what is on screen at that moment)
  and times when that picture arrives in the live view. It then tries three encoder settings - tuned, the TV
  encoder's own defaults, and Android's software encoder (some TV hardware encoders hold seconds of video) - and
  keeps the quickest for that TV. Needs live TV or a video playing.
* **Nothing is held back waiting for the next frame.** scrcpy now marks where each frame ends (framed stream), and
  every frame is followed by an end-of-frame marker so the decoder shows it at once. Before, each picture waited
  for the next one - long waits when the screen hardly changes. Servers that do not frame fall back to the plain
  stream automatically.
* **A still screen keeps the feed going:** the last picture is repeated every second (was 4 s), so the view never
  looks paused.
* **Diagnostics: the device list can be changed again.** It was rebuilt on every fleet refresh, which closed it and
  snapped back to the first device.

## 0.27.7 - Live keyboard fixed on Google TV and Apple TV; Google TV live view stays live
**Keyboard**
* **Google TV: typing no longer replaces the previous letters.** A Remote v2 text edit carries the whole field
  (as Google's own library sends it); the keyboard sent only the newest letters, so the TV replaced the field with
  them. The app now keeps the field's current text in memory (never logged, saved or shown - only its length
  appears anywhere), inserts the new letters at the cursor and sends the whole field. Backspace keeps it in step.
* **Apple TV: typing and paste keep every letter.** pyatv's append restarts the tvOS text session on every call,
  and the next insert could replace the previous one. The app now reads the field and sets the whole field to what
  it held plus the new text (pyatv's append only for a field that cannot be read). Paste uses the same route.
* A space typed on its own in the live keyboard (after a pause) is now sent; it was refused as "no text".

**Google TV live view**
* **No more growing delay.** If the computer could not show pictures quite as fast as the TV sent them, the
  difference queued up between the TV and the screen and the delay grew every second (about 4 s after a while).
  The stream is now read at once, and when pictures queue up the app jumps to the newest full picture and skips
  the stale ones - only the newest decoded picture is ever shown, as on Apple TV. A slow computer shows fewer
  pictures a second, never older ones.
* The TV now sends a full picture every second (was 10), so a jump ahead is short, and encodes at the size shown
  (1280 wide for the big view, 960 for tiles) - less to send, decode and convert.

## 0.27.6 - Google TV live view: the real cause of "Aborted" fixed
* The Live test on the Google TV Streamer showed the fast route works (first picture in under 2 s) and found the
  cause of the earlier "Aborted": scrcpy's clean-up deleted the server file from the TV when a session ended, and
  the next start (e.g. tile to big view) ran a file that was no longer there. Clean-up is now off (the file stays
  in the TV's temporary folder) and the app checks the file is there before every start.

## 0.27.5 - Google TV live view: works out how to start on each TV
* On the Google TV Streamer, scrcpy's screen server was stopped by Android as it started ("Aborted"), so the
  slow fallback was used. The app now tries three ways of starting it in turn - separate arguments with the
  input kept open, one quoted shell line with nohup (the fix others reported for exactly this error over network
  ADB), and scrcpy's defaults - and remembers, per TV, the one that works.
* If none works, the TV's own system log for that moment is saved to the app log, and the big view's label points
  to the new **Live test** button.
* **Screen setup > Google TV screen view > Live test**: tries each start method on that TV and shows a report
  (TV model, Android version, each method's result and output, the TV log) with **Copy report**.

## 0.27.4 - Google TV live view really uses the fast route
* Fixed: on a real Google TV the fast live picture (scrcpy's screen server) never started and the slow fallback
  (screenrecord) was used instead. The app hung up if the TV's video encoder took more than 1.5 seconds to send
  its first picture, and the server accepts only one video connection, so hanging up stopped it. The app now
  stays connected while the encoder starts and only reconnects when the line is actually closed.
* If the fallback is ever used, the big view now says why, after "SCREENRECORD".

## 0.27.3 - Google TV live view through scrcpy's screen server
* **Smooth, low-delay Google TV live picture.** The live view now uses scrcpy's screen server (the open-source,
  Apache-2.0 engine behind the scrcpy mirror), the standard way to stream an Android screen over ADB. It is copied
  to the TV's temporary folder for the session (no app is installed), encodes with the TV's own hardware encoder
  at a steady rate and keeps the picture flowing when the screen is still. No 3-minute restarts.
* Android's screenrecord stays as a fallback; the big view shows "SCREENRECORD" when the fallback is in use.
* The server comes with the app (next to adb), taken from the official scrcpy release at build time, checked
  against its published SHA-256, with its licence alongside.
* Google TV tiles and the big view now say GOOGLE TV LIVE (they said APPLE TV LIVE).

## 0.27.2 - Google TV live view without the lag
* The Google TV live picture no longer lags behind the TV. Android only sends a frame when the picture changes,
  and the decoder was waiting for the next frame before showing the current one (frame-rate filter) and holding
  several frames back (multi-threaded decoding). Now every frame is decoded on one thread and shown at once; the
  frame rate is capped in the app in a way that always ends on the newest picture.
* The big (expanded) Google TV view now runs at up to 25 pictures a second (was 15).

## 0.27.1 - ADB comes with the app
* **Google's ADB tool is now part of the install** (Windows: in the program folder; Mac: inside the app), so Google
  TV screen view needs nothing else installed on the computer. It is Google's own Android SDK Platform-Tools,
  taken from Google at build time (as the open-source scrcpy does), with Google's NOTICE file alongside.
* The app's adb runs its own background server on port 5039 (not adb's usual 5037), so another adb on the same
  computer never interferes, and it is stopped when the app closes so updates can replace it.

## 0.27.0 - Google TV screen view (developer mode, opt-in per TV)
* **Google TVs can show their screen on the wall**, the same way as paired Apple TVs: live while a live place is
  free (the same live limit), stills otherwise, live at full size in the expanded view. Only Google TVs you set up
  in **Screen setup > Google TV screen view** change; every other Google TV stays control only, as before.
* **Two ways to set a TV up (once per TV):**
  * **A. USB debugging** (cable stays in): turn on Developer options > USB debugging, press **Connect**, allow
    this computer on the TV once ("Always allow from this computer").
  * **B. Wireless debugging** for TVs where A finds nothing on port 5555: the TV must be on Wi-Fi for this
    (Android switches it off on a cable). Pair with the 6-digit code; the controller then switches the TV to the
    fixed port 5555 so it keeps working once the cable is back in, until the TV restarts.
* Uses Google's own ADB tool (Android SDK Platform-Tools), not bundled: **Install ADB** on the Screen setup page
  installs it with winget (Windows) or Homebrew (Mac). Every ADB and FFmpeg process runs with no window.
* Live picture: Android's screenrecord sends H.264, decoded by FFmpeg. Android stops each recording after
  3 minutes; it restarts by itself. A still screen repeats its last picture so the tile is not marked stale.
* **Test** button shows one picture from the TV so you can check it matches. Protected video (Netflix, Disney+...)
  shows black; that is expected and never worked round. Cast is not used.
* Wall tiles with no picture now say **Pair for screen view** for Google TVs too. The Screen Capture Lab's ADB
  probe uses the same pairing.

## 0.26.0 - Apple TV: live by default once paired, pair them all from one page; easier to find your way
* **Apple TVs show live on the wall without a per-device setting.** A device whose screen source is Auto (the
  default) now uses Apple TV live as soon as that Apple TV is paired for screen view. Before, every Apple TV had to
  be switched to "Apple TV live" by hand.
* **Screen setup in the sidebar** (it was the Screen Capture Lab, reachable only through links). Opened without a
  device it lists **every Apple TV with its screen view state** (Ready / Not paired / Pair again / Not ready) and a
  **Pair all unpaired** button that goes through them one after another: each shows a PIN on its TV, you type it,
  and the next one starts. "Stop after this one" ends the run; a failed one can be retried or skipped. Choosing a
  device still opens its source settings and tests.
* **Tiles say how to get a picture.** A tile with no picture now has a link: "Pair for screen view" (Apple TV) or
  "Add an encoder stream" (Google TV).
* **Apple TV volume and more keys.** Volume up / down (passed on to the TV or amplifier over HDMI-CEC where the
  Apple TV controls volume), next, previous, skip back / forward and channel up / down now work on Apple TVs from
  every remote, including the wall remote. Apple TVs have no mute key.
* Fixed: the Diagnostics page logged server errors for simulated Google TVs (the keyboard checks now say they need
  a real Google TV).
* #/devices opens the Devices page (it used to fall back to the Overview).

## 0.25.0 - UDP / RTP multicast screen source (IPTV encoders, ZeeVee)
* **New screen source type: UDP / RTP multicast.** IPTV encoder-modulators such as the ZeeVee HDb2880i send each
  HDMI input as an MPEG transport stream over UDP (multicast or unicast, MPEG-2 or H.264, about 20 Mbps for
  1080). Any device, including a Google TV, can now show its encoder channel on the Screen Wall: Screen Capture Lab
  > choose the device > Source: Network video > Source type: UDP / RTP multicast > address such as
  udp://239.1.1.1:5000 (VLC's udp://@239.1.1.1:5000 form is accepted too).
* **Receive on network card:** choose this computer's network card on the stream's VLAN; the multicast group is
  joined on that card.
* Tuned for encoder streams: enough probing to find an MPEG-2 1080 programme quickly (first picture in about 2
  seconds in testing), first video track only, interlaced (1080i) inputs deinterlaced, large receive buffer, and
  an 8 second "nothing arrived" timeout that explains what to check (encoder address / port, VLAN and IGMP,
  network card, Windows Firewall for FFmpeg).
* Google TVs start on "Network video" in the source form, since they have no picture of their own.
* Source types are shown by name in the form; user name / password fields are hidden for UDP (it has none).

## 0.24.0 - Streaming app library
* **Applications > App library.** 65 streaming and media apps (the big services, UK, international, sport, free
  TV, music, your own media, Apple's own apps) with the Apple TV bundle ID and the Google TV id for each. Tick the
  ones you use and each becomes a button on the remotes, including the Screen Wall remote. Untick to remove it.
  Search, filter by category, or show the ticked ones only.
* **Every id says where it came from.** A tick mark means confirmed: from Apple's own list of Apple TV app bundle
  IDs, a public reference that shows it working, or your own devices. A question mark means it is the id that
  app usually has and has not been confirmed yet.
* **Read from Apple TV** asks your Apple TVs (the selected ones, or every online paired one) which apps they have.
  Every library app found there takes the exact bundle ID that Apple TV reports: it is confirmed, any wrong id is
  corrected (a remote button using the old id moves to the right one), and "on 12/14" shows how many Apple TVs
  have it.
* **Test on Google TV** opens an app on a Google TV and reads back the app the TV reports on screen; when it
  opens, the Google TV id is confirmed. Google TV ids can be a package name or the app's own launch link.
* Removed the out-of-date notes saying Google TV cannot launch apps.

## 0.23.0 - Live tiles: no fixed ceiling, changes apply at once, load readout
* **A Live button on the Screen Wall.** It shows how many Apple TV tiles may play live at once ("Live 9") and
  opens a panel to change it: -1 / +1, type any number from 0 to 40, or **All** (every Apple TV on the wall). The
  frame rate per tile can be changed there too.
* **Changes apply at once.** Raising the number turns still tiles live within a few seconds (they used to wait up
  to 30 seconds, which looked like the wall was stuck at the old number). Lowering it steps the most recently
  started live tiles back to stills. Nothing needs reopening.
* **Load readout, for finding this computer's limit.** While the panel is open it shows every live tile's
  measured frame rate and decode time (the slowest first, below-target tiles highlighted), the average and
  slowest against the target, this computer's CPU and memory, and how much CPU and memory the screen helpers use.
  It labels the result OK, STRUGGLING, AT LIMIT or OVERLOADED. Raise the number a step at a time, give each step
  about 20 seconds, and the limit is where the slowest tile falls well below the target or the CPU reaches 100%.
* New dependency: psutil (CPU / memory figures).

## 0.22.0 - Google TV: the full remote, power, live status
* **The whole Google TV remote.** Besides the arrows, OK, Back and Home, Google TVs now take Play / pause, Volume
  up / down, Mute, and under **More keys**: previous, rewind, stop, fast forward, next, channel up / down, Guide,
  Info, Subtitles, Settings, Input, Menu and Power. **Double tap** and **Hold** (a real long press) work on Google
  TV too. Keyboard: + and - for volume, M for mute. Rows of keys the chosen devices do not have are hidden.
* **Power on / off for Google TV.** These use the TV's own wake and sleep keys rather than a toggle, so pressing
  Power on twice never turns a TV off. No "Check power support" step is needed.
* **Live status.** The controller keeps one connection open to each paired Google TV, and the TV itself reports
  what is happening, so nothing is polled:
  * the wall and device list show the **app on screen** by name (Netflix, YouTube, Home...), using your names from
    Applications first;
  * **STANDBY** when the TV is asleep;
  * the **volume** level (shown on the remote when one Google TV is chosen).
  The first button press is also instant because the connection is already open. You can turn this off in
  Settings > Google TV live status.
* Screen pictures from Google TVs are still not available: getting them needs ADB / developer mode or Cast, which
  this controller deliberately does not use. An HDMI encoder (RTSP / HLS / SRT) can still be added as a screen
  source for any TV.

## 0.21.1 - No more pop-up command windows on Windows
* **Fixed: rows of black command windows (about one per TV) flashing up every so often on Windows.** When the
  controller checked a Google TV it ran Windows' `icacls` tool to keep the pairing files private, and that tool was
  started with a visible window. It now runs hidden, and only when a file has actually changed.
* Also hidden: the Windows Firewall check, and the Apple TV Screen Bridge's own speed-test / decoder checks
  (helper 1.3.3).
* Safety net: on Windows the controller and the Screen Bridge now start every program hidden, including anything
  a library starts on its own, so no console window can appear. A test now fails the build if a new program
  launch could show one.

## 0.21.0 - Wall size, group walls, apps on the wall remote
* **Choose how many screens a wall shows (1 to 25).** Wall options (the ... button) > **Screens and group**. The
  grid lays itself out to keep the screens as big as possible (for example 10 screens = 4 across x 3 down,
  6 = 3 x 2). Making a wall smaller never loses a device: anything past the new number is kept, hidden, and
  comes back when you make the wall bigger.
* **Group walls.** Give a wall a group (your own names, for example Crew ATV, Guest ATV, Owner ATV, made under
  Groups). That wall then only offers, shows and controls that group's devices. Tick "Put this group's devices
  on the wall now" to fill it in one go. When a TV is added to the group later, an **Add 1 from Crew ATV**
  button appears on the wall. A TV taken out of the group shows NOT IN CREW ATV and the remote leaves it alone.
* **Apps on the wall remote.** Your favourite applications are buttons on the wall remote: one press opens the
  app on every chosen device at once. Apple TVs get the app's bundle ID and Google TVs get the Google TV package
  mapped to it under Applications. You can also type any bundle ID and press Open.
* **Sign in from the wall.** "Sign in..." on the wall remote starts the same sign-in as the Accounts page for
  the chosen devices. Each device uses the account assigned to it, and devices with no account, not paired or
  not supported are listed as skipped.
* Database v11 (two new wall columns, added automatically; a backup is taken first).

## 0.20.0 - Screen Wall remote
* **New: control many devices at once from the Screen Wall.** Click **Remote** in the Screen Wall toolbar. A
  remote opens beside the wall and every tile is chosen to start with. Click tiles to add or remove them, or use
  the quick buttons **All / Online / Apple TV / Google TV / None**. Each press goes to every chosen device at the
  same time, and the remote shows how many took it (for example "Up -> 4 of 6 devices").
* The keyboard works too: tick **Keyboard** on the remote to use the arrow keys, Enter and Backspace.
* In remote mode each tile keeps a small expand button, so you can still open one screen on its own.
* Fixed: remote presses failed in demo mode (simulated devices).

## 0.19.2 - Several Apple TVs at once
* **Fixed: pairing a second Apple TV knocked the first one off.** tvOS sends no identifier on its pairing screen,
  so every pairing was saved under the same name ("unknown") and each new pairing replaced the one before. Each
  pairing now gets its own name. Apple TVs paired before this version whose pairing was replaced show **"Pairing
  was replaced by another Apple TV - pair again"** in Screen Capture Lab; pair them once more.
* When an Apple TV refuses the pairing, the helper says so straight away ("pair it again") instead of searching
  all its ports for a minute on every retry.
* Capture Lab's old "not built into the controller" message now points to the Apple TV live setup.
* Apple TV Screen Test: the same pairing-name fix.

## 0.19.1 - Faster live decoding, on the graphics hardware where possible
* **New decoder in the Screen Bridge.** pymobiledevice3's own decoder turned every 4K frame into a full 4K picture
  (33 MB) and copied it three times: on a test machine it managed only ~17 frames a second, below the Apple TV's
  60 - so pictures fell behind and the delay grew. The new one:
  * **Mac**: VideoToolbox decodes in hardware **and scales on the GPU** to the size needed (640 px for a tile,
    1280 px for the expanded view), so only the small picture reaches the program.
  * **Windows**: hardware decoding through the graphics card (d3d11va, then dxva2, Intel Quick Sync, NVIDIA,
    AMD - whichever the PC has), otherwise the processor; then one combined scale and colour conversion.
  * Hands over only the newest picture, at most the frame rate asked for, so a busy moment never builds a queue of
    old pictures. On the same test machine (processor only): ~75 frames a second, no backlog, last picture within
    0.1 s.
* **Test this computer** (Screen Capture Lab -> Screen Wall): decodes a 4K test clip with every decoder this
  computer has, shows the time per frame, says whether the graphics hardware is used, and suggests how many tiles
  can be live at once (an estimate - each tile shows its real frame rate on the wall).
* Live tiles and the expanded view now show **GPU** or **CPU** next to the frame rate.
* **Safe on every Mac**: before the first live picture the bridge tries each VideoToolbox mode (decode + GPU
  scaling, decode only) in a separate test process, picks the fastest that works and remembers it. A mode that
  fails cannot take the live picture down; if none works the view uses the browser viewer. (On GitHub's virtual
  Apple Silicon Macs - which lack the GPU scaler - this is what keeps it safe; pymobiledevice3's own Mac decoder
  crashed there and managed 3-12 frames a second on the Intel ones.)
* If the new decoder cannot start on Windows, the bridge uses pymobiledevice3's own decoder as before.
* Measured on GitHub's build machines with the 4K test clip (no real graphics cards there): Windows 168 frames/s
  (old decoder 33), Intel Mac 33-59 (old 3-12).

## 0.19.0 - Live Screen Wall
* **Screen Wall tiles can now be live**, not just stills: each Apple TV on *Apple TV live* streams a small live
  picture (640 px, 6 frames per second by default) decoded by its Screen Bridge helper.
* **Most tiles live at once** (default 9) - set it for the computer in use. Tiles over the limit show a still every
  15 seconds and turn live by themselves when a place frees up. The expanded view is always live and does not count.
* **Ask the Apple TVs for a smaller picture** (on by default): live tiles ask the Apple TV's encoder for 1280x720
  instead of 4K, which would cut the decoding work about 9 times. This setting is NOT yet proven on tvOS: if an
  Apple TV does not start that way, the helper starts it again at its normal size by itself. The tile's real source
  size is recorded (`source_size`) so a test shows whether the Apple TV honoured it.
* Each live tile shows its real frame rate ("APPLE TV LIVE - 6 FPS"). The wall refreshes faster only while a tile is
  live. All tiles share the controller's normal address with short requests - no long-lived connection per tile, so
  the browser's ~6-connection limit does not apply.
* Settings: Screen Capture Lab -> any Apple TV on *Apple TV live* -> "Screen Wall": Live tiles, Most tiles live at
  once, Tile frames per second, Ask for a smaller picture.
* Tests: `tests/test_atvbridge0180.py` (live slots, the rest as stills, settings limits).

## 0.18.1 - Apple TV live view fixed
* **The live picture no longer flashes black and white.** Two faults: the expanded view rebuilt its picture area
  every time a device's status updated (reloading the picture each time), and the controller's own security policy
  blocked the helper's viewer, which runs on a different local port.
* **The live picture is now decoded by the Screen Bridge itself** (VideoToolbox on Mac, the bundled libav decoder on
  Windows) and sent to the controller as pictures, up to 15 per second at 1280 pixels wide. The controller plays
  them in the expanded view from its own address, so it works in the Windows and Mac windows alike - no browser video
  codec (HEVC) is needed. If decoding ever fails before the first picture, the view falls back to the helper's own
  viewer (now allowed by the security policy).
* Wall tiles keep their picture when the wall redraws.
* Network ports written down (README, "Network ports"): one TCP connection per Apple TV to port 49152 from its own
  local port - Apple TVs never share a connection; video travels inside it; gs.apple.com:80 for the image.
* Tests: `tests/test_atvbridge0180.py` (decoded live frames, fallback, the picture stream ending when the view closes).

## 0.18.0 - Apple TV live screen (Windows and Mac)
* NEW screen source **Apple TV live (tvOS 27, Screen Bridge)** - proven on a real Apple TV 4K (tvOS 27.2.1) across
  VLANs from a Mac on Wi-Fi: connected in about 1 second, live video at ~56 frames per second while moving.
  * **Screen Wall**: a still picture of each Apple TV every 15 seconds (a full 4K screenshot is 9-23 MB, so not
    more often). **Expanded view**: the live picture, inside the controller window.
  * Set it up in **Screen Capture Lab**: choose the source *Apple TV live*, choose Apple's **tvOS developer image**
    folder once (the `tvOS_DDI` folder from Xcode 27, build 27xxx or later - it is copied into the controller's
    data folder), then **Pair this Apple TV** with the PIN shown on the TV (once per Apple TV).
  * The developer image goes away when an Apple TV restarts; the controller puts it back by itself.
  * Works across VLANs: the Apple TV is reached by its IP address (no Bonjour needed). The controller computer must
    reach the Apple TVs on TCP 49152-65535.
  * Needs tvOS 27 or later. Protected video (films in Apple TV, Netflix...) shows black - by design.
* The work is done by a separate helper program, **Apple TV Screen Bridge** (`tools/atv_screen_bridge`, GPL-3.0
  because it includes pymobiledevice3). It installs and updates with the controller; the controller only starts it
  and exchanges text messages with it.
* Tests: `tests/test_atvbridge0180.py`.

## 0.17.3 - Check for updates from the sidebar
* A **Check for updates** button (with the version you are on) is now always in the sidebar, above the status
  line. It checks at once: if a new version exists the update window opens, otherwise it says you are up to date.
  When an update is known it becomes "Update available", as before. About -> Check for updates does the same.

## 0.17.2 - Pair every Apple TV; correct tvOS versions
* **Every identified Apple TV now offers Add & pair.** "No companion service" meant only that the scan did not see
  the Companion port (many probes at once over busy Wi-Fi / through firewalls get dropped). It is now shown as
  "Port not seen - pair to check", and pairing searches for the port again on that one Apple TV: a quick look, a
  slower second look, then a wider port range.
* The scan itself retries the Companion port search slowly when the quick search finds nothing.
* **tvOS versions corrected**: pyatv guessed unknown builds as "build - 4", which broke when Apple renumbered
  tvOS 18 -> 26. Builds 23x now show tvOS 26.x and 24x tvOS 27.x (previously "19.x" / "20.x").
* Tests: `tests/test_onboarding0172.py`.

## 0.17.1 - Opening reliably
* If an older copy of the program is still running (for example left behind by an interrupted update), a newer copy
  now asks it to close and takes over, instead of showing "already running" and closing. If the same version is
  already open, the message says where to look for its window.
* After an update restart the program keeps its usual internal address on Mac (a port the old copy has just
  released counts as free), so saved views are kept.
* Checked on macOS Tahoe 26.7 (Intel and Apple Silicon) by the build machines: 0.17 opens by double-click and from
  Terminal.

## 0.17.0 - The QuickTime method (Mac)
* NEW **Mac AirPlay screen** - the same Apple TV screen source QuickTime Player uses (File > New Movie Recording),
  built into the Mac app through a small native helper (`packaging/mac/atvcapture`, compiled for each chip):
  * Screen Capture Lab: new method **"Mac AirPlay screen (the QuickTime method)"** finds this Apple TV by its name,
    captures for 3 seconds and reports first-picture time, resolution and frames per second, with the picture.
  * Screen source mode **"Mac AirPlay (QuickTime method)"**: live pictures on the device view and the Screen Wall
    (about 4 fps on wall tiles, up to 12 fps when one device is open).
* Needs: the Mac app, the Apple TV on the same network as the Mac, **Camera** permission for the app (macOS treats
  the Apple TV screen as a camera; asked once) and possibly the AirPlay code shown on the TV the first time.
* Protected video (Netflix, Apple TV app films...) shows black - Apple's protection, expected.
* If the Apple TV is not listed, the Lab says which sources the Mac can see.
* Tests: `tests/test_mac_airplay0170.py` (with a stand-in helper); the release pipeline compiles and runs the real
  helper on both Mac chips.

## 0.16.1 - Clearer Screen Capture Lab message
* The Apple native capture methods in Screen Capture Lab now say plainly that they are not built into the controller
  and point to the separate Apple TV Screen Test tool, instead of showing Windows developer install commands.
* Mac first-open note: an app downloaded from the internet and not yet signed by Apple only opens by double-click
  after it has been approved (System Settings -> Privacy & Security -> Open Anyway).

## 0.16.0 - Mac app
* NEW **macOS app**: "Streaming Device Fleet Controller.app" for **Apple Silicon** and **Intel** Macs, in its own
  window (WebKit), with the same features as Windows. Install from the `.dmg`; updates arrive in the app.
* NEW **Mac auto-update**: the app picks the build for its chip, verifies the SHA-256, quits, swaps the app and
  opens the new version. Data is never touched.
* NEW **encrypted vault on Mac**: saved streaming-service passwords are encrypted (AES-256-GCM) with a random key
  kept in the macOS login Keychain - machine- and user-bound, like DPAPI on Windows.
* Mac data folder: `~/Library/Application Support/AppleTVFleetController`.
* The Mac app declares the network services it browses, so macOS asks once for **Local Network** access; allow it,
  or Apple TVs and Google TVs cannot be found.
* Error messages use native Mac alerts.
* Not yet signed or notarised by Apple: the first open needs System Settings -> Privacy & Security -> Open Anyway.
* Apple TV Screen Test 1.2.0 also runs on Mac, and checks whether the Apple TV appears as a video source to our own
  code (as it does in QuickTime) - the basis for a Mac capture box.
* Release pipeline builds and smoke-tests Windows and both Mac builds, runs a real Keychain round trip on a Mac,
  and publishes them together.
* Tests: `tests/test_mac0160.py`.

## 0.15.0 - A real desktop program
* The controller now opens in **its own program window** - no console window and no browser tab. Closing the window
  quits the program completely.
* The window is Microsoft Edge WebView2, which is part of Windows 10 and 11, so nothing extra is installed. The engine
  that talks to the Apple TVs and Google TVs runs inside the same program, reachable from this computer only.
* Downloads (backups, CSV exports, support bundles) and file pickers work inside the window; links to websites open in
  the normal browser. Saved views and layout are kept between runs.
* If the program is already open, starting it again says so instead of opening a second copy.
* Start-up problems are shown in a message box (with the log folder), since there is no console any more.
* In-app updates close the window, install, and open the program again.
* For development, `python -m app.launcher` still runs it in a browser.
* Tests: `tests/test_desktop0150.py`.

## 0.14.0 - Windows installer and in-app updates
* NEW **Windows EXE and installer** (`StreamingDeviceFleetController-Setup-<version>.exe`): per-user install, no administrator prompt,
  no Python or `setup.bat`. Start-menu shortcuts (normal and demo mode), optional desktop shortcut. Built by
  `.github/workflows/release.yml` (PyInstaller one-folder build + Inno Setup), and the built EXE is started and must answer
  `/api/health` before anything is published.
* NEW **in-app updates** from GitHub Releases of `Jonlines94/Multi-Device-Control` (`app/services/updater.py`): checked shortly after
  start-up and then every 6 hours, or at once from About -> Check for updates. "Update available" appears in the sidebar;
  Install and restart downloads the installer, **verifies its SHA-256** (missing or wrong checksum = refused, nothing is run), installs
  silently and starts the new version. The open browser tab reloads by itself. Drafts and pre-releases are never offered.
* Devices, pairings, accounts, settings and logs stay in `%LOCALAPPDATA%\AppleTVFleetController` and are never touched by an
  install, update or uninstall.
* Offline is normal: a failed check is shown quietly and retried later. `ATVFC_UPDATES=0` switches checks off.
* A source install can check for updates but is told to use `git pull`; only the installed EXE installs updates.
* Releasing: bump `PROJECT_VERSION` in `app/config.py`, add a section here, push to `main`. See `PACKAGING.md`.
* Tests: `tests/test_updater0140.py`.

## 0.13.0 - Application accounts, readiness and central provisioning
* NEW provider-independent **application accounts** (named, e.g. "Guest Netflix"; an e-mail address is refused as a name),
  **assignment** to devices, groups and locations with inheritance (device > group > nearest location, conflicts flagged), schema v10
  (additive; the 0.9.0 account table is untouched and imported). `docs/APPLICATION_ACCOUNTS.md`.
* NEW **readiness** per device and application (UNKNOWN ... READY_EXPECTED, READY_VERIFIED, ERROR, UNSUPPORTED), computed from
  configuration, observed facts and live operations. EXPECTED is never VERIFIED; launching is never readiness. NOT_INSTALLED is never
  "sign-in required". `docs/APPLICATION_READINESS.md`.
* NEW Applications page (overview, readiness matrix with legend and filters, accounts and assignments), device drawer
  "Streaming accounts" (Sign in / Verify / Resolve; "Pair device to continue" through the shared pairing dialog), central sign-in and
  **Provision missing** (only devices that need it, controlled concurrency, per-device state machines).
* NEW typed-credential path through the shared keyboard service, **closed by default** behind five gates (account, readable credentials,
  TEXT_CREDENTIALS, secure storage, switch ON) plus hardware-confirmed text entry for that platform. Logs say `PASSWORD SENT - n CHARACTERS`.
* NEW secure-storage self-test, e-mail masking in redaction, `applications.json` in the support bundle, restore reconciliation
  (`accounts_requiring_reentry`), `docs/SECRET_STORAGE.md`.
* NEW installed detection for Apple TV (Check installed), application diagnostics checklist and Run safe test, notifications
  (one summary, expiry per device), commissioning step "Application readiness" (optional).
* Generic assisted provisioner for Plex, YouTube, Prime Video, Disney+ and Hulu (ids unverified). Netflix logic remains in `NetflixProvisioner`.
* **Not hardware tested.** No Apple TV or Google TV was available. Google TV text entry remains the P0 blocker; typed sign-in on Google TV cannot be enabled until it is proven.

## 0.12.2 - Screen Capture Lab: first hardware report follow-up
* Lab result from the yacht PC (first physical run, Guest Cabin 1): FFmpeg found; every Apple native method stopped at
  "pymobiledevice3 not installed" (it is a separate, optional GPLv3 install); multicast Bonjour saw nothing from the device
  (the Apple TV is almost certainly on another VLAN). No frame was obtained, so no Apple result yet.
* NEW Lab method **direct (unicast) mDNS query** (`app/services/mdns_probe.py`): asks the Apple TV itself, across subnets,
  for every Bonjour service type it advertises (`_remotepairing`, `_apple-mobdev2`, `_remoted`...), with ports and TXT KEY
  names only. This answers question 3 of the Apple investigation for the real device and tells us whether the tunnel route
  has anything to connect to.
* Multicast Bonjour method is faster (about 5 s instead of 18 s) and says whether it saw any Apple service at all.
* The "pymobiledevice3 missing" message now carries the exact install command for a source install.
* Tests: `tests/test_mdns_probe0122.py` (local UDP responder).

## 0.12.1 - Startup regression fix (missing httpx)
* FIXED: the 0.12.0 build did not start (`ModuleNotFoundError: No module named 'httpx'`). `app/services/network_video.py`
  imports httpx, but httpx was declared only in `requirements-dev.txt`, so `setup.bat` (which installs `requirements.txt`)
  never installed it. It is now a pinned runtime dependency (`httpx==0.28.1`; `httpcore`, `certifi`, `idna` pinned in
  `requirements-lock.txt`). Audit of every third-party import in `app/` also found four directly imported packages that only
  arrived transitively; they are now declared too: `cryptography`, `zeroconf`, `protobuf`, `ifaddr`.
* NEW guards: `tests/test_dependencies0121.py` (every third-party import in `app/` must be in `requirements.txt` and the lock,
  every production module must import) and `tools/check_runtime_deps.py` (release gate: clean virtual environment with ONLY the
  declared requirements, imports every module). The launcher now imports the whole application before starting and names a
  missing package instead of a stack trace.
* Startup dialog / window title now say STREAMING DEVICE FLEET CONTROLLER (was APPLE TV FLEET CONTROLLER).
* Rule from now on: a new Python dependency is added to `requirements.txt` (and the lock) in the SAME change.
* No data, pairing, wall or settings changes. No installer / PyInstaller build exists in this project yet (see PACKAGING.md),
  so a packaged-EXE start test could not be run.

## 0.12.0 - Screen acquisition
* NEW: generic **NetworkVideoScreenSource** (HTTP snapshot, MJPEG, RTSP, HLS, SRT) feeding real frames into the existing
  Screen Wall tiles and expanded view. Per-device **Screen source** setting (AUTO / APPLE NATIVE / GOOGLE NATIVE /
  NETWORK VIDEO / EXTERNAL AV / NONE), DB schema v9 (`device_screen_sources`), credentials in the vault.
* NEW: **Screen Capture Lab** (`#/screenlab`): per-device capture methods with rank A-E, connection, pairing,
  permission, first frame, resolution, fps, latency, a displayed frame and an engineer CONFIRM step; JSON report export.
* NEW: Apple native capture prototype (RemotePairing tunnel + CoreDevice/DVT screenshot via an optional separate
  `pymobiledevice3` install). **UNVERIFIED on hardware.** Google TV native capture: none available.
* Tile quality is now 320 px / 5 fps. Research rewritten as an engineering investigation. See `docs/SCREEN_CAPTURE_RESEARCH.md`
  and `docs/SCREEN_SOURCES.md`.
* No Apple TV or Google TV hardware result exists for this release. Google TV text entry is still a release blocker.

## 0.11.0 - Screen Wall
* NEW: **Screen Wall**, a 5x5 multiviewer (25 slots) of managed devices with saved walls, immediate-save device
  assignment, move / swap (drag and drop and MOVE TO SLOT / SWAP WITH), an expanded device view that reuses the
  existing remote, keyboard and application launch, and an application-level Wall Mode. See `docs/SCREEN_WALL.md`.
* Database schema v8 (additive): `screen_walls`, `screen_wall_slots`, a device-delete trigger; default "Main Wall".
  Walls are part of backup / snapshot / restore, and device replacement transfers wall assignments.
* `ScreenSource` abstraction and stream lifecycle manager. **No device screen source exists**: tiles show metadata
  and "screen preview not available". Research in `docs/SCREEN_CAPTURE_RESEARCH.md`.
* Role actions `screenwall.view/control/edit/manage` (documented, not enforced).
* UNCHANGED and still open: Google TV text entry remains an unverified release blocker (see 0.10.11,
  `docs/GOOGLE_TV_TEXT_RESEARCH.md`). Nothing in this release has been hardware tested.

## 0.10.11
* Google TV text transport investigation: GoogleTVImeSession, Text Lab, selectable transports. See
  `docs/GOOGLE_TV_TEXT_RESEARCH.md` and `docs/ANDROID_IME.md`.

Earlier versions: see `README.md` and the documents under `docs/`.
