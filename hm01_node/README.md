# HM01 GPS node

A salvaged drone GPS board (AEE HM01-GPS V1.3: u-blox MAX-6Q GPS + MEAS MS5607 barometer) on an Arduino UNO R4 WiFi.
It joins WiFi, finds deckd by itself, streams position to the deck, and has its own password-protected web page.

| Part | Where |
|---|---|
| Node firmware | `hm01_node/` (`gps.h` GPS setup and NMEA, `web_page.h` management page) |
| deckd receiver | `../unoq/deckd/gpsnode.py`, config block `gpsnode:` in `config.yaml` |
| Bench tests and pin-out work | `bench/TESTING.md`, `bench/pinmap.json`, `bench/firmware/*`, `docs/images/` |

## Wiring

Connector P1 wires are counted 1 to 10 from the left, with the component side up and the connector at the top.

| Wire | Function | UNO R4 WiFi |
|---|---|---|
| 10 | Power in (the board regulates to 3.3 V itself) | 5V |
| 9 | Ground | GND |
| 7 | GPS TX (3.3 V) | D0, direct |
| 8 | GPS RX (3.3 V) | D1 **through a divider**: D1 to 2.2k to wire 8, then 3.3k from wire 8 to GND (gives about 3.0 V) |
| 1-4 | Barometer SPI (3.3 V) | not used yet; needs a level shifter (`bench/TESTING.md` steps 4-6) |
| 5, 6 | Unfitted compass pads | leave open |

Never connect a UNO pin to wires 1-4 or 8 directly. The UNO drives 5 V, and the board's chips are 3.3 V.

## Setup

1. Copy `hm01_node/arduino_secrets.example.h` to `hm01_node/arduino_secrets.h` (gitignored) and fill in:
   - `WIFI_NETWORKS`: TechUP Huntsville's password, plus any other networks to try, in order.
   - `DECK_TOKEN`: the same value as `net.token` in the UNO Q's `~/.config/deckd/config.yaml` (the GIGA uses it too).
   - `ADMIN_PASSWORD`: the password for the node's web page. The user name is `admin`.
2. Flash it: `arduino-cli compile -u -p COMx --fqbn arduino:renesas_uno:unor4wifi hm01_node/hm01_node`
3. The USB serial log (115200 baud) prints `manage at http://<ip>/` once WiFi is up.
4. Update deckd so it has `gpsnode.py`: `python tools/deckflash.py deckd`.

## How it reaches the deck

The deck's GPS is chosen by `cyberdeck.py` on the Pi 5 (deckhub); deckd on the UNO Q is not running. The node therefore talks to the Pi.

- **Finding the deck:** while it has no target the node broadcasts `DECKGPS?` to its subnet on UDP 47804 every 3 s (every 30 s once found). cyberdeck on the Pi answers `DECKGPS!,cyberdeck`, and the node sends to whoever answered. It also still accepts deckd's `DECKD,...` broadcast on UDP 47800, but a cyberdeck answer wins. On another network, set a fixed address on the node's web page.
- **Data:** one UDP datagram per send interval (200 ms by default) to port 47804:
  `DECKGPS,<token>,{"id":"hm01","fw":"0.2","fix":1,"lat":..,"lon":..,"alt":..,"sats":..,"inview":..,"hdop":..,"knots":..,"course":..,"utc":"hhmmss.ss","date":"ddmmyy","hz":5.0,"rssi":-61,"up":1234}`
  The token is the deck token (`~/.config/deckd/api.token` on the Pi, the GIGA's `DECK_TOKEN`).
- **On the Pi:** `pi/apply_hm01.py` adds the receiver to the live `~/cyberdeck` (see its header; `pi/test_hm01.py` checks it).
  - The node lands in `gps_hm01` and `links.hm01`, and is logged to `~/gps_log/hm01_YYYYMMDD.csv` and `coordinates_*.csv`.
  - It is a **supporting** receiver: it places the deck only when the GIGA, Pi HAT and tracker all have no fix (before the phone).
  - **SETTINGS / NAV > GPS Receiver** on the dashboard: **HM01 PRIMARY** makes it place the deck whenever it has a usable fix (3 or more satellites, HDOP 6.5 or less), and the normal chain takes over when it doesn't. **AUTO** goes back. The choice is kept in `~/.config/cyberdeck/gps_prefer.json` (`POST /gps/prefer {source}`).
  - `GET /gps` lists it under `receivers.hm01`, with `hm01_offset_m`: how many metres it is from each other receiver that has a fix, for accuracy tests.
- **deckd (`unoq/deckd/gpsnode.py`):** the same packets work with deckd too, if it is ever run again on a network the node shares.
- **Security:** the token travels in clear text and the position is not encrypted. On a shared network such as TechUP's, anyone on that WiFi can read the position, and anyone who learns the token can inject positions.

## Management page

Open `http://<node ip>/` and log in as `admin` with `ADMIN_PASSWORD`. Every page and endpoint needs the login. The page shows:
- Live GPS: fix, position, satellites, altitude, HDOP, speed, UTC, measured rate, checksum counts.
- WiFi: network, address and signal; uptime.
- deckd: the current target, how it was found, when the broadcast was last heard, packets sent.
- Settings, saved to EEPROM: deckd address (blank means automatic), port, send interval.
- GPS controls: 1 Hz or 5 Hz, re-run GPS setup, the last setup log.
- A reboot button.

| Endpoint | |
|---|---|
| `GET /status.json` | everything the page shows |
| `POST /settings` | form fields `host`, `port`, `send_ms` |
| `POST /gps/rate?hz=1` or `5` | change the GPS rate and save it |
| `POST /gps/setup` | re-run the GPS setup (takes about 5-12 s) |
| `POST /reboot` | restart the node |

## GPS behaviour

At every boot the node finds the GPS (at 38400, or at 9600 after a power cycle) and turns off GLL, GSA and VTG. It sends RMC and GGA on every fix and GSV once a second, sets 5 Hz (or the saved rate), and moves the UART to 38400. The board keeps no settings through power-off, which is why this runs every time. The bench lessons behind the UBX code are at the top of `hm01_node/gps.h` and in `bench/TESTING.md` step 3c.
