# DeckD - the cyberdeck on a phone, and its development tools, in one Android app

One app, updated over the air from deckhub, holding the tools used while building the deck:

| | |
|---|---|
| **Cyberdeck** | (2.3) the deck's own window on the phone - the page the Pi's 7-inch screen shows, served by the cyberdeck app (:8130): STATS, RADAR, RAD, MAP (God's Eye View rendered by the phone from the Pi's address), MAP SET, CAM. Destinations, detections, programs. |
| **Phone sensors** | (2.3) a location foreground service streaming this phone's GPS (speed, bearing), compass heading and barometer to the deck a few times a second with the deck token (`POST /phone/sensors`); the deck uses it when its own receiver has no fix and for a heading while stopped. Radar alerts arrive as notifications. Switch on the home screen; Android asks for location once. |
| **Programs** | (2.3) the Pi's heavy programs - God's Eye View and the ultrawide camera recorder - stay in reserve until a page or this card asks for them, and go back to reserve when idle (cyberdeck.yaml `programs`). The camera's system unit must be taken off boot once: `sudo bash ~/deck-stage/cyberdeck/reserve-programs.sh` on the Pi. |
| **Gauge Display** | the DiaGauge display: USB, deckhub (WiFi) or gauge link (WiFi, in the car) connection, second screen, mirroring, photos and text, display controls, the vehicle card, display and link firmware. Formerly the Gauge Link app (DiaGauge-FX/android, frozen at 1.3). |
| **Health Link** | wearable readings from Health Connect (Samsung Health, Ultrahuman, ...) to deckhub's health-ingest, as timestamped ground truth for the WiFi sensing (`pi/health`). Formerly its own app (android/health-link, frozen at 0.2). |
| **Deck pages** | the camera live view (:8001) and the CSI dashboard (:8000) over Tailscale. |

**Updates (OTA).** DeckD's home screen checks deckhub when opened (at most every 6 hours) and a background job checks every
6 hours and posts a notification. **Install** downloads the APK, checks its SHA-256 against `version.json` and installs over the
app; Android also refuses any APK not signed with the same key. After the first update, Android 12+ installs without a prompt.
Publish a new build with `bash release.sh "what changed"` after bumping `versionCode`/`versionName` in `app/build.gradle.kts`.

**Why the application id is still `com.cyberdeck.gaugelink`:** DeckD installs over Gauge Link, keeping its settings (deck token,
connection choice) and its permission to install updates, and every Gauge Link already on a phone finds DeckD on its own update
channel (`~/www/gaugelink` on deckhub, served by `server/gaugelink-updates.service` on the Tailscale address only). Health Link's
settings do not carry over (it was a separate app): enter the deck token once in DeckD's Health Link and grant Health Connect
access again; the first sync re-sends 30 days, which deckhub de-duplicates. Then uninstall the old Health Link app.

