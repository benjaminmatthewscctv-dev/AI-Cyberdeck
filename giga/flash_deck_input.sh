#!/usr/bin/env bash
# flash_deck_input.sh - build deck_input on the Pi and flash the GIGA R1 (cyberbuff) over its USB-C cable with dfu-util.
#   bash ~/deck/flash_deck_input.sh            (sketch in ~/deck/sketches/deck_input, copied from giga/deck_input)
# Backs up the running image first (~/giga_backup/cyberbuff_<ts>.bin, restorable with dfu-util -D), stops the deck app
# (it owns /dev/ttyACM0), flashes at 0x08040000 (the M7 application area, as the Arduino bootloader expects), restarts the
# deck app and prints the version the GIGA announces. Same mechanics as pi/sniff/pinid_swap.sh.
set -u
export PATH=$HOME/.local/bin:$PATH
DFU=$(find ~/.arduino15 -name dfu-util -type f | head -1); [ -n "$DFU" ] || { echo "no dfu-util in ~/.arduino15"; exit 2; }
B=~/deck/build/deck_input; mkdir -p "$B"
echo "== compile"; arduino-cli compile -b arduino:mbed_giga:giga --output-dir "$B" ~/deck/sketches/deck_input 2>&1 | grep -i "error\|Sketch uses\|Global variables" | head -8
[ -s "$B/deck_input.ino.bin" ] || { echo "no binary: compile failed"; exit 3; }
BK=~/giga_backup; mkdir -p "$BK"; TS=$(date +%Y%m%d_%H%M%S)
echo "== stop the port holders"; systemctl --user stop cyberdeck.service; pkill -f "^python3 .*mic_receiver.py" 2>/dev/null; sleep 2
PORT=$(arduino-cli board list | awk '/Giga/ && /serial/ {print $1; exit}'); echo "run port: ${PORT:-none}"
if [ -n "$PORT" ]; then stty -F "$PORT" 1200; sleep 4; fi
GP=$(arduino-cli board list | awk '/Giga/ && /dfu/ {print $1; exit}'); echo "dfu path: ${GP:-none}"
[ -n "$GP" ] || { systemctl --user start cyberdeck.service; echo "GIGA did not enter DFU; deck app restarted"; exit 4; }
echo "== backup"; "$DFU" -p "$GP" -a 0 -s 0x08040000:0x1C0000 -U "$BK/cyberbuff_$TS.bin" 2>&1 | tail -1; ls -l "$BK/cyberbuff_$TS.bin" | awk '{print $5" bytes"}'
# the bootloader's control transfers fail intermittently on the Pi 5 (LANGID / get_status errors) until the device is reset:
# a USBDEVFS_RESET on the DFU device makes the download reliable
python3 - <<'PY'
import fcntl, glob, os
for p in glob.glob("/dev/bus/usb/*/*"):
    try:
        d = open(p, "rb+"); desc = os.pread(d.fileno(), 18, 0)
        if desc[8:10] == b"A#" and desc[10:12] == b"f": fcntl.ioctl(d, 21780, 0); print("usb reset:", p)
    except Exception: pass
PY
sleep 4
for t in 1 2 3; do
  echo "== flash (attempt $t)"; OUT=$("$DFU" -p "$GP" -a 0 -s 0x08040000:leave -D "$B/deck_input.ino.bin" 2>&1)
  echo "$OUT" | grep -q "File downloaded successfully" && { echo "FLASHED"; break; }
  echo "$OUT" | grep -i "error\|Failed" | tail -2; sleep 4
done
sleep 8; arduino-cli board list | grep -i giga
echo "== deck app back"; systemctl --user start cyberdeck.service; sleep 25
curl -s -m 4 http://127.0.0.1:8130/state | python3 -c "import sys,json; d=json.load(sys.stdin); print('giga link:', d.get('links',{}).get('giga'), 'version:', d.get('links',{}).get('giga_version'))"
