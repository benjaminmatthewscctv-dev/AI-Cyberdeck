#!/usr/bin/env bash
# deck hub (UNO Q) WiFi policy, run ON the UNO Q as the arduino user (no sudo: arduino is in netdev):   bash ~/deck-wifi/install.sh
# TechUP Huntsville first (priority 100), DeckNet last (priority 1, still autoconnects as the fallback), and a minute timer that
# moves the board back to TechUP Huntsville whenever it is in range.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
have() { nmcli -t -f NAME con show | grep -qxF "$1"; }
if have "TechUP Huntsville"; then nmcli con modify "TechUP Huntsville" connection.autoconnect yes connection.autoconnect-priority 100; echo "TechUP Huntsville: priority 100"; else echo "no TechUP Huntsville profile on this board"; fi
if have "DeckNet"; then nmcli con modify "DeckNet" connection.autoconnect yes connection.autoconnect-priority 1; echo "DeckNet: priority 1 (fallback)"; fi
mkdir -p ~/.config/systemd/user
cp "$HERE/deck-wifi-prefer.service" "$HERE/deck-wifi-prefer.timer" ~/.config/systemd/user/
chmod 755 "$HERE/deck-wifi-prefer.sh"
systemctl --user daemon-reload
systemctl --user enable --now deck-wifi-prefer.timer >/dev/null
systemctl --user start deck-wifi-prefer.service || true
echo "deck-wifi-prefer: $(systemctl --user is-active deck-wifi-prefer.timer); now on: $(nmcli -t -f NAME,TYPE con show --active | awk -F: '$2=="802-11-wireless"{print $1; exit}')"
