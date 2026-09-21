#!/usr/bin/env bash
# AI Cyberdeck - one-time setup on the UNO Q (Debian). Run as the normal user:   bash install.sh
# Installs deckd into ~/deckd, its Python dependencies, access to /dev/uinput and the serial ports, and a systemd user service.
# Models and the llama.cpp / whisper.cpp / piper binaries are fetched by  bash install.sh models  (large downloads, optional).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"

if [ "${1:-}" = "models" ]; then
  mkdir -p ~/models && cd ~
  sudo apt-get install -y git cmake build-essential libcurl4-openssl-dev ffmpeg alsa-utils
  [ -d llama.cpp ] || git clone --depth 1 https://github.com/ggml-org/llama.cpp
  cmake -S llama.cpp -B llama.cpp/build -DCMAKE_BUILD_TYPE=Release && cmake --build llama.cpp/build -j3 --target llama-server
  [ -d whisper.cpp ] || git clone --depth 1 https://github.com/ggml-org/whisper.cpp
  cmake -S whisper.cpp -B whisper.cpp/build -DCMAKE_BUILD_TYPE=Release && cmake --build whisper.cpp/build -j3 --target whisper-cli
  bash whisper.cpp/models/download-ggml-model.sh base.en && cp whisper.cpp/models/ggml-base.en.bin ~/models/
  echo "Now place the GGUF models and the piper voice named in ~/deckd/config.yaml into ~/models (see README, 'Models')."
  exit 0
fi

sudo apt-get update
sudo apt-get install -y python3-serial python3-yaml python3-pil fonts-dejavu-core
mkdir -p ~/deckd ~/.config/deckd ~/.config/systemd/user ~/models
# Python environment for the pip-only parts (esptool for ESP32 flashing, piper for speech); system packages stay visible
[ -d ~/deckd-venv ] || python3 -m venv --system-site-packages ~/deckd-venv
~/deckd-venv/bin/pip install -q esptool piper-tts faster-whisper
[ -f ~/models/en_US-lessac-low.onnx ] || (cd ~/models && ~/deckd-venv/bin/python -m piper.download_voices en_US-lessac-low)
cp -r "$HERE/deckd/." ~/deckd/
mkdir -p ~/deckworker && cp -r "$HERE/worker/." ~/deckworker/
[ -f ~/.config/deckd/config.yaml ] || printf '# local overrides for ~/deckd/config.yaml (kept across updates)\napi:\n  token: ""\nnet:\n  token: ""\n' > ~/.config/deckd/config.yaml

# keyboard/mouse injection and serial ports without root
echo 'KERNEL=="uinput", GROUP="input", MODE="0660", OPTIONS+="static_node=uinput"' | sudo tee /etc/udev/rules.d/70-deckd-uinput.rules >/dev/null
echo uinput | sudo tee /etc/modules-load.d/deckd-uinput.conf >/dev/null
sudo modprobe uinput || true
sudo usermod -aG input,dialout "$USER"
sudo udevadm control --reload-rules && sudo udevadm trigger

# libraries for building the microcontroller sketch on the board (OTA target "mcu")
if command -v arduino-cli >/dev/null; then arduino-cli lib install Arduino_Modulino Arduino_RouterBridge || true; fi

cat > ~/.config/systemd/user/deckd.service <<EOF
[Unit]
Description=AI Cyberdeck service
After=network-online.target

[Service]
ExecStart=%h/deckd-venv/bin/python %h/deckd/main.py
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
EOF
# deckworker serves the Modulinos over HTTP so whatever runs the deck - deckd here today, deckd on the Pi 5 later - reads them the same way
cat > ~/.config/systemd/user/deckworker.service <<EOF
[Unit]
Description=AI Cyberdeck worker (UNO Q sensors)
After=network.target

[Service]
ExecStart=%h/deckd-venv/bin/python %h/deckworker/worker.py
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
EOF
systemctl --user daemon-reload
systemctl --user enable deckworker
systemctl --user enable deckd
sudo loginctl enable-linger "$USER"
echo
echo "Installed. Set  api.token  and  net.token  in ~/.config/deckd/config.yaml, then log out and in once (new groups) and run:"
echo "  systemctl --user restart deckd   &&   journalctl --user -u deckd -f"
