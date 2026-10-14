#!/usr/bin/env bash
# Runs on the PC: copies the bundle to the Pi 5 over Tailscale and unpacks it in ~/deck-stage. Needs SSH access to the Pi
# (a key for techup-dev0@deckhub, or a password typed at the prompt - this script cannot supply one).
#   bash tools/stage-pi/push_to_pi.sh [user@host]      default techup-dev0@100.100.233.56
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; HUB="${1:-${DECKHUB_SSH:-techup-dev0@100.100.233.56}}"
[ -f "$HERE/out/deck-stage.tar.gz" ] || bash "$HERE/make_bundle.sh"
scp "$HERE/out/deck-stage.tar.gz" "$HUB:/tmp/deck-stage.tar.gz"
ssh "$HUB" 'rm -rf ~/deck-stage && tar -C ~ -xzf /tmp/deck-stage.tar.gz && rm /tmp/deck-stage.tar.gz && cat ~/deck-stage/VERSIONS.txt && echo "now on the Pi:  bash ~/deck-stage/flash.sh   (or, to wait for the UNO Q:  setsid nohup bash ~/deck-stage/autoflash.sh >/dev/null 2>&1 &)"'
