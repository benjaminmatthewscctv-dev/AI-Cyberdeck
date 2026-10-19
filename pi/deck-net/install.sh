#!/usr/bin/env bash
# deck-net install (run ONCE on the Pi 5 with sudo):   sudo bash ~/deck-stage/deck-net/install.sh
# Creates the "DeckNet" access point profile in NetworkManager (10.42.0.1/24, DHCP + NAT, WPA2 with the passphrase from psk.local
# beside this script - the same one the GIGA, the UNO Q and the radar Nano were given), installs decknet.py as a root service
# that decides online / offline, and the `deck-net` command. Nothing starts the AP by itself while an uplink is connected.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; AP=DeckNet; IFACE=wlan0
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
[ -f "$HERE/psk.local" ] || { echo "psk.local missing beside install.sh (the DeckNet passphrase, 8-63 characters)"; exit 1; }
PSK="$(tr -d '[:space:]' < "$HERE/psk.local")"
mkdir -p /etc/deck-net; install -m 600 "$HERE/psk.local" /etc/deck-net/psk
# the network policy (deck-managed, rewritten on every install): TechUP Huntsville first and preferred, DeckNet only with no WiFi
cat > /etc/deck-net/config.json <<'EOF'
{"offline_after": 90, "recheck_every": 120, "recheck_with_clients": 300, "scan_seconds": 25,
 "prefer": "TechUP Huntsville", "prefer_check_every": 60, "priorities": {"TechUP Huntsville": 100, "myGMC1422": 50}}
EOF
if nmcli -t -f NAME con show | grep -qx "$AP"; then nmcli con modify "$AP" wifi-sec.psk "$PSK"; echo "profile $AP updated"
else
  nmcli con add type wifi ifname "$IFACE" con-name "$AP" autoconnect no ssid "$AP" \
    802-11-wireless.mode ap 802-11-wireless.band bg 802-11-wireless.channel 6 \
    ipv4.method shared ipv4.addresses 10.42.0.1/24 ipv6.method disabled \
    wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$PSK" >/dev/null
  echo "profile $AP created (10.42.0.1/24, channel 6)"
fi
install -m 755 "$HERE/decknet.py" /usr/local/lib/decknet.py
cat > /usr/local/bin/deck-net <<'EOF'
#!/usr/bin/env bash
exec sudo /usr/bin/python3 /usr/local/lib/decknet.py "$@"
EOF
chmod 755 /usr/local/bin/deck-net
cat > /etc/systemd/system/decknet.service <<'EOF'
[Unit]
Description=deck-net: the deck's own WiFi when no uplink is in range
After=NetworkManager.service
Wants=NetworkManager.service

[Service]
ExecStart=/usr/bin/python3 /usr/local/lib/decknet.py auto
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload; systemctl enable decknet.service; systemctl restart decknet.service
echo "deck-net installed: 'deck-net status | online | offline'. Mode file: /run/deck-net/mode"
