# AI Cyberdeck

| Board | Role | Code |
|---|---|---|
| Arduino UNO Q (2 GB) | Brain: local models (chat / coder / vision), voice, dashboard renderer, control API, OTA hub | `unoq/deckd/` (Linux service), `unoq/mcu_sensors/` (STM32U585 sketch: Modulino Thermo + Movement on Qwiic) |
| GIGA R1 WiFi + Display Shield | Touch console: keyboard, trackpad, push-to-talk microphone, 12 macro buttons, GPS, USB host for the gauge | `giga/deck_input/` |
| DiaGauge FX (salvaged STM32F769 display) | 800x480 screen for the AI dashboard | firmware lives in `../DiaGauge-FX` |

## Wiring (powered hub on the UNO Q, everything else wireless)

```
powered USB hub ──upstream──► UNO Q USB-C        (the hub MUST be powered: see below)
   ├── DiaGauge display USB-C   data + power     ~7 fps, 66 ms per frame
   └── ESP32 AV satellite       power only       (it talks to the deck over WiFi)
GPS TX ──► GIGA pin 0 (RX0)     (any RX pin works: port, baud and protocol are auto-detected; NMEA and u-blox UBX)
                                the UNO Q has its own u-blox on its D0/D1 (worker); the GIGA's receiver is the second one (gps_giga)
UNO Q Qwiic ── Modulino Thermo ── Modulino Movement
GIGA R1 + Display Shield: WiFi only, powered from its own USB-C or a hub port
```

**The UNO Q never supplies USB power.** Its USB-C is `power_role = [sink]`, `data_role = [host]`: it drives devices but takes power
rather than giving it, and the kernel logs `usb_vbus: disabling` at boot. A plain USB-C-to-USB-A adapter therefore leaves anything
attached dead - a **powered** hub is required, and it also keeps the UNO Q itself running. The dock's HDMI cannot work either: the port
reports no alternate modes, so there is no DisplayPort output on this board.


The GIGA finds deckd on whatever network it is on - home WiFi or the phone's hotspot - and opens two TCP connections to it. It listens
for deckd's UDP beacon, broadcasts its own `DECK?` probe (deckd answers it unicast, which gets through access points that swallow
broadcasts), retries the address that worked last, knocks on the optional `DECK_HOSTS` list from `arduino_secrets.h`, and after
20 s sweeps its own /24 on the control port (deck_input 0.21). The INFO page says which step it is on. What it cannot do is join a
network it has no password for: every network the deck uses on the road (the phone hotspot included) belongs in `WIFI_NETWORKS`,
and the UNO Q needs the same network added with `nmcli` - the GIGA has no Tailscale of its own, so deckd must be on the same WiFi.

* **control** – key/mouse events (injected into Linux through `/dev/uinput`), voice audio, GPS, macro buttons, status text
* **service** – dashboard frames (JPEG → forwarded to the gauge over USB), a transparent tunnel to the gauge, the GIGA's own OTA images

Both start with a shared token; with an empty token the WiFi link stays off. If the GIGA's USB-C is plugged into a computer instead,
it is a normal USB keyboard + mouse + serial port and speaks the same protocol over serial (that is the fallback transport).

## First-time setup

1. **GIGA** – edit `giga/deck_input/arduino_secrets.h` (WiFi networks, `DECK_TOKEN`), then upload once over USB:
   `arduino-cli compile -u -p COMx --fqbn arduino:mbed_giga:giga giga/deck_input`
2. **UNO Q** – copy the `unoq` folder over and run `bash install.sh` (and `bash install.sh models` for llama.cpp / whisper.cpp).
   Put the same token in `~/.config/deckd/config.yaml` under `net.token`, and choose an `api.token`.
3. **UNO Q microcontroller** – `python tools/deckflash.py mcu` (or upload `unoq/mcu_sensors` from App Lab / arduino-cli).
4. Open `http://<uno-q>:8080/` – the same frame the gauge shows, plus an ask box.

### Models (2 GB board: one model in RAM at a time, deckd swaps them per profile)

| Profile | Suggested GGUF | RAM |
|---|---|---|
| chat | Qwen2.5-1.5B-Instruct Q4_K_M | ~1.1 GB |
| coder | Qwen2.5-Coder-1.5B-Instruct Q4_K_M | ~1.1 GB |
| vision | SmolVLM-500M-Instruct Q8_0 + mmproj | ~0.7 GB |

