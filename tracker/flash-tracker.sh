#!/usr/bin/env bash
# flash-tracker.sh [package.zip] - put deck-tracker (or any Adafruit-bootloader DFU package) on the Wio Tracker L1 over USB.
# Finds the tracker by its USB id (Seeed 2886:1667/1668), resets it into the serial bootloader with the 1200-baud touch and
# sends the package with adafruit-nrfutil (a venv in ~/tracker/venv). The bootloader itself is never touched, so Meshtastic
# can always go back on: double-tap the tracker's reset button and copy Meshtastic's .uf2 onto the TRACKER drive.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
PKG="${1:-$HERE/deck-tracker-dfu.zip}"
VENV="$HOME/tracker/venv"
[ -x "$VENV/bin/adafruit-nrfutil" ] || { python3 -m venv "$VENV" && "$VENV/bin/pip" -q install adafruit-nrfutil; }
port() { for d in /dev/serial/by-id/*; do [ -e "$d" ] || continue; case "$(readlink -f "$d")" in /dev/ttyACM*) ;; *) continue ;; esac
         v=$(udevadm info -q property -n "$d" | sed -n 's/^ID_VENDOR_ID=//p'); [ "$v" = 2886 ] && { readlink -f "$d"; return; }; done; }
P=""; for i in $(seq 1 15); do P=$(port || true); [ -n "$P" ] && break; sleep 1; done   # it drops off USB for ~1 s after power-up
[ -n "$P" ] || { echo "no Wio Tracker L1 on USB (Seeed 2886:*)"; exit 1; }
sleep 2
echo "tracker on $P, package $PKG"
"$VENV/bin/adafruit-nrfutil" dfu serial --package "$PKG" -p "$P" -b 115200 --singlebank --touch 1200
echo "flashed; waiting for it to come back"
for i in $(seq 1 20); do sleep 1; P=$(port || true); [ -n "$P" ] && { echo "back on $P"; exit 0; }; done
echo "not back on USB after 20 s (it may need a reset press)"; exit 2