Build: `./gradlew assembleRelease` (JAVA_HOME = Android Studio's jbr). Signing: `keystore.properties` (gitignored) names the key.

**Dev build.** `./gradlew assembleDebug` makes `app/build/outputs/apk/debug/app-debug.apk`: id `com.cyberdeck.gaugelink.dev`, "DeckD dev"
in the launcher, version `x.y-dev`. It installs next to the release app (own settings, debug key) and never updates itself.

## Gauge Display - drive the DiaGauge display from a phone or tablet

An Android app that plugs straight into the salvaged display. No deck, no network, no PC: the phone becomes the display's USB host,
powers it over the cable, and talks to it with the same commands `tools/deck.py` and deckd use.

## Connecting

1. Connect the display's **USB-C** port to the phone with a **USB-C OTG cable** (C-to-C works on most current phones).
2. Android offers to open Gauge Link. Accept - opening it that way grants USB permission in the same step.
3. The dot turns green and the display's vitals appear.

The display can only have one host at a time, so unplug it from the UNO Q / Pi first.

## What it does

| | |
|---|---|
| **Deckhub (WiFi)** | The gauge is normally the Pi's second screen. Under Display, pick **Deckhub (WiFi)**, enter the deck token once and tap **Take over the gauge**: mirroring, the second screen, photos, text and display controls then go to the gauge through deckhub (TCP 47830, over the deck's WiFi or Tailscale). **Release** gives it back to the Pi's desktop. Firmware updates need the USB cable or the gauge link. |
| **Gauge link (WiFi)** | In the car, with no Pi: the Nano ESP32 inside the display joins the phone's hotspot (or runs its own `Gauge-Link` network at 192.168.4.1) and speaks the same frame protocol on TCP 47830. Pick **Gauge link (WiFi)**, enter the deck token and tap **Connect** - it tries the typed address, `gauge-link.local`, `192.168.4.1`, then looks for `_gaugelink._tcp` with mDNS. Everything above works over it; the line under the buttons is the link's `/status` (version, WiFi mode, network, address, the display firmware it sees). On `Gauge-Link` (no internet) Android may ask whether to stay connected - say yes; the app binds its connections to that WiFi so they do not leak out over mobile data. |
| **Gauge link updates** | With the link route picked, the **Gauge link** section updates the display over WiFi: pick a `.bin`, use the copy saved from deckhub, download deckhub's newest, or **Get** one from any address (e.g. a build served from the PC over Tailscale). The same checks as a USB update run first; the app lets go of the frame service, POSTs the file to `/display/flash` (or **Write through the bootloader**, `/display/flash-bootloader`) and follows the link's job on `/status` until the display is back. Keep the ignition on while it programs. **Recover** writes back the link's known-good image; **Reset the display** resets it. **Update the link…** sends the Nano's own `gauge_link.ino.bin` to `/link/update` and waits for it to return with its new version. |
| **Gauge link over USB** | Flash the Nano ESP32 itself with no WiFi, token or PC: plug the Nano's own USB-C into the phone (OTG), pick `gauge_link.ino.bin` (or **Get** it from an address) and tap **Flash the Nano**. The app walks the serial control lines through esptool's reset pattern so the sketch restarts into the ESP32-S3 ROM bootloader (303A:0009), asks once more for USB access, then (`EspRom.kt`) writes the sketch into the app slot that is *not* running, checks it by MD5, and only then writes the boot record (otadata) for it into the other sector and resets the Nano - a cable pulled half-way leaves the old sketch booting. A Nano whose sketch no longer starts: bridge B1 to GND, tap reset, remove the bridge (it shows as 303A:1001) and flash the same way. Tested against a simulated ROM in `EspRomTest`. |
| **Vehicle** | Display firmware 1.4+ (DiaGauge-FX/VEHICLE.md), on any route: live tiles with a bar for every channel with a reading (`Cv` twice a second while the screen is open; labels and ranges from `Ck`), metric or imperial (also sets the gauge page, `Cu`), OBD-II polling on/off (`Co`), the drive lock (`Cl`), **Show gauges on the display** (`G8`), the six gauge-page channels (`Cg`) and custom CAN signals (`Ca`/`Cr`, saved to the microSD with `Cw`). Older firmware is never sent `Cv` - it would read it as "CAN off". While the drive lock holds, mirroring and the second screen stop sending and say *Paused while the vehicle is moving*; they resume when the car has stopped. |
| **Second screen** | The display becomes its own 800x480 screen running a web browser, so the phone stays free for other apps. The app shows the live picture; tap and drag on it to click and scroll, and type into the page from the phone. Quick links for a clock, YouTube, Google and the deck's dashboard. |
| **Mirror this screen** | Your phone's screen on the display, up to 8 fps. **Fill** (no black bars, edges cropped), **Fit** (everything visible) or **Stretch** - switchable while it runs. On Android 14+ pick "A single app" in the prompt to show just one app. |
| **Choose a photo** | Any photo, EXIF rotation respected, using the same Fill / Fit / Stretch choice. |
| **Show text** | A text card, auto-sized to fill the screen. |
| **Display controls** | The display's own pages, backlight, set its clock from the phone, save settings. |
| **Notifications** | Optional: each new phone notification shows for a few seconds in the display's status bar, without leaving the page it is on. Android asks once for notification access. Ongoing ones (music, navigation) are skipped. |
| **Display firmware** | Shows which firmware the display runs and updates it from the phone: the newest build from deckhub, a `.bin` you pick, or the copy the phone kept from its last download (works with no network). Can update the display automatically whenever a new build is published. |
| **Terminal** | Any firmware command; `?` lists them all. |
| **Updates** | Checks deckhub over Tailscale, downloads, verifies and installs new versions. |

### Why the second screen is a browser, not "any app"

