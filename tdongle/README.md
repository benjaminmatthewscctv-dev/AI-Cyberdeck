# deckscan - WiFi + BLE survey scanner (LilyGo T-Dongle S3)

A neutral device-and-network survey tool on the cyberdeck's T-Dongle S3 (ESP32-S3, WiFi + BT5 LE, 16 MB, MAC 50:78:7D:2C:56:D0).
It lists what is on the air with signal strength and nothing more, stays idle until the host commands it, and reports one JSON
object per line over USB. It does not classify devices or target anyone.

- **WiFi:** `wifi` -> each access point: ssid, hidden flag, bssid, channel, rssi, encryption.
- **BLE:** `ble on`/`ble off` -> each device: address, name, rssi, advertised manufacturer id and service uuid (as the device broadcasts them).
- **Both:** `both on`/`both off` -> WiFi sweep every 5 s + BLE together. `stop`, `status`, `help`.

On the Pi: `python3 ~/tdongle.py wifi | ble [secs] | both [secs] | monitor | cmd "status"`.
Build (this PC, Arduino CLI, esp32 core 3.3.x): `arduino-cli compile --fqbn esp32:esp32:esp32s3:USBMode=hwcdc,CDCOnBoot=cdc,FlashSize=16M,PartitionScheme=app3M_fat9M_16MB tdongle/deckscan`.
Flash (from the Pi): `~/esp/venv/bin/esptool.py --chip esp32s3 --port /dev/ttyACM0 write_flash 0x0 deckscan.ino.merged.bin`.

Not built: any identification or tracking of public-safety equipment or people, or correlation of hidden networks to device identities. The scanner is a plain survey only.