Speech-to-text: whisper.cpp `base.en`. Text-to-speech: piper (`en_US-lessac-low`). Audio out: any ALSA device (USB dongle / Bluetooth).
All paths and commands are in `config.yaml`.

## Using it

* **STATS** (the start page) - the GIGA's screen as the deck's front statistics display: four swipeable pages of eight tiles
  (GPS, ROAD, SYSTEM, SENSORS by default). What they show is decided on the hub: `stats:` in `config.yaml` names a live-state
  path, format, unit and colour thresholds per tile, and `stats_sources:` pulls other boards' JSON into that state (roadwatch on
  the Pi 5 under `road.*`, the radar detector bridge under `radar.*`). deckd sends only the tiles that change, once a second.
  Swipe left/right to change page; tap a tile to run its `action` (same verbs as the macro buttons). The GPS page shows both
  receivers side by side - the UNO Q's u-blox and the one on the GIGA's own RX pin (the Road Scout board) - and the distance
  between their fixes (`xref.*`). `deckctl.py state` lists the same tile strings under `stats.pages`.
* **RADAR** (deck_input 0.18+) - the radar detector as a page of its own: band and frequency, a 12-segment signal bar, direction
  (front/rear), the alert banner, how many alerts today and the last four. deckd's `radar.py` reads whatever the bridge publishes
  under `radar.*` (band / freq / strength / direction / alert / mode / muted, in any of the usual spellings and scales) and sends only
  changes as `Y,<key>,<value>` lines; `radar_view.*` in `deckctl.py state` is the same picture. Buttons: **MUTE** (POSTs
  `{"muted": true|false}` to `radar.mute_url` when the bridge has one), **TEST ALERT** (a 12 s simulated Ka alert, no detector
  needed), **CLEAR**. `python tools/sim_radar.py` is a pretend bridge that runs through K, Ka and laser alerts every minute: point
  `stats_sources.radar.url` at it to check the page. Until a bridge is configured the page says so and the ROAD tiles show "--".
  STATS tiles show a status stripe (red / amber / green) on their left edge, big digits with a smaller unit, and the page dots at the
  top are tappable as well as swipeable.
  **The real detector** is the Road Scout radar front end on a Nano ESP32 plugged into the Pi 5 (`~/deck/sketches/roadscout_esp32`
  there). `pi/radar/radar_ingest.py` is the Pi's single reader of its JSON frames (alert / capture / drive logs under `~/radar_log`
  and `~/radar_data`) and now also the bridge: `GET :8097/status` is what deckd polls (band, frequency, a strength percentage over the
  per-band RSSI floor it learns while quiet, the alert, raw volts and counters), `GET /events` the last alerts. Alerts sound on the
  Pi's Codec Zero speaker: each band has its own beep pattern (X 660 Hz, K 880, Ka 1320, laser a long 1760, untuned 740) from
  `alert_start` to `alert_end`. The deck's **VOL -** / **VOL +** move the tone level (`POST /volume`, software gain, other audio
  untouched, kept in `~/radar_data/.volume`), **MUTE** silences it (`POST /mute`), **TEST** also plays two seconds of the Ka tone
  (`POST /test`). On the UNO Q, `~/.config/deckd/config.yaml` points `stats_sources.radar.url` at `http://deckhub:8097/status`.
