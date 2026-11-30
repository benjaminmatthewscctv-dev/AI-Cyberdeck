# T-Dongle WiFi adapter

A LilyGO T-Dongle-S3 (ESP32-S3) plugged into the Pi 5 (deckhub) as a USB WiFi adapter.
It joins a WiFi network and passes every frame to the Pi over USB (CDC-NCM), so the Pi sees one more Ethernet adapter and gets its address from that network's DHCP.
The firmware is Espressif's ESP-IDF example `examples/network/sta2eth`, with the changes listed at the top of `main/main.c` and `main/wifi_config.c`.

## States

| LED | Mode | The Pi sees |
|---|---|---|
| Blue | Setup: no WiFi settings yet, or the button was held 2 s | adapter `02:02:11:22:33:01`, address 192.168.4.2, dongle at 192.168.4.1 |
| Amber | Adapter, joining WiFi (retries for as long as it takes) | adapter `50:78:7d:2c:56:d0`, no address yet |
| Green | Adapter, forwarding | the same adapter with an address from the WiFi network |

The LED pins (GPIO39/40) are from LilyGO's pin list and have not been checked by eye.

## On the Pi

- **NetworkManager profiles** (made once with `nmcli`, matched by MAC address):
  - `tdongle-setup`: address only, never the default route, no DNS.
  - `tdongle-wifi`: DHCP with route metric 700, so the Pi's own WiFi (metric 600) stays the default route while both are up, and the dongle takes over when wlan0 has no uplink.
- **`~/tdongle-wifi/join.sh ["connection name"]`**: sends a WiFi network the Pi already knows to the dongle in setup mode. The dongle tests it and answers `OK` or `FAIL reason <n>` (15 or 204 = wrong password, 201 = network not found).
- **`~/tdongle-wifi/flash.sh`**: flashes `firmware.factory.bin`. The dongle must be in download mode: hold its button while plugging it in.
- **Backup of what was on the dongle before** (an Arduino build from July 2026): `~/tdongle-backup/tdongle-s3-original-20261130.bin`. Restore with `esptool --chip esp32s3 --port /dev/ttyACM2 write-flash 0x0 <file>` in download mode.

## Build

`pio run` in this folder (PlatformIO, pioarduino platform, ESP-IDF 5.5.5). The image to flash is `.pio/build/tdongle/firmware.factory.bin`.
There is no serial console: USB is the network device, and UART0 is the board's Qwiic connector.
