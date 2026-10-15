#!/usr/bin/env bash
# God's Eye View on the cyberdeck (Pi 5), as the desktop user, no sudo:   bash ~/deck-stage/godseye/setup.sh
#   1. Node 24 under ~/.nvm (upstream needs >= 24.14; Pi OS ships an older node)
#   2. upstream cloned untouched at ~/gods-eye-view, pinned to the commit the deck was built against, npm ci
#   3. the deck's wrapper (vite.deck.config.mjs + godseye.env) at ~/godseye and the .env upstream reads
#   4. the user unit godseye.service on 127.0.0.1:4173
# Re-running updates the wrapper and restarts the service; the clone is only re-pinned when GEV_PIN changes.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="https://github.com/bilawalsidhu/gods-eye-view.git"
GEV_PIN="${GEV_PIN:-5b3e852aa2d14ad1460eb9367c82dbf68ef84bfc}"        # 2026-10 main; bump deliberately, then re-test the MAP tab
NODE_MAJOR=24

export NVM_DIR="$HOME/.nvm"
if [ ! -s "$NVM_DIR/nvm.sh" ]; then
  echo "== installing nvm (user-level Node version manager)"
  curl -fsSL https://raw.githubusercontent.com/nvm-sh/nvm/v0.40.3/install.sh | bash
fi
. "$NVM_DIR/nvm.sh"
if ! nvm ls "$NODE_MAJOR" >/dev/null 2>&1; then echo "== installing Node $NODE_MAJOR"; nvm install "$NODE_MAJOR"; fi
nvm use --silent "$NODE_MAJOR"
node -v

if [ ! -d ~/gods-eye-view/.git ]; then
  echo "== cloning God's Eye View"
  git clone --filter=blob:none "$REPO" ~/gods-eye-view
fi
cd ~/gods-eye-view
if [ "$(git rev-parse HEAD)" != "$GEV_PIN" ]; then
  echo "== pinning to $GEV_PIN"; git fetch -q origin "$GEV_PIN" || git fetch -q origin; git checkout -q "$GEV_PIN"
  rm -rf node_modules
fi
if [ ! -d node_modules ]; then echo "== npm ci (Cesium is large; a few minutes on the Pi)"; npm ci --no-audit --no-fund; fi

mkdir -p ~/godseye ~/.config/systemd/user
cp "$HERE/vite.deck.config.mjs" ~/godseye/
[ -f ~/godseye/godseye.env ] || cp "$HERE/godseye.env" ~/godseye/godseye.env       # local edits (keys) survive re-runs
# upstream reads .env itself (HOST/PORT/keys); keep it a copy of the deck's file
cp ~/godseye/godseye.env ~/gods-eye-view/.env
cp "$HERE/godseye.service" ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now godseye.service
systemctl --user restart godseye.service
for i in $(seq 1 40); do curl -sf -m 2 -o /dev/null "http://127.0.0.1:4173/?embed=1" && break; sleep 3; done
echo "godseye: $(systemctl --user is-active godseye.service)  http://127.0.0.1:4173/?embed=1  (MAP tab of the cyberdeck window)"
curl -s -m 5 -X POST http://127.0.0.1:4173/mcp -H 'Content-Type: application/json' -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | python3 -c 'import sys,json; d=json.load(sys.stdin); print("mcp tools:", len(d.get("result",{}).get("tools",[])))' || echo "mcp: not answering yet"
