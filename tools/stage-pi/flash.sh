#!/usr/bin/env bash
# Runs ON THE PI 5 (deckhub), inside the unpacked deck-stage folder. Flashes the deck through deckd on the UNO Q (pansie),
# which is on the same hotspot. Order: deckd first (it carries the STATS feed), then the GIGA sketch (0.16, the STATS page).
#
#   bash flash.sh                 deckd + giga      (needs the api token: DECK_TOKEN env, or ~/.config/deckd/api.token on the Pi)
#   bash flash.sh giga            one target only   (deckd | giga | gauge | status)
#   DECK_HOST=192.168.1.184:8080 bash flash.sh      another address for the UNO Q (default pansie:8080, then 100.124.191.33)
set -euo pipefail
cd "$(dirname "$0")"
# the deckd targets (all deckd giga gauge status) need the UNO Q's api token and address; the Pi-local targets do not
need_deckd() {
  TOKEN="${DECK_TOKEN:-}"; [ -n "$TOKEN" ] || [ ! -f ~/.config/deckd/api.token ] || TOKEN="$(tr -d '[:space:]' < ~/.config/deckd/api.token)"
  [ -n "$TOKEN" ] || { echo "no api token: export DECK_TOKEN=<api.token from the UNO Q's ~/.config/deckd/config.yaml> or save it in ~/.config/deckd/api.token"; exit 1; }
  export DECK_TOKEN="$TOKEN"
  if [ -z "${DECK_HOST:-}" ]; then
    for h in pansie:8080 pansie.local:8080 100.124.191.33:8080 192.168.1.184:8080; do
      curl -s -m 4 -o /dev/null "http://$h/" && { export DECK_HOST="$h"; break; }
    done
  fi
  [ -n "${DECK_HOST:-}" ] || { echo "the UNO Q's deckd is not reachable (tried pansie, 100.124.191.33, 192.168.1.184)"; exit 1; }
  echo "deckd at $DECK_HOST"
}
case "${1:-all}" in all|deckd|giga|gauge|status|mcu) need_deckd ;; esac
case "${1:-all}" in
  all)    python3 tools/deckflash.py deckd && python3 tools/deckflash.py giga deck_input.ino.bin ;;
  deckd)  python3 tools/deckflash.py deckd ;;
  giga)   python3 tools/deckflash.py giga deck_input.ino.bin ;;
  gauge)  python3 tools/deckflash.py gauge gauge-firmware.bin ;;
  status) python3 tools/deckflash.py status ;;
  cyberdeck) bash cyberdeck/install.sh ;;                                   # the Pi's hub app + window (this Pi)
  bridge) python3 -m py_compile radar/radar_ingest.py && cp radar/radar_ingest.py ~/radar_ingest.py && cp radar/deck_front.html ~/deck_front.html && cp radar/radar_dataset.py radar/radar_analyze.py radar/radar_bands.py radar/laser_fast_report.py radar/ir_pulse_test.py radar/rad_bench.py radar/BANDS.md ~/           && for pid in $(pgrep -f "^/usr/bin/python3 $HOME/radar_ingest.py"); do kill $pid; done; sleep 2; (setsid nohup flock -n ~/radar_log/.lock /usr/bin/python3 ~/radar_ingest.py >> ~/radar_log/ingest.out 2>&1 < /dev/null &); sleep 6; curl -s -m 5 http://127.0.0.1:8097/status | head -c 200; echo ;;
  rad)    NANO=$(ls /dev/serial/by-id/usb-Arduino_Nano_ESP32_*-if01 2>/dev/null | head -1 || true)              # refuse without Rad on USB: an empty
          [ -n "$NANO" ] || { echo "Rad is not on USB (no usb-Arduino_Nano_ESP32_* port) - not flashing; plug its USB into the Pi"; exit 1; }   # -p let the uploader reset another board (the GIGA)
          for pid in $(pgrep -f "^/usr/bin/python3 $HOME/radar_ingest.py"); do kill $pid; done; sleep 2          # Rad (the Nano): build + flash from this Pi over USB, then the bridge back
          mkdir -p ~/deck/sketches/roadscout_esp32 && cp radar/nano/roadscout_esp32.ino ~/deck/sketches/roadscout_esp32/           && ~/.local/bin/arduino-cli compile --fqbn arduino:esp32:nano_nora --output-dir /tmp/nano_build ~/deck/sketches/roadscout_esp32           && ~/.local/bin/arduino-cli upload --fqbn arduino:esp32:nano_nora -p "$(readlink -f "$NANO")" --input-dir /tmp/nano_build
          (setsid nohup flock -n ~/radar_log/.lock /usr/bin/python3 ~/radar_ingest.py >> ~/radar_log/ingest.out 2>&1 < /dev/null &) ;;
  analyze) python3 ~/radar_analyze.py && python3 ~/radar_bands.py && python3 ~/radar_dataset.py --csv --llm ;;
  mcu)    python3 tools/deckflash.py mcu ;;                                  # the deck hub's MCU sketch, built and uploaded on the UNO Q by deckd
  worker) adb push unoq/worker/worker.py /home/arduino/deckworker/worker.py && adb push unoq/worker/bridge.py /home/arduino/deckworker/bridge.py           && adb shell "XDG_RUNTIME_DIR=/run/user/1000 systemctl --user restart deckworker" && sleep 4 && adb forward tcp:18090 tcp:8090 >/dev/null && curl -s -m 5 http://127.0.0.1:18090/sensors | head -c 300; echo ;;
  godseye) bash godseye/setup.sh ;;                                        # God's Eye View on this Pi (Node 24 via nvm, upstream pinned, :4173) - the MAP tab
  wifi)   adb shell "mkdir -p /home/arduino/deck-wifi" && for f in unoq/wifi/*; do adb push "$f" /home/arduino/deck-wifi/ >/dev/null; done           && adb shell "bash /home/arduino/deck-wifi/install.sh"                     # the deck hub's WiFi policy: TechUP Huntsville first, DeckNet last
          echo "Pi side (root): sudo bash ~/deck-stage/deck-net/install.sh   - TechUP Huntsville priority + roaming, DeckNet only with no WiFi" ;;
  *) echo "targets: all deckd giga gauge status mcu | cyberdeck bridge rad analyze godseye worker wifi"; exit 1 ;;
esac
[ -n "${DECK_HOST:-}" ] || exit 0
echo; echo "verify: curl -s -H \"X-Deck-Token: \$DECK_TOKEN\" http://$DECK_HOST/state | python3 -c 'import sys,json; s=json.load(sys.stdin); print(s.get(\"links\",{}).get(\"giga_version\"), s.get(\"stats\",{}).get(\"pages\"))'"
