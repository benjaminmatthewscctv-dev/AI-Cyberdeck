#!/usr/bin/env python3
"""tdongle.py - talk to deckscan on the LilyGo T-Dongle S3 over USB (the cyberdeck's WiFi/BLE survey scanner).
   tdongle.py wifi              one WiFi access-point scan, print each AP
   tdongle.py ble [SECS]        BLE scan for SECS seconds (default 20), then stop
   tdongle.py both [SECS]       WiFi sweeps + BLE together for SECS seconds
   tdongle.py monitor           stream whatever it is already doing (Ctrl-C to stop)
   tdongle.py cmd "status"      send a raw command, print replies for a few seconds
Finds the T-Dongle by its Espressif USB id (303a) or falls back to /dev/ttyACM0."""
import glob, json, os, sys, time
import serial


def find():
    for d in glob.glob("/dev/serial/by-id/*"):
        if "Espressif" in d or "JTAG" in d: return os.path.realpath(d)
    return "/dev/ttyACM0"


def run(cmds, secs):
    s = serial.Serial(find(), 115200, timeout=0.3)
    s.dtr = True; time.sleep(0.4); s.reset_input_buffer()
    for c in cmds: s.write((c + "\n").encode()); time.sleep(0.2)
    end = time.time() + secs
    try:
        while time.time() < end:
            l = s.readline().decode(errors="replace").strip()
            if l: print(l, flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        for c in ("stop",): s.write((c + "\n").encode())
        s.close()


a = sys.argv[1:]
if not a or a[0] in ("-h", "help"): print(__doc__)
elif a[0] == "wifi": run(["wifi"], 8)
elif a[0] == "ble": run(["ble on"], int(a[1]) if len(a) > 1 else 20)
elif a[0] == "both": run(["both on"], int(a[1]) if len(a) > 1 else 30)
elif a[0] == "monitor": run([], 10**9)
elif a[0] == "cmd": run([" ".join(a[1:])], 5)
else: print(__doc__)
