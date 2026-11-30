# HM01-GPS on the Uno R4 WiFi: test walkthrough

Board: AEE HM01-GPS V1.3. GPS = u-blox MAX-6Q. Barometer = MEAS MS5607 (lid reads `...02BA03`; an MS5611 would read `01BA03`).
Uno R4 WiFi: `Serial` = USB, `Serial1` = D0 (RX) / D1 (TX), 5 V logic. Qwiic connector = `Wire1`, 3.3 V logic.

## Pin map (connector P1, wires 1-10 left to right, component side up, connector at top)

| Wire | Function | Uno R4 WiFi |
| --- | --- | --- |
| 1-4 | Barometer top-row pads (pins 5-8: CSB, SDO, SDI, SCLK; order set by step 5) | D10/D12/D11/D13 **through level shifter only** |
| 5 | R15 pads, unfitted compass | leave open |
| 6 | R14 pads, unfitted compass | leave open |
| 7 | GPS TX (MAX-6 pad 2, via 330 ohm R2) | D0 |
| 8 | GPS RX (MAX-6 pad 3, via 330 ohm R3) | D1 **only through the 2.2k/3.3k divider** (step 3b), else leave open |
| 9 | Ground | GND |
| 10 | Power in (5 V; on-board regulator makes 3.3 V) | 5V |

## Bench status, 2026-11-29

- Steps 1-3 passed: 5 V power in (3.3 V at pad 8), D0 direct, 9600 baud. 65 sentences, 0 checksum failures. No fix indoors yet.
- Step 3b passed: D1 divider works, GPS answers UBX-MON-VER (software 7.03 (45969), hardware 00040007).
- Step 3c passed: `gps_5hz` gets ACKs for every command; 5 Hz, RMC+GGA each fix, GSV 1 Hz, 0 bad checksums at 38400. Verified from a fresh power-up too (GPS at 9600 -> configured -> 38400, 11 valid sentences/s).

## Step 1 - power (done)

Wire 10 to **5V**, wire 9 to GND. MAX-6 pad 8 to the metal can must be 2.7-3.6 V. **Measured 3.3 V on 2026-11-29 with 5 V in.**
So the board's own regulator makes 3.3 V from a 5 V input. Power goes on 5V; the signal wires are still 3.3 V logic.

## Step 2 - raw NMEA: `firmware/gps_passthrough` (done)

Expect `$GPRMC`, `$GPVTG`, `$GPGGA`, `$GPGSA`, `$GPGSV`, `$GPGLL` once per second.
- `[no bytes ...]` notes: no signal on D0. Check wire 7, ground, power.
- Garbage characters: wrong baud rate. Run step 2b.

## Step 2b - baud scan: `firmware/gps_baud_scan` (only if step 2 shows garbage)

Listens at 4800-115200 for 3 s each and counts checksum-valid sentences.

## Step 3 - position: `firmware/gps_fix`

Prints one line per second: `UTC date time  FIX q1  lat, lon  alt  sats used/in view  hdop  speed`.
- `NO FIX`, sats in view 0-1: normal indoors. Put the board at a window or outdoors, with the white patch antenna (on the other side) facing the sky.
- The first fix after long storage is a cold start: allow 1-5 minutes.
- `bad` count rising: the signal level into D0 is marginal. Put wire 7 through a level-shifter channel.

## Step 3b - D1 to GPS RX with a resistor divider: `firmware/gps_tx_test`

A divider is fine here: D1 to GPS RX runs one way only, at 9600 baud, into a high-impedance CMOS input.
```
D1 ──[2.2k]──┬── wire 8 (GPS RX; the board adds 330 ohm R3 in series to pad 3)
             │
           [3.3k]
             │
GND ─────────┘
```
- Gives 3.0 V at 5.0 V in (3.15 V at 5.25 V). MAX-6 input-high needs ≥ 2.3 V; absolute max is 3.6 V.
- Alternative with three equal resistors (1k-10k): one on top, two in series on the bottom, for 3.33 V.
- Do **not** reverse the two (5 V × 3.3/5.5 = 3.0 V is right; swapped gives 2.0 V, too low to register).

Procedure:
1. Flash `gps_tx_test` with wire 8 still unplugged. It prints "No reply" (the expected baseline).
2. Meter the divider junction to GND: about 3.0 V. If it reads over 3.6 V, stop and recheck the resistors.
3. Connect the junction to wire 8. Within 5 s it should print `GPS answered. Software: 7.03 (...)  Hardware: 00040007`.
   That is a read-only request; nothing in the GPS changes.
