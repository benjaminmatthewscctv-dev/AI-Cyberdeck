#!/usr/bin/env bash
# Runs on the Pi 5 (deckhub), detached. Waits for the UNO Q - over the USB adb link first (unoq-link keeps adb up), then deckd on the
# hotspot or Tailscale - and flashes deckd + the GIGA sketch through deckd's API (flash.sh). Log: ~/deck-stage/flash.log.
# The api token comes from DECK_TOKEN, ~/.config/deckd/api.token, or is read from the UNO Q itself over adb and then saved there.
cd ~/deck-stage || exit 1
LOG=~/deck-stage/flash.log; deadline=$(( $(date +%s) + 8*3600 ))
log(){ echo "$(date '+%F %T') $*" >> "$LOG"; }
log "autoflash started (pid $$): waiting for the UNO Q, up to 8 h"
while [ "$(date +%s)" -lt "$deadline" ]; do
  HOST=""; TOKEN="${DECK_TOKEN:-}"; [ -n "$TOKEN" ] || [ ! -f ~/.config/deckd/api.token ] || TOKEN="$(tr -d '[:space:]' < ~/.config/deckd/api.token)"
  if adb devices 2>/dev/null | grep -q -E $'\tdevice$'; then
    [ -n "$TOKEN" ] || TOKEN="$(adb shell "python3 -c \"import yaml;print(yaml.safe_load(open('/home/arduino/.config/deckd/config.yaml')).get('api',{}).get('token') or '')\"" 2>/dev/null | tr -d '\r\n[:space:]')"
    [ -n "$TOKEN" ] || TOKEN="$(adb shell "grep -A3 '^api:' /home/arduino/.config/deckd/config.yaml | sed -n 's/^ *token: *\"\{0,1\}\([^\"#]*\)\"\{0,1\}.*/\1/p' | head -1" 2>/dev/null | tr -d '\r\n[:space:]')"
    if adb forward tcp:18080 tcp:8080 >/dev/null 2>&1 && curl -s -m 4 -o /dev/null http://127.0.0.1:18080/; then HOST=127.0.0.1:18080; fi
  fi
  if [ -z "$HOST" ]; then for h in pansie:8080 pansie.local:8080 100.124.191.33:8080 192.168.1.184:8080; do curl -s -m 3 -o /dev/null "http://$h/" && { HOST="$h"; break; }; done; fi
  if [ -n "$HOST" ] && [ -n "$TOKEN" ]; then
    if curl -s -m 6 -H "X-Deck-Token: $TOKEN" "http://$HOST/ota" | grep -q '"busy"'; then
      log "UNO Q reachable at $HOST, token accepted: flashing deckd then the GIGA"
      if DECK_HOST="$HOST" DECK_TOKEN="$TOKEN" bash flash.sh all >> "$LOG" 2>&1; then
        mkdir -p ~/.config/deckd; printf '%s' "$TOKEN" > ~/.config/deckd/api.token; chmod 600 ~/.config/deckd/api.token
        sleep 8; curl -s -m 10 -H "X-Deck-Token: $TOKEN" "http://$HOST/state" > ~/deck-stage/state-after.json
        python3 - <<'PY' >> "$LOG" 2>&1
import json; s=json.load(open('/home/techup-dev0/deck-stage/state-after.json'))
print("after: giga_version", s.get("links",{}).get("giga_version"), "| stats pages", [p.get("title") if isinstance(p,dict) else p for p in (s.get("stats",{}).get("pages") or [])][:4], "| gps_giga", {k:s.get("gps_giga",{}).get(k) for k in ("fix","sats","visible","hdop")})
PY
        log "FLASH DONE"; exit 0
      else log "flash FAILED (see above), retrying in 90 s"; sleep 90; fi
    else log "UNO Q at $HOST but the token was refused; waiting for a good one in ~/.config/deckd/api.token"; sleep 60; fi
  elif [ -n "$HOST" ]; then log "UNO Q at $HOST but no api token: adb could not read it - put it in ~/.config/deckd/api.token on this Pi"; sleep 60
  fi
  sleep 20
done
log "gave up after 8 h without the UNO Q"
