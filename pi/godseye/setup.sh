#!/usr/bin/env bash
# God's Eye View on the cyberdeck (Pi 5), as the desktop user, no sudo:   bash ~/deck-stage/godseye/setup.sh
# The globe lives in its own fork now (github.com/benjaminmatthewscctv-dev/gods-eye-view, branch `cyberdeck`, with the deck's
# wrapper under deck/). This script only puts that branch at ~/gods-eye-view and hands over to its deck/setup.sh.
set -euo pipefail
REPO="${GEV_REPO:-https://github.com/benjaminmatthewscctv-dev/gods-eye-view.git}"
BRANCH="${GEV_BRANCH:-cyberdeck}"
if [ ! -d ~/gods-eye-view/.git ]; then
  echo "== cloning $REPO ($BRANCH)"; git clone --filter=blob:none -b "$BRANCH" "$REPO" ~/gods-eye-view
fi
cd ~/gods-eye-view
if ! git remote get-url origin | grep -q benjaminmatthewscctv-dev; then git remote set-url origin "$REPO"; fi   # an older clone of upstream
git fetch -q origin "$BRANCH" && git checkout -q "$BRANCH" && git pull -q --ff-only origin "$BRANCH" || echo "(could not fast-forward $BRANCH; local changes? continuing with what is checked out)"
exec bash ~/gods-eye-view/deck/setup.sh
