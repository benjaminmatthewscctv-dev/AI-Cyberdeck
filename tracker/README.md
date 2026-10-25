# deck-tracker: custom firmware for the Seeed Wio Tracker L1

The Wio Tracker L1 (nRF52840, SX1262 LoRa, Quectel L76K GNSS, OLED, button / joystick, buzzer, battery) on the cyberdeck's USB,
driven by the Pi: text commands in, one JSON object per line out.

| File | What |
|---|---|
| `firmware/` | PlatformIO project (`pio run`). Board, variant, S140 7.3.0 linker script and SoftDevice headers from Meshtastic (GPL-3.0) so pins and memory layout match the factory bootloader. Libraries: RadioLib, TinyGPSPlus, U8g2 |
| `deck-tracker-dfu.zip` / `deck-tracker.uf2` | built images (app at 0x27000) |
| `flash-tracker.sh` | on the Pi: 1200-baud touch + `adafruit-nrfutil dfu serial` |
| `tracker.py` | on the Pi: send commands, print replies (`tracker.py status`, `tracker.py "lora rx on"`) |

Output types: `hello`, `gps` (fix, lat/lon, alt, mph, course, sats, hdop, utc, every `gps period` ms), `nmea` (with `gps raw on`),
`lora` (received packet: hex, text, rssi, snr, freq error), `tx`, `btn` (user button, joystick), `sys` (battery V/%, USB power,
chip temperature, counters; every 10 s), `i2c` (bus scans), `ok` / `err`. Commands: send `help`.

LoRa starts configured but idle (US 915.0 MHz, 125 kHz, SF9) and only transmits when told; `lora cfg` refuses frequencies outside
902-928 MHz. `lora preset meshtastic` listens on US LongFast (906.875 MHz, 250 kHz, SF11, sync 0x2B); those packets are encrypted.

Back to Meshtastic: double-tap reset, copy Meshtastic's `firmware-seeed_wio_tracker_L1-*.uf2` onto the TRACKER drive. The
bootloader is never overwritten by this firmware or `flash-tracker.sh`.

## 2026-10-25: the deck's L1 now runs DeckLink

The cyberdeck's L1 (node 6B06, role deck) and the mobile L1 (A373) run **DeckLink 1.0.1** (`decklink/tracker_l1`, built from
the project's own source): a private, encrypted, acknowledged LoRa link, network 76A5, key id 5F47. On the Pi:
`python3 ~/cyberdeck/decklink.py peers | ping | msg "text" | monitor`. The key file `include/secrets.h` and the release
images (which carry the key) are kept off git, in `E:\salavage\decklink-src` and `E:\salavage\decklink-private`.
1.0.1 fixes 1.0's AES routine: without memory barriers around the ECB block the two nodes produced different CTR keystreams,
so every payload decrypted to garbage while the tags still passed. `AESTEST` checks a node against FIPS-197.
deck-tracker (`firmware/`) stays here for a single-node, full-sensor build.
