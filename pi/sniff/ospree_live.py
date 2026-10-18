#!/usr/bin/env python3
# Live Ospree UART view: turns on the GIGA SNIFF stream over USB, prints the decoded text, saves raw bytes.
import serial, sys, time, os
out = os.path.expanduser("~/ospree_boot_%s.bin" % time.strftime("%Y%m%d_%H%M%S"))
s = serial.Serial("/dev/ttyACM0", 115200, timeout=0.3); s.dtr = True; s.rts = True
time.sleep(1.5); s.reset_input_buffer()
s.write(b"SNIFSTAT\n"); time.sleep(0.5); print(s.read(256).decode("latin1").strip(), flush=True)
s.write(b"SNIFON\n"); s.flush()
print("=== LISTENING on GIGA D15 @ 115200 -- power-cycle the Ospree now (Ctrl-C to stop) ===", flush=True)
print("saving to", out, flush=True)
f = open(out, "wb"); hdr = True; n = 0
try:
    while True:
        d = s.read(4096)
        if not d: continue
        if hdr and d.startswith(b"SNIFRAW\n"): d = d[8:]
        hdr = False
        f.write(d); f.flush(); n += len(d)
        sys.stdout.write("".join(c if (32 <= ord(c) < 127 or c in "\n\t") else ("" if c == "\r" else ".") for c in d.decode("latin1"))); sys.stdout.flush()
except KeyboardInterrupt: pass
finally:
    try: s.write(b"\nSNIFOFF\n")
    except Exception: pass
    f.close(); print("\n=== saved %d bytes -> %s ===" % (n, out))
