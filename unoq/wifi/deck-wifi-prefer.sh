#!/usr/bin/env bash
# deck-wifi-prefer - keep the deck hub (UNO Q) on TechUP Huntsville whenever it is in range.
# NetworkManager picks by priority only when it connects; it never moves up from a connected network (DeckNet) by itself.
# Run every minute by deck-wifi-prefer.timer (a user unit; the arduino user may change NetworkManager without sudo).
PREF="${DECK_WIFI_PREFER:-TechUP Huntsville}"
[ -f "$HOME/.config/displaylink/on" ] && exit 0            # the WiFi is the display's access point (unoq/displaylink)
cur=$(nmcli -t -f NAME,TYPE con show --active | awk -F: '$2=="802-11-wireless"{print $1; exit}')
[ "$cur" = "$PREF" ] && exit 0
ssid=$(nmcli -t -f 802-11-wireless.ssid con show "$PREF" 2>/dev/null | cut -d: -f2-)
[ -n "$ssid" ] || exit 0                                   # no profile for it on this board
nmcli -t -f SSID dev wifi list --rescan yes 2>/dev/null | grep -qxF "$ssid" || exit 0
logger -t deck-wifi-prefer "on '${cur:-no WiFi}', $PREF in range: switching"
nmcli con up "$PREF" >/dev/null 2>&1 || logger -t deck-wifi-prefer "switch to $PREF failed"
