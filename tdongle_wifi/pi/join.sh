#!/bin/sh
# Give the T-Dongle (in setup mode, blue LED) a WiFi network this Pi already knows.
#   ./join.sh ["NetworkManager connection name"]      default: TechUP Huntsville
# The network name and saved password are read from NetworkManager on this Pi and sent to the dongle over its USB link.
# The password is not printed. The dongle tries the network first and answers OK or FAIL.
NAME="${1:-TechUP Huntsville}"
IF=$(ip -br link | awk 'tolower($3)=="02:02:11:22:33:01"{print $1}')
[ -n "$IF" ] || { echo "The dongle is not in setup mode. Hold its button for 2 seconds (LED turns blue) and try again."; exit 1; }
SSID=$(nmcli --escape no -g 802-11-wireless.ssid connection show "$NAME") || { echo "No saved WiFi connection named \"$NAME\"."; exit 1; }
PSK=$(sudo nmcli -s --escape no -g 802-11-wireless-security.psk connection show "$NAME") || exit 1
echo "Sending \"$SSID\" to the dongle on $IF (it tests the network first, up to 40 s)..."
printf '%s\n%s' "$SSID" "$PSK" | curl -sS --interface "$IF" --max-time 60 -H 'Content-Type: text/plain' --data-binary @- http://192.168.4.1/
