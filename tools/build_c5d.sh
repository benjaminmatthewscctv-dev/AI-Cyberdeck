#!/usr/bin/env bash
# Build (and upload) the mobile node's display firmware (Waveshare ESP32-C5-LCD-1.47). WiFi comes from the deck's shared
# giga/deck_input/arduino_secrets.h, like every other deck board.
#   tools/build_c5d.sh            build only
#   tools/build_c5d.sh COMx       build and flash over USB
#   tools/build_c5d.sh ota [host] build and flash over WiFi (0.2+; sent from deckhub, default host deck-c5d.local, password = the
#                                 deck token as deckhub keeps it - never printed)
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SECRETS="$(cd "$ROOT/giga/deck_input" && pwd -W 2>/dev/null || pwd)"
FQBN="esp32:esp32:esp32c5:CDCOnBoot=cdc"
OUT="$ROOT/c5_node/build_display"
if [ "$1" = ota ]; then
  arduino-cli compile --fqbn "$FQBN" --build-property "compiler.cpp.extra_flags=-I$SECRETS" --output-dir "$OUT" "$ROOT/c5_node/c5_display" || exit 1
  # Sent from deckhub, not this PC: the board connects back to the sender for the image, and Windows Firewall drops that.
  ESPOTA="$(ls "$LOCALAPPDATA"/Arduino15/packages/esp32/hardware/esp32/*/tools/espota.py 2>/dev/null | tail -1)"
  HUB="${DECKHUB_SSH:-techup-dev0@192.168.1.238}"
  HOST="${2:-deck-c5d.local}"
  scp -q "$OUT/c5_display.ino.bin" "$ESPOTA" "$HUB:/tmp/" || exit 1
  ssh "$HUB" "IP=\$(getent ahostsv4 $HOST | head -1 | cut -d' ' -f1); python3 /tmp/espota.py -i \$IP -p 3232       -a \"\$(cat ~/.config/health-ingest/token)\" -f /tmp/c5_display.ino.bin -r | tr '\r' '\n' | grep -v Uploading; rm -f /tmp/espota.py /tmp/c5_display.ino.bin"
else
  arduino-cli compile --fqbn "$FQBN" --build-property "compiler.cpp.extra_flags=-I$SECRETS" --output-dir "$OUT" ${1:+-u -p $1} "$ROOT/c5_node/c5_display"
fi
