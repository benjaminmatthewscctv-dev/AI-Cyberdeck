#!/usr/bin/env bash
# One-shot pairing, run ON THE PI after install.sh: makes this node a peer of the home PC in both directions.
#   bash ~/guardian-platform/deploy/pi/pair.sh <home-pc-url> <token-the-home-pc-minted-for-this-pi>
# Prints the token the home PC must add under /admin -> Peers -> "Pull from a peer" (name: deckhub).
set -euo pipefail
HOME_URL="${1:?home PC url, e.g. http://100.101.188.108:8080}"; HOME_TOKEN="${2:?peer token minted on the home PC}"
API="http://127.0.0.1:8081"; PW="$(tr -d '\r\n' < "$HOME/.guardian/data/admin_password.txt")"
J="$(mktemp)"; trap 'rm -f "$J"' EXIT
curl -sf -c "$J" -H 'content-type: application/json' -d "{\"password\":\"$PW\"}" "$API/api/login" >/dev/null
# 1. this node pulls from the home PC
PID="$(curl -sf -b "$J" -H 'content-type: application/json' -d "{\"name\":\"laptop\",\"url\":\"$HOME_URL\",\"token\":\"$HOME_TOKEN\"}" "$API/api/admin/peers" | python3 -c 'import sys,json;print(json.load(sys.stdin)["id"])')"
echo "sync from home PC: $(curl -s -b "$J" -X POST "$API/api/admin/peers/$PID/sync")"
# 2. a token so the home PC can pull from this node (shown once)
curl -sf -b "$J" -H 'content-type: application/json' -d '{"name":"laptop"}' "$API/api/admin/peers/tokens" \
  | python3 -c 'import sys,json;print("TOKEN_FOR_HOME_PC=" + json.load(sys.stdin)["token"])'