4. Only feed wire 8 while the GPS board is powered. With the board off, D1 would push current into the unpowered chip through its input protection.

## Step 3c - 5 Hz, trimmed, 38400 baud: `firmware/gps_5hz`

Needs both directions (step 3b). At every boot it finds the GPS (38400, else 9600), then:
turns GLL/GSA/VTG off, sends RMC+GGA every fix and GSV once a second, sets 200 ms (5 Hz),
switches the UART to 38400 (5 Hz no longer fits in 9600 with a fix), and asks the GPS to save.

- Expect `OK` on every line and `rate 5 Hz` in the summary.
- The MAX-6Q has no flash, and this board does **not** keep settings through power-off (tested: after a USB power cycle the GPS was back at 9600). The sketch reapplies everything at boot, so that does not matter.
- **While the GPS is at 38400, the 9600 sketches (`gps_passthrough`, `gps_fix`, `gps_tx_test`) see nothing.** Unplug USB for 5 s to reset the GPS to 9600, or set their `GPS_BAUD` to 38400.

Lessons from the bench (2026-11-29):
- A u-blox applies a baud change only after its output queue drains, so check for the new baud after a pause of about a second, not immediately.
- On the UNO R4 core, UBX frames sent as `write(uint8_t*, 6)` followed by single-byte writes did not reach the GPS. The same bytes sent in one `write(const uint8_t*, n)` call did. `sendUbx()` builds the full frame and sends it that way.
- A GPS that "stops listening" at 9600 may simply have switched to another baud. Run a send-at-each-baud probe before assuming damage.

## Step 4 - parts for the barometer

The barometer lines are 3.3 V, and the Uno's SPI pins drive 5 V. You need a BSS138 4-channel bidirectional level shifter.
Connect HV to Uno 5V, LV to Uno 3.3V, and both GNDs to GND. Never connect D10-D13 to wires 1-4 directly.

## Step 5 - find barometer pin 1 (board unpowered, meter on continuity)

Pins run counterclockwise: bottom row 1 VDD, 2 PS, 3 GND, 4 CSB; top row 5 CSB, 6 SDO, 7 SDI, 8 SCLK. Pin 8 is across from pin 1.

1. Beep each **bottom-row middle pad** to the GPS metal can.
   - Exactly one beeps: that pad is pin 3 (GND). The corner next to it is pin 4, and the far corner is pin 1. PS is not grounded, so the chip is likely in I2C mode (confirm that pin 2 beeps to pin 1).
   - Both middle pads beep: pins 2 and 3 are both grounded, so the chip is in **SPI mode** (expected, since four lines go to the connector). Find pin 1 with power on instead: the bottom corner pad that sits at a steady ~3.3 V is pin 1.
2. Read the wire order:
   - Pin 1 **bottom-left**: wire1 = SCLK, wire2 = SDI, wire3 = SDO, wire4 = CSB
   - Pin 1 **bottom-right**: wire1 = CSB, wire2 = SDO, wire3 = SDI, wire4 = SCLK
   - (The small circle printed at the lower-left of the lid may mark pin 1. Trust the meter over it.)

## Step 6 - barometer: `firmware/baro_ms56xx`

SPI, through the shifter: CSB to D10, SCLK to D13, SDI to D11 (COPI), SDO to D12 (CIPO). Clock is 500 kHz.
For I2C mode only: set `USE_I2C 1` and connect SDA/SCL to the Qwiic port (3.3 V, so no shifter needed).

The sketch reads the factory calibration PROM, checks its CRC, then prints both chip interpretations every 2 s:
```
  as MS5607: 21.43 C  1012.87 mbar  ~3.5 m   <- plausible
  as MS5611: 21.43 C  506.41 mbar ...
```
The line marked plausible tells you which chip you have. The wrong formula is off by about 2x. The maths was checked against both datasheets' worked examples.

| Symptom | Meaning |
| --- | --- |
| PROM all 0 | SDO line stuck low, or no chip answering |
| PROM all 65535 | SDO floating: CS not reaching the chip, wires 1-4 reversed, or shifter LV not powered |
| CRC mismatch, values vary | Bad contact or clock too fast. Check the shifter wiring |
| D1/D2 = 0 | Conversion not finishing. Check that CS returns high between commands |

## Later

- Combine `gps_fix` and `baro_ms56xx` into one node sketch. Use a baro-plus-GPS altitude check and a fixed-rate report.
