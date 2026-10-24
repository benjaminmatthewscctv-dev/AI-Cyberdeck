#!/bin/bash
# display link, root part. Run ON the UNO Q:   sudo bash ~/displaylink/root-setup.sh
# 1. WiFi country -> US (needed to run a 5 GHz access point; the board boots on the "world" domain, where 5 GHz is receive-only)
# 2. a USB network function next to adb on the cable to the Pi (192.168.77.2 here, 192.168.77.1 on the Pi)
# 3. DHCP for the display and the Pi, plus the beacon relay
# 4. the dead alvik-hub service off (it crash-loops)
# Nothing here switches the WiFi: that is `bash ~/displaylink/displaylink.sh on` afterwards. Undo: sudo bash ~/displaylink/root-undo.sh
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
HERE="$(cd "$(dirname "$0")" && pwd)"
REGDOM="${REGDOM:-US}"

echo "[1/4] WiFi country $REGDOM"
echo "options cfg80211 ieee80211_regdom=$REGDOM" > /etc/modprobe.d/displaylink-regdom.conf
obj=$(busctl --system call fi.w1.wpa_supplicant1 /fi/w1/wpa_supplicant1 fi.w1.wpa_supplicant1 GetInterface s wlan0 2>/dev/null | awk '{print $2}' | tr -d '"')
if [ -n "$obj" ]; then
  busctl --system set-property fi.w1.wpa_supplicant1 "$obj" fi.w1.wpa_supplicant1.Interface Country s "$REGDOM" && echo "  set now (and at every boot)"
else
  echo "  wpa_supplicant has no wlan0 yet: takes effect at the next boot"
fi

echo "[2/4] USB network function on the adb gadget"
install -m 755 "$HERE/gadget.sh" /usr/local/sbin/displaylink-gadget
mkdir -p /etc/systemd/system/adbd.service.d
install -m 644 "$HERE/adbd-displaylink.conf" /etc/systemd/system/adbd.service.d/displaylink.conf
mkdir -p /etc/NetworkManager/conf.d
printf '[keyfile]\nunmanaged-devices=interface-name:usb*\n' > /etc/NetworkManager/conf.d/90-displaylink.conf
nmcli general reload conf 2>/dev/null || systemctl reload NetworkManager || true

echo "[3/4] DHCP + beacon relay"
mkdir -p /etc/displaylink /usr/local/lib/displaylink
install -m 644 "$HERE/dnsmasq.conf" /etc/displaylink/dnsmasq.conf
install -m 755 "$HERE/beacon_relay.py" /usr/local/lib/displaylink/beacon_relay.py
install -m 755 "$HERE/forward.sh" /usr/local/sbin/displaylink-forward
install -m 644 "$HERE/displaylink-dhcp.service" "$HERE/displaylink-relay.service" "$HERE/displaylink-forward.service" /etc/systemd/system/
echo 'net.ipv4.ip_forward=1' > /etc/sysctl.d/90-displaylink.conf; sysctl -q -p /etc/sysctl.d/90-displaylink.conf
systemctl daemon-reload
systemctl enable --now displaylink-dhcp.service displaylink-relay.service displaylink-forward.service

echo "[4/4] alvik-hub off"
systemctl disable --now alvik-hub.service 2>/dev/null && echo "  disabled" || echo "  not present"

echo
echo "adb restarts in 3 s to add the USB network (the adb link drops for a few seconds; this shell may close)."
systemd-run --quiet --on-active=3 --unit=displaylink-adbd-restart systemctl restart adbd.service
echo "done. next, as arduino (no sudo):  bash ~/displaylink/displaylink.sh on"
