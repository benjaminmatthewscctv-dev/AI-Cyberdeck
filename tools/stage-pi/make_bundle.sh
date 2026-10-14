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
GAUGE="$ROOT/../DiaGauge-FX/fw/.pio/build/diagauge/firmware.bin"; [ -f "$GAUGE" ] && cp "$GAUGE" "$S/gauge-firmware.bin" || true
grep -m1 'FW_VERSION' "$ROOT/giga/deck_input/deck_input.ino" > "$S/VERSIONS.txt"; (cd "$ROOT" && git log -1 --format='AI-Cyberdeck %h %ci' >> "$S/VERSIONS.txt")
tar -C "$OUT" -czf "$OUT/deck-stage.tar.gz" deck-stage
echo "bundle: $OUT/deck-stage.tar.gz ($(stat -c %s "$OUT/deck-stage.tar.gz") bytes)"; cat "$S/VERSIONS.txt"
