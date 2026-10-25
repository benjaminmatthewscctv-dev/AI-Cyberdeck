# DeckLink — the cyberdeck's LoRa link (Seeed Wio Tracker L1 ×2)

Two Wio Tracker L1s, one firmware:

| node | where | build | talks to |
|---|---|---|---|
| **DECK** | inside the cyberdeck, USB-C to the Pi 5 | `pio run -e deck` → `release/decklink-deck.uf2` | the Pi (JSON lines over USB serial) |
| **MOBILE** | in a pocket, on its battery | `pio run -e mobile` → `release/decklink-mobile.uf2` | you (OLED + joystick), or a PC over USB |

The link: SX1262 at **915.000 MHz, SF9, BW 125 kHz, CR 4/5, 22 dBm**, private sync word 0x12 (Meshtastic and LoRaWAN traffic is ignored).
Every frame is AES-128 encrypted and tagged with the key in `include/secrets.h`. That file is made with a random key the first time you build, and git ignores it.
Messages and commands are acknowledged and retried up to 3 times. Each node sends its GPS position (or a heartbeat when it has no fix) every 30 s (mobile) or 60 s (deck).

> **The two nodes must share `include/secrets.h`.** Build both from this folder. If you build on another machine, copy the file over first.
> `decklink.py info` shows `net` and `key_id`. Both must match on the two nodes; the mobile node flashed on 2026-10-24 shows **net 76A5, key_id 5F47**.

---

## The cyberdeck's Tracker L1: setup

### 1. Flash it (from this PC)

Unplug the mobile L1 and plug the deck L1 into the PC with a USB-C **data** cable. Then, from `tracker_l1/`:

```bash
pio device list
```

```bash
pio run -e deck -t upload --upload-port COMxx
```

Use the COM port that `pio device list` shows for `2886:1668`. This works even when the L1 still runs the Meshtastic firmware it ships with: PlatformIO resets it into the bootloader and loads the firmware over serial DFU.

If you'd rather not use PlatformIO, there are two other ways:
- **Drag and drop.** Double-tap the L1's reset button and a drive called `TRACKER L1` appears. Copy `release/decklink-deck.uf2` onto it, and the node restarts on DeckLink.
- **The helper script** (only once the L1 already runs DeckLink): `python decklink.py flash release/decklink-deck.uf2`.

### 2. Check it on the PC

```bash
python decklink.py info
```

You should see `"role": "deck"`, `"name": "DECK"`, `"net": "76A5"`, `"key_id": "5F47"`, `"radio": true`, `"oled": "sh1106"`.
Turn the mobile L1 on (on battery, away from the PC) and run:

```bash
python decklink.py ping
```

A `pong` line with the round-trip time and the signal level in both directions means the link works. The mobile's LINK page also shows `DECK … ago`.

### 3. Mount it in the deck

- **Screw the LoRa antenna on before it is ever powered.** The SX1262 transmits a beacon within seconds of power-up, and transmitting without an antenna can damage the PA.
- Put the LoRa antenna outside the metal of the case, or at least at its edge, vertical if you can. Do the same with the GPS antenna, sky side up. The deck node beacons its own GPS fix, so the mobile can show distance and direction to the deck.
- No battery is needed in the deck node. It runs from the Pi's USB, and the screen says `USB`.

### 4. Connect it to the Pi 5

Plug it into one of the Pi's USB ports. It enumerates as a CDC serial device:

```
/dev/serial/by-id/usb-Seeed_Studio_DeckLink_L1_<chip-serial>-if00   ->  /dev/ttyACM*
```

The cyberdeck user (`techup-dev0`) needs to be in the `dialout` group. It already is if the GIGA (cyberbuff) works.
If `ModemManager` is installed on the Pi, it probes new ttyACM devices and can garble the first lines. Either `sudo systemctl disable --now ModemManager`, or add a udev rule with `ENV{ID_MM_DEVICE_IGNORE}="1"` for `2886:1668`.

### 5. Talk to it from the Pi

Copy the helper to the deck and try it:

```bash
scp tracker_l1/decklink.py tracker_l1/release/decklink-deck.uf2 techup-dev0@<deck-pi>:~/cyberdeck/
```

```bash
python3 ~/cyberdeck/decklink.py monitor
```

`monitor` prints every event as it arrives: positions from the mobile, messages, ACKs. Other commands work the same as on the PC: `msg "text"`, `ping`, `find`, `peers`, `where`, `info`, `set <key> <value>`.
pyserial is already on the Pi for cyberdeck.py. If not: `sudo apt install python3-serial`.

To update the deck node's firmware later, run this on the Pi with a new `decklink-deck.uf2` beside the script:

```bash
python3 ~/cyberdeck/decklink.py flash ~/cyberdeck/decklink-deck.uf2
```

The script asks the node for its `TRACKER L1` drive and mounts it with `udisksctl` when the Pi has no desktop automount. If no drive shows up, double-tap reset, mount `/dev/disk/by-label/TRACKER\x20L1`, and copy the file by hand.

