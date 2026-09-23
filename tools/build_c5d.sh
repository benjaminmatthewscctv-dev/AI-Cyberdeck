#!/usr/bin/env bash
# Build (and with a port argument, upload) the mobile node's display firmware (Waveshare ESP32-C5-LCD-1.47). WiFi comes from the
# deck's shared giga/deck_input/arduino_secrets.h, like every other deck board.   usage: tools/build_c5d.sh [COMx]
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SECRETS="$(cd "$ROOT/giga/deck_input" && pwd -W 2>/dev/null || pwd)"
FQBN="esp32:esp32:esp32c5:CDCOnBoot=cdc"
arduino-cli compile --fqbn "$FQBN" --build-property "compiler.cpp.extra_flags=-I$SECRETS" --output-dir "$ROOT/c5_node/build_display" ${1:+-u -p $1} "$ROOT/c5_node/c5_display"