* **ASK AI speaks with BIMO's personality and feeds him** (2026-10-14). The default profile `bimo` runs on BIMO's own model
  (qwen3.5:9b on the home PC's Ollama, thinking off through Ollama's native API) with his character written for the deck: warm,
  curious, playful, a little cheeky, personable, insightful and on the person's side - and a standing rule never to bring up the
  robot, his body or his origin story unless someone directly asks who or what he is. Every answered ask is appended to
  `~/deck-data/bimo_exchanges.jsonl` on the UNO Q and POSTed to his brain's `/deck/exchange` (`bimo:` in config.yaml; the
  X-BiMo-Token from `webguard.issue("deck", days)` on his Pi lives in `~/.config/deckd/config.yaml`), which puts both turns into
  his conversation memory and `~/bimo/data/deck_exchanges.jsonl` on his Pi - the dataset his model is built from. Replies are
  voiced by BIMO's Kokoro voice on the home PC (`voice.tts_url`, piper as the fallback) and played on the Pi 5's speaker
  (`voice.play_url` -> the radar bridge's `/play`); the Pi's Codec Zero mixer is the deck's one volume, moved with **VOL -** /
  **VOL +** on the VOICE and RADAR pages (deck_input 0.20) and kept across reboots. `ui.timezone` gives the AI the owner's local
  time; the board's own clock is UTC. `python tools/bimo_dataset.py --pull` gathers every exchange from the UNO Q and from his Pi
  into `data/bimo/train.jsonl` (chat-format fine-tuning data) and a `Modelfile` that bakes the persona plus the newest exchanges
  into an Ollama model (`ollama create bimo-deck -f data/bimo/Modelfile`) - the no-training way to use the data until there are a
  few hundred exchanges; a LoRA fine-tune of qwen3.5:9b then needs a CUDA machine or a cloud run, not this PC's AMD card.
* **KEYS / PAD** – type and point on the UNO Q desktop. Sticky Ctrl/Shift/Alt/Super (tap = next key, tap twice = lock), Fn layer for F-keys.
* **VOICE** – hold **DICTATE**: speech is typed into whatever has focus. Hold **ASK AI**: talk to the assistant; the reply is shown on the
  gauge, on the GIGA and spoken. A short tap latches listening until the next tap. **STOP** silences speech.
* **DECK** – 12 macro buttons; labels and actions come from `buttons:` in `config.yaml`.
* **Dashboard** – `dashboard:` in `config.yaml` is a 12x8 grid of widgets (`stat bar spark clock text chat gps attitude ai`) bound to any
  value of the live state (`deckctl.py state`). Themes under `themes:`. `deckctl.py reload` applies edits without a restart.
* `tools/deckctl.py` – ask, say, type, switch page/profile/theme, run any action, grab the screen.

## Remote flashing (OTA) – `tools/deckflash.py`

```
python tools/deckflash.py giga      # compiles the sketch, sends it over WiFi; the GIGA stores UPDATE.BIN in QSPI and its bootloader installs it
python tools/deckflash.py gauge     # ../DiaGauge-FX firmware.bin -> the gauge's own self-updater, through the GIGA tunnel (or direct USB)
python tools/deckflash.py mcu       # sketch source -> built and flashed by arduino-cli on the UNO Q
python tools/deckflash.py deckd     # updates the service itself (previous version kept in ~/deckd.bak), restarts it
python tools/deckflash.py all
```

`--host <uno-q-ip> --token <api.token>` (or env `DECK_HOST` / `DECK_TOKEN`). Progress is printed and also shown on the gauge.
Every image is CRC-checked before it is applied. Recovery if an update goes wrong: GIGA – double-tap reset and upload over USB;
gauge – BOOT0 jumper + the ROM bootloader (see the DiaGauge README); UNO Q MCU – re-run the flash; deckd – `~/deckd.bak`.
`arduino_secrets.h` is never sent anywhere; an OTA build uses the copy on the PC that compiles it.

## The Pi 5 (deckhub)

| Piece | State |
|---|---|
| Tailscale as `deckhub` | joined; reaches the home PC in 6 ms direct, and the UNO Q's worker |
| Audio - Codec Zero speaker + microphone | working, persists across reboots (`pi/setup-audio.sh`) |
| llama.cpp built from source, `llama.service` | running |
| Coding model - Qwen2.5-Coder-3B Q4_K_M | **5.3 tokens/sec** on the four CPU cores |
| `deckrouter.service` | running; small requests stay local, large ones go to the home PC |
| 7" DSI touchscreen | detected, 800x480 - the same resolution as the salvaged display |
| Screen capture | Wayland (labwc), so `grim` rather than PIL - deckd handles both |
| `/dev/uinput` | opened to the `input` group, ready for the GIGA's keyboard and trackpad |
| deckd | staged in `~/deckd` with a Pi config, not started - the display has to move across first |

The Pi 5 runs **Wayland**, not X, which is why the desktop page uses `grim`: there is no X call to hand over the screen, and PIL's grab
does not work there. `ui.desktop_display: "wayland-0"` selects that path, `":0"` the X one.

## Audio on the Pi 5 (Codec Zero)

`pi/setup-audio.sh` - speaker and microphone through a Raspberry Pi Codec Zero (DA7213). The board is detected on its own (its HAT
EEPROM loads the overlay, so it appears as a card with no `dtoverlay` line) but it does **not** come up routed: the codec boots with its
output mixers disconnected and Lineout muted, so a speaker plugged into a perfectly working board is silent. The script applies
Raspberry Pi's tested mixer preset, saves it so `alsa-restore` replays it at boot, and makes the codec the default ALSA device instead
of HDMI. Verified on hardware: Lineout on at 76%, and the onboard microphone records real signal.

## Where this is going: the Pi 5 as the hub

A Raspberry Pi 5 (8 GB, NVMe on the M.2 HAT, official 7" DSI touchscreen) becomes the central board. The plan, in the order it can be
built without breaking what already runs:

| Piece | Role | State |
|---|---|---|
| `pi/deckrouter/` | One OpenAI-compatible endpoint every device talks to. Sizes each request and sends it to the Pi's own coding model, or over Tailscale to the home PC when it is too large. | **written and tested** (routing decisions and failover verified on hardware) |
| Coding model on the Pi | llama.cpp on the Pi's CPU; a 7B Q4 coder fits 8 GB. NVMe makes loading quick. | waiting on the Pi |
| `unoq/worker/` | The UNO Q keeps the hardware bolted to it (Modulino sensors, its u-blox GPS) and serves it over HTTP on :8090, so deckd no longer has to be on that board. deckd reads it through `sensors.worker_url`. | **done, verified on hardware** (watchdog escalates to a reflash) |
| deckd moves to the Pi | The Pi gets the gauge display (its USB-A ports supply power, unlike the UNO Q), the GIGA link, the A/V satellite, the app store. `sensors.worker_url` then points at the UNO Q. | next: staged in `~/deckd` on the Pi, waits for the display to move across |
| 7" display source switch | The GIGA chooses whether the Pi's screen shows the Pi's own desktop or the UNO Q's, over VNC on the LAN rather than the 8 fps JPEG path. | after deckd moves |

Routing is decided by measurable properties - prompt size, requested output, whether an image is attached - never by guessing intent, and
any caller can force a backend with `model: "home:devstral:24b"` or `{"deck_route": "home"}`. See `pi/deckrouter/router.yaml`.

## Offline map on the home PC - `offline-map/`

A full street map of a chosen region (any Geofabrik region, up to the whole planet), with search for addresses, places,
businesses, streets, coordinates and saved waypoints. It runs in the browser from a small Python server and needs no internet once
set up. Set it up once with `setup-windows.bat texas`, then start it with `start-map.bat`. Waypoints can be imported and exported as GPX.
`serve --host 0.0.0.0` shares it with the deck and phone over the LAN or Tailscale. See `offline-map/README.md`.

## Guardian: scam protection on the home PC and the Pi 5 - `guardian-platform/`

The Security Center platform (filtering DNS, browser extension, desktop sentinel, phone app, capture
ingest, takedown clustering, accuracy harness) lives in `guardian-platform/` after its security review
(`guardian-platform/docs/SECURITY_REVIEW.md`, 2026-09-30). Two nodes run it:

| Node | Runs | AI judge | Admin panel |
|---|---|---|---|
| home PC (`laptop-r4uvue36`) | `deploy/windows/install.ps1`: logon tasks `guardian-server` + `guardian-sentinel`, DNS on the LAN + Tailscale addresses, analysis keypair | Ollama on this PC (`/admin` -> AI nodes) | http://127.0.0.1:8080/admin |
| Pi 5 (`deckhub`) | `deploy/pi/install.sh`: `guardian.service`, DNS on the Pi's addresses, API on `:8081` | deckrouter `:8100` (the Pi's model for small requests, this PC's over Tailscale for big ones) | http://deckhub:8081/admin |

They are **peers**: each pulls the other's custom lists, deep and labelled verdicts, caller overrides
and cluster indicators from `/admin` -> Peers, so a site judged on one node is known on both and every
label on either side trains both databases. See `guardian-platform/README.md`, "Running it at home".

## What this deck is for

A base station away from home: testing equipment on site, driving the BIMO project, hosting the owner's tooling, and acting as the
brains for whatever else is running. The UNO Q is the computer, the GIGA console is its keyboard/mouse/screen, the salvaged display is
the big readout, and the ESP32 satellite is its ears, voice and eye. Everything is reachable over the network and updatable remotely,
so nothing needs a laptop in the field. Long-running jobs belong in the app store (Apps, below) so they survive and can be started
from the touch screen.

## Audio/video satellite (LAFVIN ESP32-S3 1.69" LCD + CAM) - `esp32_av/deck_av`

The deck's **speaker** (MAX98357) and **camera** (OV3660), on WiFi: it joins the same networks as the GIGA, finds deckd by its beacon and
announces itself; no cable to the deck is needed (USB only for power). deckd then uses it automatically:

* text-to-speech and any `say` goes to its speaker (falls back to `voice.play_cmd` when it is offline)
* **microphone**: hold its BOOT button to talk - the recording is buffered in PSRAM, deckd fetches it, transcribes it and answers
  through the same speaker. A single tap is "describe what you see" (camera + vision model), a double tap stops speech.
  `POST /listen?ms=5000&mode=ASK|DICTATE` does the same from the dashboard ("talk 5s" / "dictate 5s" in the Camera panel).
  Audio is high-passed at ~40 Hz on the board and the gain is adjustable (`GAIN`, 4 = unity); quiet-room noise floor is about rms 150.
* camera page on the display (`page:camera`), `GET /camera.jpg`, and a Camera panel in the web dashboard
* firmware updates over WiFi: `bash tools/build_av.sh` then `python tools/deckflash.py av` (first flash over USB: `bash tools/build_av.sh COM3`)

Build note: WiFi networks and `DECK_TOKEN` are taken from `giga/deck_input/arduino_secrets.h` at build time - one secrets file for the deck.
The board's original flash (PAL firmware + its settings) is saved in `esp32_av/backup/`; restore with
`python -m esptool --port COMx write_flash 0 esp32_av/backup/lafvin_full_16MB_backup.bin`.

## The USB build: one app on the Pi 5 (2026-10-15)

Everything hangs off the Pi 5 by USB - that is how it is powered and connected - except the radar, which is wireless:

| Code name | Board | Link to the Pi | Role |
|---|---|---|---|
| **cyberdeck** | Pi 5 | - | the hub: `pi/cyberdeck/cyberdeck.py` (the one app), the window on the 7" screen, the radar bridge, Tailscale to the PC |
| **cyberbuff** | GIGA + display | USB-C serial (deck_input 0.24: USB host first, WiFi deckd as the fallback) | the front interface: the same STATS / RADAR pages as the window, voice, macro buttons; its keyboard / trackpad are a USB HID device on the Pi |
| **deck hub** | UNO Q | USB (adb forwards: worker 18090, deckd 18080) | sensors + GPS worker; its own deckd stays the secondary road (its own Tailscale) with the gauge dashboard and the app store |
| **Rad** | Nano ESP32 radar | WiFi (UDP :5005 to the bridge), BLE | the detector, mounted away from the deck |

`pi/cyberdeck/` builds the pages with the very same `stats.py` / `radar.py` deckd uses, sends them to cyberbuff as X / Y lines
over USB serial, serves them to the window on :8130 (`front.html`, chromium app mode, movable), takes the GIGA's touches, macro
buttons and voice audio over the same cable, and talks to the PC - BIMO's mind, voice and ears - over the Pi's Tailscale link.
`bash ~/deck-stage/cyberdeck/install.sh` on the Pi installs it (user units `cyberdeck` and `cyberdeck-front`).
`tools/stage-pi/flash.sh` on the Pi now has targets for every board: `deckd giga gauge | cyberdeck bridge rad analyze`.

The radar logs: `radar_analyze.py` turns every logged alert into an encounter (duration, peak over the quiet floor, pulses,
position and speed when a GPS log covered it, time of day) with a rule-of-thumb `likely` tag; `BANDS.md` is the public band
reference (FCC Part 90 / NHTSA CPL frequencies) and the sweep procedure that ties Rad's synthesiser slots to bands - until that
is done every alert is "untuned" and no frequency or direction can honestly be claimed for it. `BANDS.md` is attached to the mind.

## Offline mode, the deck on its own WiFi, the radar at the windshield, the front pages on the Pi's screen (2026-10-15)

* **DeckNet** (`pi/deck-net/`): when neither the home WiFi nor the phone hotspot is in range, the Pi 5 brings up its own access
  point and every board joins it - the GIGA (second `WIFI_NETWORKS` slot), the UNO Q (a lower-priority NetworkManager profile),
  the radar Nano (its second saved network). `tools/deck-net-psk.py` makes the passphrase once and puts it where the PC-side
  files need it; `sudo bash ~/deck-stage/deck-net/install.sh` on the Pi creates the profile and the `decknet` service that
  decides online / offline (`deck-net status|online|offline`). The Pi cannot be a client and an access point at once, so DeckNet
  means no internet: deckd falls back along its profile chain to the models on the boards.
* **Only the Pi on a network is enough.** The deck relay in `pi/radar/radar_ingest.py` answers the GIGA's probe with the Pi's
  address and pipes the deck ports to the UNO Q over Tailscale when that works, otherwise over the USB cable (`adb forward`).
* **The radar Nano on WiFi** (`pi/radar/nano/roadscout_esp32.ino`, built and flashed from the Pi): `wifi <ssid>|<pass>` and
  `wifi2 <ssid>|<pass>` (the `|` keeps names with spaces whole), `udp 255.255.255.255 5005`, `wifi on`, `save`; it reconnects by
  itself and sends every frame and event over UDP as well as serial, so it can be mounted away from the deck on any USB power.
  The bridge takes frames on UDP :5005 exactly like the serial ones.
* **The GIGA's pages on the Pi's 7" screen**: `GET :8097/front` is STATS + RADAR as a web page (`pi/radar/deck_front.html`),
  fed by `/front/state` (deckd's state fetched by the bridge with the deck token it reads over USB - the screen never holds it)
  with the RADAR buttons on `/front/action`. `pi/radar/deck-front.service` runs chromium in kiosk mode on the labwc desktop.
* **Detection logging and false alerts**: every frame of every alert already lands in `~/radar_log/alerts_<day>.csv` and the
  start / end events in `events_<day>.log`. **FALSE** on the GIGA's RADAR page or on the Pi screen (`POST /label` on the bridge)
  marks the most recent alert as a false detection, with its strongest frame, floor, duration and GPS, in
  `~/radar_data/labels.jsonl`. `python3 radar_dataset.py --csv --llm` on the Pi joins the labels with the alert frames into
  `alerts_labelled.jsonl` / `.csv` (a classifier's input) and one plain sentence per alert for the BIMO mind or a fine-tune.

## Apps: upload on the web dashboard, launch from the deck

`http://<uno-q>:8080/` has an **Apps** panel: name + target + file. Apps are kept in `~/deck-apps/` on the UNO Q and appear on the
GIGA's **APPS** page (tap once to arm, again to launch) and in the dashboard.

| Target | Upload | Launch does |
|---|---|---|
| UNO Q (Linux) | `.py`, `.sh` or an executable | runs it on the UNO Q, output in the dashboard log, stop button (`examples/hello_deck.py`) |
| ESP32 | `.bin` (app image -> 0x10000; name containing merged/factory/full -> 0x0; or give the offset) | `esptool write_flash` from the UNO Q |
| GIGA / Display / UNO Q MCU | `.bin` / `.bin` / sketch `.tar.gz` | same path as `deckflash.py`; a "Stock ... firmware" entry is saved on every OTA so the way back is one tap |

ESP32 port: `apps.esp32_port` in `config.yaml` (`auto` = a USB-serial adapter on the UNO Q; a network port such as `rfc2217://host:port` also works).
esptool is plain Python and lives in the UNO Q's venv. ESP32 boards on the **GIGA's** hub are not reachable yet: the GIGA's USB-host stack has no
CP210x/CH34x drivers (only native-USB ESP32-S3/C3 would enumerate as CDC), so that route needs either a native-USB board plus a tunnel, or UART wiring.

## Testing without hardware

```
DECKD_CONFIG=tools/sim.yaml python unoq/deckd/main.py      # deckd on the PC, API on :18080
python tools/sim_giga.py simtest                           # pretend GIGA: frames, GIGA OTA, gauge OTA through the tunnel
```

## The UNO Q's own desktop on the salvaged display

The UNO Q already runs a full XFCE desktop on X display `:0` (lightdm, xfwm4, chromium, a real GPU). The **desktop** page mirrors it onto
the 800x480 display, and the GIGA's keyboard and trackpad already drive that same session through `/dev/uinput` - so the deck is a real
computer, not just a dashboard. It needs a graphical login to exist; enable auto-login once (the only step that needs the owner's password):

```
sudo sed -i 's/^#*autologin-user=.*/autologin-user=arduino/; s/^#*autologin-session=.*/autologin-session=xfce/' /etc/lightdm/lightdm.conf
sudo systemctl restart lightdm
```

If the mirror ever shows "the desktop session is not on the active console", something (a lock screen, a second login) has taken the
console: X refuses to hand over the screen of a background console. Neither `chvt` nor killing the greeter fixes it - lightdm respawns
the greeter immediately - so restart the display manager and autologin brings back a single clean session:

```
sudo systemctl restart lightdm
```

Until autologin is enabled the page prints the setup lines on the display itself. Frame rate is whatever the display link gives (1-4 fps) - fine for
running a tool or reading output, not for video.

## The gauge's vehicle port is gone

The salvaged display connects to the deck through its **USB-C** side port (the STM32F769's only USB: OTG_HS on PB14/PB15). The original
**USB-B** socket that supplied power and OBD-II/CAN is **not present on this board**, so there is no vehicle connector to reuse - the
recovered pinout confirms nothing else on the chip was ever wired to USB, and that shell carried the car's power and CAN lines instead.

CAN itself is still in the silicon and in our firmware (**CAN1 on PA11/PA12**, listen-only 500 kbps by default, `C<kbps>` / `Cs` / `Cx`).
Reviving it would mean checking whether the CAN transceiver is still populated where the connector used to be and soldering to it. For
field work a USB-CAN adapter on the UNO Q is the easier and more capable route: it lands in Linux, where the tools and the AI already are.

## Frame rate, and the two things that limited it

Measured on hardware, 800x480 frames:

| Path | Frame rate | Per frame |
|---|---|---|
| Through the GIGA relay (WiFi -> USB host) | 0.2 - 2 fps | 145 - 536 ms |
| **Direct USB to the UNO Q** | **8.0 fps** | **29 ms** |

Two separate causes, both found by measuring rather than guessing:

1. **The GIGA relay.** Its USB host writes one 64-byte packet per transfer. Moving the display's USB-C onto the UNO Q's powered hub
   removed it from the video path entirely. deckd already prefers a directly attached display, so this needed no configuration.
2. **Backlight brownout.** The panel drew enough at high brightness to drop itself off the USB bus (`usb 1-1: USB disconnect`, repeatedly).
   `gauge.backlight_level: 3` stopped that *and* halved the per-frame time from 61 ms to 29 ms.

**8 fps is a hard ceiling, not a config choice.** At 10 fps the display stops acknowledging frames and wedges; at 15 fps it is measurably
*slower* (6.1 fps) because its JPEG decoder saturates. Above the ceiling it needs a power cycle, since it has no reset line - so deckd
now backs off after four failed frames and puts "power-cycle it" on the dashboard instead of hammering a display that cannot recover.

Input latency: the GIGA batches a whole pass of input into one TCP segment and merges pointer movement (firmware 0.14). This mbed release
exposes no TCP_NODELAY, so each separate small write waited a round trip for Nagle - and the round trip here is 24-180 ms. WiFi power save
was also on for the UNO Q; disabling it (`nmcli con modify "<ssid>" 802-11-wireless.powersave 2`) dropped the floor from 24 ms to 3.7 ms.

## Status (2026-09-21, GIGA 0.14, AV satellite 0.8, MCU 0.3)

Working on hardware: display over direct USB at **8.0 fps / 26-30 ms per frame**, the UNO Q's own XFCE desktop mirrored onto it,
keyboard and trackpad from the GIGA injected through `/dev/uinput`, Modulino Thermo + Movement incl. gyro (US units), the home PC's
models over Tailscale with local fallback, text-to-speech (piper) and speech-to-text (faster-whisper) both in memory, the app store,
the web dashboard, and over-the-air updates of every board.
Not yet confirmed: speech recognition against a real voice through the satellite microphone (the electrical side is verified).
Open: GPS sends nothing - the module is powered but its TX wire is not on a GIGA UART pin, so move it onto pin 0. The GIGA and the
AV satellite were both offline at the end of the session and look like power rather than faults.
Lessons built into the code: never leave a bulk IN transfer pending on the GIGA's USB host; network buffers on the GIGA must be in
internal RAM; Arduino_Portenta_OTA needs `HAL_PWR_EnableBkUpAccess()` + the RTC clock before `update()`; the MCU sketch offers its Bridge
methods until the router accepts them and never again; the ESP32 must stop I2S when idle and flush its DMA buffers when starting; prime
the microphone's DC filter and drop a warm-up window; no deckd module may be called `av.py` (it shadows PyAV); the display has no reset
line, so deckd backs off and asks for a power cycle rather than hammering it.
