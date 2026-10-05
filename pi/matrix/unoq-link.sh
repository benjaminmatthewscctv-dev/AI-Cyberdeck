#!/bin/bash
# unoq-link: the UNO Q's sensor/GPS feed over the USB cable, independent of Wi-Fi and the hotspot.
# The UNO Q enumerates on the Pi as "Arduino UNO Q" with an ADB interface; this keeps
#   adb forward tcp:18090 tcp:8090
# in place, so http://127.0.0.1:18090 on the Pi is the UNO Q worker. It re-creates the forward after the cable is
# replugged or the UNO Q reboots. matrixd tries this address first, then the Wi-Fi and Tailscale ones.
PORT_LOCAL=18090
PORT_WORKER=8090
was=""
while true; do
  state=$(timeout 5 adb get-state 2>/dev/null)
  if [ "$state" = "device" ]; then
    if ! timeout 5 adb forward --list 2>/dev/null | grep -q "tcp:$PORT_LOCAL tcp:$PORT_WORKER"; then
      timeout 5 adb forward tcp:$PORT_LOCAL tcp:$PORT_WORKER >/dev/null && echo "$(date +%T) USB link up: 127.0.0.1:$PORT_LOCAL -> UNO Q :$PORT_WORKER"
    fi
  elif [ "$was" = "device" ]; then
    echo "$(date +%T) UNO Q gone from USB (state: ${state:-none})"
  fi
  was=$state
  sleep 5
done
