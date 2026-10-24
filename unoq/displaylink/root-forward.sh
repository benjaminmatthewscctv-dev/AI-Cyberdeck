#!/bin/bash
# display link firewall step only (root-setup.sh now includes it). Run ON the UNO Q:  sudo bash ~/displaylink/root-forward.sh
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
HERE="$(cd "$(dirname "$0")" && pwd)"
install -m 755 "$HERE/forward.sh" /usr/local/sbin/displaylink-forward
install -m 644 "$HERE/displaylink-forward.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now displaylink-forward.service
systemctl restart displaylink-forward.service
echo "forwarding on: $(systemctl is-active displaylink-forward.service)"
