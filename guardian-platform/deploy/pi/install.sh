#!/usr/bin/env bash
# Guardian on the Pi 5 (deckhub), re-runnable. The Pi becomes the second detection node: it answers
# DNS for the deck, judges grey-zone pages through deckrouter (the Pi's own coder model for small
# requests, the home PC's Ollama over Tailscale for big ones), and exchanges what it learns with the
# home PC through the admin panel's peer sync.
#
#   from the home PC:  scp -r E:\salavage\AI-Cyberdeck\guardian-platform techup-dev0@deckhub:~/
#   on the Pi:         bash ~/guardian-platform/deploy/pi/install.sh
#
# Then open http://deckhub:8081/admin (password in ~/.guardian/data/admin_password.txt), Peers ->
# "Pull from a peer": name laptop, URL http://100.101.188.108:8080, token from the home PC's
# %LOCALAPPDATA%\guardian-sentinel\peer-token-for-pi5.txt. Mint a token on the Pi the same way and
# add deckhub as a peer on the home PC. Each node then pulls the other's lists, deep verdicts and
# cluster indicators with one click (or a cron line: see the README).
set -euo pipefail
SRC="${1:-$(cd "$(dirname "$0")/../.." && pwd)}"
INST="$HOME/.guardian"
mkdir -p "$INST/data" "$INST/logs"
[ -d "$INST/venv" ] || python3 -m venv "$INST/venv"
"$INST/venv/bin/pip" install -q --upgrade pip
"$INST/venv/bin/pip" install -q -r "$SRC/guardian/requirements.txt"

if [ ! -f "$INST/guardian.env" ]; then
  LAN="$(hostname -I | awk '{print $1}')"
  TS="$(tailscale ip -4 2>/dev/null | head -1 || true)"
  BINDS="$LAN${TS:+,$TS},127.0.0.1"          # systemd-resolved owns 127.0.0.53:53; bind the real addresses
  PUB="$(cat "$SRC/deploy/pi/analysis.pub" 2>/dev/null || true)"
  cat > "$INST/guardian.env" <<EOF
# Guardian on $(hostname) - EnvironmentFile for guardian.service
DATA_DIR=$INST/data
GUARDIAN_NODE_NAME=$(hostname)
DNS_BIND=$BINDS
DNS_PORT=53
API_BIND=0.0.0.0
API_PORT=8081
ALLOWED_CLIENT_NETS=10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,100.64.0.0/10,127.0.0.0/8,::1/128,fc00::/7,fe80::/10
WG_ENABLED=false
SHADOW=1
# [TESTING-PHASE] the deck runs over Tailscale from remote networks; see tools/testing_phase.py
TESTING_PHASE=1
# [LICENSE-REVIEW] community forums (Reddit) for early warnings: personal use only
WATCH_COMMUNITY=1
# deckrouter: small requests answered by the Pi's own model, large ones by the home PC over Tailscale
LLM_PROVIDER=openai
LLM_BASE_URL=http://127.0.0.1:8100/v1
LLM_MODEL=local:/home/techup-dev0/models/current.gguf
CALLER_SALT=$(head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n')
# the analysis environment is the home PC; envelopes from devices linked here are sealed to its key
ANALYSIS_PUBLIC_KEY=$PUB
INGEST_RETENTION_DAYS=7
INGEST_REQUIRE_CLIENT_CERT=0
REPORTER_NAME=Guardian Security Center (deckhub)
TRUSTED_PROXIES=127.0.0.1
EOF
  chmod 600 "$INST/guardian.env"
  echo "wrote $INST/guardian.env (DNS on $BINDS, API on :8081)"
fi

sed -e "s|__USER__|$USER|g" -e "s|__INST__|$INST|g" -e "s|__SRC__|$SRC|g" "$SRC/deploy/pi/guardian.service" \
  | sudo tee /etc/systemd/system/guardian.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable --now guardian.service
sleep 3
systemctl --no-pager --lines=5 status guardian.service || true
echo
echo "admin panel:  http://$(hostname):8081/admin   (password: $INST/data/admin_password.txt)"
echo "peer token:   mint one on /admin -> Peers -> 'Let a peer pull from this node' and paste it on the home PC"
