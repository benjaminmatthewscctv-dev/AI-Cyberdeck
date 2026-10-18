#!/usr/bin/env python3
# Act as the USB host for cyberbuff: keep-alives every second, U,STAT at 10 s, log what comes back per second.
import serial, time, glob, sys, collections
p = sorted(glob.glob("/dev/serial/by-id/usb-Arduino_Giga_*-if01")); p = p[0] if p else "/dev/ttyACM0"
s = serial.Serial(p, 115200, timeout=0.1); s.dtr = True
t0 = time.time(); buf = b""; nextP = 0; sent = False; per = collections.OrderedDict(); first = []
while time.time() - t0 < float(sys.argv[1] if len(sys.argv) > 1 else 20):
    el = time.time() - t0
    if el >= nextP: s.write(b"P\n"); nextP += 1
    if el >= 10 and not sent: s.write(b"U,STAT\n"); sent = True
    buf += s.read(4096)
    while b"\n" in buf:
        line, buf = buf.split(b"\n", 1); line = line.decode("latin1").strip(); sec = int(el)
        k = line.split(",")[0] if line else "(blank)"
        per.setdefault(sec, collections.Counter())[k + ("," + line.split(",")[1] if k == "D" and "," in line else "")] += 1
        if (k in ("H", "U") or line.startswith("D,snif") or line.startswith("D,pinid")) and len(first) < 20: first.append("%5.1f %s" % (el, line[:100]))
for sec, c in per.items(): print("t=%2ds" % sec, dict(c))
print("--"); print("\n".join(first))
