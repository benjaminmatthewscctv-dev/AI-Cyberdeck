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