### 6. The serial protocol (for cyberdeck.py)

Open the port at 115200 (any baud works, it's USB CDC). Set DTR and write one command per line. Every reply and event is one JSON object per line.

| host → node | does |
|---|---|
| `MSG <text>` | sends a message to the mobile (≤200 chars, acknowledged). Replies `{"ev":"ok","seq":n}`, then later `{"ev":"ack","seq":n,...}` or `{"ev":"fail","seq":n}` |
| `CMD <text>` | sends a command the same way. The other node acts on `FIND`, `FIND STOP` and `BEACON`; any other text reaches its host as a `cmd` event |
| `DATA <hex>` | sends raw bytes (≤237, acknowledged) |
| `PING` | asks for a `pong` with RSSI/SNR both ways and `rtt_ms` |
| `FIND` / `FIND STOP` | makes the mobile beep and flash for a minute, or stops it |
| `BEACON` | sends this node's position now |
| `WHERE` | reports this node's own GPS: `{"ev":"where",...}` |
| `PEERS` / `INBOX` | lists the nodes heard and the message list |
| `SHOW <text>` | puts a line on this node's own OLED (LINK page). `SHOW` alone clears it |
| `INFO` | settings and state |
| `SET <key> <value>`, `SAVE`, `DEFAULTS` | change settings: `name role net key freq bw sf cr power beacon screen buzzer oled canned1`…`canned6`. `SAVE` keeps them across power-off |
| `REBOOT`, `DFU` | restart, or restart into the UF2 drive |

| event | when |
|---|---|
| `{"ev":"pos","src":"A373","name":"MOBILE","role":"mobile","fix":true,"lat":..,"lon":..,"alt":..,"kmh":..,"course":..,"sats":..,"batt_mv":..,"usb":false,"rssi":-92,"snr":7.5}` | each beacon from the other node (`fix:false` = heartbeat only) |
| `{"ev":"msg","src":..,"name":..,"seq":..,"rssi":..,"snr":..,"text":"On my way"}` | a message arrived (the canned buttons on the mobile send these) |
| `{"ev":"cmd",...,"text":...}` / `{"ev":"data",...,"hex":...}` | a command or raw data arrived |
| `ack` / `fail` / `pong` / `ping` | delivery reports and link checks |
| `boot` / `info` | at power-up, and on `INFO` |
| `bad` / `err` | a frame failed its tag (another key on the same net?), or a radio problem |

In cyberdeck.py terms: a reader thread that `json.loads` each line, puts `pos` into the state tree (the mobile's place on the MAP tab, distance from the deck), and shows `msg` events in the window and on cyberbuff. A writer sends `MSG`/`FIND` from a page button or from BIMO.

---

## The mobile node: using it

The joystick's **left/right** moves between pages, **up/down** scrolls, **press** acts. The side button pings the deck. **Hold** either one (1.5 s) to send your position now. Any key stops a FIND.

| page | shows / does |
|---|---|
| LINK | the deck: heard how long ago, signal both ways, your GPS and battery. Press pings |
| INBOX | messages one per screen. `>DECK … ok` means delivered, `no ack` means the deck never confirmed |
| SEND | the 6 canned messages. Press sends the highlighted one. Change them with `SET canned1 …` + `SAVE` |
| PEER | the deck's distance and direction from you, its speed, altitude and coordinates |
| RADIO | frequency, SF/BW/power, ids, tx/rx/bad counters |

The screen sleeps after 120 s idle (`SET screen 0` keeps it on). An incoming message wakes it on the INBOX page with two chirps, and the LED blinks until you read it.

## Radio settings

Both nodes must use the same `freq`, `bw`, `sf` and `cr`. Change them on both with `SET` + `SAVE`.
For more range: `sf 10`–`12` (slower, roughly 2× airtime per step). For faster updates at short range: `sf 7`.
The default is US 915 MHz. `SET freq` accepts 862–930 MHz; use your region's band.

## Files

| file | what |
|---|---|
| `src/main.cpp` | setup/loop and the USB command interface |
| `src/link.h` | the radio, frame format, ACK/retry, peers, beacons |
| `src/crypto.h` | AES-128 on the nRF52840's ECB block (CTR + CBC-MAC tag) |
| `src/ui.h` | OLED pages and joystick |
| `src/app.h` | message list, GPS/battery, buzzer/LED |
| `src/config.h` | settings in internal flash (`/decklink.cfg`) |
| `variants/wio_tracker_l1/`, `boards/`, `ld/` | the L1's pin map and board for the Adafruit nRF52 core; the app links at 0x27000 above S140 7.3.0 |
| `decklink.py` | the host helper for the PC and the Pi |

To go back to Meshtastic on either node, use flasher.meshtastic.org (Seeed Wio Tracker L1), or drop its UF2 on the `TRACKER L1` drive.
