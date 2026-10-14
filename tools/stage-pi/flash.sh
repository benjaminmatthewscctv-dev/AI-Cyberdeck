#!/usr/bin/env bash
# Runs ON THE PI 5 (deckhub), inside the unpacked deck-stage folder. Flashes the deck through deckd on the UNO Q (pansie),
# which is on the same hotspot. Order: deckd first (it carries the STATS feed), then the GIGA sketch (0.16, the STATS page).
#
#   bash flash.sh                 deckd + giga      (needs the api token: DECK_TOKEN env, or ~/.config/deckd/api.token on the Pi)
#   bash flash.sh giga            one target only   (deckd | giga | gauge | status)
#   DECK_HOST=192.168.1.184:8080 bash flash.sh      another address for the UNO Q (default pansie:8080, then 100.124.191.33)
set -euo pipefail
cd "$(dirname "$0")"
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
case "${1:-all}" in
  all)    python3 tools/deckflash.py deckd && python3 tools/deckflash.py giga deck_input.ino.bin ;;
  deckd)  python3 tools/deckflash.py deckd ;;
  giga)   python3 tools/deckflash.py giga deck_input.ino.bin ;;
  gauge)  python3 tools/deckflash.py gauge gauge-firmware.bin ;;
  status) python3 tools/deckflash.py status ;;
  *) echo "targets: all deckd giga gauge status"; exit 1 ;;
esac
echo; echo "verify: curl -s -H \"X-Deck-Token: \$DECK_TOKEN\" http://$DECK_HOST/state | python3 -c 'import sys,json; s=json.load(sys.stdin); print(s.get(\"links\",{}).get(\"giga_version\"), s.get(\"stats\",{}).get(\"pages\"))'"
