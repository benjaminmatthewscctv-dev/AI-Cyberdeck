#!/usr/bin/env python3
# Ask the GIGA (giga_deck_pro) for a PIN ID report.  pinid.py         -> PINS  (5 s quick look, no power-cycle)
#                                                   pinid.py boot    -> PINID (25 s window: power-cycle the target)
import serial, sys, time
cmd = b"PINID\n" if (len(sys.argv) > 1 and sys.argv[1] == "boot") else b"PINS\n"
s = serial.Serial("/dev/ttyACM0", 115200, timeout=0.5); s.dtr = True; s.rts = True
time.sleep(1.5); s.reset_input_buffer(); s.write(cmd); s.flush()
print("sent", cmd.strip().decode(), "- power-cycle the target now" if cmd.startswith(b"PINID") else "", flush=True)
t, buf = time.time(), b""
while time.time() - t < 45:
    buf += s.read(4096)
    if b"PID END" in buf and buf.endswith(b"\n"): break
print("\n".join(l for l in buf.decode("latin1").splitlines() if l.startswith("PID")) or "(no report)")
