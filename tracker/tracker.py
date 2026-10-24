#!/usr/bin/env python3
"""tracker.py [command ...] - talk to deck-tracker on the Wio Tracker L1: send commands, print its JSON lines.
   tracker.py                 stream everything it reports (Ctrl-C to stop)
   tracker.py status          one command, then 3 s of replies
   tracker.py "lora rx on" "gps rate 5"   several commands"""
import glob, json, os, sys, time
import serial  # python3-serial

def find():
    for d in sorted(glob.glob("/dev/serial/by-id/*")):
        if "TRACKER" in d.upper() or "Seeed" in d: return os.path.realpath(d)
    return None

p = find()
if not p: sys.exit("no tracker on USB")
s = serial.Serial(p, 115200, timeout=0.2)
for c in sys.argv[1:]: s.write((c + "\n").encode()); time.sleep(0.1)
end = time.time() + (3 if len(sys.argv) > 1 else 1e9)
try:
    while time.time() < end:
        line = s.readline().decode(errors="replace").strip()
        if line: print(line, flush=True)
except KeyboardInterrupt: pass
