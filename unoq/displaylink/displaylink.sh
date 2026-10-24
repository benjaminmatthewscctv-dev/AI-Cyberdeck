#!/bin/bash
# displaylink.sh on|off|status - the UNO Q's WiFi as the display's private 5 GHz access point (BIMO-NAV), or back to a client.
# Run ON the UNO Q as arduino (NetworkManager here needs no sudo). root-setup.sh must have run once.
#   on      create/raise BIMO-NAV (5 GHz ch 36 if the board allows it, else 2.4 GHz ch 6; 10.88.0.1/24), pause deck-wifi-prefer. Passphrase in ~/.config/displaylink/psk
#   off     drop the access point; the board rejoins TechUP Huntsville / DeckNet as before
#   status  what the WiFi is doing, and the DHCP leases
set -uo pipefail
CON=bimo-nav-ap; SSID="${DISPLAYLINK_SSID:-BIMO-NAV}"; CH="${DISPLAYLINK_CH:-36}"; CH24="${DISPLAYLINK_CH24:-6}"
# This board's WiFi calibration is "world roaming": every 5 GHz channel is receive-only, whatever the country setting
# (checked 2026-10-24 via nl80211: phy0 regdomain 99, 5140-5860 MHz NO_IR). So 5 GHz is tried first and 2.4 GHz channel 6
# (clear of the phone hotspot on 11 and home on 1) is the working fallback.
CFG="$HOME/.config/displaylink"; mkdir -p "$CFG"; chmod 700 "$CFG"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
active() { nmcli -t -f NAME,TYPE con show --active | awk -F: '$2=="802-11-wireless"{print $1; exit}'; }
case "${1:-status}" in
  on)
    [ -s "$CFG/psk" ] || { (umask 077; head -c 18 /dev/urandom | base64 | tr -d '/+=' | head -c 20 > "$CFG/psk"); }
    PSK=$(cat "$CFG/psk")
    mk() { # band channel
      nmcli -t -f NAME con show | grep -qxF "$CON" && nmcli con delete "$CON" >/dev/null
      nmcli con add type wifi ifname wlan0 con-name "$CON" ssid "$SSID"         802-11-wireless.mode ap 802-11-wireless.band "$1" 802-11-wireless.channel "$2" 802-11-wireless.powersave 2         wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$PSK" wifi-sec.proto rsn wifi-sec.pairwise ccmp wifi-sec.group ccmp         ipv4.method manual ipv4.addresses 10.88.0.1/24 ipv6.method disabled         connection.autoconnect yes connection.autoconnect-priority 200 >/dev/null
      timeout 40 nmcli con up "$CON" >/dev/null 2>&1
    }
    touch "$CFG/on"                                   # deck-wifi-prefer stays out of the way while this exists
    if [ "${DISPLAYLINK_BAND:-a}" = a ] && mk a "$CH"; then
      echo "BIMO-NAV up on 5 GHz channel $CH (10.88.0.1). The display goes to 10.88.0.10 once it joins."
    elif mk bg "$CH24"; then
      echo "BIMO-NAV up on 2.4 GHz channel $CH24 (10.88.0.1; 5 GHz is receive-only on this board). The display goes to 10.88.0.10."
    else
      echo "BIMO-NAV did not start on either band. Rolling back to the normal WiFi."
      rm -f "$CFG/on"; nmcli con delete "$CON" >/dev/null 2>&1; nmcli dev connect wlan0 >/dev/null 2>&1
      exit 1
    fi
    ;;
  off)
    rm -f "$CFG/on"
    nmcli -t -f NAME con show | grep -qxF "$CON" && nmcli con delete "$CON" >/dev/null
    nmcli dev connect wlan0 >/dev/null 2>&1
    echo "access point removed; WiFi now: $(active || echo none)"
    ;;
  status)
    echo "WiFi: $(active || echo none)   switch: $([ -f "$CFG/on" ] && echo on || echo off)"
    ip -4 -br addr show wlan0; ip -4 -br addr show | grep '^usb' || echo "usb: no NCM link (root-setup.sh not run, or adb not restarted)"
    [ -r /run/displaylink-dnsmasq.leases ] && cat /run/displaylink-dnsmasq.leases
    ;;
  *) echo "usage: $0 on|off|status"; exit 2 ;;
esac
