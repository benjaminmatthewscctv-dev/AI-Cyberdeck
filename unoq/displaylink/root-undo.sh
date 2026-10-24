#!/bin/bash
# undo root-setup.sh. Run ON the UNO Q:   sudo bash ~/displaylink/root-undo.sh
# (switch the WiFi back first:  bash ~/displaylink/displaylink.sh off). alvik-hub stays off; re-enable it by hand if wanted.
set -uo pipefail
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
systemctl disable --now displaylink-dhcp.service displaylink-relay.service displaylink-forward.service 2>/dev/null
rm -f /etc/systemd/system/displaylink-dhcp.service /etc/systemd/system/displaylink-relay.service /etc/systemd/system/displaylink-forward.service /usr/local/sbin/displaylink-forward
rm -f /etc/systemd/system/adbd.service.d/displaylink.conf
rmdir /etc/systemd/system/adbd.service.d 2>/dev/null
rm -f /etc/NetworkManager/conf.d/90-displaylink.conf /etc/modprobe.d/displaylink-regdom.conf /etc/sysctl.d/90-displaylink.conf
rm -rf /etc/displaylink /usr/local/lib/displaylink
nmcli general reload conf 2>/dev/null || true
systemctl daemon-reload
# the gadget function goes when adbd restarts (the stock reset rebuilds the gadget without it)
systemd-run --quiet --on-active=3 --unit=displaylink-adbd-undo sh -c 'systemctl stop adbd.service; /usr/local/sbin/displaylink-gadget del; rm -f /usr/local/sbin/displaylink-gadget; systemctl start adbd.service'
echo "removed; adb restarts in 3 s. The WiFi country returns to the default at the next boot."
