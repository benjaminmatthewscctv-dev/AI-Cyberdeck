#!/bin/sh
# Flash the T-Dongle from the Pi. Needs the dongle in download mode: hold its button while plugging it in
# (it then shows up as "USB JTAG/serial debug unit"). --erase-all also forgets its WiFi settings.
#   ./flash.sh [firmware.factory.bin] [port]
~/esp/venv/bin/esptool --chip esp32s3 --port "${2:-/dev/ttyACM2}" write-flash --erase-all 0x0 "${1:-firmware.factory.bin}"
