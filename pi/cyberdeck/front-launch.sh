#!/bin/sh
# front-launch.sh - the deck window on the Pi's 7-inch screen. Finds the compositor that drives a real panel (DSI/HDMI/DPI)
# instead of assuming wayland-0: at boot the map renderer's hidden compositor and the desktop's come up together and the
# socket names land in either order (2026-10-22: the window went to the hidden output, the map page to the screen).
export XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}
pick=""
for i in $(seq 1 60); do
  for s in $(ls "$XDG_RUNTIME_DIR" | grep '^wayland-[0-9]*$' | sort -r); do
    if WAYLAND_DISPLAY=$s wlr-randr 2>/dev/null | grep -q -E '^(DSI|HDMI|DPI|DP|eDP)'; then pick=$s; break; fi
  done
  [ -n "$pick" ] && break; sleep 2
done
[ -n "$pick" ] || { echo "no compositor with a physical output"; exit 1; }
export WAYLAND_DISPLAY=$pick
echo "deck window on $pick"
# --password-store=basic: no keyring prompt; the debug port and expose-gc let the page be inspected and free the globe's heap
exec /usr/bin/chromium --password-store=basic --noerrdialogs --disable-infobars --no-first-run --ozone-platform=wayland \
  --remote-debugging-port=9230 --js-flags=--expose-gc \
  --window-size=440,280 --window-position=350,190 --app=http://127.0.0.1:8130/
