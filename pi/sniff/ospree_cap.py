#!/usr/bin/env python3
# Listen on the GIGA USB port for the SNIFF "-> Pi" stream and save the Ospree boot log.
import serial, time, os
out = os.path.expanduser("~/ospree_boot_%s.bin" % time.strftime("%Y%m%d_%H%M%S"))
s = serial.Serial("/dev/ttyACM0", 115200, timeout=0.3); s.dtr = True; s.rts = True
t0 = time.time(); last = None; buf = b""
print("LISTENING", out, flush=True)
while time.time() - t0 < 150:
    d = s.read(8192)
    if d: buf += d; last = time.time()
    if last and len(buf) > 300 and time.time() - last > 8: break
buf = buf.replace(b"SNIFRAW\n", b"", 1)
open(out, "wb").write(buf)
print("SAVED %d bytes -> %s" % (len(buf), out), flush=True)
