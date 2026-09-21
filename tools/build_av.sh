#!/usr/bin/env bash
# Build (and with a port argument, upload) the ESP32-S3 AV satellite. WiFi + DECK_TOKEN come from giga/deck_input/arduino_secrets.h,
# so there is a single secrets file for the whole deck.   usage: tools/build_av.sh [COMx]
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SECRETS="$(cd "$ROOT/giga/deck_input" && pwd -W 2>/dev/null || pwd)"
FQBN="esp32:esp32:esp32s3:PSRAM=opi,FlashSize=16M,PartitionScheme=app3M_fat9M_16MB,CDCOnBoot=cdc,USBMode=hwcdc"
arduino-cli compile --fqbn "$FQBN" --build-property "compiler.cpp.extra_flags=-I$SECRETS" --output-dir "$ROOT/esp32_av/build" ${1:+-u -p $1} "$ROOT/esp32_av/deck_av"
