# Getting started

Streaming Device Fleet Controller lets you see and control all your Apple TVs and Google TVs from one computer:
a live Screen Wall, one remote for many TVs, app buttons, and a check of which apps are signed in.
Everything runs on your own computer and network - nothing goes to the cloud.

This takes about 15 minutes for the first few TVs.

---

## 1. Download

Open **https://github.com/Jonlines94/Multi-Device-Control/releases/latest** and download the file for your computer:

| Computer | File |
|---|---|
| Windows 10 or 11 | `StreamingDeviceFleetController-Setup-<version>.exe` |
| Mac with an Apple chip (M1, M2, M3, M4) | `StreamingDeviceFleetController-macos-arm64-<version>.dmg` |
| Mac with an Intel chip | `StreamingDeviceFleetController-macos-x86_64-<version>.dmg` |

Not sure which Mac? Apple menu > **About This Mac**: it says "Chip: Apple M..." or "Processor: Intel".

The computer must be on the same network as the TVs, or able to reach them (other VLANs are fine - see step 4).

## 2. Install

### Windows

1. Double-click the downloaded `Setup` file.
2. If Windows says **"Windows protected your PC"**: click **More info**, then **Run anyway**.
   (The app is not yet signed with a Microsoft certificate, so Windows shows this the first time.)
3. Follow the installer. Open **Streaming Device Fleet Controller** from the Start menu.

### Mac

1. Double-click the downloaded `.dmg` and drag the app into **Applications**.
2. Open the app from Applications. macOS will say it cannot check the app. Click **Done** (not Move to Bin).
3. Open **System Settings > Privacy & Security**, scroll down, and click **Open Anyway** next to the app's name.
   Enter your password, then click **Open Anyway** again.
   (The app is not yet signed by Apple, so macOS asks this once.)
4. When macOS asks to find devices on your **Local Network**, click **Allow** - without it no TVs can be found.

If the app only bounces in the Dock and never opens, open **Terminal** and paste this one line, then open it again:

```
xattr -dr com.apple.quarantine "/Applications/Streaming Device Fleet Controller.app"
```

## 3. Updates

You never need to download it again. The app checks for updates by itself; when one is ready, **Update available**
appears at the bottom left - click it and the app updates and restarts. You can also click **Check for updates**.
Your TVs, pairings and settings are kept.

## 4. Find your TVs

The first time the app opens, a short **Setup** wizard starts:

1. **Welcome** - optionally type the property name (for example the boat, hotel or house).
2. **Find devices** - click **Find devices**. TVs on this computer's network appear within a few seconds.
   - TVs on another network or VLAN: use **Scan IP range** (for example `10.30.0.1 - 10.30.0.254`) or **Add by IP**.
   - Save networks you use often under **Discovery networks**, so they are searched every time.
3. **Found devices** - tick the TVs you want and click **Add selected**.
4. **Pair devices** - click **Pair** next to each TV. A code appears on that TV; type it in. Once per TV.
5. **Organise** - give each TV a room name, group (for example Crew, Guest, Owner) and location. You can do this later.

After the wizard, the **Overview** page shows **Get set up**: a checklist of the next steps with a button for each.
It ticks itself as you go.

## 5. See the screens

Go to **Screen setup** (left menu).

**Apple TV** - the Apple TVs need tvOS 27 or later. Then:
1. **Once on this computer:** Apple's *tvOS developer image* - a folder called `tvOS_DDI`, from Xcode 27 or later on
   a Mac (Apple's file, so it cannot be included in the app). Put the folder in **Downloads** or on the **Desktop**
   and the app finds it by itself, or paste its path in Screen setup and click **Use this folder**.
2. Click **Pair** next to the TV (or **Pair all unpaired**). A code appears on the TV; type it in. Once per TV.

**Google TV** - once per TV, on the TV itself:
1. **Settings > System > About**: select **Android TV OS build** and press OK seven times, until it says you are a developer.
2. **Settings > System > Developer options**: turn on **USB debugging**.
3. In the app, click **Connect** next to the TV. The TV asks **"Allow USB debugging?"** - tick
   **Always allow from this computer** and press OK. Click **Connect** again.

The TV works over its network cable - no USB cable is needed. Paired TVs then show live on the Screen Wall.
Netflix, Disney+ and other protected video shows black on the wall - that is normal and cannot be changed.

## 6. Build your Screen Wall

Go to **Screen Wall**. Click an empty screen and choose a TV. The wall grows as you add TVs.

- Walls are tabs at the top: **+** makes a new one (for example one per group). Right-click a tab or use the
  **x** to rename or delete it.
- **Remote** controls every TV you tick on the wall at once.
- **Wall mode** fills the whole screen.

## 7. Choose your apps

Go to **Applications > App library** and tick the streaming apps you use. Each one becomes a button on the remotes
that opens that app on every chosen TV.

## 8. Check which apps are signed in

Go to **Sign-in status**. Tick TVs and apps and click **Check now**. Each TV opens each app, the app reads its
screen, and you see **Signed in**, **Signed out** or **Needs code** for every TV and app.

For **Needs code**: click **Open page**, sign in to that service in your browser, and type the code shown.
To check every day by itself, tick **Check every day at**, choose a time and click **Save**.

---

## If something does not work

| Problem | What to do |
|---|---|
| No TVs found | Check the computer and TVs are on the same network, or use **Scan IP range** with the TVs' network. On a Mac, check **System Settings > Privacy & Security > Local Network** allows the app. |
| A TV says Offline | Make sure it is on and awake. Open **Diagnostics**, choose the TV and click **Network check** - it says exactly what failed. |
| Pairing code not shown | On Apple TV open **Settings > Remotes and Devices > Remote App and Devices**, then press Pair again. |
| Google TV says nothing answered on port 5555 | USB debugging is off, or the TV restarted. Turn it on again in Developer options and click **Connect**. |
| A wall tile is black | Protected video (Netflix etc.) is always black. Otherwise check the TV is paired in **Screen setup**. |
| Anything else | **Settings > Support bundle** makes a file with the app's logs (no passwords). Send it to support. |
