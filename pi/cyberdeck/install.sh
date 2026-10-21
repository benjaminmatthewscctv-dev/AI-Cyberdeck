#!/usr/bin/env bash
# cyberdeck install on the Pi 5 (as the desktop user, no sudo):   bash ~/deck-stage/cyberdeck/install.sh
# Copies the app to ~/cyberdeck, installs the two user units (the app, and its window on the 7" screen) and starts them.
# The old window on the radar bridge's page (deck-front) is stopped; the bridge keeps serving /front as a fallback.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
mkdir -p ~/cyberdeck ~/.config/systemd/user ~/.config/cyberdeck
cp "$HERE"/cyberdeck.py "$HERE"/bimo.py "$HERE"/roadinfo.py "$HERE"/studio.py "$HERE"/display_map.py "$HERE"/display_audio.py "$HERE"/play_out.sh "$HERE"/pi_camera.py "$HERE"/core.py "$HERE"/stats.py "$HERE"/radar.py "$HERE"/nav.py "$HERE"/btlink.py "$HERE"/screen.py "$HERE"/front.html ~/cyberdeck/
[ -f ~/cyberdeck/cyberdeck.yaml ] && cp ~/cyberdeck/cyberdeck.yaml ~/cyberdeck/cyberdeck.yaml.bak || true
cp "$HERE"/cyberdeck.yaml ~/cyberdeck/cyberdeck.yaml
python3 -c "import serial, yaml" 2>/dev/null || { echo "needs python3-serial and python3-yaml (sudo apt install python3-serial python3-yaml)"; exit 1; }
cp "$HERE"/cyberdeck.service "$HERE"/cyberdeck-front.service "$HERE"/cyberdeck-bt.service "$HERE"/deck-display-map.service "$HERE"/deck-display-audio.service ~/.config/systemd/user/
# desktop + menu shortcut "Cyberdeck" (opens / reopens the window; owner 2026-10-20)
cp "$HERE"/open-deck.sh "$HERE"/cyberdeck-icon.svg ~/cyberdeck/ && chmod +x ~/cyberdeck/open-deck.sh
mkdir -p ~/Desktop ~/.local/share/applications
sed "s#/home/techup-dev0#$HOME#g" "$HERE"/cyberdeck.desktop > ~/.local/share/applications/cyberdeck.desktop
cp ~/.local/share/applications/cyberdeck.desktop ~/Desktop/cyberdeck.desktop && chmod +x ~/Desktop/cyberdeck.desktop
mkdir -p ~/.config/libfm && { grep -q "^quick_exec=" ~/.config/libfm/libfm.conf 2>/dev/null && sed -i "s/^quick_exec=.*/quick_exec=1/" ~/.config/libfm/libfm.conf || printf "[config]
quick_exec=1
" >> ~/.config/libfm/libfm.conf; }
systemctl --user daemon-reload
systemctl --user disable --now deck-front.service 2>/dev/null || true
systemctl --user enable cyberdeck.service cyberdeck-front.service cyberdeck-bt.service deck-display-map.service deck-display-audio.service >/dev/null 2>&1 || true
systemctl --user restart cyberdeck-bt.service || true
systemctl --user restart cyberdeck.service                      # restart, not enable --now: a running app would keep the old code
systemctl --user restart deck-display-map.service 2>/dev/null || true   # the BIMO display's map renderer (display_map.py)
chmod +x ~/cyberdeck/play_out.sh 2>/dev/null || true
systemctl --user restart deck-display-audio.service 2>/dev/null || true # the deck's voice on the display / car stereo + phone relay (display_audio.py)
sleep 3
systemctl --user restart cyberdeck-front.service
echo "cyberdeck: $(systemctl --user is-active cyberdeck.service), window: $(systemctl --user is-active cyberdeck-front.service), state: http://127.0.0.1:8130/state"
