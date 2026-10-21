#!/usr/bin/env bash
# Builds tools/stage-pi/out/deck-stage.tar.gz: everything the Pi 5 needs to flash the deck from its side of the hotspot.
#   bash tools/stage-pi/make_bundle.sh            uses giga/build/deck_input.ino.bin as compiled (run arduino-cli first if stale)
# Contents: tools/deckflash.py, flash.sh, autoflash.sh (waits for the UNO Q, then flashes), deck_input.ino.bin (GIGA), deckd/ (the service), optional gauge firmware.bin.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"; OUT="$ROOT/tools/stage-pi/out"; S="$OUT/deck-stage"
rm -rf "$S"; mkdir -p "$S"
mkdir -p "$S/tools"; cp "$ROOT/tools/deckflash.py" "$S/tools/"; cp "$ROOT/tools/stage-pi/flash.sh" "$ROOT/tools/stage-pi/autoflash.sh" "$S/"   # tools/ + unoq/ side by side: deckflash.py finds ../unoq/deckd
cp "$ROOT/giga/build/deck_input.ino.bin" "$S/deck_input.ino.bin"
mkdir -p "$S/unoq"; cp -r "$ROOT/unoq/deckd" "$S/unoq/deckd"; rm -rf "$S/unoq/deckd/__pycache__" "$S/unoq/deckd/.bak" "$S/unoq/deckd/.pytest_cache"
cp -r "$ROOT/unoq/mcu_sensors" "$S/unoq/mcu_sensors"; mkdir -p "$S/unoq/worker"; cp "$ROOT"/unoq/worker/*.py "$S/unoq/worker/"   # the deck hub's MCU sketch (deckflash mcu) and worker (adb push)
mkdir -p "$S/unoq/wifi"; cp "$ROOT"/unoq/wifi/* "$S/unoq/wifi/"                                     # the deck hub's WiFi policy (flash.sh wifi, over adb)
GAUGE="$ROOT/../DiaGauge-FX/fw/.pio/build/diagauge/firmware.bin"; [ -f "$GAUGE" ] && cp "$GAUGE" "$S/gauge-firmware.bin" || true
# the Pi 5 side ("cyberdeck"): the hub app + window, the radar bridge + its tools, Rad's sketch, deck-net
mkdir -p "$S/cyberdeck" "$S/radar" "$S/deck-net"
cp "$ROOT"/pi/cyberdeck/{cyberdeck.py,bimo.py,roadinfo.py,studio.py,display_map.py,deck-display-map.service,open-deck.sh,cyberdeck.desktop,cyberdeck-icon.svg,core.py,stats.py,radar.py,nav.py,btlink.py,screen.py,front.html,cyberdeck.yaml,install.sh,reserve-programs.sh,cyberdeck.service,cyberdeck-front.service,cyberdeck-bt.service} "$S/cyberdeck/"
mkdir -p "$S/godseye"; cp "$ROOT"/pi/godseye/{setup.sh,README.md} "$S/godseye/"   # God's Eye View: a pointer to the fork's cyberdeck branch (deck/ lives there)
cp "$ROOT"/pi/radar/{radar_ingest.py,deck_front.html,deck-front.service,radar_dataset.py,radar_analyze.py,radar_bands.py,laser_fast_report.py,ir_pulse_test.py,rad_bench.py,BANDS.md} "$S/radar/"; cp -r "$ROOT/pi/radar/nano" "$S/radar/"
cp "$ROOT/pi/pi-camera/pi_camera.py" "$S/cyberdeck/"                                 # the camera program now records takes for the STUDIO tab
cp "$ROOT"/pi/deck-net/{install.sh,decknet.py,README.md} "$S/deck-net/"; [ -f "$ROOT/pi/deck-net/psk.local" ] && cp "$ROOT/pi/deck-net/psk.local" "$S/deck-net/" || true
grep -m1 'FW_VERSION' "$ROOT/giga/deck_input/deck_input.ino" > "$S/VERSIONS.txt"; (cd "$ROOT" && git log -1 --format='AI-Cyberdeck %h %ci' >> "$S/VERSIONS.txt")
tar -C "$OUT" -czf "$OUT/deck-stage.tar.gz" deck-stage
echo "bundle: $OUT/deck-stage.tar.gz ($(stat -c %s "$OUT/deck-stage.tar.gz") bytes)"; cat "$S/VERSIONS.txt"
