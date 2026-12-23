#!/bin/bash
# Put the dispatcher on the VENTUNO Q over the home network (or, away from home, its Tailscale address). Run from this folder on the PC:
#   ./deploy.sh [address]          keeps the board's previous files as <file>.bak-<date-time>; prints how to go back
set -eu
cd "$(dirname "$0")"
B="arduino@${1:-192.168.1.127}"; K=(-i "$HOME/.ssh/id_ed25519_bimo" -o BatchMode=yes -o ConnectTimeout=8 -o HostKeyAlias=192.168.1.127); S=".bak-$(date +%Y%m%d-%H%M%S)"
T=$(ssh "${K[@]}" "$B" 'mktemp -d')
scp -q "${K[@]}" ../deckdispatch/{deckdispatch.py,lab.py,toolsmith.py,brightness.py,page.html,test_deckdispatch.py,test_selector.py,test_lab.py,test_toolsmith.py,test_brightness.py} ../deckrouter/router.py deckdispatch.json deckrouter.yaml open.sh dispatcher.desktop dispatcher.svg "$B:$T/"
scp -rq "${K[@]}" ../deckdispatch/decklab osk-on-touch@deck deck-brightness@deck "$B:$T/"
ssh "${K[@]}" "$B" "T=$T S=$S bash -s" <<'R'
set -eu
cd "$T"; find . -type f -exec sed -i 's/\r$//' {} +
python3 -m py_compile deckdispatch.py lab.py toolsmith.py brightness.py router.py
python3 -c "import json,yaml; json.load(open('deckdispatch.json')); yaml.safe_load(open('deckrouter.yaml'))"
put() { [ ! -e "$2" ] || cmp -s "$1" "$2" || cp -p "$2" "$2$S"; install -D -m "${3:-644}" "$1" "$2"; }
put deckdispatch.py ~/deckdispatch/deckdispatch.py; put lab.py ~/deckdispatch/lab.py; put toolsmith.py ~/deckdispatch/toolsmith.py; put brightness.py ~/deckdispatch/brightness.py; put page.html ~/deckdispatch/page.html; put open.sh ~/deckdispatch/open.sh 755; put dispatcher.svg ~/deckdispatch/dispatcher.svg
put test_deckdispatch.py ~/deckdispatch/test_deckdispatch.py; put test_selector.py ~/deckdispatch/test_selector.py; put test_lab.py ~/deckdispatch/test_lab.py; put test_toolsmith.py ~/deckdispatch/test_toolsmith.py; put test_brightness.py ~/deckdispatch/test_brightness.py
put decklab/Dockerfile ~/deckdispatch/decklab/Dockerfile; put decklab/deckgw.Dockerfile ~/deckdispatch/decklab/deckgw.Dockerfile; put decklab/build.sh ~/deckdispatch/decklab/build.sh 755
put router.py ~/deckrouter/router.py; put deckdispatch.json ~/.config/deckdispatch/config.json; put deckrouter.yaml ~/.config/deckrouter/router.yaml
put dispatcher.desktop ~/.local/share/applications/dispatcher.desktop; cmp -s dispatcher.desktop ~/Desktop/dispatcher.desktop || install -m 755 dispatcher.desktop ~/Desktop/dispatcher.desktop
export XDG_RUNTIME_DIR=/run/user/$(id -u); export DBUS_SESSION_BUS_ADDRESS=unix:path=$XDG_RUNTIME_DIR/bus
gio set ~/Desktop/dispatcher.desktop metadata::trusted true 2>/dev/null || true
fav=$(gsettings get org.gnome.shell favorite-apps 2>/dev/null || true)       # pinned to the dock, once
case "$fav" in *dispatcher.desktop*|"") ;; "["*"]") gsettings set org.gnome.shell favorite-apps "['dispatcher.desktop', ${fav#[}" ;; esac
for X in osk-on-touch@deck deck-brightness@deck; do             # keyboard for the Dispatcher's text box, and the screen's brightness; the shell loads a new one at the next login
  for f in metadata.json extension.js; do put "$X/$f" ~/.local/share/gnome-shell/extensions/$X/$f; done
  ext=$(gsettings get org.gnome.shell enabled-extensions 2>/dev/null || true)
  case "$ext" in *"$X"*|"") ;; "["*"]") gsettings set org.gnome.shell enabled-extensions "['$X', ${ext#[}" ;; esac
done
W=~/.config/systemd/user/deckdispatch.service.d/board.conf      # it waited for Tailscale at start: no longer needed
[ ! -e "$W" ] || mv "$W" "$W$S"
systemctl --user daemon-reload; systemctl --user restart deckrouter deckdispatch; sleep 4
systemctl --user is-active deckrouter deckdispatch
curl -s -m 20 http://127.0.0.1:8145/api/state | python3 -c "import sys,json; d=json.load(sys.stdin)['dispatch']; print({k:d.get(k) for k in ('mode','home','home_why','loaded','loading','model_name')})"
rm -rf "$T"; echo "previous files end in $S"
R
