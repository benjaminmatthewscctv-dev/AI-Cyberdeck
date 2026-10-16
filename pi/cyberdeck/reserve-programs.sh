#!/usr/bin/env bash
# One-time, with sudo, on the Pi 5:   sudo bash ~/deck-stage/cyberdeck/reserve-programs.sh
# Puts the heavy programs in RESERVE: they no longer start at boot and run only while a page or the phone asks for them
# (the cyberdeck app's Programs manager starts and stops them; cyberdeck.yaml "programs").
#   pi-camera        the ultrawide camera snapshotter (system unit, holds the camera) -> run by the app as a child process when asked
#   vision-labeler   camera ground truth for the WiFi sensing (needs the camera; off while the camera is in reserve)
#   godseye          God's Eye View (user unit) -> started by the app when the MAP tab or the phone opens the map
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
USER_NAME="${SUDO_USER:-techup-dev0}"
for u in pi-camera vision-labeler; do
  systemctl disable --now "$u" 2>/dev/null && echo "$u: disabled and stopped (in reserve)" || echo "$u: not installed or already off"
done
# the user unit: keep it installed, stop it starting at login
sudo -u "$USER_NAME" XDG_RUNTIME_DIR=/run/user/$(id -u "$USER_NAME") systemctl --user disable godseye.service 2>/dev/null && echo "godseye: no longer starts at login (the app starts it on demand)" || true
echo "done: the cyberdeck app owns these now - GET /programs on :8130 shows their state"
