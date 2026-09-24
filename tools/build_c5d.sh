#!/usr/bin/env bash
# Build (and upload) the mobile node's display firmware (Waveshare ESP32-C5-LCD-1.47). WiFi comes from the deck's shared
# giga/deck_input/arduino_secrets.h, like every other deck board.
#   tools/build_c5d.sh            build only
#   tools/build_c5d.sh COMx       build and flash over USB
#   tools/build_c5d.sh ota [host] build and flash over WiFi (0.2+; default host deck-c5d.local, password = DECK_TOKEN, never printed)
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SECRETS="$(cd "$ROOT/giga/deck_input" && pwd -W 2>/dev/null || pwd)"
FQBN="esp32:esp32:esp32c5:CDCOnBoot=cdc"
OUT="$ROOT/c5_node/build_display"
if [ "$1" = ota ]; then
  arduino-cli compile --fqbn "$FQBN" --build-property "compiler.cpp.extra_flags=-I$SECRETS" --output-dir "$OUT" "$ROOT/c5_node/c5_display" || exit 1
  ESPOTA="$(ls "$LOCALAPPDATA"/Arduino15/packages/esp32/hardware/esp32/*/tools/espota.exe 2>/dev/null | tail -1)"
  TOKEN="$(sed -n 's/^#define DECK_TOKEN *"\(.*\)".*/\1/p' "$ROOT/giga/deck_input/arduino_secrets.h")"
  HOST="${2:-deck-c5d.local}"
  IP="$(python -c "import socket,sys; print(socket.gethostbyname(sys.argv[1]))" "$HOST" 2>/dev/null || echo "$HOST")"
  "$ESPOTA" -i "$IP" -p 3232 -a "$TOKEN" -f "$OUT/c5_display.ino.bin" -r
else
  arduino-cli compile --fqbn "$FQBN" --build-property "compiler.cpp.extra_flags=-I$SECRETS" --output-dir "$OUT" ${1:+-u -p $1} "$ROOT/c5_node/c5_display"
fi