Android does not let an ordinary app launch *other* apps onto a screen it created - an app could otherwise read another app's content
off its own surface. A browser covers most of what you would want on a second screen (video, dashboards, documents, the deck's web UI)
and it is ours to drive. The second screen renders at exactly 800x480, so it always fills the panel with nothing scaled.

## Updates (private, over Tailscale)

The Pi (deckhub) serves releases on your tailnet only - its update server is bound to the Tailscale address and refuses the plain LAN.
The app checks every six hours and from **App > Check for updates**; keep the Tailscale app connected on the phone.

Each download is checked against the SHA-256 in `version.json`, and Android refuses any APK not signed with the installed app's key.
The first update shows Android's install prompt (and asks once to allow Gauge Link to install updates); after the app has installed
itself once, Android 12+ lets later updates through without a prompt.

**Publishing a release** (from this PC): bump `versionCode`/`versionName` in `app/build.gradle.kts`, then

```
bash release.sh "what changed"
```

It builds the signed APK, writes `version.json` with its hash and copies both to `deckhub:~/www/gaugelink/`. The server itself is
`server/gaugelink-updates.service`.

**The signing key** is `C:\Users\Benjamin\.android\gaugelink-release.jks`, its password in `keystore.properties` (both outside git).
Back them up: every release must be signed with this key, and if it is lost the app has to be uninstalled before a new one installs.

## Updating the display's firmware

The display updates itself: it takes the whole image into RAM, checks its length, CRC-32 and vector table - and that the part it will
not rewrite (its own updater) matches what it already has - and only then rewrites its flash. So:

- **Unplugging while the file is being sent is safe.** The display times out and keeps its old firmware.
- **The ~10 seconds of writing that follow are not.** The display says so on its own screen ("DO NOT UNPLUG") and the app warns too.
  Power lost then means recovering it once with the J1 cable (see the main README).
- The app checks every file the same way before sending it, so a wrong file never reaches the display. After the display restarts, the
  app reconnects, asks it for its version and says whether the update took.
- Firmware older than 1.0 cannot report its version; the app shows that and still updates it.
- A build that changes the display's updater itself is refused by the display ("flash it once with the J1 cable") - nothing changes.

**Publishing firmware** (from this PC): bump `FW_VERSION` / `FW_VERSION_CODE` in `fw/src/version.h`, then

```
bash tools/release-firmware.sh "what changed"
```

It builds the firmware, runs the display's checks on it, and copies it with `version.json` to `deckhub:~/www/firmware/`. Phones with
automatic updates on install it the next time they are connected to the display (or within 15 minutes if they already are).

## Built in from what we learned on the hardware

- **8 fps is a hard limit.** Past it the display's JPEG decoder stops acknowledging frames and it wedges until power-cycled - it has no
  reset line. The app never sends a frame before the previous one is acknowledged and caps the rate at 8. If it wedges anyway, the app
  stops hammering it and tells you to power-cycle it.
- **Brightness on phone power.** The panel drops itself off USB near full brightness; a phone supplies less than a powered hub. The app
  sets a safe backlight (3 of 7) when it connects, and warns above 4. Turn that off under Display controls if you are on a powered hub.
- **The display only talks after DTR.** It stays silent until the host raises the serial control lines, so the app does that first.

## Building

Android Studio, or from the command line with its bundled Java:

```
cd android
set JAVA_HOME=C:\Program Files\Android\Android Studio\jbr
gradlew assembleDebug
```

For a first install, open `http://deckhub:8110/gaugelink/GaugeLink.apk` in the phone's browser with Tailscale connected (or copy the
APK across). After that the app updates itself.

Requires Android 8.0 or newer and a phone that supports USB host (almost all do).

## Layout

- `Display.kt` - the three routes; `FrameService` is the frame protocol shared by deckhub and the gauge link (two instances).
- `LinkHttp.kt` - the gauge link's HTTP API (status, remote flashing, link update), finding it (WiFi binding, mDNS).
- `Vehicle.kt` - `Cv`/`Ck`/`Co` parsing, units and custom-signal commands (tested by `VehicleDataTest`), and the drive-lock state.
- `GaugeLink.kt` - the USB serial link and the display's protocol (commands, frames, acknowledgements). No driver library: the display
  is plain CDC-ACM, so it is two bulk endpoints and two control requests.
- `Frames.kt` - fitting pictures to 800x480, JPEG encoding, text cards.
- `FramePump.kt` - the shared frame loop: one frame in flight, 8 fps cap, back-off on a wedged display, live preview.
- `MirrorService.kt` - screen capture (MediaProjection) as the foreground service Android requires for it.
- `SecondScreenService.kt` - the private 800x480 virtual display, the browser on it, and replayed touches and typing.
- `Updater.kt` - update check, verified download and self-install.
- `Flasher.kt` - the display firmware update protocol, with no Android in it; `FlasherTest` runs it against a simulated display.
- `DisplayFirmware.kt` - firmware releases from deckhub, the verified download and the copy kept on the phone.
- `NotifyForwarder.kt` - phone notifications to the display's status bar.
- `MainActivity.kt` - the screen.
