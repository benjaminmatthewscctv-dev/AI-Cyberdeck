#!/bin/sh
# displaylink-forward add|del - let the Pi (USB) and the display (BIMO-NAV) reach each other through this board.
# Docker sets the FORWARD policy to DROP; DOCKER-USER is the chain Docker leaves for local rules (FORWARD if Docker is absent).
CH=DOCKER-USER; iptables -nL DOCKER-USER >/dev/null 2>&1 || CH=FORWARD
MODE="$1"
for p in "usb+ wlan0" "wlan0 usb+"; do
  set -- $p
  if [ "$MODE" = del ]; then iptables -D $CH -i "$1" -o "$2" -j ACCEPT 2>/dev/null
  else iptables -C $CH -i "$1" -o "$2" -j ACCEPT 2>/dev/null || iptables -I $CH 1 -i "$1" -o "$2" -j ACCEPT; fi
done
exit 0
