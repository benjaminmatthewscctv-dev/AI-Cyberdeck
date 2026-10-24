#!/bin/bash
# Run ONCE on the UNO Q:  sudo bash ~/displaylink/install-sudo-rule.sh
# Installs displaylink-admin (root-owned) and a sudoers rule letting arduino run ONLY that program without a password.
# Undo: sudo rm /etc/sudoers.d/displaylink /usr/local/sbin/displaylink-admin
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
HERE="$(cd "$(dirname "$0")" && pwd)"
install -o root -g root -m 755 "$HERE/displaylink-admin" /usr/local/sbin/displaylink-admin
[ -x /usr/local/sbin/displaylink-forward ] && chown root:root /usr/local/sbin/displaylink-forward /usr/local/sbin/displaylink-gadget 2>/dev/null
tmp=$(mktemp)
echo 'arduino ALL=(root) NOPASSWD: /usr/local/sbin/displaylink-admin' > "$tmp"
if visudo -cf "$tmp" >/dev/null; then
  install -o root -g root -m 440 "$tmp" /etc/sudoers.d/displaylink; rm -f "$tmp"
  echo "installed: arduino may run 'sudo displaylink-admin ...' without a password (nothing else changed)"
else
  rm -f "$tmp"; echo "rule failed validation; nothing installed"; exit 1
fi
